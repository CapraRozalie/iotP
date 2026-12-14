"""Golemio API DTOs and their mapping to flat per-container readings.

The pydantic models mirror the JSON of `GET /v2/sortedwastestations` (a GeoJSON
FeatureCollection). Only the fields the collector uses are declared; unknown fields
are ignored, and every optional field defaults to `None` so partial records validate.

One malformed record must not lose the whole page: an invalid station or container is
logged and skipped, and invalid station coordinates are logged and treated as missing.

Timestamps and dates are kept as the raw API strings: the exporters write them out
verbatim, exactly as the original script did.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError, ValidationInfo, field_validator

log = logging.getLogger(__name__)

Number = int | float  # pydantic's smart union keeps 45 as int and 45.5 as float


class _ApiModel(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True)


def _describe(exc: ValidationError) -> str:
    return "; ".join(
        f"{'.'.join(str(p) for p in err['loc']) or 'value'}: {err['msg']}" for err in exc.errors()
    )


def _container_id(item: dict[str, Any]) -> Any:
    return item.get("container_id")


def _station_id(item: dict[str, Any]) -> Any:
    props = item.get("properties")
    return props.get("id") if isinstance(props, dict) else None


def _validate_each[M: BaseModel](
    model: type[M], value: Any, what: str, item_id: Callable[[dict[str, Any]], Any]
) -> Any:
    """Validate list items one by one, dropping (and logging) the invalid ones."""
    if value is None:
        return []
    if not isinstance(value, list):
        return value  # not a list at all: let pydantic report it
    valid: list[M] = []
    for index, item in enumerate(value):
        try:
            valid.append(model.model_validate(item))
        except ValidationError as exc:
            ident = item_id(item) if isinstance(item, dict) else None
            log.warning("Skipping invalid %s #%d (id=%s): %s", what, index, ident, _describe(exc))
    return valid


class Measurement(_ApiModel):
    percent_calculated: Number | None = None
    measured_at_utc: str | None = None
    prediction_utc: str | None = None


class CleaningFrequency(_ApiModel):
    id: int | None = None
    duration: str | None = None
    frequency: int | None = None
    pick_days: str | None = None
    next_pick: str | None = None


class TrashType(_ApiModel):
    id: int | None = None
    description: str | None = None


class Container(_ApiModel):
    container_id: int | str | None = None  # int in practice; a string id is kept as-is
    container_type: str | None = None
    is_monitored: bool = False
    trash_type: TrashType | None = None
    cleaning_frequency: CleaningFrequency | None = None
    last_measurement: Measurement | None = None
    last_pick: str | None = None
    sensor_id: str | None = None

    @field_validator("is_monitored", mode="before")
    @classmethod
    def _null_is_false(cls, value: Any) -> Any:
        return False if value is None else value


class StationProperties(_ApiModel):
    id: int | None = None
    name: str | None = None
    district: str | None = None
    station_number: str | None = None
    is_monitored: bool | None = None
    updated_at: str | None = None
    containers: list[Container] = Field(default_factory=list)

    @field_validator("containers", mode="before")
    @classmethod
    def _valid_containers(cls, value: Any, info: ValidationInfo) -> Any:
        station = info.data.get("id")  # `id` is declared above, so it is already validated
        return _validate_each(Container, value, f"container in station {station}", _container_id)


class Geometry(_ApiModel):
    type: str | None = None
    coordinates: list[float | None] | None = None


class Feature(_ApiModel):
    type: str | None = None
    geometry: Geometry | None = None
    properties: StationProperties = Field(default_factory=StationProperties)

    @field_validator("geometry", mode="before")
    @classmethod
    def _invalid_geometry_is_missing(cls, value: Any) -> Any:
        if value is None:
            return None
        try:
            return Geometry.model_validate(value)
        except ValidationError as exc:
            log.warning("Ignoring invalid station geometry: %s", _describe(exc))
            return None

    @field_validator("properties", mode="before")
    @classmethod
    def _null_to_empty(cls, value: Any) -> Any:
        return {} if value is None else value

    @property
    def lon_lat(self) -> tuple[float | None, float | None]:
        """GeoJSON coordinates are `[lon, lat]`; missing parts become `None`."""
        coords = (self.geometry.coordinates if self.geometry else None) or []
        lon = coords[0] if len(coords) > 0 else None
        lat = coords[1] if len(coords) > 1 else None
        return lon, lat


class FeatureCollection(_ApiModel):
    type: str | None = None
    features: list[Feature] = Field(default_factory=list)

    @field_validator("features", mode="before")
    @classmethod
    def _valid_features(cls, value: Any) -> Any:
        return _validate_each(Feature, value, "station", _station_id)


@dataclass(frozen=True, slots=True)
class ContainerReading:
    """One container, flattened together with its station's data."""

    station_id: int | None
    station_name: str | None
    latitude: float | None
    longitude: float | None
    container_id: int | str | None
    waste_category: str | None
    is_monitored: bool
    fill_level: Number | None
    measured_at: str | None
    next_collection: str | None


def to_readings(features: Iterable[Feature]) -> list[ContainerReading]:
    """Flatten stations into one reading per container, in API order."""
    readings: list[ContainerReading] = []
    for feature in features:
        props = feature.properties
        lon, lat = feature.lon_lat
        for c in props.containers:
            m = c.last_measurement
            readings.append(
                ContainerReading(
                    station_id=props.id,
                    station_name=props.name,
                    latitude=lat,
                    longitude=lon,
                    container_id=c.container_id,
                    waste_category=c.trash_type.description if c.trash_type else None,
                    is_monitored=c.is_monitored,
                    fill_level=m.percent_calculated if m else None,
                    measured_at=m.measured_at_utc if m else None,
                    next_collection=(
                        c.cleaning_frequency.next_pick if c.cleaning_frequency else None
                    ),
                )
            )
    return readings
