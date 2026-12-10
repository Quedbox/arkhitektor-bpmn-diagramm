"""Replay semantic responses by default. Live inference needs an explicit budget."""

import argparse
import hashlib
import json
import logging
import platform
import subprocess
import sys
from contextlib import nullcontext
from datetime import datetime, timezone
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "backend")]
from offline import block_network
from reporting import aggregate, write_report

from evaluation import evaluate_replay


class BudgetedProvider:
    def __init__(self, provider, maximum):
        self.provider = provider
        self.model_id = provider.model_id
        self.schema_fallback = provider.schema_fallback
        self.retry_max_tokens = (
            provider.retry_max_tokens if hasattr(provider, "retry_max_tokens") else 8192
        )
        self.max_tokens = getattr(provider, "max_tokens", self.retry_max_tokens)
        self.maximum, self.calls = maximum, 0

    def complete(self, client, messages, response_format, max_tokens):
        from app.provider import ProviderError

        if self.calls >= self.maximum:
            raise ProviderError("EVALUATION_CALL_BUDGET_EXCEEDED")
        self.calls += 1
        return self.provider.complete(client, messages, response_format, max_tokens)


def live_response(case, provider):
    from app.connector import BpmnConnector, ConnectorError

    state = {"text": (ROOT / case["input"]).read_text()}
    try:
        result = BpmnConnector(provider).generate(state)
    except ConnectorError as error:
        if error.code != "NO_PROCESS":
            raise
        result = {}
    outline = state.get("responses", {}).get("outline")
    if not outline:
        raise ValueError("No accepted outline response to evaluate")
    return dict(
        origin="live_model_response",
        model_id=provider.model_id,
        outline=outline,
        sources=state["sources"],
        final_plan=result.get("plan"),
    )


def git_metadata():
    """A source export may have no .git; report that instead of inventing a revision."""
    try:
        revision = subprocess.check_output(
            ["git", "rev-parse", "HEAD"],
            cwd=ROOT,
            stderr=subprocess.DEVNULL,
            text=True,
        ).strip()
        dirty = bool(
            subprocess.check_output(
                ["git", "status", "--porcelain"],
                cwd=ROOT,
                text=True,
            ).strip()
        )
        return revision, dirty
    except (OSError, subprocess.CalledProcessError):
        return None, None


def runtime_versions():
    packages = {}
    for name in (
        "pydantic",
        "spacy",
        "pymorphy3",
        "presidio-analyzer",
        "lxml",
        "ru-core-news-sm",
        "en-core-web-sm",
    ):
        try:
            packages[name] = version(name)
        except PackageNotFoundError:
            packages[name] = None
    return {"python": platform.python_version(), "packages": packages}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", choices=["replay", "live"], default="replay")
    parser.add_argument("--case", action="append")
    parser.add_argument("--replays", type=Path, default=ROOT / "evaluation/replays")
    parser.add_argument(
        "--output", type=Path, default=ROOT / "examples/generated/evaluation"
    )
    parser.add_argument("--confirm-live-calls", action="store_true")
    parser.add_argument("--max-calls", type=int)
    parser.add_argument(
        "--artifacts",
        action="store_true",
        help="Also export CSV, PNG and a Markdown report (requires requirements-dev.txt)",
    )
    args = parser.parse_args()
    if args.mode == "live" and (
        not args.confirm_live_calls or not args.max_calls or args.max_calls < 1
    ):
        parser.error("Live mode requires --confirm-live-calls and positive --max-calls")
    cases = json.loads((ROOT / "evaluation/cases.json").read_text())["cases"]
    if args.case:
        unknown = set(args.case) - {case["id"] for case in cases}
        if unknown:
            parser.error("Unknown synthetic cases: " + ", ".join(sorted(unknown)))
        cases = [case for case in cases if case["id"] in args.case]
    provider = None
    if args.mode == "live":
        from dotenv import load_dotenv

        load_dotenv(ROOT / ".env")
        from app.privacy import enforce_provider_policy
        from app.provider import FixtureProvider
        from app.worker import make_provider

        base = make_provider()
        if isinstance(base, FixtureProvider):
            parser.error("Live evaluation needs HF or Ollama, not the fixed fixture")
        enforce_provider_policy(base)
        provider = BudgetedProvider(base, args.max_calls)
    args.output.mkdir(parents=True, exist_ok=True)
    logging.getLogger("presidio-analyzer").setLevel(logging.ERROR)
    revision, dirty = git_metadata()
    now = datetime.now(timezone.utc)
    report = dict(
        experiment_id="replay-" + now.strftime("%Y%m%dT%H%M%S.%fZ")
        if args.mode == "replay"
        else "live-" + now.strftime("%Y%m%dT%H%M%S.%fZ"),
        generated_at=now.isoformat(),
        git_revision=revision,
        git_dirty=dirty,
        configuration={
            "version": "evaluation-v2",
            "processing": "full_existing_pipeline",
            "matching": "annotated_regex_aliases",
        },
        mode=args.mode,
        live_calls=0,
        cases=[],
    )
    report["runtime"] = runtime_versions()
    # Block DNS and connections even if a future postprocessor accidentally
    # creates an inference client. HTTP mocks do not open network sockets.
    with block_network() if args.mode == "replay" else nullcontext():
        report["cases"] = evaluate_cases(cases, args, provider)
    report["by_origin"] = {}
    for origin in sorted({row.get("origin", "unknown") for row in report["cases"]}):
        rows = [
            row for row in report["cases"] if row.get("origin", "unknown") == origin
        ]
        report["by_origin"][origin] = dict(
            cases=len(rows),
            rejected=sum("pipeline_error" in row for row in rows),
            raw=aggregate(rows, "raw"),
            processed=aggregate(rows, "processed"),
        )
    source_files = sorted((ROOT / "backend/app").rglob("*.py")) + [
        ROOT / "backend/evaluation.py",
        ROOT / "backend/reporting.py",
        ROOT / "backend/offline.py",
        Path(__file__).resolve(),
    ]
    report["code_sha256"] = hashlib.sha256(
        b"".join(
            str(path.relative_to(ROOT)).encode() + b"\0" + path.read_bytes() + b"\0"
            for path in source_files
        )
    ).hexdigest()
    report["annotation_sha256"] = hashlib.sha256(
        (ROOT / "evaluation/cases.json").read_bytes()
    ).hexdigest()
    report["live_calls"] = provider.calls if provider else 0
    (args.output / "report.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2) + "\n"
    )
    if args.artifacts:
        write_report(report, args.output)
    return int(any("error" in row for row in report["cases"]))


def evaluate_cases(cases, args, provider):
    rows = []
    for case in cases:
        row = dict(case=case["id"])
        try:
            actual_hash = hashlib.sha256(
                (ROOT / case["input"]).read_bytes()
            ).hexdigest()
            if actual_hash != case["input_sha256"]:
                raise ValueError(
                    "Input changed; review the gold annotation before rerunning"
                )
            replay = (
                live_response(case, provider)
                if provider
                else json.loads((args.replays / (case["id"] + ".json")).read_text())
            )
            row.update(origin=replay["origin"], **evaluate_replay(replay, case))
            row["input_sha256"] = actual_hash
            row["replay_sha256"] = hashlib.sha256(
                json.dumps(replay, sort_keys=True, ensure_ascii=False).encode()
            ).hexdigest()
            if provider:
                (args.output / (case["id"] + ".json")).write_text(
                    json.dumps(replay, ensure_ascii=False, indent=2) + "\n"
                )
        except Exception as error:
            # Inputs are synthetic, but do not persist arbitrary remote errors.
            row["error"] = (
                type(error).__name__ + ": " + str(error)[:240]
                if not provider
                else type(error).__name__
            )
        rows.append(row)
        print(
            case["id"]
            + ": "
            + (
                row.get("error")
                or row.get("pipeline_error")
                or f"actions {row['raw']['covered']} -> {row['processed']['covered']}/{row['processed']['expected_actions']}; relations {row['processed']['relations_passed']}/{len(row['processed']['relations'])}"
            ),
            flush=True,
        )
    return rows


if __name__ == "__main__":
    raise SystemExit(main())
