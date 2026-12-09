"""
pichet.py

Scraper for Pichet Immobilier (parc neuf / Pinel en gestion directe).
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
    extract_size_m2,
    format_paris_address,
    format_price,
    format_size,
    parse_price,
)
from utils.utils import MAX_PRICE, log

PROVIDER = "Pichet"
BASE_URL = "https://www.pichet.fr"
URL = f"{BASE_URL}/location-appartement/ile-de-france/departement-de-paris/paris-75000"
_EXCLUDED_IMG_KEYWORDS = ("encart", "faites-gerer", "logo", "banniere", "banner", "icon")


def _extract_size_from_detail(detail_soup) -> float:
    """Extract surface area from JSON-LD Product description or page text."""
    for script in detail_soup.find_all("script", type="application/ld+json"):
        raw = script.string or script.get_text()
        if not raw:
            continue
        try:
            data = json.loads(raw)
        except json.JSONDecodeError:
            continue
        desc = data.get("description", "") if isinstance(data, dict) else ""
        size_val = extract_size_m2(desc)
        if size_val > 0:
            return size_val

    return extract_size_m2(detail_soup.get_text(" ", strip=True))


class PichetScraper(AgencyScraper):
    slug = "pichet"
    provider = PROVIDER

    async def scrape(self, client: httpx.AsyncClient) -> list[Listing]:
        soup = await fetch_soup(client, URL)
        listings: list[Listing] = []

        for card in soup.find_all("div", class_="results-list-item"):
            city_tag = card.find("span", class_="result-product-city")
            if city_tag is None:
                continue
            address, arr = format_paris_address(city_tag.get_text(" ", strip=True))
            if not address or arr is None:
                continue

            link_tag = card.find("a", class_="stretched-link") or card.find(
                "a", href=re.compile(r"^/location/")
            )
            if link_tag is None or not link_tag.get("href"):
                continue

            href = link_tag["href"].strip()
            url = href if href.startswith("http") else f"{BASE_URL}{href}"

            ref_match = re.search(r"(\d+)$", href.rstrip("/"))
            item_id = ref_match.group(1) if ref_match else href.rstrip("/").rsplit("/", 1)[-1]

            price_tag = card.find("small", class_="price")
            if price_tag is None:
                continue
            price_eur = parse_price(price_tag.get_text(" ", strip=True))
            if price_eur <= 0 or price_eur > MAX_PRICE:
                continue

            card_img_tag = card.find("img", class_="card-img")
            fallback_img = (
                card_img_tag.get("src").strip()
                if card_img_tag and card_img_tag.get("src")
                else None
            )

            card_text = card.get_text(" ", strip=True)
            size_m2 = extract_size_m2(card_text)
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
                raw_text=card_text,
            )
            apply_extracted_metadata(listing, card_text)
            listings.append(listing)

        return listings

    async def enrich(self, client: httpx.AsyncClient, listing: Listing) -> Listing | None:
        try:
            detail_soup = await fetch_soup(client, listing.url)
        except Exception as exc:
            log(f"Could not fetch detail page on {listing.url}: {exc}", PROVIDER)
            return listing

        detail_text = detail_soup.get_text(" ", strip=True)
        listing.raw_text = f"{listing.raw_text} {detail_text}"
        apply_extracted_metadata(listing, detail_text)

        if listing.size_m2 <= 0:
            listing.size_m2 = _extract_size_from_detail(detail_soup)
            listing.size = format_size(listing.size_m2)

        images: list[str] = []
        seen: set[str] = set()
        raw_html = str(detail_soup)
        for candidate in re.findall(r"https://pichet-assets-prd\.twic\.pics/uploads/[^\s\"'<>]+", raw_html):
            clean = candidate.split("?")[0]
            lower = clean.lower()
            if any(kw in lower for kw in _EXCLUDED_IMG_KEYWORDS):
                continue
            if not re.search(r"\.(?:jpg|jpeg|png|webp)$", lower):
                continue
            if clean not in seen:
                seen.add(clean)
                images.append(clean)
                if len(images) >= 10:
                    break

        if images:
            listing.images = images[:10]
        return listing
