"""Check local Markdown links in the public documentation without network access."""

import re
from pathlib import Path
from urllib.parse import unquote

ROOT = Path(__file__).resolve().parents[2]


def main() -> int:
    documents = [
        ROOT / "README.md",
        *(ROOT / "docs").glob("*.md"),
        *(ROOT / "evaluation").rglob("*.md"),
    ]
    errors = []
    for document in documents:
        text = re.sub(r"```.*?```", "", document.read_text(), flags=re.S)
        for target in re.findall(r"\[[^\]]*\]\(([^)]+)\)", text):
            target = target.split("#", 1)[0].split(' "', 1)[0].strip("<>")
            if not target or re.match(r"[a-zA-Z][a-zA-Z0-9+.-]*:", target):
                continue
            destination = document.parent / unquote(target)
            if Path(target).is_absolute() or not destination.exists():
                errors.append(
                    f"{document.relative_to(ROOT)}: invalid local link {target}"
                )
    for error in errors:
        print(error)
    print(
        f"Checked {len(documents)} public Markdown documents; broken links: {len(errors)}"
    )
    return int(bool(errors))


if __name__ == "__main__":
    raise SystemExit(main())
