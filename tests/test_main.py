"""Tests for iot_project.main, including real signal handling in a subprocess."""

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import threading
import time
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

from iot_project import main as main_mod
from iot_project.config import Settings
from iot_project.service import RunResult

SRC = Path(__file__).parents[1] / "src"


@pytest.fixture(autouse=True)
def clean_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    for name in Settings.model_fields:
        monkeypatch.delenv(name.upper(), raising=False)
    monkeypatch.chdir(tmp_path)  # no .env
    monkeypatch.setenv("GOLEMIO_API_KEY", "k")


@pytest.fixture(autouse=True)
def restore_signal_handlers() -> Iterator[None]:
    saved = {s: signal.getsignal(s) for s in (signal.SIGTERM, signal.SIGINT)}
    yield
    for s, handler in saved.items():
        signal.signal(s, handler)


def ok_runner(_s: Settings) -> RunResult:
    return RunResult(stations=1, readings=2, succeeded=("xml",))


def failed_runner(_s: Settings) -> RunResult:
    return RunResult(fetch_error="ConnectionError: down")


def crashing_runner(_s: Settings) -> RunResult:
    raise RuntimeError("boom")


# --- --once -------------------------------------------------------------------------


def test_once_success_exits_0(caplog: pytest.LogCaptureFixture) -> None:
    assert main_mod.main(["--once"], runner=ok_runner) == 0
    assert "Run OK" in caplog.text


@pytest.mark.parametrize("runner", [failed_runner, crashing_runner])
def test_once_failure_exits_1(runner: Any, caplog: pytest.LogCaptureFixture) -> None:
    assert main_mod.main(["--once"], runner=runner) == 1


def test_once_failure_logs_each_problem(caplog: pytest.LogCaptureFixture) -> None:
    def runner(_s: Settings) -> RunResult:
        return RunResult(failed={"thingsboard": "ThingsBoardError: login"}, succeeded=("xml",))

    assert main_mod.main(["--once"], runner=runner) == 1
    assert "Run FAILED" in caplog.text
    assert "thingsboard: ThingsBoardError: login" in caplog.text


def test_missing_config_exits_2(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.delenv("GOLEMIO_API_KEY")
    assert main_mod.main(["--once"], runner=ok_runner) == 2
    assert "GOLEMIO_API_KEY is not set" in caplog.text


def test_once_does_not_install_signal_handlers() -> None:
    before = signal.getsignal(signal.SIGTERM)
    main_mod.main(["--once"], runner=ok_runner)
    assert signal.getsignal(signal.SIGTERM) is before


# --- loop ---------------------------------------------------------------------------


class StopAfter(threading.Event):
    """An Event whose wait() returns at once and sets itself after `n` waits."""

    def __init__(self, n: int) -> None:
        super().__init__()
        self.n = n
        self.waits: list[float | None] = []

    def wait(self, timeout: float | None = None) -> bool:
        self.waits.append(timeout)
        if len(self.waits) >= self.n:
            self.set()
        return self.is_set()


def test_loop_survives_failures_and_crashes(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("INTERVAL_SECONDS", "300")
    calls: list[int] = []

    def runner(s: Settings) -> RunResult:
        calls.append(1)
        return [crashing_runner, failed_runner, ok_runner][len(calls) - 1](s)

    stop = StopAfter(3)
    assert main_mod.main([], runner=runner, stop=stop) == 0
    assert len(calls) == 3
    assert all(w is not None and 299 < w <= 300 for w in stop.waits)  # start-to-start


def test_loop_does_not_run_after_stop() -> None:
    stop = threading.Event()
    stop.set()
    calls: list[int] = []

    def runner(s: Settings) -> RunResult:
        calls.append(1)
        return ok_runner(s)

    main_mod.run_loop(Settings(_env_file=None, golemio_api_key="k"), stop, runner)
    assert calls == []


def test_slow_run_starts_next_immediately(caplog: pytest.LogCaptureFixture) -> None:
    settings = Settings(_env_file=None, golemio_api_key="k", interval_seconds=1)
    clock = iter([0.0, 5.0, 5.0, 5.0, 5.0])

    stop = StopAfter(1)
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(time, "monotonic", lambda: next(clock))
        main_mod.run_loop(settings, stop, ok_runner)
    assert stop.waits == [0.0]
    assert "longer than the 1 s interval" in caplog.text


def test_signal_handler_first_sets_stop_second_exits() -> None:
    stop = threading.Event()
    main_mod.install_signal_handlers(stop)
    handler = signal.getsignal(signal.SIGTERM)
    assert callable(handler)
    assert signal.getsignal(signal.SIGINT) is handler

    handler(signal.SIGTERM, None)
    assert stop.is_set()
    with pytest.raises(SystemExit) as exc:
        handler(signal.SIGINT, None)
    assert exc.value.code == 130


# --- no side effects ----------------------------------------------------------------


def test_import_has_no_side_effects(tmp_path: Path) -> None:
    env = {"PATH": os.environ["PATH"], "PYTHONPATH": str(SRC)}  # no API key at all
    proc = subprocess.run(
        [sys.executable, "-c", "import iot_project.main, iot_project.service"],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout == proc.stderr == ""
    assert list(tmp_path.iterdir()) == []


def test_no_print_calls_in_package() -> None:
    offenders = [
        str(p) for p in (SRC / "iot_project").rglob("*.py") if "print(" in p.read_text("utf-8")
    ]
    assert offenders == []


# --- end to end: real process, real signals -----------------------------------------


@pytest.fixture
def fake_golemio() -> Iterator[str]:
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            body = json.dumps(
                {"type": "FeatureCollection", "features": [{"properties": {"id": 1}}]}
            ).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args: Any) -> None:
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{server.server_port}/v2/sortedwastestations"
    finally:
        server.shutdown()
        server.server_close()


@pytest.mark.parametrize("sig", [signal.SIGTERM, signal.SIGINT])
def test_loop_exits_cleanly_on_signal(
    sig: signal.Signals, fake_golemio: str, tmp_path: Path
) -> None:
    env = {
        "PATH": os.environ["PATH"],
        "PYTHONPATH": str(SRC),
        "PYTHONUNBUFFERED": "1",
        "GOLEMIO_API_KEY": "k",
        "GOLEMIO_URL": fake_golemio,
        "OUTPUT_DIR": str(tmp_path / "out"),
        "INTERVAL_SECONDS": "300",
        "NO_PROXY": "127.0.0.1",
    }
    proc = subprocess.Popen(
        [sys.executable, "-m", "iot_project.main"],
        cwd=tmp_path,
        env=env,
        stderr=subprocess.PIPE,
        text=True,
    )
    assert proc.stderr is not None
    lines: list[str] = []
    try:
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:  # wait for the first run to finish
            line = proc.stderr.readline()
            lines.append(line)
            if "Next run in" in line:
                break
        else:
            pytest.fail("first run did not finish:\n" + "".join(lines))

        started = time.monotonic()
        proc.send_signal(sig)
        _, rest = proc.communicate(timeout=10)
        lines.append(rest)
    finally:
        if proc.poll() is None:
            proc.kill()

    log = "".join(lines)
    assert proc.returncode == 0, log
    assert time.monotonic() - started < 5  # did not sit out the 300 s interval
    assert "Run OK" in log
    assert f"Received {sig.name}" in log
    assert "Collector stopped." in log
    assert "Traceback" not in log
    assert (tmp_path / "out" / "waste_stations.xml").exists()
