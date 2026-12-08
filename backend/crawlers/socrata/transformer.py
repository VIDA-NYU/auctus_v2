#!/usr/bin/env python3
"""Socrata Transformation and Profiling Engine for Auctus v2.

This module streams CSV datasets from Socrata portals, profiles them using
atlas-profiler, and normalizes the results into unified metadata records for
downstream ingestion, storage, and search indexing.
"""

from __future__ import annotations

import asyncio
import csv
import json
import logging
import math
import random
import re
import tempfile
import sys
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Awaitable, Callable, TypeVar

import pandas as pd
from atlas_profiler import process_dataset
from dateutil.parser import parse as parse_datetime
import httpx

from providers.socrata import export_csv_url

LOGGER = logging.getLogger("crawlers.socrata.transformer")

# Configuration defaults (can be overridden from backend/config/config.json)
DEFAULT_MAX_SAMPLE_ROWS = 500
DEFAULT_MAX_SAMPLE_BYTES = 2 * 1024 * 1024
DEFAULT_HTTP_TIMEOUT_SECONDS = 30.0

# Quick in-request retries for temporary portal errors. Socrata portals return
# 503 intermittently; a failed request is often fine a few seconds later.
# Longer outages are retried at the job level by the ARQ worker.
HTTP_RETRY_ATTEMPTS = 3
HTTP_RETRY_BASE_DELAY_SECONDS = 2.0

_T = TypeVar("_T")


class SourceUnavailableError(RuntimeError):
    """The portal could not provide a dataset's metadata or sample right now.

    Raised after retries are exhausted for temporary errors (5xx, 429,
    timeouts, connection errors), and for permanent ones such as 404. The
    worker treats it as "try again later" and never stores a partial record.
    """

    def __init__(self, message: str, *, transient: bool) -> None:
        super().__init__(message)
        self.transient = transient


def _is_transient_http_error(exc: BaseException) -> bool:
    if isinstance(exc, httpx.HTTPStatusError):
        status = exc.response.status_code
        return status == 429 or status >= 500
    return isinstance(exc, httpx.TransportError)  # timeouts, connection errors


async def _with_http_retries(what: str, request: Callable[[], Awaitable[_T]]) -> _T:
    """Run an HTTP request, retrying temporary failures with backoff.

    Raises SourceUnavailableError once retries are exhausted, or immediately
    for errors that retrying won't fix (e.g. 404).
    """
    for attempt in range(1, HTTP_RETRY_ATTEMPTS + 1):
        try:
            return await request()
        except (httpx.HTTPStatusError, httpx.TransportError) as exc:
            transient = _is_transient_http_error(exc)
            if not transient or attempt == HTTP_RETRY_ATTEMPTS:
                raise SourceUnavailableError(
                    f"{what} failed after {attempt} attempt(s): {exc}", transient=transient
                ) from exc
            delay = HTTP_RETRY_BASE_DELAY_SECONDS * 2 ** (attempt - 1) * random.uniform(0.75, 1.25)
            LOGGER.warning("%s failed (%s); retrying in %.1fs (attempt %d/%d)",
                           what, exc, delay, attempt, HTTP_RETRY_ATTEMPTS)
            await asyncio.sleep(delay)
    raise AssertionError("unreachable")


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

LAT_NAME_RE = re.compile(r"(^|[^a-z])(lat|latitude)([^a-z]|$)", re.IGNORECASE)
LON_NAME_RE = re.compile(r"(^|[^a-z])(lon|lng|long|longitude)([^a-z]|$)", re.IGNORECASE)
DATE_NAME_RE = re.compile(
    r"(^|[^a-z])(date|time|timestamp|created|updated|opened|closed|start|end)([^a-z]|$)",
    re.IGNORECASE,
)
WKT_POINT_RE = re.compile(
    r"POINT\s*\(\s*([-+]?\d+(?:\.\d+)?)\s+([-+]?\d+(?:\.\d+)?)\s*\)",
    re.IGNORECASE,
)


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


async def stream_csv_sample(
    client: httpx.AsyncClient,
    csv_url: str,
    max_rows: int | None = None,
    max_bytes: int | None = None,
) -> SampleStats:
    """Stream a bounded sample from the CSV endpoint into a temp file."""
    if max_rows is None:
        max_rows = DEFAULT_MAX_SAMPLE_ROWS
    if max_bytes is None:
        max_bytes = DEFAULT_MAX_SAMPLE_BYTES
    tmp = tempfile.NamedTemporaryFile(mode="wb", delete=False, suffix=".csv")
    bytes_written = 0
    newline_count = 0
    truncated_by_rows = False
    truncated_by_bytes = False

    try:
        async with client.stream("GET", csv_url) as response:
            response.raise_for_status()
            async for chunk in response.aiter_bytes():
                if not chunk:
                    continue

                remaining = max_bytes - bytes_written
                if remaining <= 0:
                    truncated_by_bytes = True
                    break

                if len(chunk) > remaining:
                    chunk = chunk[:remaining]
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

    return SampleStats(
        sample_path=Path(tmp.name),
        bytes_written=bytes_written,
        newline_count=newline_count,
        truncated_by_rows=truncated_by_rows,
        truncated_by_bytes=truncated_by_bytes,
    )


# ---------------------------------------------------------------------------
# Fallback parsing / feature inference
# ---------------------------------------------------------------------------

def _safe_float(value: Any) -> float | None:
    if value in (None, ""):
        return None
    try:
        number = float(str(value).strip())
        if math.isnan(number) or math.isinf(number):
            return None
        return number
    except Exception:
        return None


def _safe_datetime(value: Any) -> datetime | None:
    if value in (None, ""):
        return None
    text = str(value).strip()
    try:
        dt = parse_datetime(text)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt
    except Exception:
        return None


def _candidate_wkt_point(value: Any) -> tuple[float, float] | None:
    if not isinstance(value, str):
        return None
    match = WKT_POINT_RE.search(value)
    if not match:
        return None
    lon = _safe_float(match.group(1))
    lat = _safe_float(match.group(2))
    if lon is None or lat is None:
        return None
    return lon, lat


def infer_spatial_bbox(headers: list[str], rows: list[dict[str, str]]) -> list[float] | None:
    """Build [minLon, minLat, maxLon, maxLat] from raw sample fallback tracking."""
    lat_columns = [h for h in headers if LAT_NAME_RE.search(h)]
    lon_columns = [h for h in headers if LON_NAME_RE.search(h)]

    lat_values: list[float] = []
    lon_values: list[float] = []

    for row in rows:
        for lat_col in lat_columns:
            lat = _safe_float(row.get(lat_col))
            if lat is not None and -90.0 <= lat <= 90.0:
                lat_values.append(lat)
        for lon_col in lon_columns:
            lon = _safe_float(row.get(lon_col))
            if lon is not None and -180.0 <= lon <= 180.0:
                lon_values.append(lon)

        for value in row.values():
            point = _candidate_wkt_point(value)
            if point and -90.0 <= point[1] <= 90.0 and -180.0 <= point[0] <= 180.0:
                lon_values.append(point[0])
                lat_values.append(point[1])

    if not lat_values or not lon_values:
        return None

    return [min(lon_values), min(lat_values), max(lon_values), max(lat_values)]


def infer_temporal_range(headers: list[str], rows: list[dict[str, str]]) -> tuple[str | None, str | None]:
    candidate_columns = [h for h in headers if DATE_NAME_RE.search(h)]
    values: list[datetime] = []

    for row in rows:
        for col in candidate_columns:
            dt = _safe_datetime(row.get(col))
            if dt is not None:
                values.append(dt)

    if not values:
        return None, None

    return min(values).date().isoformat(), max(values).date().isoformat()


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


def _safe_bbox_from_profiler_or_sample(
    profiler_output: dict[str, Any],
    inferred_bbox: list[float] | None,
    fallback_bbox: list[float],
) -> list[float]:
    """Return an explicit WGS84 bounding box or fallback cleanly for State Plane numbers."""
    candidate = profiler_output.get("spatial_bbox") or profiler_output.get("bbox") or inferred_bbox
    if _valid_bbox(candidate):
        return [float(v) for v in candidate]

    # fallback to configured bbox if present, else use conservative default
    if _valid_bbox(fallback_bbox):
        return [float(v) for v in fallback_bbox]

    return [-180.0, -90.0, 180.0, 90.0]


# ---------------------------------------------------------------------------
# Unified catalog output
# ---------------------------------------------------------------------------

def _merge_profiler_output(
    profiler_output: dict[str, Any],
    sample_stats: SampleStats,
    spatial_bbox: list[float] | None,
    fallback_bbox: list[float],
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
    meta["spatial_bbox"] = _safe_bbox_from_profiler_or_sample(profiler_output, spatial_bbox, fallback_bbox)

    return meta


def _run_profiler(sample_path: Path) -> Any:
    """Load the CSV sample and run atlas-profiler on it (blocking)."""
    df = pd.read_csv(sample_path)
    return process_dataset(
        df,
        geo_classifier=True,
        geo_classifier_threshold=0.5,
        coverage=True,
        plots=False,
        include_sample=True,
    )


async def build_validation_record(
    dataset_id: str,
    base_url: str | None = None,
    max_sample_rows: int | None = None,
    max_sample_bytes: int | None = None,
    http_timeout_seconds: float | None = None,
    fallback_bbox: list[float] | None = None,
    spatial_label: str | None = None,
) -> dict[str, Any]:
    """Run the full workflow for a specific Socrata dataset and return a catalog-shaped JSON record.

    Configuration for portals and pipeline limits is read from `backend/config/config.json`.
    """
    portal_cfg, pipeline_settings = _load_active_portal_config()
    base_url = base_url or portal_cfg.get("base_url", "https://data.cityofnewyork.us")
    fallback_bbox = fallback_bbox or portal_cfg.get("fallback_bbox", [-180.0, -90.0, 180.0, 90.0])
    spatial_label = spatial_label if spatial_label is not None else portal_cfg.get("label", "")

    max_rows = int(max_sample_rows if max_sample_rows is not None else pipeline_settings.get("max_sample_rows", DEFAULT_MAX_SAMPLE_ROWS))
    max_bytes = int(max_sample_bytes if max_sample_bytes is not None else pipeline_settings.get("max_sample_bytes", DEFAULT_MAX_SAMPLE_BYTES))
    timeout_seconds = float(http_timeout_seconds if http_timeout_seconds is not None else pipeline_settings.get("http_timeout_seconds", DEFAULT_HTTP_TIMEOUT_SECONDS))
    http_timeout = httpx.Timeout(timeout_seconds, connect=15.0)

    errors: list[str] = []
    sample_csv_url = socrata_sample_csv_url(base_url, dataset_id, max_rows)

    # Both requests must succeed: without the metadata the record would have no
    # title or description, and without the sample there is nothing to profile.
    # Failures raise SourceUnavailableError so that the worker keeps the
    # dataset's previous record instead of overwriting it with a partial one.
    async with httpx.AsyncClient(timeout=http_timeout, follow_redirects=True) as client:
        socrata = await _with_http_retries(
            f"Metadata request for {dataset_id}",
            lambda: fetch_socrata_metadata(client, dataset_id, base_url),
        )
        sample_stats = await _with_http_retries(
            f"Sample download for {dataset_id}",
            lambda: stream_csv_sample(client, sample_csv_url, max_rows=max_rows, max_bytes=max_bytes),
        )

    # Load complete lines from file to check sample shapes safely
    headers: list[str] = []
    rows: list[dict[str, str]] = []
    try:
        with open(sample_stats.sample_path, mode="r", encoding="utf-8", errors="replace") as f:
            reader = csv.DictReader(f)
            headers = reader.fieldnames or []
            rows = list(reader)
    except Exception as exc:
        errors.append(f"fallback_csv_parse_error: {exc}")

    spatial_bbox = infer_spatial_bbox(headers, rows)
    temporal_start, temporal_end = infer_temporal_range(headers, rows)

    try:
        # CPU-heavy and synchronous: run it in a thread so it doesn't block the
        # event loop. In the ARQ worker several datasets are processed
        # concurrently, and a blocked loop makes the other jobs' HTTP and Redis
        # connections time out.
        profiler_output = await asyncio.to_thread(_run_profiler, sample_stats.sample_path)
        if not isinstance(profiler_output, dict):
            profiler_output = dict(profiler_output)
    except Exception as exc:
        LOGGER.exception("atlas-profiler execution failed")
        profiler_output = {
            "nb_rows": len(rows),
            "types": ["categorical"],
            "columns": [],
            "attribute_keywords": headers,
            "error": str(exc),
        }
        errors.append(f"profiler_error: {exc}")

    profiler_metadata = _merge_profiler_output(
        profiler_output,
        sample_stats,
        spatial_bbox,
        fallback_bbox,
    )

    # Build a compact CSV sample (header + up to 20 rows) for downstream
    # consumers such as AutoDDG. It is stored in the MinIO full record and
    # stripped from the search index by isolate_search_payload().
    sample_csv = ""
    if headers:
        import io

        buffer = io.StringIO()
        writer = csv.DictWriter(buffer, fieldnames=headers, extrasaction="ignore")
        writer.writeheader()
        for row in rows[:20]:
            writer.writerow(row)
        sample_csv = buffer.getvalue()

    record = {
        "id": socrata["id"],
        "title": socrata["title"],
        "description": socrata["description"],
        "source": socrata["source"],
        "download_url": socrata["download_url"],
        "sample": sample_csv,
        
        # Mirror types array layout flat on the root level as established in synthetic sample
        "types": profiler_metadata.get("types", []),
        
        "temporal_coverage": {
            "start": temporal_start,
            "end": temporal_end,
        },
        "spatial_coverage": {
            "label": spatial_label,
            "bbox": {
                "type": "envelope",
                "coordinates": [
                    [profiler_metadata["spatial_bbox"][0], profiler_metadata["spatial_bbox"][3]],
                    [profiler_metadata["spatial_bbox"][2], profiler_metadata["spatial_bbox"][1]],
                ]
            },
        },
        "profiler_metadata": profiler_metadata,
        "errors": errors,
    }

    return record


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