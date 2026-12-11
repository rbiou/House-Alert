"""
notify.py

Async Telegram notification engine using Telegram Bot API 10.2+ Rich Messages
(``sendRichMessage``), with:
  - Lazy env validation & multi-recipient ``CHAT_ID`` support (comma-separated)
  - Enriched listing cards (photo collage up to 10 photos, address, nearest
    Paris Métro/RER, surface & rooms, price + CC/HC + €/m², DPE/floor/furnished
    badges, embedded OSM minimap, and primary CTA button)
  - Reliable boolean delivery status so callers only mark notified on success
  - Health anomaly alerts and on-demand agency status reports
"""

from __future__ import annotations

import asyncio
import html
import json
import os

from dotenv import load_dotenv
import httpx

from utils.geocode import format_nearest_metro, geocode_address
from utils.http import DEFAULT_USER_AGENT, download_images
from utils.models import Listing
from utils.parsing import parse_price, parse_size
from utils.utils import log

load_dotenv()

_MAX_RETRIES = 3
_MAX_PHOTOS = 10
_REQUEST_TIMEOUT = 30.0
_MAP_WIDTH = 600
_MAP_HEIGHT = 180


def get_telegram_config() -> tuple[str, list[str]]:
    """Return ``(bot_token, [chat_id, ...])`` lazily from environment variables."""
    token = (os.getenv("TELEGRAM_KEY") or "").strip()
    raw_chat_ids = (os.getenv("CHAT_ID") or "").strip()
    chat_ids = [cid.strip() for cid in raw_chat_ids.split(",") if cid.strip()]
    if not token or not chat_ids:
        raise ValueError(
            "TELEGRAM_KEY or CHAT_ID not set. Please check your .env or environment variables."
        )
    return token, chat_ids


def _api_url(token: str, method: str) -> str:
    return f"https://api.telegram.org/bot{token}/{method}"


def _detect_image_meta(data: bytes, name: str) -> tuple[str, bytes, str]:
    """Return ``(filename, data, mime_type)`` based on image header magic bytes."""
    if data.startswith(b"\x89PNG"):
        return (f"{name}.png", data, "image/png")
    if data.startswith(b"RIFF") and data[8:12] == b"WEBP":
        return (f"{name}.webp", data, "image/webp")
    return (f"{name}.jpg", data, "image/jpeg")


def _format_price_per_sqm(price: float | str, size: float | str) -> str | None:
    """Compute French-formatted price per m² (e.g. '31,5 €/m²'), or None if unavailable."""
    price_val = parse_price(price)
    size_val = parse_size(size)
    if price_val > 0 and size_val > 0:
        return f"{price_val / size_val:.1f}".replace(".", ",") + " €/m²"
    return None


def _format_metadata_badges(listing: Listing) -> str | None:
    """Build a compact French metadata badge line (e.g. 'Meublé · 3e étage (asc.) · DPE D')."""
    parts: list[str] = []
    if listing.furnished is True:
        parts.append("Meublé")
    elif listing.furnished is False:
        parts.append("Non meublé")

    if listing.floor:
        if listing.has_elevator is True:
            parts.append(f"{listing.floor} (asc.)")
        elif listing.has_elevator is False:
            parts.append(f"{listing.floor} (sans asc.)")
        else:
            parts.append(listing.floor)
    elif listing.has_elevator is True:
        parts.append("Ascenseur")

    if listing.dpe:
        parts.append(f"DPE {listing.dpe}")

    return " · ".join(parts) if parts else None


def _build_reply_markup(url: str) -> dict:
    """Build a full-width primary CTA inline keyboard button attached below the card."""
    return {
        "inline_keyboard": [
            [{"text": "Voir l'annonce", "style": "primary", "url": url}]
        ]
    }


def build_rich_message(
    listing: Listing,
    *,
    coords: tuple[float, float, int] | None = None,
    include_images: bool = True,
) -> tuple[dict, dict, list[tuple[str, object]]]:
    """Build an ``InputRichMessage``, ``reply_markup``, and binary upload list."""
    blocks: list[dict] = [
        {
            "type": "heading",
            "text": f"🆕 {listing.provider}",
            "size": 1,
        }
    ]

    uploads: list[tuple[str, object]] = []
    photo_blocks: list[dict] = []
    if include_images:
        for idx, image in enumerate((listing.images or [])[:_MAX_PHOTOS]):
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

    info_text: list[str | dict] = [
        "📍 ",
        {"type": "bold", "text": str(listing.address)},
    ]

    metro_line = format_nearest_metro(coords)
    if metro_line:
        info_text.append(f"\n🚇 {metro_line}")

    size_label = str(listing.size)
    if listing.rooms:
        room_word = "pièce" if listing.rooms == 1 else "pièces"
        size_label = f"{size_label} · {listing.rooms} {room_word}"
    info_text.extend(["\n📐 ", {"type": "bold", "text": size_label}])

    price_label = str(listing.price)
    if listing.charges_included is True and "cc" not in price_label.lower():
        price_label = f"{price_label} CC"
    elif listing.charges_included is False and "hc" not in price_label.lower():
        price_label = f"{price_label} HC"
    info_text.extend(["\n💶 ", {"type": "bold", "text": price_label}])

    price_per_sqm = _format_price_per_sqm(listing.price_eur or listing.price, listing.size_m2 or listing.size)
    if price_per_sqm:
        info_text.append(f" ({price_per_sqm})")

    badges = _format_metadata_badges(listing)
    if badges:
        info_text.append(f"\nℹ️ {badges}")

    blocks.append({"type": "paragraph", "text": info_text})

    if coords is not None:
        lat, lon, zoom = coords
        blocks.append(
            {
                "type": "map",
                "location": {"latitude": lat, "longitude": lon},
                "zoom": zoom,
                "width": _MAP_WIDTH,
                "height": _MAP_HEIGHT,
            }
        )

    return ({"blocks": blocks}, _build_reply_markup(listing.url), uploads)


async def _post_telegram(
    client: httpx.AsyncClient,
    token: str,
    method: str,
    payload: dict,
    uploads: list[tuple[str, object]] | None = None,
) -> httpx.Response:
    """POST a request to the Telegram Bot API (JSON or multipart when uploading files)."""
    endpoint = _api_url(token, method)
    if uploads:
        data = {
            key: json.dumps(val) if isinstance(val, (dict, list)) else str(val)
            for key, val in payload.items()
        }
        files = {}
        for attach_name, stream in uploads:
            stream.seek(0)
            files[attach_name] = _detect_image_meta(stream.read(), attach_name)
        return await client.post(endpoint, data=data, files=files, timeout=_REQUEST_TIMEOUT)
    return await client.post(endpoint, json=payload, timeout=_REQUEST_TIMEOUT)


async def _send_with_retries(
    client: httpx.AsyncClient,
    token: str,
    method: str,
    payload: dict,
    uploads: list[tuple[str, object]] | None = None,
    _retries: int = 0,
) -> tuple[bool, int, str]:
    """Execute a Telegram API call with automatic retry on flood-control and network errors."""
    try:
        response = await _post_telegram(client, token, method, payload, uploads)
    except httpx.HTTPError as exc:
        if _retries >= _MAX_RETRIES:
            log(f"Network error: max retries ({_MAX_RETRIES}) reached — {exc}", "Telegram")
            return (False, 0, str(exc))
        log(f"Network error — retrying ({_retries + 1}/{_MAX_RETRIES}): {exc}", "Telegram")
        await asyncio.sleep(2**_retries)
        return await _send_with_retries(client, token, method, payload, uploads, _retries + 1)

    try:
        body = response.json()
    except ValueError:
        body = {}

    if response.is_success and body.get("ok"):
        return (True, response.status_code, "")

    description = body.get("description") or response.text[:200]

    if response.status_code == 429:
        if _retries >= _MAX_RETRIES:
            log(f"Flood control: max retries ({_MAX_RETRIES}) reached, giving up", "Telegram")
            return (False, 429, description)
        wait = body.get("parameters", {}).get("retry_after", 30)
        log(f"Flood control — waiting {wait}s before retry ({_retries + 1}/{_MAX_RETRIES})", "Telegram")
        await asyncio.sleep(wait)
        return await _send_with_retries(client, token, method, payload, uploads, _retries + 1)

    if response.status_code >= 500:
        if _retries >= _MAX_RETRIES:
            log(f"Telegram server error ({response.status_code}): max retries reached — {description}", "Telegram")
            return (False, response.status_code, description)
        log(f"Telegram server error ({response.status_code}) — retrying ({_retries + 1}/{_MAX_RETRIES})", "Telegram")
        await asyncio.sleep(2**_retries)
        return await _send_with_retries(client, token, method, payload, uploads, _retries + 1)

    return (False, response.status_code, description)


async def send_html_message(
    client: httpx.AsyncClient,
    text: str,
    *,
    chat_ids: list[str] | None = None,
    reply_markup: dict | None = None,
) -> bool:
    """Send a standard HTML Telegram message to one or more chats."""
    token, default_chats = get_telegram_config()
    targets = chat_ids or default_chats
    any_ok = False
    for chat_id in targets:
        payload: dict = {
            "chat_id": chat_id,
            "text": text,
            "parse_mode": "HTML",
            "link_preview_options": {"is_disabled": True},
        }
        if reply_markup:
            payload["reply_markup"] = reply_markup
        ok, status, err = await _send_with_retries(client, token, "sendMessage", payload)
        if ok:
            any_ok = True
        else:
            log(f"sendMessage failed for chat {chat_id} ({status}): {err}", "Telegram")
    return any_ok


async def _send_html_fallback(
    client: httpx.AsyncClient,
    token: str,
    chat_id: str,
    listing: Listing,
    coords: tuple[float, float, int] | None,
) -> bool:
    """Fallback to standard HTML ``sendMessage`` + primary button if ``sendRichMessage`` fails."""
    lines = [
        f"<b>🆕 {html.escape(listing.provider)}</b>",
        "",
        f"📍 <b>{html.escape(str(listing.address))}</b>",
    ]
    metro = format_nearest_metro(coords)
    if metro:
        lines.append(f"🚇 {html.escape(metro)}")

    size_label = str(listing.size)
    if listing.rooms:
        room_word = "pièce" if listing.rooms == 1 else "pièces"
        size_label = f"{size_label} · {listing.rooms} {room_word}"
    lines.append(f"📐 <b>{html.escape(size_label)}</b>")

    price_label = str(listing.price)
    if listing.charges_included is True and "cc" not in price_label.lower():
        price_label = f"{price_label} CC"
    elif listing.charges_included is False and "hc" not in price_label.lower():
        price_label = f"{price_label} HC"
    price_line = f"💶 <b>{html.escape(price_label)}</b>"
    ppsqm = _format_price_per_sqm(listing.price_eur or listing.price, listing.size_m2 or listing.size)
    if ppsqm:
        price_line += f" ({html.escape(ppsqm)})"
    lines.append(price_line)

    badges = _format_metadata_badges(listing)
    if badges:
        lines.append(f"ℹ️ {html.escape(badges)}")

    payload = {
        "chat_id": chat_id,
        "text": "\n".join(lines),
        "parse_mode": "HTML",
        "link_preview_options": {"is_disabled": True},
        "reply_markup": _build_reply_markup(listing.url),
    }
    ok, status, err = await _send_with_retries(client, token, "sendMessage", payload)
    if not ok:
        log(f"Fallback sendMessage failed for chat {chat_id} ({status}): {err}", "Telegram")
    return ok


async def send_notification(
    client: httpx.AsyncClient,
    listing: Listing,
) -> bool:
    """Send a Telegram Rich Message alert to all configured chats.

    Returns ``True`` if at least one recipient received the alert, ``False`` otherwise.
    """
    token, chat_ids = get_telegram_config()
    log(f"Notifying {len(chat_ids)} chat(s): {listing.provider} — {listing.address}", "Telegram")

    coords = listing.coords
    if coords is None:
        coords = await geocode_address(client, listing.address)

    rich_message, reply_markup, uploads = build_rich_message(
        listing, coords=coords, include_images=True
    )
    remote_urls = [img.strip() for img in (listing.images or [])[:_MAX_PHOTOS] if isinstance(img, str) and img.strip()]
    multipart_fallback: tuple[dict, dict, list[tuple[str, object]]] | None = None
    multipart_attempted = False

    any_delivered = False
    for chat_id in chat_ids:
        ok, status, err = await _send_with_retries(
            client,
            token,
            "sendRichMessage",
            {"chat_id": chat_id, "rich_message": rich_message, "reply_markup": reply_markup},
            uploads=uploads,
        )
        if ok:
            any_delivered = True
            continue

        # If Telegram's remote fetcher failed (e.g. >5 MB photo, hotlink/Referer block, or a 404 in the gallery),
        # download valid photos locally and retry sendRichMessage as multipart upload (10 MB/photo limit).
        if status == 400 and remote_urls:
            if not multipart_attempted:
                multipart_attempted = True
                log(
                    f"sendRichMessage failed with remote photos ({err}) — downloading locally for multipart upload",
                    "Telegram",
                )
                downloaded = await download_images(
                    client,
                    remote_urls,
                    headers={"User-Agent": DEFAULT_USER_AGENT, "Referer": listing.url},
                    limit=_MAX_PHOTOS,
                )
                if downloaded:
                    downloaded_listing = Listing(
                        item_id=listing.item_id,
                        provider=listing.provider,
                        url=listing.url,
                        address=listing.address,
                        size=listing.size,
                        price=listing.price,
                        price_eur=listing.price_eur,
                        size_m2=listing.size_m2,
                        images=downloaded,
                        arrondissement=listing.arrondissement,
                        rooms=listing.rooms,
                        furnished=listing.furnished,
                        floor=listing.floor,
                        has_elevator=listing.has_elevator,
                        dpe=listing.dpe,
                        charges_included=listing.charges_included,
                        coords=coords,
                    )
                    multipart_fallback = build_rich_message(
                        downloaded_listing, coords=coords, include_images=True
                    )

            if multipart_fallback is not None:
                mp_rich, mp_markup, mp_uploads = multipart_fallback
                ok, status, err = await _send_with_retries(
                    client,
                    token,
                    "sendRichMessage",
                    {"chat_id": chat_id, "rich_message": mp_rich, "reply_markup": mp_markup},
                    uploads=mp_uploads,
                )
                if ok:
                    any_delivered = True
                    continue

        # Final Rich Message attempt without photos
        if status == 400 and listing.images:
            log(f"sendRichMessage failed with photos ({err}) — retrying without photos", "Telegram")
            rich_no_img, reply_markup, _ = build_rich_message(
                listing, coords=coords, include_images=False
            )
            ok, status, err = await _send_with_retries(
                client,
                token,
                "sendRichMessage",
                {"chat_id": chat_id, "rich_message": rich_no_img, "reply_markup": reply_markup},
            )
            if ok:
                any_delivered = True
                continue

        log(f"sendRichMessage failed ({status}: {err}) — falling back to HTML sendMessage", "Telegram")
        if await _send_html_fallback(client, token, chat_id, listing, coords):
            any_delivered = True

    return any_delivered


async def send_health_alert(
    client: httpx.AsyncClient,
    anomalies: list[tuple[str, str]],
) -> bool:
    """Send a concise Telegram warning when one or more scrapers look broken."""
    if not anomalies:
        return True
    lines = ["⚠️ <b>House-Alert — Anomalie détectée</b>", ""]
    for provider, reason in anomalies:
        lines.append(f"• <b>{html.escape(provider)}</b> : {html.escape(reason)}")
    lines.append("\n<i>Consultez les logs GitHub Actions ou tapez /status.</i>")
    return await send_html_message(client, "\n".join(lines))


def format_health_report_html(rows: list[dict], *, paused: bool = False) -> str:
    """Render a compact HTML health status summary for Telegram."""
    state_badge = "⏸️ En pause" if paused else "🟢 Actif"
    lines = [f"📊 <b>House-Alert — État des agences</b> ({state_badge})", ""]
    if not rows:
        lines.append("<i>Aucun historique enregistré pour le moment.</i>")
        return "\n".join(lines)

    ok_count = sum(1 for r in rows if r["status"] == "ok")
    lines.append(f"Agences OK : <b>{ok_count}/{len(rows)}</b>\n")
    for r in rows:
        icon = "✅" if r["status"] == "ok" else "❌"
        provider = html.escape(r["provider"])
        found = r["listings_found"]
        ms = r["duration_ms"]
        notif_24h = r["notified_24h"]
        errs_24h = r["errors_24h"]
        detail = f"{found} ann. · {ms / 1000:.1f}s"
        if notif_24h:
            detail += f" · {notif_24h} alerte(s)/24h"
        if errs_24h:
            detail += f" · {errs_24h} err/24h"
        lines.append(f"{icon} <b>{provider}</b> — {detail}")
    return "\n".join(lines)
