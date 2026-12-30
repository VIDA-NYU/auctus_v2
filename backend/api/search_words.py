"""Search words a matching dataset would use, from an LLM.

People and catalogs name things differently: "maximum occupancy for restaurants"
is answered by "DOB Certificate Of Occupancy", which shares almost no words with
it, so neither the keyword nor the semantic search puts it near the top. The LLM
(interpret.ask_llm; the numbers here are with Gemini Flash) gives up to six
short phrases, which are added to the query. On 151 real questions to NYC Open
Data, the dataset the city's staff pointed to was among the 50 that rerank.py
sees for 136 with them and 122 without.

The interpret endpoint starts this while it reads the query, so the search, which
comes right after, rarely waits. Without an LLM, on an error or after
``WORDS_TIMEOUT`` seconds, the search uses the query alone. About $0.0003 per new
question; answers are cached.
"""

from __future__ import annotations

import json
import logging
import os
import re
import threading
import time
from collections import OrderedDict
from concurrent.futures import Future, ThreadPoolExecutor

from api import interpret

logger = logging.getLogger(__name__)

WORDS_ENABLED = os.getenv("SEARCH_WORDS_ENABLED", "true").lower() == "true"
WORDS_TIMEOUT = float(os.getenv("SEARCH_WORDS_TIMEOUT", "3"))
MAX_WORDS = 6
CACHE_SIZE = 2000
CACHE_SECONDS = 24 * 3600
# After a failure, skip this step for a while so searches don't wait on an outage.
RETRY_SECONDS = 60

SYSTEM_PROMPT = """You help search a catalog of New York City government datasets. For the user's question, write up to 6 short search phrases (2 to 5 words) that the title or description of a dataset holding the answer would use: official names, the agency's own terms, synonyms, and the broader record type the answer is part of. No places, no dates. Reply with only a JSON list of strings."""

_cache: OrderedDict[str, tuple[float, Future]] = OrderedDict()
_lock = threading.Lock()
_pool = ThreadPoolExecutor(max_workers=16, thread_name_prefix="search-words")
_skip_until = 0.0


def _ask(question: str) -> list[str]:
    answer = interpret.ask_llm(
        SYSTEM_PROMPT, question, max_tokens=150, timeout=WORDS_TIMEOUT, model=interpret.QUERY_MODEL
    )
    match = re.search(r"\[.*\]", answer, re.S)
    phrases = json.loads(match.group()) if match else []
    return [" ".join(p.split())[:80] for p in phrases if isinstance(p, str) and p.strip()][:MAX_WORDS]


def start(question: str) -> Future | None:
    """Ask for the question's search words, unless they are known or on their way."""
    question = " ".join((question or "").split())
    if not WORDS_ENABLED or not question or len(question) > 500:
        return None
    key = question.lower()
    with _lock:
        cached = _cache.get(key)
        if cached:
            asked_at, future = cached
            failed = future.done() and future.exception() is not None
            if not failed and time.monotonic() - asked_at < CACHE_SECONDS:
                _cache.move_to_end(key)
                return future
        if time.monotonic() < _skip_until or not os.getenv("PORTKEY_API_KEY"):
            return None
        future = _pool.submit(_ask, question)
        _cache[key] = (time.monotonic(), future)
        while len(_cache) > CACHE_SIZE:
            _cache.popitem(last=False)
        return future


def search_words(question: str | None) -> list[str]:
    """The question's search words; [] when they can't be had in time."""
    global _skip_until
    future = start(question or "")
    if future is None:
        return []
    try:
        return future.result(timeout=WORDS_TIMEOUT + 0.5)
    except Exception as exc:
        _skip_until = time.monotonic() + RETRY_SECONDS
        logger.warning("No search words for %r: %r", question, exc)
        return []
