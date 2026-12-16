#!/usr/bin/env python3
"""Socrata Transformation and Profiling Engine for Auctus v2.

This module streams CSV datasets from Socrata portals, profiles them using
atlas-profiler, and normalizes the results into unified metadata records for
downstream ingestion, storage, and search indexing.
"""

from __future__ import annotations

import asyncio
import csv
import io
import json
import logging
import math
import re
import tempfile
import sys
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from atlas_profiler import process_dataset
from dateutil.parser import parse as parse_datetime
import httpx

from http_retry import SourceUnavailableError, with_http_retries as _with_http_retries
from providers.socrata import export_csv_url
from spatial_coverage import build_spatial_coverage, coverage_boxes

LOGGER = logging.getLogger("crawlers.socrata.transformer")

# Configuration defaults (can be overridden from backend/config/config.json)
DEFAULT_MAX_SAMPLE_ROWS = 500
DEFAULT_MAX_SAMPLE_BYTES = 2 * 1024 * 1024
DEFAULT_HTTP_TIMEOUT_SECONDS = 30.0

def _load_active_portal_config() -> tuple[dict[str, Any], dict[str, Any]]:
    """Return (portal_config, pipeline_settings) for the active portal from config/config.json."""
    cfg = {}
    try:
        cfg_path = Path(__file__).resolve().parents[2] / "config" / "config.json"
        with open(cfg_path, "r", encoding="utf-8") as fh:
            cfg = json.load(fh)
    except Exception:
        LOGGER.debug("No config.json found or failed to load; using defaults")

    active = cfg.get("active_portal")
    portals = cfg.get("portals", {})
    portal_cfg = portals.get(active, {}) if active else {}
    pipeline_settings = cfg.get("pipeline_settings", {})
    return portal_cfg, pipeline_settings

@dataclass
class SampleStats:
    sample_path: Path
    bytes_written: int
    newline_count: int
    truncated_by_rows: bool
    truncated_by_bytes: bool


# ---------------------------------------------------------------------------
# Socrata metadata helpers
# ---------------------------------------------------------------------------

def _normalize_iso_date(value: Any) -> str | None:
    """Normalize a Socrata timestamp or ISO string into YYYY-MM-DD."""
    if value in (None, ""):
        return None

    try:
        if isinstance(value, (int, float)):
            seconds = float(value)
            if seconds > 10_000_000_000:
                seconds /= 1000.0
            dt = datetime.fromtimestamp(seconds, tz=timezone.utc)
            return dt.date().isoformat()

        text = str(value).strip()
        if not text:
            return None

        dt = parse_datetime(text)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.date().isoformat()
    except Exception:
        return None


# Socrata deprecated the legacy CSV download endpoint
# (/api/views/{id}/rows.csv?accessType=DOWNLOAD) on 2026-10-07; it now answers
# 410 "feature_deprecated" and is fully sunset on 2026-12-22. Use:
#   - SODA /resource/{id}.csv with $limit for bounded sampling (the server returns
#     only the rows we need; without $limit SODA silently caps at 1000 rows), and
#   - /api/v3/views/{id}/export.csv as the user-facing full-file download link.
# Note: SODA CSV headers are API field names (e.g. "vehicle_license_number"),
# not the display names the legacy export used.


def socrata_sample_csv_url(base_url: str, dataset_id: str, max_rows: int) -> str:
    """SODA CSV endpoint returning at most `max_rows` rows, for profiling samples."""
    return f"{base_url.rstrip('/')}/resource/{dataset_id}.csv?$limit={int(max_rows)}"


# Full-dataset profiling downloads the bulk export (/api/v3/views/{id}/export.csv),
# not SODA: a SODA query for millions of rows sends nothing for minutes and the
# connection gets dropped, and paging SODA with $offset gets slower with every
# page (skipping 20M rows takes ~2 minutes) while :id paging isn't supported on
# every dataset. The export starts after up to about a minute and then streams
# at several MB/s. Its header has the columns' display names, which are renamed
# to the API field names the sample has (see field_name_header), so both modes
# give profiles with the same column names.
FULL_DOWNLOAD_FIRST_BYTE_SECONDS = 300.0


def field_name_header(header_line: bytes, view_columns: list[dict[str, Any]]) -> bytes:
    """The export's header line with each display name replaced by its API field name.

    ``view_columns`` is the view metadata's ``columns`` (``name``, ``fieldName``).
    Columns are matched by name, or by position when the names don't all match
    and the counts agree; otherwise the header is returned unchanged.
    """
    ending = b"\r\n" if header_line.endswith(b"\r\n") else b"\n"
    text = header_line.decode("utf-8-sig", errors="replace").rstrip("\r\n")
    names = next(csv.reader([text]), [])
    columns = [
        c for c in view_columns
        if isinstance(c, dict) and c.get("fieldName") and not str(c["fieldName"]).startswith(":")
    ]
    by_name = {str(c.get("name")): str(c["fieldName"]) for c in columns}
    if names and all(n in by_name for n in names) and len(set(names)) == len(names):
        fields = [by_name[n] for n in names]
    elif names and len(names) == len(columns):
        fields = [str(c["fieldName"]) for c in columns]
    else:
        LOGGER.warning("Could not match the export's columns to field names; keeping display names")
        return header_line
    buffer = io.StringIO()
    csv.writer(buffer, lineterminator="").writerow(fields)
    return buffer.getvalue().encode("utf-8") + ending


def socrata_export_csv_url(base_url: str, dataset_id: str) -> str:
    """Full CSV export of the dataset, stored as the record's download link."""
    return export_csv_url(base_url, dataset_id)


async def fetch_socrata_metadata(client: httpx.AsyncClient, dataset_id: str, base_url: str) -> dict[str, Any]:
    """Fetch the Socrata view metadata payload and extract core catalog fields.

    `base_url` should be the portal base (e.g. https://data.cityofnewyork.us)
    """
    metadata_url = f"{base_url.rstrip('/')}/api/views/{dataset_id}.json"
    response = await client.get(metadata_url)
    response.raise_for_status()
    payload = response.json()

    title = payload.get("name") or payload.get("title") or payload.get("displayName") or dataset_id
    description = payload.get("description") or payload.get("notes") or payload.get("blurb") or ""
    publisher = payload.get("ownerDisplayName") or payload.get("attribution") or payload.get("ownerName") or ""
    # The portal's own topic labels, e.g. "Health" and ["restaurant", "food", "inspection"].
    category = str(payload.get("category") or "").strip() or None
    tags = [str(t).strip() for t in payload.get("tags") or [] if str(t).strip()]

    download_url = (
        payload.get("downloadUrl")
        or payload.get("csvDownloadUrl")
        or socrata_export_csv_url(base_url, dataset_id)
    )

    return {
        "id": dataset_id,
        "title": title,
        "description": description,
        "publisher": publisher,
        "category": category,
        "tags": tags,
        "source": "Socrata",
        "last_update_date": _normalize_iso_date(payload.get("rowsUpdatedAt") or payload.get("viewLastModified")),
        "download_url": download_url,
        "socrata_metadata": payload,
    }


# ---------------------------------------------------------------------------
# Sample streaming helpers
# ---------------------------------------------------------------------------

def _readable_bytes(num_bytes: int) -> str:
    units = ["B", "KiB", "MiB", "GiB"]
    size = float(num_bytes)
    for unit in units:
        if size < 1024.0 or unit == units[-1]:
            return f"{size:.2f} {unit}"
        size /= 1024.0
    return f"{num_bytes} B"


def _trim_to_last_newline(path: Path) -> int:
    """Cut the file after its last newline; return the new size in bytes."""
    with open(path, "rb+") as fh:
        fh.seek(0, 2)
        size = fh.tell()
        block = 64 * 1024
        position = size
        while position > 0:
            start = max(0, position - block)
            fh.seek(start)
            found = fh.read(position - start).rfind(b"\n")
            if found != -1:
                fh.truncate(start + found + 1)
                return start + found + 1
            position = start
        return size  # no newline at all: keep it, the profiler will report the error


async def stream_csv_sample(
    client: httpx.AsyncClient,
    csv_url: str,
    max_rows: int | None = None,
    max_bytes: int | None = None,
    full: bool = False,
    rewrite_header: Callable[[bytes], bytes] | None = None,
) -> SampleStats:
    """Stream the CSV endpoint into a temp file: a bounded sample, or with
    ``full=True`` the whole response (no row cap; ``max_bytes`` caps it only
    if given). ``rewrite_header`` is applied to the first line (e.g.
    field_name_header)."""
    if full:
        max_rows = math.inf
        max_bytes = max_bytes if max_bytes is not None else math.inf
    if max_rows is None:
        max_rows = DEFAULT_MAX_SAMPLE_ROWS
    if max_bytes is None:
        max_bytes = DEFAULT_MAX_SAMPLE_BYTES
    tmp = tempfile.NamedTemporaryFile(mode="wb", delete=False, suffix=".csv")
    bytes_written = 0
    newline_count = 0
    truncated_by_rows = False
    truncated_by_bytes = False
    header = b"" if rewrite_header else None  # buffered until its newline

    try:
        async with client.stream("GET", csv_url) as response:
            response.raise_for_status()
            async for chunk in response.aiter_bytes():
                if not chunk:
                    continue
                if header is not None:
                    header += chunk
                    end = header.find(b"\n")
                    if end == -1:
                        continue
                    chunk = rewrite_header(header[: end + 1]) + header[end + 1 :]
                    header = None

                remaining = max_bytes - bytes_written
                if remaining <= 0:
                    truncated_by_bytes = True
                    break

                if len(chunk) > remaining:
                    chunk = chunk[: int(remaining)]
                    truncated_by_bytes = True

                tmp.write(chunk)
                bytes_written += len(chunk)
                newline_count += chunk.count(b"\n")

                if newline_count >= max_rows + 1:
                    truncated_by_rows = True
                    break
    except BaseException:
        # Don't leave a partial temp file behind for each failed attempt.
        tmp.close()
        Path(tmp.name).unlink(missing_ok=True)
        raise
    finally:
        if not tmp.closed:
            tmp.flush()
            tmp.close()

    if truncated_by_rows or truncated_by_bytes:
        # The download stopped mid-stream: drop the incomplete last line, which
        # would otherwise make the CSV fail to parse (e.g. an unterminated quote).
        bytes_written = _trim_to_last_newline(Path(tmp.name))

    return SampleStats(
        sample_path=Path(tmp.name),
        bytes_written=bytes_written,
        newline_count=newline_count,
        truncated_by_rows=truncated_by_rows,
        truncated_by_bytes=truncated_by_bytes,
    )


# ---------------------------------------------------------------------------
# Coverage from the profiler
# ---------------------------------------------------------------------------

# Bookkeeping columns: when the portal or publisher last touched the row, not
# when the data is about. Left out of the dataset's temporal coverage.
BOOKKEEPING_DATE_RE = re.compile(
    r"(^|[^a-z])(updated?|modified|last_?update[sd]?|last_?modified|refresh(ed)?|loaded|"
    r"as_?of|extract(ed)?|run_?date|record_?date|created_?at|updated_?at)([^a-z]|$)",
    re.IGNORECASE,
)
# A column whose whole range is this close to the profiling time is treated as a
# refresh stamp (e.g. every row says "today") when other date columns exist.
REFRESH_STAMP_SECONDS = 2 * 24 * 3600
# Column bounds outside these years are data-entry errors (e.g. 0001-01-01 for a
# missing date) and are ignored, so one bad value doesn't stretch the coverage.
PLAUSIBLE_DATES = (
    datetime(1800, 1, 1, tzinfo=timezone.utc).timestamp(),
    datetime(2200, 1, 1, tzinfo=timezone.utc).timestamp(),
)


def _epoch_to_date(seconds: Any) -> str | None:
    try:
        return datetime.fromtimestamp(float(seconds), tz=timezone.utc).date().isoformat()
    except (TypeError, ValueError, OverflowError, OSError):
        return None


def temporal_coverage_from_profile(
    profiler_output: dict[str, Any],
    profiled_at: datetime | None = None,
) -> tuple[str | None, str | None]:
    """The dataset's time span (start, end as YYYY-MM-DD) from atlas-profiler's
    ``temporal_coverage``, or (None, None).

    The profiler finds date columns by their values and gives each one's range
    (epoch seconds). The span runs from the earliest start to the latest end
    over the date columns, leaving out bookkeeping columns (BOOKKEEPING_DATE_RE),
    implausible bounds (outside PLAUSIBLE_DATES) and, when other date columns
    remain, refresh stamps (a range entirely within REFRESH_STAMP_SECONDS of
    profiling).
    """
    now = (profiled_at or datetime.now(timezone.utc)).timestamp()
    columns: list[tuple[str, float, float]] = []
    for entry in profiler_output.get("temporal_coverage") or []:
        if not isinstance(entry, dict):
            continue
        name = " ".join(str(n) for n in entry.get("column_names") or [])
        lows, highs = [], []
        for item in entry.get("ranges") or []:
            bounds = item.get("range") if isinstance(item, dict) else None
            if isinstance(bounds, dict):
                if isinstance(bounds.get("gte"), (int, float)):
                    lows.append(float(bounds["gte"]))
                if isinstance(bounds.get("lte"), (int, float)):
                    highs.append(float(bounds["lte"]))
        low_bound, high_bound = PLAUSIBLE_DATES
        lows = [v for v in lows if low_bound <= v <= high_bound]
        highs = [v for v in highs if low_bound <= v <= high_bound]
        if lows or highs:
            columns.append((name, min(lows) if lows else None, max(highs) if highs else None))

    kept = [c for c in columns if not BOOKKEEPING_DATE_RE.search(c[0])]
    not_stamps = [
        c for c in kept
        if not (c[1] is not None and c[2] is not None
                and now - c[1] <= REFRESH_STAMP_SECONDS and now - c[2] <= REFRESH_STAMP_SECONDS)
    ]
    if not_stamps:
        kept = not_stamps
    starts = [c[1] for c in kept if c[1] is not None]
    ends = [c[2] for c in kept if c[2] is not None]
    return (
        _epoch_to_date(min(starts)) if starts else None,
        _epoch_to_date(max(ends)) if ends else None,
    )


def _valid_bbox(bbox: Any) -> bool:
    if not isinstance(bbox, (list, tuple)) or len(bbox) != 4:
        return False
    try:
        min_lon, min_lat, max_lon, max_lat = [float(v) for v in bbox]
    except Exception:
        return False
    return (
        -180.0 <= min_lon <= 180.0 and -90.0 <= min_lat <= 90.0 and
        -180.0 <= max_lon <= 180.0 and -90.0 <= max_lat <= 90.0 and
        min_lon < max_lon and min_lat < max_lat
    )


def _profiler_bbox(profiler_output: dict[str, Any]) -> list[float] | None:
    """The profiler's WGS84 bounding box, if it gives a valid one.

    There is deliberately no default box: a made-up box makes the dataset
    match spatial searches for places it has no data about.
    """
    candidate = profiler_output.get("spatial_bbox") or profiler_output.get("bbox")
    if _valid_bbox(candidate):
        return [float(v) for v in candidate]
    return None


def _merge_profiler_output(
    profiler_output: dict[str, Any],
    sample_stats: SampleStats,
) -> dict[str, Any]:
    """Flatten atlas-profiler fields directly into profiler_metadata layout."""
    
    # Initialize our profile metadata directly using the profiler's root dict output
    meta = dict(profiler_output)

    # Inject the additional environment sample telemetry stats at the root of profiler_metadata
    meta["_sample_telemetry"] = {
        "path": str(sample_stats.sample_path),
        "bytes_loaded": sample_stats.bytes_written,
        "bytes_human": _readable_bytes(sample_stats.bytes_written),
        "newline_count": sample_stats.newline_count,
        "truncated_by_rows": sample_stats.truncated_by_rows,
        "truncated_by_bytes": sample_stats.truncated_by_bytes,
    }

    # Ensure high-level summary count defaults exist if the actual library did not specify them
    raw_columns = meta.get("columns", [])
    meta.setdefault("nb_profiled_rows", len(raw_columns))
    
    meta["nb_spatial_columns"] = len([
        c for c in raw_columns if isinstance(c, dict) and 
        ("GeoCoordinates" in str(c.get("structural_type")) or "AdministrativeArea" in str(c.get("semantic_types")))
    ])
    meta["nb_temporal_columns"] = len([
        c for c in raw_columns if isinstance(c, dict) and "DateTime" in str(c.get("structural_type"))
    ])
    
    meta.setdefault("nb_numerical_columns", profiler_output.get("nb_numerical_columns", 0))
    meta.setdefault("nb_categorical_columns", profiler_output.get("nb_categorical_columns", 0))
    
    # Compute safe validated internal spatial coordinates
    bbox = _profiler_bbox(profiler_output)
    if bbox:
        meta["spatial_bbox"] = bbox
    else:
        meta.pop("spatial_bbox", None)

    return meta


def _run_profiler(csv_path: Path, full_dataset: bool = False) -> Any:
    """Run atlas-profiler on the downloaded CSV file (blocking).

    Given the file's path, the profiler reads the CSV itself and computes the
    row count, per-column statistics and latitude/longitude coverage over every
    row of the file; column types and value ranges come from a uniform random
    sample of it when the file is large (at least 10,000 rows). With
    ``full_dataset`` (the whole dataset was downloaded), ``full_statistics``
    also computes the histograms over every row.

    With ``plots=True`` the profiler also stores each column's distribution
    (``columns[].plot``), shown in the dataset sample view; plots are not
    indexed (see opensearch_client.py). numpy's histogram can fail on some
    columns (e.g. "Too many bins for data range" for huge values close
    together), which would fail the whole profile, so then profile again
    without plots.
    """

    def run(plots: bool) -> Any:
        return process_dataset(
            str(csv_path),
            geo_classifier=True,
            geo_classifier_threshold=0.5,
            coverage=True,
            plots=plots,
            full_statistics=full_dataset and plots,
            include_sample=True,
        )

    try:
        return run(plots=True)
    except ValueError as exc:
        LOGGER.warning("Profiling with plots failed (%s); profiling again without plots", exc)
        return run(plots=False)


async def build_validation_record(
    dataset_id: str,
    base_url: str | None = None,
    max_sample_rows: int | None = None,
    max_sample_bytes: int | None = None,
    http_timeout_seconds: float | None = None,
    spatial_label: str | None = None,
    full_dataset: bool = False,
    max_full_bytes: int | None = None,
) -> dict[str, Any]:
    """Run the full workflow for a specific Socrata dataset and return a catalog-shaped JSON record.

    By default only a sample is downloaded and profiled (``max_sample_rows`` /
    ``max_sample_bytes``). With ``full_dataset`` the whole dataset is downloaded
    and profiled (see ``profile_mode`` in the record); with ``max_full_bytes``
    a download past that size is stopped and the dataset is left out
    (SourceUnavailableError), never profiled from part of the file. Coverage, types and
    statistics all come from atlas-profiler.

    Configuration for portals and pipeline limits is read from `backend/config/config.json`.
    """
    portal_cfg, pipeline_settings = _load_active_portal_config()
    base_url = base_url or portal_cfg.get("base_url", "https://data.cityofnewyork.us")
    spatial_label = spatial_label if spatial_label is not None else portal_cfg.get("label", "")

    max_rows = int(max_sample_rows if max_sample_rows is not None else pipeline_settings.get("max_sample_rows", DEFAULT_MAX_SAMPLE_ROWS))
    max_bytes = int(max_sample_bytes if max_sample_bytes is not None else pipeline_settings.get("max_sample_bytes", DEFAULT_MAX_SAMPLE_BYTES))
    timeout_seconds = float(http_timeout_seconds if http_timeout_seconds is not None else pipeline_settings.get("http_timeout_seconds", DEFAULT_HTTP_TIMEOUT_SECONDS))
    # A read timeout: how long to wait for each part of the response, not for
    # the whole download, so large full downloads aren't cut off. The export
    # can take a minute or more to send its first byte.
    read_timeout = max(timeout_seconds, FULL_DOWNLOAD_FIRST_BYTE_SECONDS) if full_dataset else timeout_seconds
    http_timeout = httpx.Timeout(read_timeout, connect=15.0)

    errors: list[str] = []
    if full_dataset:
        csv_url = socrata_export_csv_url(base_url, dataset_id)
    else:
        csv_url = socrata_sample_csv_url(base_url, dataset_id, max_rows)

    # Both requests must succeed: without the metadata the record would have no
    # title or description, and without the data there is nothing to profile.
    # Failures raise SourceUnavailableError so that the worker keeps the
    # dataset's previous record instead of overwriting it with a partial one.
    async with httpx.AsyncClient(timeout=http_timeout, follow_redirects=True) as client:
        socrata = await _with_http_retries(
            f"Metadata request for {dataset_id}",
            lambda: fetch_socrata_metadata(client, dataset_id, base_url),
        )
        view_columns = (socrata.get("socrata_metadata") or {}).get("columns") or []
        rewrite_header = (lambda line: field_name_header(line, view_columns)) if full_dataset else None
        sample_stats = await _with_http_retries(
            f"{'Full download' if full_dataset else 'Sample download'} for {dataset_id}",
            lambda: stream_csv_sample(
                client, csv_url, max_rows=max_rows,
                max_bytes=max_full_bytes if full_dataset else max_bytes,
                full=full_dataset, rewrite_header=rewrite_header,
            ),
        )
    if full_dataset and sample_stats.truncated_by_bytes:
        # The size estimate was too low. A profile of part of the file would
        # be wrong, so leave the dataset for a run without --max-size-gb.
        sample_stats.sample_path.unlink(missing_ok=True)
        raise SourceUnavailableError(
            f"Dataset {dataset_id} is larger than the --max-size-gb cap "
            f"({max_full_bytes / 1e9:.2f} GB); left out of this run",
            transient=False,
        )
    LOGGER.info(
        "Downloaded %s of dataset %s (%s, %d lines)",
        "all rows" if full_dataset else "a sample",
        dataset_id,
        _readable_bytes(sample_stats.bytes_written),
        sample_stats.newline_count,
    )

    profiled_at = datetime.now(timezone.utc)
    try:
        try:
            # CPU-heavy and synchronous: run it in a thread so it doesn't block the
            # event loop. In the ARQ worker several datasets are processed
            # concurrently, and a blocked loop makes the other jobs' HTTP and Redis
            # connections time out.
            profiler_output = await asyncio.to_thread(_run_profiler, sample_stats.sample_path, full_dataset)
            if not isinstance(profiler_output, dict):
                profiler_output = dict(profiler_output)
        except Exception as exc:
            LOGGER.exception("atlas-profiler execution failed")
            headers = _csv_header(sample_stats.sample_path)
            profiler_output = {
                "types": ["categorical"],
                "columns": [],
                "attribute_keywords": headers,
                "sample": _csv_head(sample_stats.sample_path, SAMPLE_CSV_ROWS),
                "error": str(exc),
            }
            errors.append(f"profiler_error: {exc}")
    finally:
        sample_stats.sample_path.unlink(missing_ok=True)  # full downloads can be large

    profiler_metadata = _merge_profiler_output(profiler_output, sample_stats)
    temporal_start, temporal_end = temporal_coverage_from_profile(profiler_output, profiled_at)

    # A few example rows (header + up to 20, picked at random by the profiler)
    # for downstream consumers such as AutoDDG. Stored in the MinIO full record
    # and stripped from the search index by isolate_search_payload().
    sample_csv = profiler_output.get("sample") if isinstance(profiler_output.get("sample"), str) else ""

    record = {
        "id": socrata["id"],
        "title": socrata["title"],
        "description": socrata["description"],
        "category": socrata["category"],
        "tags": socrata["tags"],
        "source": socrata["source"],
        "download_url": socrata["download_url"],
        "sample": sample_csv,
        # How the profile was made: "full" (every row downloaded and profiled)
        # or "sample" (the first max_sample_rows rows).
        "profile_mode": "full" if full_dataset else "sample",

        # Mirror types array layout flat on the root level as established in synthetic sample
        "types": profiler_metadata.get("types", []),

        "temporal_coverage": {
            "start": temporal_start,
            "end": temporal_end,
        },
        "profiler_metadata": profiler_metadata,
        "errors": errors,
    }

    spatial = build_spatial_coverage(
        coverage_boxes(profiler_metadata, profiler_metadata.get("spatial_bbox")),
        spatial_label,
    )
    if spatial:
        record["spatial_coverage"] = spatial

    return record


SAMPLE_CSV_ROWS = 20


def _csv_header(path: Path) -> list[str]:
    """Column names from the CSV's first line, or [] if it can't be read."""
    try:
        with open(path, mode="r", encoding="utf-8", errors="replace", newline="") as fh:
            return next(csv.reader(fh), [])
    except Exception:
        return []


def _csv_head(path: Path, rows: int) -> str:
    """The CSV's header and first ``rows`` lines, as text, or "" if it can't be read."""
    try:
        with open(path, mode="r", encoding="utf-8", errors="replace", newline="") as fh:
            return "".join(line for _, line in zip(range(rows + 1), fh))
    except Exception:
        return ""


async def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")

    if len(sys.argv) < 2:
        print("Usage: python -m crawlers.socrata.transformer <dataset_id>")
        raise SystemExit(2)

    dataset_id = sys.argv[1]
    result = await build_validation_record(dataset_id)
    print(json.dumps(result, indent=2, ensure_ascii=False, default=str))


if __name__ == "__main__":
    asyncio.run(main())