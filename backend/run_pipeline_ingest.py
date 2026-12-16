"""Dispatcher for multi-provider discovery and ARQ job enqueueing."""

from __future__ import annotations

import argparse
import asyncio
import copy
import json
import logging
import os
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import httpx
from arq.connections import RedisSettings, create_pool
from dateutil.parser import parse as parse_datetime

from providers import get_provider
from storage.opensearch_client import AUCTUS_INDEX_NAME, AUCTUS_PORTALS_INDEX_NAME, get_client, init_db

LOGGER = logging.getLogger(__name__)


def load_runtime_config() -> dict[str, Any]:
	"""Load runtime settings from backend/config/config.json."""
	cfg_path = Path(__file__).parent / "config" / "config.json"
	with open(cfg_path, "r", encoding="utf-8") as fh:
		return json.load(fh)


def resolve_registry_file_path(registry_file: str) -> Path:
	"""Resolve registry file paths from absolute, workspace-root, or backend/config locations."""
	candidate = Path(registry_file)
	if candidate.is_absolute():
		return candidate

	workspace_root = Path(__file__).resolve().parents[1]
	backend_config = Path(__file__).parent / "config"

	for path_candidate in (
		workspace_root / candidate,
		backend_config / candidate,
	):
		if path_candidate.exists():
			return path_candidate

	return workspace_root / candidate


def load_domains_from_registry_file(registry_file: str) -> list[str]:
	"""Load domain URLs from a dynamic provider registry file."""
	registry_path = resolve_registry_file_path(registry_file)
	if not registry_path.exists():
		LOGGER.warning("Registry file %s not found. Skipping dynamic provider domains.", registry_path)
		return []

	with open(registry_path, "r", encoding="utf-8") as fh:
		payload = json.load(fh)

	if not isinstance(payload, list):
		LOGGER.warning("Registry file %s is not a JSON array. Skipping.", registry_path)
		return []

	domains: list[str] = []
	seen: set[str] = set()
	for entry in payload:
		if not isinstance(entry, dict):
			continue
		url = entry.get("url")
		if not isinstance(url, str):
			continue
		domain = url.strip()
		if not domain or domain in seen:
			continue
		seen.add(domain)
		domains.append(domain)

	return domains


def resolve_provider_domains(provider_type: str, provider_cfg: dict[str, Any]) -> list[str]:
	"""Resolve provider domains based on strategy (DYNAMIC or EXPLICIT)."""
	strategy = str(provider_cfg.get("strategy", "EXPLICIT")).upper()

	if strategy == "DYNAMIC":
		registry_file = provider_cfg.get("registry_file")
		if not isinstance(registry_file, str) or not registry_file.strip():
			LOGGER.warning("Provider %s strategy DYNAMIC missing registry_file. Skipping.", provider_type)
			return []
		return load_domains_from_registry_file(registry_file)

	if strategy == "EXPLICIT":
		raw_domains = provider_cfg.get("domains", [])
		if not isinstance(raw_domains, list):
			LOGGER.warning("Provider %s EXPLICIT domains is not a list. Skipping.", provider_type)
			return []
		return [domain.strip() for domain in raw_domains if isinstance(domain, str) and domain.strip()]

	LOGGER.warning("Provider %s has unknown strategy %s. Skipping.", provider_type, strategy)
	return []


async def discover_datasets_for_provider(provider_type: str, domain_url: str, max_datasets: int) -> list[str]:
	"""Find dataset IDs on one portal using its provider (see providers/)."""
	provider = get_provider(provider_type)
	if provider is None:
		LOGGER.warning("No provider registered for %s (see backend/providers/). Skipping.", provider_type)
		return []
	return await provider.discover(domain_url, max_datasets)


def isolate_search_payload(comprehensive_record: dict[str, Any]) -> dict[str, Any]:
	"""Trim a full catalog record down to fields that are efficient for search indexing."""
	payload = copy.deepcopy(comprehensive_record)
	payload.pop("sample", None)
	payload.pop("_sample_telemetry", None)
	# AutoDDG intermediates: kept in the MinIO full profile, but they are not search
	# fields — indexing them would create unmapped dynamic fields and bloat the doc.
	payload.pop("autoddg_topic", None)
	payload.pop("autoddg_semantic_profile", None)

	profiler_metadata = payload.get("profiler_metadata")
	if isinstance(profiler_metadata, dict):
		columns = profiler_metadata.get("columns")
		if isinstance(columns, list):
			profiler_metadata["columns"] = [
				{
					key: column[key]
					for key in ("name", "structural_type", "semantic_types")
					if key in column
				}
				for column in columns
				if isinstance(column, dict)
			]

	return payload


def normalize_timestamp_value(value: Any) -> str | None:
	"""Normalize Socrata/OpenSearch timestamp values into a comparable UTC ISO string."""
	if value in (None, ""):
		return None

	try:
		if isinstance(value, (int, float)):
			seconds = float(value)
			if seconds > 10_000_000_000:
				seconds /= 1000.0
			dt = datetime.fromtimestamp(seconds, tz=timezone.utc)
		else:
			dt = parse_datetime(str(value).strip())
			if dt.tzinfo is None:
				dt = dt.replace(tzinfo=timezone.utc)
			dt = dt.astimezone(timezone.utc)
		return dt.replace(microsecond=0).isoformat().replace("+00:00", "Z")
	except Exception:
		return None


def extract_socrata_update_timestamp(metadata_payload: dict[str, Any]) -> str | None:
	"""Extract the most recent Socrata update timestamp from a raw metadata payload."""
	if not isinstance(metadata_payload, dict):
		return None

	metadata_block = metadata_payload.get("metadata") if isinstance(metadata_payload.get("metadata"), dict) else {}
	resource_block = metadata_payload.get("resource") if isinstance(metadata_payload.get("resource"), dict) else {}

	candidate_values = (
		metadata_payload.get("updatedAt"),
		metadata_payload.get("dataUpdatedAt"),
		metadata_payload.get("rows_updated_at"),
		metadata_payload.get("rowsUpdatedAt"),
		metadata_payload.get("viewLastModified"),
		metadata_payload.get("lastModified"),
		metadata_block.get("updatedAt"),
		metadata_block.get("dataUpdatedAt"),
		resource_block.get("updatedAt"),
	)

	for candidate in candidate_values:
		normalized = normalize_timestamp_value(candidate)
		if normalized:
			return normalized

	return None


def extract_indexed_update_timestamp(existing_source: dict[str, Any] | None) -> str | None:
	"""Find the timestamp stored on an already indexed document."""
	if not isinstance(existing_source, dict):
		return None

	for key in (
		"socrata_updated_at",
		"source_updated_at",
		"updatedAt",
		"dataUpdatedAt",
		"rows_updated_at",
		"rowsUpdatedAt",
		"last_update_date",
	):
		normalized = normalize_timestamp_value(existing_source.get(key))
		if normalized:
			return normalized

	return None


def apply_socrata_timestamp(document: dict[str, Any], socrata_updated_at: str | None) -> dict[str, Any]:
	"""Persist the Socrata update timestamp in the document for future dedupe checks."""
	if not socrata_updated_at:
		return document

	document["socrata_updated_at"] = socrata_updated_at
	document["source_updated_at"] = socrata_updated_at
	document["last_update_date"] = socrata_updated_at.split("T", 1)[0]
	return document


async def fetch_socrata_update_timestamp(
	base_url: str,
	dataset_id: str,
	http_timeout_seconds: float,
) -> str | None:
	"""Fetch Socrata metadata and extract its latest update timestamp."""
	metadata_url = f"{base_url.rstrip('/')}/api/views/{dataset_id}.json"
	timeout = httpx.Timeout(http_timeout_seconds, connect=15.0)
	async with httpx.AsyncClient(timeout=timeout, follow_redirects=True) as client:
		response = await client.get(metadata_url)
		response.raise_for_status()
		payload = response.json()
	return extract_socrata_update_timestamp(payload)


def build_dataset_meta(
	dataset_id: str,
	provider: str,
	domain: str,
	base_url: str,
	spatial_label: str,
	max_sample_rows: int,
	max_sample_bytes: int,
	http_timeout_seconds: float,
	socrata_updated_at: str | None,
	profile_mode: str = "sample",
	max_full_bytes: int | None = None,
) -> dict[str, Any]:
	"""Build the payload handed to the ARQ worker.

	``profile_mode`` travels with each job ("full" or "sample"), so a worker
	restart or a config edit mid-run can't change how a queued dataset is profiled.
	"""
	return {
		"dataset_id": dataset_id,
		"provider": provider,
		"domain": domain,
		"base_url": base_url,
		"spatial_label": spatial_label,
		"max_sample_rows": max_sample_rows,
		"max_sample_bytes": max_sample_bytes,
		"http_timeout_seconds": http_timeout_seconds,
		"socrata_updated_at": socrata_updated_at,
		"profile_mode": profile_mode,
		# Full mode with --max-size-gb: the worker stops a download past this.
		"max_full_bytes": max_full_bytes,
	}


async def sync_portal_metadata(domain_url: str, provider_type: str) -> None:
	"""Sync a small per-portal summary document into the portals metadata index."""
	if not domain_url:
		return

	client = get_client()
	current_utc_timestamp = datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")
	count_response = client.count(
		index=AUCTUS_INDEX_NAME,
		body={"query": {"term": {"domain": domain_url}}},
	)
	total_counted = int(count_response.get("count", 0) or 0)
	summary_document = {
		"domain": domain_url,
		"provider": provider_type,
		"display_label": domain_url.replace("data.", "").replace(".gov", "").replace(".org", "").title(),
		"dataset_count": total_counted,
		"last_indexed_at": current_utc_timestamp,
	}
	client.index(index=AUCTUS_PORTALS_INDEX_NAME, id=domain_url, body=summary_document, refresh=True)


DEFAULT_LIMIT = 10


def _positive_int(value: str) -> int:
	try:
		number = int(value)
	except ValueError:
		raise argparse.ArgumentTypeError(f"LIMIT must be a whole number, got {value!r}")
	if number <= 0:
		raise argparse.ArgumentTypeError(f"LIMIT must be greater than 0, got {number}")
	return number


def _positive_float(value: str) -> float:
	try:
		number = float(value)
	except ValueError:
		raise argparse.ArgumentTypeError(f"must be a number, got {value!r}")
	if not number > 0:
		raise argparse.ArgumentTypeError(f"must be greater than 0, got {number}")
	return number


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
	parser = argparse.ArgumentParser(
		description="Discover datasets on the configured portals and queue them for the ARQ worker.",
	)
	parser.add_argument(
		"limit",
		nargs="?",
		type=_positive_int,
		default=DEFAULT_LIMIT,
		help=f"maximum datasets per portal (default {DEFAULT_LIMIT}). While development_safeguards "
		"is enabled in config.json, the stricter of LIMIT and its cap applies.",
	)
	parser.add_argument(
		"--max-portals",
		type=_positive_int,
		default=None,
		metavar="N",
		help="crawl at most N portals per provider, in registry order (socrata.json starts with "
		"NYC Open Data). Combines with development_safeguards: the stricter cap applies.",
	)
	parser.add_argument(
		"--full-dataset",
		action="store_true",
		help="download and profile every row of each dataset instead of a sample "
		"(max_sample_rows). Off by default: it is much slower and has to be asked for. "
		"Datasets already indexed from a sample are profiled again in full even if "
		"unchanged at the source.",
	)
	parser.add_argument(
		"--max-size-gb",
		type=_positive_float,
		default=None,
		metavar="GB",
		help="with --full-dataset: leave out datasets estimated above GB gigabytes (rows x columns "
		"x ~14 bytes), and stop any download that passes GB. A later run without it adds them. "
		"Full runs always queue the smallest datasets first.",
	)
	parser.add_argument(
		"--no-safeguards",
		action="store_true",
		help="ignore development_safeguards in config.json for this run: LIMIT applies as given "
		"and all portals are crawled unless --max-portals is set.",
	)
	return parser.parse_args(argv)


def _plural(count: int, word: str) -> str:
	return f"{count} {word}" + ("" if count == 1 else "s")


def resolve_ingest_limits(
	limit: int,
	safeguards_cfg: dict[str, Any],
	no_safeguards: bool,
	max_portals: int | None = None,
) -> tuple[int, int | None, str]:
	"""Return (datasets per portal, max portals per provider or None, description for the log).

	development_safeguards in config.json is the safe default. It and LIMIT /
	--max-portals are all maximums, so while it is active the stricter value wins. It
	can be lifted for a single run with --no-safeguards, without editing config.json.
	"""
	configured = bool(safeguards_cfg.get("enabled", False))
	max_domains = int(safeguards_cfg.get("max_domains_per_provider", 0))
	max_datasets = int(safeguards_cfg.get("max_datasets_per_domain", 0))

	active = configured and not no_safeguards

	per_portal = min(limit, max_datasets) if active and max_datasets > 0 else limit
	portal_caps = [cap for cap in (max_portals, max_domains if active and max_domains > 0 else None) if cap]
	portals = min(portal_caps) if portal_caps else None

	if active:
		notes = []
		if per_portal < limit:
			notes.append(f"LIMIT={limit} capped to {per_portal}")
		if max_portals and portals is not None and portals < max_portals:
			notes.append(f"--max-portals={max_portals} capped to {portals}")
		capped = "".join(f"; {note}" for note in notes)
		reason = f"development_safeguards on{capped}; pass --no-safeguards to lift"
	elif configured:
		reason = "development_safeguards lifted by --no-safeguards"
	else:
		reason = "development_safeguards disabled in config.json"

	portals_text = f"at most {_plural(portals, 'portal')} per provider" if portals else "all portals"
	return per_portal, portals, f"{_plural(per_portal, 'dataset')} per portal, {portals_text} ({reason})"


# Size estimates run in parallel: counting the rows of a multi-million-row
# table takes Socrata up to a minute.
SIZE_ESTIMATE_CONCURRENCY = 16


async def order_by_estimated_size(
	provider_type: str,
	domain_url: str,
	dataset_ids: list[str],
	max_bytes: int | None,
	http_timeout_seconds: float,
) -> tuple[list[str], dict[str, int | None]]:
	"""Estimate each dataset's size; return the IDs smallest first, and the estimates.

	With ``max_bytes``, datasets estimated above it, or whose size is unknown,
	are left out (logged), for a later run without the cap. Without it,
	unknown sizes go last.
	"""
	provider = get_provider(provider_type)
	semaphore = asyncio.Semaphore(SIZE_ESTIMATE_CONCURRENCY)

	async def estimate(dataset_id: str) -> int | None:
		async with semaphore:
			try:
				return await provider.estimated_size_bytes(domain_url, dataset_id, http_timeout_seconds)
			except Exception as exc:
				LOGGER.warning("Could not estimate the size of %s: %s", dataset_id, exc)
				return None

	LOGGER.info("Estimating the size of %d datasets to queue the smallest first...", len(dataset_ids))
	sizes = dict(zip(dataset_ids, await asyncio.gather(*(estimate(i) for i in dataset_ids))))

	kept = []
	for dataset_id in dataset_ids:
		size = sizes[dataset_id]
		if max_bytes is not None and size is None:
			LOGGER.info("Leaving out %s for this run: its size is unknown (--max-size-gb).", dataset_id)
		elif max_bytes is not None and size > max_bytes:
			LOGGER.info(
				"Leaving out %s for this run: estimated %.2f GB, above --max-size-gb %.2f GB.",
				dataset_id, size / 1e9, max_bytes / 1e9,
			)
		else:
			kept.append(dataset_id)
	kept.sort(key=lambda i: (sizes[i] is None, sizes[i] or 0))
	left_out = len(dataset_ids) - len(kept)
	if left_out:
		LOGGER.info(
			"%d of %d datasets left out by --max-size-gb; a run without it adds them.",
			left_out, len(dataset_ids),
		)
	return kept, sizes


async def main(argv: list[str] | None = None) -> None:
	"""Discover datasets by provider/domain, dedupe by timestamp, and enqueue heavy jobs to ARQ."""
	args = parse_args(argv)
	logging.basicConfig(
		level=logging.INFO,
		format="%(asctime)s %(levelname)s %(name)s - %(message)s",
	)

	LOGGER.info("Initializing OpenSearch index state")
	init_db()

	os_client = get_client()
	runtime_cfg = load_runtime_config()
	pipeline_settings = runtime_cfg.get("pipeline_settings", {})
	providers_cfg = runtime_cfg.get("providers", {})
	active_providers = runtime_cfg.get("active_providers", ["socrata"])

	if not isinstance(active_providers, list):
		LOGGER.warning("active_providers is not a list. Falling back to ['socrata']")
		active_providers = ["socrata"]

	max_sample_rows = int(pipeline_settings.get("max_sample_rows", 500))
	max_sample_bytes = int(pipeline_settings.get("max_sample_bytes", 2_100_000))
	http_timeout_seconds = float(pipeline_settings.get("http_timeout_seconds", 30.0))
	development_safeguards = pipeline_settings.get("development_safeguards", {})
	if not isinstance(development_safeguards, dict):
		development_safeguards = {}
	domain_dataset_limit, max_domains_per_provider, limits_text = resolve_ingest_limits(
		args.limit,
		development_safeguards,
		args.no_safeguards,
		args.max_portals,
	)
	LOGGER.info("Ingest limits: %s", limits_text)

	# Full-dataset profiling is opt-in: --full-dataset for one run, or
	# profile_full_dataset in config.json. Without either, datasets are sampled.
	profile_mode = "full" if (args.full_dataset or pipeline_settings.get("profile_full_dataset") is True) else "sample"
	if profile_mode == "full":
		LOGGER.info(
			"Profile mode: FULL dataset (%s): every row is downloaded and profiled; "
			"datasets indexed from a sample are profiled again",
			"--full-dataset" if args.full_dataset else "profile_full_dataset in config",
		)
	else:
		LOGGER.info("Profile mode: sample (up to %d rows per dataset; --full-dataset profiles every row)", max_sample_rows)

	max_full_bytes = None
	if args.max_size_gb is not None:
		if profile_mode != "full":
			LOGGER.error("--max-size-gb only applies to full-dataset runs (--full-dataset). Nothing queued.")
			sys.exit(2)
		max_full_bytes = int(args.max_size_gb * 1e9)
		LOGGER.info("Size cap: datasets estimated above %.2f GB are left out for a later run", args.max_size_gb)

	redis_host = os.getenv("REDIS_HOST", "localhost")
	redis_port = int(os.getenv("REDIS_PORT", "6379"))
	redis_pool = await create_pool(RedisSettings(host=redis_host, port=redis_port))
	try:
		for provider_type in active_providers:
			if not isinstance(provider_type, str) or not provider_type.strip():
				LOGGER.warning("Skipping invalid provider entry: %s", provider_type)
				continue

			provider_key = provider_type.strip()
			provider_cfg = providers_cfg.get(provider_key, {}) if isinstance(providers_cfg, dict) else {}
			if not isinstance(provider_cfg, dict):
				LOGGER.warning("Provider config for %s is invalid. Skipping.", provider_key)
				continue

			domain_pool = resolve_provider_domains(provider_key, provider_cfg)
			if max_domains_per_provider:
				domain_pool = domain_pool[:max_domains_per_provider]

			if not domain_pool:
				LOGGER.info("No domains resolved for provider %s. Skipping.", provider_key)
				continue

			LOGGER.info("Provider %s resolved %d domains", provider_key, len(domain_pool))

			for domain_index, domain_url in enumerate(domain_pool, start=1):
				LOGGER.info(
					"Provider %s domain %d/%d: %s (dataset limit=%d)",
					provider_key,
					domain_index,
					len(domain_pool),
					domain_url,
					domain_dataset_limit,
				)

				dataset_ids = await discover_datasets_for_provider(
					provider_type=provider_key,
					domain_url=domain_url,
					max_datasets=domain_dataset_limit,
				)
				if not dataset_ids:
					continue

				estimated_sizes: dict[str, int | None] = {}
				if profile_mode == "full":
					dataset_ids, estimated_sizes = await order_by_estimated_size(
						provider_key, domain_url, dataset_ids, max_full_bytes, http_timeout_seconds,
					)
					if not dataset_ids:
						continue

				base_url = str(provider_cfg.get("base_url", f"https://{domain_url}"))
				spatial_label = str(provider_cfg.get("label", domain_url))

				LOGGER.info(
					"Starting ingest for provider %s domain %s with %d datasets",
					provider_key,
					domain_url,
					len(dataset_ids),
				)

				for index, dataset_id in enumerate(dataset_ids, start=1):
					estimate = estimated_sizes.get(dataset_id)
					LOGGER.info(
						"Processing dataset %d of %d (provider=%s, domain=%s, id=%s%s)...",
						index,
						len(dataset_ids),
						provider_key,
						domain_url,
						dataset_id,
						f", estimated {estimate / 1e6:,.1f} MB" if estimate is not None else "",
					)

					socrata_updated_at = None
					if provider_key.lower() == "socrata":
						try:
							socrata_updated_at = await fetch_socrata_update_timestamp(
								base_url=base_url,
								dataset_id=dataset_id,
								http_timeout_seconds=http_timeout_seconds,
							)

							existing_doc = os_client.get(index=AUCTUS_INDEX_NAME, id=dataset_id, ignore=[404])
							existing_found = not isinstance(existing_doc, dict) or existing_doc.get("found", True) is not False
							existing_source = existing_doc.get("_source") if existing_found and isinstance(existing_doc, dict) else None
							indexed_updated_at = extract_indexed_update_timestamp(existing_source)

							up_to_date = (
								existing_found
								and indexed_updated_at
								and socrata_updated_at
								and indexed_updated_at == socrata_updated_at
							)
							# A full run upgrades datasets profiled from a sample; a sample
							# run never downgrades a full profile of an unchanged dataset.
							needs_full_profile = (
								profile_mode == "full"
								and (existing_source or {}).get("profile_mode") != "full"
							)
							if up_to_date and not needs_full_profile:
								LOGGER.info("⏭️ Dataset %s is up-to-date in OpenSearch. Skipping processing.", dataset_id)
								continue
							if up_to_date and needs_full_profile:
								LOGGER.info(
									"Dataset %s is up-to-date but was profiled from a sample. Profiling the full dataset.",
									dataset_id,
								)

							if not existing_found:
								LOGGER.info("Dataset %s is new to OpenSearch. Proceeding with full ingestion.", dataset_id)

							if existing_found and indexed_updated_at and socrata_updated_at and not up_to_date:
								LOGGER.info(
									"Dataset %s is stale in OpenSearch (indexed=%s, socrata=%s). Reprocessing.",
									dataset_id,
									indexed_updated_at,
									socrata_updated_at,
								)
							elif existing_found and indexed_updated_at and not socrata_updated_at:
								LOGGER.info(
									"Dataset %s has an indexed timestamp but Socrata did not return one. Proceeding with ingestion.",
									dataset_id,
								)
						except Exception as exc:
							LOGGER.warning("Deduplication check failed for %s: %s. Proceeding with ingestion.", dataset_id, exc)

					dataset_meta = build_dataset_meta(
						dataset_id=dataset_id,
						provider=provider_key,
						domain=domain_url,
						base_url=base_url,
						spatial_label=spatial_label,
						max_sample_rows=max_sample_rows,
						max_sample_bytes=max_sample_bytes,
						http_timeout_seconds=http_timeout_seconds,
						socrata_updated_at=socrata_updated_at,
						profile_mode=profile_mode,
						max_full_bytes=max_full_bytes,
					)

					await redis_pool.enqueue_job("process_dataset_task", dataset_meta)
					LOGGER.info("🚀 Enqueued dataset %s to ARQ background worker.", dataset_id)

		LOGGER.info("Batch ingest completed for all active providers")
	finally:
		await redis_pool.aclose()


if __name__ == "__main__":
	asyncio.run(main())
