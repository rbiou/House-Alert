"""
concordia.py

Scraper for Agence Concordia (administrateur de biens parisien).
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
from utils.utils import log

PROVIDER = "CONCORDIA"
URL = "https://agenceconcordia.com/nos-appartements-a-la-location/"


class ConcordiaScraper(AgencyScraper):
    slug = "concordia"
    provider = PROVIDER

    async def scrape(self, client: httpx.AsyncClient) -> list[Listing]:
        soup = await fetch_soup(client, URL)
        listings: list[Listing] = []

        for house in soup.find_all("div", {"class": "col-md-6 listing_wrapper"}):
            location_div = house.find("div", {"class": "property_location_image"})
            if location_div is None:
                continue
            city_links = location_div.find_all("a")
            if not city_links or city_links[-1].get_text(strip=True) != "Paris":
                continue

            item_id = (house.get("data-listid") or "").strip()
            url = (house.get("data-modal-link") or "").strip()
            if not item_id or not url:
                continue

            price_tag = house.find("div", {"class": "listing_unit_price_wrapper"})
            size_tag = house.find("span", {"class": "infosize"})
            address_tag = house.find("h4")
            if not all([price_tag, size_tag, address_tag]):
                continue

            # Concordia uses '.' as a thousands separator in prices
            raw_price = price_tag.get_text(" ", strip=True).replace(".", "")
            price_eur = parse_price(raw_price)
            size_span = size_tag.find("span")
            size_m2 = parse_size((size_span or size_tag).get_text(strip=True))
            address = address_tag.get_text(" ", strip=True)

            card_text = house.get_text(" ", strip=True)
            listing = Listing(
                item_id=item_id,
                provider=PROVIDER,
                url=url,
                address=address,
                size=format_size(size_m2),
                price=format_price(price_eur) if price_eur > 0 else raw_price,
                price_eur=price_eur,
                size_m2=size_m2,
                arrondissement=extract_paris_arrondissement(f"{address} {url}"),
                raw_text=card_text,
            )
            apply_extracted_metadata(listing, card_text)
            listings.append(listing)

        return listings

    async def enrich(self, client: httpx.AsyncClient, listing: Listing) -> Listing | None:
        # Only fetched for NEW listings that already passed price/size filtering!
        try:
            detail_soup = await fetch_soup(client, listing.url)
        except Exception as exc:
            log(f"Could not fetch detail gallery on {listing.url}: {exc}", PROVIDER)
            return listing

        detail_text = detail_soup.get_text(" ", strip=True)
        listing.raw_text = f"{listing.raw_text} {detail_text}"
        apply_extracted_metadata(listing, detail_text)

        gallery = detail_soup.find("div", {"class": "gallery_wrapper"})
        images: list[str] = []
        if gallery:
            for div in gallery.find_all("div", class_="image_gallery"):
                style = div.get("style", "")
                if "(" in style and ")" in style:
                    img_url = style.split("(")[1].split(")")[0].strip("'\" ")
                    images.append(re.sub(r"-\d+x\d+\.", ".", img_url))

        listing.images = images[:10]
        return listing
