"""CKAN portals. Discovery isn't implemented yet; links follow CKAN's standard URLs."""

from __future__ import annotations

from providers.base import Provider


class CkanProvider(Provider):
    name = "ckan"
    label = "CKAN"

    async def discover(self, domain: str, limit: int) -> list[str]:
        from crawlers.ckan.crawler import discover_ckan_datasets

        return await discover_ckan_datasets(domain=domain, limit=limit)

    def landing_page_url(self, domain: str, dataset_id: str) -> str | None:
        return f"https://{domain.strip().strip('/')}/dataset/{dataset_id}"

    # CKAN datasets are made of several resources (files), so there is no single
    # download URL to derive from the dataset ID. Set ``download_url`` on the
    # record from the chosen resource when CKAN ingestion is implemented.
