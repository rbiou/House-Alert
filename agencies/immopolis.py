"""
immopolis.py

Scraper for Immopolis (agence parisienne indépendante & gestion locative — Paris 18e, 17e, 9e...).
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

PROVIDER = "Immopolis"
URL = "https://www.immopolis.fr/annonces/locations-status/"
_MAX_PAGES = 5


class ImmopolisScraper(AgencyScraper):
    slug = "immopolis"
    provider = PROVIDER

    async def scrape(self, client: httpx.AsyncClient) -> list[Listing]:
        listings: list[Listing] = []
        seen_ids: set[str] = set()

        for page in range(1, _MAX_PAGES + 1):
            page_url = URL if page == 1 else f"{URL}page/{page}/"
            try:
                soup = await fetch_soup(client, page_url)
            except Exception as exc:
                if page == 1:
                    raise
                log(f"Stopping pagination at page {page}: {exc}", PROVIDER)
                break

            page_found = 0
            for article in soup.find_all("div", class_="list_annonce_single"):
                link_tag = article.find("a", href=re.compile(r"/annonce/\d+"))
                if link_tag is None or not link_tag.get("href"):
                    continue

                url = link_tag["href"].strip()
                id_match = re.search(r"/annonce/(\d+)", url)
                item_id = id_match.group(1) if id_match else url.rstrip("/").rsplit("/", 1)[-1]
                if item_id in seen_ids:
                    continue

                card_text = " ".join(article.get_text(" ", strip=True).split())
                if is_non_residential(card_text):
                    continue

                address, arr = format_paris_address(card_text)
                if not address:
                    continue

                price_match = re.search(r"(\d[\d\s\u00a0\u202f]*€)", card_text)
                if not price_match:
                    continue
                price_eur = parse_price(price_match.group(1))
                size_m2 = extract_size_m2(card_text)
                if price_eur <= 0 or size_m2 <= 0:
                    continue

                seen_ids.add(item_id)
                page_found += 1

                img_tag = article.find("img")
                fallback_img = (
                    (img_tag.get("data-src") or img_tag.get("src") or "").strip()
                    if img_tag
                    else None
                )

                listing = Listing(
                    item_id=item_id,
                    provider=PROVIDER,
                    url=url,
                    address=address,
                    size=format_size(size_m2),
                    price=format_price(price_eur),
                    price_eur=price_eur,
                    size_m2=size_m2,
                    images=[fallback_img] if fallback_img and fallback_img.startswith("http") else [],
                    arrondissement=arr,
                    raw_text=card_text,
                )
                apply_extracted_metadata(listing, card_text)
                listings.append(listing)

            if page_found == 0 or not soup.find("a", href=re.compile(rf"/page/{page + 1}/")):
                break

        return listings

    async def enrich(self, client: httpx.AsyncClient, listing: Listing) -> Listing | None:
        images: list[str] = []
        seen: set[str] = set()
        try:
            detail_soup = await fetch_soup(client, listing.url)
            detail_text = " ".join(detail_soup.get_text(" ", strip=True).split())
            listing.raw_text = f"{listing.raw_text} {detail_text}"
            apply_extracted_metadata(listing, detail_text)

            raw_html = str(detail_soup)
            for img_url in re.findall(
                r"https://www\.immopolis\.fr/wp-content/uploads/annonces/[^\s\"'<>]+\.(?:jpg|jpeg|png|webp)",
                raw_html,
                re.I,
            ):
                if re.search(r"-\d+x\d+\.(?:jpg|jpeg|png|webp)$", img_url, re.I):
                    continue
                if img_url not in seen:
                    seen.add(img_url)
                    images.append(img_url)
                    if len(images) >= 10:
                        break
        except Exception as exc:
            log(f"Could not fetch detail gallery on {listing.url}: {exc}", PROVIDER)

        if images:
            listing.images = images[:10]
        return listing
