"""Where a dataset's data is, built from what profiling actually found.

The record's ``spatial_coverage`` is::

    {
        "label": "data.cityofnewyork.us",
        "bbox":  {"type": "envelope", "coordinates": [[west, north], [east, south]]},
        "areas": {"type": "multipolygon", "coordinates": [...]},
    }

``areas`` are where atlas-profiler found points
(``profiler_metadata.spatial_coverage``): the boxes around the clusters of
points (``ranges``) plus the small quadtree cells that contain sampled points
(``geohashes4``), so scattered points outside the clusters count too. These are
the boxes and cells the site's coverage map draws, and the search API's
spatial filter matches against them. ``bbox`` is one box enclosing all areas.

If profiling found no locations, the box from the sample's latitude/longitude
columns is used. If there is none either, the record has **no**
``spatial_coverage``: a dataset without locations doesn't match any spatial
filter. (Records used to get a default New York City box instead; see
``fix_spatial_coverage.py``.)

Boxes here are ``[min_lon, min_lat, max_lon, max_lat]``.
"""

from __future__ import annotations

from typing import Any

# Default box that older ingests stored when no location was found, and the
# whole-world default before that. Neither says anything about the data.
PLACEHOLDER_BBOXES = (
    (-74.259, 40.477, -73.7, 40.917),
    (-180.0, -90.0, 180.0, 90.0),
)

# Smallest box side, in degrees (~10 m). A cluster of a single point has zero
# width, which isn't a valid polygon.
_MIN_SIZE = 0.0001


def valid_box(box: Any) -> bool:
    if not isinstance(box, (list, tuple)) or len(box) != 4:
        return False
    try:
        min_lon, min_lat, max_lon, max_lat = (float(v) for v in box)
    except (TypeError, ValueError):
        return False
    return (
        -180.0 <= min_lon <= max_lon <= 180.0
        and -90.0 <= min_lat <= max_lat <= 90.0
    )


def is_placeholder(box: Any) -> bool:
    if not valid_box(box):
        return False
    values = tuple(round(float(v), 6) for v in box)
    return any(values == placeholder for placeholder in PLACEHOLDER_BBOXES)


def _envelope_to_box(envelope: Any) -> list[float] | None:
    """atlas-profiler range ``{"type": "envelope", "coordinates": [[w, n], [e, s]]}`` to a box."""
    if not isinstance(envelope, dict):
        return None
    coords = envelope.get("coordinates")
    try:
        (lon_a, lat_a), (lon_b, lat_b) = coords
        box = [min(lon_a, lon_b), min(lat_a, lat_b), max(lon_a, lon_b), max(lat_a, lat_b)]
        box = [float(v) for v in box]
    except (TypeError, ValueError):
        return None
    return box if valid_box(box) else None


def decode_quad_hash(hash_: Any) -> list[float] | None:
    """Box of an atlas-profiler base-4 geohash (``geohashes4``).

    Each digit is 2 bits: the high bit halves the longitude range, the low bit
    the latitude range (profiler.spatial.decode_hash with base=4).
    """
    lat, lon = [-90.0, 90.0], [-180.0, 180.0]
    text = str(hash_ or "")
    if not text or any(c not in "0123" for c in text):
        return None
    for char in text:
        digit = int(char)
        mid = (lon[0] + lon[1]) / 2
        lon = [mid, lon[1]] if digit & 2 else [lon[0], mid]
        mid = (lat[0] + lat[1]) / 2
        lat = [mid, lat[1]] if digit & 1 else [lat[0], mid]
    return [lon[0], lat[0], lon[1], lat[1]]


def profiler_boxes(profiler_metadata: Any) -> list[list[float]]:
    """Cluster boxes and point cells from atlas-profiler's spatial coverage, without duplicates."""
    if not isinstance(profiler_metadata, dict):
        return []
    entries = profiler_metadata.get("spatial_coverage")
    if not isinstance(entries, list):
        return []

    boxes: list[list[float]] = []
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        ranges = entry.get("ranges")
        for item in ranges if isinstance(ranges, list) else []:
            box = _envelope_to_box(item.get("range") if isinstance(item, dict) else None)
            if box and box not in boxes:
                boxes.append(box)
        cells = entry.get("geohashes4")
        for cell in cells if isinstance(cells, list) else []:
            box = decode_quad_hash(cell.get("hash") if isinstance(cell, dict) else None)
            if box and box not in boxes:
                boxes.append(box)
    return boxes


def coverage_boxes(profiler_metadata: Any, sample_box: Any = None) -> list[list[float]]:
    """Areas covered by the data: profiler clusters, else the sample's box, else none."""
    boxes = profiler_boxes(profiler_metadata)
    if boxes:
        return boxes
    if valid_box(sample_box) and not is_placeholder(sample_box):
        return [[float(v) for v in sample_box]]
    return []


def _padded(box: list[float]) -> list[float]:
    min_lon, min_lat, max_lon, max_lat = box
    if max_lon - min_lon < _MIN_SIZE:
        min_lon, max_lon = max(-180.0, min_lon - _MIN_SIZE / 2), min(180.0, max_lon + _MIN_SIZE / 2)
    if max_lat - min_lat < _MIN_SIZE:
        min_lat, max_lat = max(-90.0, min_lat - _MIN_SIZE / 2), min(90.0, max_lat + _MIN_SIZE / 2)
    return [min_lon, min_lat, max_lon, max_lat]


def build_spatial_coverage(boxes: list[list[float]], label: str | None = None) -> dict[str, Any] | None:
    """The record's ``spatial_coverage`` for these boxes, or None if there are none."""
    boxes = [_padded(box) for box in boxes if valid_box(box)]
    if not boxes:
        return None

    west = min(b[0] for b in boxes)
    south = min(b[1] for b in boxes)
    east = max(b[2] for b in boxes)
    north = max(b[3] for b in boxes)
    polygons = [
        [[[w, s], [e, s], [e, n], [w, n], [w, s]]]
        for w, s, e, n in boxes
    ]

    coverage: dict[str, Any] = {
        "bbox": {"type": "envelope", "coordinates": [[west, north], [east, south]]},
        "areas": {"type": "multipolygon", "coordinates": polygons},
    }
    if label:
        coverage = {"label": label, **coverage}
    return coverage


def coverage_for_record(record: dict[str, Any], sample_box: Any = None) -> dict[str, Any] | None:
    """Recompute ``spatial_coverage`` for a stored record from its profile.

    ``sample_box`` defaults to ``profiler_metadata.spatial_bbox`` (where older
    records kept the chosen box), ignoring the placeholder boxes.
    """
    profiler_metadata = record.get("profiler_metadata")
    if sample_box is None and isinstance(profiler_metadata, dict):
        sample_box = profiler_metadata.get("spatial_bbox")
    label = (record.get("spatial_coverage") or {}).get("label") or record.get("domain")
    return build_spatial_coverage(coverage_boxes(profiler_metadata, sample_box), label)


def with_recomputed_coverage(record: dict[str, Any]) -> dict[str, Any]:
    """A copy of ``record`` with ``spatial_coverage`` rebuilt from its profile,
    and a placeholder ``profiler_metadata.spatial_bbox`` removed."""
    record = dict(record)
    profiler_metadata = record.get("profiler_metadata")
    if isinstance(profiler_metadata, dict) and is_placeholder(profiler_metadata.get("spatial_bbox")):
        record["profiler_metadata"] = {k: v for k, v in profiler_metadata.items() if k != "spatial_bbox"}

    coverage = coverage_for_record(record)
    if coverage:
        record["spatial_coverage"] = coverage
    else:
        record.pop("spatial_coverage", None)
    return record
