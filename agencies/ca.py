"""
ca.py

Scraper for Crédit Agricole Immobilier (gestion locative / résidences récentes & Pinel).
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

PROVIDER = "Crédit Agricole Immobilier"
URL = (
    f"https://www.ca-immobilier.fr/louer/recherche?minarea={MIN_SIZE}&maxprice={MAX_PRICE}&sortby="
    "&codes=75000%3Aparis%3A75056&sections=location&types=appartment"
    "&zones=&distance=0&displayMode=mosaic"
)


class CaScraper(AgencyScraper):
    slug = "ca"
    provider = PROVIDER

    async def scrape(self, client: httpx.AsyncClient) -> list[Listing]:
        soup = await fetch_soup(client, URL)
        listings: list[Listing] = []

        for house in soup.find_all("article", {"class": "sub_card-entities"}):
            if not house.find("div", {"class": "sub_card-entities--infos"}):
                continue

            link_tag = house.find("a", {"data-tc-category": "Bouton biens"}, href=True)
            if link_tag is None:
                continue

            href = link_tag["href"].strip()
            item_id = href.rsplit("/", 1)[-1]
            url = href if href.startswith("http") else f"https://www.ca-immobilier.fr{href}"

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

        price_tag = detail_soup.find("strong", {"class": "mention-charge-comprise"})
        size_tag = detail_soup.find("h4", {"class": "picto_surface"})
        title_tag = detail_soup.find("h3", {"class": "prog_title"})
        city_tag = detail_soup.find("h3", {"class": "prog_city"})

        if not all([price_tag, size_tag, title_tag, city_tag]):
            return None

        price_eur = parse_price(price_tag.get_text(strip=True))
        size_span = size_tag.find("span")
        size_m2 = parse_size((size_span or size_tag).get_text(strip=True))
        address = f"{title_tag.get_text(strip=True)}, {city_tag.get_text(strip=True)}"

        images_div = detail_soup.find(
            "div", {"class": "block_apercu-bien__bg block_apercu-bien__bg--partial"}
        )
        images = [
            (
                img.get("src").strip()
                if img.get("src", "").strip().startswith("http")
                else "https://www.ca-immobilier.fr" + img.get("src").strip()
            )
            for img in (images_div.find_all("img") if images_div else [])
            if img.get("src") and img.get("src").strip()
        ]

        detail_text = detail_soup.get_text(" ", strip=True)
        listing.address = address
        listing.arrondissement = extract_paris_arrondissement(f"{address} {listing.url}")
        listing.price_eur = price_eur
        listing.price = format_price(price_eur)
        listing.size_m2 = size_m2
        listing.size = format_size(size_m2)
        listing.images = images[:10]
        listing.charges_included = True
        listing.raw_text = f"{listing.raw_text} {detail_text}"
        apply_extracted_metadata(listing, detail_text)
        return listing
