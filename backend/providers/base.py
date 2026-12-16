"""The template every data-portal provider follows.

A provider is a portal *platform* (Socrata, CKAN, ...), not a single portal:
one provider serves many portals (data.cityofnewyork.us, data.cityofchicago.org,
...). Each provider lives in its own module in this package and subclasses
``Provider``. See ``providers/__init__.py`` for how to add one.
"""

from __future__ import annotations


class Provider:
    """Base class for a portal platform.

    Subclasses set ``name`` and ``label`` and override the methods their
    platform supports. A method that isn't overridden returns nothing, so a
    new provider can start small (e.g. links only) and grow.
    """

    #: Key used in config.json (``active_providers``, ``providers``) and stored
    #: in each dataset record's ``provider`` field. Lowercase, no spaces.
    name: str = ""

    #: Human-readable platform name, e.g. "Socrata".
    label: str = ""

    async def discover(self, domain: str, limit: int) -> list[str]:
        """Return up to ``limit`` dataset IDs published on the portal ``domain``."""
        return []

    def landing_page_url(self, domain: str, dataset_id: str) -> str | None:
        """URL of the dataset's page on its portal, for people to open."""
        return None

    def download_url(self, domain: str, dataset_id: str) -> str | None:
        """URL that downloads the full dataset (e.g. as CSV)."""
        return None

    async def row_count(self, domain: str, dataset_id: str, timeout_seconds: float = 30.0) -> int | None:
        """Number of rows in the full dataset, from the portal, or None if unknown.

        Used to show the dataset's size. May raise on network errors; callers
        treat that as unknown.
        """
        return None

    async def estimated_size_bytes(self, domain: str, dataset_id: str, timeout_seconds: float = 30.0) -> int | None:
        """Rough size of the full dataset's CSV download, or None if unknown.

        Used to queue the smallest datasets first and to leave out datasets
        above ``--max-size-gb``. May raise on network errors; callers treat
        that as unknown.
        """
        return None

    async def portal_name(self, domain: str, timeout_seconds: float = 10.0) -> str | None:
        """The portal's own name, e.g. "NYC Open Data", or None if unknown.

        Used to tell the LLM that understands search queries which portal is
        which ("NYC Open Data" -> data.cityofnewyork.us). May raise on network
        errors; callers treat that as unknown.
        """
        return None
