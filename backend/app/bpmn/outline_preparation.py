"""Resolve actors, source-action claims and repeated work before allocating nodes.

Rules here may reconcile explicit source evidence. They never construct a graph.
"""

import hashlib
import re
from dataclasses import dataclass
from typing import Callable

from .coverage import (
    _lemmas,
    repeated_action_matches,
    source_action_label,
    source_actions,
)
from .outline_models import (
    OutlineBlock,
    OutlineCompileError,
    ProcessOutline,
    SemanticStage,
)


@dataclass
class PreparedOutline:
    all_blocks: list[OutlineBlock]
    outline: ProcessOutline
    pending_tail: bool
    participants: list[str]
    actors: dict[str, str]
    aliases: dict[str, str]
    warnings: list[dict]
    inventory: list[dict]
    stages: dict[str, SemanticStage]
    stage_actors: dict[str, str | None]
    claims: dict[str, list[str]]
    repeated_links: dict[str, str]
    rework_prefix: dict[int, list[OutlineBlock]]
    actor: Callable
    quote: Callable
    warn: Callable
    control_blocks: Callable
    by_action: dict[str, dict]


def prepare_outline(
    outline: ProcessOutline, sources: dict[str, str], restore
) -> PreparedOutline:
    from ..source_text import collection_pending

    if not outline.process:
        raise OutlineCompileError("NO_PROCESS")
    pending_tail = collection_pending(
        restore(sources.get("description") or "\n".join(sources.values()))
    )
    participants = list(dict.fromkeys(restore(p).strip() for p in outline.participants))
    # Preserve spelling/prepositions of explicitly declared roles. A shortened
    # role is expanded only when exactly one declaration matches its lemmas.
    declarations = []
    for sid, text in sources.items():
        if sid == "description":
            continue
        match = re.match(
            r"\s*(?:В процессе участвуют|Участвуют|Участники\s*:|Participants\s*:)\s*(.+?)[.]?$",
            restore(text),
            re.I,
        )
        if match:
            declarations.extend(
                x.strip().rstrip(".")
                for x in re.split(r",\s*|\s+(?:и|and)\s+", match[1])
                if x.strip()
            )
    canonical = []
    for participant in participants:
        words = _lemmas(participant, {"NOUN", "PROPN", "ADJ"})
        exact = [d for d in declarations if d.casefold() == participant.casefold()]
        matches = exact or [
            d
            for d in declarations
            if words and words <= _lemmas(d, {"NOUN", "PROPN", "ADJ"})
        ]
        canonical.append(matches[0] if len(matches) == 1 else participant)
    participants = list(dict.fromkeys(canonical))
    actors = {
        name: "p_" + hashlib.sha256(name.casefold().encode()).hexdigest()[:16]
        for name in participants
    }
    aliases = {}
    warnings = []

    def warn(kind, explanation, source_ids=(), nodes=()):
        quote = next(
            (sources[x] for x in source_ids if x in sources),
            next(iter(sources.values()), ""),
        )
        warnings.append(
            dict(
                kind=kind,
                explanation=explanation,
                requirement_ids=[],
                node_ids=list(nodes),
                quote=quote,
                source_id=next((x for x in source_ids if x in sources), "description"),
                confirmation="unconfirmed",
            )
        )

    def actor(value):
        if value is None:
            return None
        original = value
        value = restore(value).strip()
        exact = [p for p in participants if p.casefold() == value.casefold()]
        words = _lemmas(value, {"NOUN", "PROPN", "ADJ"})
        matches = exact or [
            p
            for p in participants
            if words and words <= _lemmas(p, {"NOUN", "PROPN", "ADJ"})
        ]
        if len(matches) == 1:
            aliases[original] = matches[0]
            if value != matches[0]:
                aliases[value] = matches[0]
            return matches[0]
        return None

    def quote(ids, fallback=None):
        found = [sources[sid] for sid in ids if sid in sources]
        if not found:
            if fallback:
                return fallback
            raise OutlineCompileError("UNKNOWN_MANDATORY_SOURCE")
        return found[0]

    def control_blocks(blocks):
        for block in blocks:
            yield block
            yield from control_blocks(block.blocks)
            for branch in block.branches:
                yield from control_blocks(branch.blocks)

    all_blocks = list(control_blocks(outline.blocks))
    relation_quotes = [
        sources[sid]
        for b in all_blocks
        if b.kind in {"decision", "parallel", "repeat"}
        for sid in b.source_ids
        if sid in sources
    ]
    source_aliases = {
        token
        for text in sources.values()
        for token in re.findall(r"PII_\w+", text)
        if actor(token)
    }
    inventory = source_actions(
        sources,
        [
            *participants,
            *outline.participants,
            *(s.actor for s in outline.stages if s.actor and actor(s.actor)),
            *source_aliases,
        ],
        relation_quotes,
    )
    from ..privacy import common_role

    for row in inventory:
        owner = restore(row.get("actor") or "").strip()
        if (
            row["applicable"]
            and row.get("fact_status") != "UNCERTAIN"
            and owner
            and common_role(owner)
            and actor(owner) is None
        ):
            participants.append(owner)
            actors[owner] = (
                "p_" + hashlib.sha256(owner.casefold().encode()).hexdigest()[:16]
            )
    # Explicit short actor answers can resolve a tentative role without
    # promoting the earlier hedge. The immutable question is the binding.
    for sid, text in sources.items():
        match = re.search(
            r"Уточнение:\s*(.*?)\nОтвет пользователя:\s*(.+)", restore(text), re.S
        )
        if not sid.startswith("answer_") or not match:
            continue
        question, answer = match.groups()
        owner = actor(answer.strip())
        if owner is None and common_role(answer.strip()):
            owner = answer.strip()
            participants.append(owner)
            actors[owner] = (
                "p_" + hashlib.sha256(owner.casefold().encode()).hexdigest()[:16]
            )
        if owner is None:
            continue
        for row in inventory:
            objects = _lemmas(row.get("object_label") or "", {"NOUN", "PROPN"})
            if (
                row.get("fact_status") == "UNCERTAIN"
                and row.get("normalized_action") in _lemmas(question, {"VERB"})
                and (not objects or objects & _lemmas(question, {"NOUN", "PROPN"}))
            ):
                row.update(
                    actor=owner, fact_status="CONFIRMED", executor_unspecified=False
                )
    from .outline_reconciliation import reconcile

    actor_answers = {
        stage.key
        for stage in outline.stages
        if actor(stage.actor)
        and any(
            sid.startswith("answer_")
            and sid in sources
            and actor(
                re.sub(
                    r"^.*Ответ пользователя:\s*", "", restore(sources[sid]), flags=re.S
                ).strip()
            )
            == actor(stage.actor)
            for sid in stage.source_ids
        )
    }
    normalized = reconcile(outline, inventory, actor, actor_answers)
    if normalized != outline:
        outline = normalized
        all_blocks = list(control_blocks(outline.blocks))
    for row in inventory:
        if row.get("semantic_type") != "loop":
            continue
        subjects = _lemmas(row.get("source_subject") or "", {"NOUN", "PROPN"})
        topic = _lemmas(row["source_quote"], {"NOUN", "PROPN"}) - subjects
        if not any(
            b.kind == "repeat"
            and (
                row["source_id"] in b.source_ids
                or topic & _lemmas(b.repeat_when or "", {"NOUN", "PROPN"})
            )
            for b in all_blocks
        ):
            raise OutlineCompileError("SOURCE_LOOP_NOT_REPRESENTED")
    by_action = {row["action_id"]: row for row in inventory if row["applicable"]}
    stages = {s.key: s for s in outline.stages}
    stage_actors = {s.key: actor(s.actor) for s in outline.stages}
    claims = {}
    for stage in outline.stages:
        valid = [
            aid
            for aid in stage.source_action_ids
            if aid in by_action and by_action[aid]["source_id"] in stage.source_ids
        ]
        known_inventory = {row["action_id"]: row for row in inventory}
        invalid = [
            aid
            for aid in stage.source_action_ids
            if aid not in known_inventory
            or known_inventory[aid]["source_id"] not in stage.source_ids
        ]
        repaired = False
        if invalid and all(aid not in known_inventory for aid in invalid):
            from .coverage import _object_matches
            from .verb_forms import NOMINAL_ACTIONS

            nouns = _lemmas(restore(stage.name), {"NOUN", "PROPN", "ADJ"})
            named = _lemmas(restore(stage.name), {"VERB"}) | {
                NOMINAL_ACTIONS[n] for n in nouns if n in NOMINAL_ACTIONS
            }
            precise = [
                r
                for r in by_action.values()
                if r["source_id"] in stage.source_ids
                and r.get("normalized_action") in named
                and stage_actors[stage.key] is not None
                and actor(r.get("actor")) == stage_actors[stage.key]
                and _object_matches(r, nouns)
            ]
            unbound = [r["action_id"] for r in precise if r["action_id"] not in valid]
            typo_matches = (
                [
                    a
                    for a in unbound
                    if all(
                        re.fullmatch(r"a_[a-f0-9]{20}", x)
                        and sum(left != right for left, right in zip(a, x)) == 1
                        for x in invalid
                    )
                ]
                if len(invalid) == 1
                else []
            )
            if (
                len(precise) == len(stage.source_action_ids)
                and {r["action_id"] for r in precise} >= {*valid}
                and len(typo_matches) == 1
            ):
                valid = [r["action_id"] for r in precise]
                repaired = True
        if invalid and not repaired:
            warn(
                "missing_evidence",
                "Source-action binding is unconfirmed; no graph reference was guessed",
                stage.source_ids,
            )
        if not valid:
            eligible = [
                row
                for row in by_action.values()
                if row["source_id"] in stage.source_ids
                and (
                    not row.get("actor")
                    or not stage_actors[stage.key]
                    or actor(row["actor"]) == stage_actors[stage.key]
                )
            ]
            verbs = _lemmas(restore(stage.name), {"VERB"})
            precise = [row for row in eligible if row["normalized_action"] in verbs]
            valid = [row["action_id"] for row in precise or eligible]
        claims[stage.key] = list(dict.fromkeys(valid))
        if stage.actor and stage_actors[stage.key] is None:
            warn(
                "wrong_actor", "Canonical actor alias is unconfirmed", stage.source_ids
            )
        if (
            any(by_action[aid].get("executor_unspecified") for aid in valid)
            and stage_actors[stage.key] is None
        ):
            warn(
                "wrong_actor",
                "Не указан исполнитель явно описанного действия",
                stage.source_ids,
            )
    repeated_links = {}
    used_stage_keys = {b.stage for b in all_blocks if b.kind == "action"}
    for block in all_blocks:
        if block.kind != "repeat" or block.target_stage not in stages:
            continue
        target = stages[block.target_stage]
        originals = claims.get(target.key, [])
        for unused in outline.stages:
            if unused.key in used_stage_keys and unused.key != target.key:
                continue
            if (
                stage_actors[unused.key] != stage_actors[target.key]
                or stage_actors[target.key] is None
            ):
                continue
            for aid in claims[unused.key]:
                row = by_action[aid]
                if (
                    row["source_id"] not in block.source_ids
                    and unused.key != target.key
                    and not set(unused.source_ids) & set(block.source_ids)
                ):
                    continue
                if actor(row.get("actor")) != stage_actors[target.key]:
                    continue
                matches = [
                    key
                    for key in originals
                    if key != aid
                    and not re.search(
                        r"\b(?:снова|повторно|again)\b",
                        by_action[key]["source_quote"],
                        re.I,
                    )
                    and repeated_action_matches(row, by_action[key])
                    and actor(by_action[key].get("actor")) == stage_actors[target.key]
                ]
                original = matches[0] if len(matches) == 1 else None
                if original:
                    claims[target.key] = list(dict.fromkeys(claims[target.key] + [aid]))
                    repeated_links[aid] = original
                    stages[target.key] = stages[target.key].model_copy(
                        update={
                            "source_ids": list(
                                dict.fromkeys(
                                    stages[target.key].source_ids + [row["source_id"]]
                                )
                            )
                        }
                    )
    # Move only source-confirmed conditional parts of a review to its rework
    # route. Source membership, actor and the positive guard must all agree.
    rework_prefix = {}
    claimed_in_use = {
        aid for key, aids in claims.items() if key in used_stage_keys for aid in aids
    }
    for aid, row in by_action.items():
        if aid in claimed_in_use or aid in repeated_links:
            continue
        candidates = []
        for block in all_blocks:
            key = block.target_stage
            if (
                block.kind != "repeat"
                or key not in stages
                or row["source_id"] not in block.source_ids
                or actor(row.get("actor")) != stage_actors[key]
                or stage_actors[key] is None
            ):
                continue
            matches = [
                prior
                for prior in claims[key]
                if prior != aid
                and prior not in repeated_links
                and repeated_action_matches(row, by_action[prior])
            ]
            if len(matches) == 1:
                candidates.append((key, matches[0]))
        candidates = list(dict.fromkeys(candidates))
        if len(candidates) == 1:
            key, prior = candidates[0]
            claims[key] = list(dict.fromkeys(claims[key] + [aid]))
            repeated_links[aid] = prior
            stages[key] = stages[key].model_copy(
                update={
                    "source_ids": list(
                        dict.fromkeys(stages[key].source_ids + [row["source_id"]])
                    )
                }
            )
    for block in all_blocks:
        if block.kind != "repeat" or block.target_stage not in stages:
            continue
        key = block.target_stage
        grouped = {}
        for aid in claims[key]:
            row = by_action[aid]
            guard = re.match(r"\s*(?:если|if)\s+([^,]+),", row["source_quote"], re.I)
            if (
                not guard
                or row["source_id"] not in block.source_ids
                or stage_actors[key] is None
                or actor(row.get("actor")) != stage_actors[key]
            ):
                continue
            if not (
                _lemmas(guard[1], {"NOUN", "PROPN"})
                & _lemmas(block.repeat_when, {"NOUN", "PROPN"})
            ):
                continue
            if re.search(r"\b(?:нет|не|no|not|without)\b", guard[1], re.I):
                continue
            grouped.setdefault(row["source_id"], []).append(aid)
        for sid, aids in grouped.items():
            prefix_key = (
                "rework_" + hashlib.sha256((key + "|" + sid).encode()).hexdigest()[:24]
            )
            stages[prefix_key] = SemanticStage(
                key=prefix_key,
                name=sources[sid].split(",", 1)[1].strip()[:120],
                actor=stage_actors[key],
                source_ids=[sid],
                source_action_ids=aids,
            )
            stage_actors[prefix_key] = stage_actors[key]
            claims[prefix_key] = aids
            claims[key] = [aid for aid in claims[key] if aid not in aids]
            rework_prefix.setdefault(id(block), []).append(
                OutlineBlock(kind="action", stage=prefix_key)
            )
        if grouped:
            retained_sids = {by_action[aid]["source_id"] for aid in claims[key]}
            retained = [sid for sid in stages[key].source_ids if sid in retained_sids]
            if retained:
                stages[key] = stages[key].model_copy(update={"source_ids": retained})
            else:
                warn(
                    "wrong_loop",
                    "Repeated target contains only conditioned rework; the review identity is unconfirmed",
                    stages[key].source_ids,
                )
    # Recover omitted guarded work only inside a uniquely source-confirmed
    # existing repeat. No route, actor or business action is invented.
    mapped = {
        aid
        for key, aids in claims.items()
        if key in used_stage_keys
        or key in {b.target_stage for b in all_blocks if b.kind == "repeat"}
        or key.startswith("rework_")
        for aid in aids
    }
    omitted = {}
    source_order = {sid: i for i, sid in enumerate(sources)}

    def before_corrections(row, block):
        keys = {
            b.stage
            for b in control_blocks(block.blocks)
            if b.kind == "action" and b.stage != block.target_stage
        }
        positions = [
            source_order[by_action[a]["source_id"]]
            for key in keys
            for a in claims.get(key, [])
            if a in by_action
            and by_action[a]["source_id"] in source_order
            and a not in repeated_links
        ]
        return not positions or source_order.get(row["source_id"], 10**9) < min(
            positions
        )

    for aid, row in by_action.items():
        if aid in mapped or actor(row.get("actor")) is None:
            continue
        guard = re.match(r"\s*(?:если|if)\s+([^,]+),", row["source_quote"], re.I)
        if not guard:
            continue

        def negative(text):
            return bool(re.search(r"\b(?:нет|не|no|not|without)\b", text or "", re.I))

        candidates = [
            b
            for b in all_blocks
            if b.kind == "repeat"
            and row["source_id"] in b.source_ids
            and negative(guard[1]) == negative(b.repeat_when)
            and before_corrections(row, b)
            and _lemmas(guard[1], {"NOUN", "PROPN"})
            & _lemmas(b.repeat_when, {"NOUN", "PROPN"})
        ]
        if len(candidates) == 1:
            omitted.setdefault(
                (id(candidates[0]), row["source_id"], actor(row["actor"])), []
            ).append(aid)
    for (bid, sid, owner), aids in omitted.items():
        # Use source identity in stage keys, independent of object addresses.
        key = (
            "rework_source_"
            + hashlib.sha256(
                (sid + "|" + owner + "|" + "|".join(aids)).encode()
            ).hexdigest()[:24]
        )
        label = " / ".join(source_action_label(by_action[a]) for a in aids)
        stages[key] = SemanticStage(
            key=key,
            name=label[:120].capitalize(),
            actor=owner,
            source_ids=[sid],
            source_action_ids=aids,
        )
        stage_actors[key] = owner
        claims[key] = aids
        rework_prefix.setdefault(bid, []).insert(
            0, OutlineBlock(kind="action", stage=key)
        )
    # A model label cannot add a performed predicate absent from its own
    # source-action claims. Use corroborated lexical work for those labels.
    for key, stage in list(stages.items()):
        rows = [by_action[aid] for aid in claims[key]]
        verbs = {r.get("normalized_action") for r in rows if r.get("normalized_action")}
        generic_object = bool(
            len(rows) == 1
            and rows[0].get("object_label")
            and not _lemmas(restore(stage.name), {"NOUN", "PROPN", "ADJ"})
        )
        if verbs and (_lemmas(restore(stage.name), {"VERB"}) - verbs or generic_object):
            originals = [r for r in rows if r["action_id"] not in repeated_links]
            label = " / ".join(
                dict.fromkeys(
                    source_action_label(r)
                    for r in originals
                    if r.get("normalized_action")
                )
            )
            if label:
                stages[key] = stage.model_copy(
                    update={"name": label[:120].capitalize()}
                )
    return PreparedOutline(
        all_blocks,
        outline,
        pending_tail,
        participants,
        actors,
        aliases,
        warnings,
        inventory,
        stages,
        stage_actors,
        claims,
        repeated_links,
        rework_prefix,
        actor,
        quote,
        warn,
        control_blocks,
        by_action,
    )
