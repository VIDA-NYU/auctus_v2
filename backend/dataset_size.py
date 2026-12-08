"""How big a dataset is: rows, columns and (estimated) size in bytes.

Portals rarely say how big a dataset file is (Socrata's metadata doesn't, and
its CSV export is streamed without a length), and downloading every full
dataset just to measure it is too expensive. So:

- ``row_count`` comes from the portal (``Provider.row_count``);
- ``size_bytes`` is the sample's bytes per row times ``row_count``, with
  ``size_estimated: true``. When the whole dataset fit in the sample, it is the
  sample's exact size and ``size_estimated`` is false;
- ``column_count`` comes from the profile.

The sample is the CSV downloaded for profiling; its size and row count are in
``profiler_metadata._sample_telemetry`` and ``profiler_metadata.nb_rows``.
"""

from __future__ import annotations

from typing import Any

SIZE_FIELDS = ("row_count", "column_count", "size_bytes", "size_estimated")


def _int(value: Any) -> int | None:
    try:
        number = int(value)
    except (TypeError, ValueError):
        return None
    return number if number >= 0 else None


def size_fields(record: dict[str, Any], row_count: int | None) -> dict[str, Any]:
    """The size fields for ``record``, given the portal's ``row_count`` (or None).

    Fields that can't be worked out are left out.
    """
    profiler_metadata = record.get("profiler_metadata")
    pm = profiler_metadata if isinstance(profiler_metadata, dict) else {}
    telemetry = pm.get("_sample_telemetry") if isinstance(pm.get("_sample_telemetry"), dict) else {}

    sample_bytes = _int(telemetry.get("bytes_loaded"))
    sample_rows = _int(pm.get("nb_rows"))
    truncated = bool(telemetry.get("truncated_by_rows") or telemetry.get("truncated_by_bytes"))
    sample_complete = bool(telemetry) and not truncated

    fields: dict[str, Any] = {}

    columns = pm.get("columns")
    names = pm.get("attribute_keywords")  # column names; kept even when profiling fails
    column_count = (
        _int(pm.get("nb_columns"))
        or (len(columns) if isinstance(columns, list) and columns else None)
        or (len(names) if isinstance(names, list) and names else None)
    )
    if column_count:
        fields["column_count"] = column_count

    row_count = _int(row_count)
    if row_count is None and sample_complete and sample_rows is not None:
        row_count = sample_rows
    if row_count is not None:
        fields["row_count"] = row_count

    if sample_bytes and sample_rows is not None:
        if sample_complete and (row_count is None or row_count <= sample_rows):
            fields["size_bytes"] = sample_bytes
            fields["size_estimated"] = False
        elif row_count is not None and sample_rows > 0:
            # +1 for the header line, which the sample's bytes include.
            fields["size_bytes"] = round(sample_bytes / (sample_rows + 1) * (row_count + 1))
            fields["size_estimated"] = True

    return fields


def apply_size_fields(record: dict[str, Any], row_count: int | None) -> dict[str, Any]:
    """Set the size fields on ``record`` (removing stale ones). Returns ``record``."""
    for key in SIZE_FIELDS:
        record.pop(key, None)
    record.update(size_fields(record, row_count))
    return record
