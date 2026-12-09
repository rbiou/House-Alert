"""
notify.py

Telegram notification logic using Telegram Bot API 10.2+ Rich Messages
(`sendRichMessage`), with integrated address minimap, photo collage, compact
specs table, and styled action buttons.
"""

from __future__ import annotations

import asyncio
import html
import json
import os
import urllib.parse

from dotenv import load_dotenv
import requests

from utils.constants import GOOGLE_MAPS_URL
from utils.geocode import geocode_address
from utils.utils import log, parse_price, parse_size

# Load .env if present (no-op in production where env vars are injected directly)
load_dotenv()

TELEGRAM_KEY = os.getenv("TELEGRAM_KEY")
CHAT_ID = os.getenv("CHAT_ID")

if not TELEGRAM_KEY or not CHAT_ID:
    raise ValueError("TELEGRAM_KEY or CHAT_ID not set. Please check your .env or environment variables.")

_API_BASE = f"https://api.telegram.org/bot{TELEGRAM_KEY}"
_MAX_RETRIES = 3
_REQUEST_TIMEOUT = 30
_MAP_WIDTH = 600
_MAP_HEIGHT = 220


def _detect_image_meta(data: bytes, name: str) -> tuple[str, bytes, str]:
    """Return ``(filename, data, mime_type)`` based on image header magic bytes."""
    if data.startswith(b"\x89PNG"):
        return (f"{name}.png", data, "image/png")
    if data.startswith(b"RIFF") and data[8:12] == b"WEBP":
        return (f"{name}.webp", data, "image/webp")
    return (f"{name}.jpg", data, "image/jpeg")


def _format_price_per_sqm(price: float | str, size: float | str) -> str | None:
    """Compute French-formatted price per m² (e.g. '17,5 €'), or None if unavailable."""
    try:
        price_val = parse_price(price)
        size_val = parse_size(size)
        if price_val > 0 and size_val > 0:
            return f"{price_val / size_val:.1f}".replace(".", ",") + " €"
    except (ValueError, TypeError, ZeroDivisionError):
        pass
    return None


def build_rich_message(
    provider: str,
    address: str,
    size: str | float,
    price: str | float,
    url: str,
    images: list | None = None,
    coords: tuple[float, float, int] | None = None,
) -> tuple[dict, list[tuple[str, object]]]:
    """Build an ``InputRichMessage`` block payload and list of binary uploads.

    Layout (top to bottom):
      1. Section heading: ``🆕 <provider> — <address>``
      2. Photo block (single photo) or collage (2–3 photos), omitted if none
      3. Compact bordered table: Prix | Surface | €/m²
      4. Embedded minimap when coordinates are available
      5. Styled action button row: primary listing CTA + Google Maps button
    """
    maps_url = GOOGLE_MAPS_URL.format(address_link=urllib.parse.quote(address, safe="/"))
    blocks: list[dict] = [
        {
            "type": "heading",
            "text": f"🆕 {provider} — {address}",
            "size": 3,
        }
    ]

    uploads: list[tuple[str, object]] = []
    photo_blocks: list[dict] = []
    for idx, image in enumerate((images or [])[:3]):
        if hasattr(image, "read"):
            attach_name = f"photo_{idx}"
            uploads.append((attach_name, image))
            media_ref = f"attach://{attach_name}"
        elif isinstance(image, str) and image.strip():
            media_ref = image.strip()
        else:
            continue
        photo_blocks.append({"type": "photo", "photo": {"type": "photo", "media": media_ref}})

    if len(photo_blocks) == 1:
        blocks.append(photo_blocks[0])
    elif len(photo_blocks) >= 2:
        blocks.append({"type": "collage", "blocks": photo_blocks})

    header_row: list[dict] = [
        {"text": "💶 Prix", "is_header": True, "align": "center", "valign": "middle"},
        {"text": "📐 Surface", "is_header": True, "align": "center", "valign": "middle"},
    ]
    value_row: list[dict] = [
        {"text": {"type": "bold", "text": str(price)}, "align": "center", "valign": "middle"},
        {"text": {"type": "bold", "text": str(size)}, "align": "center", "valign": "middle"},
    ]
    price_per_sqm = _format_price_per_sqm(price, size)
    if price_per_sqm:
        header_row.append({"text": "📊 €/m²", "is_header": True, "align": "center", "valign": "middle"})
        value_row.append({"text": {"type": "bold", "text": price_per_sqm}, "align": "center", "valign": "middle"})

    blocks.append({
        "type": "table",
        "cells": [header_row, value_row],
        "is_bordered": True,
        "is_compact": True,
    })

    if coords is not None:
        lat, lon, zoom = coords
        blocks.append({
            "type": "map",
            "location": {"latitude": lat, "longitude": lon},
            "zoom": zoom,
            "width": _MAP_WIDTH,
            "height": _MAP_HEIGHT,
            "caption": {"text": f"📍 {address}"},
        })

    blocks.append({
        "type": "buttons",
        "align": "left",
        "buttons": [
            {"text": "🔗 Voir l'annonce", "style": "primary", "url": url},
            {"text": "📍 Google Maps", "url": maps_url},
        ],
    })

    return ({"blocks": blocks}, uploads)


def _post_telegram(method: str, payload: dict, uploads: list[tuple[str, object]] | None = None) -> requests.Response:
    """POST a request to the Telegram Bot API (JSON or multipart when uploading files)."""
    endpoint = f"{_API_BASE}/{method}"
    if uploads:
        data = {
            key: json.dumps(val) if isinstance(val, (dict, list)) else str(val)
            for key, val in payload.items()
        }
        files = {}
        for attach_name, stream in uploads:
            stream.seek(0)
            files[attach_name] = _detect_image_meta(stream.read(), attach_name)
        return requests.post(endpoint, data=data, files=files, timeout=_REQUEST_TIMEOUT)
    return requests.post(endpoint, json=payload, timeout=_REQUEST_TIMEOUT)


async def _send_with_retries(
    method: str,
    payload: dict,
    uploads: list[tuple[str, object]] | None = None,
    _retries: int = 0,
) -> tuple[bool, int, str]:
    """Execute a Telegram API call with automatic retry on flood-control and network errors."""
    try:
        response = await asyncio.to_thread(_post_telegram, method, payload, uploads)
    except requests.RequestException as exc:
        if _retries >= _MAX_RETRIES:
            log(f"Network error: max retries ({_MAX_RETRIES}) reached, giving up. Error: {exc}", "Telegram")
            return (False, 0, str(exc))
        log(f"Network error — retrying (attempt {_retries + 1}/{_MAX_RETRIES}): {exc}", "Telegram")
        await asyncio.sleep(2 ** _retries)
        return await _send_with_retries(method, payload, uploads, _retries + 1)

    try:
        body = response.json()
    except ValueError:
        body = {}

    if response.ok and body.get("ok"):
        return (True, response.status_code, "")

    description = body.get("description") or response.text[:200]

    if response.status_code == 429:
        if _retries >= _MAX_RETRIES:
            log(f"Flood control: max retries ({_MAX_RETRIES}) reached, giving up", "Telegram")
            return (False, 429, description)
        wait = body.get("parameters", {}).get("retry_after", 30)
        log(f"Flood control triggered — waiting {wait}s before retrying (attempt {_retries + 1}/{_MAX_RETRIES})", "Telegram")
        await asyncio.sleep(wait)
        return await _send_with_retries(method, payload, uploads, _retries + 1)

    if response.status_code >= 500:
        if _retries >= _MAX_RETRIES:
            log(f"Telegram server error ({response.status_code}): max retries reached — {description}", "Telegram")
            return (False, response.status_code, description)
        log(f"Telegram server error ({response.status_code}) — retrying (attempt {_retries + 1}/{_MAX_RETRIES})", "Telegram")
        await asyncio.sleep(2 ** _retries)
        return await _send_with_retries(method, payload, uploads, _retries + 1)

    return (False, response.status_code, description)


async def _send_html_fallback(
    provider: str,
    address: str,
    size: str | float,
    price: str | float,
    url: str,
) -> None:
    """Fallback to standard HTML sendMessage + styled inline buttons if sendRichMessage fails."""
    maps_url = GOOGLE_MAPS_URL.format(address_link=urllib.parse.quote(address, safe="/"))
    price_per_sqm = _format_price_per_sqm(price, size)
    price_line = f"💶 <b>{html.escape(str(price))}</b>"
    if price_per_sqm:
        price_line += f" ({html.escape(price_per_sqm)}/m²)"

    text = (
        f"<b>🆕 {html.escape(provider)} — {html.escape(address)}</b>\n\n"
        f"<blockquote>"
        f"{price_line}\n"
        f"📐 <b>{html.escape(str(size))}</b>"
        f"</blockquote>"
    )
    payload = {
        "chat_id": CHAT_ID,
        "text": text,
        "parse_mode": "HTML",
        "link_preview_options": {"is_disabled": True},
        "reply_markup": {
            "inline_keyboard": [
                [
                    {"text": "🔗 Voir l'annonce", "style": "primary", "url": url},
                    {"text": "📍 Google Maps", "url": maps_url},
                ]
            ]
        },
    }
    ok, status, err = await _send_with_retries("sendMessage", payload)
    if not ok:
        log(f"Fallback sendMessage failed ({status}): {err}", "Telegram")


async def send_notification(
    provider: str,
    address: str,
    size: str | float,
    price: str | float,
    url: str,
    images: list | None = None,
) -> None:
    """Send a Telegram Rich Message alert for a new real estate listing.

    Includes an optional photo collage (up to 3 images), a compact price/size
    table, an embedded address minimap when geocodable, and action buttons.
    Falls back cleanly to photo-less Rich Message or HTML ``sendMessage`` on
    API errors so alerts are never silently dropped.
    """
    log("Notifying user about a new listing", "Telegram")
    coords = await asyncio.to_thread(geocode_address, address)

    rich_message, uploads = build_rich_message(
        provider=provider,
        address=address,
        size=size,
        price=price,
        url=url,
        images=images,
        coords=coords,
    )
    ok, status, err = await _send_with_retries(
        "sendRichMessage",
        {"chat_id": CHAT_ID, "rich_message": rich_message},
        uploads=uploads,
    )
    if ok:
        return

    # If a remote agency image failed Telegram's fetch, retry the Rich Message without photos
    if status == 400 and images:
        log(f"sendRichMessage failed with photos ({err}) — retrying without photos", "Telegram")
        rich_no_img, _ = build_rich_message(
            provider=provider,
            address=address,
            size=size,
            price=price,
            url=url,
            images=[],
            coords=coords,
        )
        ok, status, err = await _send_with_retries(
            "sendRichMessage",
            {"chat_id": CHAT_ID, "rich_message": rich_no_img},
        )
        if ok:
            return

    log(f"sendRichMessage failed ({status}: {err}) — falling back to HTML sendMessage", "Telegram")
    await _send_html_fallback(
        provider=provider,
        address=address,
        size=size,
        price=price,
        url=url,
    )
