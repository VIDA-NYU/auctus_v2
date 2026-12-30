"""Reorder the top search results with an LLM.

The search engine finds the right dataset but often not first: on 96 real
questions to NYC Open Data, the dataset the city's staff pointed to was in the
first five results for 49 before this step and for 73 after it.

The LLM (interpret.ask_llm; the numbers here are with Gemini Flash) gets the
question and the title and first words of the description of the top
``RERANK_TOP`` datasets, and returns the ten best. It only reorders what the
search found. Without an LLM, on an error or after ``RERANK_TIMEOUT`` seconds, the
search engine's order is used. Takes about 0.6 s and $0.0012 per search; answers
are cached, so paging and repeated searches are free and keep the same order.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import threading
import time
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor

from api import interpret

logger = logging.getLogger(__name__)

RERANK_ENABLED = os.getenv("RERANK_ENABLED", "true").lower() == "true"
RERANK_MODEL = os.getenv("RERANK_MODEL") or interpret.QUERY_MODEL
RERANK_TIMEOUT = float(os.getenv("RERANK_TIMEOUT", "4"))
RERANK_TOP = 50
CACHE_SIZE = 2000
CACHE_SECONDS = 24 * 3600
# After a failure, skip this step for a while so searches don't wait on an outage.
RETRY_SECONDS = 60

SYSTEM_PROMPT = """You rank datasets from NYC Open Data for a person's search. Put first the datasets that would let them answer their question or do their task, not datasets that only share words with it. Prefer the main, complete, citywide and current dataset over a narrow slice, an old version or a lookup table, unless the search asks for that slice. If the search names a place or time, a citywide dataset that covers it is fine.
Reply with only a JSON list of the numbers of the 10 best datasets, best first, for example [4, 17, 2]."""

_cache: OrderedDict[str, tuple[float, list[str]]] = OrderedDict()
_lock = threading.Lock()
_pool = ThreadPoolExecutor(max_workers=16, thread_name_prefix="rerank")
_skip_until = 0.0


def _line(number: int, source: dict) -> str:
    text = source.get("description") or source.get("autoddg_description") or ""
    text = re.sub(r"<[^>]+>|\s+", " ", text)[:200]
    return f"[{number}] {source.get('title', '')} | {text}"


def _best(question: str, top: list[tuple]) -> list[str]:
    """The ids of the best datasets for the question, best first. Raises on any failure."""
    lines = "\n".join(_line(i, source) for i, (_, source, _) in enumerate(top, 1))
    answer = interpret.ask_llm(
        SYSTEM_PROMPT, f"Search: {question}\n\n{lines}", max_tokens=120, timeout=RERANK_TIMEOUT, model=RERANK_MODEL
    )
    match = re.search(r"\[[\d,\s]*\]", answer)
    numbers = dict.fromkeys(json.loads(match.group())) if match else {}
    ids = [top[n - 1][0] for n in numbers if 0 < n <= len(top)]
    return ids  # [] when the LLM found none fitting: the search engine's order stays


def rerank(question: str | None, ranked: list[tuple]) -> list[tuple]:
    """`ranked` ([(id, source, matched_by)], best first) with the best for the question first."""
    global _skip_until
    question = " ".join((question or "").split())[:500]
    if not RERANK_ENABLED or not question or len(ranked) < 2:
        return ranked
    top = ranked[:RERANK_TOP]
    key = hashlib.sha1(json.dumps([question.lower(), [r[0] for r in top]]).encode()).hexdigest()
    with _lock:
        cached = _cache.get(key)
        if cached and time.monotonic() - cached[0] < CACHE_SECONDS:
            _cache.move_to_end(key)
            best = cached[1]
        elif time.monotonic() < _skip_until:
            return ranked
        else:
            best = None
    if best is None:
        try:
            # The gateway's own timeout doesn't cover a network that hangs.
            best = _pool.submit(_best, question, top).result(timeout=RERANK_TIMEOUT + 0.5)
        except Exception as exc:
            logger.warning("Reordering failed for %r: %r", question, exc)
            with _lock:
                _skip_until = time.monotonic() + RETRY_SECONDS
            return ranked
        with _lock:
            _cache[key] = (time.monotonic(), best)
            while len(_cache) > CACHE_SIZE:
                _cache.popitem(last=False)
    by_id = {r[0]: r for r in ranked}
    chosen = set(best)
    return [by_id[i] for i in best] + [r for r in ranked if r[0] not in chosen]
