"""Run StraTyper on every dataset in the index and apply its semantic types.

StraTyper (https://pypi.org/project/stratyper/) needs the whole collection at
once (see column_types.py), so this is a batch job (the "stratyper" Kubernetes
Job, `make stratyper` in the config repo), not part of the ingest:

1. Write the stored sample (20 rows, from each dataset's profile in MinIO) of
   every dataset in the index as ``<dataset id>.csv`` in the work folder.
2. Run StraTyper on them: group similar columns, name a type for each group
   with the LLM, then label the other columns.
3. Store the result as a new run and apply it to the index (as
   ``apply_column_types.py --import`` does), replacing the previous run.

Run from backend/ (settings also from the environment, see --help):

    python3 run_stratyper.py                       # every dataset in the index
    python3 run_stratyper.py --limit 30 --no-apply  # a quick test

A run takes hours for thousands of datasets (one LLM request at a time). If it
stops (e.g. the pod restarts), running it again with the same work folder
continues from StraTyper's saved results; a finished run starts afresh.
"""

from __future__ import annotations

import argparse
import io
import json
import logging
import os
import shutil
import time
from pathlib import Path
from typing import Any

import pandas as pd

from apply_column_types import apply_run
from column_types import new_run, save_run
from storage.minio_client import get_heavy_profile_object, get_storage_client
from storage.opensearch_client import AUCTUS_INDEX_NAME, get_client, init_db

LOGGER = logging.getLogger("run_stratyper")

DEFAULT_PORTKEY_BASE_URL = "https://ai-gateway.apps.cloud.rt.nyu.edu/v1/"
DEFAULT_MODEL = "@vertexai/gemini-2.5-flash"
# Extra options for each LLM request, through Portkey. Gemini 2.5 "thinks"
# before answering by default (about 250 tokens per answer), which makes each
# request 2-5 times slower for the same short answer; this turns it off.
DEFAULT_PORTKEY_OPTIONS = {"thinking": {"type": "enabled", "budget_tokens": 0}}
FINISHED_MARKER = "FINISHED"
# LLM request retries (StraTyper itself stops at the first failed request).
RETRIES = 6
RETRY_WAIT_SECONDS = 10


def dataset_ids(client: Any) -> list[str]:
    """The ids of every dataset in the index."""
    ids: list[str] = []
    page = client.search(
        index=AUCTUS_INDEX_NAME, scroll="5m", body={"size": 500, "_source": False, "sort": ["_doc"]}
    )
    try:
        while page["hits"]["hits"]:
            ids.extend(hit["_id"] for hit in page["hits"]["hits"])
            page = client.scroll(scroll_id=page["_scroll_id"], scroll="5m")
    finally:
        client.clear_scroll(scroll_id=page["_scroll_id"])
    return sorted(ids)


def write_samples(storage_client: Any, ids: list[str], folder: Path) -> tuple[int, int]:
    """Write each dataset's stored sample as <id>.csv. Returns (datasets, columns)."""
    folder.mkdir(parents=True, exist_ok=True)
    written = columns = 0
    for n, dataset_id in enumerate(ids, 1):
        try:
            response, _ = get_heavy_profile_object(storage_client, dataset_id)
            try:
                sample = json.loads(response.read()).get("sample") or ""
            finally:
                response.close()
                response.release_conn()
            frame = pd.read_csv(io.StringIO(sample)) if sample.strip() else None
        except Exception as exc:
            LOGGER.warning("No sample for dataset %s: %s", dataset_id, exc)
            continue
        if frame is None or frame.empty or frame.shape[1] == 0:
            continue
        frame.to_csv(folder / f"{dataset_id}.csv", index=False)
        written += 1
        columns += frame.shape[1]
        if n % 500 == 0:
            LOGGER.info("Samples: %d of %d datasets read", n, len(ids))
    return written, columns


class _RetryingCompletions:
    """chat.completions of an LLM client, adding the extra options to each
    request, retrying failed requests and logging progress (StraTyper makes one
    request at a time, for hours)."""

    def __init__(self, completions: Any, progress: dict[str, Any], options: dict[str, Any]) -> None:
        self._completions = completions
        self._progress = progress
        self._options = options

    def create(self, **kwargs: Any) -> Any:
        kwargs = {**self._options, **kwargs}
        for attempt in range(1, RETRIES + 1):
            try:
                result = self._completions.create(**kwargs)
                break
            except Exception as exc:
                if attempt == RETRIES:
                    raise
                wait = RETRY_WAIT_SECONDS * attempt
                LOGGER.warning("LLM request failed (try %d/%d), retrying in %ds: %s", attempt, RETRIES, wait, exc)
                time.sleep(wait)
        self._progress["calls"] += 1
        if self._progress["calls"] % 100 == 0:
            hours = (time.monotonic() - self._progress["started"]) / 3600
            LOGGER.info("%d LLM requests in %.1f h", self._progress["calls"], hours)
        return result


class _RetryingClient:
    def __init__(self, client: Any, progress: dict[str, Any], options: dict[str, Any]) -> None:
        self._client = client
        self.chat = type("Chat", (), {})()
        self.chat.completions = _RetryingCompletions(client.chat.completions, progress, options)


def _use_retrying_clients(progress: dict[str, Any], options: dict[str, Any]) -> None:
    """Make StraTyper's LLM clients add the options and retry failed requests."""
    import stratyper.llm_inference as llm_inference

    make_client = llm_inference.get_client
    llm_inference.get_client = lambda provider: _RetryingClient(make_client(provider), progress, options)


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--work-dir", default=os.getenv("STRATYPER_WORK_DIR", "/tmp/stratyper"),
                        help="folder for the samples and StraTyper's results (env STRATYPER_WORK_DIR)")
    parser.add_argument("--provider", default=os.getenv("STRATYPER_PROVIDER", "portkey"),
                        help="LLM provider: portkey, ollama, openai or openrouter (env STRATYPER_PROVIDER)")
    # Its own setting, not AutoDDG's model: a run makes tens of thousands of
    # requests, so it shouldn't change with another feature's model.
    parser.add_argument("--model", default=os.getenv("STRATYPER_MODEL", DEFAULT_MODEL),
                        help=f"LLM model (env STRATYPER_MODEL, default {DEFAULT_MODEL})")
    parser.add_argument("--threshold", type=float, default=float(os.getenv("STRATYPER_THRESHOLD", "0.75")),
                        help="similarity for grouping columns by name and by values, 0-1; higher makes "
                             "stricter, smaller groups (env STRATYPER_THRESHOLD)")
    parser.add_argument("--min-cluster-size", type=int, default=int(os.getenv("STRATYPER_MIN_CLUSTER_SIZE", "2")),
                        help="columns a group needs to get a type (env STRATYPER_MIN_CLUSTER_SIZE)")
    parser.add_argument("--llm-options", default=os.getenv("STRATYPER_LLM_OPTIONS"),
                        help="extra options for each LLM request, as JSON (env STRATYPER_LLM_OPTIONS; default "
                             f"with portkey: {json.dumps(DEFAULT_PORTKEY_OPTIONS)}, Gemini without thinking)")
    parser.add_argument("--limit", type=int, help="only the first N datasets (for a test)")
    parser.add_argument("--no-apply", action="store_true",
                        help="store the run without applying it to the index or making it the run in use")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    logging.getLogger("opensearch").setLevel(logging.WARNING)
    logging.getLogger("httpx").setLevel(logging.WARNING)
    # StraTyper's Portkey client reads its gateway from the environment.
    os.environ.setdefault("PORTKEY_BASE_URL", DEFAULT_PORTKEY_BASE_URL)

    from stratyper import Stratyper, __version__ as stratyper_version

    work = Path(args.work_dir)
    tables, results = work / "tables", work / "results"
    if (work / FINISHED_MARKER).exists() or not tables.exists():
        # A finished run (or none): start afresh from the index as it is now.
        shutil.rmtree(work, ignore_errors=True)
        ids = dataset_ids(get_client())
        if args.limit:
            ids = ids[: args.limit]
        LOGGER.info("Writing the samples of %d datasets ...", len(ids))
        datasets, columns = write_samples(get_storage_client(), ids, tables)
        (work / "snapshot.json").write_text(json.dumps({"datasets": datasets, "columns": columns}))
    else:
        snapshot = json.loads((work / "snapshot.json").read_text())
        datasets, columns = snapshot["datasets"], snapshot["columns"]
        LOGGER.info("Continuing the unfinished run in %s (%d datasets)", work, datasets)
    LOGGER.info("%d datasets, %d columns", datasets, columns)

    description = (
        f"StraTyper {stratyper_version} on {datasets} datasets ({columns} columns, stored samples), "
        f"{args.provider} {args.model}, threshold {args.threshold:g}, min cluster size {args.min_cluster_size}"
    )
    if args.llm_options:
        llm_options = json.loads(args.llm_options)
    else:
        llm_options = DEFAULT_PORTKEY_OPTIONS if args.provider == "portkey" else {}
    if llm_options:
        description += f", LLM options {json.dumps(llm_options)}"
    progress = {"calls": 0, "started": time.monotonic()}
    _use_retrying_clients(progress, llm_options)
    stratyper = Stratyper.from_config({
        "dataset_path": str(tables),
        "results_path": str(results),
        "embedding_path": str(work),
        "name_clusters": [args.threshold],
        "value_clusters": [args.threshold],
        "min_cluster_size": args.min_cluster_size,
        "providers": {"ctd": args.provider, "ccta": args.provider, "judge": args.provider},
        "models": {"ctd": args.model, "ccta": args.model, "judge": args.model, "embedding_model": "all-MiniLM-L6-v2"},
    })
    LOGGER.info("Running StraTyper: %s", description)
    annotations = stratyper.run(print_progress=True)
    LOGGER.info("StraTyper finished: %d LLM requests in %.1f h, %d types",
                progress["calls"], (time.monotonic() - progress["started"]) / 3600, len(stratyper.get_semantic_types()))

    run = new_run(annotations, description=description)
    # A test (--no-apply) is stored but doesn't become the run in use, which the
    # worker applies to the datasets it indexes.
    save_run(get_storage_client(), run, make_latest=not args.no_apply)
    typed = sum(len(c) for c in run["datasets"].values())
    LOGGER.info("Stored run %s: %d types, %d of %d columns in %d datasets",
                run["run_id"], len(run["types"]), typed, columns, len(run["datasets"]))
    (work / FINISHED_MARKER).write_text(run["run_id"])

    if args.no_apply:
        return
    init_db()
    counts = apply_run(get_client(), run)
    LOGGER.info("Applied run %s: %d of %d datasets with semantic types, %d indexed again meanwhile",
                run["run_id"], counts["with_types"], counts["datasets"], counts["changed_meanwhile"])


if __name__ == "__main__":
    main()
