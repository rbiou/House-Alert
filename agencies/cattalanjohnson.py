"""
cattalanjohnson.py

Scraper for Cattalan Johnson (agence parisienne — mandats directs).
"""

from __future__ import annotations

import re

import httpx

from agencies.base import AgencyScraper
from utils.http import fetch_soup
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

PROVIDER = "Cattalan Johnson"
URL = (
    "https://www.cattalanjohnson.com/fr/recherche.aspx?meuble=-1&nbChambre="
    "&cp=75001,75002,75003,75004,75005,75006,"
    "75007,75008,75009,75010,75011,75012,75013,75014,75015,75016,75017,75018,75019,"
    f"75020&pxmin=0&pxmax={MAX_PRICE}&surfacemin={MIN_SIZE}&surfacemax=0#container"
)


class CattalanJohnsonScraper(AgencyScraper):
    slug = "cattalanjohnson"
    provider = PROVIDER

    async def scrape(self, client: httpx.AsyncClient) -> list[Listing]:
        soup = await fetch_soup(client, URL)
        listings: list[Listing] = []

        for house in soup.find_all("div", {"class": "row liste-biens"}):
            crop_div = house.find("div", {"class": "crop"})
            link_tag = crop_div.find("a", href=True) if crop_div else None
            if link_tag is None:
                continue

            href = link_tag["href"].strip()
            parts = [p for p in href.split("/") if p]
            item_id = parts[-1] if parts else href.rstrip("/").rsplit("/", 1)[-1]
            url = href if href.startswith("http") else f"https://www.cattalanjohnson.com{href}"

            price_tag = house.find("p", {"class": "prix"})
            if price_tag is None:
                continue
            price_eur = parse_price(price_tag.get_text(" ", strip=True))
            if price_eur <= 0 or price_eur > MAX_PRICE:
                continue

            img_tag = house.find("img", {"class": "img-responsive"})
            postal_match = (
                re.search(r"map_(\d+)\.png", img_tag.get("style", "").strip())
                if img_tag
                else None
            )
            if postal_match:
                postcode = postal_match.group(1)
                arr = arrondissement_from_postcode(postcode)
                address = (
                    f"Paris {format_arrondissement(arr)} ({postcode})"
                    if arr is not None
                    else f"Paris {postcode}"
                )
            else:
                arr = None
                address = "Paris"

            card_text = house.get_text(" ", strip=True)
            listing = Listing(
                item_id=item_id,
                provider=PROVIDER,
                url=url,
                address=address,
                price_eur=price_eur,
                price=format_price(price_eur),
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
            return None

        surface_div = detail_soup.find("div", {"id": "content_divSurface", "class": "col-md-3"})
        if surface_div is None:
            return None

        size_m2 = parse_size(surface_div.get_text(strip=True))
        miniature_div = detail_soup.find("div", {"class": "container-miniature no-print"})
        images = [
            (
                img.get("src").strip()
                if img.get("src", "").strip().startswith("http")
                else "https://www.cattalanjohnson.com" + img.get("src").strip()
            )
            for img in (miniature_div.find_all("img") if miniature_div else [])
            if img.get("src") and img.get("src").strip()
        ]

        detail_text = detail_soup.get_text(" ", strip=True)
        listing.size_m2 = size_m2
        listing.size = format_size(size_m2)
        listing.images = images[:10]
        listing.raw_text = f"{listing.raw_text} {detail_text}"
        apply_extracted_metadata(listing, detail_text)
        return listing
