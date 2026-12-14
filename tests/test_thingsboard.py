"""Tests for iot_project.exporters.thingsboard. The paho client is faked."""

from __future__ import annotations

import json
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from unittest import mock

import pytest
from paho.mqtt.packettypes import PacketTypes
from paho.mqtt.reasoncodes import ReasonCode

from iot_project.exporters.base import Exporter
from iot_project.exporters.thingsboard import (
    ATTRIBUTES_TOPIC,
    TELEMETRY_TOPIC,
    Payloads,
    ThingsBoardError,
    ThingsBoardExporter,
    build_payloads,
    chunked,
)
from iot_project.models import ContainerReading, FeatureCollection, to_readings

FIXTURE = Path(__file__).parent / "fixtures" / "golemio_sample.json"
NOW_MS = 1_765_706_400_000
FETCHED_AT = datetime.fromtimestamp(NOW_MS / 1000, tz=UTC)

SUCCESS = ReasonCode(PacketTypes.CONNACK, identifier=0)
NOT_AUTHORIZED = ReasonCode(PacketTypes.CONNACK, "Not authorized")


def reading(**kw: Any) -> ContainerReading:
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
    return replace(base, **kw)


def fixture_readings() -> list[ContainerReading]:
    raw = json.loads(FIXTURE.read_text(encoding="utf-8"))
    return to_readings(FeatureCollection.model_validate(raw).features)


# --- build_payloads -----------------------------------------------------------------


def test_payload_shape() -> None:
    p = build_payloads([reading()], NOW_MS)
    assert p.telemetry == {
        "waste_10": [
            {
                "ts": NOW_MS,
                "values": {
                    "fill_level": 42,
                    "next_collection": "2026-12-20",
                    "measured_at": "2026-12-14T09:00:00.000Z",
                },
            }
        ]
    }
    assert p.attributes == {
        "waste_10": {
            "waste_category": "Papír",
            "station_name": "Station A",
            "latitude": 50.1,
            "longitude": 14.5,
        }
    }


def test_only_monitored_with_fill_level() -> None:
    p = build_payloads(
        [
            reading(container_id=1),
            reading(container_id=2, is_monitored=False),
            reading(container_id=3, fill_level=None),
            reading(container_id=4, fill_level=0),  # 0 % is a real reading
        ],
        NOW_MS,
    )
    assert list(p.telemetry) == ["waste_1", "waste_4"]
    assert list(p.attributes) == ["waste_1", "waste_4"]


def test_optional_values() -> None:
    p = build_payloads([reading(next_collection=None, measured_at=None)], NOW_MS)
    assert p.telemetry["waste_10"][0]["values"] == {"fill_level": 42, "measured_at": ""}


def test_none_attributes_dropped() -> None:
    p = build_payloads([reading(waste_category=None, latitude=None, longitude=None)], NOW_MS)
    assert p.attributes == {"waste_10": {"station_name": "Station A"}}


def test_fixture_payloads() -> None:
    readings = fixture_readings()
    p = build_payloads(readings, NOW_MS)

    expected = {
        f"waste_{r.container_id}" for r in readings if r.is_monitored and r.fill_level is not None
    }
    assert set(p.telemetry) == set(p.attributes) == expected
    assert len(expected) == 18
    assert all(entry[0]["ts"] == NOW_MS for entry in p.telemetry.values())
    assert all(None not in attrs.values() for attrs in p.attributes.values())
    json.dumps(p.telemetry)
    json.dumps(p.attributes)


# --- chunked ------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("n", "sizes"), [(0, []), (1, [1]), (10, [10]), (18, [10, 8]), (25, [10, 10, 5])]
)
def test_chunked(n: int, sizes: list[int]) -> None:
    payload = {f"d{i}": i for i in range(n)}
    batches = list(chunked(payload, 10))
    assert [len(b) for b in batches] == sizes
    assert [k for b in batches for k in b] == list(payload)  # order kept, nothing lost


def test_chunked_rejects_bad_size() -> None:
    with pytest.raises(ValueError):
        list(chunked({"a": 1}, 0))


# --- exporter with a fake paho client -----------------------------------------------


@dataclass
class FakeInfo:
    published: bool = True
    error: Exception | None = None
    timeouts: list[float | None] = field(default_factory=list)

    def wait_for_publish(self, timeout: float | None = None) -> None:
        self.timeouts.append(timeout)
        if self.error:
            raise self.error

    def is_published(self) -> bool:
        return self.published


class FakeClient:
    """Calls on_connect from loop_start (like paho's network thread would)."""

    def __init__(
        self,
        rc: ReasonCode | None = SUCCESS,
        infos: list[FakeInfo] | None = None,
        connect_error: Exception | None = None,
    ) -> None:
        self.rc = rc
        self.infos = infos
        self.connect_error = connect_error
        self.on_connect: Any = None
        self.calls: list[str] = []
        self.published: list[tuple[str, dict[str, Any], int]] = []
        self.username: str | None = None

    def username_pw_set(self, username: str | None, password: str | None = None) -> None:
        self.username = username

    def connect(self, host: str, port: int = 1883, keepalive: int = 60) -> None:
        self.calls.append(f"connect {host}:{port}")
        if self.connect_error:
            raise self.connect_error

    def loop_start(self) -> None:
        self.calls.append("loop_start")
        if self.rc is not None:
            self.on_connect(self, None, None, self.rc, None)

    def loop_stop(self) -> None:
        self.calls.append("loop_stop")

    def disconnect(self) -> None:
        self.calls.append("disconnect")

    def publish(self, topic: str, payload: str, qos: int = 0) -> FakeInfo:
        self.published.append((topic, json.loads(payload), qos))
        if self.infos:
            return self.infos.pop(0)
        return FakeInfo()


def make_exporter(client: FakeClient, **kw: Any) -> ThingsBoardExporter:
    return ThingsBoardExporter("tb.local", 1883, "tok", client_factory=lambda: client, **kw)


def test_satisfies_protocol() -> None:
    exporter: Exporter = make_exporter(FakeClient())
    assert exporter.name == "thingsboard"


def test_publishes_attributes_then_telemetry_in_chunks() -> None:
    client = FakeClient()
    readings = [reading(container_id=i) for i in range(23)]
    make_exporter(client).export(readings, FETCHED_AT)

    assert client.username == "tok"
    assert [(t, len(p), q) for t, p, q in client.published] == [
        (ATTRIBUTES_TOPIC, 10, 1),
        (ATTRIBUTES_TOPIC, 10, 1),
        (ATTRIBUTES_TOPIC, 3, 1),
        (TELEMETRY_TOPIC, 10, 1),
        (TELEMETRY_TOPIC, 10, 1),
        (TELEMETRY_TOPIC, 3, 1),
    ]
    sent_telemetry = {
        k: v for t, p, _ in client.published if t == TELEMETRY_TOPIC for k, v in p.items()
    }
    assert sent_telemetry == build_payloads(readings, NOW_MS).telemetry
    assert client.calls == ["connect tb.local:1883", "loop_start", "disconnect", "loop_stop"]


def test_waits_for_each_publish_with_timeout() -> None:
    infos = [FakeInfo(), FakeInfo()]
    client = FakeClient(infos=list(infos))
    make_exporter(client).export([reading()], FETCHED_AT)
    assert [i.timeouts for i in infos] == [[60.0], [60.0]]


def test_nothing_to_send_does_not_connect() -> None:
    client = FakeClient()
    make_exporter(client).export([reading(is_monitored=False)], FETCHED_AT)
    assert client.calls == []


def test_login_failure_raises_and_disconnects() -> None:
    client = FakeClient(rc=NOT_AUTHORIZED)
    with pytest.raises(ThingsBoardError, match="login failed"):
        make_exporter(client).export([reading()], FETCHED_AT)
    assert client.published == []
    assert client.calls[-2:] == ["disconnect", "loop_stop"]


def test_no_connack_times_out() -> None:
    client = FakeClient(rc=None)
    with pytest.raises(ThingsBoardError, match="No login response"):
        make_exporter(client, connect_timeout=0.01).export([reading()], FETCHED_AT)
    assert client.calls[-2:] == ["disconnect", "loop_stop"]


def test_unreachable_broker_raises() -> None:
    client = FakeClient(connect_error=ConnectionRefusedError("refused"))
    with pytest.raises(ThingsBoardError, match="Cannot reach ThingsBoard"):
        make_exporter(client).export([reading()], FETCHED_AT)


def test_unconfirmed_publish_raises_and_stops() -> None:
    client = FakeClient(infos=[FakeInfo(published=False)])
    with pytest.raises(ThingsBoardError, match="not confirmed"):
        make_exporter(client).export([reading()], FETCHED_AT)
    assert len(client.published) == 1  # telemetry not attempted after the failure
    assert client.calls[-2:] == ["disconnect", "loop_stop"]


@pytest.mark.parametrize("error", [RuntimeError("not connected"), ValueError("queue full")])
def test_publish_error_raises(error: Exception) -> None:
    client = FakeClient(infos=[FakeInfo(), FakeInfo(error=error)])
    with pytest.raises(ThingsBoardError, match="failed"):
        make_exporter(client).export([reading()], FETCHED_AT)
    assert client.calls[-2:] == ["disconnect", "loop_stop"]


def test_default_factory_builds_real_paho_client() -> None:
    import paho.mqtt.client as mqtt
    from paho.mqtt.enums import CallbackAPIVersion

    with mock.patch.object(mqtt, "Client", wraps=mqtt.Client) as cls:
        exporter = ThingsBoardExporter("tb.local", 1883, "tok")
        exporter._client_factory()
    cls.assert_called_once_with(CallbackAPIVersion.VERSION2)


def test_payloads_default_empty() -> None:
    assert Payloads() == Payloads(telemetry={}, attributes={})
