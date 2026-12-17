"""ARQ background worker for heavy Socrata ingestion jobs."""

from __future__ import annotations

import asyncio
import copy
import io
import json
import logging
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import pandas as pd
from arq import Retry
from arq.connections import RedisSettings

from crawlers.socrata.transformer import SourceUnavailableError, build_validation_record
from storage.minio_client import get_storage_client, upload_heavy_profile
from column_types import apply_latest_column_types
from storage.opensearch_client import AUCTUS_INDEX_NAME, EMBEDDING_MODEL_NAME, get_client
from dataset_size import apply_size_fields
from providers import add_dataset_links, get_provider
from run_pipeline_ingest import (
    apply_socrata_timestamp,
    isolate_search_payload,
    load_runtime_config,
    sync_portal_metadata,
)

try:
    from sentence_transformers import SentenceTransformer
except Exception:
    SentenceTransformer = None

# AutoDDG generates an LLM dataset description through the NYU Portkey gateway.
# Imports are optional so the worker still runs if the packages are absent.
try:
    from autoddg import AutoDDG
    from portkey_ai import Portkey
except Exception:
    AutoDDG = None
    Portkey = None

LOGGER = logging.getLogger(__name__)
# Version 2: title + AutoDDG description + category/tags + description
# (version 1: title + description).
EMBEDDING_TEXT_VERSION = 2
_embedding_model = None

# Job-level retries when a portal can't provide a dataset's metadata or sample
# (after the transformer's own quick retries): try up to SOURCE_RETRY_TRIES
# times in total, waiting SOURCE_RETRY_DELAY_SECONDS x try number in between.
SOURCE_RETRY_TRIES = 3
SOURCE_RETRY_DELAY_SECONDS = 60
_autoddg = None

# Portkey gateway defaults (overridable via environment).
PORTKEY_BASE_URL = os.getenv("PORTKEY_BASE_URL", "https://ai-gateway.apps.cloud.rt.nyu.edu/v1/")
AUTODDG_MODEL = os.getenv("AUTODDG_MODEL", "@vertexai/gemini-2.5-flash")


def get_embedding_model():
    """Load the sentence transformer model lazily on first use."""
    global _embedding_model
    if _embedding_model is None:
        if SentenceTransformer is None:
            LOGGER.warning("sentence-transformers not installed; embeddings will be skipped")
            return None
        LOGGER.info("Loading embedding model %r...", EMBEDDING_MODEL_NAME)
        _embedding_model = SentenceTransformer(EMBEDDING_MODEL_NAME)
    return _embedding_model


def embedding_text(document: dict[str, Any]) -> str:
    """The text a dataset's search vector is made from.

    In order: the title; the AutoDDG description (the search-focused one, or
    the readable one if that's missing); the portal's category and tags; the
    original description. The model reads only about the first 256 word
    pieces, so what comes first counts most and the rest is cut off. The
    search-focused description is usually 1,000+ word pieces, so when it's
    present the vector comes from the title and its beginning only; measured on
    the catalog, that still ranked the right dataset first more often (16/16
    queries) than the readable description (13/16) or no AutoDDG text (13/16).
    Column names are left out: they dilute the meaning (e.g. "restaurant
    hygiene" -> food inspections dropped from 0.53 to 0.39 cosine); keyword
    search covers them.
    """
    autoddg = document.get("autoddg_search_description") or document.get("autoddg_description")
    topics = [document.get("category")] + list(document.get("tags") or [])
    parts = [
        str(document.get("title") or "").strip(),
        str(autoddg or "").strip(),
        ", ".join(str(t).strip() for t in topics if t and str(t).strip()),
        str(document.get("description") or "").strip(),
    ]
    return "\n\n".join(p for p in parts if p)


def attach_embedding(document: dict[str, Any], model: Any | None = None) -> dict[str, Any]:
    """Generate and attach a k-NN embedding vector to the document."""
    model = model or get_embedding_model()
    if model is None:
        return document

    try:
        embedding_array = model.encode(
            [embedding_text(document)], convert_to_numpy=True, normalize_embeddings=True
        )[0]
        try:
            vec_list = embedding_array.tolist()
        except Exception:
            vec_list = [float(x) for x in embedding_array]

        document["dataset_vector"] = vec_list
        document["embedding_metadata"] = {
            "model_name": EMBEDDING_MODEL_NAME,
            "version": EMBEDDING_TEXT_VERSION,
        }
    except Exception as exc:
        LOGGER.warning("Failed to generate embedding for document %s: %s", document.get("id"), exc)

    return document


def get_autoddg():
    """Lazily build an AutoDDG instance backed by the Portkey gateway.

    Returns None (and logs a warning) if the packages are missing or no
    PORTKEY_API_KEY is configured, so ingestion can continue without it.
    """
    global _autoddg
    if _autoddg is None:
        if AutoDDG is None or Portkey is None:
            LOGGER.warning("autoddg/portkey not installed; AutoDDG description will be skipped")
            return None
        api_key = os.getenv("PORTKEY_API_KEY")
        if not api_key:
            LOGGER.warning("PORTKEY_API_KEY not set; AutoDDG description will be skipped")
            return None
        client = Portkey(base_url=PORTKEY_BASE_URL, api_key=api_key)
        _autoddg = AutoDDG(client=client, model_name=AUTODDG_MODEL, description_words=100)
        LOGGER.info("AutoDDG initialized (model=%s)", AUTODDG_MODEL)
    return _autoddg


# --- Adaptive profile-trimming thresholds (see "docs/profiler-metadata.md") ---
# Wide tables blow up the AutoDDG prompt and dilute it with per-column noise, so the
# wider the table the less we keep per column. These are deterministic, no LLM.
WIDE_TABLE_COLUMN_THRESHOLD = 40   # at/above this, drop numeric stats per column
MAX_COLUMNS_IN_PROFILE = 80        # cap how many columns we emit at all

# Meaning-bearing fields kept for every column regardless of table width.
_COLUMN_CORE_FIELDS = ("name", "structural_type", "semantic_types")
# Numeric stats kept only for narrow tables (where prompt budget allows detail).
_COLUMN_STAT_FIELDS = ("num_distinct_values", "mean", "std", "min", "max")


# In sample mode (the default; see profile_mode) the profile comes from the
# dataset's first rows, so its values can be unrepresentative (e.g. all from one
# year). A full profile (profile_mode "full") covers every row and gets no note.
_SAMPLE_NOTE = (
    "Column types, statistics and example values come from a small sample of its rows: "
    "do not present their ranges, such as years or dates, as the coverage of the whole dataset."
)


def build_profile_text(record: dict[str, Any]) -> str:
    """Render a trimmed, content-focused profile as a JSON string for AutoDDG.

    AutoDDG injects this string into its prompt (use_profile=True). We keep only
    fields that describe *what the dataset contains* — size, column schema, and
    geographic coverage — and drop operational/rendering fields (telemetry,
    profiling times, raw geohash grids, redundant keyword splits). This is the
    profile-aware usage emphasized in the AutoDDG paper. Returns "" if there is
    nothing useful to report. The selection is deterministic (no LLM).

    The per-column detail is *adaptive* to table width: narrow tables keep full
    numeric stats, wide tables keep only the core meaning-bearing fields and cap
    the number of columns, so the prompt stays focused on wide datasets. The
    keep/drop rules and thresholds are documented in
    "docs/profiler-metadata.md".
    """
    pm = record.get("profiler_metadata")
    if not isinstance(pm, dict):
        return ""

    profile: dict[str, Any] = {}
    # pm["nb_rows"] is the number of rows we sampled, not the dataset's size: given
    # to the LLM as nb_rows, it ends up in the description ("contains 500 rows").
    # Use the dataset's own row count (see dataset_size.py) and say so when the
    # rest of the profile comes from a sample.
    row_count = record.get("row_count")
    if row_count is not None:
        profile["nb_rows"] = row_count
    if row_count is None:
        profile["note"] = (
            "The dataset's total number of rows is unknown. Do not state a number of rows. "
            + _SAMPLE_NOTE
        )
    elif record.get("profile_mode") != "full" and pm.get("nb_rows") is not None and pm["nb_rows"] < row_count:
        profile["note"] = (
            "nb_rows is the size of the whole dataset. " + _SAMPLE_NOTE
        )
    for key in ("nb_columns", "types"):
        if pm.get(key) is not None:
            profile[key] = pm[key]

    columns = [col for col in (pm.get("columns") or []) if isinstance(col, dict)]
    # Decide per-column detail by table width: wide tables -> core fields only.
    n_columns = pm.get("nb_columns") or len(columns)
    is_wide = isinstance(n_columns, int) and n_columns >= WIDE_TABLE_COLUMN_THRESHOLD
    kept_fields = _COLUMN_CORE_FIELDS if is_wide else _COLUMN_CORE_FIELDS + _COLUMN_STAT_FIELDS

    trimmed_columns: list[dict[str, Any]] = []
    for col in columns[:MAX_COLUMNS_IN_PROFILE]:
        entry = {
            key: col[key] for key in kept_fields if col.get(key) not in (None, [], "")
        }
        if entry:
            trimmed_columns.append(entry)

    if trimmed_columns:
        profile["columns"] = trimmed_columns
        if len(columns) > MAX_COLUMNS_IN_PROFILE:
            # Tell the LLM the schema was truncated so it doesn't over-claim coverage.
            profile["columns_truncated"] = {
                "shown": len(trimmed_columns),
                "total": len(columns),
            }
    elif pm.get("attribute_keywords"):
        # Fallback when profiling produced no columns (edge cases): names only.
        profile["column_names"] = pm["attribute_keywords"]

    # Geographic coverage: clean label + bbox only (drop the raw geohash grids).
    spatial = record.get("spatial_coverage")
    if isinstance(spatial, dict) and (spatial.get("label") or spatial.get("bbox")):
        profile["spatial_coverage"] = {
            k: spatial[k] for k in ("label", "bbox") if spatial.get(k)
        }

    return json.dumps(profile, ensure_ascii=False) if profile else ""


def attach_autoddg_description(record: dict[str, Any]) -> dict[str, Any]:
    """Generate AutoDDG descriptions from the CSV sample and store them on the record.

    Runs before the MinIO upload so the text is persisted in the full profile and
    flows downstream into the trimmed search document as well. To maximise quality
    (AutoDDG paper §2.1-2.2) we ground the description in four context sources:
    the structural profile (atlas-profiler metadata), a semantic profile (per-column
    meaning), and a topic; we then produce two descriptions — a User-Focused
    Description (UFD, readable) and a Search-Focused Description (SFD, keyword-rich
    for retrieval). Stored as:
      - ``autoddg_description``        -> UFD
      - ``autoddg_search_description`` -> SFD
      - ``autoddg_topic`` / ``autoddg_semantic_profile`` -> intermediate context

    Every sub-step is best-effort and independently guarded: any failure degrades
    gracefully (e.g. no semantic profile -> UFD from the structural profile only),
    and ingestion always proceeds.
    """
    autoddg = get_autoddg()
    if autoddg is None:
        return record

    sample = record.get("sample")
    if not sample:
        LOGGER.warning("No CSV sample for dataset %s; skipping AutoDDG", record.get("id"))
        return record

    dataset_id = record.get("id")
    profile_text = build_profile_text(record)

    # Semantic profile: per-column meaning inferred by the LLM. Needs a DataFrame,
    # so parse the CSV sample. group-prompting = one API call for all columns.
    # Cap the column count like build_profile_text does, so very wide tables don't
    # blow the prompt budget the structural trim just saved.
    semantic_profile: str | None = None
    try:
        dataframe = pd.read_csv(io.StringIO(sample))
        if dataframe.shape[1] > MAX_COLUMNS_IN_PROFILE:
            dataframe = dataframe.iloc[:, :MAX_COLUMNS_IN_PROFILE]
        # pandas >= 2 astype(str) keeps missing values as float NaN, which crashes
        # AutoDDG's SemanticProfiler (beartype expects list[str] sample values).
        # Any dataset with a missing value in the 5 sampled rows would silently
        # lose its whole semantic profile, so blank the NaNs out first.
        dataframe = dataframe.fillna("")
        semantic_profile = autoddg.analyze_semantics(
            dataframe, use_group_prompting=True, group_size=0
        )
        record["autoddg_semantic_profile"] = semantic_profile
    except Exception as exc:
        LOGGER.warning("AutoDDG semantic profile failed for %s: %s", dataset_id, exc)

    # Topic: a 2-3 word subject; also the anchor the SFD expands around.
    # Deliberately built from title + sample only, NOT the original portal
    # description: the topic feeds UFD and SFD, and consuming the original
    # description would leak the "original" evaluation arm into both (and treat
    # datasets without one asymmetrically).
    data_topic: str | None = None
    try:
        data_topic = autoddg.generate_topic(
            record.get("title", "") or "",
            None,
            sample,
        )
        record["autoddg_topic"] = data_topic
    except Exception as exc:
        LOGGER.warning("AutoDDG topic failed for %s: %s", dataset_id, exc)

    # UFD: readable description grounded in all the context gathered above.
    description: str | None = None
    try:
        _prompt, description = autoddg.describe_dataset(
            dataset_sample=sample,
            dataset_profile=profile_text or None,
            use_profile=bool(profile_text),
            semantic_profile=semantic_profile,
            use_semantic_profile=bool(semantic_profile),
            data_topic=data_topic,
            use_topic=bool(data_topic),
        )
        record["autoddg_description"] = description
        LOGGER.info(
            "AutoDDG UFD generated for %s (%d chars, profile=%s, semantic=%s, topic=%s)",
            dataset_id,
            len(description),
            bool(profile_text),
            bool(semantic_profile),
            bool(data_topic),
        )
    except Exception as exc:
        LOGGER.warning("AutoDDG description failed for %s: %s", dataset_id, exc)

    # SFD: expand the UFD into a search-optimised variant. Requires the UFD + topic.
    if description and data_topic:
        try:
            _p, search_description = autoddg.expand_description_for_search(
                description, data_topic
            )
            record["autoddg_search_description"] = search_description
            LOGGER.info(
                "AutoDDG SFD generated for %s (%d chars)",
                dataset_id,
                len(search_description),
            )
        except Exception as exc:
            LOGGER.warning("AutoDDG SFD failed for %s: %s", dataset_id, exc)
    elif description:
        LOGGER.info("AutoDDG SFD skipped for %s (no topic available)", dataset_id)

    return record


async def startup(ctx: dict[str, Any]) -> None:
    """Initialize long-lived worker resources."""
    ctx["os_client"] = get_client()
    ctx["storage_client"] = get_storage_client()
    ctx["embedding_model"] = get_embedding_model()
    ctx["autoddg"] = get_autoddg()


def apply_indexing_times(record: dict[str, Any], os_client: Any, dataset_id: str) -> None:
    """Set when Auctus indexed the dataset: now for `indexed_at`, and the
    existing document's `first_indexed_at` (or now, for a new dataset)."""
    now = datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")
    first_indexed_at = None
    try:
        existing = os_client.get(
            index=AUCTUS_INDEX_NAME,
            id=dataset_id,
            _source_includes="first_indexed_at,indexed_at",
        ).get("_source") or {}
        first_indexed_at = existing.get("first_indexed_at") or existing.get("indexed_at")
    except Exception:
        pass  # not indexed yet (404) or lookup failed: treat as new
    record["indexed_at"] = now
    record["first_indexed_at"] = first_indexed_at or now


async def process_dataset_task(ctx: dict[str, Any], dataset_meta: dict[str, Any]) -> str:
    """Run the heavy ingestion workflow for one Socrata dataset."""
    dataset_id = dataset_meta.get("dataset_id") or dataset_meta.get("id")
    if not dataset_id:
        raise ValueError("dataset_meta missing required dataset_id")

    # The ingest puts everything below in dataset_meta. The fallbacks are for
    # jobs enqueued by hand with only a dataset ID (and a domain or base_url).
    runtime_cfg = load_runtime_config()
    pipeline_settings = runtime_cfg.get("pipeline_settings") or {}
    provider_type = str(dataset_meta.get("provider") or "socrata").strip().lower()
    provider_cfg = (runtime_cfg.get("providers") or {}).get(provider_type) or {}
    base_url = dataset_meta.get("base_url")
    domain_url = str(
        dataset_meta.get("domain")
        or (base_url or "").replace("https://", "").replace("http://", "").strip("/")
    )
    if not domain_url:
        raise ValueError(f"dataset_meta for {dataset_id} needs a domain or base_url")
    base_url = base_url or provider_cfg.get("base_url") or f"https://{domain_url}"
    spatial_label = dataset_meta.get("spatial_label")
    if spatial_label is None:
        spatial_label = provider_cfg.get("label", domain_url)
    max_sample_rows = int(dataset_meta.get("max_sample_rows") or pipeline_settings.get("max_sample_rows", 500))
    max_sample_bytes = int(dataset_meta.get("max_sample_bytes") or pipeline_settings.get("max_sample_bytes", 2_100_000))
    http_timeout_seconds = float(dataset_meta.get("http_timeout_seconds") or pipeline_settings.get("http_timeout_seconds", 30.0))
    socrata_updated_at = dataset_meta.get("socrata_updated_at")
    # "full": download and profile every row; anything else: the sample. Set by
    # the ingest (--full-dataset / profile_full_dataset), sample by default.
    full_dataset = dataset_meta.get("profile_mode") == "full"

    os_client = ctx.get("os_client") or get_client()
    storage_client = ctx.get("storage_client") or get_storage_client()
    embedding_model = ctx.get("embedding_model")
    if embedding_model is None:
        embedding_model = get_embedding_model()
        ctx["embedding_model"] = embedding_model

    try:
        # If the portal can't provide the metadata or sample, store NOTHING: an
        # existing dataset keeps its last good record (and its old source
        # timestamp, so the next ingest sees it as stale and retries it), and a
        # new dataset is simply not indexed yet. Temporary errors are retried
        # here, later, before giving up.
        try:
            full_metadata_record = await build_validation_record(
                dataset_id,
                base_url=base_url,
                max_sample_rows=max_sample_rows,
                max_sample_bytes=max_sample_bytes,
                http_timeout_seconds=http_timeout_seconds,
                spatial_label=spatial_label,
                full_dataset=full_dataset,
                max_full_bytes=dataset_meta.get("max_full_bytes"),
            )
        except SourceUnavailableError as exc:
            job_try = int(ctx.get("job_try") or 1)
            if exc.transient and job_try < SOURCE_RETRY_TRIES:
                delay = SOURCE_RETRY_DELAY_SECONDS * job_try
                LOGGER.warning(
                    "Source unavailable for dataset %s (try %d/%d), retrying in %ds; existing record left unchanged: %s",
                    dataset_id, job_try, SOURCE_RETRY_TRIES, delay, exc,
                )
                raise Retry(defer=delay) from exc
            LOGGER.error(
                "Giving up on dataset %s for this ingest (try %d/%d); existing record left unchanged: %s",
                dataset_id, job_try, SOURCE_RETRY_TRIES, exc,
            )
            raise
        routing_key = full_metadata_record.get("id") or dataset_id
        apply_socrata_timestamp(full_metadata_record, socrata_updated_at)

        # Where the dataset comes from, stored in the full profile (MinIO) and,
        # through isolate_search_payload, in the search document.
        full_metadata_record["domain"] = domain_url
        full_metadata_record["provider"] = provider_type
        add_dataset_links(full_metadata_record)

        # Rows, columns and estimated size. Best-effort: if the portal can't
        # give the row count, the size is left out rather than the dataset.
        row_count = None
        provider = get_provider(provider_type)
        if provider is not None:
            try:
                row_count = await provider.row_count(domain_url, routing_key, http_timeout_seconds)
            except Exception as exc:
                LOGGER.warning("Row count unavailable for dataset %s: %s", routing_key, exc)
        apply_size_fields(full_metadata_record, row_count)

        # AutoDDG: generate the LLM description BEFORE persisting/indexing so it
        # is stored in MinIO and propagates into the trimmed search document.
        # Run in a thread: this makes several sequential blocking LLM calls, which
        # would otherwise stall every other task on the worker's event loop.
        full_metadata_record = await asyncio.to_thread(
            attach_autoddg_description, full_metadata_record
        )

        apply_indexing_times(full_metadata_record, os_client, routing_key)

        LOGGER.info("Uploading full profile to MinIO for dataset %s", routing_key)
        upload_heavy_profile(storage_client, routing_key, full_metadata_record)

        search_payload = isolate_search_payload(full_metadata_record)
        search_payload = attach_embedding(search_payload, model=embedding_model)
        apply_socrata_timestamp(search_payload, socrata_updated_at)
        # The semantic types of the latest StraTyper run (see column_types.py), so
        # a dataset indexed again keeps them. Best effort.
        apply_latest_column_types(search_payload, storage_client)

        LOGGER.info("Indexing trimmed search document into OpenSearch for dataset %s", routing_key)
        os_client.index(
            index=AUCTUS_INDEX_NAME,
            id=routing_key,
            body=search_payload,
            refresh=True,
        )

        try:
            await sync_portal_metadata(domain_url=domain_url, provider_type=provider_type)
        except Exception as exc:
            LOGGER.warning("Portal metadata sync failed for domain %s: %s", domain_url, exc)
    except (Retry, SourceUnavailableError):
        raise  # already logged above
    except Exception as exc:
        LOGGER.exception("Dataset ingest failed for %s: %s", dataset_id, exc)
        raise

    return dataset_id


class WorkerSettings:
    """ARQ worker configuration."""

    functions = [process_dataset_task]
    # Defaults to the Compose/Kubernetes service name "redis"; override via env.
    redis_settings = RedisSettings(
        host=os.getenv("REDIS_HOST", "redis"),
        port=int(os.getenv("REDIS_PORT", "6379")),
    )
    on_startup = startup
    # Datasets processed concurrently per worker (arq default: 10). Each job
    # downloads a sample, profiles it and calls the LLM; 10 at once overloads a
    # small CPU allocation and causes HTTP/Redis connect timeouts. Scale out by
    # running more worker replicas instead of raising this.
    max_jobs = int(os.getenv("ARQ_MAX_JOBS", "4"))
    # Seconds one dataset may take (arq default: 300). Profiling the full
    # dataset (--full-dataset) downloads whole files: tens of millions of rows
    # are several GB, at a few MB/s, before profiling even starts.
    job_timeout = int(os.getenv("ARQ_JOB_TIMEOUT", "21600"))
