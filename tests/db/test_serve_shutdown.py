"""`factcheck serve` ends quickly on SIGTERM with an event stream open (spec 0014, AC-17).

A real process on a free port, a real socket, and one open stream on a `queued` article (no worker
runs, so it never ends on its own). POSIX only, like the signal it sends.
"""

import json
import os
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path

import httpx
import pytest

pytestmark = [pytest.mark.db, pytest.mark.skipif(sys.platform == "win32", reason="POSIX signals")]

BOOT_S = 15.0


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def wait_healthy(base: str, proc: subprocess.Popen[bytes]) -> None:
    deadline = time.monotonic() + BOOT_S
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            raise AssertionError("serve exited during startup")
        try:
            if httpx.get(f"{base}/health", timeout=1).status_code == 200:
                return
        except httpx.TransportError:
            pass
        time.sleep(0.05)  # waiting for a process to boot, not for a lease
    raise AssertionError("serve did not become healthy")


def test_sigterm_ends_serve_and_its_open_stream_within_3_seconds(migrated: str, clean: None, tmp_path: Path) -> None:
    port = free_port()
    base = f"http://127.0.0.1:{port}"
    env = {k: v for k, v in os.environ.items() if not k.startswith("FACTCHECK_")}
    env |= {"FACTCHECK_DATABASE_URL": migrated, "FACTCHECK_LOG_FORMAT": "json", "FACTCHECK_LOG_LEVEL": "INFO"}
    proc = subprocess.Popen(
        [sys.executable, "-c", "from factcheck.cli import app; app()", "serve", "--port", str(port)],
        cwd=tmp_path,  # no .env here
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
    )
    try:
        wait_healthy(base, proc)
        aid = httpx.post(f"{base}/articles", json={"body": "Ada Lovelace wrote a program in 1843."}).json()["id"]
        lines: list[str] = []
        with httpx.stream("GET", f"{base}/articles/{aid}/events", timeout=10) as response:
            assert response.status_code == 200
            stream = response.iter_lines()
            while "" not in lines:  # the snapshot message, up to its blank line
                lines.append(next(stream))
            assert lines[0] == "event: snapshot"
            sent = time.monotonic()
            proc.send_signal(signal.SIGTERM)
            rest = list(stream)  # returns once the server closes the stream
        assert not any(line.startswith("event: end") for line in rest), "a shutdown sends no end"
        code = proc.wait(timeout=3)
        assert time.monotonic() - sent < 3
        assert code == -signal.SIGTERM, "uvicorn raises the captured signal again after a clean shutdown"
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait()
    assert proc.stdout is not None
    events = [json.loads(line) for line in proc.stdout.read().decode().splitlines() if line.startswith("{")]
    names = [e["event"] for e in events]
    assert "api.started" in names, "the lifespan ran"
    (closed,) = [e for e in events if e["event"] == "api.stream_closed"]
    assert closed["reason"] == "shutdown"
