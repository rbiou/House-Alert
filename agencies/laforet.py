"""
laforet.py

Scraper for Laforêt Paris via its public structured JSON property API.
Provides exact street addresses, GPS coordinates (enabling street-level minimaps
and nearest Métro station), rooms, furnished status, elevator, and full galleries.
"""

from __future__ import annotations

import asyncio

import httpx

from agencies.base import AgencyScraper
from utils.http import fetch_json
from utils.models import Listing
from utils.parsing import (
    apply_extracted_metadata,
    arrondissement_from_postcode,
    format_arrondissement,
    format_price,
    format_size,
    parse_price,
    parse_size,
)
from utils.utils import MAX_PRICE, MIN_SIZE, log

PROVIDER = "Laforêt"
BASE_URL = "https://www.laforet.com"
API_URL = f"{BASE_URL}/api/immo/properties"
_MAX_PAGES = 8


def _parse_item(item: dict) -> Listing | None:
    if item.get("transaction_type") != "rent":
        return None

    addr_obj = item.get("address") or {}
    postcode = str(addr_obj.get("postcode") or item.get("postcode") or "").strip()
    arr = arrondissement_from_postcode(postcode)
    if arr is None:
        return None  # Strictly Paris intra-muros (75001–75020, 75116)

    immo_id = item.get("immo_id")
    path = (item.get("path") or "").strip()
    if not immo_id or not path:
        return None

    price_eur = parse_price(item.get("price") or 0)
    size_m2 = parse_size(item.get("surface") or 0)
    if price_eur <= 0 or size_m2 <= 0:
        return None

    street = (addr_obj.get("street") or "").strip()
    if street:
        address = f"{street}, Paris {format_arrondissement(arr)} ({postcode})"
    else:
        address = f"Paris {format_arrondissement(arr)} ({postcode})"

    lat = item.get("lat")
    lng = item.get("lng")
    coords: tuple[float, float, int] | None = None
    if isinstance(lat, (int, float)) and isinstance(lng, (int, float)):
        if 48.80 <= float(lat) <= 48.92 and 2.22 <= float(lng) <= 2.44:
            coords = (float(lat), float(lng), 16 if street else 15)

    photos = [
        p.strip()
        for p in (item.get("photos") or [])[:10]
        if isinstance(p, str) and p.strip().startswith("http")
    ]

    description = f"{item.get('editorial_title') or ''} {item.get('description') or ''}".strip()
    rooms_raw = item.get("rooms")
    rooms = int(rooms_raw) if isinstance(rooms_raw, (int, float)) and rooms_raw > 0 else None
    is_furnished = item.get("is_furnished") if isinstance(item.get("is_furnished"), bool) else None
    has_lift = item.get("has_lift") if isinstance(item.get("has_lift"), bool) else None

    listing = Listing(
        item_id=str(immo_id),
        provider=PROVIDER,
        url=f"{BASE_URL}{path}" if path.startswith("/") else path,
        address=address,
        size=format_size(size_m2),
        price=format_price(price_eur),
        price_eur=price_eur,
        size_m2=size_m2,
        images=photos,
        arrondissement=arr,
        rooms=rooms,
        furnished=is_furnished,
        has_elevator=has_lift,
        coords=coords,
        raw_text=description,
    )
    apply_extracted_metadata(listing, description)
    return listing


class LaforetScraper(AgencyScraper):
    slug = "laforet"
    provider = PROVIDER

    async def scrape(self, client: httpx.AsyncClient) -> list[Listing]:
        base_params = {
            "transaction": "rent",
            "cities": "75056",
            "types": "apartment",
            "max": MAX_PRICE,
            "surface_min": MIN_SIZE,
            "page": 1,
        }
        first_payload = await fetch_json(client, API_URL, params=base_params)
        if not isinstance(first_payload, dict):
            return []

        pagination = (first_payload.get("meta") or {}).get("pagination") or {}
        total_pages = min(int(pagination.get("total_pages") or 1), _MAX_PAGES)

        payloads = [first_payload]
        if total_pages > 1:
            extra = await asyncio.gather(
                *(
                    fetch_json(client, API_URL, params={**base_params, "page": p})
                    for p in range(2, total_pages + 1)
                ),
                return_exceptions=True,
            )
            for idx, res in enumerate(extra, start=2):
                if isinstance(res, Exception):
                    log(f"Could not fetch API page {idx}: {res}", PROVIDER)
                elif isinstance(res, dict):
                    payloads.append(res)

        listings: list[Listing] = []
        seen_ids: set[str] = set()
        for payload in payloads:
            for item in payload.get("data") or []:
                if not isinstance(item, dict):
                    continue
                listing = _parse_item(item)
                if listing and listing.item_id not in seen_ids:
                    seen_ids.add(listing.item_id)
                    listings.append(listing)

        return listings
