"""
gestia.py

Scraper for Gestia Solidaire (Loc'Avantages / loyers encadrés solidaires).
"""

from __future__ import annotations

import re
from urllib.parse import unquote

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

PROVIDER = "Gestia Solidaire"
URL = "https://gestia-solidaire.com/liste-de-biens-location/"
_EXCLUDED_IMG_KEYWORDS = ("logo", "blob", "energie", "ges", "dpe", "favicon", "icon", "picto", "avatar")


class GestiaScraper(AgencyScraper):
    slug = "gestia"
    provider = PROVIDER

    async def scrape(self, client: httpx.AsyncClient) -> list[Listing]:
        soup = await fetch_soup(client, URL)
        listings: list[Listing] = []

        # FRAGILE: Oxygen Builder repeater wraps each card in <div data-id="div_block-3920-4728">
        for card in soup.find_all("div", attrs={"data-id": "div_block-3920-4728"}):
            link_tag = card.find("a", attrs={"data-id": "link-3921-4728"}) or card.find(
                "a", href=re.compile(r"/biens-location/")
            )
            if link_tag is None or not link_tag.get("href"):
                continue

            url = link_tag["href"].strip()
            item_id = unquote(url.rstrip("/").rsplit("/", 1)[-1])

            title_tag = card.find("span", attrs={"data-id": "span-3927-4728"})
            title = title_tag.get_text(" ", strip=True) if title_tag else ""

            type_tag = card.find("span", attrs={"data-id": "span-3934-4857"})
            prop_type = type_tag.get_text(" ", strip=True) if type_tag else ""
            if is_non_residential(prop_type) or is_colocation(f"{prop_type} {title}"):
                continue

            city_div = card.find("div", attrs={"data-id": "div_block-3928-4728"})
            city_text = city_div.get_text(" ", strip=True) if city_div else ""

            address, arr = format_paris_address(f"{title} {city_text}", fallback_url=unquote(url))
            if not address:
                continue

            price_tag = card.find("span", attrs={"data-id": "span-3924-4728"})
            size_tag = card.find("span", attrs={"data-id": "span-3935-4857"})
            if price_tag is None or size_tag is None:
                continue

            price_eur = parse_price(price_tag.get_text(" ", strip=True))
            size_m2 = parse_size(size_tag.get_text(" ", strip=True))

            bg_div = card.find("div", attrs={"data-id": "div_block-3922-4728"})
            fallback_img = (bg_div.get("data-bg") or "").strip() if bg_div else None

            card_text = card.get_text(" ", strip=True)
            listing = Listing(
                item_id=item_id,
                provider=PROVIDER,
                url=url,
                address=address,
                size=format_size(size_m2),
                price=format_price(price_eur),
                price_eur=price_eur,
                size_m2=size_m2,
                images=[fallback_img] if fallback_img else [],
                arrondissement=arr,
                raw_text=f"{title} {card_text}",
            )
            apply_extracted_metadata(listing, f"{title} {card_text}")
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

            for tag in detail_soup.find_all(["img", "a"]):
                candidate = (
                    tag.get("data-lazy-src")
                    or tag.get("data-src")
                    or tag.get("src")
                    or tag.get("href")
                    or ""
                ).strip()
                if not candidate.startswith("https://gestia-solidaire.com/wp-content/uploads/"):
                    continue
                if not re.search(r"\.(?:jpg|jpeg|png|webp)(?:\?.*)?$", candidate, re.I):
                    continue
                lower = candidate.lower()
                if any(kw in lower for kw in _EXCLUDED_IMG_KEYWORDS):
                    continue
                if re.search(r"-\d+x\d+\.(?:jpg|jpeg|png|webp)$", lower):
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
