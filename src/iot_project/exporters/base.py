"""The interface every exporter implements."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime
from typing import Protocol

from iot_project.models import ContainerReading


class ExportError(Exception):
    """Raised when an exporter could not complete its export."""


class Exporter(Protocol):
    """Sends one run's readings somewhere. Raises on failure; returns `None` on success."""

    name: str

    def export(self, readings: Sequence[ContainerReading], fetched_at: datetime) -> None: ...
