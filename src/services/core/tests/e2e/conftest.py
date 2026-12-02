"""Shared fixtures for Playwright end-to-end smoke tests.

Usage:
  1. Isolated local dev server (default):
     python -m pytest -m e2e
  2. Against a running packaged app or external server:
     $env:PRODUCT_E2E_BASE_URL="http://127.0.0.1:8765"
     python -m pytest -m e2e
"""

from __future__ import annotations

import os
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

import pytest


CORE_DIR = Path(__file__).resolve().parents[2]
PRODUCT_DIR = CORE_DIR.parents[2]


def _pick_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _wait_until_ready(base_url: str, proc: subprocess.Popen[str] | None, timeout_s: float = 30.0) -> None:
    deadline = time.monotonic() + timeout_s
    last_error: Exception | None = None
    while time.monotonic() < deadline:
        if proc is not None and proc.poll() is not None:
            raise RuntimeError(f"E2E server exited prematurely with code {proc.returncode}")
        try:
            with urllib.request.urlopen(f"{base_url}/", timeout=2.0) as resp:
                if resp.status < 500:
                    return
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            last_error = exc
        time.sleep(0.25)
    raise RuntimeError(f"E2E server did not become ready at {base_url} within {timeout_s}s: {last_error}")


@pytest.fixture(scope="session")
def e2e_base_url(tmp_path_factory: pytest.TempPathFactory) -> str:
    """Return a reachable product base URL, starting an isolated local server if needed."""

    external_url = (os.getenv("PRODUCT_E2E_BASE_URL") or "").strip().rstrip("/")
    if external_url:
        _wait_until_ready(external_url, proc=None, timeout_s=15.0)
        yield external_url
        return

    runtime_dir = tmp_path_factory.mktemp("e2e_runtime")
    data_dir = runtime_dir / "data"
    log_dir = runtime_dir / "logs"
    data_dir.mkdir(parents=True, exist_ok=True)
    log_dir.mkdir(parents=True, exist_ok=True)

    port = _pick_free_port()
    base_url = f"http://127.0.0.1:{port}"

    env = os.environ.copy()
    env["PRODUCT_DATA_DIR"] = str(data_dir)
    env["PRODUCT_LOG_DIR"] = str(log_dir)
    env["DATABASE_URL"] = f"sqlite:///{(data_dir / 'e2e_test.db').as_posix()}"
    env.pop("PRODUCT_SENTRY_DSN", None)
    env.pop("SENTRY_DSN", None)

    cmd = [
        sys.executable,
        "-m",
        "uvicorn",
        "--factory",
        "app.api.main:create_local_app",
        "--app-dir",
        str(CORE_DIR),
        "--host",
        "127.0.0.1",
        "--port",
        str(port),
    ]
    server_log_file = (runtime_dir / "uvicorn.log").open("w", encoding="utf-8")
    proc = subprocess.Popen(
        cmd,
        cwd=str(PRODUCT_DIR),
        env=env,
        stdout=server_log_file,
        stderr=subprocess.STDOUT,
        text=True,
    )
    try:
        _wait_until_ready(base_url, proc=proc, timeout_s=30.0)
        yield base_url
    finally:
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=8.0)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=5.0)
        server_log_file.close()
