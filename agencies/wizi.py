"""
wizi.py

Scraper for Wizi (direct propriétaire sans frais d'agence).
"""

import json
import re
from traceback import print_exc

import psycopg2.extensions

from utils.db import is_notified, mark_notified
from utils.http import fetch
from utils.notify import send_notification
from utils.utils import check_price_in_range, log

PROVIDER = 'Wizi'
URL = 'https://www.wizi.io/annonces/paris-75'
_MAX_PAGES = 5

_EXCLUDED_TITLE_KEYWORDS = ('colocation', 'chambre chez', 'parking', 'garage', 'box', 'local')


def _extract_itemlist(soup) -> list[dict]:
    """Parse Schema.org ItemList listings from JSON-LD scripts."""
    items: list[dict] = []
    for script in soup.find_all('script', type='application/ld+json'):
        raw = script.string or script.get_text()
        if not raw:
            continue
        try:
            data = json.loads(raw)
        except json.JSONDecodeError:
            continue
        nodes = data.get('@graph', [data]) if isinstance(data, dict) else (data if isinstance(data, list) else [])
        for node in nodes:
            if isinstance(node, dict) and node.get('@type') == 'ItemList':
                for entry in node.get('itemListElement', []):
                    item = entry.get('item') if isinstance(entry, dict) else None
                    if isinstance(item, dict):
                        items.append(item)
    return items


def _fetch_detail_info(url: str, fallback_image: str | None) -> tuple[str, list[str]]:
    """Fetch Paris postal code (750xx) and gallery images from a Wizi listing detail page."""
    address = 'Paris'
    images: list[str] = []
    seen: set[str] = set()
    try:
        detail_soup = fetch(url)
        raw_html = str(detail_soup)
        postal_match = re.search(r'\b(750(?:0[1-9]|1[0-9]|20))\b', detail_soup.get_text(' ', strip=True))
        if postal_match:
            postal = postal_match.group(1)
            arr = int(postal[-2:])
            address = f'Paris {arr}e ({postal})'

        for img_url in re.findall(r'https://app\.wizi\.eu/api/document-public/\d+', raw_html):
            if img_url not in seen:
                seen.add(img_url)
                images.append(img_url)
                if len(images) >= 10:
                    break
    except Exception:
        log(f'Could not fetch detail page on {url}', PROVIDER)

    if not images and fallback_image:
        images.append(fallback_image)
    return address, images[:10]


async def notify_wizi_results(conn: psycopg2.extensions.connection) -> None:
    try:
        log('Start scraping agency...', PROVIDER)

        db_cursor = conn.cursor()
        seen_ids: set[str] = set()
        total_paris = 0

        for page in range(1, _MAX_PAGES + 1):
            page_url = URL if page == 1 else f'{URL}?page={page}'
            try:
                soup = fetch(page_url)
            except Exception:
                log(f'Could not fetch page {page} — stopping pagination', PROVIDER)
                break

            items = _extract_itemlist(soup)
            if not items:
                break

            for item in items:
                url = (item.get('url') or '').strip()
                if '/annonces/location/' not in url:
                    continue  # Strictly rentals only (skips /annonces/vente/)

                name = (item.get('name') or '').strip()
                if any(kw in name.lower() for kw in _EXCLUDED_TITLE_KEYWORDS):
                    continue

                locality = ((item.get('address') or {}).get('addressLocality') or '').strip()
                # Strictly keep Paris intra-muros (skips Levallois, Neuilly, Antony, Drancy, etc.)
                if not re.match(r'^paris(?:\s+\d{1,2}[eè]?(?:me)?)?$', locality, re.I):
                    continue

                id_match = re.search(r'/annonces/location/(\d+)', url)
                item_id = id_match.group(1) if id_match else url.rstrip('/').rsplit('/', 1)[-1]
                if item_id in seen_ids:
                    continue
                seen_ids.add(item_id)
                total_paris += 1

                offers = item.get('offers') or {}
                raw_price = offers.get('price')
                floor_size = item.get('floorSize') or {}
                raw_size = floor_size.get('value')
                if raw_price is None or raw_size is None:
                    continue

                price = f'{raw_price} €'
                size = f'{raw_size} m²'

                log(f'Check if {item_id} deal already notified', PROVIDER)
                if is_notified(db_cursor, item_id, PROVIDER):
                    log('Already notified', PROVIDER)
                    continue

                if check_price_in_range(price, size):
                    fallback_img = item.get('image') if isinstance(item.get('image'), str) else None
                    address, images = _fetch_detail_info(url, fallback_img)

                    log(f"New listing: {PROVIDER} - {address} - {size} - {price} => {url}", domain=PROVIDER)
                    await send_notification(
                        provider=PROVIDER,
                        address=address,
                        size=size,
                        price=price,
                        url=url,
                        images=images,
                    )
                    mark_notified(db_cursor, conn, item_id, PROVIDER)
                else:
                    log(f"Not in price/size range. Size: {size}; Price: {price}")

            # Stop if there is no next page link
            if not soup.find('a', href=re.compile(rf'[?&]page={page + 1}\b')):
                break

        log(f'{total_paris} Paris rental(s) scanned', PROVIDER)
        log('Closing db cursor...', PROVIDER)
        db_cursor.close()

    except Exception:
        log('Exception caught', PROVIDER)
        print_exc()
