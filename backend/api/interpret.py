"""Understand a natural-language search ("taxi trips in Brooklyn since 2020 with
coordinates") as a topic plus the search filters we already have.

An LLM reads the query once and fills a fixed format: the topic, which the keyword and semantic search use, and
values for the existing filters (data types, temporal range, source, and a
place name). The place name is turned into a bounding box by the place lookup
used by the Spatial filter, so the LLM never produces coordinates. Everything
the LLM returns is checked against what the filters accept; anything else is
dropped.

The LLM is the NYU Portkey gateway (like AutoDDG). If it fails (no key, an
invalid key, an outage, a timeout), a backup model on any OpenAI-compatible
server is used instead when ``QUERY_FALLBACK_URL`` is set, e.g. a free Qwen
model on Ollama. After a Portkey failure, Portkey is skipped for
``PORTKEY_RETRY_SECONDS``, so searches don't wait on it while it is down.

The frontend calls this before searching, shows the result under the search box
and sets the filters, so the user sees and can change what was understood.
Short keyword queries ("taxi") skip the LLM. If the LLM is unavailable, the
query is searched as typed.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import time
from collections import OrderedDict
from datetime import date
from typing import Any

import httpx
from fastapi import APIRouter
from pydantic import BaseModel, Field

from api.places import AREA_KINDS, find_named_place
from providers import get_provider
from storage.opensearch_client import AUCTUS_INDEX_NAME, get_client

router = APIRouter()
logger = logging.getLogger(__name__)

try:
    from portkey_ai import Portkey
except Exception:  # pragma: no cover - runtime
    Portkey = None

PORTKEY_BASE_URL = os.getenv("PORTKEY_BASE_URL", "https://ai-gateway.apps.cloud.rt.nyu.edu/v1/")
QUERY_MODEL = os.getenv("QUERY_MODEL") or os.getenv("AUTODDG_MODEL", "@vertexai/gemini-2.5-flash")
REQUEST_TIMEOUT_SECONDS = 15
# Backup LLM, used when Portkey fails: any OpenAI-compatible server
# (e.g. Ollama: http://ollama:11434/v1). Unset: no backup.
QUERY_FALLBACK_URL = os.getenv("QUERY_FALLBACK_URL", "").rstrip("/")
QUERY_FALLBACK_MODEL = os.getenv("QUERY_FALLBACK_MODEL", "qwen2.5:7b")
QUERY_FALLBACK_API_KEY = os.getenv("QUERY_FALLBACK_API_KEY", "")
# A local model can be slow, especially on its first call (it loads the model).
FALLBACK_TIMEOUT_SECONDS = float(os.getenv("QUERY_FALLBACK_TIMEOUT", "60"))
# After a Portkey failure, use only the backup for this long.
PORTKEY_RETRY_SECONDS = float(os.getenv("PORTKEY_RETRY_SECONDS", "300"))
CACHE_SIZE = 2000
CACHE_SECONDS = 24 * 3600
SOURCES_CACHE_SECONDS = 600

# The values the Data Types filter accepts.
DATA_TYPES = ("spatial", "temporal", "numerical", "categorical")

# Queries worth sending to the LLM: four words or more, a year, or a word that
# usually introduces a place, a time or a kind of data. Others ("taxi",
# "restaurant inspections") are searched as typed.
_MIN_WORDS = 4
_YEAR = re.compile(r"\b(19|20)\d\d\b")
_CONSTRAINT_WORDS = {"in", "near", "around", "since", "before", "after", "between", "during", "from", "with", "per", "by"}

SYSTEM_PROMPT = """You turn a dataset search query into a topic and search filters.

Reply with only a JSON object with these keys:
- "topic": the subject to search for, in a few words (for example "taxi trips"), without the place, the dates, the kind of data, the source, or filler such as "datasets about" or "I need". Keep every subject word of the query. Use "" only when the query has no subject at all ("datasets in Brooklyn").
- "place": the name of a geographic area the data must cover, as written in the query (for example "Brooklyn"), or null.
- "temporal_start": the first date the data must cover, as YYYY-MM-DD, or null.
- "temporal_end": the last date the data must cover, as YYYY-MM-DD, or null.
- "types": kinds of data the query explicitly asks the datasets to contain, from {types}; usually []. Use "spatial" only for words like coordinates, locations, addresses or map; "temporal" only for words like dates, timestamps, over time or time series; "numerical" only for words like numbers, numeric or statistics; "categorical" only for words like categories. Never infer a type from the subject: salaries or counts are not a request for numerical data.
- "source": web addresses of the portals the query names, from this list (address, then the portal's name): {sources}; [] if none is named. Only when the query names a portal ("Chicago data portal", "NYC Open Data", "the health portal"); then put it here and not in "place". A city or area alone ("in Chicago") is a place, not a source.

Dates: "since 2020" -> temporal_start 2020-01-01; "before 2015" -> temporal_end 2014-12-31; "in 2019" or "during 2019" -> 2019-01-01 to 2019-12-31; "last year" -> {last_year}-01-01 to {last_year}-12-31 (today is {today}).

Examples:
"restaurant inspection results in Queens during 2019" -> {{"topic": "restaurant inspection results", "place": "Queens", "temporal_start": "2019-01-01", "temporal_end": "2019-12-31", "types": [], "source": []}}
"building permits issued before 2015 with addresses" -> {{"topic": "building permits", "place": null, "temporal_start": null, "temporal_end": "2014-12-31", "types": ["spatial"], "source": []}}
"city employee salaries from the Chicago data portal" -> {{"topic": "city employee salaries", "place": null, "temporal_start": null, "temporal_end": null, "types": [], "source": ["data.cityofchicago.org"]}}
"crime reports in Chicago" -> {{"topic": "crime reports", "place": "Chicago", "temporal_start": null, "temporal_end": null, "types": [], "source": []}}
"""


class InterpretRequest(BaseModel):
    query: str = Field(..., min_length=1, max_length=500)


def needs_interpretation(query: str) -> bool:
    words = query.lower().split()
    if len(words) >= _MIN_WORDS or _YEAR.search(query):
        return True
    return len(words) >= 2 and any(w in _CONSTRAINT_WORDS for w in words)


# ---------------------------------------------------------------------------
# LLM call
# ---------------------------------------------------------------------------

_portkey_client = None
_portkey_skip_until = 0.0


def _get_portkey_client():
    global _portkey_client
    if _portkey_client is None:
        api_key = os.getenv("PORTKEY_API_KEY")
        if Portkey is None or not api_key:
            return None
        _portkey_client = Portkey(base_url=PORTKEY_BASE_URL, api_key=api_key, request_timeout=REQUEST_TIMEOUT_SECONDS)
    return _portkey_client


def _sources_text(sources: list[tuple[str, str | None]]) -> str:
    """ "data.cityofnewyork.us" (NYC Open Data), "data.cityofchicago.org", ..."""
    return ", ".join(f'"{domain}" ({name})' if name else f'"{domain}"' for domain, name in sources)


def _messages(query: str, sources: list[tuple[str, str | None]]) -> list[dict[str, str]]:
    system = SYSTEM_PROMPT.format(
        types=json.dumps(list(DATA_TYPES)),
        sources=_sources_text(sources),
        today=date.today().isoformat(),
        last_year=date.today().year - 1,
    )
    return [{"role": "system", "content": system}, {"role": "user", "content": query}]


def _call_portkey(client, messages: list[dict[str, str]]) -> str:
    completion = client.chat.completions.create(model=QUERY_MODEL, temperature=0, max_tokens=300, messages=messages)
    return completion.choices[0].message.content


def _call_fallback(
    messages: list[dict[str, str]],
    max_tokens: int = 300,
    timeout: float = FALLBACK_TIMEOUT_SECONDS,
    json_object: bool = True,
) -> str:
    headers = {"Authorization": f"Bearer {QUERY_FALLBACK_API_KEY}"} if QUERY_FALLBACK_API_KEY else {}
    response = httpx.post(
        f"{QUERY_FALLBACK_URL}/chat/completions",
        headers=headers,
        timeout=timeout,
        json={
            "model": QUERY_FALLBACK_MODEL,
            "temperature": 0,
            "max_tokens": max_tokens,
            "messages": messages,
            # Ollama and most OpenAI-compatible servers then answer with JSON only.
            **({"response_format": {"type": "json_object"}} if json_object else {}),
        },
    )
    response.raise_for_status()
    return response.json()["choices"][0]["message"]["content"]


def ask_llm(system: str, user: str, max_tokens: int, timeout: float, model: str) -> str:
    """One short answer, for search_words.py and rerank.py: from Portkey, else from
    the backup, like _call_llm. Raises when neither is configured or both fail.
    `timeout` (seconds) is for the backup; Portkey has the client's own."""
    global _portkey_skip_until
    messages = [{"role": "system", "content": system}, {"role": "user", "content": user}]
    client = _get_portkey_client()
    if client is not None and time.monotonic() >= _portkey_skip_until:
        try:
            completion = client.chat.completions.create(
                model=model,
                temperature=0,
                max_tokens=max_tokens,
                thinking={"type": "enabled", "budget_tokens": 0},
                messages=messages,
            )
            return completion.choices[0].message.content or ""
        except Exception as exc:
            _portkey_skip_until = time.monotonic() + PORTKEY_RETRY_SECONDS
            if not QUERY_FALLBACK_URL:
                raise
            logger.warning("Portkey failed for a search (%s); using the backup LLM", exc)
    if not QUERY_FALLBACK_URL:
        raise RuntimeError("no LLM available for searches")
    return _call_fallback(messages, max_tokens, timeout, json_object=False) or ""


def _call_llm(query: str, sources: list[tuple[str, str | None]]) -> str | None:
    """The LLM's raw answer for `query`: from Portkey, else from the backup.

    Returns None when neither is configured; raises the last error when every
    configured one failed.
    """
    global _portkey_skip_until
    messages = _messages(query, sources)
    error: Exception | None = None

    client = _get_portkey_client()
    if client is not None and time.monotonic() >= _portkey_skip_until:
        try:
            return _call_portkey(client, messages)
        except Exception as exc:
            error = exc
            _portkey_skip_until = time.monotonic() + PORTKEY_RETRY_SECONDS
            logger.warning(
                "Portkey failed for query interpretation (%s); using %s for the next %ds",
                exc,
                "the backup LLM" if QUERY_FALLBACK_URL else "no LLM",
                PORTKEY_RETRY_SECONDS,
            )

    if QUERY_FALLBACK_URL:
        try:
            return _call_fallback(messages)
        except Exception as exc:
            logger.warning("Backup LLM failed for query interpretation: %s", exc)
            error = exc

    if error is not None:
        raise error
    return None


def _parse_json(text: str) -> dict[str, Any] | None:
    """The first JSON object in the LLM's answer (it may wrap it in a code block)."""
    start, end = text.find("{"), text.rfind("}")
    if start == -1 or end <= start:
        return None
    try:
        value = json.loads(text[start : end + 1])
    except ValueError:
        return None
    return value if isinstance(value, dict) else None


# ---------------------------------------------------------------------------
# Checking the answer
# ---------------------------------------------------------------------------


def _iso_date(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    try:
        return date.fromisoformat(value.strip()[:10]).isoformat()
    except ValueError:
        return None


# Words that ask for a kind of data. A data type the LLM returns is kept only
# when the query has one of its words: smaller models tend to add types from
# the subject ("salaries" -> numerical).
_TYPE_WORDS = {
    "spatial": {"coordinate", "coordinates", "latitude", "longitude", "lat", "lon", "lng", "location", "locations",
                "address", "addresses", "map", "maps", "mapped", "geographic", "geolocated", "geocoded", "gps", "spatial"},
    "temporal": {"date", "dates", "dated", "time", "times", "timestamp", "timestamps", "timeline", "temporal",
                 "daily", "weekly", "monthly", "yearly", "hourly"},
    "numerical": {"numeric", "numerical", "number", "numbers", "statistics", "statistical", "quantitative"},
    "categorical": {"category", "categories", "categorical"},
}

# Words that are not a subject: what's left of a query without them, its place
# and its dates is the subject.
_NOT_SUBJECT = {
    "a", "an", "the", "of", "for", "about", "on", "in", "at", "near", "around", "since", "before", "after", "between",
    "during", "from", "with", "without", "and", "or", "to", "by", "per", "over", "all", "any", "some", "that", "which",
    "i", "we", "me", "my", "need", "want", "looking", "look", "find", "show", "get", "give", "search", "searching",
    "data", "dataset", "datasets", "table", "tables", "info", "information", "records", "record", "please",
    "year", "years", "month", "months", "day", "days", "last", "this", "recent", "recently", "until", "till",
    "january", "february", "march", "april", "may", "june", "july", "august", "september", "october",
    "november", "december", "portal", "open",
} | set().union(*_TYPE_WORDS.values())


# Short names of cities whose portal may be the source ("NYC Open Data").
_CITY_ALIASES = {"nyc": "new york", "new york city": "new york"}


def _names_portal(query: str) -> bool:
    """Whether the query names a data portal ("Chicago data portal", "NYC Open Data")."""
    text = query.lower()
    return "portal" in text or "open data" in text or bool(re.search(r"\b[a-z0-9-]+\.(?:gov|org|us|com|net)\b", text))


def _has_subject(query: str, place: str | None) -> bool:
    """Whether the query names something to search for besides its filters."""
    place_words = set(_words(place or "").split())
    for word in _words(query).split():
        if word in _NOT_SUBJECT or word in place_words or word.isdigit():
            continue
        return True
    return False


def _clean(answer: dict[str, Any], query: str, sources: list[str]) -> dict[str, Any]:
    """Keep only what the filters accept. Returns {topic, place_name, filters}."""
    query_words = set(_words(query).split())

    types = answer.get("types") if isinstance(answer.get("types"), list) else []
    types = [t for t in DATA_TYPES if t in {str(x).lower() for x in types} and _TYPE_WORDS[t] & query_words]

    named = answer.get("source") if isinstance(answer.get("source"), list) else []
    source = [s for s in sources if s in {str(x).lower() for x in named}]
    # A source only when the query names a portal: models tend to turn a city
    # ("crime reports in Chicago") into that city's portal.
    if source and not _names_portal(query):
        source = []

    start, end = _iso_date(answer.get("temporal_start")), _iso_date(answer.get("temporal_end"))
    if start and end and start > end:
        start, end = None, None

    place = answer.get("place")
    place = " ".join(place.split())[:100] if isinstance(place, str) and place.strip() else None
    if place and set(_words(place).split()) <= AREA_KINDS:
        place = None  # "by county", "by state"
    # "Chicago data portal", "NYC Open Data": the city names the source, not an area.
    if place:
        city = _CITY_ALIASES.get(_words(place), _words(place)).replace(" ", "")
        if any(city in s.replace(".", "") for s in source):
            place = None

    topic = answer.get("topic")
    topic = " ".join(topic.split())[:200] if isinstance(topic, str) else query
    # An empty topic would search by filters only; if the query does name a
    # subject the LLM dropped, search the query as typed (with the filters).
    if not topic and _has_subject(query, place):
        topic = query
    # A topic of only filler ("datasets with addresses") is no subject either.
    elif topic and not _has_subject(topic, place):
        topic = ""

    filters: dict[str, Any] = {}
    if types:
        filters["types"] = types
    if source:
        filters["source"] = source
    if start:
        filters["temporal_start"] = start
    if end:
        filters["temporal_end"] = end
    return {"topic": topic, "place_name": place, "filters": filters}


def _words(text: str) -> str:
    return " ".join(re.findall(r"[a-z0-9]+", text.lower()))


# ---------------------------------------------------------------------------
# Sources the query can name: the portals in the index
# ---------------------------------------------------------------------------

_sources: tuple[float, list[tuple[str, str]]] = (0.0, [])
# Portal names by domain: (looked up at, name or None).
_portal_names: dict[str, tuple[float, str | None]] = {}
PORTAL_NAME_SECONDS = 24 * 3600
PORTAL_NAME_RETRY_SECONDS = 600


def _domains_in_index() -> list[tuple[str, str]]:
    """(domain, provider) of every portal with datasets in the index."""
    global _sources
    fetched_at, sources = _sources
    if sources and time.monotonic() - fetched_at < SOURCES_CACHE_SECONDS:
        return sources
    try:
        response = get_client().search(
            index=AUCTUS_INDEX_NAME,
            body={
                "size": 0,
                "aggs": {
                    "domains": {
                        "terms": {"field": "domain", "size": 200},
                        "aggs": {"provider": {"terms": {"field": "provider", "size": 1}}},
                    }
                },
            },
        )
        sources = [
            (b["key"], next((p["key"] for p in b["provider"]["buckets"]), "socrata"))
            for b in response["aggregations"]["domains"]["buckets"]
        ]
        _sources = (time.monotonic(), sources)
    except Exception as exc:
        logger.warning("Could not list sources for query interpretation: %s", exc)
    return sources


async def _portal_name(domain: str, provider_name: str) -> str | None:
    looked_up = _portal_names.get(domain)
    if looked_up:
        at, name = looked_up
        if time.monotonic() - at < (PORTAL_NAME_SECONDS if name else PORTAL_NAME_RETRY_SECONDS):
            return name
    name = None
    provider = get_provider(provider_name)
    if provider is not None:
        try:
            name = await provider.portal_name(domain, timeout_seconds=5.0)
        except Exception as exc:
            logger.info("No portal name for %s: %s", domain, exc)
    _portal_names[domain] = (time.monotonic(), name)
    return name


async def _known_sources() -> list[tuple[str, str | None]]:
    """(domain, portal name or None) of the sources a query can name."""
    domains = await asyncio.to_thread(_domains_in_index)
    names = await asyncio.gather(*(_portal_name(domain, provider) for domain, provider in domains))
    return [(domain, name) for (domain, _), name in zip(domains, names)]


# ---------------------------------------------------------------------------
# Endpoint
# ---------------------------------------------------------------------------

_cache: OrderedDict[str, tuple[float, dict[str, Any]]] = OrderedDict()


def _not_interpreted(query: str, reason: str) -> dict[str, Any]:
    return {"interpreted": False, "reason": reason, "topic": query, "filters": {}, "place": None}


@router.post("/api/v1/interpret")
async def interpret(req: InterpretRequest) -> dict[str, Any]:
    """A natural-language query as a topic and search filters.

    Returns:
        `{"interpreted", "reason", "topic", "filters", "place"}`:

        - `interpreted`: false when the query was left as typed; `reason` says
          why ("short", "unavailable", "unreadable"), and `topic` is the query.
        - `topic`: the text to search for ("" for filters only).
        - `filters`: values for the search API's filters, only those the query
          asks for: `types`, `source`, `temporal_start`, `temporal_end`, `bbox`.
        - `place`: `{"name", "label"}` of the area used for `bbox`, or null.
    """
    from api import search_words  # it imports this module

    query = " ".join(req.query.split())
    search_words.start(query)  # for the search that follows
    if not needs_interpretation(query):
        return _not_interpreted(query, "short")

    key = query.lower()
    cached = _cache.get(key)
    if cached and time.monotonic() - cached[0] < CACHE_SECONDS:
        _cache.move_to_end(key)
        return cached[1]

    sources = await _known_sources()
    try:
        raw = await asyncio.to_thread(_call_llm, query, sources)
    except Exception as exc:
        logger.warning("Query interpretation failed for %r: %s", query, exc)
        return _not_interpreted(query, "unavailable")
    if raw is None:
        return _not_interpreted(query, "unavailable")
    answer = _parse_json(raw)
    if answer is None:
        logger.warning("Unreadable query interpretation for %r: %.200s", query, raw)
        return _not_interpreted(query, "unreadable")

    cleaned = _clean(answer, query, [domain for domain, _ in sources])
    result = {"interpreted": True, "reason": None, "topic": cleaned["topic"], "filters": cleaned["filters"], "place": None}

    if cleaned["place_name"]:
        # The place lookup doesn't know "NYC".
        name = _CITY_ALIASES.get(_words(cleaned["place_name"]), cleaned["place_name"])
        try:
            place = await find_named_place(name)
        except Exception as exc:
            logger.warning("Place lookup failed for %r: %s", name, exc)
            place = None
        if place:
            result["filters"]["bbox"] = place["bbox"]
            result["place"] = {"name": place["name"], "label": place["label"]}
        else:
            # An area we can't locate can't filter; keep it in the topic instead.
            result["topic"] = f"{result['topic']} {cleaned['place_name']}".strip()

    _cache[key] = (time.monotonic(), result)
    _cache.move_to_end(key)
    while len(_cache) > CACHE_SIZE:
        _cache.popitem(last=False)
    return result
