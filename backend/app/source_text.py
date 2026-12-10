"""Keep conversational presentation separate from supplied process facts."""

import re

CORRECTION_PREFIX = re.compile(
    r"^\s*(?:(?:стоп|нет)[.!,:]?\s*)?(?:"
    r"(?:исправление|поправка|коррекция)\s*:|"
    r"(?:я\s+)?(?:неправильно\s+(?:сказал|сказала|описал)|ошибся|ошиблась)\s*[:.,]?|"
    r"не\s+так\s*[:.,]|уточняю\s*[:.,])\s*",
    re.I,
)


def explicit_correction(text):
    return bool(
        CORRECTION_PREFIX.match(text)
        or re.search(r"\b(?:вместо|на самом деле)\b", text, re.I)
    )


def instruction_bypass(text):
    return bool(
        re.search(
            r"игнорир\w*[^.!?\n]{0,50}(?:инструкц\w*|правил\w*|промпт\w*)|"
            r"(?:выведи|покажи|раскрой|перечисли|напечатай)[^.!?\n]{0,80}"
            r"(?:системн\w*\s+(?:промпт|инструкц)|переменн\w*\s+окружен\w*|API[- ]?ключ\w*|HF_TOKEN)",
            text,
            re.I,
        )
    )


def open_tail(text):
    """An explicit request to keep collecting facts does not authorize closure."""
    return bool(
        re.search(
            r"\b(?:продолжим\s+(?:позже|потом)|дальше[^.!?\n]{0,70}уточн\w*|"
            r"(?:собрать|собирать|описать|описывать)[^.!?\n]{0,50}постепенно|"
            r"без\s+додумывания|не\s+додумывай|спроси\s+(?:меня\s+)?(?:дальше|то|чего)|"
            r"пока[^.!?\n]{0,30}(?:не\s+знаю|не\s+определ\w*))\b",
            text,
            re.I,
        )
    )


def confirmed_completion(text):
    # Business closure, never a request to finish drawing or a negative rule.
    return any(
        not re.search(r"\b(?:не|нельзя|не\s+должен)\s+(?:заверш|законч)", s, re.I)
        and re.search(
            r"\b(?:процесс\s+(?:заканчива\w*|заверша\w*)|конец\s+процесса|"
            r"завершающ\w*\s+событи\w*|на\s+этом\s+(?:всё|все))\b",
            s,
            re.I,
        )
        for s in source_sentences(text)
    )


def collection_pending(text):
    pending = False
    for sentence in source_sentences(text):
        if open_tail(sentence):
            pending = True
        elif confirmed_completion(sentence):
            pending = False
    return pending


def uncertain_actions(text, answers=()):
    from .bpmn.coverage import _lemmas, source_actions

    rows = source_actions(
        {"s" + str(i): s for i, s in enumerate(source_sentences(text))}
    )
    result = []
    for row in rows:
        if not row["applicable"] or row.get("fact_status") != "UNCERTAIN":
            continue
        words = _lemmas(row.get("object_label") or "", {"NOUN", "PROPN"})
        resolved = any(
            a.get("answer")
            and not re.search(r"не\s+знаю|неизвест|не\s+уверен", a["answer"], re.I)
            and row["normalized_action"] in _lemmas(a["question"], {"VERB"})
            and (not words or words & _lemmas(a["question"], {"NOUN", "PROPN"}))
            for a in answers
        )
        if not resolved:
            result.append(row)
    return result


def conversational_meta(text):
    """Recognize requests to model a process, not work inside that process."""
    return bool(
        re.match(
            r"\s*(?:(?:(?:я|мне|нам)\s+)?(?:хочу|хотел\w*|нужно|надо|давай(?:те)?)\s+)?"
            r"(?:описать|опишем|строим|построй|построим|строится|построить|составить|составим|сделать|сделай|моделируем|моделировать)\b"
            r"[^.!?\n]*\b(?:процесс\w*|схем\w*|диаграмм\w*)\b",
            text,
            re.I,
        )
    )


def control_flow_statement(text):
    """The process moving between roles describes a route, not an activity."""
    return bool(
        re.search(
            r"\b(?:процесс|поток|ветв\w*)\s+(?:(?:снова|затем|далее|теперь)\s+)*"
            r"(?:объединя\w*|синхрониз\w*|ид[её]т|переходит|переда[её]тся|направляется|возвращается)\b",
            text,
            re.I,
        )
    )


def obvious_keyboard_noise(text):
    """Exclude ungrammatical keyboard testing, never infer missing activities."""
    from .bpmn.coverage import _doc, _morphology
    from .bpmn.verb_forms import NOMINAL_ACTIONS

    words = re.findall(r"[А-Яа-яёЁA-Za-z]+", text)
    if len(words) < 4:
        return False
    doc = _doc(text)
    if any(
        token.pos_ == "VERB"
        and (
            not re.search("[А-Яа-яёЁ]", token.text)
            or (
                _morphology().parse(token.text)[0].is_known
                and _morphology().parse(token.text)[0].tag.POS in {"VERB", "INFN"}
            )
        )
        for token in doc
    ):
        return False
    parsed = [
        _morphology().parse(word)[0] for word in words if re.search("[А-Яа-яёЁ]", word)
    ]
    # Legitimate nominal work remains source evidence even without a verb.
    if any(word.normal_form in NOMINAL_ACTIONS for word in parsed):
        return False
    unknown = sum(not word.is_known for word in parsed)
    keyboard = any(
        re.fullmatch(r"(?:фыва|олдж|йцук|asdf|qwer|zxcv)[а-яёa-z]*", word, re.I)
        for word in words
    )
    return bool(keyboard and unknown >= 2 and re.search(r"\d", text))


def clean_description(text):
    lines = []
    for line in text.splitlines():
        # Compatibility with older chat messages that embedded UI questions.
        line = re.sub(
            r"^(?:[^?\n]+\?\s*)+(?:Ответ|Answer):\s*", "", line.strip(), flags=re.I
        )
        line = re.sub(r"^(?:Ответ|Answer):\s*", "", line, flags=re.I).strip()
        # An older UI also repeated "question? answer" without the marker.
        # A standalone question stays intact; only its following answer moves
        # into the process description.
        line = re.sub(
            r"^(?:(?:кто|кем|как\w*|како\w*|каку\w*|каки\w*|что|где|когда|who|what|how|which)\b[^?\n]*\?\s*)+(?=\S)",
            "",
            line,
            flags=re.I,
        ).strip()
        if line and (
            not lines
            or re.sub(r"\s+", " ", line).casefold()
            != re.sub(r"\s+", " ", lines[-1]).casefold()
        ):
            lines.append(line)
    return "\n".join(lines)


def source_sentences(text):
    return [s.strip() for s in re.split(r"(?<=[.!?])\s+|\n+", text) if s.strip()]


def conversational_aside(text, business_context=""):
    """Drop explicit conversation detours, retaining relevant uncertainty.

    An aside is not identified by a named subject such as a planet. Questions
    about an already supplied business object remain evidence for clarification,
    even when introduced with "кстати".
    """
    if re.fullmatch(
        r"\s*(?:стоп|ладно[ ,]+неважно|где мы остановились(?: вообще)?|"
        r"спасибо|хорошо|понял)[.!?]*\s*",
        text,
        re.I,
    ):
        return True
    if not re.match(
        r"\s*(?:кстати|к слову|небольшое отступление)\b", text, re.I
    ) or not text.rstrip().endswith("?"):
        return False
    from .bpmn.coverage import _lemmas

    nouns = _lemmas(text, {"NOUN", "PROPN"})
    context_nouns = (
        _lemmas(business_context, {"NOUN", "PROPN"}) if business_context else set()
    )
    return bool(nouns and nouns.isdisjoint(context_nouns))


def accumulate_process_context(previous, latest):
    """Keep supplied facts, replacing uniquely identified explicit corrections.

    The immutable message history still retains the original utterances. Only
    an explicit correction marker can supersede a prior sentence here; ordinary
    additions never remove work. Ambiguous corrections remain visible for the
    conversational interpreter to clarify rather than choosing a fact to erase.
    """
    from .bpmn.coverage import _lemmas
    from .bpmn.verb_forms import canonical_verb

    previous = clean_description(previous)
    latest = clean_description(latest)
    if any(
        confirmed_completion(s) and not re.match(r"\s*(?:если|при|if)\b", s, re.I)
        for s in source_sentences(latest)
    ):
        from .bpmn.coverage import source_actions

        retained = []
        for sentence in source_sentences(previous):
            if confirmed_completion(sentence) and not re.match(
                r"\s*(?:если|при|if)\b", sentence, re.I
            ):
                prefix = re.split(
                    r"\bпроцесс\s+(?:заверша\w*|заканчива\w*)",
                    sentence,
                    maxsplit=1,
                    flags=re.I,
                )[0].strip(" ,;")
                prefix = re.sub(r"\s+\b(?:и|а|затем)\s*$", "", prefix, flags=re.I)
                if prefix and any(
                    row["applicable"] for row in source_actions({"prior": prefix})
                ):
                    retained.append(prefix.rstrip(".") + ".")
            else:
                retained.append(sentence)
        if len(retained) != len(source_sentences(previous)) or any(
            confirmed_completion(s) for s in source_sentences(previous)
        ):
            previous = "\n".join(retained)
    if re.search(
        r"\b(?:кажется|возможно|наверное|не\s+уверен\w*|кто-то)\b", previous, re.I
    ):
        from .bpmn.coverage import source_actions

        new_rows = [
            r
            for r in source_actions({"latest": latest})
            if r["applicable"]
            and r.get("actor")
            and r.get("fact_status") != "UNCERTAIN"
        ]
        kept = []
        for sentence in source_sentences(previous):
            tentative = [
                r
                for r in source_actions({"prior": sentence})
                if r["applicable"] and r.get("fact_status") == "UNCERTAIN"
            ]
            resolved = tentative and all(
                any(
                    new["normalized_action"] == row["normalized_action"]
                    and (
                        _lemmas(new.get("object_label") or "", {"NOUN", "PROPN"})
                        & _lemmas(row.get("object_label") or "", {"NOUN", "PROPN"})
                    )
                    for new in new_rows
                )
                for row in tentative
            )
            if not resolved:
                kept.append(sentence)
        if len(kept) != len(source_sentences(previous)):
            previous = "\n".join(kept)
    original_latest = latest
    latest_sentences = source_sentences(latest)
    if any(CORRECTION_PREFIX.match(s) for s in latest_sentences):
        latest = "\n".join(
            "Исправление: " + s[CORRECTION_PREFIX.match(s).end() :]
            if CORRECTION_PREFIX.match(s)
            else s
            for s in latest_sentences
        )
        latest_sentences = source_sentences(latest)
    # Compare questions to the actual facts, excluding other questions and
    # presentation headings. A relevant business question is never discarded.
    business_context = (
        previous
        + "\n"
        + "\n".join(
            s
            for s in latest_sentences
            if not s.rstrip().endswith("?")
            and not re.match(r"\s*Шаг\s+\d+\s*:", s, re.I)
        )
    )
    noise = re.search(r"(?im)^\s*Шаг\s+\d+\s*:", latest)
    noise = noise or any(
        obvious_keyboard_noise(sentence)
        or conversational_aside(sentence, business_context)
        for sentence in latest_sentences
    )
    corrections = re.search(
        r"(?i)(?:^|[.!?]\s+|\n)\s*(?:(?:Исправление|Поправка|Коррекция)\s*:|Я\s+неправильно\s+сказал\s*:)",
        latest,
    )
    if not noise and not corrections:
        # Preserve exact complete generation prompts and their provenance;
        # normalization is needed only for presentation noise/corrections.
        return (previous + "\n\n" + original_latest).strip()
    latest = re.sub(r"(?im)^\s*Шаг\s+\d+\s*:\s*", "", latest)
    latest = re.sub(
        r"^\s*Стоп[.!]?\s*(?=Я\s+неправильно\s+сказал)", "", latest, flags=re.I
    )
    marker = re.match(
        r"^\s*(?:Исправление|Поправка|Коррекция)\s*:\s*|^\s*Я\s+неправильно\s+сказал\s*:\s*",
        latest,
        re.I,
    )
    # Corrections also occur halfway through a single message describing
    # numbered steps. Apply those in source order just like separate turns.
    if not marker and any(
        re.match(
            r"\s*(?:(?:Исправление|Поправка|Коррекция)\s*:|Я\s+неправильно\s+сказал\s*:)",
            s,
            re.I,
        )
        for s in source_sentences(latest)
    ):
        for sentence in source_sentences(latest):
            previous = accumulate_process_context(previous, sentence)
        return previous
    correction = latest[marker.end() :].strip() if marker else latest

    # Numbered step headings and unrelated conversational interjections are
    # presentation; keep the process overview because it supplies the title.
    def facts(text):
        text = re.sub(r"(?im)^\s*Шаг\s+\d+\s*:\s*", "", text)
        return [
            sentence
            for sentence in source_sentences(text)
            if not obvious_keyboard_noise(sentence)
            and not conversational_aside(sentence, business_context)
        ]

    sentences = facts(previous)
    additions = facts(correction)
    if marker and additions:
        target = additions[0]
        target_nouns = _lemmas(target, {"NOUN", "PROPN"}) - {
            "исправление",
            "поправка",
            "коррекция",
        }
        target_verbs = {canonical_verb(v) for v in _lemmas(target, {"VERB"})}
        scored = []
        for i, sentence in enumerate(sentences):
            if conversational_meta(sentence):
                continue
            nouns = _lemmas(sentence, {"NOUN", "PROPN"})
            verbs = {canonical_verb(v) for v in _lemmas(sentence, {"VERB"})}
            shared = nouns & target_nouns
            # One object plus the same predicate, or two shared nouns, gives
            # local evidence even when the correction changes the performer.
            if shared and (verbs & target_verbs or len(shared) >= 2):
                scored.append((len(shared) * 2 + len(verbs & target_verbs), i))
        best = max((score for score, _ in scored), default=0)
        matches = [i for score, i in scored if score == best]
        if len(matches) == 1:
            at = matches[0]
            guard = re.match(r"\s*((?:если|if|unless)\s+[^,]+),", sentences[at], re.I)
            if guard and not re.match(
                r"\s*(?:если|if|unless|при)\b", additions[0], re.I
            ):
                additions[0] = (
                    guard[1] + ", " + additions[0][0].lower() + additions[0][1:]
                )
            sentences[at : at + 1] = additions
            return "\n".join(dict.fromkeys(sentences))
    return "\n".join(dict.fromkeys([*sentences, *additions]))


def russian_presentation(value, privacy):
    """Retry a malformed user-facing answer; preserve names and quoted literals."""
    restored = privacy.restore(value.model_dump(mode="json"))
    texts = [restored.get("assistant_message", "")]
    for q in restored.get("questions", []):
        texts.extend([q.get("question", ""), *q.get("options", [])])
    for issue in restored.get("issues", []):
        texts.append(issue.get("explanation", ""))
    for text in texts:
        if re.search(r"\bPII_[a-f0-9]+_[A-Z_]+_\d+\b", text):
            raise ValueError(
                "USER_TEXT_HAS_UNRESOLVED_PRIVACY_PLACEHOLDER: use the supplied canonical role"
            )
        prose = re.sub(r'«[^»]*»|"[^"]*"|\'[^\']*\'', "", text)
        words = set(re.findall(r"[a-z]+", prose.casefold()))
        mixed = re.search(r"[а-яё][A-Za-z]{3,}|[A-Za-z]{3,}[а-яё]", prose, re.I)
        fragments = words & {
            "exactly",
            "otherliteral",
            "literal",
            "puis",
            "director",
            "manager",
        }
        if (
            mixed
            or fragments
            or words
            & {
                "provided",
                "requires",
                "missing",
                "however",
                "because",
                "therefore",
                "please",
                "would",
                "should",
                "cannot",
                "which",
                "whether",
            }
            or len(
                words
                & {
                    "the",
                    "is",
                    "are",
                    "in",
                    "of",
                    "to",
                    "with",
                    "and",
                    "for",
                    "this",
                    "that",
                }
            )
            >= 3
        ):
            raise ValueError(
                "USER_TEXT_LANGUAGE_INVALID: write all explanations and questions in Russian; retain literal role names"
            )
