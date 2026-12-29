"""Find places by name, for the Spatial filter (e.g. "new" -> New York, New Jersey, ...).

Also finds the place a search names (find_named_place, used by interpret.py).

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
import re
import time
from collections import OrderedDict
from typing import Any

import httpx
from fastapi import APIRouter, HTTPException, Query

from storage.opensearch_client import AUCTUS_INDEX_NAME, get_client

router = APIRouter()
logger = logging.getLogger(__name__)

PHOTON_URL = os.getenv("PHOTON_URL", "https://photon.komoot.io").rstrip("/")
PLACES_USER_AGENT = os.getenv("PLACES_USER_AGENT", "Auctus/2 (+https://github.com/VIDA-NYU/auctus_v2)")
# Photon layers that are areas (https://github.com/komoot/photon#filter-results-by-layer).
AREA_LAYERS = ("country", "state", "county", "city", "district", "locality")
# Areas that Photon doesn't put in those layers, but people name in a search.
OTHER_AREA_TAGS = ("leisure:park", "place:island")
# A name in a search is only used as a filter when at least this share of the
# datasets with a known place have data there. Otherwise it stays in the text.
MIN_DATASET_SHARE = 0.05
# Words for kinds of areas, not areas: "by county" is no place to filter by.
AREA_KINDS = {
    "county", "counties", "state", "states", "city", "cities", "borough", "boroughs", "district", "districts",
    "neighborhood", "neighborhoods", "neighbourhood", "zip", "zipcode", "zipcodes", "area", "areas", "region",
    "regions", "country", "countries", "town", "towns", "block", "blocks", "tract", "tracts", "community", "ward",
}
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


def _box_around(feature: dict[str, Any]) -> tuple[float, float, float, float] | None:
    """A box of about 1.3 km each way around a neighborhood mapped only as a point.

    Most New York neighborhoods (Harlem, Astoria) are; without a box they were
    dropped, and a place of the same name elsewhere was used.
    """
    props = feature["properties"]
    other_area = f"{props.get('osm_key')}:{props.get('osm_value')}" in OTHER_AREA_TAGS
    if props.get("type") not in ("district", "locality") and not other_area:
        return None
    try:
        lon, lat = (float(v) for v in feature["geometry"]["coordinates"])
    except (KeyError, TypeError, ValueError):
        return None
    return lon - 0.016, lat - 0.012, lon + 0.016, lat + 0.012


def _to_place(feature: dict[str, Any]) -> dict[str, Any] | None:
    """One Photon feature as {name, label, type, bbox}, or None if it has no usable area."""
    props = feature.get("properties")
    if not isinstance(props, dict) or not props.get("name"):
        return None
    try:
        # Photon's extent is [min_lon, max_lat, max_lon, min_lat].
        west, north, east, south = (float(v) for v in props["extent"])
    except (KeyError, TypeError, ValueError):
        box = _box_around(feature)
        if box is None:
            return None
        west, south, east, north = box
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


async def _photon_search(query: str, limit: int, only: list[tuple[str, str]]) -> list[dict[str, Any]]:
    global _last_request_at
    # Only the starts are spaced out: find_named_place asks twice about one name.
    async with _lock:
        wait = 1.0 / MAX_REQUESTS_PER_SECOND - (time.monotonic() - _last_request_at)
        if wait > 0:
            await asyncio.sleep(wait)
        _last_request_at = time.monotonic()
    async with httpx.AsyncClient(
        timeout=REQUEST_TIMEOUT_SECONDS, headers={"User-Agent": PLACES_USER_AGENT}
    ) as client:
        response = await client.get(
            f"{PHOTON_URL}/api/", params=[("q", query), ("limit", str(limit)), ("lang", "en")] + only
        )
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
        places = await _photon_search(query, limit, [("layer", layer) for layer in AREA_LAYERS])
        _cache_put(key, places)
    return places


def _plain_name(name: str) -> str:
    """The name without "the" and kinds of areas: "The Bronx", "Bronx County" -> "bronx"."""
    words = [word for word in re.findall(r"[a-z0-9]+", name.lower()) if word != "the"]
    return " ".join([word for word in words if word not in AREA_KINDS] or words)


def _count_datasets(places: list[dict[str, Any]]) -> tuple[list[int], int]:
    """How many datasets have data in each place, and how many have a known place at all."""
    queries: list[dict[str, Any]] = [{"exists": {"field": "spatial_coverage.areas"}}]
    for place in places:
        west, south, east, north = place["bbox"]
        shape = {"type": "envelope", "coordinates": [[west, north], [east, south]]}
        queries.append({"geo_shape": {"spatial_coverage.areas": {"shape": shape, "relation": "intersects"}}})
    body: list[dict[str, Any]] = []
    for query in queries:
        body += [{"index": AUCTUS_INDEX_NAME}, {"size": 0, "track_total_hits": True, "query": query}]
    answers = get_client().msearch(body=body)["responses"]
    total, *counts = [answer.get("hits", {}).get("total", {}).get("value", 0) for answer in answers]
    return counts, total


async def find_named_place(name: str) -> dict[str, Any] | None:
    """The place a search means by `name`, or None when the catalog has little data there.

    Many places share a name. Among the areas, parks and islands with exactly this
    name, take the one where the most datasets have data: "Central Park" is the one
    in Manhattan in a catalog of New York data, and not a town in Washington. When
    several have about as many (Sunset Park, a neighborhood and a park in it), a
    city or neighborhood goes before a park, then Photon's best match.

    Raises when Photon or OpenSearch can't be reached.
    """
    query = " ".join(name.split())
    key = f"named:{query.lower()}"
    found = _cache_get(key)
    if found is None:
        areas, others = await asyncio.gather(
            _photon_search(query, 20, [("layer", layer) for layer in AREA_LAYERS]),
            _photon_search(query, 20, [("osm_tag", tag) for tag in OTHER_AREA_TAGS]),
        )
        found = [place for place in areas + others if _plain_name(place["name"]) == _plain_name(query)]
        _cache_put(key, found)
    if not found:
        return None
    counts, total = await asyncio.to_thread(_count_datasets, found)
    most = max(counts)
    if most == 0 or most < MIN_DATASET_SHARE * total:
        return None
    # `found` has the areas first, each group in Photon's order.
    return next(place for place, count in zip(found, counts) if count >= 0.8 * most)
