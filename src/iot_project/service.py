"""One collection run: fetch from Golemio, map to readings, run every exporter."""

from __future__ import annotations

import logging
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime

import requests

from iot_project.config import Settings
from iot_project.exporters.base import Exporter, ExportError
from iot_project.exporters.thingsboard import ThingsBoardExporter
from iot_project.exporters.xml_exporter import XmlExporter
from iot_project.golemio import GolemioClient, PaginationError
from iot_project.models import Feature, to_readings

log = logging.getLogger(__name__)

# Failures with a clear message of their own: logged without a traceback.
EXPECTED_ERRORS = (ExportError, PaginationError, requests.RequestException, OSError)

Fetcher = Callable[[Settings], list[Feature]]


@dataclass(frozen=True)
class RunResult:
    """What happened in one run. `ok` is false if fetching or any exporter failed."""

    fetched_at: datetime | None = None
    stations: int = 0
    readings: int = 0
    fetch_error: str | None = None
    succeeded: tuple[str, ...] = ()
    failed: dict[str, str] = field(default_factory=dict)  # exporter name -> error
    skipped: tuple[str, ...] = ()

    @property
    def ok(self) -> bool:
        return self.fetch_error is None and not self.failed


def fetch_features(settings: Settings) -> list[Feature]:
    with GolemioClient(settings) as client:
        return client.fetch_all()


def build_exporters(settings: Settings) -> tuple[list[Exporter], list[str]]:
    """The configured exporters, plus the names of those skipped for lack of config."""
    exporters: list[Exporter] = [XmlExporter(settings.xml_file)]
    skipped: list[str] = []
    if settings.thingsboard_enabled:
        assert settings.tb_host is not None and settings.tb_gateway_token is not None
        exporters.append(
            ThingsBoardExporter(
                settings.tb_host,
                settings.tb_port,
                settings.tb_gateway_token.get_secret_value(),
            )
        )
    else:
        log.warning("TB_HOST / TB_GATEWAY_TOKEN not set - skipping ThingsBoard upload.")
        skipped.append(ThingsBoardExporter.name)
    return exporters, skipped


def run_once(
    settings: Settings,
    *,
    fetcher: Fetcher = fetch_features,
    exporters: Sequence[Exporter] | None = None,
) -> RunResult:
    """Fetch, map and export once. Never raises for fetch or export failures: they are
    logged and recorded in the result, and one failing exporter does not stop the others.
    """
    skipped: list[str] = []
    if exporters is None:
        exporters, skipped = build_exporters(settings)

    try:
        features = fetcher(settings)
    except Exception as exc:
        log.error("Fetching from Golemio failed: %s", exc, exc_info=_traceback_for(exc))
        return RunResult(fetch_error=_describe(exc), skipped=tuple(skipped))

    fetched_at = datetime.now(UTC)
    readings = to_readings(features)
    log.info("Mapped %d stations to %d container readings.", len(features), len(readings))

    succeeded: list[str] = []
    failed: dict[str, str] = {}
    for exporter in exporters:
        try:
            exporter.export(readings, fetched_at)
        except Exception as exc:
            log.error("Exporter %r failed: %s", exporter.name, exc, exc_info=_traceback_for(exc))
            failed[exporter.name] = _describe(exc)
        else:
            succeeded.append(exporter.name)

    return RunResult(
        fetched_at=fetched_at,
        stations=len(features),
        readings=len(readings),
        succeeded=tuple(succeeded),
        failed=failed,
        skipped=tuple(skipped),
    )


def _describe(exc: BaseException) -> str:
    return f"{type(exc).__name__}: {exc}"


def _traceback_for(exc: BaseException) -> bool:
    """Expected, well-described failures get one log line; anything else a traceback."""
    return not isinstance(exc, EXPECTED_ERRORS)
