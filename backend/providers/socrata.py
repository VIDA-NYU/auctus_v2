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

    async def row_count(self, domain: str, dataset_id: str, timeout_seconds: float = 30.0) -> int | None:
        # SODA query: SELECT count(*). Socrata's metadata has no row count or
        # file size, and its CSV export is streamed without a length.
        # Counting millions of rows can take Socrata a while, so allow at
        # least a minute, and retry its intermittent 503s.
        import httpx

        from http_retry import with_http_retries

        async def request():
            async with httpx.AsyncClient(timeout=max(timeout_seconds, 60.0), follow_redirects=True) as client:
                response = await client.get(
                    f"{portal_base_url(domain)}/resource/{dataset_id}.json",
                    params={"$select": "count(*)"},
                )
                response.raise_for_status()
                return response.json()

        rows = await with_http_retries(f"Row count of {dataset_id}", request)
        if not isinstance(rows, list) or not rows or not isinstance(rows[0], dict):
            return None
        value = next(iter(rows[0].values()), None)
        try:
            return int(value)
        except (TypeError, ValueError):
            return None


def export_csv_url(base_url: str, dataset_id: str) -> str:
    """Full CSV export of a Socrata dataset."""
    return f"{base_url.rstrip('/')}/api/v3/views/{dataset_id}/export.csv"
