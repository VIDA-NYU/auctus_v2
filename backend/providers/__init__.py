"""Data-portal providers: one module per platform, all following ``Provider``.

Adding a provider
-----------------
1. Create ``providers/<name>.py`` with a subclass of ``providers.base.Provider``.
   Set ``name`` (the key used in config.json) and ``label``, and override what
   the platform supports: ``discover``, ``landing_page_url``, ``download_url``.
   Anything specific to that platform belongs in that file.
2. Add an instance to ``PROVIDERS`` below.
3. Add it to ``active_providers`` and ``providers`` in ``config/config.json``.

Code elsewhere never checks provider names; it asks ``get_provider(name)``.
"""

from __future__ import annotations

from typing import Any

from providers.base import Provider
from providers.ckan import CkanProvider
from providers.socrata import SocrataProvider

PROVIDERS: dict[str, Provider] = {
    provider.name: provider
    for provider in (
        SocrataProvider(),
        CkanProvider(),
    )
}


def get_provider(name: str | None) -> Provider | None:
    """The provider registered under ``name`` (case-insensitive), or None."""
    if not name:
        return None
    return PROVIDERS.get(str(name).strip().lower())


def add_dataset_links(record: dict[str, Any]) -> dict[str, Any]:
    """Fill ``landing_page_url`` and ``download_url`` from the record's provider.

    Links the record already has (e.g. taken from the portal's own metadata)
    are kept. Needs ``provider``, ``domain`` and ``id`` on the record; without
    them the record is returned unchanged. Modifies and returns ``record``.
    """
    provider = get_provider(record.get("provider"))
    domain = record.get("domain")
    dataset_id = record.get("id")
    if provider is None or not domain or not dataset_id:
        return record

    if not record.get("landing_page_url"):
        url = provider.landing_page_url(domain, dataset_id)
        if url:
            record["landing_page_url"] = url
    if not record.get("download_url"):
        url = provider.download_url(domain, dataset_id)
        if url:
            record["download_url"] = url
    return record


__all__ = ["PROVIDERS", "Provider", "add_dataset_links", "get_provider"]
