"""Semantic types of columns, from StraTyper runs.

StraTyper (https://pypi.org/project/stratyper/) looks at a whole collection of
datasets at once: it groups similar columns across datasets, names a type for
each group (e.g. "Borough", "BBL"), then labels the other columns with those
types. So it runs as a batch over the catalog, not per dataset in the ingest.

A run's result is stored in MinIO (``COLUMN_TYPES_BUCKET_NAME``), as
``runs/<run_id>.json``, and ``latest.json`` holds the run in use::

    {
      "run_id": "20261217T210000Z",
      "created_at": "2026-12-17T21:00:00Z",
      "description": "...",          # how it was made (datasets, model, ...)
      "types": ["BBL", "Borough", ...],
      "datasets": {"<dataset id>": {"<column name>": ["Borough"], ...}, ...}
    }

In the search index (see ``STRATYPER_FIELD_MAPPINGS`` in
storage/opensearch_client.py):

- ``profiler_metadata.columns[].stratyper_types``: the types of each column;
- ``stratyper_types``: every type of the dataset's columns, for filtering and
  facets;
- ``stratyper_run``: the run they come from.

Each run replaces the previous one entirely: StraTyper names the types anew on
each run, so types of two runs must not be mixed. ``apply_column_types.py``
applies a run to the whole index; the worker adds the latest run's types to
each dataset it indexes (``apply_latest_column_types``), so a dataset indexed
again keeps its types.
"""

from __future__ import annotations

import io
import json
import logging
import os
import threading
import time
from datetime import datetime, timezone
from typing import Any

from storage.minio_client import ensure_bucket_exists
from type_corrections import PATCH, Drift, correct

LOGGER = logging.getLogger(__name__)

COLUMN_TYPES_BUCKET_NAME = os.getenv("COLUMN_TYPES_BUCKET_NAME", "auctus-column-types")
LATEST_OBJECT = "latest.json"
# How long the worker uses the latest run before checking whether it changed.
LATEST_CHECK_SECONDS = 300

TYPES_FIELD = "stratyper_types"
RUN_FIELD = "stratyper_run"


def new_run(annotations: dict[str, dict[str, list[str]]], description: str = "") -> dict[str, Any]:
    """A run from StraTyper's annotations ({"<file>.csv": {"<column>": [types]}},
    as returned by ``Stratyper.run()``, with one CSV file per dataset named
    ``<dataset id>.csv``)."""
    now = datetime.now(timezone.utc).replace(microsecond=0)
    datasets: dict[str, dict[str, list[str]]] = {}
    for filename, columns in annotations.items():
        dataset_id = filename[:-4] if filename.lower().endswith(".csv") else filename
        cleaned = {
            str(column): sorted({str(t).strip() for t in types if str(t).strip()})
            for column, types in (columns or {}).items()
            if isinstance(types, (list, tuple, set))
        }
        cleaned = {column: types for column, types in cleaned.items() if types}
        if cleaned:
            datasets[dataset_id] = cleaned
    return {
        "run_id": now.strftime("%Y%m%dT%H%M%SZ"),
        "created_at": now.isoformat().replace("+00:00", "Z"),
        "description": description,
        "types": sorted({t for columns in datasets.values() for types in columns.values() for t in types}),
        "datasets": datasets,
    }


def save_run(storage_client: Any, run: dict[str, Any], make_latest: bool = True) -> str:
    """Store a run in MinIO (and make it the one in use). Returns its object name."""
    ensure_bucket_exists(storage_client, COLUMN_TYPES_BUCKET_NAME)
    payload = json.dumps(run, ensure_ascii=False).encode("utf-8")
    objects = [f"runs/{run['run_id']}.json"] + ([LATEST_OBJECT] if make_latest else [])
    for name in objects:
        storage_client.put_object(
            COLUMN_TYPES_BUCKET_NAME, name, io.BytesIO(payload), len(payload), content_type="application/json"
        )
    return objects[0]


def load_run(storage_client: Any, run_id: str | None = None) -> dict[str, Any] | None:
    """A stored run, or the one in use (``run_id`` None); None if there is none."""
    name = f"runs/{run_id}.json" if run_id else LATEST_OBJECT
    try:
        response = storage_client.get_object(COLUMN_TYPES_BUCKET_NAME, name)
    except Exception as exc:
        if getattr(exc, "code", None) in {"NoSuchKey", "NoSuchBucket", "NoSuchObject"}:
            return None
        raise
    try:
        return json.loads(response.read())
    finally:
        response.close()
        response.release_conn()


def apply_column_types(document: dict[str, Any], run: dict[str, Any] | None) -> bool:
    """Set the types of ``run`` on a search document (or remove them, when the run
    has none for it or ``run`` is None). Columns are matched by name. Returns
    whether the document changed."""
    dataset_id = str(document.get("id") or "")
    column_types = ((run or {}).get("datasets") or {}).get(dataset_id) or {}
    profiler_metadata = document.get("profiler_metadata")
    columns = profiler_metadata.get("columns") if isinstance(profiler_metadata, dict) else None

    if (os.getenv("AUCTUS_TYPE_CORRECTIONS") == "1" and run
            and run.get("run_id") == PATCH["run_id"] and dataset_id in PATCH["datasets"]):
        # Validate both the run and any existing assignments before rewriting.
        same_run = document.get(RUN_FIELD) == run["run_id"]
        resolved = [{"name": c.get("name"), TYPES_FIELD: column_types.get(c.get("name"), [])}
                    for c in (columns or []) if isinstance(c, dict)]
        try:
            correct({"id": dataset_id, RUN_FIELD: run["run_id"], "profiler_metadata": {"columns": resolved}})
            if same_run:
                current = [dict(c) for c in (columns or []) if isinstance(c, dict)]
                correct({**document, "profiler_metadata": {"columns": current}})
        except Drift as exc:
            LOGGER.warning("Skipping corrections for %s: %s", dataset_id, exc)
            if same_run:
                return False
        else:
            column_types = {c["name"]: c[TYPES_FIELD] for c in resolved}

    changed = False
    all_types: set[str] = set()
    for column in columns if isinstance(columns, list) else []:
        if not isinstance(column, dict):
            continue
        types = column_types.get(str(column.get("name")))
        if types:
            all_types.update(types)
            if column.get(TYPES_FIELD) != types:
                column[TYPES_FIELD] = list(types)
                changed = True
        elif TYPES_FIELD in column:
            del column[TYPES_FIELD]
            changed = True

    if all_types:
        dataset_types = sorted(all_types)
        if document.get(TYPES_FIELD) != dataset_types or document.get(RUN_FIELD) != run.get("run_id"):
            document[TYPES_FIELD] = dataset_types
            document[RUN_FIELD] = run.get("run_id")
            changed = True
    else:
        for field in (TYPES_FIELD, RUN_FIELD):
            if field in document:
                del document[field]
                changed = True
    return changed


class _LatestRun:
    """The run in use, re-read from MinIO when it changed (checked at most every
    LATEST_CHECK_SECONDS), so the worker doesn't download it for every dataset."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._run: dict[str, Any] | None = None
        self._etag: str | None = None
        self._checked = 0.0

    def get(self, storage_client: Any) -> dict[str, Any] | None:
        with self._lock:
            if time.monotonic() - self._checked < LATEST_CHECK_SECONDS:
                return self._run
            self._checked = time.monotonic()
            try:
                etag = storage_client.stat_object(COLUMN_TYPES_BUCKET_NAME, LATEST_OBJECT).etag
            except Exception as exc:
                if getattr(exc, "code", None) in {"NoSuchKey", "NoSuchBucket", "NoSuchObject"}:
                    self._run, self._etag = None, None
                    return None
                raise
            if etag != self._etag:
                self._run = load_run(storage_client)
                self._etag = etag
            return self._run


_latest = _LatestRun()


def apply_latest_column_types(document: dict[str, Any], storage_client: Any) -> None:
    """Set the types of the run in use on a search document. Best effort: without
    a run, or if it can't be read, the document is indexed without types."""
    try:
        run = _latest.get(storage_client)
    except Exception as exc:
        LOGGER.warning("Column types unavailable for dataset %s: %s", document.get("id"), exc)
        return
    if run is not None:
        apply_column_types(document, run)
