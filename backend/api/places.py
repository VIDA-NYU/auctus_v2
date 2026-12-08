"""Find a place by name, for the Spatial filter (e.g. "New York" -> its bounding box).

Names are looked up with OpenStreetMap's Nominatim geocoder. The public server's
usage policy (https://operations.osmfoundation.org/policies/nominatim/) asks for
at most one request per second, an identifying User-Agent, cached results and
no search-as-you-type, so this endpoint:

- sends at most one request per second (further requests wait their turn);
- caches answers in memory;
- is meant to be called when the user submits a search, not on every key.

Set ``NOMINATIM_URL`` to use another Nominatim server (e.g. a self-hosted one).
"""

from __future__ import annotations

import asyncio
import logging
import os
import time
from collections import OrderedDict
from typing import Any

import httpx
from fastapi import APIRouter, HTTPException, Query

router = APIRouter()
logger = logging.getLogger(__name__)

NOMINATIM_URL = os.getenv("NOMINATIM_URL", "https://nominatim.openstreetmap.org").rstrip("/")
NOMINATIM_USER_AGENT = os.getenv(
    "NOMINATIM_USER_AGENT", "Auctus/2 (+https://github.com/VIDA-NYU/auctus_v2)"
)
MIN_SECONDS_BETWEEN_REQUESTS = 1.0
REQUEST_TIMEOUT_SECONDS = 10.0
CACHE_SIZE = 1000
CACHE_SECONDS = 7 * 24 * 3600

_cache: OrderedDict[str, tuple[float, list[dict[str, Any]]]] = OrderedDict()
_lock = asyncio.Lock()
_last_request_at = 0.0


def _cache_get(key: str) -> list[dict[str, Any]] | None:
    entry = _cache.get(key)
    if entry is None:
        return None
    stored_at, places = entry
    if time.monotonic() - stored_at > CACHE_SECONDS:
        del _cache[key]
        return None
    _cache.move_to_end(key)
    return places


def _cache_put(key: str, places: list[dict[str, Any]]) -> None:
    _cache[key] = (time.monotonic(), places)
    _cache.move_to_end(key)
    while len(_cache) > CACHE_SIZE:
        _cache.popitem(last=False)


def _to_place(item: dict[str, Any]) -> dict[str, Any] | None:
    """One Nominatim result as {name, label, type, bbox}, or None if it has no area."""
    try:
        south, north, west, east = (float(v) for v in item["boundingbox"])
    except (KeyError, TypeError, ValueError):
        return None
    if not (-90 <= south <= north <= 90 and -180 <= west <= east <= 180):
        return None
    label = str(item.get("display_name") or "")
    return {
        "name": str(item.get("name") or label.split(",")[0]),
        "label": label,
        "type": str(item.get("addresstype") or item.get("type") or ""),
        "bbox": [west, south, east, north],
    }


async def _nominatim_search(query: str, limit: int) -> list[dict[str, Any]]:
    global _last_request_at
    async with _lock:
        wait = MIN_SECONDS_BETWEEN_REQUESTS - (time.monotonic() - _last_request_at)
        if wait > 0:
            await asyncio.sleep(wait)
        try:
            async with httpx.AsyncClient(
                timeout=REQUEST_TIMEOUT_SECONDS,
                headers={"User-Agent": NOMINATIM_USER_AGENT},
            ) as client:
                response = await client.get(
                    f"{NOMINATIM_URL}/search",
                    params={"q": query, "format": "jsonv2", "limit": limit, "accept-language": "en"},
                )
        finally:
            _last_request_at = time.monotonic()
    response.raise_for_status()
    results = response.json()
    if not isinstance(results, list):
        return []
    return [place for place in (_to_place(r) for r in results if isinstance(r, dict)) if place]


@router.get("/api/v1/places")
async def find_places(
    q: str = Query(..., min_length=2, max_length=200, description="Place name, e.g. 'New York'"),
    limit: int = Query(5, ge=1, le=10, description="Maximum number of places to return"),
) -> dict[str, list[dict[str, Any]]]:
    """Places matching a name, best match first, each with its bounding box.

    Returns:
        `{"places": [{"name", "label", "type", "bbox"}]}`. `bbox` is `[min_lon, min_lat, max_lon, max_lat]` (the format of the search API's `bbox` filter) and `label` is the full name, e.g. "New York, United States".
    """
    query = " ".join(q.split())
    key = f"{limit}:{query.lower()}"
    places = _cache_get(key)
    if places is None:
        try:
            places = await _nominatim_search(query, limit)
        except httpx.HTTPError as exc:
            logger.warning("Place lookup failed for %r: %s", query, exc)
            raise HTTPException(status_code=502, detail="Place lookup is unavailable right now")
        _cache_put(key, places)
    return {"places": places}
