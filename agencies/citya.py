"""
citya.py

Scraper for Citya Immobilier (gestion locative & parc investisseurs / Pinel).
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

PROVIDER = "Citya Immobilier"
BASE_URL = "https://www.citya.com"
URL = f"{BASE_URL}/annonces/location/appartement/paris-75"


class CityaScraper(AgencyScraper):
    slug = "citya"
    provider = PROVIDER

    async def scrape(self, client: httpx.AsyncClient) -> list[Listing]:
        soup = await fetch_soup(client, URL)
        listings: list[Listing] = []

        for card in soup.find_all("div", class_="property-card"):
            category = (card.get("data-category") or "").lower()
            if is_non_residential(category):
                continue

            link_tag = card.find("a", attrs={"data-expand-link-interactif": True}) or card.find(
                "a", href=re.compile(r"/annonces/location/")
            )
            if link_tag is None or not link_tag.get("href"):
                continue

            href = link_tag["href"].strip()
            url = href if href.startswith("http") else f"{BASE_URL}{href}"

            card_text = card.get_text(" ", strip=True)
            address, arr = format_paris_address(card_text, fallback_url=url)
            if not address or arr is None:
                continue  # Strictly keep Paris intra-muros

            item_id = (card.get("data-itemid") or href.rstrip("/").rsplit("/", 1)[-1]).strip()

            raw_price = (card.get("data-price") or "").strip()
            if not raw_price:
                pm = re.search(r"(\d[\d\s\u00a0\u202f]*€)", card_text)
                if not pm:
                    continue
                raw_price = pm.group(1)
            price_eur = parse_price(raw_price)

            item_name = card.get("data-itemname") or card_text
            size_m2 = extract_size_m2(item_name) or extract_size_m2(card_text)

            fallback_images: list[str] = []
            for img in card.find_all("img"):
                src = (img.get("src") or img.get("data-src") or "").strip()
                if "/media/images/agences/biens/" in src:
                    full = src if src.startswith("http") else f"{BASE_URL}{src}"
                    if full not in fallback_images:
                        fallback_images.append(full)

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
                arrondissement=arr,
                raw_text=card_text,
            )
            apply_extracted_metadata(listing, f"{item_name} {card_text}")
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

            for img in detail_soup.find_all("img"):
                src = (img.get("src") or img.get("data-src") or "").strip()
                if "/media/images/agences/biens/" not in src:
                    continue
                full_url = src if src.startswith("http") else f"{BASE_URL}{src}"
                if full_url not in seen:
                    seen.add(full_url)
                    images.append(full_url)
                    if len(images) >= 10:
                        break
        except Exception as exc:
            log(f"Could not fetch detail gallery on {listing.url}: {exc}", PROVIDER)

        if images:
            listing.images = images[:10]
        return listing
