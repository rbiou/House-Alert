"""
dupleix.py

Scraper for Agence Dupleix (cabinet indépendant Paris 15e).
"""

from __future__ import annotations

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
from utils.utils import MAX_PRICE, MIN_SIZE, log

PROVIDER = "Agence Dupleix"
URL = (
    "https://www.dupleix.com/index.php?action=searchresults&sortby=prix&sorttype=ASC&ref="
    f"&type=Location&bien=Appartements&Villes=PARIS&prix-min=&prix-max={MAX_PRICE}&Nbre_pieces-min="
    f"&Nbre_pieces-max=&Nbre_ch-min=&Nbre_ch-max=&Surface_h-min={MIN_SIZE}&Surface_h-max="
    "&surface_t-min=&surface_t-max="
)
PREFIX_URL = "https://www.dupleix.com/"


class DupleixScraper(AgencyScraper):
    slug = "dupleix"
    provider = PROVIDER

    async def scrape(self, client: httpx.AsyncClient) -> list[Listing]:
        # FRAGILE: this site uses latin-1 encoding
        soup = await fetch_soup(client, URL, encoding="latin-1")
        listings: list[Listing] = []

        for house in soup.find_all("div", {"class": "single-featured-property mb-50"}):
            link_tag = house.find("a", {"class": "btn south-btn"}, href=True)
            if link_tag is None:
                continue

            href = link_tag["href"].strip()
            item_id = href.rsplit("/")[-1].rsplit("_")[-1].rsplit(".")[0]
            url = href if href.startswith("http") else f"{PREFIX_URL}{href}"

            space_div = house.find("div", class_="space")
            size_span = space_div.find("span") if space_div else None
            if size_span is None:
                continue
            size_m2 = parse_size(size_span.get_text(strip=True))
            if size_m2 < MIN_SIZE:
                continue

            card_text = house.get_text(" ", strip=True)
            listing = Listing(
                item_id=item_id,
                provider=PROVIDER,
                url=url,
                size=format_size(size_m2),
                size_m2=size_m2,
                raw_text=card_text,
            )
            apply_extracted_metadata(listing, card_text)
            listings.append(listing)

        return listings

    async def enrich(self, client: httpx.AsyncClient, listing: Listing) -> Listing | None:
        try:
            detail_soup = await fetch_soup(client, listing.url, encoding="latin-1")
        except Exception as exc:
            log(f"Could not fetch detail page on {listing.url}: {exc}", PROVIDER)
            return None

        price_div = detail_soup.find("div", {"class": "list-price"})
        h1_tag = detail_soup.find("h1")
        if not all([price_div, h1_tag]):
            return None

        price_eur = parse_price(price_div.get_text(strip=True))
        address = h1_tag.get_text(" ", strip=True).split("-")[-1].strip() + " Paris"
        images = [
            (
                a["href"].strip()
                if a["href"].strip().startswith("http")
                else f"{PREFIX_URL}{a['href'].strip()}"
            )
            for a in detail_soup.find_all("a", {"data-fancybox": "gallery"}, href=True)
        ]

        detail_text = detail_soup.get_text(" ", strip=True)
        listing.address = address
        listing.arrondissement = extract_paris_arrondissement(f"{address} {listing.url}")
        listing.price_eur = price_eur
        listing.price = format_price(price_eur)
        listing.images = images[:10]
        listing.raw_text = f"{listing.raw_text} {detail_text}"
        apply_extracted_metadata(listing, detail_text)
        return listing
