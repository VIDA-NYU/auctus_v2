"""Find places by name, for the Spatial filter (e.g. "new" -> New York, New Jersey, ...).

Names are looked up with Photon (https://photon.komoot.io), an OpenStreetMap
geocoder built for search-as-you-type, so the frontend can suggest places while
the user types. (Nominatim, used before, forbids autocomplete on its public
server.) Only areas are returned (countries, states, counties, cities,
districts, localities), each with its bounding box. Streets and buildings are
left out.

The public Photon server is free under fair use, so this endpoint:

- caches answers in memory (popular prefixes like "new" are fetched once);
- spaces out requests to Photon (at most ``MAX_REQUESTS_PER_SECOND``);
- identifies itself with a User-Agent.

Set ``PHOTON_URL`` to use another Photon server (e.g. a self-hosted one).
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

PHOTON_URL = os.getenv("PHOTON_URL", "https://photon.komoot.io").rstrip("/")
PLACES_USER_AGENT = os.getenv("PLACES_USER_AGENT", "Auctus/2 (+https://github.com/VIDA-NYU/auctus_v2)")
# Photon layers that are areas (https://github.com/komoot/photon#filter-results-by-layer).
AREA_LAYERS = ("country", "state", "county", "city", "district", "locality")
MAX_REQUESTS_PER_SECOND = 5
REQUEST_TIMEOUT_SECONDS = 10.0
CACHE_SIZE = 5000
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


def _to_place(feature: dict[str, Any]) -> dict[str, Any] | None:
    """One Photon feature as {name, label, type, bbox}, or None if it has no usable area."""
    props = feature.get("properties")
    if not isinstance(props, dict) or not props.get("name"):
        return None
    try:
        # Photon's extent is [min_lon, max_lat, max_lon, min_lat].
        west, north, east, south = (float(v) for v in props["extent"])
    except (KeyError, TypeError, ValueError):
        return None
    if not (-90 <= south <= north <= 90 and -180 <= west <= east <= 180):
        return None

    name = str(props["name"])
    parts = [name]
    for key in ("county", "state", "country"):
        value = props.get(key)
        if value and str(value) not in parts:
            parts.append(str(value))
    return {
        "name": name,
        "label": ", ".join(parts),
        "type": str(props.get("type") or props.get("osm_value") or ""),
        "bbox": [west, south, east, north],
    }


async def _photon_search(query: str, limit: int) -> list[dict[str, Any]]:
    global _last_request_at
    async with _lock:
        wait = 1.0 / MAX_REQUESTS_PER_SECOND - (time.monotonic() - _last_request_at)
        if wait > 0:
            await asyncio.sleep(wait)
        try:
            async with httpx.AsyncClient(
                timeout=REQUEST_TIMEOUT_SECONDS,
                headers={"User-Agent": PLACES_USER_AGENT},
            ) as client:
                response = await client.get(
                    f"{PHOTON_URL}/api/",
                    params=[("q", query), ("limit", str(limit)), ("lang", "en")]
                    + [("layer", layer) for layer in AREA_LAYERS],
                )
        finally:
            _last_request_at = time.monotonic()
    response.raise_for_status()
    features = response.json().get("features")
    if not isinstance(features, list):
        return []
    places = [place for place in (_to_place(f) for f in features if isinstance(f, dict)) if place]
    # The same area can come back twice (e.g. a city mapped as a node and a boundary).
    unique: dict[tuple[str, tuple[float, ...]], dict[str, Any]] = {}
    for place in places:
        unique.setdefault((place["label"], tuple(round(v, 3) for v in place["bbox"])), place)
    return list(unique.values())


@router.get("/api/v1/places")
async def find_places(
    q: str = Query(..., min_length=2, max_length=200, description="Place name or its beginning, e.g. 'new'"),
    limit: int = Query(6, ge=1, le=10, description="Maximum number of places to return"),
) -> dict[str, list[dict[str, Any]]]:
    """Places matching a name or its beginning, best match first, each with its bounding box.

    Meant to be called as the user types (debounced by the frontend).

    Returns:
        `{"places": [{"name", "label", "type", "bbox"}]}`. `bbox` is `[min_lon, min_lat, max_lon, max_lat]` (the format of the search API's `bbox` filter) and `label` is the full name, e.g. "Brooklyn, New York, United States".
    """
    try:
        places = await lookup_places(q, limit)
    except (httpx.HTTPError, ValueError) as exc:
        logger.warning("Place lookup failed for %r: %s", q, exc)
        raise HTTPException(status_code=502, detail="Place lookup is unavailable right now")
    return {"places": places}


async def lookup_places(q: str, limit: int = 6) -> list[dict[str, Any]]:
    """Places matching `q` (see find_places), from the cache or Photon.

    Raises httpx.HTTPError or ValueError when Photon can't be reached or
    answers with something unusable.
    """
    query = " ".join(q.split())
    key = f"{limit}:{query.lower()}"
    places = _cache_get(key)
    if places is None:
        places = await _photon_search(query, limit)
        _cache_put(key, places)
    return places
