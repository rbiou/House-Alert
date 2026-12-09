"""
base.py

Abstract base contract implemented by every agency scraper.
"""

from __future__ import annotations

from abc import ABC, abstractmethod

import httpx

from utils.models import Listing


class AgencyScraper(ABC):
    """Base interface for all Parisian real estate agency scrapers.

    Subclasses implement :meth:`scrape` to return raw candidate listings from
    the agency's search page(s), and optionally override :meth:`enrich` to
    fetch detail-page metadata, missing price/size fields, or full photo
    galleries. The central orchestrator in ``main.py`` handles deduplication,
    filtering, concurrency, Telegram delivery, and health telemetry.
    """

    slug: str = ""
    provider: str = ""

    @abstractmethod
    async def scrape(self, client: httpx.AsyncClient) -> list[Listing]:
        """Fetch and parse candidate Paris residential listings."""

    async def enrich(
        self,
        client: httpx.AsyncClient,
        listing: Listing,
    ) -> Listing | None:
        """Optionally fetch detail-page data (missing fields, photos, metadata).

        Return ``None`` to drop the listing after detail inspection (e.g. if it
        turns out to be outside Paris or already rented).
        """
        return listing
