"""One evidence-based localization policy for verified results and drafts."""

EXPLANATIONS = {
    "Aggregation evidence or semantic stage boundaries are unconfirmed": "Не удалось подтвердить объединение действий и границы этапа.",
    "Requirement has no matching element": "Для явно указанного действия или результата не найден элемент диаграммы.",
    "Task has no action requirement": "Не удалось связать задачу с явно указанным действием.",
    "Actor differs from source requirement": "Исполнитель отличается от указанного в описании.",
    "Plan lanes differ from declared participants": "Дорожки отличаются от указанного состава участников.",
    "Explicit work must be represented as an activity": "Явно указанное действие должно присутствовать как задача.",
    "Source-action binding is unconfirmed; no graph reference was guessed": "Не удалось подтвердить привязку к исходному действию.",
    "Canonical actor alias is unconfirmed": "Не удалось однозначно сопоставить название исполнителя.",
    "Source-action binding is unconfirmed; preserved the structural candidate for review": "Структура сохранена, но привязка к исходным действиям требует сверки.",
    "Aggregated activity lacks evidence for every explicit action": "Не удалось подтвердить каждое действие в объединённой задаче.",
    "Action has no activity mapping": "Исходное действие не связано с задачей диаграммы.",
    "Actor mapping is unconfirmed": "Не удалось подтвердить исполнителя задачи.",
    "Repeat equivalence is unconfirmed": "Не удалось подтвердить, что повтор возвращается к тому же этапу.",
}


def localize_explanation(text):
    if text in EXPLANATIONS:
        return EXPLANATIONS[text]
    import re

    if not re.search("[А-Яа-яЁё]", text):
        return "Не удалось подтвердить соответствие действия, исполнителя или маршрута исходному описанию. Сверьте отмеченные элементы."
    return text


def warning_issue(finding, plan, reqs, graph):
    direct = [
        graph.source_node_ids[n] for n in finding.node_ids if n in graph.source_node_ids
    ]
    context = []
    by_id = {r.id: r for r in reqs.items}
    for rid in finding.requirement_ids:
        r = by_id.get(rid)
        if not r:
            continue
        context.extend(
            graph.source_node_ids[n.id]
            for ref in r.refs
            for n in plan.nodes
            if ref in n.requirement_ids and n.id in graph.source_node_ids
        )
        if r.kind == "trigger" and rid in plan.start_requirement_ids:
            context.append(graph.source_node_ids["start"])
        context.extend(
            graph.source_flow_ids[(f.source, f.target)]
            for f in plan.flows
            if rid in f.requirement_ids
        )
    uncertain = any(
        word in finding.explanation.casefold()
        for word in ("unconfirmed", "не удалось подтвердить", "lacks evidence")
    )
    return {
        "kind": finding.kind,
        "explanation": localize_explanation(finding.explanation),
        "quote": finding.quote,
        "source_id": finding.source_id,
        "requirement_ids": finding.requirement_ids,
        "node_ids": finding.node_ids,
        "element_ids": list(dict.fromkeys(direct or context)),
        "anchor_is_context": not bool(direct),
        "confirmation": finding.confirmation
        or ("unconfirmed" if uncertain else "confirmed"),
    }
