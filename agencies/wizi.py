"""
wizi.py

Scraper for Wizi (direct propriétaire sans frais d'agence).
"""

from __future__ import annotations

import json
import re

import httpx

from agencies.base import AgencyScraper
from utils.http import fetch_soup
from utils.models import Listing
from utils.parsing import (
    apply_extracted_metadata,
    format_paris_address,
    format_price,
    format_size,
    is_colocation,
    is_non_residential,
    parse_price,
    parse_size,
)
from utils.utils import log

PROVIDER = "Wizi"
URL = "https://www.wizi.io/annonces/paris-75"
_MAX_PAGES = 5


def _extract_itemlist(soup) -> list[dict]:
    """Parse Schema.org ItemList listings from JSON-LD scripts."""
    items: list[dict] = []
    for script in soup.find_all("script", type="application/ld+json"):
        raw = script.string or script.get_text()
        if not raw:
            continue
        try:
            data = json.loads(raw)
        except json.JSONDecodeError:
            continue
        nodes = data.get("@graph", [data]) if isinstance(data, dict) else (data if isinstance(data, list) else [])
        for node in nodes:
            if isinstance(node, dict) and node.get("@type") == "ItemList":
                for entry in node.get("itemListElement", []):
                    item = entry.get("item") if isinstance(entry, dict) else None
                    if isinstance(item, dict):
                        items.append(item)
    return items


class WiziScraper(AgencyScraper):
    slug = "wizi"
    provider = PROVIDER

    async def scrape(self, client: httpx.AsyncClient) -> list[Listing]:
        listings: list[Listing] = []
        seen_ids: set[str] = set()

        for page in range(1, _MAX_PAGES + 1):
            page_url = URL if page == 1 else f"{URL}?page={page}"
            try:
                soup = await fetch_soup(client, page_url)
            except Exception as exc:
                log(f"Could not fetch page {page}: {exc}", PROVIDER)
                break

            items = _extract_itemlist(soup)
            if not items:
                break

            for item in items:
                url = (item.get("url") or "").strip()
                if "/annonces/location/" not in url:
                    continue

                name = (item.get("name") or "").strip()
                if is_non_residential(name) or is_colocation(name):
                    continue

                locality = ((item.get("address") or {}).get("addressLocality") or "").strip()
                if not re.match(r"^paris(?:\s+\d{1,2}[eè]?(?:me)?)?$", locality, re.I):
                    continue

                id_match = re.search(r"/annonces/location/(\d+)", url)
                item_id = id_match.group(1) if id_match else url.rstrip("/").rsplit("/", 1)[-1]
                if item_id in seen_ids:
                    continue
                seen_ids.add(item_id)

                offers = item.get("offers") or {}
                floor_size = item.get("floorSize") or {}
                price_eur = parse_price(offers.get("price") or 0)
                size_m2 = parse_size(floor_size.get("value") or 0)
                if price_eur <= 0 or size_m2 <= 0:
                    continue

                address, arr = format_paris_address(locality, fallback_url=url)
                fallback_img = item.get("image") if isinstance(item.get("image"), str) else None

                listing = Listing(
                    item_id=item_id,
                    provider=PROVIDER,
                    url=url,
                    address=address or "Paris",
                    size=format_size(size_m2),
                    price=format_price(price_eur),
                    price_eur=price_eur,
                    size_m2=size_m2,
                    images=[fallback_img] if fallback_img else [],
                    arrondissement=arr,
                    raw_text=f"{name} {locality}",
                )
                apply_extracted_metadata(listing, name)
                listings.append(listing)

            if not soup.find("a", href=re.compile(rf"[?&]page={page + 1}\b")):
                break

        return listings

    async def enrich(self, client: httpx.AsyncClient, listing: Listing) -> Listing | None:
        images: list[str] = []
        seen: set[str] = set()
        try:
            detail_soup = await fetch_soup(client, listing.url)
            raw_html = str(detail_soup)
            detail_text = detail_soup.get_text(" ", strip=True)
            listing.raw_text = f"{listing.raw_text} {detail_text}"
            apply_extracted_metadata(listing, detail_text)

            addr, arr = format_paris_address(detail_text)
            if addr and arr is not None:
                listing.address = addr
                listing.arrondissement = arr

            for img_url in re.findall(r"https://app\.wizi\.eu/api/document-public/\d+", raw_html):
                if img_url not in seen:
                    seen.add(img_url)
                    images.append(img_url)
                    if len(images) >= 10:
                        break
        except Exception as exc:
            log(f"Could not fetch detail page on {listing.url}: {exc}", PROVIDER)

        if images:
            listing.images = images[:10]
        return listing
