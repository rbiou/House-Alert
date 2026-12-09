"""
etoile.py

Scraper for Agence Étoile (administrateur de biens familial indépendant à Paris).
"""

import re
from traceback import print_exc

import psycopg2.extensions

from utils.db import is_notified, mark_notified
from utils.http import fetch
from utils.notify import send_notification
from utils.utils import check_price_in_range, log

PROVIDER = 'Agence Étoile'
URL = 'https://www.agence-etoile.fr/vous-cherchez-un-bien-a-louer/'
_MAX_PAGES = 10

_RESIDENTIAL_KEYWORDS = ('appartement', 'studio', 'maison', 'duplex', 'loft')


def _format_paris_address(city_text: str) -> str | None:
    """Return a clean Paris address (with postal code if arrondissement present), or None if not Paris."""
    cleaned = city_text.strip()
    if not re.search(r'\bparis\b', cleaned, re.I) and not re.search(r'\b750(?:0[1-9]|1[0-9]|20)\b', cleaned):
        return None

    postal_match = re.search(r'\b(750(?:0[1-9]|1[0-9]|20))\b', cleaned)
    if postal_match:
        postal = postal_match.group(1)
        arr = int(postal[-2:])
        return f'Paris {arr}e ({postal})'

    arr_match = re.search(r'paris\s*(\d{1,2})\s*(?:e|è|er|ère|ème|ᵉ)?\b', cleaned, re.I)
    if arr_match:
        arr = int(arr_match.group(1))
        if 1 <= arr <= 20:
            return f'Paris {arr}e (750{arr:02d})'

    return 'Paris'


def _extract_detail_images(url: str, fallback: str | None) -> list[str]:
    """Fetch up to 10 listing photos from the Agence Étoile detail page."""
    images: list[str] = []
    seen: set[str] = set()
    try:
        detail_soup = fetch(url)
        raw_html = str(detail_soup)
        for candidate in re.findall(
            r'https://www\.agence-etoile\.fr/wp-content/uploads/\d{4}/\d{2}/photo-[^"\'\s<>]+\.(?:jpg|jpeg|png|webp)',
            raw_html,
            re.I,
        ):
            # Skip WordPress resized thumbnails (e.g. -300x200.jpg)
            if re.search(r'-\d+x\d+\.(?:jpg|jpeg|png|webp)$', candidate, re.I):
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


def _discover_max_page(soup) -> int:
    pages = [
        int(m.group(1))
        for a in soup.find_all('a', href=True)
        if (m := re.search(r'/vous-cherchez-un-bien-a-louer/page/(\d+)/', a['href']))
    ]
    return min(max(pages, default=1), _MAX_PAGES)


async def notify_etoile_results(conn: psycopg2.extensions.connection) -> None:
    try:
        log('Start scraping agency...', PROVIDER)

        first_soup = fetch(URL)
        max_page = _discover_max_page(first_soup)
        soups = [first_soup]
        for page in range(2, max_page + 1):
            try:
                soups.append(fetch(f'{URL}page/{page}/'))
            except Exception:
                log(f'Could not fetch page {page} — stopping pagination', PROVIDER)
                break

        db_cursor = conn.cursor()
        seen_ids: set[str] = set()
        total_paris = 0

        for soup in soups:
            # FRAGILE: listing cards are <div class="property_list_single">
            cards = soup.find_all('div', class_='property_list_single')
            for card in cards:
                card_classes = ' '.join(card.get('class', [])).lower()
                if 'vendu' in card_classes or 'loue' in card_classes:
                    continue

                city_tag = card.find('p', class_='property_list_single_city')
                if city_tag is None:
                    continue
                address = _format_paris_address(city_tag.get_text(' ', strip=True))
                if not address:
                    continue  # Strictly keep Paris listings (skips Marseille, Aix, etc.)

                title_tag = card.find('p', class_='property_list_single_title')
                prop_type = title_tag.get_text(' ', strip=True) if title_tag else ''
                if not any(kw in prop_type.lower() for kw in _RESIDENTIAL_KEYWORDS):
                    continue  # Skip parkings, locaux commerciaux, garages

                link_tag = card.find('a', href=re.compile(r'/property/'))
                if link_tag is None or not link_tag.get('href'):
                    continue
                url = link_tag.get('href').strip()
                item_id = url.rstrip('/').rsplit('/', 1)[-1]
                if item_id in seen_ids:
                    continue
                seen_ids.add(item_id)
                total_paris += 1

                price_tag = card.find('p', class_='property_list_single_price')
                size_tag = card.find('p', class_='property_list_single_size')
                if price_tag is None or size_tag is None:
                    log(f'Missing detail fields on {url} — skipping', PROVIDER)
                    continue

                price = re.sub(r'\s*/\s*mois.*$', '', price_tag.get_text(' ', strip=True), flags=re.I)
                raw_size = size_tag.get_text(' ', strip=True)
                size_match = re.search(r'(\d+(?:[.,]\d+)?)', raw_size)
                size = f"{size_match.group(1).replace(',', '.')} m²" if size_match else '0 m²'

                log(f'Check if {item_id} deal already notified', PROVIDER)
                if is_notified(db_cursor, item_id, PROVIDER):
                    log('Already notified', PROVIDER)
                    continue

                if check_price_in_range(price, size):
                    img_tag = card.find('img')
                    fallback_img = img_tag.get('src').strip() if img_tag and img_tag.get('src') else None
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

        log(f'{total_paris} Paris apartment(s) scanned across {len(soups)} page(s)', PROVIDER)
        log('Closing db cursor...', PROVIDER)
        db_cursor.close()

    except Exception:
        log('Exception caught', PROVIDER)
        print_exc()
