"""Reconcile explicit source ownership and local control scopes before compilation.

This does not infer new routes. It splits claimed work by actor/guard and moves
it only into an already declared, uniquely source-anchored branch or repeat.
"""

import hashlib
import re

from .coverage import _lemmas, repeated_action_matches, source_action_label


def label_actions(label):
    from .verb_forms import NOMINAL_ACTIONS

    return _lemmas(label, {"VERB"}) | {
        NOMINAL_ACTIONS[n] for n in _lemmas(label, {"NOUN"}) if n in NOMINAL_ACTIONS
    }


def source_guard(text):
    match = re.match(r"\s*(?:если|if|unless)\s+([^,]+),", text, re.I)
    return match[1] if match else None


def opposite_guards(first, second):
    """Prove only direct negation of the same stated conditional predicate."""

    def negative(text):
        return bool(re.search(r"\b(?:не|нет|not|no)\b", text, re.I))

    if negative(first) == negative(second):
        return False
    verbs = [_lemmas(text, {"VERB"}) - {"нет", "есть"} for text in (first, second)]
    nouns = [_lemmas(text, {"NOUN", "PROPN"}) for text in (first, second)]
    compatible = not nouns[0] or not nouns[1] or nouns[0] == nouns[1]
    if compatible and verbs[0] and verbs[0] == verbs[1]:
        return True
    # Presence/absence is another grammatical complementary state, independent
    # of what business object the user named.
    return bool(
        nouns[0]
        and nouns[0] == nouns[1]
        and re.search(r"\bесть\b", first + " " + second, re.I)
        and re.search(r"\bнет\b", first + " " + second, re.I)
    )


def reconcile(outline, inventory, actor, actor_answers=()):
    from .outline_models import OutlineBlock, ProcessOutline, SemanticStage

    stages = {s.key: s.model_copy(deep=True) for s in outline.stages}
    by_id = {a["action_id"]: a for a in inventory if a["applicable"]}
    evidence = {row["action_id"]: row for row in inventory}
    nominal_context = set()
    from .verb_forms import NOMINAL_ACTIONS

    for key, s in list(stages.items()):
        named = {n for n in _lemmas(s.name, {"NOUN"}) if n in NOMINAL_ACTIONS}
        context = [
            evidence[a]
            for a in s.source_action_ids
            if a in evidence and not evidence[a]["applicable"]
        ]
        if (
            named
            and actor(s.actor)
            and context
            and all(
                named & _lemmas(row["source_quote"], {"NOUN"})
                and _lemmas(s.actor, {"NOUN", "PROPN"})
                <= _lemmas(row["source_quote"], {"NOUN", "PROPN"})
                for row in context
            )
        ):
            # An explicit nominal event with its performer supports the label,
            # not the neighboring passive transfer's verb/action identity.
            stages[key] = s.model_copy(update={"source_action_ids": []})
            nominal_context.add(key)
    expansions = {}
    groups = {}
    order = {
        sid: i for i, sid in enumerate(dict.fromkeys(a["source_id"] for a in inventory))
    }
    refinements = {}
    for row in by_id.values():
        if row.get("object_label") or source_guard(row["source_quote"]):
            continue
        if any(
            row["action_id"] in s.source_action_ids
            and _lemmas(s.name, {"NOUN", "PROPN"})
            for s in stages.values()
        ):
            continue
        owner = actor(row.get("actor"))
        later = [
            other
            for other in by_id.values()
            if order[other["source_id"]] > order[row["source_id"]]
            and other.get("object_label")
            and not source_guard(other["source_quote"])
            and not re.search(
                r"\b(?:снова|повтор\w*|again)\b", other["source_quote"], re.I
            )
            and (
                other["normalized_action"] == row["normalized_action"]
                or row["normalized_action"] in label_actions(other["object_label"])
            )
            and (
                owner
                and actor(other.get("actor")) == owner
                or re.search(r"\bдальше\b", row["source_quote"], re.I)
                and owner
                and len(
                    [x for x in by_id.values() if x["source_id"] == row["source_id"]]
                )
                >= 3
            )
        ]
        same_owner = [
            other for other in later if owner and actor(other.get("actor")) == owner
        ]
        if same_owner:
            later = same_owner
        if len(later) == 1:
            refinements[row["action_id"]] = later[0]["action_id"]
    for original in outline.stages:
        if original.key in nominal_context:
            continue
        aids = [
            key
            for key in original.source_action_ids
            if key in by_id and by_id[key]["source_id"] in original.source_ids
        ]
        if not original.source_action_ids:
            named = label_actions(original.name)
            aids = [
                key
                for key, row in by_id.items()
                if row["source_id"] in original.source_ids
                and row.get("normalized_action") in named
                and (
                    not row.get("actor") or actor(row["actor"]) == actor(original.actor)
                )
            ]
            if aids:
                stages[original.key] = stages[original.key].model_copy(
                    update={"source_action_ids": aids}
                )
        if not aids:
            continue
        buckets = []
        for aid in sorted(
            aids,
            key=lambda x: (
                order.get(by_id[x]["source_id"], 0),
                by_id[x]["source_span"][0],
            ),
        ):
            row = by_id[aid]
            owner = actor(row.get("actor")) or (
                None
                if (
                    row.get("executor_unspecified")
                    or row.get("fact_status") == "UNCERTAIN"
                )
                and original.key not in actor_answers
                else actor(original.actor)
            )
            guard = source_guard(row["source_quote"])
            # Guarded clauses have separate evidence even when their actors agree.
            signature = (owner, guard, row["source_id"] if guard else None)
            repeated = [
                bucket
                for bucket in buckets
                if not guard
                and bucket[0][0] == owner
                and not bucket[0][1]
                and any(
                    repeated_action_matches(row, by_id[prior]) for prior in bucket[1]
                )
            ]
            if len(repeated) == 1:
                repeated[0][1].append(aid)
                continue
            if not buckets or buckets[-1][0] != signature:
                buckets.append((signature, []))
            buckets[-1][1].append(aid)
        if len(buckets) <= 1:
            if buckets:
                rows = [by_id[aid] for aid in buckets[0][1]]
                update = {"actor": buckets[0][0][0]}
                predicates = {
                    row.get("normalized_action")
                    for row in rows
                    if row.get("normalized_action")
                }
                objects = set().union(
                    *(
                        _lemmas(row.get("object_label") or "", {"NOUN", "PROPN"})
                        for row in rows
                    )
                )
                if predicates and (
                    not predicates <= label_actions(original.name)
                    or not _lemmas(original.name, {"NOUN", "PROPN", "ADJ"})
                    or objects
                    and not objects & _lemmas(original.name, {"NOUN", "PROPN"})
                ):
                    update["name"] = " / ".join(
                        dict.fromkeys(source_action_label(row) for row in rows)
                    )[:120].capitalize()
                stages[original.key] = stages[original.key].model_copy(update=update)
            continue
        keys = []
        for i, ((owner, guard, _), claimed) in enumerate(buckets):
            key = (
                original.key
                if i == 0
                else original.key
                + "_part_"
                + hashlib.sha256("|".join(claimed).encode()).hexdigest()[:12]
            )
            sids = list(dict.fromkeys(by_id[a]["source_id"] for a in claimed))
            label = " / ".join(
                dict.fromkeys(source_action_label(by_id[a]) for a in claimed)
            ).strip()[:120]
            stages[key] = SemanticStage(
                key=key,
                name=label or original.name,
                actor=owner,
                source_ids=sids,
                source_action_ids=claimed,
                task_kind=original.task_kind,
            )
            groups[key] = {
                "guard": guard,
                "source_ids": set(sids),
                "original": original.key,
            }
            keys.append(key)
        expansions[original.key] = keys

    def action(key):
        return OutlineBlock(kind="action", stage=key)

    def all_blocks(blocks):
        for b in blocks:
            yield b
            yield from all_blocks(b.blocks)
            for br in b.branches:
                yield from all_blocks(br.blocks)

    original_blocks = [b.model_copy(deep=True) for b in outline.blocks]
    # Bind a coarse earlier mention to its uniquely stated detailed stage,
    # including mentions the model omitted that recovery would otherwise add.
    refined_mentions = set()
    for old, new in refinements.items():
        destinations = [s for s in stages.values() if new in s.source_action_ids]
        if len(destinations) != 1:
            continue
        target = destinations[0]
        prior = by_id[old]
        stages[target.key] = target.model_copy(
            update={
                "source_ids": list(
                    dict.fromkeys([*target.source_ids, prior["source_id"]])
                ),
                "source_action_ids": list(
                    dict.fromkeys([*target.source_action_ids, old])
                ),
            }
        )
        refined_mentions.add(old)
    # A route statement or instruction to draw a process cannot execute as a
    # business task. Remove only stages whose complete supplied evidence has
    # been independently classified as such; retain uncertain actual work.
    control_sources = {row["source_id"] for row in inventory if row.get("control_only")}
    control_sources -= {row["source_id"] for row in inventory if row["applicable"]}
    control_stages = {
        key for key, stage in stages.items() if set(stage.source_ids) <= control_sources
    }
    control_stages |= {
        s.key
        for s in stages.values()
        if s.source_action_ids
        and all(
            a in evidence
            and not evidence[a]["applicable"]
            and (
                evidence[a].get("control_only")
                or evidence[a].get("semantic_type") == "outcome"
            )
            for a in s.source_action_ids
        )
    }
    control_stages |= {
        s.key
        for s in stages.values()
        if s.key not in nominal_context
        and not s.source_action_ids
        and not any(
            r["applicable"] for r in inventory if r["source_id"] in s.source_ids
        )
        and any(
            r.get("semantic_type") == "outcome"
            for r in inventory
            if r["source_id"] in s.source_ids
        )
    }
    control_stages -= nominal_context
    control_stages |= {
        s.key
        for s in stages.values()
        if s.source_action_ids and set(s.source_action_ids) <= refined_mentions
    }
    repeat_keys = {
        b.target_stage for b in all_blocks(original_blocks) if b.kind == "repeat"
    }
    for key, stage in list(stages.items()):
        owner = actor(stage.actor)
        rows = [by_id[aid] for aid in stage.source_action_ids if aid in by_id]
        if (
            key in repeat_keys
            or not owner
            or not rows
            or _lemmas(stage.name, {"NOUN", "PROPN"})
            or any(row.get("object_label") for row in rows)
            or any(
                re.search(
                    r"\b(?:предварительн\w*|перв\w*|отдельн\w*)\b",
                    row["source_quote"],
                    re.I,
                )
                for row in rows
            )
        ):
            continue
        predicates = label_actions(stage.name)
        later = [
            s
            for s in stages.values()
            if s.key != key
            and actor(s.actor) == owner
            and _lemmas(s.name, {"NOUN", "PROPN"})
            and predicates & label_actions(s.name)
            and max(order.get(sid, -1) for sid in stage.source_ids)
            < min(order.get(sid, -1) for sid in s.source_ids)
        ]
        # A light verb plus a nominal object names the same performed action,
        # e.g. "проводит проверку" refines an earlier objectless "проверяет".
        if not later:
            later = [
                s
                for s in stages.values()
                if s.key != key
                and actor(s.actor) == owner
                and _lemmas(s.name, {"NOUN", "PROPN"})
                and any(
                    predicates & label_actions(by_id[a].get("object_label") or "")
                    for a in s.source_action_ids
                    if a in by_id
                )
                and max(order.get(sid, -1) for sid in stage.source_ids)
                < min(order.get(sid, -1) for sid in s.source_ids)
            ]
        if len(later) == 1:
            refined = later[0]
            stages[refined.key] = refined.model_copy(
                update={
                    "source_ids": list(
                        dict.fromkeys([*refined.source_ids, *stage.source_ids])
                    ),
                    "source_action_ids": list(
                        dict.fromkeys(
                            [*refined.source_action_ids, *stage.source_action_ids]
                        )
                    ),
                }
            )
            control_stages.add(key)
    # A stale stage with a recognized predicate but only evidence for different
    # work is not resurrected from an old graph. Nominal/implicit evidence stays.
    for key, stage in stages.items():
        rows = [row for row in inventory if row["source_id"] in stage.source_ids]
        predicates = {row.get("normalized_action") for row in rows if row["applicable"]}
        named = label_actions(stage.name)
        if (
            not stage.source_action_ids
            and named
            and predicates
            and not (named & predicates)
        ):
            control_stages.add(key)

    def prune_controls(blocks):
        result = []
        for block in blocks:
            if block.kind == "action" and block.stage in control_stages:
                continue
            block.blocks = prune_controls(block.blocks)
            for branch in block.branches:
                branch.blocks = prune_controls(branch.blocks)
            if block.kind == "sequence" and not block.blocks:
                continue
            result.append(block)
        return result

    original_blocks = prune_controls(original_blocks)
    for key in control_stages:
        stages.pop(key, None)
    for block in all_blocks(original_blocks):
        if block.kind != "parallel" or len(block.branches) != 2:
            continue
        guards = []
        for branch in block.branches:
            first = next(
                (
                    part
                    for part in all_blocks(branch.blocks)
                    if part.kind == "action" and part.stage in stages
                ),
                None,
            )
            rows = (
                [
                    by_id[aid]
                    for aid in stages[first.stage].source_action_ids
                    if aid in by_id
                ]
                if first
                else []
            )
            found = {source_guard(row["source_quote"]) for row in rows}
            guards.append(
                next(iter(found)) if len(found) == 1 and None not in found else None
            )
        if all(guards) and opposite_guards(*guards):
            block.kind = "decision"
            block.name = "Результат проверки"
            for branch, guard in zip(block.branches, guards):
                branch.condition = guard
    repeats = [b for b in all_blocks(original_blocks) if b.kind == "repeat"]
    repeat_extras = {}
    repeat_exits = {}
    for b in repeats:
        candidates = expansions.get(b.target_stage, [])[1:]
        topic = _lemmas(b.repeat_when or "", {"NOUN", "PROPN", "ADJ"})
        for key in candidates:
            g = groups[key]
            if not g["source_ids"] or not g["source_ids"] <= set(b.source_ids):
                continue
            guard = g["guard"]
            if guard and not topic.intersection(
                _lemmas(guard, {"NOUN", "PROPN", "ADJ"})
            ):
                continue

            def negative(text):
                return bool(
                    re.search(r"\b(?:не|нет|no|not|without)\b", text or "", re.I)
                )

            # A negative business condition can itself be a repeat guard (e.g.
            # insufficient information); require matching polarity, not 'positive'.
            if guard and negative(guard) != negative(b.repeat_when):
                repeat_exits.setdefault(id(b), []).append(action(key))
            else:
                repeat_extras.setdefault(id(b), []).append(action(key))
            expansions[b.target_stage] = [
                x for x in expansions[b.target_stage] if x != key
            ]

    def expand(blocks, alternative_sources=None):
        result = []
        for b in blocks:
            if b.kind == "action":
                for key in expansions.get(b.stage, [b.stage]):
                    group = groups.get(key)
                    if (
                        group
                        and group["guard"]
                        and alternative_sources is not None
                        and not group["source_ids"] & alternative_sources
                    ):
                        continue
                    result.append(action(key))
            else:
                b.blocks = expand(b.blocks, alternative_sources)
                for branch in b.branches:
                    branch.blocks = expand(
                        branch.blocks,
                        (
                            set(branch.source_ids)
                            if b.kind == "decision" and branch.source_ids
                            else alternative_sources
                        ),
                    )
                if b.kind == "repeat":
                    extras = repeat_extras.get(id(b), [])
                    target = [
                        x
                        for x in b.blocks
                        if x.kind == "action" and x.stage == b.target_stage
                    ]
                    remainder = [x for x in b.blocks if x not in target]
                    b.blocks = [*target, *extras, *remainder]
                result.append(b)
                result.extend(repeat_exits.get(id(b), []))
        return result

    blocks = expand(original_blocks)

    def guard_of(key):
        if key in groups:
            return groups[key]["guard"]
        stage = stages.get(key)
        rows = (
            [by_id[a] for a in stage.source_action_ids if a in by_id] if stage else []
        )
        guards = {source_guard(r["source_quote"]) for r in rows}
        return next(iter(guards)) if len(guards) == 1 else None

    def stage_sources(key):
        return set(stages[key].source_ids) if key in stages else set()

    def local(blocks):
        for b in blocks:
            if b.kind == "repeat" and b.target_stage in stages:
                target = stages[b.target_stage]
                originals = [by_id[a] for a in target.source_action_ids if a in by_id]
                for candidate in list(b.blocks):
                    if (
                        candidate.kind != "action"
                        or candidate.stage == b.target_stage
                        or candidate.stage not in stages
                    ):
                        continue
                    mention = stages[candidate.stage]
                    rows = [by_id[a] for a in mention.source_action_ids if a in by_id]
                    if (
                        not rows
                        or actor(mention.actor) != actor(target.actor)
                        or actor(target.actor) is None
                        or not all(
                            sum(
                                repeated_action_matches(row, prior)
                                for prior in originals
                            )
                            == 1
                            for row in rows
                        )
                    ):
                        continue
                    # Explicit same-work mentions inside this rework route
                    # belong to its target. Preliminary/final work stays apart.
                    target = target.model_copy(
                        update={
                            "source_ids": list(
                                dict.fromkeys(target.source_ids + mention.source_ids)
                            ),
                            "source_action_ids": list(
                                dict.fromkeys(
                                    target.source_action_ids + mention.source_action_ids
                                )
                            ),
                        }
                    )
                    stages[target.key] = target
                    b.blocks.remove(candidate)
            if (
                b.kind == "repeat"
                and stage_sources(b.target_stage)
                and stage_sources(b.target_stage) <= set(b.source_ids)
            ):
                # A repeat naming rework rather than review can be reconciled
                # only with a unique preceding stage explicitly named by the
                # source's repeated-work subject (e.g. 'inspection repeats').
                subjects = set()
                for row in inventory:
                    subject = row.get("source_subject") or row.get("actor")
                    if (
                        row["source_id"] in b.source_ids
                        and subject
                        and actor(subject) is None
                        and re.search(
                            r"повтор|repeat", row.get("normalized_action") or "", re.I
                        )
                    ):
                        subjects |= _lemmas(subject, {"NOUN", "PROPN"})
                candidates = [
                    candidate
                    for candidate in blocks[: blocks.index(b)]
                    if candidate.kind == "action"
                    and candidate.stage in stages
                    and stage_sources(candidate.stage).isdisjoint(b.source_ids)
                    and subjects
                    & _lemmas(stages[candidate.stage].name, {"NOUN", "PROPN"})
                ]
                explicit_return = {x.stage for x in b.blocks if x.kind == "action"}
                repeated = any(
                    row["source_id"] in b.source_ids
                    and re.search(r"повтор|repeat|again", row["source_quote"], re.I)
                    for row in inventory
                )
                if not candidates and repeated:
                    candidates = [
                        candidate
                        for candidate in blocks[: blocks.index(b)]
                        if candidate.kind == "action"
                        and candidate.stage in explicit_return
                        and stage_sources(candidate.stage).isdisjoint(b.source_ids)
                    ]
                if len(candidates) == 1:
                    rework = b.target_stage
                    b.target_stage = candidates[0].stage
                    if not any(
                        x.kind == "action" and x.stage == rework for x in b.blocks
                    ):
                        b.blocks.insert(0, action(rework))
                    b.blocks = [
                        x
                        for x in b.blocks
                        if not (x.kind == "action" and x.stage == b.target_stage)
                    ]
            if b.kind == "decision":
                # Move conditional parts of a preceding aggregate only when
                # exactly one existing alternative cites that same source.
                moved_into = {id(br): [] for br in b.branches}
                for candidate in list(blocks[: blocks.index(b)]):
                    if candidate.kind != "action" or not guard_of(candidate.stage):
                        continue
                    destinations = [
                        br
                        for br in b.branches
                        if stage_sources(candidate.stage) & set(br.source_ids)
                    ]
                    if len(destinations) == 1:
                        blocks.remove(candidate)
                        moved_into[id(destinations[0])].append(candidate)
                for br in b.branches:
                    br.blocks[:0] = moved_into[id(br)]
                # A common pre-decision action belongs before the split when
                # the decision explicitly cites it and branch evidence is later.
                moved = set()
                hoist = []
                guarded = [
                    sid
                    for br in b.branches
                    for sid in br.source_ids
                    if any(
                        source_guard(a["source_quote"])
                        for a in inventory
                        if a["source_id"] == sid
                    )
                ]
                branch_sources = [
                    sid
                    for br in b.branches
                    for sid in br.source_ids
                    if sid not in b.source_ids
                ]
                boundary = min(
                    (order.get(sid, 10**9) for sid in guarded or branch_sources),
                    default=-1,
                )
                for br in b.branches:
                    for candidate in list(br.blocks):
                        sids = (
                            stage_sources(candidate.stage)
                            if candidate.kind == "action"
                            else set()
                        )
                        if (
                            candidate.kind == "action"
                            and not guard_of(candidate.stage)
                            and sids & set(b.source_ids)
                            and sids
                            and max(order.get(s, 10**9) for s in sids) < boundary
                        ):
                            br.blocks.remove(candidate)
                            if candidate.stage not in moved:
                                hoist.append(candidate)
                                moved.add(candidate.stage)
                in_use = {x.stage for x in all_blocks(blocks) if x.kind == "action"} | {
                    x.target_stage for x in all_blocks(blocks) if x.kind == "repeat"
                }
                for key, stage in stages.items():
                    sids = set(stage.source_ids)
                    if (
                        key not in in_use
                        and stage.source_action_ids
                        and actor(stage.actor) is not None
                        and sids
                        and sids <= set(b.source_ids)
                        and not guard_of(key)
                        and max(order.get(s, 10**9) for s in sids) < boundary
                    ):
                        destinations = [
                            x
                            for x in all_blocks(blocks)
                            if x.kind == "decision" and sids <= set(x.source_ids)
                        ]
                        if len(destinations) == 1:
                            hoist.append(action(key))
                at = blocks.index(b)
                blocks[at:at] = hoist
            if b.blocks:
                local(b.blocks)
            for br in b.branches:
                local(br.blocks)

    local(blocks)

    def collapse_repeated_decision(items):
        result = []
        for b in items:
            if b.blocks:
                b.blocks = collapse_repeated_decision(b.blocks)
            for branch in b.branches:
                branch.blocks = collapse_repeated_decision(branch.blocks)
            if b.kind == "decision" and len(b.branches) == 2:
                for branch in b.branches:
                    nested = branch.blocks[-1] if branch.blocks else None
                    prefix = branch.blocks[:-1]
                    prior = {x.stage for x in result if x.kind == "action"}
                    other = next(br for br in b.branches if br is not branch)
                    topic = (
                        _lemmas(nested.repeat_when or "", {"NOUN", "PROPN"})
                        if nested and nested.kind == "repeat"
                        else set()
                    )
                    same_body = nested is not None and prefix == nested.blocks
                    guarded_prefix = (
                        nested is not None
                        and prefix
                        and all(
                            x.kind == "action"
                            and x.stage in stages
                            and guard_of(x.stage)
                            and topic & _lemmas(guard_of(x.stage), {"NOUN", "PROPN"})
                            and not re.search(
                                r"\b(?:перв\w*|однократно|once|initially)\b",
                                " ".join(
                                    a["source_quote"]
                                    for a in inventory
                                    if a["source_id"] in stage_sources(x.stage)
                                ),
                                re.I,
                            )
                            for x in prefix
                        )
                    )
                    explicit_return = (
                        nested is not None
                        and nested.kind == "repeat"
                        and prefix
                        and all(x.kind == "action" for x in prefix)
                        and (
                            not nested.blocks
                            or nested.blocks == [action(nested.target_stage)]
                        )
                        and bool(
                            re.search(
                                r"\b(?:снова|повторно|до\s+тех\s+пор|until|again)\b",
                                " ".join(
                                    row["source_quote"]
                                    for row in inventory
                                    if row["source_id"] in nested.source_ids
                                ),
                                re.I,
                            )
                        )
                    )
                    if (
                        nested
                        and nested.kind == "repeat"
                        and nested.target_stage in prior
                        and prefix
                        and (
                            (same_body or guarded_prefix)
                            and topic
                            & _lemmas(
                                b.name or branch.condition or "", {"NOUN", "PROPN"}
                            )
                            or explicit_return
                        )
                        and b.source_ids
                        and nested.source_ids
                    ):
                        # Identical claimed rework must execute once per review.
                        # Preserve the original decision's exit after the loop.
                        body = (
                            prefix
                            if same_body or explicit_return
                            else [
                                *prefix,
                                *[x for x in nested.blocks if x not in prefix],
                            ]
                        )
                        b = nested.model_copy(
                            update={
                                "blocks": body,
                                "repeat_when": branch.condition,
                                "exit_when": other.condition,
                                "source_ids": list(
                                    dict.fromkeys(b.source_ids + nested.source_ids)
                                ),
                            }
                        )
                        result.append(b)
                        result.extend(other.blocks)
                        break
                else:
                    result.append(b)
            else:
                result.append(b)
        return result

    blocks = collapse_repeated_decision(blocks)
    repeat_targets = {b.target_stage for b in all_blocks(blocks) if b.kind == "repeat"}
    stage_occurrences = {
        key: sum(b.kind == "action" and b.stage == key for b in all_blocks(blocks))
        for key in stages
    }

    def deduplicate(items, seen=None):
        seen = dict(seen or {})
        result = []
        for b in items:
            if (
                b.kind == "action"
                and b.stage in stages
                and b.stage not in repeat_targets
                and not guard_of(b.stage)
            ):
                s = stages[b.stage]
                claimed = set(s.source_action_ids) & set(by_id)
                owner = actor(s.actor)
                if (
                    claimed
                    and owner
                    and claimed <= seen.get(owner, set())
                    and stage_occurrences[b.stage] == 1
                ):
                    continue
                if claimed and owner:
                    seen.setdefault(owner, set()).update(claimed)
            if b.blocks:
                b.blocks = deduplicate(b.blocks, seen)
            for branch in b.branches:
                branch.blocks = deduplicate(branch.blocks, seen)
            result.append(b)
        return result

    blocks = deduplicate(blocks)

    def prune_unstated_choices(items):
        result = []
        for block in items:
            if block.blocks:
                block.blocks = prune_unstated_choices(block.blocks)
            for branch in block.branches:
                branch.blocks = prune_unstated_choices(branch.blocks)
            if block.kind == "decision":
                ids = set(block.source_ids) | {
                    sid for branch in block.branches for sid in branch.source_ids
                }
                evidence = " ".join(
                    row["source_quote"] for row in inventory if row["source_id"] in ids
                )
                if not re.search(
                    r"\b(?:если|или|при|решени\w*|в\s+случае|if|otherwise|whether|decision)\b",
                    evidence,
                    re.I,
                ):
                    positive = [
                        branch
                        for branch in block.branches
                        if not re.search(
                            r"\b(?:не|нет|отказ\w*|отклон\w*|not|no|reject\w*)\b",
                            branch.condition or "",
                            re.I,
                        )
                    ]
                    if len(positive) == 1:
                        result.extend(
                            part
                            for part in positive[0].blocks
                            if part.kind != "outcome"
                        )
                        continue
            result.append(block)
        return result

    blocks = prune_unstated_choices(blocks)
    used_stage_keys = {b.stage for b in all_blocks(blocks) if b.kind == "action"} | {
        b.target_stage for b in all_blocks(blocks) if b.kind == "repeat"
    }
    claimed = {
        aid
        for key, s in stages.items()
        if key in used_stage_keys
        for aid in s.source_action_ids
        if aid in by_id and by_id[aid]["source_id"] in s.source_ids
    }
    # Preserve omitted work only where the source independently identifies
    # its position in an existing alternative. An unknown executor remains
    # unknown; it is not borrowed from its neighboring activity.
    for row in inventory:
        if not row["applicable"] or row["action_id"] in claimed:
            continue
        guard = source_guard(row["source_quote"])
        if not guard:
            continue
        words = _lemmas(guard, {"NOUN", "PROPN", "ADJ", "VERB"})
        destinations = [
            branch
            for block in all_blocks(blocks)
            if block.kind == "decision"
            for branch in block.branches
            if (
                row["source_id"] in branch.source_ids
                or any(
                    part.kind == "action"
                    and part.stage in stages
                    and row["source_id"] in stages[part.stage].source_ids
                    for part in all_blocks(branch.blocks)
                )
            )
            and words
            and words
            <= _lemmas(branch.condition or "", {"NOUN", "PROPN", "ADJ", "VERB"})
        ]
        if len(destinations) != 1:
            continue
        branch = destinations[0]
        key = "source_" + row["action_id"]
        stages[key] = SemanticStage(
            key=key,
            name=source_action_label(row)[:120] or row["source_quote"][:120],
            actor=actor(row.get("actor")),
            source_ids=[row["source_id"]],
            source_action_ids=[row["action_id"]],
        )
        # Actions from the same sentence retain their explicit source order.
        at = len(branch.blocks)
        for index, block in enumerate(branch.blocks):
            other = stages.get(block.stage) if block.kind == "action" else None
            later = (
                [
                    by_id[aid]
                    for aid in other.source_action_ids
                    if aid in by_id and by_id[aid]["source_id"] == row["source_id"]
                ]
                if other
                else []
            )
            if (
                later
                and min(r["source_span"][0] for r in later) > row["source_span"][0]
            ):
                at = index
                break
        branch.blocks.insert(at, action(key))
        claimed.add(row["action_id"])
    opening = []
    for row in inventory:
        owner = actor(row.get("actor"))
        implicit = any(
            row["source_id"] in s.source_ids
            and not any(a in by_id for a in s.source_action_ids)
            and row.get("normalized_action") in label_actions(s.name)
            for s in stages.values()
        )
        positions = [
            by_id[aid]["source_span"][0]
            for aid in claimed
            if aid in by_id and by_id[aid]["source_id"] == row["source_id"]
        ]
        if (
            row["applicable"]
            and row["action_id"] not in claimed
            and not implicit
            and row["source_id"] in outline.trigger_source_ids
            and owner
            and (not positions or row["source_span"][0] < min(positions))
        ):
            key = "opening_" + row["action_id"]
            stages[key] = SemanticStage(
                key=key,
                name=source_action_label(row)[:120],
                actor=owner,
                source_ids=[row["source_id"]],
                source_action_ids=[row["action_id"]],
            )
            opening.append(action(key))
            claimed.add(row["action_id"])
    blocks[:0] = opening

    # Restore a missing predicate only within one existing source-anchored
    # sequence. Actor switches and source order are retained; no route is guessed.
    def recover(items):
        for block in items:
            if block.blocks:
                recover(block.blocks)
            for branch in block.branches:
                recover(branch.blocks)
        for row in inventory:
            owner = actor(row.get("actor"))
            if (
                not row["applicable"]
                or row["action_id"] in claimed
                or not owner
                or source_guard(row["source_quote"])
            ):
                continue
            anchors = [
                (index, stages[b.stage])
                for index, b in enumerate(items)
                if b.kind == "action"
                and b.stage in stages
                and row["source_id"] in stages[b.stage].source_ids
            ]
            if not anchors:
                decisions = [
                    i
                    for i, b in enumerate(items)
                    if b.kind == "decision" and row["source_id"] in b.source_ids
                ]
                if len(decisions) != 1:
                    continue
                key = "retained_" + row["action_id"]
                stages[key] = SemanticStage(
                    key=key,
                    name=source_action_label(row)[:120].capitalize(),
                    actor=owner,
                    source_ids=[row["source_id"]],
                    source_action_ids=[row["action_id"]],
                )
                items.insert(decisions[0], action(key))
                claimed.add(row["action_id"])
                continue
            before = [
                (i, s)
                for i, s in anchors
                if any(
                    a in by_id and by_id[a]["source_span"][0] < row["source_span"][0]
                    for a in s.source_action_ids
                    if by_id.get(a, {}).get("source_id") == row["source_id"]
                )
            ]
            after = [
                (i, s)
                for i, s in anchors
                if any(
                    a in by_id and by_id[a]["source_span"][0] > row["source_span"][0]
                    for a in s.source_action_ids
                    if by_id.get(a, {}).get("source_id") == row["source_id"]
                )
            ]
            if not before and not after:
                continue
            at = max(i for i, _ in before) + 1 if before else min(i for i, _ in after)
            key = "retained_" + row["action_id"]
            stages[key] = SemanticStage(
                key=key,
                name=source_action_label(row)[:120].capitalize(),
                actor=owner,
                source_ids=[row["source_id"]],
                source_action_ids=[row["action_id"]],
            )
            items.insert(at, action(key))
            claimed.add(row["action_id"])

    recover(blocks)

    # Keep unused source mentions for existing explicit repeat reconciliation.
    return ProcessOutline.model_validate(
        {
            **outline.model_dump(),
            "stages": [s.model_dump() for s in stages.values()],
            "blocks": [b.model_dump() for b in blocks],
        }
    )
