"""Entrypoint: `python -m iot_project.main [--once] [-v]`.

Without `--once` the collector runs every `INTERVAL_SECONDS` until SIGTERM or SIGINT.
A failed run is logged and the next interval tries again, so the loop never dies.

Exit codes: 0 success, 1 a step failed (`--once` only), 2 invalid configuration,
130 forced stop (second Ctrl+C / SIGTERM while a run is in progress).
"""

from __future__ import annotations

import argparse
import logging
import signal
import sys
import threading
import time
from collections.abc import Callable, Sequence
from types import FrameType

from iot_project import __version__
from iot_project.config import ConfigError, Settings, load_settings
from iot_project.service import RunResult, run_once

log = logging.getLogger("iot_project")

LOG_FORMAT = "%(asctime)s %(levelname)-7s %(name)s: %(message)s"

EXIT_OK = 0
EXIT_RUN_FAILED = 1
EXIT_CONFIG = 2
EXIT_FORCED = 130


def parse_args(argv: Sequence[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="python -m iot_project.main",
        description="Collect Golemio waste station data and export it to XML and ThingsBoard.",
    )
    parser.add_argument(
        "--once", action="store_true", help="run a single collection and exit (default: loop)"
    )
    parser.add_argument("-v", "--verbose", action="store_true", help="debug logging")
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    return parser.parse_args(argv)


def configure_logging(verbose: bool) -> None:
    """Log to stderr with timestamps. Keeps any handler already installed (e.g. by pytest)."""
    logging.basicConfig(format=LOG_FORMAT)  # no-op if the root logger has handlers
    logging.getLogger().setLevel(logging.DEBUG if verbose else logging.INFO)
    if not verbose:  # urllib3 logs every retry at WARNING anyway; skip its INFO noise
        logging.getLogger("urllib3").setLevel(logging.WARNING)


def install_signal_handlers(stop: threading.Event) -> None:
    """First SIGTERM/SIGINT: finish the current run, then exit. Second one: exit now."""

    def handle(signum: int, _frame: FrameType | None) -> None:
        name = signal.Signals(signum).name
        if stop.is_set():
            log.warning("Received %s again - exiting immediately.", name)
            raise SystemExit(EXIT_FORCED)
        log.info("Received %s - stopping after the current run.", name)
        stop.set()

    signal.signal(signal.SIGTERM, handle)
    signal.signal(signal.SIGINT, handle)


def safe_run(settings: Settings, runner: Callable[[Settings], RunResult]) -> bool:
    """Run once; never raise (except SystemExit/KeyboardInterrupt). Returns success."""
    started = time.monotonic()
    try:
        result = runner(settings)
    except Exception:
        log.exception("Run crashed unexpectedly")
        return False
    elapsed = time.monotonic() - started
    if result.ok:
        log.info(
            "Run OK in %.1f s: %d stations, %d readings, exported to %s%s.",
            elapsed,
            result.stations,
            result.readings,
            ", ".join(result.succeeded) or "nothing",
            f" (skipped: {', '.join(result.skipped)})" if result.skipped else "",
        )
    else:
        problems = [f"fetch: {result.fetch_error}"] if result.fetch_error else []
        problems += [f"{name}: {err}" for name, err in result.failed.items()]
        log.error("Run FAILED in %.1f s - %s", elapsed, "; ".join(problems))
    return result.ok


def run_loop(
    settings: Settings,
    stop: threading.Event,
    runner: Callable[[Settings], RunResult] = run_once,
) -> None:
    """Run every `interval_seconds` (start to start) until `stop` is set."""
    interval = settings.interval_seconds
    log.info("Starting collector loop, every %d s. Ctrl+C or SIGTERM to stop.", interval)
    while not stop.is_set():
        started = time.monotonic()
        safe_run(settings, runner)
        wait = max(0.0, interval - (time.monotonic() - started))
        if wait == 0:
            log.warning("Run took longer than the %d s interval; starting the next now.", interval)
        else:
            log.info("Next run in %.0f s.", wait)
        stop.wait(wait)
    log.info("Collector stopped.")


def main(
    argv: Sequence[str] | None = None,
    *,
    runner: Callable[[Settings], RunResult] = run_once,
    stop: threading.Event | None = None,
) -> int:
    args = parse_args(argv)
    configure_logging(args.verbose)

    try:
        settings = load_settings()
    except ConfigError as exc:
        log.error("%s", exc)
        return EXIT_CONFIG

    if args.once:
        return EXIT_OK if safe_run(settings, runner) else EXIT_RUN_FAILED

    stop = stop if stop is not None else threading.Event()
    install_signal_handlers(stop)
    run_loop(settings, stop, runner)
    return EXIT_OK


if __name__ == "__main__":
    sys.exit(main())
