"""Tests for iot_project.service."""

from __future__ import annotations

import json
import logging
from collections.abc import Sequence
from datetime import datetime
from pathlib import Path

import pytest
import requests

from iot_project.config import Settings
from iot_project.exporters.base import ExportError
from iot_project.exporters.thingsboard import ThingsBoardExporter
from iot_project.exporters.xml_exporter import XmlExporter
from iot_project.models import ContainerReading, Feature, FeatureCollection
from iot_project.service import build_exporters, run_once

FIXTURE = Path(__file__).parent / "fixtures" / "golemio_sample.json"


@pytest.fixture(autouse=True)
def clean_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in Settings.model_fields:
        monkeypatch.delenv(name.upper(), raising=False)


def make_settings(tmp_path: Path, **kw: object) -> Settings:
    return Settings(_env_file=None, golemio_api_key="k", output_dir=tmp_path, **kw)  # type: ignore[arg-type]


def fixture_features(_settings: Settings | None = None) -> list[Feature]:
    raw = json.loads(FIXTURE.read_text(encoding="utf-8"))
    return FeatureCollection.model_validate(raw).features


class RecordingExporter:
    def __init__(self, name: str, error: Exception | None = None) -> None:
        self.name = name
        self.error = error
        self.calls: list[tuple[Sequence[ContainerReading], datetime]] = []

    def export(self, readings: Sequence[ContainerReading], fetched_at: datetime) -> None:
        self.calls.append((readings, fetched_at))
        if self.error:
            raise self.error


def test_success(tmp_path: Path) -> None:
    a, b = RecordingExporter("a"), RecordingExporter("b")
    result = run_once(make_settings(tmp_path), fetcher=fixture_features, exporters=[a, b])

    assert result.ok
    assert (result.stations, result.readings) == (10, 48)
    assert result.succeeded == ("a", "b")
    assert result.failed == {}
    assert a.calls == b.calls  # same readings and same fetched_at for every exporter
    readings, fetched_at = a.calls[0]
    assert len(readings) == 48
    assert fetched_at == result.fetched_at
    assert fetched_at.tzinfo is not None


def test_failing_exporter_does_not_stop_the_others(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    a = RecordingExporter("a", ExportError("broker down"))
    b = RecordingExporter("b")
    result = run_once(make_settings(tmp_path), fetcher=fixture_features, exporters=[a, b])

    assert not result.ok
    assert result.failed == {"a": "ExportError: broker down"}
    assert result.succeeded == ("b",)
    assert len(b.calls) == 1
    (record,) = [r for r in caplog.records if r.levelno == logging.ERROR]
    assert "'a' failed: broker down" in record.getMessage()
    assert not record.exc_info  # expected error: one line, no traceback


def test_unexpected_exporter_error_logs_traceback(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    a = RecordingExporter("a", KeyError("bug"))
    result = run_once(make_settings(tmp_path), fetcher=fixture_features, exporters=[a])

    assert result.failed == {"a": "KeyError: 'bug'"}
    (record,) = [r for r in caplog.records if r.levelno == logging.ERROR]
    assert record.exc_info is not None


def test_fetch_failure_skips_exporters(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    def failing_fetch(_s: Settings) -> list[Feature]:
        raise requests.ConnectionError("no route")

    a = RecordingExporter("a")
    result = run_once(make_settings(tmp_path), fetcher=failing_fetch, exporters=[a])

    assert not result.ok
    assert result.fetch_error == "ConnectionError: no route"
    assert result.fetched_at is None
    assert a.calls == []
    assert "Fetching from Golemio failed: no route" in caplog.text


def test_empty_fetch_still_exports(tmp_path: Path) -> None:
    a = RecordingExporter("a")
    result = run_once(make_settings(tmp_path), fetcher=lambda _s: [], exporters=[a])
    assert result.ok
    assert a.calls[0][0] == []


def test_build_exporters_without_thingsboard(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    exporters, skipped = build_exporters(make_settings(tmp_path))

    assert [type(e) for e in exporters] == [XmlExporter]
    assert skipped == ["thingsboard"]
    assert "skipping ThingsBoard upload" in caplog.text


def test_build_exporters_with_thingsboard(tmp_path: Path) -> None:
    settings = make_settings(tmp_path, tb_host="tb.local", tb_port=1884, tb_gateway_token="tok")
    exporters, skipped = build_exporters(settings)

    assert [type(e) for e in exporters] == [XmlExporter, ThingsBoardExporter]
    assert skipped == []
    xml, tb = exporters
    assert isinstance(xml, XmlExporter) and xml.path == tmp_path / "waste_stations.xml"
    assert isinstance(tb, ThingsBoardExporter) and (tb.host, tb.port) == ("tb.local", 1884)


def test_default_exporters_write_xml(tmp_path: Path) -> None:
    result = run_once(make_settings(tmp_path), fetcher=fixture_features)

    assert result.ok
    assert result.succeeded == ("xml",)
    assert result.skipped == ("thingsboard",)
    assert (tmp_path / "waste_stations.xml").read_bytes().startswith(b"<?xml")
