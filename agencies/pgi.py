"""
pgi.py

Scraper for Paris Gestion Immobilier (gestion locative Paris & lots Pinel).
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
    extract_paris_postcode,
    format_price,
    format_size,
    is_non_residential,
    parse_price,
    parse_size,
)
from utils.utils import log

PROVIDER = "Paris Gestion Immobilier"
URL = "https://www.paris-gestion-immobilier.com/"


def _extract_paris_address(title: str, city_badge: str, url: str) -> tuple[str | None, int | None]:
    """Extract a precise Paris street/arrondissement address, or ``(None, None)`` for suburbs."""
    if re.search(r"\b((?!75)\d{5})\b", f"{title} {url}"):
        return (None, None)

    has_paris = (
        city_badge.strip().lower() == "paris"
        or bool(re.search(r"\bparis\b", title, re.I))
        or bool(extract_paris_postcode(f"{title} {url}"))
    )
    if not has_paris:
        return (None, None)

    addr = re.sub(
        r"^(?:appartement|studio|grand studio|duplex|loft)[^–\-]*[–\-]\s*",
        "",
        title,
        flags=re.I,
    ).strip()
    addr = re.sub(
        r"\s*[–\-]\s*(?:\d+\s*pi[eè]ces?|quartier\b).*$",
        "",
        addr,
        flags=re.I,
    ).strip()

    postcode = extract_paris_postcode(f"{addr} {url}")
    arr = extract_paris_arrondissement(f"{addr} {url}")
    if postcode and postcode not in addr:
        addr = f"{addr} ({postcode})"
    elif not postcode and arr is not None:
        addr = f"{addr} (750{arr:02d})"

    return (addr or "Paris", arr)


class PgiScraper(AgencyScraper):
    slug = "pgi"
    provider = PROVIDER

    async def scrape(self, client: httpx.AsyncClient) -> list[Listing]:
        soup = await fetch_soup(client, URL)
        listings: list[Listing] = []

        for card in soup.find_all("article", class_="pgi-listing-card"):
            status_tag = card.find("em")
            status = status_tag.get_text(" ", strip=True).lower() if status_tag else ""
            if status and "disponible" not in status:
                continue

            type_tag = card.find("p", class_="pgi-listing-type")
            prop_type = type_tag.get_text(" ", strip=True).lower() if type_tag else ""
            if is_non_residential(prop_type):
                continue

            photo_link = card.find("a", class_="pgi-listing-photo", href=True)
            if photo_link is None:
                continue
            url = photo_link["href"].strip()
            item_id = url.rstrip("/").rsplit("/", 1)[-1]

            city_span = photo_link.find("span")
            city_badge = city_span.get_text(" ", strip=True) if city_span else ""
            title_tag = card.find("h3")
            title = title_tag.get_text(" ", strip=True) if title_tag else ""

            address, arr = _extract_paris_address(title, city_badge, url)
            if not address:
                continue

            meta_div = card.find("div", class_="pgi-listing-meta")
            if meta_div is None:
                continue
            size_tag = meta_div.find("span")
            price_tag = meta_div.find("strong")
            if size_tag is None or price_tag is None:
                continue

            size_m2 = parse_size(size_tag.get_text(" ", strip=True))
            price_eur = parse_price(price_tag.get_text(" ", strip=True))

            img_tag = card.find("img", class_="pgi-listing-image")
            fallback_img = None
            if img_tag:
                cand = (img_tag.get("data-lazy-src") or img_tag.get("src") or "").strip()
                if cand.startswith("http"):
                    fallback_img = cand

            card_text = card.get_text(" ", strip=True)
            listing = Listing(
                item_id=item_id,
                provider=PROVIDER,
                url=url,
                address=address,
                size=format_size(size_m2),
                price=format_price(price_eur),
                price_eur=price_eur,
                size_m2=size_m2,
                images=[fallback_img] if fallback_img else [],
                arrondissement=arr,
                raw_text=f"{title} {card_text}",
            )
            apply_extracted_metadata(listing, f"{title} {card_text}")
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
                candidate = (
                    img.get("data-lazy-src") or img.get("data-src") or img.get("src") or ""
                ).strip()
                if not candidate.startswith("https://www.paris-gestion-immobilier.com/wp-content/uploads/"):
                    continue
                if "_original" not in candidate:
                    continue
                full_url = re.sub(r"-\d+x\d+(\.(?:jpg|jpeg|png|webp))$", r"\1", candidate, flags=re.I)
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
