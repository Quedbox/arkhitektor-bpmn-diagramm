"""Export inspectable replay metrics without mixing model and authored responses."""

import csv
from collections import Counter
from pathlib import Path

ORIGIN_NAMES = {
    "historical_model_response": "Сохранённые модельные ответы",
    "authored_contract_fixture": "Ручные контрактные примеры",
    "live_model_response": "Ответы live-запуска",
}


def aggregate(rows: list[dict], stage: str) -> dict:
    values = [row[stage] for row in rows if stage in row]
    covered = sum(value["covered"] for value in values)
    expected = sum(value["expected_actions"] for value in values)
    return {
        "covered": covered,
        "expected_actions": expected,
        "label_coverage": covered / expected if expected else None,
        "actor_correct": sum(value["actor_correct"] for value in values),
        "actor_compared": sum(value["actor_compared"] for value in values),
        "relations_passed": sum(value["relations_passed"] for value in values),
        "relations_total": sum(len(value["relations"]) for value in values),
        "status_correct": sum(value["status_correct"] for value in values),
    }


def write_csv(path: Path, rows: list[dict]) -> None:
    if not rows:
        return
    with path.open("w", encoding="utf-8", newline="") as output:
        writer = csv.DictWriter(output, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)


def metric_rows(report: dict) -> tuple[list[dict], list[dict]]:
    """Keep failed candidates and each stage's denominator in the exported data."""
    per_case = []
    errors = []
    for row in report["cases"]:
        for stage in ("raw", "processed"):
            if stage not in row:
                continue
            value = row[stage]
            per_case.append(
                {
                    "case": row["case"],
                    "origin": row.get("origin", "unknown"),
                    "stage": stage,
                    "covered_labels": value["covered"],
                    "expected_labels": value["expected_actions"],
                    "label_coverage": value["label_coverage"],
                    "actor_correct": value["actor_correct"],
                    "actor_compared": value["actor_compared"],
                    "relations_passed": value["relations_passed"],
                    "relations_total": len(value["relations"]),
                    "status": value["status"],
                    "status_correct": value["status_correct"],
                    "xsd_valid": row.get("xml_valid") if stage == "processed" else "",
                    "pipeline_error": row.get("pipeline_error", "")
                    if stage == "processed"
                    else "",
                }
            )
            categories = {
                "uncovered_regex_labels": len(value["missing"]),
                "unmatched_label_nodes": len(value["unmatched_nodes"]),
                "actor_mismatches_among_matched": value["actor_compared"]
                - value["actor_correct"],
                "status_mismatch": int(not value["status_correct"]),
            }
            failed_relations = Counter(
                r["kind"] for r in value["relations"] if not r["passed"]
            )
            categories.update(
                {"relation_" + kind: count for kind, count in failed_relations.items()}
            )
            if stage == "processed" and row.get("pipeline_error"):
                categories["compiler_rejection"] = 1
            for category, count in categories.items():
                if count:
                    errors.append(
                        {
                            "case": row["case"],
                            "origin": row.get("origin", "unknown"),
                            "stage": stage,
                            "category": category,
                            "count": count,
                        }
                    )
    return per_case, errors


def write_plots(report: dict, output: Path) -> None:
    # Imported only by the report command; the application does not need plotting.
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    groups = list(report["by_origin"])
    for filename, numerator, denominator, title in [
        (
            "action_coverage.png",
            "covered",
            "expected_actions",
            "Покрытие ожидаемых regex-меток действий",
        ),
        (
            "control_flow_checks.png",
            "relations_passed",
            "relations_total",
            "Пройденные проверки управляющих связей",
        ),
    ]:
        figure, axis = plt.subplots(figsize=(9, 4.7), layout="constrained")
        for offset, stage, label, color in [
            (-0.19, "raw", "Исходный outline", "#718096"),
            (0.19, "processed", "После обработки", "#237a70"),
        ]:
            values = [report["by_origin"][origin][stage] for origin in groups]
            heights = [
                100 * value[numerator] / value[denominator] if value[denominator] else 0
                for value in values
            ]
            bars = axis.bar(
                [i + offset for i in range(len(groups))],
                heights,
                width=0.36,
                label=label,
                color=color,
            )
            axis.bar_label(
                bars,
                labels=[f"{value[numerator]}/{value[denominator]}" for value in values],
                padding=4,
            )
        axis.set_xticks(
            range(len(groups)),
            [
                ORIGIN_NAMES.get(origin, origin)
                + f"\nn={report['by_origin'][origin]['cases']}"
                for origin in groups
            ],
        )
        axis.set_ylim(0, 113)
        axis.set_yticks([0, 25, 50, 75, 100])
        axis.set_ylabel("Доля, %")
        axis.set_title(title, pad=16)
        axis.legend(loc="lower left")
        axis.spines[["top", "right"]].set_visible(False)
        axis.set_axisbelow(True)
        axis.yaxis.grid(True, alpha=0.2)
        figure.savefig(output / filename, dpi=160)
        plt.close(figure)


def write_report(report: dict, output: Path) -> None:
    """Write tables, two figures and a readable report from the same JSON result."""
    output.mkdir(parents=True, exist_ok=True)
    summary = []
    for origin, group in report["by_origin"].items():
        for stage in ("raw", "processed"):
            summary.append(
                {
                    "origin": origin,
                    "cases": group["cases"],
                    "stage": stage,
                    "rejected_candidates": group["rejected"]
                    if stage == "processed"
                    else 0,
                    **group[stage],
                }
            )
    per_case, errors = metric_rows(report)
    write_csv(output / "evaluation_summary.csv", summary)
    write_csv(output / "per_case_metrics.csv", per_case)
    write_csv(output / "error_analysis.csv", errors)
    write_plots(report, output)

    lines = [
        "# Offline-оценка BPMN Architect",
        "",
        f"Эксперимент: `{report['experiment_id']}`. Дата UTC: {report['generated_at']}.",
        f"Режим: `{report['mode']}`. Реальных inference-вызовов: {report['live_calls']}.",
        "",
        "## Методика",
        "",
        "Один сохранённый ответ оценивается до и после действующей обработки. "
        "Regex-алиасы сопоставляют подписи с аннотациями. Это покрытие меток, а не семантическая точность. "
        "Исполнитель оценивается только среди сопоставленных меток; знаменатель указан отдельно. "
        "Порядок проверяется с учётом обходного пути, цикл — возвратом к указанному действию. "
        "Отклонённый компилятором кандидат получает нулевое итоговое покрытие. "
        "Исходному outline XSD не применяется. Статус относится к форме ответа/наличию вопросов, "
        "а не к runtime-статусу ACCEPTED.",
        "",
        "## Результаты по происхождению ответов",
        "",
        "| Ответы | n | Метки: до → после | Связи: до → после | Отказы компиляции |",
        "|---|---:|---:|---:|---:|",
    ]
    for origin, group in report["by_origin"].items():
        raw, final = group["raw"], group["processed"]
        lines.append(
            f"| {ORIGIN_NAMES.get(origin, origin)} | {group['cases']} | "
            f"{raw['covered']}/{raw['expected_actions']} → {final['covered']}/{final['expected_actions']} | "
            f"{raw['relations_passed']}/{raw['relations_total']} → {final['relations_passed']}/{final['relations_total']} | {group['rejected']} |"
        )
    lines += [
        "",
        "![Покрытие меток](action_coverage.png)",
        "",
        "![Проверки связей](control_flow_checks.png)",
        "",
        "## Отдельные случаи",
        "",
        "| Случай | Метки: до → после | Связи после | XSD | Ошибка |",
        "|---|---:|---:|---|---|",
    ]
    for row in report["cases"]:
        if "raw" not in row:
            lines.append(
                f"| {row['case']} | — | — | — | {row.get('error', 'unknown')} |"
            )
            continue
        raw, final = row["raw"], row["processed"]
        lines.append(
            f"| {row['case']} | {raw['covered']} → {final['covered']}/{final['expected_actions']} | "
            f"{final['relations_passed']}/{len(final['relations'])} | {row.get('xml_valid')} | {row.get('pipeline_error', '')} |"
        )
    lines += [
        "",
        "## Ошибки и ограничения",
        "",
        "`error_analysis.csv` содержит пропуски меток, несопоставленные узлы, ошибки исполнителей "
        "и выбранных связей, а также отказы компиляции. Эти категории пересекаются: отказ может "
        "обнулить покрытие и связи. Их нельзя складывать в число независимых бизнес-ошибок.",
        "",
        "Два исторических модельных ответа не имеют зафиксированных модели и версии промпта. "
        "Остальные десять ответов созданы вручную. Разметка не проверена независимым экспертом; "
        "входы известны разработчику. Набор не является blind-бенчмарком. Ухудшения на контрактных "
        "примерах сохранены. Latency, стоимость и качество живой модели здесь не измеряются.",
        "",
        "## Воспроизведение",
        "",
        "Из корня репозитория:",
        "",
        "```bash",
        "backend/.venv/bin/python backend/scripts/evaluate.py --artifacts",
        "```",
        "",
        "JSON содержит Git revision, признак dirty, хеши кода/разметки/ответов и конфигурацию. "
        "Время и experiment_id будут новыми; метрики на тех же входах должны совпасть.",
        "",
    ]
    (output / "evaluation_report.md").write_text("\n".join(lines), encoding="utf-8")
