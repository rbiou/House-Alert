"""
etoile.py

Scraper for Agence Étoile (administrateur de biens familial indépendant à Paris).
"""

from __future__ import annotations

import asyncio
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
    is_residential,
    parse_price,
    parse_size,
)
from utils.utils import log

PROVIDER = "Agence Étoile"
URL = "https://www.agence-etoile.fr/vous-cherchez-un-bien-a-louer/"
_MAX_PAGES = 10


def _discover_max_page(soup) -> int:
    pages = [
        int(m.group(1))
        for a in soup.find_all("a", href=True)
        if (m := re.search(r"/vous-cherchez-un-bien-a-louer/page/(\d+)/", a["href"]))
    ]
    return min(max(pages, default=1), _MAX_PAGES)


class EtoileScraper(AgencyScraper):
    slug = "etoile"
    provider = PROVIDER

    async def scrape(self, client: httpx.AsyncClient) -> list[Listing]:
        first_soup = await fetch_soup(client, URL)
        max_page = _discover_max_page(first_soup)

        soups = [first_soup]
        if max_page > 1:
            extra = await asyncio.gather(
                *(fetch_soup(client, f"{URL}page/{p}/") for p in range(2, max_page + 1)),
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
            for card in soup.find_all("div", class_="property_list_single"):
                card_classes = " ".join(card.get("class", [])).lower()
                if "vendu" in card_classes or "loue" in card_classes:
                    continue

                city_tag = card.find("p", class_="property_list_single_city")
                if city_tag is None:
                    continue
                address, arr = format_paris_address(city_tag.get_text(" ", strip=True))
                if not address:
                    continue

                title_tag = card.find("p", class_="property_list_single_title")
                prop_type = title_tag.get_text(" ", strip=True) if title_tag else ""
                if not is_residential(prop_type):
                    continue

                link_tag = card.find("a", href=re.compile(r"/property/"))
                if link_tag is None or not link_tag.get("href"):
                    continue
                url = link_tag["href"].strip()
                item_id = url.rstrip("/").rsplit("/", 1)[-1]
                if item_id in seen_ids:
                    continue
                seen_ids.add(item_id)

                price_tag = card.find("p", class_="property_list_single_price")
                size_tag = card.find("p", class_="property_list_single_size")
                if price_tag is None or size_tag is None:
                    continue

                raw_price = re.sub(r"\s*/\s*mois.*$", "", price_tag.get_text(" ", strip=True), flags=re.I)
                price_eur = parse_price(raw_price)
                size_m2 = parse_size(size_tag.get_text(" ", strip=True))

                img_tag = card.find("img")
                fallback_img = img_tag.get("src").strip() if img_tag and img_tag.get("src") else None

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
                    images=[fallback_img] if fallback_img else [],
                    arrondissement=arr,
                    raw_text=card_text,
                )
                apply_extracted_metadata(listing, card_text)
                listings.append(listing)

        return listings

    async def enrich(self, client: httpx.AsyncClient, listing: Listing) -> Listing | None:
        images: list[str] = []
        seen: set[str] = set()
        try:
            detail_soup = await fetch_soup(client, listing.url)
            detail_text = detail_soup.get_text(" ", strip=True)
            listing.raw_text = f"{listing.raw_text} {detail_text}"
            apply_extracted_metadata(listing, detail_text)

            raw_html = str(detail_soup)
            for candidate in re.findall(
                r"https://www\.agence-etoile\.fr/wp-content/uploads/\d{4}/\d{2}/photo-[^\"'\s<>]+\.(?:jpg|jpeg|png|webp)",
                raw_html,
                re.I,
            ):
                if re.search(r"-\d+x\d+\.(?:jpg|jpeg|png|webp)$", candidate, re.I):
                    continue
                if candidate not in seen:
                    seen.add(candidate)
                    images.append(candidate)
                    if len(images) >= 10:
                        break
        except Exception as exc:
            log(f"Could not fetch detail gallery on {listing.url}: {exc}", PROVIDER)

        if images:
            listing.images = images[:10]
        return listing
