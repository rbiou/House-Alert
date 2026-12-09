"""
gtf.py

Scraper for GTF (gestionnaire d'immeubles parisiens).
"""

from __future__ import annotations

import re

import httpx

from agencies.base import AgencyScraper
from utils.http import fetch_soup
from utils.models import Listing
from utils.parsing import (
    apply_extracted_metadata,
    extract_paris_arrondissement,
    format_price,
    format_size,
    parse_price,
    parse_size,
)
from utils.utils import MIN_SIZE, log

PROVIDER = "GTF"
URL = "https://www.gtf.fr/fr/liste-des-biens-loueur"


class GtfScraper(AgencyScraper):
    slug = "gtf"
    provider = PROVIDER

    async def scrape(self, client: httpx.AsyncClient) -> list[Listing]:
        soup = await fetch_soup(client, URL)
        listings: list[Listing] = []

        for house in soup.find_all("div", {"class": "property property__search-item"}):
            link_tag = house.find("a", {"class": "link__property full-link"}, href=True)
            if link_tag is None:
                continue

            href = link_tag["href"].strip()
            item_id = href.rsplit("-", 1)[-1]
            url = href if href.startswith("http") else f"https://www.gtf.fr{href}"

            summary_div = house.find("div", {"class": "property__summary"})
            first_div = summary_div.find("div") if summary_div else None
            if first_div is None:
                continue
            city = re.sub(r"\s+", "", first_div.get_text().split("-")[0]).upper()
            if city != "PARIS":
                continue

            size_div = house.find("div", {"class": "property-surface property-data--center"})
            if size_div is None:
                continue
            size_m2 = parse_size(size_div.get_text(strip=True))
            if size_m2 < MIN_SIZE:
                continue

            images = [
                (
                    img.get("src").strip()
                    if img.get("src", "").strip().startswith("http")
                    else "https://www.gtf.fr" + img.get("src").strip()
                )
                for img in house.find_all("img")
                if img.get("src") and img.get("src").strip()
            ]

            card_text = house.get_text(" ", strip=True)
            listing = Listing(
                item_id=item_id,
                provider=PROVIDER,
                url=url,
                address="Paris",
                size=format_size(size_m2),
                size_m2=size_m2,
                images=images[:10],
                arrondissement=extract_paris_arrondissement(f"{card_text} {url}"),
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
            return None

        price_tag = detail_soup.find("span", {"class": "price"})
        if price_tag is None:
            return None

        price_eur = parse_price(price_tag.get_text(strip=True))
        detail_text = detail_soup.get_text(" ", strip=True)

        listing.price_eur = price_eur
        listing.price = format_price(price_eur)
        listing.raw_text = f"{listing.raw_text} {detail_text}"
        if listing.arrondissement is None:
            listing.arrondissement = extract_paris_arrondissement(detail_text)
        apply_extracted_metadata(listing, detail_text)
        return listing
