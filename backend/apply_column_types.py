"""Store a StraTyper run and apply its semantic types to the search index.

The run replaces the previous one everywhere: datasets it has no types for lose
their old ones (see column_types.py). The worker adds the same run's types to
datasets it indexes from then on.

Run from backend/:

    # Store StraTyper's annotations as a new run and apply it
    python3 apply_column_types.py --import annotations.json --description "300 NYC datasets, qwen2.5:7b"

    # Apply the run in use again (e.g. after the index was recreated)
    python3 apply_column_types.py

    # Use an earlier run instead, or list the stored runs
    python3 apply_column_types.py --run 20261217T210000Z
    python3 apply_column_types.py --list

``annotations.json`` is what ``Stratyper.run()`` returns, as JSON:
{"<dataset id>.csv": {"<column name>": ["type", ...]}}.
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
from typing import Any

from column_types import COLUMN_TYPES_BUCKET_NAME, apply_column_types, load_run, new_run, save_run
from storage.minio_client import get_storage_client
from storage.opensearch_client import AUCTUS_INDEX_NAME, get_client, init_db

LOGGER = logging.getLogger("apply_column_types")
BATCH = 100


def apply_run(client: Any, run: dict[str, Any] | None) -> dict[str, int]:
    """Set the run's types on every dataset of the index. A dataset indexed again
    meanwhile is left as the worker indexed it (it applied the run in use)."""
    counts = {"datasets": 0, "with_types": 0, "updated": 0, "changed_meanwhile": 0}
    seen: set[str] = set()
    pending: list[dict[str, Any]] = []

    def flush() -> None:
        if not pending:
            return
        response = client.bulk(body=pending, refresh=False)
        for item in response.get("items", []):
            result = item.get("index", {})
            if result.get("status") == 409:
                counts["changed_meanwhile"] += 1
            elif result.get("error"):
                raise RuntimeError(f"Could not update dataset {result.get('_id')}: {result['error']}")
            else:
                counts["updated"] += 1
        pending.clear()

    page = client.search(
        index=AUCTUS_INDEX_NAME,
        scroll="5m",
        body={"size": BATCH, "query": {"match_all": {}}, "sort": ["_doc"], "seq_no_primary_term": True},
    )
    try:
        while page["hits"]["hits"]:
            for hit in page["hits"]["hits"]:
                document = hit["_source"]
                document.setdefault("id", hit["_id"])
                counts["datasets"] += 1
                seen.add(hit["_id"])
                changed = apply_column_types(document, run)
                counts["with_types"] += bool(document.get("stratyper_types"))
                if changed:
                    pending.append(
                        {
                            "index": {
                                "_index": AUCTUS_INDEX_NAME,
                                "_id": hit["_id"],
                                "if_seq_no": hit["_seq_no"],
                                "if_primary_term": hit["_primary_term"],
                            }
                        }
                    )
                    pending.append(document)
                    if len(pending) >= 2 * BATCH:
                        flush()
            page = client.scroll(scroll_id=page["_scroll_id"], scroll="5m")
        flush()
    finally:
        client.clear_scroll(scroll_id=page["_scroll_id"])
    client.indices.refresh(index=AUCTUS_INDEX_NAME)
    counts["not_in_index"] = len(set((run or {}).get("datasets", {})) - seen)
    return counts


def list_runs(storage_client: Any) -> None:
    latest = load_run(storage_client)
    names = sorted(
        o.object_name for o in storage_client.list_objects(COLUMN_TYPES_BUCKET_NAME, prefix="runs/")
    ) if storage_client.bucket_exists(COLUMN_TYPES_BUCKET_NAME) else []
    if not names:
        print("No StraTyper runs stored.")
    for name in names:
        run_id = name.removeprefix("runs/").removesuffix(".json")
        marker = " (in use)" if latest and latest.get("run_id") == run_id else ""
        print(f"{run_id}{marker}")


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--import", dest="import_path", help="StraTyper annotations (JSON) to store as a new run")
    group.add_argument("--run", help="a stored run to use instead of the one in use")
    group.add_argument("--list", action="store_true", help="list the stored runs")
    parser.add_argument("--description", default="", help="how the imported run was made")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    logging.getLogger("opensearch").setLevel(logging.WARNING)  # one line per request otherwise

    storage_client = get_storage_client()
    if args.list:
        list_runs(storage_client)
        return

    if args.import_path:
        with open(args.import_path, encoding="utf-8") as f:
            run = new_run(json.load(f), description=args.description)
        save_run(storage_client, run)
        LOGGER.info("Stored run %s: %d types, %d datasets", run["run_id"], len(run["types"]), len(run["datasets"]))
    elif args.run:
        run = load_run(storage_client, args.run)
        if run is None:
            sys.exit(f"No stored run {args.run} (see --list)")
        save_run(storage_client, run)  # it becomes the run in use
    else:
        run = load_run(storage_client)
        if run is None:
            sys.exit("No run in use: import one with --import")

    init_db()  # adds the semantic type fields to an existing index
    LOGGER.info("Applying run %s to %s ...", run["run_id"], AUCTUS_INDEX_NAME)
    counts = apply_run(get_client(), run)
    LOGGER.info(
        "%(datasets)d datasets: %(with_types)d with semantic types, %(updated)d updated, "
        "%(changed_meanwhile)d indexed again meanwhile (left as indexed), "
        "%(not_in_index)d datasets of the run not in the index",
        counts,
    )


if __name__ == "__main__":
    main()
