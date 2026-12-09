"""
gestia.py

Scraper for Gestia Solidaire (Loc'Avantages / loyers encadrés solidaires).
"""

import re
from traceback import print_exc
from urllib.parse import unquote

import psycopg2.extensions

from utils.db import is_notified, mark_notified
from utils.http import fetch
from utils.notify import send_notification
from utils.utils import log, check_price_in_range

PROVIDER = 'Gestia Solidaire'
URL = 'https://gestia-solidaire.com/liste-de-biens-location/'

_NON_RESIDENTIAL_KEYWORDS = ('parking', 'garage', 'box', 'local', 'commerce', 'bureau', 'colocation')
_EXCLUDED_IMG_KEYWORDS = ('logo', 'blob', 'energie', 'ges', 'dpe', 'favicon', 'icon', 'picto', 'avatar')


def _extract_paris_address(title: str, city_text: str, url: str) -> str | None:
    """Return a clean Paris address if the listing is in Paris intra-muros, else None."""
    combined = f'{title} {city_text} {unquote(url)}'
    # Require explicit Paris mention (city == Paris or Paris 1..20 or 750xx)
    postal_match = re.search(r'\b(750(?:0[1-9]|1[0-9]|20))\b', combined)
    arr_match = re.search(r'\bparis\s*(\d{1,2})\s*(?:e|è|er|ère|ème|ᵉ)?\b', combined, re.I)

    if postal_match:
        postal = postal_match.group(1)
        arr = int(postal[-2:])
        return f'Paris {arr}e ({postal})'
    if arr_match:
        arr = int(arr_match.group(1))
        if 1 <= arr <= 20:
            return f'Paris {arr}e (750{arr:02d})'
    if city_text.strip().lower() == 'paris':
        return 'Paris'
    return None


def _extract_detail_images(url: str, fallback: str | None) -> list[str]:
    """Fetch full gallery images from the Gestia Solidaire detail page."""
    images: list[str] = []
    seen: set[str] = set()
    try:
        detail_soup = fetch(url)
        for tag in detail_soup.find_all(['img', 'a']):
            candidate = (
                tag.get('data-lazy-src')
                or tag.get('data-src')
                or tag.get('src')
                or tag.get('href')
                or ''
            ).strip()
            if not candidate or not candidate.startswith('https://gestia-solidaire.com/wp-content/uploads/'):
                continue
            if not re.search(r'\.(?:jpg|jpeg|png|webp)(?:\?.*)?$', candidate, re.I):
                continue
            lower = candidate.lower()
            if any(kw in lower for kw in _EXCLUDED_IMG_KEYWORDS):
                continue
            # Skip WordPress resized thumbnails (e.g. -150x150.jpg) when originals exist
            if re.search(r'-\d+x\d+\.(?:jpg|jpeg|png|webp)$', lower):
                continue
            if candidate not in seen:
                seen.add(candidate)
                images.append(candidate)
                if len(images) >= 10:
                    break
    except Exception:
        log(f'Could not fetch detail gallery on {url}', PROVIDER)

    if not images and fallback:
        images.append(fallback)
    return images[:10]


async def notify_gestia_results(conn: psycopg2.extensions.connection) -> None:
    try:
        log('Start scraping agency...', PROVIDER)

        soup = fetch(URL)
        # FRAGILE: Oxygen Builder repeater wraps each card in <div data-id="div_block-3920-4728">
        cards = soup.find_all('div', attrs={'data-id': 'div_block-3920-4728'})
        log(f'{len(cards)} house(s) found', PROVIDER)

        db_cursor = conn.cursor()

        for card in cards:
            link_tag = card.find('a', attrs={'data-id': 'link-3921-4728'}) or card.find('a', href=re.compile(r'/biens-location/'))
            if link_tag is None or not link_tag.get('href'):
                continue

            url = link_tag.get('href').strip()
            item_id = unquote(url.rstrip('/').rsplit('/', 1)[-1])

            title_tag = card.find('span', attrs={'data-id': 'span-3927-4728'})
            title = title_tag.get_text(' ', strip=True) if title_tag else ''

            type_tag = card.find('span', attrs={'data-id': 'span-3934-4857'})
            prop_type = type_tag.get_text(' ', strip=True) if type_tag else ''
            if any(kw in prop_type.lower() for kw in _NON_RESIDENTIAL_KEYWORDS):
                continue

            # City tag sits in the card body (e.g. "Paris", "Lyon", "Saint-Denis")
            card_text = card.get_text(' ', strip=True)
            city_text = ''
            for div_block in card.find_all('div', attrs={'data-id': 'div_block-3928-4728'}):
                city_text = div_block.get_text(' ', strip=True)
                break

            address = _extract_paris_address(title, city_text, url)
            if not address:
                continue  # Skip non-Paris listings (Lyon, suburbs, regions)

            log(f'Check if {item_id} deal already notified', PROVIDER)
            if is_notified(db_cursor, item_id, PROVIDER):
                log('Already notified', PROVIDER)
                continue

            price_tag = card.find('span', attrs={'data-id': 'span-3924-4728'})
            size_tag = card.find('span', attrs={'data-id': 'span-3935-4857'})

            if price_tag is None or size_tag is None:
                log(f'Missing detail fields on {url} — skipping', PROVIDER)
                continue

            price = price_tag.get_text(' ', strip=True)
            raw_size = size_tag.get_text(' ', strip=True).replace(',', '.')
            size_match = re.search(r'(\d+(?:\.\d+)?)', raw_size)
            size = f'{size_match.group(1)} m²' if size_match else '0 m²'

            if check_price_in_range(price, size):
                bg_div = card.find('div', attrs={'data-id': 'div_block-3922-4728'})
                fallback_img = (bg_div.get('data-bg') or '').strip() if bg_div else None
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
