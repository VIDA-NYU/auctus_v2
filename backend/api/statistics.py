"""Catalog statistics: how many datasets are indexed, and the latest indexed ones.

Backs the frontend's "Dataset statistics" page, used to check that a dataset was
added to the index or updated after its source changed.
"""

from __future__ import annotations

import logging

from fastapi import APIRouter, HTTPException, Query

from storage.opensearch_client import AUCTUS_INDEX_NAME, get_client

router = APIRouter()
logger = logging.getLogger(__name__)

LIST_FIELDS = [
    "id",
    "title",
    "domain",
    "provider",
    "types",
    "landing_page_url",
    "indexed_at",
    "first_indexed_at",
    "source_updated_at",
    "row_count",
    "column_count",
]


@router.get("/api/v1/statistics")
async def get_statistics(
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0, le=10_000),
):
    """Dataset counts (total and per portal) and the datasets most recently
    indexed, newest first. Each dataset has `updated: true` when it was indexed
    again after it first entered the index. Datasets indexed before
    `indexed_at` existed come last, without a date."""
    try:
        response = get_client().search(
            index=AUCTUS_INDEX_NAME,
            body={
                "query": {"match_all": {}},
                "sort": [
                    {"indexed_at": {"order": "desc", "missing": "_last", "unmapped_type": "date"}},
                    {"id": {"order": "asc"}},
                ],
                "from": offset,
                "size": limit,
                "_source": LIST_FIELDS,
                "track_total_hits": True,
                "aggs": {"portals": {"terms": {"field": "domain", "size": 200}}},
            },
        )
    except Exception as exc:
        logger.warning("Statistics query failed: %s", exc)
        raise HTTPException(status_code=503, detail="The catalog index is not available") from exc

    datasets = []
    for hit in response.get("hits", {}).get("hits", []):
        source = hit.get("_source") or {}
        indexed_at = source.get("indexed_at")
        first_indexed_at = source.get("first_indexed_at")
        datasets.append(
            {
                **{field: source.get(field) for field in LIST_FIELDS},
                "id": source.get("id") or hit.get("_id"),
                "updated": bool(indexed_at and first_indexed_at and indexed_at != first_indexed_at),
            }
        )

    buckets = response.get("aggregations", {}).get("portals", {}).get("buckets", [])
    return {
        "total": response.get("hits", {}).get("total", {}).get("value", 0),
        "portals": [{"domain": b["key"], "dataset_count": b["doc_count"]} for b in buckets],
        "datasets": datasets,
    }
