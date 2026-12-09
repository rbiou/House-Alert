"""
pichet.py

Scraper for Pichet Immobilier (parc neuf / Pinel en gestion directe).
"""

import json
import re
from traceback import print_exc

import psycopg2.extensions

from utils.db import is_notified, mark_notified
from utils.http import fetch
from utils.notify import send_notification
from utils.utils import MAX_PRICE, check_price_in_range, log, parse_price

PROVIDER = 'Pichet'
BASE_URL = 'https://www.pichet.fr'
URL = f'{BASE_URL}/location-appartement/ile-de-france/departement-de-paris/paris-75000'

_EXCLUDED_IMG_KEYWORDS = ('encart', 'faites-gerer', 'logo', 'banniere', 'banner', 'icon')


def _extract_size_from_detail(detail_soup) -> str:
    """Extract surface area from JSON-LD Product description or page text."""
    for script in detail_soup.find_all('script', type='application/ld+json'):
        raw = script.string or script.get_text()
        if not raw:
            continue
        try:
            data = json.loads(raw)
        except json.JSONDecodeError:
            continue
        desc = data.get('description', '') if isinstance(data, dict) else ''
        m = re.search(r'(\d+(?:[.,]\d+)?)\s*m(?:²|2)', desc, re.I)
        if m:
            return f"{m.group(1).replace(',', '.')} m²"

    text = detail_soup.get_text(' ', strip=True)
    m = re.search(r'(\d+(?:[.,]\d+)?)\s*m²', text)
    return f"{m.group(1).replace(',', '.')} m²" if m else '0 m²'


def _extract_detail_images(detail_soup, fallback: str | None) -> list[str]:
    """Collect up to 10 high-res apartment photos from the Pichet detail page."""
    images: list[str] = []
    seen: set[str] = set()
    raw_html = str(detail_soup)
    for candidate in re.findall(r'https://pichet-assets-prd\.twic\.pics/uploads/[^\s"\'<>]+', raw_html):
        # Strip trailing twic query params if duplicated, keep clean URL
        clean = candidate.split('?')[0]
        lower = clean.lower()
        if any(kw in lower for kw in _EXCLUDED_IMG_KEYWORDS):
            continue
        if not re.search(r'\.(?:jpg|jpeg|png|webp)$', lower):
            continue
        if clean not in seen:
            seen.add(clean)
            images.append(clean)
            if len(images) >= 10:
                break

    if not images and fallback:
        images.append(fallback)
    return images[:10]


async def notify_pichet_results(conn: psycopg2.extensions.connection) -> None:
    try:
        log('Start scraping agency...', PROVIDER)

        soup = fetch(URL)
        # FRAGILE: listing cards are <div class="results-list-item">
        cards = soup.find_all('div', class_='results-list-item')
        log(f'{len(cards)} house(s) found', PROVIDER)

        db_cursor = conn.cursor()

        for card in cards:
            city_tag = card.find('span', class_='result-product-city')
            if city_tag is None:
                continue
            raw_city = city_tag.get_text(' ', strip=True)
            postal_match = re.search(r'\b(750(?:0[1-9]|1[0-9]|20))\b', raw_city)
            if not postal_match:
                continue  # Strictly keep Paris intra-muros (skips Montrouge / nearby suburbs)

            postal = postal_match.group(1)
            arr = int(postal[-2:])
            address = f'Paris {arr}e ({postal})'

            link_tag = card.find('a', class_='stretched-link') or card.find('a', href=re.compile(r'^/location/'))
            if link_tag is None or not link_tag.get('href'):
                continue

            href = link_tag.get('href').strip()
            url = href if href.startswith('http') else f'{BASE_URL}{href}'

            ref_match = re.search(r'(\d+)$', href.rstrip('/'))
            item_id = ref_match.group(1) if ref_match else href.rstrip('/').rsplit('/', 1)[-1]

            price_tag = card.find('small', class_='price')
            if price_tag is None:
                continue
            price = price_tag.get_text(' ', strip=True)

            # Skip over-budget listings before opening detail pages
            try:
                if parse_price(price) > MAX_PRICE:
                    continue
            except ValueError:
                continue

            log(f'Check if {item_id} deal already notified', PROVIDER)
            if is_notified(db_cursor, item_id, PROVIDER):
                log('Already notified', PROVIDER)
                continue

            detail_soup = fetch(url)
            size = _extract_size_from_detail(detail_soup)

            if check_price_in_range(price, size):
                card_img_tag = card.find('img', class_='card-img')
                fallback_img = card_img_tag.get('src').strip() if card_img_tag and card_img_tag.get('src') else None
                images = _extract_detail_images(detail_soup, fallback_img)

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
