"""
cdc.py

Scraper for CDC Habitat (bailleur institutionnel / loyer maîtrisé).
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
    extract_size_m2,
    format_price,
    format_size,
    parse_price,
)

PROVIDER = "CDC Habitat"
URL = (
    "https://www.cdc-habitat.fr/Recherche/show/cdTypage=Location&order=nb_loyer_total"
    "&pagerGo=&newSearch=true&lbLieu=Paris%3B&cdTypeBien%5B%5D=Appartement&cdTypeBien%5B%5D=Maison"
    "&nbLoyerMin=&nbLoyerMax=&nbSurfaceMin=&nbSurfaceMax=&"
)


class CdcScraper(AgencyScraper):
    slug = "cdc"
    provider = PROVIDER

    async def scrape(self, client: httpx.AsyncClient) -> list[Listing]:
        soup = await fetch_soup(client, URL)
        listings: list[Listing] = []

        # FRAGILE: listing cards are <article class="residenceCard">
        for house in soup.find_all("article", {"class": "residenceCard"}):
            address_tag = house.find("div", {"class": "location small"})
            link_tag = house.find("a", href=True)
            price_tag = house.find("div", {"class": "price"})
            h3_tag = house.find("h3", {"class": "h4"})
            if not all([address_tag, link_tag, price_tag, h3_tag]):
                continue

            address = address_tag.get_text(" ", strip=True)
            if not (re.search(r"\b75\d{3}\b", address) or address.upper() == "PARIS"):
                continue  # Strictly keep Paris intra-muros

            url = link_tag["href"].strip()
            item_id = url.rsplit("/", 1)[-1]

            raw_price = price_tag.get_text(" ", strip=True)
            price_eur = parse_price(raw_price)
            size_m2 = extract_size_m2(h3_tag.get_text(" ", strip=True))
            images = [
                img.get("src").strip()
                for img in house.find_all("img")
                if img.get("src") and img.get("src").strip()
            ]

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
                images=images[:10],
                arrondissement=extract_paris_arrondissement(f"{address} {url}"),
                raw_text=card_text,
            )
            apply_extracted_metadata(listing, card_text)
            listings.append(listing)

        return listings
