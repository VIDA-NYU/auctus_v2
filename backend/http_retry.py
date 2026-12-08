"""Retrying HTTP requests to data portals.

Portals (Socrata in particular) return 503 or time out intermittently; a failed
request is often fine a few seconds later. Longer outages are retried at the
job level by the ARQ worker.
"""

from __future__ import annotations

import asyncio
import logging
import random
from typing import Awaitable, Callable, TypeVar

import httpx

LOGGER = logging.getLogger(__name__)

_T = TypeVar("_T")

HTTP_RETRY_ATTEMPTS = 3
HTTP_RETRY_BASE_DELAY_SECONDS = 2.0


class SourceUnavailableError(RuntimeError):
    """The portal could not provide a dataset's metadata or sample right now.

    Raised after retries are exhausted for temporary errors (5xx, 429,
    timeouts, connection errors), and for permanent ones such as 404. The
    worker treats it as "try again later" and never stores a partial record.
    """

    def __init__(self, message: str, *, transient: bool) -> None:
        super().__init__(message)
        self.transient = transient


def is_transient_http_error(exc: BaseException) -> bool:
    if isinstance(exc, httpx.HTTPStatusError):
        status = exc.response.status_code
        return status == 429 or status >= 500
    return isinstance(exc, httpx.TransportError)  # timeouts, connection errors


async def with_http_retries(what: str, request: Callable[[], Awaitable[_T]]) -> _T:
    """Run an HTTP request, retrying temporary failures with backoff.

    Raises SourceUnavailableError once retries are exhausted, or immediately
    for errors that retrying won't fix (e.g. 404).
    """
    for attempt in range(1, HTTP_RETRY_ATTEMPTS + 1):
        try:
            return await request()
        except (httpx.HTTPStatusError, httpx.TransportError) as exc:
            transient = is_transient_http_error(exc)
            if not transient or attempt == HTTP_RETRY_ATTEMPTS:
                raise SourceUnavailableError(
                    f"{what} failed after {attempt} attempt(s): {exc}", transient=transient
                ) from exc
            delay = HTTP_RETRY_BASE_DELAY_SECONDS * 2 ** (attempt - 1) * random.uniform(0.75, 1.25)
            LOGGER.warning("%s failed (%s); retrying in %.1fs (attempt %d/%d)",
                           what, exc, delay, attempt, HTTP_RETRY_ATTEMPTS)
            await asyncio.sleep(delay)
    raise AssertionError("unreachable")
