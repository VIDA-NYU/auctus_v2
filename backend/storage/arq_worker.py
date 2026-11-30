"""ARQ background worker for heavy dataset ingestion jobs (Socrata, InvenioRDM)."""

from __future__ import annotations

import asyncio
import copy
import io
import json
import logging
import os
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import pandas as pd
from arq.connections import RedisSettings

from crawlers.invenio.formats import DATABASE_EXTENSIONS
from crawlers.invenio.transformer import (TooLarge, Unprofilable, build_archive_records, build_database_records, build_group_records,
                                          build_invenio_record, build_workbook_records, is_workbook_job,
                                          too_large_database_record)
from crawlers.socrata.transformer import build_validation_record
from storage.minio_client import PROFILE_BUCKET_NAME, get_heavy_profile_object, get_storage_client, upload_heavy_profile
from storage.opensearch_client import AUCTUS_INDEX_NAME, get_client
from storage.semantic_types import apply_semantic_types, attach_semantic_types
from run_pipeline_ingest import apply_socrata_timestamp, apply_source_timestamp, isolate_search_payload, load_runtime_config, sync_portal_metadata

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
_embedding_model = None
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
        LOGGER.info("Loading embedding model 'all-MiniLM-L6-v2'...")
        _embedding_model = SentenceTransformer("all-MiniLM-L6-v2")
    return _embedding_model


MAX_EMBEDDED_COLUMNS = 60  # beyond this, column names dilute the embedding


def embedding_text(document: dict[str, Any]) -> str:
    """Text the dataset vector is built from: title, original description, subjects
    and column names, i.e. the repository metadata plus the profiler's output.

    Many repository records have no description (CaltechDATA often leaves it empty);
    subjects and column names keep their vectors from being little more than a
    filename. Generated (AutoDDG) text is deliberately not used.
    """
    source_record = document.get("source_record") or {}
    profile = document.get("profiler_metadata") or {}
    columns = [str(c.get("name")) for c in profile.get("columns") or [] if isinstance(c, dict) and c.get("name")]
    parts = [
        document.get("title", "") or "",
        document.get("description", "") or "",
        ", ".join(source_record.get("subjects") or []),
        ", ".join(columns[:MAX_EMBEDDED_COLUMNS]),
    ]
    return "\n\n".join(part for part in parts if part)


def attach_embedding(document: dict[str, Any], model: Any | None = None) -> dict[str, Any]:
    """Generate and attach a k-NN embedding vector to the document."""
    model = model or get_embedding_model()
    if model is None:
        return document

    try:
        text = embedding_text(document)

        embedding_array = model.encode([text], convert_to_numpy=True)[0]
        try:
            vec_list = embedding_array.tolist()
        except Exception:
            vec_list = [float(x) for x in embedding_array]

        document["dataset_vector"] = vec_list
        document["embedding_metadata"] = {
            "model_name": "all-MiniLM-L6-v2",
            "version": 1,
        }
    except Exception as exc:
        LOGGER.warning("Failed to generate embedding for document %s: %s", document.get("id"), exc)

    return document


_llm_client = None


def get_llm_client():
    """The Portkey client for the semantic typer (SEMANTIC_TYPES_ENABLED=0 turns it off)."""
    global _llm_client
    if _llm_client is None and Portkey is not None and os.getenv("SEMANTIC_TYPES_ENABLED", "1") != "0" \
            and os.getenv("PORTKEY_API_KEY"):
        _llm_client = Portkey(base_url=PORTKEY_BASE_URL, api_key=os.environ["PORTKEY_API_KEY"])
    return _llm_client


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
        if os.getenv("AUTODDG_ENABLED", "1") == "0":
            LOGGER.info("AUTODDG_ENABLED=0; AutoDDG description will be skipped")
            return None
        api_key = os.getenv("PORTKEY_API_KEY")
        if not api_key:
            LOGGER.warning("PORTKEY_API_KEY not set; AutoDDG description will be skipped")
            return None
        client = Portkey(base_url=PORTKEY_BASE_URL, api_key=api_key)
        _autoddg = AutoDDG(client=client, model_name=AUTODDG_MODEL, description_words=100)
        LOGGER.info("AutoDDG initialized (model=%s)", AUTODDG_MODEL)
    return _autoddg


# --- Adaptive profile-trimming thresholds (see "docs/Profiler_metadata — Field Reference.md") ---
# Wide tables blow up the AutoDDG prompt and dilute it with per-column noise, so the
# wider the table the less we keep per column. These are deterministic, no LLM.
WIDE_TABLE_COLUMN_THRESHOLD = 40   # at/above this, drop mean / stddev per column (ranges stay)
# Every column is sent. Wide tables used to stop at 80 columns: on the 38 UltraViolet
# tables with 40+ columns that hid half the columns, and a 230-column survey's description
# never mentioned its subject (child sexual abuse prevention), whose items start after
# column 80. With every column: curator facts +12 points per record (8 of 10 up, none
# down), unsupported claims 9.8% -> 8.2%, same latency, ~1k more input tokens per table.
# Columns whose names differ only by numbers (csa1_v2 ... csa14_v3) are sent as one group.

# Meaning-bearing fields kept for every column regardless of table width. min / max /
# distinct values stay even for wide tables: without them AutoDDG reads ranges off the
# few sample rows ("2001-2020 as shown in the sample" for data running to 2021).
_COLUMN_CORE_FIELDS = ("name", "structural_type", "semantic_types", "num_distinct_values", "min", "max")
# Extra stats kept only for narrow tables (where prompt budget allows detail). The profile
# key is `stddev`; this read `std`, so AutoDDG never got the standard deviation.
_COLUMN_STAT_FIELDS = ("mean", "stddev")


def _group_numbered_columns(entries: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Columns whose names differ only by numbers (and share a type) as one entry, in place of the first.

    csa1_v2 ... csa14_v3 become {"columns": [...], "count": 44, "min": ..., "max": ...}: the range
    over the group, and the smallest and largest distinct count.
    """
    def key(entry: dict[str, Any]) -> tuple[str, Any]:
        return re.sub(r"\d+", "#", str(entry.get("name", "")).lower()), entry.get("structural_type")

    members: dict[tuple[str, Any], list[dict[str, Any]]] = {}
    for entry in entries:
        members.setdefault(key(entry), []).append(entry)
    out, done = [], set()
    for entry in entries:
        k = key(entry)
        group = members[k]
        if len(group) < 2:
            out.append(entry)
            continue
        if k in done:
            continue
        done.add(k)
        merged: dict[str, Any] = {"columns": [e["name"] for e in group], "count": len(group)}
        if entry.get("structural_type"):
            merged["structural_type"] = entry["structural_type"]
        semantic = list(dict.fromkeys(t for e in group for t in e.get("semantic_types") or []))
        if semantic:
            merged["semantic_types"] = semantic
        lows = [e["min"] for e in group if isinstance(e.get("min"), (int, float))]
        highs = [e["max"] for e in group if isinstance(e.get("max"), (int, float))]
        if lows and highs:
            merged["min"], merged["max"] = min(lows), max(highs)
        distinct = [e["num_distinct_values"] for e in group if isinstance(e.get("num_distinct_values"), (int, float))]
        if distinct:
            merged["num_distinct_values"] = [min(distinct), max(distinct)] if min(distinct) != max(distinct) else distinct[0]
        out.append(merged)
    return out


def build_profile_text(record: dict[str, Any]) -> str:
    """Render a trimmed, content-focused profile as a JSON string for AutoDDG.

    AutoDDG injects this string into its prompt (use_profile=True). We keep only
    fields that describe *what the dataset contains* — size, column schema, and
    geographic coverage — and drop operational/rendering fields (telemetry,
    profiling times, raw geohash grids, redundant keyword splits). This is the
    profile-aware usage emphasized in the AutoDDG paper. Returns "" if there is
    nothing useful to report. The selection is deterministic (no LLM).

    Every column is described. The per-column detail is *adaptive* to table width:
    narrow tables keep full numeric stats; wide tables keep the core meaning-bearing
    fields (ranges included) and send columns whose names differ only by numbers as one
    group, so a survey's 44 attitude items read as one battery. The keep/drop rules and
    thresholds are documented in "docs/Profiler_metadata — Field Reference.md".
    """
    pm = record.get("profiler_metadata")
    if not isinstance(pm, dict):
        return ""

    profile: dict[str, Any] = {}
    for key in ("nb_rows", "nb_columns", "types"):
        if pm.get(key) is not None:
            profile[key] = pm[key]

    columns = [col for col in (pm.get("columns") or []) if isinstance(col, dict)]
    # Decide per-column detail by table width: wide tables -> core fields (with ranges) only.
    n_columns = pm.get("nb_columns") or len(columns)
    is_wide = isinstance(n_columns, int) and n_columns >= WIDE_TABLE_COLUMN_THRESHOLD
    kept_fields = _COLUMN_CORE_FIELDS if is_wide else _COLUMN_CORE_FIELDS + _COLUMN_STAT_FIELDS

    n_rows = pm.get("nb_rows")
    entries: list[dict[str, Any]] = []
    for col in columns:
        entry = {
            key: col[key] for key in kept_fields if col.get(key) not in (None, [], "")
        }
        # atlas-profiler's distinct count is an estimate that can exceed the row count
        # (418 for 399 rows), which makes a unique ID look non-unique.
        if isinstance(n_rows, int) and isinstance(entry.get("num_distinct_values"), (int, float)):
            entry["num_distinct_values"] = min(entry["num_distinct_values"], n_rows)
        if entry:
            entries.append(entry)
    trimmed_columns = _group_numbered_columns(entries) if is_wide else entries

    if trimmed_columns:
        profile["columns"] = trimmed_columns
    elif pm.get("attribute_keywords"):
        # Fallback when profiling produced no columns (edge cases): names only.
        profile["column_names"] = pm["attribute_keywords"]

    # The file's date range. Without it AutoDDG takes years from the sample rows and gets
    # them wrong for any file whose sample doesn't reach both ends.
    temporal = record.get("temporal_coverage")
    if isinstance(temporal, dict) and temporal.get("start"):
        profile["temporal_coverage"] = {k: temporal[k] for k in ("start", "end") if temporal.get(k)}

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
    # Every column, like build_profile_text (it used to stop at 80). The cost is in
    # wide tables only: 186-251 columns took 82-172 s and 23k-47k output tokens,
    # against 51-56 s and ~15k for the first 80 (2026-11-27, Gemini 2.5 Flash).
    semantic_profile: str | None = None
    try:
        dataframe = pd.read_csv(io.StringIO(sample))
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


async def build_full_record(dataset_meta: dict[str, Any], **settings: Any) -> dict[str, Any]:
    """Profile one dataset with the transformer that matches its provider."""
    if str(dataset_meta.get("provider") or "socrata").lower() == "invenio":
        return await build_invenio_record(
            dataset_meta,
            max_sample_rows=settings["max_sample_rows"],
            max_sample_bytes=settings["max_sample_bytes"],
            http_timeout_seconds=settings["http_timeout_seconds"],
        )
    return await build_validation_record(dataset_meta["dataset_id"], **settings)


# Generated text kept across re-profiles (carry_over_autoddg); image_description comes
# from the vision-model run (eval image_descriptions), not from ingestion.
AUTODDG_FIELDS = ("autoddg_description", "autoddg_search_description", "autoddg_topic", "autoddg_semantic_profile",
                  "image_description")


def carry_over_autoddg(record: dict[str, Any], storage_client) -> dict[str, Any]:
    """Keep the descriptions a re-profiled dataset already has when none were generated.

    Indexing replaces the whole document, so a re-ingest with AutoDDG off, or with
    the gateway unreachable (off the NYU VPN), used to wipe every generated
    description. They are copied from the stored full profile (same file, same id),
    and so are the columns' semantic type labels; new datasets get none until a backfill.
    """
    columns = (record.get("profiler_metadata") or {}).get("columns") or []
    has_types = any(isinstance(c, dict) and c.get("semantic_type_label") for c in columns)
    if any(record.get(f) for f in AUTODDG_FIELDS) and (has_types or not columns):
        return record
    try:
        response, _ = get_heavy_profile_object(storage_client, record.get("id"))
        try:
            previous = json.loads(response.read())
        finally:
            response.close()
            response.release_conn()
    except Exception:  # no stored profile: a new dataset
        return record
    if not any(record.get(f) for f in AUTODDG_FIELDS):
        for field in AUTODDG_FIELDS:
            if previous.get(field):
                record[field] = previous[field]
    if not has_types:
        old = {c.get("name"): c.get("semantic_type_label")
               for c in (previous.get("profiler_metadata") or {}).get("columns") or [] if isinstance(c, dict)}
        apply_semantic_types(record, {k: v for k, v in old.items() if k and v})
    return record


async def persist_and_index(record: dict[str, Any], os_client, storage_client, embedding_model,
                            provider_type: str, domain_url: str, socrata_updated_at: str | None,
                            source_updated_at: str | None) -> None:
    """Store the full profile in MinIO and index the trimmed search document."""
    routing_key = record.get("id")
    apply_socrata_timestamp(record, socrata_updated_at)
    apply_source_timestamp(record, source_updated_at)

    # AutoDDG: generate the LLM description BEFORE persisting/indexing so it
    # is stored in MinIO and propagates into the trimmed search document.
    # Run in a thread: this makes several sequential blocking LLM calls, which
    # would otherwise stall every other task on the worker's event loop.
    record = await asyncio.to_thread(attach_semantic_types, record, get_llm_client())
    record = await asyncio.to_thread(attach_autoddg_description, record)
    record = await asyncio.to_thread(carry_over_autoddg, record, storage_client)

    LOGGER.info("Uploading full profile to MinIO for dataset %s", routing_key)
    upload_heavy_profile(storage_client, routing_key, record)

    search_payload = isolate_search_payload(record)
    search_payload = attach_embedding(search_payload, model=embedding_model)
    apply_socrata_timestamp(search_payload, socrata_updated_at)
    apply_source_timestamp(search_payload, source_updated_at)
    search_payload["domain"] = domain_url
    search_payload["provider"] = provider_type

    LOGGER.info("Indexing trimmed search document into OpenSearch for dataset %s", routing_key)
    os_client.index(index=AUCTUS_INDEX_NAME, id=routing_key, body=search_payload, refresh=True)


async def process_archive_task(ctx: dict[str, Any], dataset_meta: dict[str, Any], settings: dict[str, Any]) -> str:
    """Profile the tabular members of a zip (one document per member), or a table split
    over many zip members (one document per schema)."""
    dataset_id = dataset_meta["dataset_id"]
    os_client = ctx.get("os_client") or get_client()
    storage_client = ctx.get("storage_client") or get_storage_client()
    embedding_model = ctx.get("embedding_model") or get_embedding_model()
    if dataset_meta.get("member_group"):
        records = await build_group_records(dataset_meta, **settings)
        LOGGER.info("Group %s: %d dataset(s) from %d sampled parts", dataset_id, len(records),
                    len(dataset_meta["member_group"]["samples"]))
    elif dataset_meta.get("file_extension") in DATABASE_EXTENSIONS:
        try:
            records = await build_database_records(dataset_meta, **settings)
        except TooLarge as exc:  # final: index the metadata and stamp it, don't retry every crawl
            records = [too_large_database_record(dataset_meta, str(exc))]
        LOGGER.info("Database %s: %d table(s) profiled", dataset_id, len(records))
    elif is_workbook_job(dataset_meta):
        records = await build_workbook_records(dataset_meta, **settings)
        LOGGER.info("Workbook %s: %d dataset(s) profiled", dataset_id, len(records))
    else:
        records = await build_archive_records(dataset_meta, **settings)
        LOGGER.info("Archive %s: %d tabular member(s) profiled", dataset_id, len(records))
    domain_url = str(dataset_meta.get("domain") or "")
    for record in records:
        await persist_and_index(record, os_client, storage_client, embedding_model, "invenio", domain_url,
                                None, dataset_meta.get("source_updated_at"))
    if records:
        remove_superseded_docs(os_client, storage_client, dataset_id, {r["id"] for r in records})
        await sync_portal_metadata(domain_url=domain_url, provider_type="invenio")
    return dataset_id


def remove_superseded_docs(os_client, storage_client, archive_id: str, current_ids: set[str]) -> list[str]:
    """Delete an archive's or group's docs that this run didn't produce again.

    Discovery-level pruning keeps every doc of a discovered archive or group, since
    only the job knows which members/schemas it yields. Only called when the job
    produced records, so a failed run never empties an archive.
    """
    hits = os_client.search(index=AUCTUS_INDEX_NAME, size=10_000, _source=False,
                            body={"query": {"term": {"archive_dataset_id": archive_id}}})["hits"]["hits"]
    superseded = [h["_id"] for h in hits if h["_id"] not in current_ids]
    for doc_id in superseded:
        os_client.delete(index=AUCTUS_INDEX_NAME, id=doc_id, ignore=[404])
        try:
            storage_client.remove_object(PROFILE_BUCKET_NAME, f"{doc_id}_profile.json")
        except Exception:  # the profile may never have been stored
            pass
    if superseded:
        LOGGER.info("Removed %d superseded doc(s) of %s", len(superseded), archive_id)
    return superseded


async def process_dataset_task(ctx: dict[str, Any], dataset_meta: dict[str, Any]) -> str:
    """Run the heavy ingestion workflow for one dataset."""
    dataset_id = dataset_meta.get("dataset_id") or dataset_meta.get("id")
    if not dataset_id:
        raise ValueError("dataset_meta missing required dataset_id")
    if (dataset_meta.get("file_extension") == "zip" or dataset_meta.get("member_group")
            or dataset_meta.get("file_extension") in DATABASE_EXTENSIONS or is_workbook_job(dataset_meta)):
        pipeline_settings = load_runtime_config().get("pipeline_settings", {})
        return await process_archive_task(ctx, dataset_meta, {
            "max_sample_rows": int(dataset_meta.get("max_sample_rows") or pipeline_settings.get("max_sample_rows", 500)),
            "max_sample_bytes": int(dataset_meta.get("max_sample_bytes") or pipeline_settings.get("max_sample_bytes", 2_100_000)),
            "http_timeout_seconds": float(dataset_meta.get("http_timeout_seconds") or pipeline_settings.get("http_timeout_seconds", 30.0)),
        })

    # load_runtime_config() returns the whole config dict; per-portal values arrive in
    # dataset_meta from the dispatcher, so only pipeline_settings is read from it here.
    pipeline_settings = load_runtime_config().get("pipeline_settings", {})
    base_url = dataset_meta.get("base_url") or f"https://{dataset_meta.get('domain', '')}"
    fallback_bbox = dataset_meta.get("fallback_bbox") or [-74.259, 40.477, -73.7, 40.917]
    spatial_label = dataset_meta.get("spatial_label") or ""
    max_sample_rows = int(dataset_meta.get("max_sample_rows") or pipeline_settings.get("max_sample_rows", 500))
    max_sample_bytes = int(dataset_meta.get("max_sample_bytes") or pipeline_settings.get("max_sample_bytes", 2_100_000))
    http_timeout_seconds = float(dataset_meta.get("http_timeout_seconds") or pipeline_settings.get("http_timeout_seconds", 30.0))
    socrata_updated_at = dataset_meta.get("socrata_updated_at")

    os_client = ctx.get("os_client") or get_client()
    storage_client = ctx.get("storage_client") or get_storage_client()
    embedding_model = ctx.get("embedding_model")
    if embedding_model is None:
        embedding_model = get_embedding_model()
        ctx["embedding_model"] = embedding_model

    try:
        profiled, final = True, False
        try:
            full_metadata_record = await build_full_record(
                dataset_meta,
                base_url=base_url,
                max_sample_rows=max_sample_rows,
                max_sample_bytes=max_sample_bytes,
                http_timeout_seconds=http_timeout_seconds,
                fallback_bbox=fallback_bbox,
                spatial_label=spatial_label,
            )
        except Exception as exc:
            profiled = False
            # Over a size cap, or not a readable table: deterministic, so stamp it like a success (below).
            final = isinstance(exc, Unprofilable)
            LOGGER.warning(
                "⚠️ Profiler mathematical edge-case failed for dataset %s. Skipping profiling metrics. Error: %r",
                dataset_id,
                exc,
            )
            # Create a minimal fallback profile so the rest of the pipeline can continue.
            source_record = dataset_meta.get("record") or {}
            full_metadata_record = {
                "id": dataset_id,
                "title": dataset_meta.get("title") or source_record.get("title", "") or "",
                "description": dataset_meta.get("description") or source_record.get("description", "") or "",
                "profiling": None,
                "metrics": {},
            }
            if source_record:
                # Unprofilable InvenioRDM files stay findable through their record metadata.
                full_metadata_record.update({
                    "source": "InvenioRDM",
                    "download_url": dataset_meta.get("file_url"),
                    "landing_url": source_record.get("landing_url"),
                    "source_record": {**source_record, "file_key": dataset_meta.get("file_key")},
                })
        # Leave failed profiles unstamped so the next pipeline run retries them instead
        # of treating them as up to date.
        # This applies to Socrata's own timestamp too: stamped fallbacks matched the
        # portal's timestamp on every later run, so failed datasets were never retried.
        # Files over a size cap are the exception: retrying can't succeed, and leaving them
        # unstamped re-queued the same 22 UltraViolet jobs on every crawl.
        source_updated_at = (socrata_updated_at or dataset_meta.get("source_updated_at")) if profiled or final else None
        stamped_socrata_at = socrata_updated_at if profiled else None
        provider_type = str(dataset_meta.get("provider") or "socrata")
        domain_url = str(dataset_meta.get("domain") or base_url.replace("https://", "").replace("http://", ""))
        await persist_and_index(
            full_metadata_record, os_client, storage_client, embedding_model,
            provider_type, domain_url, stamped_socrata_at, source_updated_at,
        )

        # provider_type = str(dataset_meta.get("provider") or "socrata")
        # domain_url = str(dataset_meta.get("domain") or base_url.replace("https://", "").replace("http://", ""))
        try:
            await sync_portal_metadata(domain_url=domain_url, provider_type=provider_type)
        except Exception as exc:
            LOGGER.warning("Portal metadata sync failed for domain %s: %s", domain_url, exc)
    except Exception as exc:
        LOGGER.exception("Dataset ingest failed for %s: %s", dataset_id, exc)
        raise

    return dataset_id


class WorkerSettings:
    """ARQ worker configuration."""

    functions = [process_dataset_task]
    redis_settings = RedisSettings(host="redis", port=6379)
    # ARQ defaults to 10 concurrent jobs and a 300 s timeout, but only
    # PROFILER_CONCURRENCY (2) profile at once and the wait counts against the
    # timeout: a burst of 50 zip-member jobs timed out 34 while still queued.
    max_jobs = int(os.getenv("ARQ_MAX_JOBS", "4"))
    job_timeout = int(os.getenv("ARQ_JOB_TIMEOUT_SECONDS", "1200"))
    on_startup = startup
