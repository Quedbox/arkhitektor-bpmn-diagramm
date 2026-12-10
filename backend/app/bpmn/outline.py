"""Compile source-grounded semantic blocks into a deterministic BPMN plan."""

import re

from ..source_text import confirmed_completion
from .coverage import _lemmas
from .motifs import analyze_tokens
from .outline_models import (
    CompiledOutline,
    OutlineBlock,
    OutlineBranch,
    OutlineCompileError,
    OutlineFactsPatch,
    OutlineQuestion,
    OutlineTailUpdate,
    ProcessOutline,
    SemanticStage,
)
from .outline_preparation import prepare_outline
from .planning import PlanFlow, PlanNode, ProcessPlan, compile_plan

__all__ = [
    "CompiledOutline",
    "OutlineBlock",
    "OutlineBranch",
    "OutlineCompileError",
    "OutlineFactsPatch",
    "OutlineQuestion",
    "OutlineTailUpdate",
    "ProcessOutline",
    "SemanticStage",
    "compile_outline",
]


def compile_outline(
    outline: ProcessOutline,
    sources: dict[str, str],
    restore=lambda value: value,
    preserve_trigger=False,
) -> CompiledOutline:
    from ..contracts import Requirement, Requirements

    prepared = prepare_outline(outline, sources, restore)
    all_blocks = prepared.all_blocks
    outline = prepared.outline
    pending_tail = prepared.pending_tail
    participants = prepared.participants
    actors = prepared.actors
    aliases = prepared.aliases
    warnings = prepared.warnings
    inventory = prepared.inventory
    stages = prepared.stages
    stage_actors = prepared.stage_actors
    claims = prepared.claims
    repeated_links = prepared.repeated_links
    rework_prefix = prepared.rework_prefix
    actor = prepared.actor
    quote = prepared.quote
    warn = prepared.warn
    control_blocks = prepared.control_blocks
    by_action = prepared.by_action
    reqs = []

    def requirement(kind, text, source_id, **kwargs):
        rid = "r" + str(len(reqs) + 1)
        reqs.append(
            Requirement(
                id=rid,
                kind=kind,
                text=text[:300],
                source_id=source_id,
                quote=sources.get(source_id, text),
                **kwargs,
            )
        )
        return rid

    trigger_source = next(
        (sid for sid in outline.trigger_source_ids if sid in sources), None
    )
    if trigger_source is None:
        raise OutlineCompileError("UNKNOWN_MANDATORY_SOURCE")
    from ..source_text import conversational_meta

    trigger_label = restore(outline.trigger)
    if conversational_meta(trigger_label) or conversational_meta(
        restore(sources[trigger_source])
    ):
        trigger_source = next(
            (row["source_id"] for row in inventory if row["applicable"]), trigger_source
        )
        trigger_label = "Начало процесса"
    else:
        # A trailing "после + nominal event" states an already completed
        # precondition. When the model chose precisely that noun phrase for
        # the start label, retain the source's temporal relation as well.
        # Different triggers and clauses with performed verbs stay intact.
        preconditions = []
        for match in re.finditer(
            r"\bпосле\s+([^,.;!?\n]+)(?=[.;!?\n]|$)",
            restore(sources[trigger_source]),
            re.I,
        ):
            phrase = match[1].strip()
            nouns = _lemmas(phrase, {"NOUN", "PROPN"})
            if (
                nouns
                and not _lemmas(phrase, {"VERB"})
                and nouns == _lemmas(trigger_label, {"NOUN", "PROPN"})
                and not _lemmas(trigger_label, {"VERB"})
            ):
                preconditions.append("После " + phrase)
        if len(set(preconditions)) == 1:
            trigger_label = preconditions[0]
    from .outline_reconciliation import label_actions

    first = next(
        (
            stages[b.stage]
            for b in all_blocks
            if b.kind == "action" and b.stage in stages
        ),
        None,
    )
    if (
        first
        and label_actions(trigger_label) & label_actions(first.name)
        and (
            _lemmas(trigger_label, {"NOUN", "PROPN"})
            & _lemmas(first.name, {"NOUN", "PROPN"})
        )
    ):
        if any(
            row["applicable"]
            and row["source_id"] == trigger_source
            and row["action_id"] in claims[first.key]
            for row in inventory
        ):
            if not preserve_trigger:
                trigger_label = "Начало процесса"
        else:
            warn(
                "duplicate_trigger",
                "Стартовое событие и первое действие могут описывать одну и ту же работу.",
                [trigger_source],
            )
    trigger_rid = requirement("trigger", trigger_label, trigger_source)
    action_reqs = {}
    for row in inventory:
        if row["applicable"]:
            owner = actor(row.get("actor"))
            action_reqs[row["action_id"]] = requirement(
                "action",
                row["source_quote"],
                row["source_id"],
                actor=owner,
                actor_id=actors.get(owner),
                source_action_ids=[row["action_id"]],
            )
        elif row.get("semantic_type") in {"condition", "state", "fact"}:
            requirement(row["semantic_type"], row["source_quote"], row["source_id"])
    stage_reqs = {
        key: [action_reqs[aid] for aid in aids] for key, aids in claims.items()
    }
    for r in reqs:
        if r.kind == "action" and r.source_action_ids[0] in repeated_links:
            r.repeat_of = action_reqs[repeated_links[r.source_action_ids[0]]]
    source_outcomes = {}
    for sid, text in sources.items():
        if sid == "description":
            continue
        for match in re.finditer(
            r'(?:результат(?:ом|а)?|outcome|result)\s*[«"]([^»"]+)[»"]', text, re.I
        ):
            label = match[1].strip()
            source_outcomes[(sid, label.casefold())] = requirement(
                "outcome", label, sid
            )
    nodes = []
    flows = []
    used = {}
    completed_parallel = {}
    parallel_entries = {}
    counter = 0

    def node(kind, name, evidence, actor_name=None, rids=(), stage=None, **kwargs):
        nonlocal counter
        counter += 1
        nid = "n" + str(counter)
        nodes.append(
            PlanNode(
                id=nid,
                kind=kind,
                name=restore(name),
                evidence=[evidence],
                actor=actor_name,
                actor_id=actors.get(actor_name),
                requirement_ids=list(rids),
                semantic_stage_id=stage,
                **kwargs,
            )
        )
        return nid

    def link(origins, target, evidence, condition=None, rids=()):
        for origin in origins:
            flows.append(
                PlanFlow(
                    source=origin,
                    target=target,
                    evidence=evidence[:500],
                    condition=condition,
                    requirement_ids=list(rids),
                )
            )

    def sequence(blocks, frontier, scope):
        for block in blocks:
            if not frontier:
                raise OutlineCompileError("BLOCK_AFTER_TERMINAL_OUTCOME")
            evidence = quote(block.source_ids, quote([trigger_source]))
            if block.kind == "sequence":
                frontier = sequence(block.blocks, frontier, scope)
            elif block.kind == "action":
                if block.stage not in stages:
                    raise OutlineCompileError("UNKNOWN_STAGE")
                stage = stages[block.stage]
                if block.stage in used:
                    # Reuse is explicit only through repeat; silently reentering
                    # a stage here could create an unintended execution cycle.
                    warn(
                        "wrong_loop" if "rework" in scope else "wrong_branch",
                        "Repeated stage placement is unconfirmed; retained its original execution only",
                        stage.source_ids,
                        [used[stage.key][0]],
                    )
                    continue
                evidence = quote(stage.source_ids)
                rids = stage_reqs[stage.key]
                documentation = "\n".join(
                    dict.fromkeys(
                        sources[sid] for sid in stage.source_ids if sid in sources
                    )
                )
                nid = node(
                    stage.task_kind,
                    stage.name,
                    evidence,
                    stage_actors[stage.key],
                    rids,
                    stage.key,
                    source_action_ids=claims[stage.key],
                    documentation=documentation,
                    action_evidence={
                        rid: next(r.quote for r in reqs if r.id == rid) for rid in rids
                    },
                )
                used[stage.key] = (nid, scope)
                link(frontier, nid, evidence)
                frontier = [nid]
            elif block.kind == "outcome":
                sid = next(
                    (s for s in block.source_ids if s in sources), trigger_source
                )
                outcome_name = restore(block.name)
                unresolved = pending_tail and not any(
                    confirmed_completion(restore(sources[s]))
                    for s in block.source_ids
                    if s in sources
                )
                if unresolved:
                    outcome_name = "Продолжение не описано"
                rid = next(
                    (
                        source_outcomes[(s, restore(block.name).strip().casefold())]
                        for s in block.source_ids
                        if (s, restore(block.name).strip().casefold())
                        in source_outcomes
                    ),
                    None,
                )
                candidates = [
                    ref
                    for (source_id, _), ref in source_outcomes.items()
                    if source_id in block.source_ids
                ]
                if rid is None and len(candidates) == 1:
                    # The unique explicitly quoted result in this source span
                    # is authoritative over an LLM abbreviation/translation.
                    rid = candidates[0]
                    outcome_name = next(r.text for r in reqs if r.id == rid)
                if rid is None:
                    rid = requirement(
                        "outcome",
                        outcome_name,
                        sid,
                        value="terminate" if block.end_mode == "terminate" else None,
                    )
                elif block.end_mode == "terminate":
                    next(r for r in reqs if r.id == rid).value = "terminate"
                nid = node(
                    "endEvent",
                    outcome_name,
                    evidence,
                    rids=[rid],
                    end_mode=block.end_mode,
                )
                if unresolved:
                    warn(
                        "incomplete_process",
                        "Продолжение ещё не задано. Это граница черновика, а не подтверждённый исход.",
                        block.source_ids,
                        [nid],
                    )
                link(frontier, nid, evidence)
                frontier = []
            elif block.kind in {"decision", "parallel"}:
                gateway = (
                    "exclusiveGateway"
                    if block.kind == "decision"
                    else "parallelGateway"
                )
                split = node(
                    gateway,
                    block.name
                    or (
                        "Условие" if block.kind == "decision" else "Параллельная работа"
                    ),
                    evidence,
                )
                link(frontier, split, evidence)
                tails = []
                branch_refs = []
                for index, branch in enumerate(block.branches):
                    first = len(nodes)
                    exits = sequence(branch.blocks, [split], scope + (split, index))
                    entry = next(
                        (
                            f
                            for f in flows
                            if f.source == split
                            and f.target in {n.id for n in nodes[first:]}
                        ),
                        None,
                    )
                    if entry is None and exits == [split]:
                        skip = node("exclusiveGateway", "Продолжение ветви", evidence)
                        link([split], skip, evidence)
                        entry = flows[-1]
                        exits = [skip]
                    if entry is None:
                        raise OutlineCompileError("EMPTY_BRANCH")
                    if block.kind == "decision":
                        entry.condition = branch.condition
                        if branch.source_ids:
                            entry.evidence = quote(branch.source_ids)[:500]
                    tails.append(exits)
                    branch_refs.append(
                        next(
                            (
                                rid
                                for n in nodes[first:]
                                for rid in n.requirement_ids
                                if any(r.id == rid and r.kind == "action" for r in reqs)
                            ),
                            None,
                        )
                    )
                refs = [rid for rid in branch_refs if rid]
                if len(refs) >= 2:
                    sid = next(
                        (s for s in block.source_ids if s in sources), trigger_source
                    )
                    rid = requirement(
                        "choice" if block.kind == "decision" else "parallel",
                        block.name or evidence,
                        sid,
                        refs=refs,
                        source_ids=[
                            s for s in block.source_ids if s != sid and s in sources
                        ],
                    )
                    next(n for n in nodes if n.id == split).requirement_ids.append(rid)
                open_tails = [tail for tail in tails if tail]
                implicit_skip = block.kind == "decision" and len(block.branches) == 1
                if implicit_skip:
                    warn(
                        "wrong_branch",
                        "Complementary skip branch is unconfirmed",
                        block.source_ids,
                        [split],
                    )
                    open_tails.append([split])
                if not open_tails:
                    frontier = []
                elif block.kind == "parallel" and len(open_tails) != len(tails):
                    raise OutlineCompileError(
                        "PARALLEL_TERMINAL_BRANCH_HAS_CONTINUATION"
                    )
                elif len(open_tails) == 1 and not implicit_skip:
                    frontier = open_tails[0]
                else:
                    join = node(
                        gateway,
                        (
                            "Синхронизация"
                            if block.kind == "parallel"
                            else "Объединение альтернатив"
                        ),
                        evidence,
                    )
                    for tail in open_tails:
                        link(
                            tail,
                            join,
                            evidence,
                            (
                                ("Не: " + block.branches[0].condition)
                                if implicit_skip and tail == [split]
                                else None
                            ),
                        )
                    frontier = [join]
                    if block.kind == "parallel":
                        members = {
                            part.stage
                            for branch in block.branches
                            for part in control_blocks(branch.blocks)
                            if part.kind == "action"
                        }
                        completed_parallel[split] = (scope, members)
            elif block.kind == "repeat":
                correction_blocks = block.blocks
                target = used.get(block.target_stage)
                if (
                    target is None
                    and correction_blocks
                    and correction_blocks[0].kind == "action"
                    and correction_blocks[0].stage == block.target_stage
                ):
                    # Both common semantic forms mean the same review/rework
                    # motif: an explicit preceding action, or the first action
                    # owned by this repeat block. Allocate it exactly once.
                    frontier = sequence(correction_blocks[:1], frontier, scope)
                    correction_blocks = correction_blocks[1:]
                    target = used[block.target_stage]
                if target is None and block.target_stage in stages:
                    frontier = sequence(
                        [OutlineBlock(kind="action", stage=block.target_stage)],
                        frontier,
                        scope,
                    )
                    target = used[block.target_stage]
                if target is None:
                    raise OutlineCompileError("UNKNOWN_REPEAT_TARGET")
                after_repeat = []
                # A semantic guard restating this repeat is redundant control,
                # not a second decision inside the correction route. Preserve
                # the explicit negative branch as continuation after the loop.
                if (
                    len(correction_blocks) == 1
                    and correction_blocks[0].kind == "decision"
                ):
                    guard = correction_blocks[0]
                    topics = _lemmas(block.repeat_when, {"NOUN", "PROPN"})

                    def negative(text):
                        return bool(
                            re.search(
                                r"\b(?:нет|не|no|not|without)\b", text or "", re.I
                            )
                        )

                    matches = bool(
                        topics & _lemmas(guard.name or "", {"NOUN", "PROPN"})
                    )
                    matches = (
                        matches
                        and bool(guard.source_ids)
                        and set(guard.source_ids) <= set(block.source_ids)
                    )
                    positive = [b for b in guard.branches if not negative(b.condition)]
                    exits = [b for b in guard.branches if negative(b.condition)]
                    if (
                        matches
                        and len(positive) == 1
                        and len(exits) <= 1
                        and (exits or block.exit_when)
                    ):
                        correction_blocks = positive[0].blocks
                        after_repeat = exits[0].blocks if exits else []
                correction_blocks = [
                    *rework_prefix.get(id(block), []),
                    *correction_blocks,
                ]
                # A target already executed in this scope is the destination
                # of the backedge, not additional work on the rework route.
                correction_blocks = [
                    b
                    for b in correction_blocks
                    if not (b.kind == "action" and b.stage == block.target_stage)
                ]
                previous_scope = target[1]
                same_branch = scope[: len(previous_scope)] == previous_scope
                crossed = scope[len(previous_scope) :]
                crosses_and = any(
                    n.kind == "parallelGateway" and n.id in crossed for n in nodes
                )
                if not same_branch:
                    # A repeat after a completed AND group can reenter its
                    # split only when every other activity is independently
                    # named as repeated in the supplied correction. Reentering
                    # one inner task after the join would lose tokens from the
                    # other branch or skip its mandatory fresh review.
                    group = next(
                        (
                            (split, members)
                            for split, (parent, members) in completed_parallel.items()
                            if parent == scope
                            and previous_scope[: len(parent) + 1] == parent + (split,)
                            and block.target_stage in members
                        ),
                        None,
                    )
                    if group:
                        split, members = group
                        from .verb_forms import NOMINAL_ACTIONS

                        terms = {
                            key: _lemmas(
                                stages[key].name + " " + (stages[key].actor or ""),
                                {"NOUN", "PROPN", "ADJ"},
                            )
                            - set(NOMINAL_ACTIONS)
                            for key in members
                            if key in stages
                        }
                        mentions = []
                        for sid in block.source_ids:
                            if sid not in sources or not re.search(
                                r"\b(?:снова|повтор\w*|заново|again|repeat\w*)\b",
                                sources[sid],
                                re.I,
                            ):
                                continue
                            words = _lemmas(sources[sid], {"NOUN", "PROPN", "ADJ"})
                            actions = _lemmas(sources[sid], {"VERB"}) | {
                                NOMINAL_ACTIONS[n]
                                for n in words
                                if n in NOMINAL_ACTIONS
                            }
                            quantifier = re.search(
                                r"\b(?:все|оба|обе|both|all)\s+([^,.!?]+)",
                                sources[sid],
                                re.I,
                            )
                            # The quantifier must describe activity nouns,
                            # not merely "all documents" being sent again.
                            quantified = bool(
                                quantifier
                                and _lemmas(
                                    " ".join(quantifier[1].split()[:2]), {"NOUN"}
                                )
                                & set(NOMINAL_ACTIONS)
                            )
                            mentions.append((words, actions, quantified))
                        repeated = {block.target_stage}
                        for key, words in terms.items():
                            distinctive = words - set().union(
                                *(
                                    other
                                    for sibling, other in terms.items()
                                    if sibling != key
                                )
                            )
                            actions = {
                                by_action[aid]["normalized_action"]
                                for aid in claims.get(key, [])
                                if aid in by_action
                            }
                            if any(
                                actions & predicates
                                and (quantified or distinctive & mention)
                                for mention, predicates, quantified in mentions
                            ):
                                repeated.add(key)
                        if members <= repeated:
                            if split not in parallel_entries:
                                # Initial entry and repeat are alternatives,
                                # not incoming tokens to synchronize at AND.
                                merge = node(
                                    "exclusiveGateway",
                                    "Начать параллельные проверки",
                                    evidence,
                                )
                                for flow in flows:
                                    if flow.target == split:
                                        flow.target = merge
                                link([merge], split, evidence)
                                parallel_entries[split] = merge
                            target = (parallel_entries[split], scope)
                            same_branch = True
                            crosses_and = False
                if not same_branch or crosses_and:
                    raise OutlineCompileError("REPEAT_SCOPE")
                decision = node("exclusiveGateway", block.repeat_when, evidence)
                link(frontier, decision, evidence)
                first = len(nodes)
                if correction_blocks:
                    rework = sequence(
                        correction_blocks, [decision], scope + (decision, "rework")
                    )
                    entry = next(
                        (
                            f
                            for f in flows
                            if f.source == decision
                            and f.target in {n.id for n in nodes[first:]}
                        ),
                        None,
                    )
                    if entry is None or not rework:
                        raise OutlineCompileError("REPEAT_BODY_MUST_RETURN")
                    entry.condition = block.repeat_when
                    link(rework, target[0], evidence)
                else:
                    link([decision], target[0], evidence, block.repeat_when)
                # Carry a pending exit, materialized by the next semantic block.
                exit_node = node("exclusiveGateway", "Выход из повторения", evidence)
                link(
                    [decision],
                    exit_node,
                    evidence,
                    block.exit_when or ("Не: " + block.repeat_when),
                )
                frontier = [exit_node]
                refs = (
                    stage_reqs.get(block.target_stage, [])[:1]
                    + [
                        rid
                        for n in nodes[first:]
                        for rid in n.requirement_ids
                        if any(r.id == rid and r.kind == "action" for r in reqs)
                    ][:1]
                )
                if refs:
                    sid = next(
                        (s for s in block.source_ids if s in sources), trigger_source
                    )
                    rid = requirement(
                        "loop",
                        block.repeat_when,
                        sid,
                        refs=refs,
                        source_ids=[
                            s for s in block.source_ids if s != sid and s in sources
                        ],
                    )
                    next(n for n in nodes if n.id == decision).requirement_ids.append(
                        rid
                    )
                if after_repeat:
                    frontier = sequence(after_repeat, frontier, scope)
        return frontier

    frontier = sequence(outline.blocks, ["start"], ())
    if frontier:
        end = node(
            "endEvent",
            "Продолжение не описано" if pending_tail else "Завершение",
            quote([trigger_source]),
        )
        link(frontier, end, quote([trigger_source]))
        if pending_tail:
            warn(
                "incomplete_process",
                "Продолжение ещё не задано. Показана только известная часть процесса.",
                [trigger_source],
                [end],
            )
    for item in nodes:
        if (
            item.kind in {"task", "userTask", "scriptTask"}
            and label_actions(item.name)
            and not _lemmas(item.name, {"NOUN", "PROPN"})
        ):
            warn(
                "weak_task_label",
                "В названии действия не указан объект работы. Уточните, что нужно "
                + item.name.lower()
                + ".",
                nodes=[item.id],
            )
    # Eliminate only pass-through placeholders by the existing normalization.
    plan = ProcessPlan(
        title=restore(outline.title),
        start_event=trigger_label,
        start_evidence=quote([trigger_source])[:500],
        start_requirement_ids=[trigger_rid],
        lanes=participants,
        actor_aliases={k: v for k, v in aliases.items() if k != v},
        nodes=[n.model_dump() for n in nodes],
        flows=[f.model_dump() for f in flows],
    )
    requirements = Requirements(process=True, participants=participants, items=reqs)
    compile_plan(plan)
    tokens = analyze_tokens(plan)
    if tokens["deadlocks"]:
        raise OutlineCompileError("COMPILER_TOKEN_DEADLOCK")
    return CompiledOutline(plan, requirements, warnings, stage_reqs, actors)
