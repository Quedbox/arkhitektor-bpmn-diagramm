"""Evaluation correctness is independent from the runtime semantic verifier."""

import hashlib
import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from app.provider import ProviderError
from reporting import aggregate, metric_rows, write_csv

from evaluation import Diagram, evaluate_replay, score

ROOT = Path(__file__).resolve().parents[2]


def gold():
    return {
        "expected_status": "completed",
        "actions": [
            {"id": "review", "pattern": "review", "actor": "Clerk"},
            {"id": "archive", "pattern": "archive", "actor": "Auditor"},
        ],
        "relations": [{"kind": "order", "actions": ["review", "archive"]}],
    }


def test_scorer_exposes_omission_wrong_actor_and_unknown_stage():
    diagram = Diagram(
        nodes={
            "start": {"kind": "startEvent", "name": ""},
            "r": {"kind": "task", "name": "Review form", "actor": "Someone"},
            "x": {"kind": "task", "name": "Delete form", "actor": "Someone"},
        },
        flows=[("start", "r"), ("r", "x")],
    )
    result = score(diagram, gold())
    assert result["missing"] == ["archive"] and result["unmatched_nodes"] == ["x"]
    assert result["actor_correct"] == 0 and result["relations_passed"] == 0


def test_order_check_rejects_a_bypass():
    diagram = Diagram(
        nodes={
            "start": {"kind": "startEvent", "name": ""},
            "r": {"kind": "task", "name": "Review form", "actor": "Clerk"},
            "a": {"kind": "task", "name": "Archive form", "actor": "Auditor"},
        },
        flows=[("start", "r"), ("r", "a"), ("start", "a")],
    )
    assert score(diagram, gold())["relations_passed"] == 0
    diagram.flows.remove(("start", "a"))
    assert score(diagram, gold())["relations_passed"] == 1

    # An aggregate task does not prove the order of its internal actions.
    diagram.nodes["r"]["name"] = "Review and archive form"
    del diagram.nodes["a"]
    diagram.flows = [("start", "r")]
    assert score(diagram, gold())["relations_passed"] == 0


def test_cycle_to_another_task_does_not_confirm_requested_loop():
    expected = gold()
    expected["relations"] = [{"kind": "loop", "actions": ["review"]}]
    diagram = Diagram(
        nodes={
            "start": {"kind": "startEvent", "name": ""},
            "r": {"kind": "task", "name": "Review form", "actor": "Clerk"},
            "a": {"kind": "task", "name": "Archive form", "actor": "Auditor"},
        },
        flows=[("start", "r"), ("r", "a"), ("a", "a")],
    )
    assert score(diagram, expected)["relations_passed"] == 0
    diagram.flows[-1] = ("a", "r")
    assert score(diagram, expected)["relations_passed"] == 1


def test_all_gold_quotes_and_input_hashes_match_sources():
    cases = json.loads((ROOT / "evaluation/cases.json").read_text())["cases"]
    assert len(cases) == 12 and len({case["id"] for case in cases}) == 12
    for case in cases:
        text = (ROOT / case["input"]).read_text()
        assert hashlib.sha256(text.encode()).hexdigest() == case["input_sha256"]
        assert all(action["quote"] in text for action in case["actions"])


def test_offline_replay_never_calls_transport(monkeypatch):
    monkeypatch.setattr(
        "httpx.Client.post",
        lambda *a, **k: pytest.fail("Offline replay attempted network"),
    )
    cases = json.loads((ROOT / "evaluation/cases.json").read_text())["cases"]
    case = next(case for case in cases if case["id"] == "41_qa_manual_document")
    replay = json.loads(
        (ROOT / "evaluation/replays/41_qa_manual_document.json").read_text()
    )
    result = evaluate_replay(replay, case)
    assert result["xml_valid"] and result["processed"]["expected_actions"] == 5


def test_global_live_budget_stops_before_extra_request():
    import importlib.util

    spec = importlib.util.spec_from_file_location(
        "evaluation_cli", ROOT / "backend/scripts/evaluate.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    calls = []
    provider = SimpleNamespace(
        model_id="synthetic",
        schema_fallback=True,
        complete=lambda *a: (calls.append(1) or SimpleNamespace(text="{}", tokens=0)),
    )
    limited = module.BudgetedProvider(provider, 2)
    limited.complete(None, [], {}, 10)
    limited.complete(None, [], {}, 10)
    with pytest.raises(ProviderError, match="EVALUATION_CALL_BUDGET_EXCEEDED"):
        limited.complete(None, [], {}, 10)
    assert len(calls) == 2


def test_rejected_candidate_remains_in_metric_denominators():
    rejected = score(Diagram(status="invalid"), gold())
    summary = aggregate([{"processed": rejected}], "processed")
    assert summary["covered"] == 0 and summary["expected_actions"] == 2
    assert summary["relations_passed"] == 0 and summary["relations_total"] == 1
    rows, errors = metric_rows(
        {
            "cases": [
                {
                    "case": "rejected",
                    "origin": "authored_contract_fixture",
                    "raw": rejected,
                    "processed": rejected,
                    "pipeline_error": "ValidationError",
                    "xml_valid": False,
                }
            ]
        }
    )
    assert len(rows) == 2
    assert rows[1]["pipeline_error"] == "ValidationError"
    assert any(
        row["category"] == "compiler_rejection" and row["count"] == 1 for row in errors
    )


def test_csv_preserves_values_and_does_not_include_unsupported_precision(tmp_path):
    import csv

    result = score(Diagram(status="invalid"), gold())
    assert "label_precision" not in result and "action_recall" not in result
    rows, _ = metric_rows(
        {
            "cases": [
                {
                    "case": "bad",
                    "origin": "authored_contract_fixture",
                    "processed": result,
                }
            ]
        }
    )
    path = tmp_path / "metrics.csv"
    write_csv(path, rows)
    with path.open() as source:
        row = next(csv.DictReader(source))
    assert row["expected_labels"] == "2" and row["covered_labels"] == "0"


def test_replay_cli_ignores_live_environment(monkeypatch, tmp_path):
    import importlib.util

    spec = importlib.util.spec_from_file_location(
        "replay_cli", ROOT / "backend/scripts/evaluate.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.setenv("MODEL_PROVIDER", "hf")
    monkeypatch.setenv("HF_TOKEN", "synthetic-not-a-credential")
    monkeypatch.setattr(
        "app.worker.make_provider",
        lambda: pytest.fail("Replay created a live provider"),
    )
    monkeypatch.setattr(
        "sys.argv",
        ["evaluate.py", "--case", "41_qa_manual_document", "--output", str(tmp_path)],
    )
    assert module.main() == 0
    report = json.loads((tmp_path / "report.json").read_text())
    assert report["live_calls"] == 0 and report["mode"] == "replay"
    assert report["configuration"]["version"] == "evaluation-v2"
    assert report["cases"][0]["input_sha256"] and report["cases"][0]["replay_sha256"]


def test_python_suite_blocks_dns_even_for_local_inference():
    import socket

    with pytest.raises(RuntimeError, match="OFFLINE_NETWORK_BLOCKED"):
        socket.getaddrinfo("localhost", 11434)
    with socket.socket() as connection:
        with pytest.raises(RuntimeError, match="OFFLINE_NETWORK_BLOCKED"):
            connection.connect(("127.0.0.1", 11434))
