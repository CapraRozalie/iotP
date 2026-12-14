"""Write readings to an XML file, grouped by station.

Output format (same as the original script)::

    <?xml version='1.0' encoding='utf-8'?>
    <wasteStations fetched_at="2026-12-14T10:00:00+00:00">
      <station id="251">
        <name>Krausova 604</name>
        <latitude>50.14...</latitude>
        <longitude>14.50...</longitude>
        <container id="42952">
          <waste_category>Kovy</waste_category>
          <fill_level>45</fill_level>
          <timestamp>2026-11-03T17:29:01.000Z</timestamp>
          <next_collection>2026-12-04</next_collection>
        </container>
      </station>
    </wasteStations>

Elements whose value is `None` are left out.
"""

from __future__ import annotations

import logging
import os
import tempfile
import xml.etree.ElementTree as ET
from collections.abc import Sequence
from datetime import datetime
from pathlib import Path

from iot_project.models import ContainerReading

log = logging.getLogger(__name__)

StationKey = tuple[int | None, str | None, float | None, float | None]


def _add(parent: ET.Element, tag: str, value: object) -> None:
    if value is not None:
        ET.SubElement(parent, tag).text = str(value)


def _station_key(r: ContainerReading) -> StationKey:
    return (r.station_id, r.station_name, r.latitude, r.longitude)


def build_xml(
    readings: Sequence[ContainerReading], fetched_at: datetime
) -> ET.ElementTree[ET.Element]:
    """Build the XML document. Stations appear in the order their first container does."""
    root = ET.Element("wasteStations", {"fetched_at": fetched_at.isoformat(timespec="seconds")})

    stations: dict[StationKey, ET.Element] = {}
    for r in readings:
        key = _station_key(r)
        station = stations.get(key)
        if station is None:
            station = ET.SubElement(root, "station", {"id": str(r.station_id)})
            _add(station, "name", r.station_name)
            _add(station, "latitude", r.latitude)
            _add(station, "longitude", r.longitude)
            stations[key] = station

        container = ET.SubElement(station, "container", {"id": str(r.container_id)})
        _add(container, "waste_category", r.waste_category)
        _add(container, "fill_level", r.fill_level)
        _add(container, "timestamp", r.measured_at)
        _add(container, "next_collection", r.next_collection)

    ET.indent(root)
    return ET.ElementTree(root)


def write_atomic(tree: ET.ElementTree[ET.Element], path: Path) -> None:
    """Write `tree` to `path` so readers never see a half-written file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as f:
            tree.write(f, encoding="utf-8", xml_declaration=True)
            f.flush()
            os.fsync(f.fileno())
        os.chmod(tmp_name, 0o644)  # mkstemp creates 0600; match a normally written file
        os.replace(tmp_name, path)
    except BaseException:
        Path(tmp_name).unlink(missing_ok=True)
        raise


class XmlExporter:
    name = "xml"

    def __init__(self, path: Path) -> None:
        self.path = path

    def export(self, readings: Sequence[ContainerReading], fetched_at: datetime) -> None:
        write_atomic(build_xml(readings, fetched_at), self.path)
        log.info("Saved XML: %s (%d containers)", self.path, len(readings))
