"""
brews.py

Scraper for Brews (agence parisienne indépendante).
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

PROVIDER = "Brews"
URL = (
    "https://www.brews.fr/recherche?a=2&b%5B%5D=appt&b%5B%5D=house"
    "&c=Paris%2C+&radius=0&d=0&x=illimit%C3%A9&do_search=Rechercher"
)
PREFIX_URL = "https://www.brews.fr"


class BrewsScraper(AgencyScraper):
    slug = "brews"
    provider = PROVIDER

    async def scrape(self, client: httpx.AsyncClient) -> list[Listing]:
        soup = await fetch_soup(client, URL)
        listings: list[Listing] = []

        for house in soup.find_all("div", {"class": "res_div1"}):
            # Skip already rented listings
            if house.find("div", attrs={"class": "bandeau_small bandeau_text", "data-rel": "loue"}):
                continue

            link_tag = house.find("a", {"class": "prod_details btn small"}, href=True)
            if link_tag is None:
                continue

            href = link_tag["href"].strip()
            item_id = href.rsplit("/")[-1].rsplit("_")[-1].rsplit(".")[0]
            url = href if href.startswith("http") else f"{PREFIX_URL}{href}"

            card_text = house.get_text(" ", strip=True)
            listing = Listing(
                item_id=item_id,
                provider=PROVIDER,
                url=url,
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

        price_tag = detail_soup.find("td", {"itemprop": "price"})
        surface_tag = detail_soup.find("td", string="Surface")
        ville_tag = detail_soup.find("td", string="Ville")
        slideshow = detail_soup.find(class_="prod_slideshow_container")

        if not all([price_tag, surface_tag, ville_tag]):
            return None

        surface_td = surface_tag.find_next_sibling("td")
        ville_td = ville_tag.find_next_sibling("td")
        if surface_td is None or ville_td is None:
            return None

        raw_price = (price_tag.get("content") or price_tag.get_text(strip=True)).strip()
        price_eur = parse_price(raw_price)
        size_m2 = parse_size(surface_td.get_text(strip=True))
        address = ville_td.get_text(" ", strip=True)

        images: list[str] = []
        if slideshow:
            for img in slideshow.find_all("img"):
                src = (img.get("src") or "").strip()
                if src:
                    images.append(re.sub(r"_s\.([^.]+)$", r"_l.\1", src))

        detail_text = detail_soup.get_text(" ", strip=True)
        listing.address = address or "Paris"
        listing.arrondissement = extract_paris_arrondissement(f"{address} {listing.url}")
        listing.price_eur = price_eur
        listing.price = format_price(price_eur)
        listing.size_m2 = size_m2
        listing.size = format_size(size_m2)
        listing.images = images[:10]
        listing.raw_text = f"{listing.raw_text} {detail_text}"
        apply_extracted_metadata(listing, detail_text)
        return listing
