"""
oralia.py

Scraper for Oralia (administrateur de biens historique à Paris).
"""

from __future__ import annotations

import asyncio
import re

import httpx

from agencies.base import AgencyScraper
from utils.http import DEFAULT_USER_AGENT, download_images, fetch_soup
from utils.models import Listing
from utils.parsing import (
    apply_extracted_metadata,
    extract_paris_arrondissement,
    extract_size_m2,
    format_price,
    format_size,
    is_residential,
    parse_price,
)
from utils.utils import log

PROVIDER = "Oralia"
URL = "https://oralia.fr/location/nos-biens-a-louer/ile-de-france/paris-75"
_MAX_PAGES = 12
_IMAGE_HEADERS = {
    "User-Agent": DEFAULT_USER_AGENT,
    "Referer": "https://oralia.fr/",
}


def _discover_max_page(soup) -> int:
    pages = [
        int(m.group(1))
        for a in soup.find_all("a", href=True)
        if (m := re.search(r"[?&]page=(\d+)", a["href"]))
    ]
    return min(max(pages, default=1), _MAX_PAGES)


class OraliaScraper(AgencyScraper):
    slug = "oralia"
    provider = PROVIDER

    async def scrape(self, client: httpx.AsyncClient) -> list[Listing]:
        first_soup = await fetch_soup(client, URL)
        max_page = _discover_max_page(first_soup)

        soups = [first_soup]
        if max_page > 1:
            extra = await asyncio.gather(
                *(fetch_soup(client, f"{URL}?page={p}") for p in range(2, max_page + 1)),
                return_exceptions=True,
            )
            for idx, res in enumerate(extra, start=2):
                if isinstance(res, Exception):
                    log(f"Could not fetch page {idx}: {res}", PROVIDER)
                else:
                    soups.append(res)

        listings: list[Listing] = []
        seen_ids: set[str] = set()

        for soup in soups:
            for card in soup.find_all("div", class_="estate-item"):
                infos_tag = card.find("p", class_="estate-item__infos")
                if infos_tag is None:
                    continue
                infos = infos_tag.get_text(" ", strip=True)
                if not is_residential(infos):
                    continue

                location_tag = card.find("p", class_="estate-item__location")
                if location_tag is None:
                    continue
                address = location_tag.get_text(" ", strip=True)
                if not (re.search(r"\b750(?:0[1-9]|1[0-9]|20)\b|\b75116\b", address) or address.upper() == "PARIS"):
                    continue

                link_tag = card.find("a", class_="estate-item__link", href=True)
                if link_tag is None:
                    continue
                url = link_tag["href"].strip()
                item_id = (card.get("data-id") or url.rstrip("/").rsplit("/", 1)[-1]).strip()
                if item_id in seen_ids:
                    continue
                seen_ids.add(item_id)

                price_tag = card.find("span", class_="price-for-map-inner")
                if price_tag is None:
                    continue
                raw_price = price_tag.get_text(" ", strip=True)
                price_eur = parse_price(raw_price)
                size_m2 = extract_size_m2(infos)

                fallback_images = [
                    (img.get("src") or img.get("data-src") or "").strip()
                    for img in card.find_all("img", class_="estate-item__img")
                    if (img.get("src") or img.get("data-src"))
                ]

                card_text = card.get_text(" ", strip=True)
                listing = Listing(
                    item_id=item_id,
                    provider=PROVIDER,
                    url=url,
                    address=address,
                    size=format_size(size_m2),
                    price=format_price(price_eur) if price_eur > 0 else raw_price,
                    price_eur=price_eur,
                    size_m2=size_m2,
                    images=fallback_images[:10],
                    arrondissement=extract_paris_arrondissement(f"{address} {url}"),
                    raw_text=card_text,
                )
                apply_extracted_metadata(listing, card_text)
                listings.append(listing)

        return listings

    async def enrich(self, client: httpx.AsyncClient, listing: Listing) -> Listing | None:
        image_urls: list[str] = []
        seen: set[str] = set()
        try:
            detail_soup = await fetch_soup(client, listing.url)
            detail_text = detail_soup.get_text(" ", strip=True)
            listing.raw_text = f"{listing.raw_text} {detail_text}"
            apply_extracted_metadata(listing, detail_text)

            for img in detail_soup.find_all("img", class_="estate__img"):
                candidate = (img.get("src") or img.get("data-src") or "").strip()
                if candidate and candidate not in seen:
                    seen.add(candidate)
                    image_urls.append(candidate)
                    if len(image_urls) >= 10:
                        break
        except Exception as exc:
            log(f"Could not fetch detail gallery on {listing.url}: {exc}", PROVIDER)

        if not image_urls:
            image_urls = [u for u in listing.images if isinstance(u, str)][:10]

        # Oralia's Cloudinary CDN requires Referer: https://oralia.fr/
        listing.images = await download_images(
            client, image_urls, headers=_IMAGE_HEADERS, limit=10
        )
        return listing
