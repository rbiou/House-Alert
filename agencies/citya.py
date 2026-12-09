"""
citya.py

Scraper for Citya Immobilier (gestion locative & parc investisseurs / Pinel).
"""

import re
from traceback import print_exc

import psycopg2.extensions

from utils.db import is_notified, mark_notified
from utils.http import fetch
from utils.notify import send_notification
from utils.utils import check_price_in_range, log

PROVIDER = 'Citya Immobilier'
BASE_URL = 'https://www.citya.com'
URL = f'{BASE_URL}/annonces/location/appartement/paris-75'

_NON_RESIDENTIAL_KEYWORDS = ('parking', 'garage', 'box', 'local', 'commerce', 'bureau', 'cave')


def _extract_detail_images(url: str, fallback_images: list[str]) -> list[str]:
    """Fetch full gallery images from the Citya listing detail page."""
    images: list[str] = []
    seen: set[str] = set()
    try:
        detail_soup = fetch(url)
        for img in detail_soup.find_all('img'):
            src = (img.get('src') or img.get('data-src') or '').strip()
            if '/media/images/agences/biens/' not in src:
                continue
            full_url = src if src.startswith('http') else f'{BASE_URL}{src}'
            if full_url not in seen:
                seen.add(full_url)
                images.append(full_url)
                if len(images) >= 10:
                    break
    except Exception:
        log(f'Could not fetch detail gallery on {url}', PROVIDER)

    return images[:10] if images else fallback_images[:10]


async def notify_citya_results(conn: psycopg2.extensions.connection) -> None:
    try:
        log('Start scraping agency...', PROVIDER)

        soup = fetch(URL)
        # FRAGILE: listing cards are <div class="property-card" data-itemid="..." data-price="...">
        cards = soup.find_all('div', class_='property-card')
        log(f'{len(cards)} house(s) found', PROVIDER)

        db_cursor = conn.cursor()

        for card in cards:
            category = (card.get('data-category') or '').lower()
            if any(kw in category for kw in _NON_RESIDENTIAL_KEYWORDS):
                continue

            link_tag = card.find('a', attrs={'data-expand-link-interactif': True}) or card.find(
                'a', href=re.compile(r'/annonces/location/')
            )
            if link_tag is None or not link_tag.get('href'):
                continue

            href = link_tag.get('href').strip()
            url = href if href.startswith('http') else f'{BASE_URL}{href}'

            card_text = card.get_text(' ', strip=True)
            postal_match = re.search(r'\b(750(?:0[1-9]|1[0-9]|20))\b', f'{card_text} {url}')
            if not postal_match:
                continue  # Strictly keep Paris intra-muros

            postal = postal_match.group(1)
            arr = int(postal[-2:])
            address = f'Paris {arr}e ({postal})'

            item_id = (card.get('data-itemid') or href.rstrip('/').rsplit('/', 1)[-1]).strip()

            raw_price = (card.get('data-price') or '').strip()
            if raw_price:
                price = f'{raw_price} €'
            else:
                pm = re.search(r'(\d[\d\s\u00a0\u202f]*€)', card_text)
                if not pm:
                    continue
                price = pm.group(1)

            item_name = (card.get('data-itemname') or card_text)
            size_match = re.search(r'(\d+(?:[.,]\d+)?)\s*m²', item_name, re.I)
            size = f"{size_match.group(1).replace(',', '.')} m²" if size_match else '0 m²'

            log(f'Check if {item_id} deal already notified', PROVIDER)
            if is_notified(db_cursor, item_id, PROVIDER):
                log('Already notified', PROVIDER)
                continue

            if check_price_in_range(price, size):
                fallback_images: list[str] = []
                for img in card.find_all('img'):
                    src = (img.get('src') or img.get('data-src') or '').strip()
                    if '/media/images/agences/biens/' in src:
                        full = src if src.startswith('http') else f'{BASE_URL}{src}'
                        if full not in fallback_images:
                            fallback_images.append(full)

                images = _extract_detail_images(url, fallback_images)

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

        log('Closing db cursor...', PROVIDER)
        db_cursor.close()

    except Exception:
        log('Exception caught', PROVIDER)
        print_exc()
