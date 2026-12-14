"""Tests for iot_project.models."""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from iot_project.models import (
    ContainerReading,
    Feature,
    FeatureCollection,
    to_readings,
)

FIXTURE = Path(__file__).parent / "fixtures" / "golemio_sample.json"


@pytest.fixture(scope="module")
def raw() -> dict[str, Any]:
    data: dict[str, Any] = json.loads(FIXTURE.read_text(encoding="utf-8"))
    return data


@pytest.fixture(scope="module")
def collection(raw: dict[str, Any]) -> FeatureCollection:
    return FeatureCollection.model_validate(raw)


def feature(**overrides: Any) -> Feature:
    """A minimal valid feature with one monitored container; override any top-level key."""
    base: dict[str, Any] = {
        "type": "Feature",
        "geometry": {"type": "Point", "coordinates": [14.5, 50.1]},
        "properties": {
            "id": 7,
            "name": "Test St 1",
            "containers": [
                {
                    "container_id": 99,
                    "is_monitored": True,
                    "trash_type": {"id": 5, "description": "Papír"},
                    "cleaning_frequency": {"next_pick": "2026-12-20"},
                    "last_measurement": {
                        "percent_calculated": 42,
                        "measured_at_utc": "2026-12-14T10:00:00.000Z",
                    },
                }
            ],
        },
    }
    base.update(overrides)
    return Feature.model_validate(base)


# --- fixture ------------------------------------------------------------------------


def test_fixture_parses(raw: dict[str, Any], collection: FeatureCollection) -> None:
    assert len(collection.features) == len(raw["features"]) > 0


def test_one_reading_per_container(raw: dict[str, Any], collection: FeatureCollection) -> None:
    n_containers = sum(len(f["properties"]["containers"]) for f in raw["features"])
    assert len(to_readings(collection.features)) == n_containers


def test_first_station_fields(collection: FeatureCollection) -> None:
    station = collection.features[0]
    assert station.properties.id == 251
    assert station.properties.name == "Krausova 604"
    assert station.lon_lat == (14.50767979348467, 50.141753958661766)


def test_monitored_container_reading(collection: FeatureCollection) -> None:
    by_id = {r.container_id: r for r in to_readings(collection.features)}
    assert by_id[42952] == ContainerReading(
        station_id=251,
        station_name="Krausova 604",
        latitude=50.141753958661766,
        longitude=14.50767979348467,
        container_id=42952,
        waste_category="Kovy",
        is_monitored=True,
        fill_level=45,
        measured_at="2026-11-03T17:29:01.000Z",
        next_collection="2026-12-04",
    )
    assert isinstance(by_id[42952].fill_level, int)  # stays "45", not "45.0", in output


def test_unmonitored_container_without_next_pick(collection: FeatureCollection) -> None:
    by_id = {r.container_id: r for r in to_readings(collection.features)}
    r = by_id[1316]
    assert r.is_monitored is False
    assert r.fill_level is None
    assert r.measured_at is None
    assert r.next_collection is None
    assert r.waste_category == "Papír"


def _old_script_rows(raw: dict[str, Any]) -> list[tuple[Any, ...]]:
    """The extraction logic of the original main.py, applied to raw JSON."""
    rows = []
    for feat in raw["features"]:
        props = feat.get("properties", {})
        coords = (feat.get("geometry") or {}).get("coordinates") or [None, None]
        lon = coords[0]
        lat = coords[1] if len(coords) > 1 else None
        for c in props.get("containers", []):
            m = c.get("last_measurement") or {}
            cleaning = c.get("cleaning_frequency") or {}
            rows.append(
                (
                    props.get("id"),
                    props.get("name"),
                    lat,
                    lon,
                    c.get("container_id"),
                    (c.get("trash_type") or {}).get("description"),
                    bool(c.get("is_monitored")),
                    m.get("percent_calculated"),
                    m.get("measured_at_utc"),
                    cleaning.get("next_pick"),
                )
            )
    return rows


def test_matches_old_script_extraction(raw: dict[str, Any], collection: FeatureCollection) -> None:
    new = [
        (
            r.station_id,
            r.station_name,
            r.latitude,
            r.longitude,
            r.container_id,
            r.waste_category,
            r.is_monitored,
            r.fill_level,
            r.measured_at,
            r.next_collection,
        )
        for r in to_readings(collection.features)
    ]
    old = _old_script_rows(raw)
    assert new == old
    # str() is what ends up in XML / telemetry, so types must match too (int vs float)
    assert [tuple(map(str, row)) for row in new] == [tuple(map(str, row)) for row in old]


# --- edge cases ---------------------------------------------------------------------


def test_unknown_fields_are_ignored() -> None:
    f = feature(unexpected="x", properties={"id": 1, "new_field": {"a": 1}, "containers": []})
    assert f.properties.id == 1
    assert not hasattr(f.properties, "new_field")


def test_missing_measurement() -> None:
    f = feature()
    container = f.properties.containers[0].model_copy(update={"last_measurement": None})
    f = f.model_copy(
        update={"properties": f.properties.model_copy(update={"containers": [container]})}
    )
    (r,) = to_readings([f])
    assert r.fill_level is None
    assert r.measured_at is None
    assert r.waste_category == "Papír"


def test_null_measurement_in_json() -> None:
    f = Feature.model_validate(
        {"properties": {"id": 1, "containers": [{"container_id": 2, "last_measurement": None}]}}
    )
    (r,) = to_readings([f])
    assert r.fill_level is None
    assert r.is_monitored is False


@pytest.mark.parametrize(
    ("geometry", "expected"),
    [
        (None, (None, None)),
        ({"type": "Point"}, (None, None)),
        ({"type": "Point", "coordinates": None}, (None, None)),
        ({"type": "Point", "coordinates": []}, (None, None)),
        ({"type": "Point", "coordinates": [14.5]}, (14.5, None)),
        ({"type": "Point", "coordinates": [14.5, 50.1]}, (14.5, 50.1)),
    ],
)
def test_missing_coordinates(
    geometry: dict[str, Any] | None, expected: tuple[float | None, float | None]
) -> None:
    f = feature(geometry=geometry)
    assert f.lon_lat == expected
    (r,) = to_readings([f])
    assert (r.longitude, r.latitude) == expected


@pytest.mark.parametrize("trash_type", [None, {"id": 5}, {"id": 5, "description": None}])
def test_null_category(trash_type: dict[str, Any] | None) -> None:
    f = Feature.model_validate(
        {"properties": {"containers": [{"container_id": 1, "trash_type": trash_type}]}}
    )
    (r,) = to_readings([f])
    assert r.waste_category is None


def test_null_cleaning_frequency() -> None:
    f = Feature.model_validate(
        {"properties": {"containers": [{"container_id": 1, "cleaning_frequency": None}]}}
    )
    (r,) = to_readings([f])
    assert r.next_collection is None


@pytest.mark.parametrize("containers", [None, []])
def test_station_without_containers(containers: list[Any] | None) -> None:
    f = Feature.model_validate({"properties": {"id": 1, "containers": containers}})
    assert to_readings([f]) == []


def test_missing_properties() -> None:
    f = Feature.model_validate({"type": "Feature", "properties": None})
    assert f.properties.id is None
    assert to_readings([f]) == []


def test_float_fill_level_is_kept() -> None:
    f = Feature.model_validate(
        {"properties": {"containers": [{"last_measurement": {"percent_calculated": 55.5}}]}}
    )
    (r,) = to_readings([f])
    assert r.fill_level == 55.5


def test_empty_collection() -> None:
    assert FeatureCollection.model_validate({"features": None}).features == []
    assert FeatureCollection.model_validate({}).features == []


def test_reading_is_frozen() -> None:
    (r,) = to_readings([feature()])
    with pytest.raises(AttributeError):
        r.fill_level = 1  # type: ignore[misc]


# --- tolerance: one bad record must not lose the page -------------------------------


def test_fixture_parses_without_warnings(
    raw: dict[str, Any], caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.WARNING, logger="iot_project.models"):
        FeatureCollection.model_validate(raw)
    assert caplog.records == []


def test_null_is_monitored_is_false() -> None:
    f = Feature.model_validate({"properties": {"containers": [{"is_monitored": None}]}})
    (r,) = to_readings([f])
    assert r.is_monitored is False


def test_null_inside_coordinates() -> None:
    f = feature(geometry={"type": "Point", "coordinates": [14.5, None]})
    assert f.lon_lat == (14.5, None)


@pytest.mark.parametrize("container_id", ["A12", "1316"])
def test_string_container_id_is_kept(container_id: str) -> None:
    f = Feature.model_validate({"properties": {"containers": [{"container_id": container_id}]}})
    (r,) = to_readings([f])
    assert r.container_id == container_id


def test_invalid_container_is_skipped_and_logged(caplog: pytest.LogCaptureFixture) -> None:
    data = {
        "properties": {
            "id": 7,
            "containers": [
                {"container_id": 1},
                {"container_id": 2, "is_monitored": "maybe"},
                {"container_id": 3, "last_measurement": {"percent_calculated": "lots"}},
                "not-an-object",
                {"container_id": 4},
            ],
        }
    }
    with caplog.at_level(logging.WARNING, logger="iot_project.models"):
        f = Feature.model_validate(data)

    assert [c.container_id for c in f.properties.containers] == [1, 4]
    messages = [r.getMessage() for r in caplog.records]
    assert len(messages) == 3
    assert "container in station 7 #1 (id=2)" in messages[0]
    assert "is_monitored" in messages[0]
    assert "#2 (id=3)" in messages[1]
    assert "last_measurement.percent_calculated" in messages[1]
    assert "#3 (id=None)" in messages[2]


def test_invalid_station_is_skipped_and_logged(caplog: pytest.LogCaptureFixture) -> None:
    data = {
        "features": [
            {"properties": {"id": 1}},
            {"properties": {"id": "not-a-number"}},
            {"properties": {"id": 3}},
        ]
    }
    with caplog.at_level(logging.WARNING, logger="iot_project.models"):
        fc = FeatureCollection.model_validate(data)

    assert [f.properties.id for f in fc.features] == [1, 3]
    (record,) = caplog.records
    assert "station #1 (id=not-a-number)" in record.getMessage()


def test_invalid_geometry_keeps_station(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.WARNING, logger="iot_project.models"):
        f = feature(geometry={"type": "Point", "coordinates": ["east", "north"]})

    assert f.geometry is None
    assert f.lon_lat == (None, None)
    assert len(to_readings([f])) == 1
    assert "geometry" in caplog.records[0].getMessage()


def test_features_of_wrong_type_still_rejected() -> None:
    with pytest.raises(ValidationError):
        FeatureCollection.model_validate({"features": "oops"})
