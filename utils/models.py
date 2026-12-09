"""
models.py

Core data structures shared between agency scrapers, the orchestrator,
database persistence, and Telegram notifications.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from io import BytesIO


@dataclass
class Listing:
    """Normalized representation of a Parisian rental listing."""

    item_id: str
    provider: str
    url: str
    address: str = "Paris"
    size: str = "0 m²"
    price: str = "0 €"
    price_eur: float = 0.0
    size_m2: float = 0.0
    images: list[str | BytesIO] = field(default_factory=list)
    arrondissement: int | None = None
    rooms: int | None = None
    furnished: bool | None = None
    floor: str | None = None
    has_elevator: bool | None = None
    dpe: str | None = None
    charges_included: bool | None = None
    coords: tuple[float, float, int] | None = None
    raw_text: str = ""

    @property
    def has_price_and_size(self) -> bool:
        return self.price_eur > 0 and self.size_m2 > 0


@dataclass
class ScraperRunResult:
    """Telemetry captured for a single agency execution."""

    slug: str
    provider: str
    duration_ms: int = 0
    listings_found: int = 0
    listings_matched: int = 0
    listings_notified: int = 0
    status: str = "ok"
    error_message: str | None = None
