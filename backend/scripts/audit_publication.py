"""Inspect publishable files and Git blobs; report locations, never secret values.

This small heuristic check complements manual review. It does not certify that
all PII, credentials or third-party publication restrictions have been found.
"""

import argparse
import hashlib
import json
import re
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SECRET_PATTERNS = {
    "hf_token": re.compile(rb"\bhf_[A-Za-z0-9]{24,}\b"),
    "github_token": re.compile(
        rb"\b(?:gh[pousr]_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{40,})\b"
    ),
    "private_key": re.compile(rb"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----"),
    "credential_url": re.compile(
        rb"(?:postgres(?:ql)?|mysql)://[^\s/:$\{]+:[^\s/@$\{]+@"
    ),
}


def git(*arguments: str) -> bytes:
    return subprocess.check_output(["git", *arguments], cwd=ROOT)


def private_path(name: str) -> bool:
    path = Path(name)
    if any(
        part
        in {
            ".git",
            ".state",
            ".secrets",
            "secrets",
            "credentials",
            "work",
            "backups",
            "node_modules",
            ".venv",
            ".idea",
            ".codex",
        }
        for part in path.parts
    ):
        return True
    if path.name.startswith(".env") and not path.name.endswith((".example", ".sample")):
        return True
    return path.suffix in {
        ".key",
        ".pem",
        ".p12",
        ".pfx",
        ".db",
        ".sqlite",
        ".sqlite3",
        ".dump",
    }


def inspect_content(data: bytes, location: str) -> list[dict]:
    findings = []
    for category, pattern in SECRET_PATTERNS.items():
        match = pattern.search(data)
        if match:
            findings.append(
                {
                    "location": location,
                    "category": category,
                    "line": data[: match.start()].count(b"\n") + 1,
                }
            )
    return findings


def scan_current() -> dict:
    names = sorted(
        set(
            git("ls-files", "--cached", "--others", "--exclude-standard", "-z")
            .decode()
            .split("\0")
        )
        - {""}
    )
    findings, local_paths, large = [], [], []
    checked = 0
    for name in names:
        path = ROOT / name
        if not path.is_file():
            continue  # A tracked deletion is absent from the proposed snapshot.
        checked += 1
        if private_path(name):
            findings.append({"location": name, "category": "private_path"})
        data = path.read_bytes()
        findings.extend(inspect_content(data, name))
        if b"/Users/" in data or b"C:\\Users\\" in data:
            local_paths.append(name)
        if len(data) > 5 * 1024 * 1024:
            large.append({"path": name, "bytes": len(data)})
    return {
        "checked_files": checked,
        "findings": findings,
        "local_path_candidates": local_paths,
        "large_files": large,
    }


def scan_history() -> dict:
    """Read each reachable blob once, including files deleted from the worktree."""
    objects = git("rev-list", "--objects", "--all").decode().splitlines()
    findings, private_names, local_paths = [], [], []
    checked = 0
    for line in objects:
        object_id, _, name = line.partition(" ")
        if not name or git("cat-file", "-t", object_id).strip() != b"blob":
            continue
        checked += 1
        data = git("cat-file", "blob", object_id)
        location = object_id + ":" + name
        findings.extend(inspect_content(data, location))
        if private_path(name):
            private_names.append(location)
        if b"/Users/" in data or b"C:\\Users\\" in data:
            local_paths.append(location)
    return {
        "checked_blobs": checked,
        "findings": findings,
        "private_path_candidates": private_names,
        "local_path_candidates": local_paths,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--output", type=Path, default=ROOT / "work/finalization/publication-audit.json"
    )
    args = parser.parse_args()
    report = {
        "git_revision": git("rev-parse", "HEAD").decode().strip(),
        "current": scan_current(),
        "history": scan_history(),
    }
    report["scanner_sha256"] = hashlib.sha256(Path(__file__).read_bytes()).hexdigest()
    report["limitations"] = [
        "Signature-based credential search; arbitrary passwords and all PII are not detected.",
        "History covers locally reachable refs; remote-only/unreachable objects are not scanned.",
        "Publication rights require the author's review; images need visual inspection.",
    ]
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
    counts = {stage: len(report[stage]["findings"]) for stage in ("current", "history")}
    print(
        json.dumps(
            {
                "findings": counts,
                "report": str(args.output.relative_to(ROOT))
                if args.output.is_relative_to(ROOT)
                else args.output.name,
            }
        )
    )
    return int(
        any(counts.values()) or bool(report["history"]["private_path_candidates"])
    )


if __name__ == "__main__":
    raise SystemExit(main())
