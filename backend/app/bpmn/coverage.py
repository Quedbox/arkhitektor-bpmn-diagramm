"""Local, conservative action trace. No inference, domain phrases or network IO.

Syntax can confirm finite/infinitive verbal actions, not arbitrary nominal or
implicit duties. Unmatched lexical equivalence is reported as unconfirmed.
Offsets refer to the supplied (privacy-masked in production) source sentence.
"""

from __future__ import annotations

import hashlib
import re
from functools import lru_cache

from .planning import ProcessPlan
from .verb_forms import canonical_verb

ACTIVITIES = {"task", "userTask", "scriptTask"}


def _doc(text):
    from ..privacy import analyzer

    text = text.replace("\u2011", "-").replace("\u2010", "-")
    return analyzer().nlp_engine.nlp["ru" if re.search("[а-яА-Я]", text) else "en"](
        text
    )


def _lemmas(text, pos=None):
    result = set()
    doc = _doc(text)
    if (
        len(doc) > 1
        and not re.search("[а-яА-ЯёЁ]", text)
        and not text.rstrip().endswith((".", "!", "?"))
        and doc[0].pos_ in {"NOUN", "VERB", "PROPN"}
    ):
        contextual = _doc("They " + text.casefold())
        if len(contextual) > 1 and contextual[1].pos_ == "VERB":
            doc = contextual[1:]
    for t in doc:
        if not re.search(r"\w", t.text):
            continue
        parsed = (
            _morphology().parse(t.text)[0] if re.search("[а-яА-ЯёЁ]", t.text) else None
        )
        verbal = t.pos_ == "VERB" or parsed and parsed.tag.POS in {"VERB", "INFN"}
        if pos is not None and not (t.pos_ in pos or "VERB" in pos and verbal):
            continue
        lemma = (
            parsed.normal_form
            if parsed
            and (
                verbal or parsed.is_known and parsed.tag.POS in {"NOUN", "ADJF", "ADJS"}
            )
            else t.lemma_
        )
        result.add(
            canonical_verb(lemma) if verbal else lemma.casefold().replace("ё", "е")
        )
    return result


@lru_cache(maxsize=1)
def _morphology():
    import pymorphy3

    return pymorphy3.MorphAnalyzer()


def _is_placeholder(text):
    return bool(re.fullmatch(r"PII_[0-9a-f]{8}_[A-Z_]+_[0-9]+", text))


def _finite_verb(token):
    if _is_placeholder(token.text):
        return False
    # A finite verb can occasionally be mislabeled as a noun by the small
    # dependency model. Corroborate Russian forms with its local dictionary.
    if re.search("[а-яА-Я]", token.text):
        return _morphology().parse(token.text)[0].tag.POS == "VERB"
    return token.pos_ == "VERB" and (
        "Fin" in token.morph.get("VerbForm")
        or any(
            child.dep_ in {"auxpass", "aux:pass"}
            and "Fin" in child.morph.get("VerbForm")
            for child in token.children
        )
    )


def _nominal_tokens(head):
    result = [head]
    for child in head.children:
        if child.dep_ in {
            "amod",
            "nmod",
            "compound",
            "flat",
            "flat:name",
        } and not _finite_verb(child):
            result.extend(_nominal_tokens(child))
    return [
        t
        for t in result
        if t.pos_ in {"NOUN", "PROPN", "ADJ"}
        and re.search(r"\w", t.text)
        and not _finite_verb(t)
    ]


def source_actions(sources, actors=(), relation_quotes=()):
    from ..source_text import (
        control_flow_statement,
        conversational_meta,
        instruction_bypass,
        obvious_keyboard_noise,
    )

    records = []
    # description duplicates the sentence sources; answers do not.
    source_items = [
        (key, value)
        for key, value in sources.items()
        if key != "description" or not any(re.fullmatch(r"s\d+", x) for x in sources)
    ]
    known_actors = [_lemmas(actor, {"NOUN", "PROPN"}) for actor in actors if actor]
    known_heads = {
        sentence.root.lemma_.casefold()
        for actor in actors
        if actor
        for sentence in _doc(actor).sents
    }
    known_names = {
        sentence.root.text.casefold()
        for actor in actors
        if actor
        for sentence in _doc(actor).sents
    }
    known_role_phrases = [
        _lemmas(actor, {"NOUN", "PROPN", "ADJ"}) for actor in actors if actor
    ]
    for source_id, text in source_items:
        doc = _doc(text)
        excluded = set()
        for sentence in doc.sents:
            if obvious_keyboard_noise(sentence.text) or instruction_bypass(
                sentence.text
            ):
                excluded.add(sentence.start)
                records.append(
                    {
                        "source_id": source_id,
                        "source_quote": sentence.text.strip(),
                        "source_span": [sentence.start_char, sentence.end_char],
                        "actor": None,
                        "source_action": "",
                        "normalized_action": None,
                        "normalized_object": None,
                        "semantic_type": "fact",
                        "applicable": False,
                        "control_only": True,
                    }
                )
        for token in doc:
            if token.sent.start in excluded:
                continue
            if _is_placeholder(token.text):
                continue
            finite = _finite_verb(token)
            if (token.pos_ != "VERB" and not finite) or (
                not finite
                and token.dep_ not in {"ROOT", "conj", "ccomp", "advcl", "xcomp"}
            ):
                continue
            head = token
            subjects = [
                t
                for t in head.children
                if t.dep_ in {"nsubj", "nsubj:pass", "nsubjpass", "csubj", "csubjpass"}
            ]
            if not subjects and token.dep_ == "conj":
                # The small parser can attach all coordinated predicates to
                # the first one even after an explicit subject change. Prefer
                # the nearest earlier sibling's stated subject, e.g. director
                # formulates, analyst registers and notifies.
                preceding = [
                    prior
                    for prior in token.sent
                    if prior.i < token.i
                    and prior.dep_ == "conj"
                    and prior.head == token.head
                    and (prior.pos_ == "VERB" or _finite_verb(prior))
                    and any(
                        child.dep_ in {"nsubj", "nsubj:pass", "nsubjpass"}
                        for child in prior.children
                    )
                ]
                if preceding:
                    head = max(preceding, key=lambda prior: prior.i)
                    subjects = [
                        child
                        for child in head.children
                        if child.dep_ in {"nsubj", "nsubj:pass", "nsubjpass"}
                    ]
            while (
                not subjects
                and head.head != head
                and (
                    head.dep_ in {"conj", "xcomp"}
                    or token.dep_ == "conj"
                    and _finite_verb(token)
                )
            ):
                head = head.head
                subjects = [
                    t
                    for t in head.children
                    if t.dep_
                    in {"nsubj", "nsubj:pass", "nsubjpass", "csubj", "csubjpass"}
                ]
            if not subjects and finite and token.pos_ != "VERB":
                # Corroborate a mistagged finite predicate with a stated actor.
                # Do not infer roles when several named actors fit the clause.
                candidates = [
                    t
                    for t in token.sent
                    if t.idx < token.idx
                    and t.pos_ in {"NOUN", "PROPN"}
                    and any(
                        _lemmas(t.text, {"NOUN", "PROPN"}) & known
                        for known in known_actors
                    )
                ]
                if candidates:
                    subjects = [max(candidates, key=lambda t: t.idx)]
                elif token.pos_ != "VERB":
                    # A dictionary-confirmed verb mistagged inside its object
                    # may still have an adjacent, explicitly declared subject.
                    tail = []
                    for following in token.sent:
                        if following.i <= token.i:
                            continue
                        if following.text in {",", ";"} or _finite_verb(following):
                            break
                        if following.pos_ in {"NOUN", "PROPN"} and any(
                            _lemmas(following.text, {"NOUN", "PROPN"}) & known
                            for known in known_actors
                        ):
                            tail.append(following)
                    if len(tail) == 1:
                        subjects = tail
            if len(subjects) > 1:
                recognized = [
                    s
                    for s in subjects
                    if any(s.lemma_.casefold() in known for known in known_actors)
                ]
                subjects = [
                    min(recognized or subjects, key=lambda s: abs(s.idx - token.idx))
                ]
            # An infinitive with no stated actor is too uncertain to assert work.
            if not subjects and not _finite_verb(token):
                continue
            actor_tokens = [t for s in subjects for t in _nominal_tokens(s)]
            actor = (
                " ".join(t.text for t in sorted(actor_tokens, key=lambda t: t.i))
                or None
            )
            if actor is None and any(s.pos_ == "PRON" for s in subjects):
                # A personal pronoun can refer to a unique stated subject of
                # the same conditional clause; never borrow across sentences.
                antecedents = [
                    s
                    for v in token.sent
                    if v.idx < token.idx
                    for s in v.children
                    if s.dep_ == "nsubj"
                    and s.pos_ in {"NOUN", "PROPN"}
                    and any(
                        _lemmas(s.text, {"NOUN", "PROPN"}) & known
                        for known in known_actors
                    )
                ]
                names = {s.text for s in antecedents}
                if len(names) == 1:
                    actor_tokens = _nominal_tokens(antecedents[0])
                    actor = (
                        " ".join(
                            t.text for t in sorted(actor_tokens, key=lambda t: t.i)
                        )
                        or None
                    )
            source_subject = actor
            actor_lemmas = {
                t.lemma_.casefold() for t in actor_tokens if t.pos_ in {"NOUN", "PROPN"}
            }
            recognized_subject = any(
                s.lemma_.casefold() in known_heads or s.text.casefold() in known_names
                for s in subjects
            )
            objects = [
                t
                for child in token.children
                if child.dep_ in {"obj", "dobj"}
                for head in [
                    child,
                    *[
                        c
                        for c in child.children
                        if c.dep_ == "conj" and c.pos_ in {"NOUN", "PROPN"}
                    ],
                ]
                for t in _nominal_tokens(head)
                if t.pos_ in {"NOUN", "PROPN", "ADJ"}
            ]
            passive = (
                bool(
                    set(token.morph.get("Voice")) & {"Pass", "Mid"}
                    or token.text.casefold().endswith(("ся", "сь"))
                    or any(
                        child.dep_ in {"auxpass", "aux:pass"}
                        for child in token.children
                    )
                )
                and not recognized_subject
            )
            object_label = " ".join(t.text for t in sorted(objects, key=lambda t: t.i))
            if passive and subjects:
                # In passive wording the grammatical subject is the work
                # object; it is never evidence for an executor.
                object_label = " ".join(
                    t.text for t in sorted(actor_tokens, key=lambda t: t.i)
                )
            elif not objects and any(
                child.dep_ in {"obj", "dobj"} and child.pos_ == "PRON"
                for child in token.children
            ):
                # Resolve only a unique stated object inside this sentence,
                # e.g. 'пропуск выпускается и сотрудник его получает'.
                antecedents = []
                for earlier in token.sent:
                    if earlier.idx >= token.idx or earlier.pos_ not in {
                        "NOUN",
                        "PROPN",
                    }:
                        continue
                    if earlier.dep_ in {"obj", "dobj", "nsubj:pass", "nsubjpass"}:
                        phrase = _nominal_tokens(earlier)
                        if phrase:
                            antecedents.append(phrase)
                candidates = {
                    tuple(t.i for t in phrase): phrase for phrase in antecedents
                }
                if len(candidates) == 1:
                    # This supplies a readable label, not a stricter binding
                    # obligation for an existing requirement phrased with the
                    # same source pronoun.
                    antecedent = next(iter(candidates.values()))
                    object_label = " ".join(
                        t.text for t in sorted(antecedent, key=lambda t: t.i)
                    )
            object_lemmas = {t.lemma_.casefold().replace("ё", "е") for t in objects}
            object_heads = set().union(
                *(
                    _lemmas(child.text, {"NOUN", "PROPN"})
                    for child in token.children
                    if child.dep_ in {"obj", "dobj"} and child.pos_ in {"NOUN", "PROPN"}
                )
            )
            lifecycle = bool(
                subjects
                and subjects[0].lemma_.casefold()
                in {"процесс", "process", "цикл", "cycle"}
                and not objects
            )
            russian = bool(re.search("[а-яА-ЯёЁ]", token.text))
            lexical = _morphology().parse(token.text)[0] if russian else None
            lexical_lemma = lexical.normal_form if lexical else token.lemma_.casefold()
            lifecycle = lifecycle or bool(
                passive
                and not recognized_subject
                and canonical_verb(lexical_lemma) == "завершить"
                and re.search(r"\bсобыти\w*\b", token.sent.text, re.I)
            )
            indefinite_personal = bool(
                lexical
                and lexical.tag.number == "plur"
                and lexical.tag.person == "3per"
                and subjects
                and objects
                and all(
                    s.idx > token.idx and not re.search("[А-Яа-яёЁ]", s.text)
                    for s in subjects
                )
                and any(t.idx < token.idx for t in objects)
            )
            if indefinite_personal:
                # A trailing undeclined acronym can be the recipient in an
                # indefinite-personal clause. "Заявку возвращают HR" does not
                # state that HR performs the return.
                actor = None
                source_subject = None
            lexical_nonverb = bool(
                lexical
                and lexical.is_known
                and lexical.tag.POS not in {"VERB", "INFN", "PRTF", "PRTS"}
            )
            imperative = bool(
                lexical and lexical.tag.mood == "impr"
            ) or "Imp" in token.morph.get("Mood")
            from ..privacy import common_role

            addressed_command = imperative and (
                actor is None or not recognized_subject and not common_role(actor)
            )
            control_start = (
                lexical_lemma in {"начинаться", "начаться", "start", "begin"}
                and not recognized_subject
            )
            control_repeat = (
                lexical_lemma in {"повторяться", "repeat", "recur"}
                and not objects
                and not recognized_subject
            )
            control_repeat = control_repeat or (
                lexical_lemma == "продолжаться"
                and not recognized_subject
                and bool(
                    re.search(r"до\s+(?:тех\s+пор|момента)", token.sent.text, re.I)
                )
            )
            declaration = (
                token.lemma_.casefold() in {"участвовать", "participate"}
                and not objects
            )
            declaration = declaration or (
                lexical_lemma in {"выступать", "являться"}
                and not objects
                and any(
                    "Ins" in child.morph.get("Case")
                    and (
                        common_role(child.text)
                        or child.lemma_.casefold()
                        in {"роль", "инициатор", "участник", "исполнитель"}
                    )
                    for child in token.children
                )
            )
            conditional = any(
                t.dep_ == "mark" and t.lower_ in {"если", "if", "unless"}
                for t in token.children
            )
            condition_state = conditional
            # An indirect question describes the state being checked, not
            # additional work performed by the object of that question.
            if token.dep_ in {"ccomp", "advcl"} and any(
                t.lower_ in {"ли", "whether", "if"} for t in token.children
            ):
                condition_state = True
            if passive:
                actor = None  # A passive document is not a stated executor.
                # An explicitly named agent in the instrumental case is
                # evidence of ownership. Match a declared participant, never
                # mistake an instrument ("печатью") for the executor.
                agents = []
                for child in token.children:
                    if (
                        child.dep_ not in {"obl", "obl:agent", "agent"}
                        or "Ins" not in child.morph.get("Case")
                        or any(t.dep_ == "case" for t in child.children)
                    ):
                        continue
                    phrase = " ".join(
                        t.text
                        for t in sorted(_nominal_tokens(child), key=lambda t: t.i)
                    )
                    words = _lemmas(phrase, {"NOUN", "PROPN", "ADJ"})
                    if words and words in known_role_phrases:
                        agents.append(phrase)
                if len(agents) == 1:
                    actor = agents[0]
            # Synchronization constraints describe completion, not an extra
            # instance of work. These are syntax categories, not case phrases.
            modal = token.lemma_.casefold() in {
                "мочь",
                "хотеть",
                "желать",
                "can",
                "may",
                "want",
                "wish",
            } or any(
                t.lemma_.casefold()
                in {"мочь", "хотеть", "желать", "can", "may", "want", "wish"}
                for t in token.ancestors
            )
            # A direct question asks whether work exists; it does not assert
            # that work. Keep its context for clarification without converting
            # unrecognized interrogatives or off-topic queries into tasks.
            question = token.sent.text.rstrip().endswith("?")
            state = ("Part" in token.morph.get("VerbForm") and not finite) or any(
                t.lower_ in {"пока", "until", "unless"} and t.dep_ == "mark"
                for t in [*token.children, *token.head.children]
            )
            control_constraint = (
                not recognized_subject
                and not objects
                and bool(
                    actor_lemmas
                    & {"ветвь", "процесс", "цикл", "branch", "process", "cycle"}
                )
                and any(t.lower_ in {"не", "not", "never"} for t in token.children)
            )
            state = state or control_constraint
            # A need is a state of the subject, not work performed by it. Keep
            # active requests (требовать) and explicitly performed opening work.
            need_state = token.lemma_.casefold() in {
                "требоваться",
                "понадобиться",
                "нуждаться",
                "нет",
                "отсутствовать",
            } or (
                token.lemma_.casefold() in {"need", "require"}
                and any(s.dep_ in {"nsubj:pass", "nsubjpass"} for s in subjects)
            )
            relation = (
                not objects
                and not recognized_subject
                and not any(actor_lemmas & known for known in known_actors)
                and any(token.sent.text.strip() in quote for quote in relation_quotes)
            )
            meta = conversational_meta(token.sent.text)
            control = control_flow_statement(token.sent.text) and bool(
                actor_lemmas & {"процесс", "поток", "ветвь"}
            )
            control = control or (
                passive
                and not actor
                and lexical_lemma
                in {
                    "передаваться",
                    "передаться",
                    "направляться",
                    "направиться",
                    "попадать",
                    "попасть",
                }
                and bool(
                    re.search(
                        r"\b(?:к|на|в|специалист\w*|руководител\w*)\b",
                        token.sent.text,
                        re.I,
                    )
                )
            )
            control = control or (
                lexical_lemma in {"попадать", "попасть"}
                and not recognized_subject
                and any(
                    c.dep_ in {"obl", "iobj"}
                    and any(t.dep_ == "case" for t in c.children)
                    for c in token.children
                )
            )
            epistemic = lexical_lemma in {
                "казаться",
                "предполагать",
                "думать",
                "помнить",
                "seem",
                "think",
                "suppose",
            }
            uncertain_actor = bool(
                re.search(
                    r"\b(?:кажется|возможно|наверное|не\s+уверен\w*|кто-то)\b",
                    token.sent.text,
                    re.I,
                )
            )
            if uncertain_actor:
                actor = None
            complements = []
            if not object_label:
                for child in token.children:
                    if child.dep_ not in {"obl", "iobj", "dative"}:
                        continue
                    phrase = sorted(
                        {
                            t.i: t
                            for t in [
                                *_nominal_tokens(child),
                                *[c for c in child.children if c.dep_ == "case"],
                            ]
                        }.values(),
                        key=lambda t: t.i,
                    )
                    complements.append(" ".join(t.text for t in phrase))
            records.append(
                {
                    "source_id": source_id,
                    "source_quote": token.sent.text.strip(),
                    "source_subject": source_subject,
                    "source_span": [token.idx, token.idx + len(token.text)],
                    "actor": actor,
                    "source_action": token.text,
                    "normalized_action": canonical_verb(
                        _morphology().parse(token.text)[0].normal_form
                        if re.search("[а-яА-ЯёЁ]", token.text)
                        else token.lemma_
                    ),
                    "normalized_object": " ".join(sorted(object_lemmas)) or None,
                    "object_label": object_label or None,
                    "executor_unspecified": (passive and actor is None)
                    or indefinite_personal,
                    "complement_label": " ".join(complements) or None,
                    "fact_status": "UNCERTAIN" if uncertain_actor else "CONFIRMED",
                    "object_heads": sorted(object_heads),
                    "negated": any(
                        t.lemma_.casefold() in {"не", "not", "never"}
                        for t in token.children
                    ),
                    "control_only": meta
                    or control
                    or control_start
                    or control_repeat
                    or declaration
                    or addressed_command,
                    "semantic_type": "fact"
                    if meta or control or epistemic
                    else "trigger"
                    if (lifecycle or control_start)
                    and token.lemma_.casefold() in {"начинаться", "start", "begin"}
                    else "outcome"
                    if lifecycle
                    else "loop"
                    if control_repeat
                    else "state"
                    if need_state or modal or state
                    else "condition"
                    if condition_state
                    else "fact"
                    if declaration
                    or relation
                    or question
                    or lexical_nonverb
                    or addressed_command
                    else "action",
                    "applicable": not (
                        meta
                        or control
                        or epistemic
                        or lifecycle
                        or control_start
                        or control_repeat
                        or declaration
                        or condition_state
                        or modal
                        or state
                        or relation
                        or need_state
                        or question
                        or lexical_nonverb
                        or addressed_command
                    ),
                }
            )
        for sentence in doc.sents:
            if re.fullmatch(r"\s*PII_\w+\s*", sentence.text) and any(
                r["source_id"] == source_id and r.get("normalized_action")
                for r in records
            ):
                # NLP can split a privacy placeholder from its predicate.
                # The placeholder itself is never an additional business action.
                continue
            classified = any(
                r["source_id"] == source_id
                and sentence.start_char <= r["source_span"][0] < sentence.end_char
                for r in records
            )
            if (
                not classified
                and not source_id.startswith("answer_")
                and sentence.root.pos_ in {"NOUN", "PROPN"}
            ):
                context_only = bool(
                    re.match(
                        r"\s*(?:участники|исполнители|роли|participants|actors|roles)\s*:",
                        sentence.text,
                        re.I,
                    )
                    or sentence.root.lemma_.casefold()
                    in {"исполнитель", "участник", "роль"}
                    and any(t.lower_ == "это" for t in sentence)
                    or re.search(r"\b(?:нет|no|without)\b", sentence.text, re.I)
                    or sentence.text.rstrip().endswith("?")
                    or _lemmas(sentence.text, {"NOUN", "PROPN", "ADJ"})
                    in known_role_phrases
                )
                records.append(
                    {
                        "source_id": source_id,
                        "source_quote": sentence.text.strip(),
                        "source_span": [sentence.start_char, sentence.end_char],
                        "actor": None,
                        "source_action": "",
                        "normalized_action": None,
                        "normalized_object": None,
                        "semantic_type": "fact" if context_only else "action",
                        "applicable": not context_only,
                        "uncertain": True,
                    }
                )
    for row in records:
        row["action_id"] = (
            "a_"
            + hashlib.sha256(
                (
                    row["source_id"] + ":" + ":".join(map(str, row["source_span"]))
                ).encode()
            ).hexdigest()[:20]
        )
    return records


def source_action_label(row):
    """Use source object order and case, never alphabetically sorted lemmas."""
    action = row.get("normalized_action") or row.get("source_action") or ""
    if row.get("executor_unspecified") and (row.get("source_action") or "").endswith(
        ("ся", "сь")
    ):
        # A passive task can keep the user's grammatical statement until its
        # executor is known, without changing the predicate's voice/meaning.
        return " ".join(
            filter(None, [row.get("object_label"), row.get("source_action")])
        ).strip()
    return " ".join(
        filter(
            None,
            [
                action,
                row.get("object_label")
                or row.get("normalized_object")
                or row.get("complement_label"),
            ],
        )
    ).strip()


def repeated_action_matches(row, original):
    """Corroborate a same-action reference without accepting similar objects."""
    from .verb_forms import NOMINAL_ACTIONS

    quote = row["source_quote"]
    if not re.search(
        r"\b(?:снова|повтор\w*|ещ[её]\s+раз|again|once\s+more)\b", quote, re.I
    ):
        return False
    objects = set((row.get("normalized_object") or "").split()) - {
        "same",
        "тот",
        "этот",
        "же",
    }
    original_objects = set((original.get("normalized_object") or "").split()) - {
        "same",
        "тот",
        "этот",
        "же",
    }
    review_alias = {"check": "review", "review": "review"}
    action = review_alias.get(
        row.get("normalized_action"), row.get("normalized_action")
    )
    prior = review_alias.get(
        original.get("normalized_action"), original.get("normalized_action")
    )
    if action == prior and objects and objects == original_objects:
        return True
    if row.get("normalized_action") not in {
        "выполнить",
        "повторять",
        "провести",
        "сделать",
    } or not re.search(r"\b(?:т[уаое]|те|той|того|тех|тот)\s+же\b", quote, re.I):
        return False
    nouns = set(row.get("object_heads") or [])
    nominal_verbs = {NOMINAL_ACTIONS[n] for n in nouns if n in NOMINAL_ACTIONS}
    return original.get("normalized_action") in nominal_verbs


def _object_matches(row, nouns):
    heads = set(row.get("object_heads") or [])
    if heads:
        return heads <= nouns
    return (
        not row.get("normalized_object")
        or not nouns
        or bool(set(row["normalized_object"].split()) & nouns)
    )


def bind_source_actions(reqs, sources):
    """Bind only unique lexical/object matches; never take the first candidate.

    Model-supplied IDs are independently corroborated. Exact citations alone
    cannot certify an action whose verb/object differs from the source.
    """
    from ..contracts import supported

    inventory = source_actions(
        sources,
        reqs.participants + [r.actor for r in reqs.items if r.actor],
        [r.quote for r in reqs.items if r.kind in {"choice", "parallel", "loop"}],
    )
    by_id = {row["action_id"]: row for row in inventory}
    result = []
    for r in reqs.items:
        if r.kind != "action":
            result.append(r)
            continue
        verbs = _lemmas(r.text, {"VERB"})
        nouns = _lemmas(r.text, {"NOUN", "PROPN", "ADJ"})
        words = set(re.findall(r"\w+", r.text.casefold()))
        negated = bool(re.search(r"\b(?:не|not|never)\b", r.text, re.I))
        matches = [
            row
            for row in inventory
            if row["applicable"]
            and (
                row.get("normalized_action") in verbs
                or not re.search("[а-яА-ЯёЁ]", r.text)
                and row.get("normalized_action") in words
            )
            and row.get("negated", False) == negated
            and row["source_id"] == r.source_id
            and (
                supported(r.quote, row["source_quote"])
                or supported(row["source_quote"], r.quote)
            )
            and _object_matches(row, nouns)
        ]
        claimed = [by_id[key] for key in r.source_action_ids if key in by_id]
        if r.source_action_ids and (
            len(claimed) != len(r.source_action_ids)
            or any(row not in matches for row in claimed)
        ):
            raise ValueError("SOURCE_ACTION_BINDING_INVALID")
        ids = r.source_action_ids or (
            [matches[0]["action_id"]] if len(matches) == 1 else []
        )
        result.append(r.model_copy(update={"source_action_ids": ids}))
    return reqs.model_copy(update={"items": result})


def aggregation_supported(node, reqs, plan):
    """Explicit evidence is needed for every constituent of one business stage."""
    by_id = {r.id: r for r in reqs.items}
    refs = [
        by_id[rid]
        for rid in node.requirement_ids
        if rid in by_id and by_id[rid].kind == "action"
    ]
    originals = {r.repeat_of or r.id for r in refs}
    if len(originals) <= 1:
        return True
    sequence = [r.id for r in reqs.items if r.kind == "action" and not r.repeat_of]
    positions = sorted(sequence.index(rid) for rid in originals if rid in sequence)
    if positions and positions[-1] - positions[0] + 1 != len(positions):
        return False
    from ..contracts import supported

    if any(
        plan.actor_aliases.get(r.actor, r.actor) != node.actor for r in refs if r.actor
    ):
        return False
    # Evidence for unconditional work cannot absorb a conditioned alternative,
    # and opposite alternatives must never become a single common activity.
    from .outline_reconciliation import source_guard

    guards = {source_guard(r.quote) for r in refs if not r.repeat_of}
    if len(guards) > 1:
        return False
    if any(
        r.kind in {"parallel", "choice", "loop"} and len(originals & set(r.refs)) > 1
        for r in reqs.items
    ):
        return False
    return all(
        r.id in node.action_evidence
        and supported(node.action_evidence[r.id], r.quote)
        and _lemmas(r.text, {"VERB"}) & _lemmas(node.action_evidence[r.id], {"VERB"})
        and _lemmas(r.text, {"VERB"})
        & _lemmas(node.name + " " + (node.documentation or ""), {"VERB"})
        for r in refs
    )


def coverage_report(plan: ProcessPlan, reqs, graph=None, sources=None):
    from ..contracts import supported

    records = []
    actions = [r for r in reqs.items if r.kind == "action"]
    owners = {
        r.id: [
            n for n in plan.nodes if r.id in n.requirement_ids and n.kind in ACTIVITIES
        ]
        for r in actions
    }
    verbs = {r.id: _lemmas(r.text, {"VERB"}) for r in actions}
    words = {
        r.id: set(re.findall(r"\w+", r.text.casefold().replace("ё", "е")))
        for r in actions
    }
    nouns = {r.id: _lemmas(r.text, {"NOUN", "PROPN", "ADJ"}) for r in actions}
    matched = set()
    actor_targets = [
        (
            _lemmas(role, {"NOUN", "PROPN", "ADJ"}),
            _lemmas(plan.actor_aliases.get(role, role), {"NOUN", "PROPN", "ADJ"}),
        )
        for role in sorted(
            {
                *reqs.participants,
                *plan.actor_aliases,
                *(a.actor for a in actions if a.actor),
            }
        )
    ]

    def record(r, source=None, partial=False):
        nodes = owners.get(r.id, [])
        category = "missing_action"
        source_actor = (
            _lemmas(source["actor"], {"NOUN", "PROPN", "ADJ"})
            if source and source["actor"]
            else set()
        )
        for role, lane in plan.actor_aliases.items():
            if source_actor and source_actor == _lemmas(role, {"NOUN", "PROPN", "ADJ"}):
                source_actor = _lemmas(lane, {"NOUN", "PROPN", "ADJ"})
                break
        expected_name = (
            plan.actor_aliases.get(r.actor, r.actor)
            if r.actor
            else nodes[0].actor
            if len(nodes) == 1
            else None
        )
        expected_actor = (
            _lemmas(expected_name, {"NOUN", "PROPN", "ADJ"}) if expected_name else set()
        )
        # A shortened role is safe only when it identifies one stated role.
        compatible = {
            frozenset(target)
            for role, target in actor_targets
            if source_actor and source_actor <= role
        }
        if len(compatible) == 1:
            source_actor = set(next(iter(compatible)))
        if not nodes:
            status, reason = "NOT_COVERED", "Action has no activity mapping"
        elif r.actor and any(
            n.actor != plan.actor_aliases.get(r.actor, r.actor) for n in nodes
        ):
            status, reason = "PARTIALLY_COVERED", "Actor mapping is unconfirmed"
            category = "wrong_actor"
        elif source_actor and source_actor != expected_actor:
            status, reason = (
                "PARTIALLY_COVERED",
                "Не удалось подтвердить соответствие исполнителя исходному действию",
            )
            category = "wrong_actor"
        elif any(not aggregation_supported(n, reqs, plan) for n in nodes):
            status, reason = (
                "PARTIALLY_COVERED",
                "Aggregated activity lacks evidence for every explicit action",
            )
        elif partial:
            status, reason = (
                "PARTIALLY_COVERED",
                "Не удалось подтвердить лексическое соответствие действия источнику",
            )
        else:
            status, reason = "COVERED", "Explicit action is bound to an activity"
        node_ids = [n.id for n in nodes]
        graph_ids = (
            [graph.source_node_ids[x] for x in node_ids if x in graph.source_node_ids]
            if graph
            else []
        )
        row = {
            "requirement_id": r.id,
            "source_id": r.source_id,
            "source_quote": r.quote,
            "source_span": None,
            "actor": r.actor,
            "normalized_action": " ".join(sorted(verbs[r.id])) or r.text,
            "normalized_object": " ".join(sorted(nouns[r.id])) or None,
            "plan_nodes": node_ids,
            "graph_nodes": graph_ids,
            "bpmn_elements": graph_ids,
            "status": status,
            "reason": reason,
        }
        row.update(
            source_requirement_ids=[r.id],
            source_action_ids=list(r.source_action_ids),
            semantic_node_ids=list(
                dict.fromkeys(n.semantic_stage_id for n in nodes if n.semantic_stage_id)
            ),
            actor_id=r.actor_id,
        )
        row["category"] = category if status != "COVERED" else None
        if source:
            row.update({k: v for k, v in source.items() if k != "applicable"})
        return row

    if sources:
        actors = [
            *reqs.participants,
            *(r.actor for r in actions if r.actor),
            *plan.actor_aliases,
        ]
        relation_quotes = [
            r.quote for r in reqs.items if r.kind in {"parallel", "loop", "choice"}
        ]
        relation_quotes.extend(
            sources[sid]
            for r in reqs.items
            if r.kind in {"parallel", "loop", "choice"}
            for sid in r.source_ids
            if sid in sources
        )
        inventory = source_actions(sources, actors, relation_quotes)
        # Reserve exact matches before handling unresolved candidates, so an
        # unmatched predicate cannot consume another predicate's requirement.
        candidates = {}
        for source in inventory:
            eligible = [
                r
                for r in actions
                if (
                    supported(r.quote, source["source_quote"])
                    or supported(source["source_quote"], r.quote)
                )
            ]
            candidates[source["action_id"]] = [
                r
                for r in eligible
                if (
                    not r.source_action_ids
                    or source["action_id"] in r.source_action_ids
                )
                and (
                    source.get("normalized_action") in verbs[r.id]
                    or source["source_action"].casefold().replace("ё", "е")
                    in words[r.id]
                    or not re.search("[а-яА-ЯёЁ]", r.text)
                    and source.get("normalized_action") in words[r.id]
                )
                and (
                    source["action_id"] in r.source_action_ids
                    or source.get("negated", False)
                    == bool(re.search(r"\b(?:не|not|never)\b", r.text, re.I))
                )
                and _object_matches(source, nouns[r.id])
            ]
            group = candidates[source["action_id"]]
            if len(group) > 1:

                def score(r):
                    expected = _lemmas(
                        plan.actor_aliases.get(r.actor, r.actor) or "",
                        {"NOUN", "PROPN", "ADJ"},
                    )
                    actual = _lemmas(
                        source.get("actor") or "", {"NOUN", "PROPN", "ADJ"}
                    )
                    actor_score = 2 if actual and actual <= expected else 0
                    return actor_score, len(
                        set((source.get("normalized_object") or "").split())
                        & nouns[r.id]
                    )

                best = max(map(score, group))
                candidates[source["action_id"]] = [r for r in group if score(r) == best]
        reserved = {r.id for group in candidates.values() for r in group}
        for source in inventory:
            if not source["applicable"]:
                records.append(
                    {
                        **{k: v for k, v in source.items() if k != "applicable"},
                        "requirement_id": None,
                        "plan_nodes": [],
                        "graph_nodes": [],
                        "bpmn_elements": [],
                        "status": "NOT_APPLICABLE",
                        "reason": "Control statement or condition, not explicit participant work",
                    }
                )
                continue
            eligible = [
                r
                for r in actions
                if r.id not in matched
                and r.id not in reserved
                and (
                    supported(r.quote, source["source_quote"])
                    or supported(source["source_quote"], r.quote)
                )
            ]
            exact = [
                r
                for r in candidates[source["action_id"]]
                if r.id not in matched
                or source["action_id"] in r.source_action_ids
                or len(verbs[r.id]) > 1
            ]
            if len(exact) == 1:
                r = exact[0]
                matched.add(r.id)
                records.append(record(r, source))
            elif len(eligible) == 1 and not source.get("uncertain"):
                r = eligible[0]
                matched.add(r.id)
                records.append(record(r, source, partial=True))
            else:
                records.append(
                    {
                        **{k: v for k, v in source.items() if k != "applicable"},
                        "requirement_id": None,
                        "plan_nodes": [],
                        "graph_nodes": [],
                        "bpmn_elements": [],
                        "status": "PARTIALLY_COVERED"
                        if source.get("uncertain")
                        else "NOT_COVERED",
                        "reason": "Не удалось подтвердить классификацию именной фразы источника"
                        if source.get("uncertain")
                        else "Explicit source action has no matching action requirement",
                    }
                )
    records.extend(record(r) for r in actions if r.id not in matched)
    relations = [
        {
            "source_requirement_id": row["requirement_id"],
            "source_action_id": row.get("action_id"),
            "semantic_node_id": node.semantic_stage_id,
            "plan_node_id": node.id,
            "bpmn_element_id": graph.source_node_ids.get(node.id) if graph else None,
            "status": row["status"],
        }
        for row in records
        if row.get("requirement_id")
        for node in owners.get(row["requirement_id"], [])
    ]
    return {
        "version": 2,
        "records": records,
        "relations": relations,
        "source_span_basis": "Supplied source sentences before PII restoration",
        "complete": all(
            row["status"] in {"COVERED", "NOT_APPLICABLE"} for row in records
        ),
        "scope": "Explicit verbal actions and typed bindings; unclassified nominal statements remain unconfirmed; implicit work is not proven",
    }


def coverage_findings(report, include_partial=True):
    from ..contracts import Finding

    return [
        Finding(
            kind=row.get("category") or "missing_action"
            if row["requirement_id"]
            else "missing_requirement",
            explanation=row["reason"]
            if row["requirement_id"]
            else row["reason"]
            + ": «"
            + (
                " ".join(
                    filter(
                        None, [row.get("source_action"), row.get("normalized_object")]
                    )
                )
                or row["source_quote"]
            )
            + "»",
            requirement_ids=[row["requirement_id"]] if row["requirement_id"] else [],
            node_ids=row["plan_nodes"],
            quote=row["source_quote"],
            source_id=row["source_id"],
        )
        for row in report["records"]
        if (
            row["status"] == "NOT_COVERED"
            or include_partial
            and row["status"] == "PARTIALLY_COVERED"
        )
        and row["source_quote"]
    ]
