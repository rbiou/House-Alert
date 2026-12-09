"""
pgi.py

Scraper for Paris Gestion Immobilier (gestion locative Paris & lots Pinel).
"""

import re
from traceback import print_exc

import psycopg2.extensions

from utils.db import is_notified, mark_notified
from utils.http import fetch
from utils.notify import send_notification
from utils.utils import check_price_in_range, log

PROVIDER = 'Paris Gestion Immobilier'
URL = 'https://www.paris-gestion-immobilier.com/'

_NON_RESIDENTIAL_KEYWORDS = ('parking', 'garage', 'box', 'local', 'commerce', 'bureau', 'cave')


def _normalize_price(raw_price: str) -> str:
    """Normalize English comma thousands separators like '1,070€ / mois' into '1070 €'."""
    cleaned = re.sub(r'(\d),(\d{3})\b', r'\1\2', raw_price)
    m = re.search(r'(\d[\d\s\u00a0]*(?:[.,]\d{1,2})?)', cleaned)
    if not m:
        return '0 €'
    return f"{m.group(1).strip()} €"


def _extract_paris_address(title: str, city_badge: str, url: str) -> str | None:
    """Extract a precise Paris street/arrondissement address, or return None for suburbs."""
    # Exclude explicit non-Paris postal codes (e.g. 93300 Aubervilliers)
    non_paris_zip = re.search(r'\b((?!75)\d{5})\b', f'{title} {url}')
    if non_paris_zip:
        return None

    has_paris = (
        city_badge.strip().lower() == 'paris'
        or bool(re.search(r'\bparis\b', title, re.I))
        or bool(re.search(r'\b750(?:0[1-9]|1[0-9]|20)\b', f'{title} {url}'))
    )
    if not has_paris:
        return None

    # Strip leading generic prefixes like "Appartement à louer – " or "Studio à louer – "
    addr = re.sub(r'^(?:appartement|studio|grand studio|duplex|loft)[^–\-]*[–\-]\s*', '', title, flags=re.I).strip()
    # Strip trailing room/size or neighborhood suffixes like " – 1 pièce, 25,53 m²" or " – quartier ..."
    addr = re.sub(r'\s*[–\-]\s*(?:\d+\s*pi[eè]ces?|quartier\b).*$', '', addr, flags=re.I).strip()

    postal_match = re.search(r'\b(750(?:0[1-9]|1[0-9]|20))\b', f'{addr} {url}')
    if postal_match and postal_match.group(1) not in addr:
        addr = f'{addr} ({postal_match.group(1)})'
    elif not postal_match:
        arr_match = re.search(r'paris\s*(\d{1,2})\s*(?:e|è|er|ère|ème)?\b', addr, re.I)
        if arr_match:
            arr = int(arr_match.group(1))
            if 1 <= arr <= 20:
                addr = f'{addr} (750{arr:02d})'

    return addr or 'Paris'


def _extract_detail_images(url: str, fallback: str | None) -> list[str]:
    """Fetch up to 10 original photos from the Paris Gestion Immobilier detail page."""
    images: list[str] = []
    seen: set[str] = set()
    try:
        detail_soup = fetch(url)
        for img in detail_soup.find_all('img'):
            candidate = (img.get('data-lazy-src') or img.get('data-src') or img.get('src') or '').strip()
            if not candidate.startswith('https://www.paris-gestion-immobilier.com/wp-content/uploads/'):
                continue
            if '_original' not in candidate:
                continue
            # Prefer full-size original over cropped thumbnails (e.g. -768x512.jpg)
            full_url = re.sub(r'-\d+x\d+(\.(?:jpg|jpeg|png|webp))$', r'\1', candidate, flags=re.I)
            if full_url not in seen:
                seen.add(full_url)
                images.append(full_url)
                if len(images) >= 10:
                    break
    except Exception:
        log(f'Could not fetch detail gallery on {url}', PROVIDER)

    if not images and fallback:
        images.append(fallback)
    return images[:10]


async def notify_pgi_results(conn: psycopg2.extensions.connection) -> None:
    try:
        log('Start scraping agency...', PROVIDER)

        soup = fetch(URL)
        # FRAGILE: listing cards are <article class="pgi-listing-card">
        cards = soup.find_all('article', class_='pgi-listing-card')
        log(f'{len(cards)} house(s) found', PROVIDER)

        db_cursor = conn.cursor()

        for card in cards:
            status_tag = card.find('em')
            status = status_tag.get_text(' ', strip=True).lower() if status_tag else ''
            if status and 'disponible' not in status:
                continue  # Skip already rented / under-offer listings

            type_tag = card.find('p', class_='pgi-listing-type')
            prop_type = type_tag.get_text(' ', strip=True).lower() if type_tag else ''
            if any(kw in prop_type for kw in _NON_RESIDENTIAL_KEYWORDS):
                continue

            photo_link = card.find('a', class_='pgi-listing-photo')
            if photo_link is None or not photo_link.get('href'):
                continue
            url = photo_link.get('href').strip()
            item_id = url.rstrip('/').rsplit('/', 1)[-1]

            city_span = photo_link.find('span')
            city_badge = city_span.get_text(' ', strip=True) if city_span else ''
            title_tag = card.find('h3')
            title = title_tag.get_text(' ', strip=True) if title_tag else ''

            address = _extract_paris_address(title, city_badge, url)
            if not address:
                continue  # Strictly keep Paris intra-muros

            meta_div = card.find('div', class_='pgi-listing-meta')
            if meta_div is None:
                log(f'Missing detail fields on {url} — skipping', PROVIDER)
                continue

            size_tag = meta_div.find('span')
            price_tag = meta_div.find('strong')
            if size_tag is None or price_tag is None:
                continue

            raw_size = size_tag.get_text(' ', strip=True)
            size_match = re.search(r'(\d+(?:[.,]\d+)?)', raw_size)
            size = f"{size_match.group(1).replace(',', '.')} m²" if size_match else '0 m²'
            price = _normalize_price(price_tag.get_text(' ', strip=True))

            log(f'Check if {item_id} deal already notified', PROVIDER)
            if is_notified(db_cursor, item_id, PROVIDER):
                log('Already notified', PROVIDER)
                continue

            if check_price_in_range(price, size):
                img_tag = card.find('img', class_='pgi-listing-image')
                fallback_img = None
                if img_tag:
                    cand = (img_tag.get('data-lazy-src') or img_tag.get('src') or '').strip()
                    if cand.startswith('http'):
                        fallback_img = cand
                images = _extract_detail_images(url, fallback_img)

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
