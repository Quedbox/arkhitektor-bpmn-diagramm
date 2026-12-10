"""Run browser acceptance against a fresh fixture database, never user data."""

import argparse
import os
import signal
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def unused_port() -> int:
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        return listener.getsockname()[1]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--output", type=Path, default=ROOT / "examples/generated/browser-checks"
    )
    args = parser.parse_args()
    args.output = args.output.resolve()
    args.output.mkdir(parents=True, exist_ok=True)
    state = Path(tempfile.mkdtemp(prefix="bpmn-browser-fixture-"))
    layout_port, api_port, web_port = unused_port(), unused_port(), unused_port()
    web_url = f"http://127.0.0.1:{web_port}"
    env = {
        **os.environ,
        "MODEL_PROVIDER": "fixture",
        "HF_TOKEN": "",
        "PRIVACY_MODE": "local_only",
        "EMBEDDED_WORKER": "true",
        "WORKER_CONCURRENCY": "1",
        "DATABASE_URL": "sqlite:///" + str(state / "test.sqlite3"),
        "DATA_ENCRYPTION_KEY_FILE": str(state / "test.key"),
        "LOG_DIR": str(state / "logs"),
        "LAYOUT_URL": f"http://127.0.0.1:{layout_port}/layout",
        "RENDER_URL": f"http://127.0.0.1:{layout_port}/render",
        "ALLOWED_ORIGINS": web_url,
        "COOKIE_SECURE": "false",
        "RESULT_CACHE": "false",
        "UI_URL": web_url,
        "BPMN_BROWSER_OUTPUT": str(args.output),
        "BPMN_SMOKE_USERNAME": "chat-smoke-admin",
        "BPMN_SMOKE_PASSWORD": "offline-smoke-password",
    }
    # All persistence settings are explicit before importing any application code.
    os.environ.update(env)
    sys.path.insert(0, str(ROOT / "backend"))
    from app.jobs import JobStore
    from app.product_store import ProductStore

    store = JobStore()
    try:
        ProductStore(store).create_user(
            env["BPMN_SMOKE_USERNAME"],
            env["BPMN_SMOKE_PASSWORD"],
            "admin",
            bootstrap=True,
        )
    finally:
        store.close()
    services = [
        (
            "layout",
            ["node", "src/server.js"],
            ROOT / "layout",
            {**env, "PORT": str(layout_port)},
        ),
        (
            "api",
            [
                sys.executable,
                "-m",
                "uvicorn",
                "app.main:app",
                "--host",
                "127.0.0.1",
                "--port",
                str(api_port),
            ],
            ROOT / "backend",
            env,
        ),
        (
            "web",
            ["npm", "run", "dev", "--", "--port", str(web_port), "--strictPort"],
            ROOT / "frontend",
            {**env, "API_PROXY_TARGET": f"http://127.0.0.1:{api_port}"},
        ),
    ]
    children, logs = [], []
    try:
        for name, command, directory, configuration in services:
            log = (state / (name + ".log")).open("w")
            logs.append(log)
            children.append(
                subprocess.Popen(
                    command,
                    cwd=directory,
                    env=configuration,
                    stdout=log,
                    stderr=log,
                    start_new_session=True,
                )
            )
        deadline = time.monotonic() + 40
        while time.monotonic() < deadline:
            if any(child.poll() is not None for child in children):
                raise RuntimeError("Fixture service exited; inspect the temporary logs")
            try:
                with urllib.request.urlopen(
                    web_url + "/api/health", timeout=1
                ) as response:
                    import json

                    health = json.load(response)
                if not health["provider"].startswith("fixture:"):
                    raise RuntimeError("Browser acceptance requires fixture provider")
                break
            except OSError:
                time.sleep(0.2)
        else:
            raise RuntimeError("Fixture services did not become ready")
        tests = sorted(
            str(path.relative_to(ROOT / "layout"))
            for path in (ROOT / "layout/test").glob("*.mjs")
        )
        subprocess.run(
            ["node", "--test", "--test-concurrency=1", *tests],
            cwd=ROOT / "layout",
            env=env,
            check=True,
        )
        return 0
    finally:
        for child in reversed(children):
            try:
                os.killpg(child.pid, signal.SIGTERM)
            except ProcessLookupError:
                pass
        for child in reversed(children):
            try:
                child.wait(timeout=8)
            except subprocess.TimeoutExpired:
                os.killpg(child.pid, signal.SIGKILL)
                child.wait()
        for log in logs:
            log.close()
        print("Fixture state and logs retained at " + str(state))


if __name__ == "__main__":
    raise SystemExit(main())
