"""
inli.py

Scraper for In'li (logement intermédiaire — Action Logement).
"""

from __future__ import annotations

import httpx

from agencies.base import AgencyScraper
from utils.http import DEFAULT_USER_AGENT, download_images, fetch_soup
from utils.models import Listing
from utils.parsing import (
    apply_extracted_metadata,
    extract_paris_arrondissement,
    extract_paris_postcode,
    extract_size_m2,
    format_arrondissement,
    format_price,
    format_size,
    parse_price,
)
from utils.utils import MAX_PRICE, MIN_SIZE, log

PROVIDER = "Inli"
URL = (
    "https://www.inli.fr/locations/offres/paris-departement_d:75/"
    f"?price_min=0&price_max={MAX_PRICE}&area_min={MIN_SIZE}&area_max=200"
    "&room_min=0&room_max=5&bedroom_min=0&bedroom_max=5&lat=&lng=&zoom=&radius="
)


class InliScraper(AgencyScraper):
    slug = "inli"
    provider = PROVIDER

    async def scrape(self, client: httpx.AsyncClient) -> list[Listing]:
        soup = await fetch_soup(client, URL)
        # FRAGILE: all listings are inside <div class="featured-items white-background">
        featured_parent = soup.find("div", {"class": "featured-items white-background"})
        if featured_parent is None:
            log("Featured items wrapper not found — site may be unavailable or blocking", PROVIDER)
            return []

        listings: list[Listing] = []
        for house in featured_parent.find_all("div", {"class": "featured-item"}):
            link_tag = house.find("a", href=True)
            if link_tag is None:
                continue

            href = link_tag["href"].strip()
            item_id = href.rsplit("/", 1)[-1]
            url = href if href.startswith("http") else f"https://www.inli.fr{href}"

            price_div = house.find("div", {"class": "featured-price"})
            details_div = house.find("div", {"class": "featured-details"})

            raw_price = "0 €"
            if price_div:
                price_span = price_div.find("span", {"class": "demi-condensed"})
                if price_span:
                    raw_price = price_span.get_text(strip=True) or "0 €"

            size_m2 = 0.0
            details_text = details_div.get_text(" ", strip=True) if details_div else ""
            if details_div:
                size_span = details_div.find("span")
                size_m2 = extract_size_m2(size_span.get_text(strip=True) if size_span else details_text)

            price_eur = parse_price(raw_price)
            postcode = extract_paris_postcode(url)
            arr = extract_paris_arrondissement(url)
            if postcode and arr is not None:
                address = f"Paris {format_arrondissement(arr)} ({postcode})"
            elif postcode:
                address = f"Paris ({postcode})"
            else:
                address = "Paris"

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
                arrondissement=arr,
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
            log(f"Could not fetch detail page on {listing.url}: {exc}", PROVIDER)
            return listing

        detail_text = detail_soup.get_text(" ", strip=True)
        listing.raw_text = f"{listing.raw_text} {detail_text}"
        apply_extracted_metadata(listing, detail_text)

        img_tags = detail_soup.find_all("img", class_="advert-carousel-image")
        if not img_tags:
            images_div = detail_soup.find("div", {"class": "advert-page-images"})
            img_tags = images_div.find_all("img") if images_div else []

        img_urls = [
            img.get("src", "").strip()
            for img in img_tags[:10]
            if img.get("src", "").strip()
        ]
        # In'li CDN blocks Telegram's remote fetcher, so download concurrently as BytesIO
        listing.images = await download_images(
            client, img_urls, headers={"User-Agent": DEFAULT_USER_AGENT}, limit=10
        )
        return listing
