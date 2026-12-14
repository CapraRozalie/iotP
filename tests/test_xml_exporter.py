"""Tests for iot_project.exporters.xml_exporter."""

from __future__ import annotations

import json
import os
import xml.etree.ElementTree as ET
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from unittest import mock

import pytest

from iot_project.exporters.base import Exporter
from iot_project.exporters.xml_exporter import XmlExporter, build_xml, write_atomic
from iot_project.models import ContainerReading, FeatureCollection, to_readings

FIXTURE = Path(__file__).parent / "fixtures" / "golemio_sample.json"
FETCHED_AT = datetime(2026, 12, 14, 10, 0, 0, 123456, tzinfo=UTC)


def reading(**kw: object) -> ContainerReading:
    base = ContainerReading(
        station_id=1,
        station_name="Station A",
        latitude=50.1,
        longitude=14.5,
        container_id=10,
        waste_category="Papír",
        is_monitored=True,
        fill_level=42,
        measured_at="2026-12-14T09:00:00.000Z",
        next_collection="2026-12-20",
    )
    return replace(base, **kw)  # type: ignore[arg-type]


def root_of(tree: ET.ElementTree[ET.Element]) -> ET.Element:
    root = tree.getroot()
    assert root is not None
    return root


def to_string(tree: ET.ElementTree[ET.Element]) -> str:
    return ET.tostring(root_of(tree), encoding="unicode")


def test_structure() -> None:
    readings = [
        reading(container_id=10),
        reading(container_id=11, fill_level=None, measured_at=None, is_monitored=False),
        reading(station_id=2, station_name="Station B", container_id=20, next_collection=None),
    ]
    assert to_string(build_xml(readings, FETCHED_AT)) == (
        '<wasteStations fetched_at="2026-12-14T10:00:00+00:00">\n'
        '  <station id="1">\n'
        "    <name>Station A</name>\n"
        "    <latitude>50.1</latitude>\n"
        "    <longitude>14.5</longitude>\n"
        '    <container id="10">\n'
        "      <waste_category>Papír</waste_category>\n"
        "      <fill_level>42</fill_level>\n"
        "      <timestamp>2026-12-14T09:00:00.000Z</timestamp>\n"
        "      <next_collection>2026-12-20</next_collection>\n"
        "    </container>\n"
        '    <container id="11">\n'
        "      <waste_category>Papír</waste_category>\n"
        "      <next_collection>2026-12-20</next_collection>\n"
        "    </container>\n"
        "  </station>\n"
        '  <station id="2">\n'
        "    <name>Station B</name>\n"
        "    <latitude>50.1</latitude>\n"
        "    <longitude>14.5</longitude>\n"
        '    <container id="20">\n'
        "      <waste_category>Papír</waste_category>\n"
        "      <fill_level>42</fill_level>\n"
        "      <timestamp>2026-12-14T09:00:00.000Z</timestamp>\n"
        "    </container>\n"
        "  </station>\n"
        "</wasteStations>"
    )


def test_none_station_fields_are_omitted() -> None:
    tree = build_xml([reading(station_name=None, latitude=None, longitude=None)], FETCHED_AT)
    station = root_of(tree).find("station")
    assert station is not None
    assert [child.tag for child in station] == ["container"]


def test_containers_grouped_under_their_station_even_if_not_adjacent() -> None:
    readings = [
        reading(container_id=1),
        reading(station_id=2, container_id=2),
        reading(container_id=3),
    ]
    root = root_of(build_xml(readings, FETCHED_AT))
    assert [
        (s.get("id"), [c.get("id") for c in s.iter("container")]) for s in root.iter("station")
    ] == [("1", ["1", "3"]), ("2", ["2"])]


def test_empty_readings() -> None:
    root = root_of(build_xml([], FETCHED_AT))
    assert root.tag == "wasteStations"
    assert len(root) == 0


def test_fixture_counts() -> None:
    raw = json.loads(FIXTURE.read_text(encoding="utf-8"))
    readings = to_readings(FeatureCollection.model_validate(raw).features)
    root = root_of(build_xml(readings, FETCHED_AT))

    assert len(root.findall("station")) == len(raw["features"])
    assert len(root.findall("station/container")) == len(readings)
    assert len(root.findall("station/container/fill_level")) == sum(
        r.fill_level is not None for r in readings
    )


def test_exporter_writes_file(tmp_path: Path) -> None:
    path = tmp_path / "out" / "waste_stations.xml"
    exporter: Exporter = XmlExporter(path)
    exporter.export([reading()], FETCHED_AT)

    data = path.read_bytes()
    assert data.startswith(b"<?xml version='1.0' encoding='utf-8'?>\n<wasteStations")
    assert "Papír".encode() in data
    assert root_of(ET.parse(path)).findtext("station/container/fill_level") == "42"
    assert list(path.parent.iterdir()) == [path]  # no temp file left behind
    assert (path.stat().st_mode & 0o777) == 0o644


def test_write_atomic_keeps_old_file_on_failure(tmp_path: Path) -> None:
    path = tmp_path / "waste_stations.xml"
    path.write_text("old content")

    with mock.patch.object(os, "replace", side_effect=OSError("disk full")), pytest.raises(OSError):
        write_atomic(build_xml([reading()], FETCHED_AT), path)

    assert path.read_text() == "old content"
    assert list(tmp_path.iterdir()) == [path]


def test_write_atomic_replaces_existing(tmp_path: Path) -> None:
    path = tmp_path / "waste_stations.xml"
    path.write_text("old content")
    write_atomic(build_xml([reading()], FETCHED_AT), path)
    assert root_of(ET.parse(path)).tag == "wasteStations"
