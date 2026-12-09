"""
oralia.py

Scraper for Oralia (administrateur de biens historique à Paris).
"""

import re
from traceback import print_exc

import psycopg2.extensions

from utils.db import is_notified, mark_notified
from utils.http import fetch
from utils.notify import send_notification
from utils.utils import check_price_in_range, log

PROVIDER = 'Oralia'
URL = 'https://oralia.fr/location/nos-biens-a-louer/ile-de-france/paris-75'
_MAX_PAGES = 12

_RESIDENTIAL_KEYWORDS = ('appartement', 'studio', 'maison', 'duplex', 'loft', 'chambre')


def _extract_detail_images(url: str, fallback_images: list[str]) -> list[str]:
    """Fetch higher-resolution gallery images (w_700) from the Oralia detail page."""
    images: list[str] = []
    seen: set[str] = set()
    try:
        detail_soup = fetch(url)
        raw_html = str(detail_soup)
        for candidate in re.findall(
            r'https://res\.cloudinary\.com/evoriel/image/private/[^"\'\s<>]+w_700[^"\'\s<>]+',
            raw_html,
        ):
            if candidate not in seen:
                seen.add(candidate)
                images.append(candidate)
                if len(images) >= 10:
                    break
    except Exception:
        log(f'Could not fetch detail gallery on {url}', PROVIDER)

    return images[:10] if images else fallback_images[:10]


def _discover_max_page(soup) -> int:
    pages = [
        int(m.group(1))
        for a in soup.find_all('a', href=True)
        if (m := re.search(r'[?&]page=(\d+)', a['href']))
    ]
    return min(max(pages, default=1), _MAX_PAGES)


async def notify_oralia_results(conn: psycopg2.extensions.connection) -> None:
    try:
        log('Start scraping agency...', PROVIDER)

        first_soup = fetch(URL)
        max_page = _discover_max_page(first_soup)
        soups = [first_soup]
        for page in range(2, max_page + 1):
            try:
                soups.append(fetch(f'{URL}?page={page}'))
            except Exception:
                log(f'Could not fetch page {page} — stopping pagination', PROVIDER)
                break

        db_cursor = conn.cursor()
        seen_ids: set[str] = set()
        total_apartments = 0

        for soup in soups:
            # FRAGILE: listing cards are <div class="estate-item search-item" data-id="...">
            cards = soup.find_all('div', class_='estate-item')
            for card in cards:
                infos_tag = card.find('p', class_='estate-item__infos')
                if infos_tag is None:
                    continue
                infos = infos_tag.get_text(' ', strip=True)
                if not any(kw in infos.lower() for kw in _RESIDENTIAL_KEYWORDS):
                    continue  # Skip parkings, locaux commerciaux, bureaux

                location_tag = card.find('p', class_='estate-item__location')
                if location_tag is None:
                    continue
                address = location_tag.get_text(' ', strip=True)
                if not (re.search(r'\b750(?:0[1-9]|1[0-9]|20)\b', address) or address.upper() == 'PARIS'):
                    continue  # Strictly keep Paris intra-muros

                link_tag = card.find('a', class_='estate-item__link')
                if link_tag is None or not link_tag.get('href'):
                    continue
                url = link_tag.get('href').strip()
                item_id = (card.get('data-id') or url.rstrip('/').rsplit('/', 1)[-1]).strip()
                if item_id in seen_ids:
                    continue
                seen_ids.add(item_id)
                total_apartments += 1

                price_tag = card.find('span', class_='price-for-map-inner')
                if price_tag is None:
                    continue
                price = price_tag.get_text(' ', strip=True)

                size_match = re.search(r'(\d+(?:[.,]\d+)?)\s*m²', infos, re.I)
                size = f"{size_match.group(1).replace(',', '.')} m²" if size_match else '0 m²'

                log(f'Check if {item_id} deal already notified', PROVIDER)
                if is_notified(db_cursor, item_id, PROVIDER):
                    log('Already notified', PROVIDER)
                    continue

                if check_price_in_range(price, size):
                    fallback_images = [
                        (img.get('src') or img.get('data-src') or '').strip()
                        for img in card.find_all('img', class_='estate-item__img')
                        if (img.get('src') or img.get('data-src'))
                    ]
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

        log(f'{total_apartments} Paris apartment(s) scanned across {len(soups)} page(s)', PROVIDER)
        log('Closing db cursor...', PROVIDER)
        db_cursor.close()

    except Exception:
        log('Exception caught', PROVIDER)
        print_exc()
