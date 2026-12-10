"""Start the isolated portfolio stack; credentials are bootstrapped separately."""

import argparse
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--no-build", action="store_true")
    args = parser.parse_args()
    command = ["docker", "compose", "-f", "compose.yaml", "up", "-d", "--wait"]
    if not args.no_build:
        command.append("--build")
    subprocess.run(command, cwd=ROOT, check=True)
    print("Open http://localhost:8080 (or WEB_PORT from .env).")
    print(
        "First run: docker compose exec api python scripts/bootstrap_admin.py --username admin"
    )


if __name__ == "__main__":
    main()
