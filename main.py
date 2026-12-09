"""
main.py

Entry point: opens a DB connection, runs all agency scrapers, then closes the connection.
Supports ``--preview`` to send a handful of live sample notifications without touching the DB.
"""

import asyncio
from io import BytesIO
import re
import sys

import psycopg2.extensions
import requests

import utils.db_connexion as db_connexion
from agencies.brews import notify_brews_results
from agencies.ca import notify_ca_results
from agencies.cattalanjohnson import notify_cattalanjohnson_results
from agencies.cdc import PROVIDER as CDC_PROVIDER, URL as CDC_URL, notify_cdc_results
from agencies.citya import notify_citya_results
from agencies.concordia import notify_concordia_results
from agencies.dupleix import notify_dupleix_results
from agencies.etoile import notify_etoile_results
from agencies.gestia import notify_gestia_results
from agencies.gtf import notify_gtf_results
from agencies.inli import PROVIDER as INLI_PROVIDER, URL as INLI_URL, notify_inli_results
from agencies.oralia import notify_oralia_results
from agencies.pgi import notify_pgi_results
from agencies.pichet import notify_pichet_results
from agencies.wizi import notify_wizi_results
from utils.http import fetch
from utils.notify import send_notification
from utils.utils import check_price_in_range, log


async def scrape_all_agencies(conn: psycopg2.extensions.connection) -> None:
    await notify_gtf_results(conn)
    await notify_cattalanjohnson_results(conn)
    await notify_concordia_results(conn)
    await notify_cdc_results(conn)
    await notify_inli_results(conn)
    await notify_ca_results(conn)
    await notify_brews_results(conn)
    await notify_dupleix_results(conn)
    await notify_gestia_results(conn)
    await notify_pichet_results(conn)
    await notify_citya_results(conn)
    await notify_oralia_results(conn)
    await notify_etoile_results(conn)
    await notify_pgi_results(conn)
    await notify_wizi_results(conn)


async def send_preview_samples() -> None:
    """Send up to 3 live sample notifications without reading or writing the database.

    Samples sent:
      1. CDC Habitat listing WITH photos (tests carousel + minimap)
      2. CDC Habitat listing WITHOUT photos (tests no-photo layout + minimap)
      3. In'li listing WITH photos (tests In'li carousel extraction + multipart upload)
    """
    log("Running in preview mode (no DB reads/writes)", "Preview")

    # 1 & 2. CDC Habitat: 1 with photos + 1 without photos
    cdc_soup = fetch(CDC_URL)
    sent_cdc_with_img = False
    sent_cdc_no_img = False
    for house in cdc_soup.find_all("article", {"class": "residenceCard"}):
        if sent_cdc_with_img and sent_cdc_no_img:
            break
        address_tag = house.find("div", {"class": "location small"})
        link_tag = house.find("a")
        price_tag = house.find("div", {"class": "price"})
        h3_tag = house.find("h3", {"class": "h4"})
        if not all([address_tag, link_tag, price_tag, h3_tag]) or not link_tag.get("href"):
            continue
        address = address_tag.text.strip()
        if not (re.search(r"\b75\d{3}\b", address) or address.upper() == "PARIS"):
            continue
        price = price_tag.text.strip()
        size_match = re.search(r"(\d+(?:[.,]\d+)?)\s*m²", h3_tag.get_text(strip=True))
        size = f"{size_match.group(1).replace(',', '.')} m²" if size_match else "0 m²"
        if not check_price_in_range(price, size):
            continue
        images = [img.get("src").strip() for img in house.find_all("img") if img.get("src")]
        url = link_tag.get("href").strip()
        if images and not sent_cdc_with_img:
            log(f"Preview CDC (with {len(images)} photos): {address} - {size} - {price}", "Preview")
            await send_notification(CDC_PROVIDER, address, size, price, url, images)
            sent_cdc_with_img = True
        elif not images and not sent_cdc_no_img:
            log(f"Preview CDC (no photos): {address} - {size} - {price}", "Preview")
            await send_notification(CDC_PROVIDER, address, size, price, url, images)
            sent_cdc_no_img = True

    # 3. In'li: 1 listing with carousel photos
    inli_soup = fetch(INLI_URL)
    featured_parent = inli_soup.find("div", {"class": "featured-items white-background"})
    if featured_parent:
        for house in featured_parent.find_all("div", {"class": "featured-item"}):
            link_tag = house.find("a")
            if link_tag is None or not link_tag.get("href"):
                continue
            url = "https://www.inli.fr" + link_tag.get("href").strip()
            price_div = house.find("div", {"class": "featured-price"})
            details_div = house.find("div", {"class": "featured-details"})
            price_span = price_div.find("span", {"class": "demi-condensed"}) if price_div else None
            size_span = details_div.find("span") if details_div else None
            price = price_span.get_text(strip=True) if price_span else "0 €"
            size_match = re.search(r"(\d+(?:[.,]\d+)?)\s*m²", size_span.get_text(strip=True) if size_span else "0")
            size = f"{size_match.group(1).replace(',', '.')} m²" if size_match else "0 m²"
            if not check_price_in_range(price, size):
                continue
            house_details = fetch(url)
            postal_match = re.search(r"\b(75\d{3})\b", url)
            address = f"Paris ({postal_match.group(1)})" if postal_match else "Paris"
            img_tags = house_details.find_all("img", class_="advert-carousel-image")
            images = []
            for img_tag in img_tags[:10]:
                src = img_tag.get("src", "").strip()
                if src:
                    try:
                        r = requests.get(src, headers={"User-Agent": "Mozilla/5.0"}, timeout=10)
                        if r.ok:
                            images.append(BytesIO(r.content))
                    except requests.RequestException:
                        pass
            if images:
                log(f"Preview Inli (with {len(images)} photos): {address} - {size} - {price}", "Preview")
                await send_notification(INLI_PROVIDER, address, size, price, url, images)
                break


def main() -> None:
    if "--preview" in sys.argv:
        asyncio.run(send_preview_samples())
        return

    conn = db_connexion.get_connexion()
    try:
        asyncio.run(scrape_all_agencies(conn))
    finally:
        conn.close()


if __name__ == "__main__":
    main()
