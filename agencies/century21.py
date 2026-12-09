"""
century21.py

Scraper for Century 21 Paris residential apartment rentals.
"""

from __future__ import annotations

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
    is_non_residential,
    parse_price,
)
from utils.utils import log

PROVIDER = "Century 21"
BASE_URL = "https://www.century21.fr"
URL = f"{BASE_URL}/annonces/f/location-appartement/d-75_paris/"


class Century21Scraper(AgencyScraper):
    slug = "century21"
    provider = PROVIDER

    async def scrape(self, client: httpx.AsyncClient) -> list[Listing]:
        soup = await fetch_soup(client, URL)
        listings: list[Listing] = []
        seen_ids: set[str] = set()

        for card in soup.find_all("div", class_=re.compile(r"c-the-property-thumbnail-with-content")):
            link_tag = card.find("a", href=re.compile(r"/trouver_logement/detail/\d+"))
            if link_tag is None or not link_tag.get("href"):
                continue

            href = link_tag["href"].strip()
            id_match = re.search(r"/detail/(\d+)", href)
            if not id_match:
                continue
            item_id = id_match.group(1)
            if item_id in seen_ids:
                continue

            card_text = " ".join(card.get_text(" ", strip=True).split())
            if is_non_residential(card_text):
                continue

            address, arr = format_paris_address(card_text)
            if not address or arr is None:
                continue

            price_match = re.search(r"(\d[\d\s\u00a0\u202f]*€)", card_text)
            if not price_match:
                continue
            price_eur = parse_price(price_match.group(1))
            size_m2 = extract_size_m2(card_text)
            if price_eur <= 0 or size_m2 <= 0:
                continue

            seen_ids.add(item_id)
            url = href if href.startswith("http") else f"{BASE_URL}{href}"

            fallback_imgs: list[str] = []
            for img in card.find_all("img"):
                src = (img.get("data-src") or img.get("src") or "").strip()
                if "/imagesBien/" in src:
                    full = src if src.startswith("http") else f"{BASE_URL}{src}"
                    if full not in fallback_imgs:
                        fallback_imgs.append(full)

            listing = Listing(
                item_id=item_id,
                provider=PROVIDER,
                url=url,
                address=address,
                size=format_size(size_m2),
                price=format_price(price_eur),
                price_eur=price_eur,
                size_m2=size_m2,
                images=fallback_imgs[:10],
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

        detail_text = " ".join(detail_soup.get_text(" ", strip=True).split())
        listing.raw_text = f"{listing.raw_text} {detail_text}"
        apply_extracted_metadata(listing, detail_text)

        # Prefer high-resolution photos belonging to this listing (same agency/ref prefix)
        images: list[str] = []
        seen: set[str] = set()
        first_prefix: str | None = None
        for img in detail_soup.find_all("img"):
            src = (img.get("data-src") or img.get("src") or "").strip()
            if "/imagesBien/s3/" not in src or "_8_" not in src:
                continue
            # Match prefix like /imagesBien/s3/202/3707/c21_202_3707_674_ to skip similar listings
            prefix_match = re.match(r"(/imagesBien/s3/\d+/\d+/c21_\d+_\d+_\d+_)", src)
            if prefix_match:
                if first_prefix is None:
                    first_prefix = prefix_match.group(1)
                elif prefix_match.group(1) != first_prefix:
                    continue
            full_url = src if src.startswith("http") else f"{BASE_URL}{src}"
            if full_url not in seen:
                seen.add(full_url)
                images.append(full_url)
                if len(images) >= 10:
                    break

        if images:
            listing.images = images[:10]
        return listing
