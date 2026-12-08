"""Socrata portals (data.cityofnewyork.us, data.cityofchicago.org, ...)."""

from __future__ import annotations

from providers.base import Provider


def portal_base_url(domain: str) -> str:
    return f"https://{domain.strip().strip('/')}"


class SocrataProvider(Provider):
    name = "socrata"
    label = "Socrata"

    async def discover(self, domain: str, limit: int) -> list[str]:
        from crawlers.socrata.crawler import discover_socrata_datasets

        return await discover_socrata_datasets(domain=domain, limit=limit)

    def landing_page_url(self, domain: str, dataset_id: str) -> str | None:
        # Socrata's permanent short link; it redirects to the dataset's page.
        return f"{portal_base_url(domain)}/d/{dataset_id}"

    def download_url(self, domain: str, dataset_id: str) -> str | None:
        return export_csv_url(portal_base_url(domain), dataset_id)


def export_csv_url(base_url: str, dataset_id: str) -> str:
    """Full CSV export of a Socrata dataset."""
    return f"{base_url.rstrip('/')}/api/v3/views/{dataset_id}/export.csv"
