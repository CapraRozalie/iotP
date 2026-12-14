"""Send readings to ThingsBoard through its MQTT gateway API.

Each monitored container that has a fill level becomes a ThingsBoard device named
`waste_<container_id>`, created automatically by the gateway on first use.

Payloads (same as the original script, except that `None` attributes are dropped)::

    v1/gateway/attributes
        {"waste_42952": {"waste_category": "Kovy", "station_name": "Krausova 604",
                         "latitude": 50.14, "longitude": 14.50}}
    v1/gateway/telemetry
        {"waste_42952": [{"ts": 1765706400000,
                          "values": {"fill_level": 45, "next_collection": "2026-12-04",
                                     "measured_at": "2026-11-03T17:29:01.000Z"}}]}

Messages are sent in chunks of at most 10 devices, attributes first, with qos=1.
"""

from __future__ import annotations

import json
import logging
import threading
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from itertools import islice
from typing import Any, Protocol

import paho.mqtt.client as mqtt
from paho.mqtt.enums import CallbackAPIVersion
from paho.mqtt.reasoncodes import ReasonCode

from iot_project.exporters.base import ExportError
from iot_project.models import ContainerReading

log = logging.getLogger(__name__)

ATTRIBUTES_TOPIC = "v1/gateway/attributes"
TELEMETRY_TOPIC = "v1/gateway/telemetry"
CHUNK_SIZE = 10
CONNECT_TIMEOUT = 10.0
PUBLISH_TIMEOUT = 60.0

Telemetry = dict[str, list[dict[str, Any]]]
Attributes = dict[str, dict[str, Any]]


class ThingsBoardError(ExportError):
    """Login failed or a message was not confirmed by the broker."""


@dataclass(frozen=True)
class Payloads:
    telemetry: Telemetry = field(default_factory=dict)
    attributes: Attributes = field(default_factory=dict)


def device_name(container_id: int | str | None) -> str:
    return f"waste_{container_id}"


def build_payloads(readings: Sequence[ContainerReading], now_ms: int) -> Payloads:
    """Gateway payloads for monitored containers that have a fill level.

    If two readings share a container id, the last one wins (as in the original script).
    """
    telemetry: Telemetry = {}
    attributes: Attributes = {}
    for r in readings:
        if not r.is_monitored or r.fill_level is None:
            continue
        dev = device_name(r.container_id)

        values: dict[str, Any] = {"fill_level": r.fill_level}
        if r.next_collection is not None:
            values["next_collection"] = str(r.next_collection)
        values["measured_at"] = r.measured_at or ""
        telemetry[dev] = [{"ts": now_ms, "values": values}]

        attrs = {
            "waste_category": r.waste_category,
            "station_name": r.station_name,
            "latitude": r.latitude,
            "longitude": r.longitude,
        }
        attributes[dev] = {k: v for k, v in attrs.items() if v is not None}
    return Payloads(telemetry=telemetry, attributes=attributes)


def chunked[V](payload: Mapping[str, V], size: int = CHUNK_SIZE) -> Iterator[dict[str, V]]:
    """Split a per-device payload into dicts of at most `size` devices, keeping order."""
    if size < 1:
        raise ValueError("size must be >= 1")
    items = iter(payload.items())
    while batch := dict(islice(items, size)):
        yield batch


class PublishInfo(Protocol):
    """The subset of `paho.mqtt.client.MQTTMessageInfo` this module uses."""

    def wait_for_publish(self, timeout: float | None = None) -> None: ...
    def is_published(self) -> bool: ...


class MqttClient(Protocol):
    """The subset of `paho.mqtt.client.Client` this module uses (so tests can fake it)."""

    on_connect: Any

    def username_pw_set(self, username: str | None, password: str | None = None) -> None: ...
    def connect(self, host: str, port: int = 1883, keepalive: int = 60) -> Any: ...
    def loop_start(self) -> Any: ...
    def loop_stop(self) -> Any: ...
    def disconnect(self) -> Any: ...
    def publish(self, topic: str, payload: str, qos: int = 0) -> PublishInfo: ...


def _default_client_factory() -> MqttClient:
    return mqtt.Client(CallbackAPIVersion.VERSION2)


class ThingsBoardExporter:
    name = "thingsboard"

    def __init__(
        self,
        host: str,
        port: int,
        token: str,
        *,
        client_factory: Callable[[], MqttClient] = _default_client_factory,
        connect_timeout: float = CONNECT_TIMEOUT,
        publish_timeout: float = PUBLISH_TIMEOUT,
        chunk_size: int = CHUNK_SIZE,
    ) -> None:
        self.host = host
        self.port = port
        self._token = token
        self._client_factory = client_factory
        self._connect_timeout = connect_timeout
        self._publish_timeout = publish_timeout
        self._chunk_size = chunk_size

    def export(self, readings: Sequence[ContainerReading], fetched_at: datetime) -> None:
        payloads = build_payloads(readings, now_ms=int(fetched_at.timestamp() * 1000))
        if not payloads.telemetry:
            log.info("No monitored containers with measurements - nothing to upload.")
            return
        self.send(payloads)
        log.info("Sent %d containers to ThingsBoard.", len(payloads.telemetry))

    def send(self, payloads: Payloads) -> None:
        """Connect, publish attributes then telemetry in chunks, and always disconnect."""
        client = self._client_factory()
        client.username_pw_set(self._token)

        connected = threading.Event()
        result: dict[str, ReasonCode] = {}

        def on_connect(
            _client: Any, _userdata: Any, _flags: Any, reason_code: ReasonCode, _props: Any
        ) -> None:
            result["rc"] = reason_code
            connected.set()

        client.on_connect = on_connect

        try:
            client.connect(self.host, self.port, keepalive=60)
        except OSError as exc:
            raise ThingsBoardError(
                f"Cannot reach ThingsBoard at {self.host}:{self.port}: {exc}"
            ) from exc

        client.loop_start()
        try:
            if not connected.wait(self._connect_timeout):
                raise ThingsBoardError(
                    f"No login response from ThingsBoard within {self._connect_timeout:g} s "
                    "(is it fully started?)"
                )
            rc = result["rc"]
            if rc.is_failure:
                raise ThingsBoardError(
                    f"ThingsBoard login failed: {rc} - check TB_GATEWAY_TOKEN and that the "
                    "device has 'Is gateway' enabled"
                )

            for topic, payload in (
                (ATTRIBUTES_TOPIC, payloads.attributes),
                (TELEMETRY_TOPIC, payloads.telemetry),
            ):
                for batch in chunked(payload, self._chunk_size):
                    self._publish(client, topic, batch)
        finally:
            client.disconnect()
            client.loop_stop()

    def _publish(self, client: MqttClient, topic: str, batch: Mapping[str, Any]) -> None:
        info = client.publish(topic, json.dumps(batch), qos=1)
        try:
            info.wait_for_publish(timeout=self._publish_timeout)
        except (RuntimeError, ValueError) as exc:
            raise ThingsBoardError(f"Publish to {topic} failed: {exc}") from exc
        if not info.is_published():
            raise ThingsBoardError(
                f"Publish to {topic} ({len(batch)} devices) not confirmed "
                f"within {self._publish_timeout:g} s"
            )
        log.debug("%s: published %d devices", topic, len(batch))
