"""Catalog statistics: how many datasets are indexed, how big they are, and the
latest indexed ones.

Backs the frontend's "Dataset statistics" page, used to check that a dataset was
added to the index or updated after its source changed, and to see the sizes
of the datasets.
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

# Size ranges for the dataset size charts: [from, to) on the number of rows, of
# columns and on the size in bytes (`to` None: no upper limit). Rows and bytes
# span from a few to millions or billions, so their ranges grow by powers of ten.
ROW_RANGES = [(0, 100), (100, 1_000), (1_000, 10_000), (10_000, 100_000), (100_000, 1_000_000),
              (1_000_000, 10_000_000), (10_000_000, None)]
COLUMN_RANGES = [(1, 6), (6, 11), (11, 21), (21, 51), (51, 101), (101, 201), (201, None)]
BYTE_RANGES = [(0, 10**4), (10**4, 10**5), (10**5, 10**6), (10**6, 10**7), (10**7, 10**8), (10**8, 10**9),
               (10**9, None)]
SIZE_FIELDS = {
    "rows": ("row_count", ROW_RANGES),
    "columns": ("column_count", COLUMN_RANGES),
    "bytes": ("size_bytes", BYTE_RANGES),
}


def _size_aggregations() -> dict:
    aggs = {}
    for name, (field, ranges) in SIZE_FIELDS.items():
        aggs[f"{name}_ranges"] = {
            "range": {
                "field": field,
                "ranges": [{"from": low, **({"to": high} if high is not None else {})} for low, high in ranges],
            }
        }
        aggs[f"{name}_median"] = {"percentiles": {"field": field, "percents": [50]}}
        aggs[f"{name}_missing"] = {"missing": {"field": field}}
    return aggs


def _sizes(aggregations: dict) -> dict:
    """Datasets per size range, the median and the datasets without the value,
    for rows, columns and bytes."""
    sizes = {}
    for name in SIZE_FIELDS:
        buckets = aggregations.get(f"{name}_ranges", {}).get("buckets", [])
        median = next(iter((aggregations.get(f"{name}_median", {}).get("values") or {}).values()), None)
        sizes[name] = {
            "ranges": [
                {
                    "from": int(b["from"]) if b.get("from") is not None else None,
                    "to": int(b["to"]) if b.get("to") is not None else None,
                    "datasets": b.get("doc_count", 0),
                }
                for b in buckets
            ],
            "median": round(median) if isinstance(median, (int, float)) else None,
            "unknown": aggregations.get(f"{name}_missing", {}).get("doc_count", 0),
        }
    return sizes


@router.get("/api/v1/statistics")
async def get_statistics(
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0, le=10_000),
):
    """Dataset counts (total and per portal), dataset sizes (`sizes`: the datasets
    per range of rows, of columns and of bytes, `[from, to)`, with the median
    and the datasets whose size is unknown), and the datasets most recently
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
                "aggs": {"portals": {"terms": {"field": "domain", "size": 200}}, **_size_aggregations()},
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

    aggregations = response.get("aggregations", {})
    buckets = aggregations.get("portals", {}).get("buckets", [])
    return {
        "total": response.get("hits", {}).get("total", {}).get("value", 0),
        "portals": [{"domain": b["key"], "dataset_count": b["doc_count"]} for b in buckets],
        "sizes": _sizes(aggregations),
        "datasets": datasets,
    }
