"""
commands.py

Stateless Telegram bot command handler executed at the beginning of each
scheduled GitHub Actions run (no permanent daemon or webhook required).

Supported commands (only accepted from configured ``CHAT_ID`` recipients):
  - ``/status``   : health summary of all monitored agencies
  - ``/criteria`` : active rent / surface / arrondissement / DPE filters
  - ``/pause``    : pause scraping notifications until ``/resume``
  - ``/resume``   : resume scraping notifications immediately
  - ``/help``     : list available commands
"""

from __future__ import annotations

import html

import httpx
import psycopg2.extensions

from utils.db import get_bot_state, get_latest_scraper_health, set_bot_state
from utils.notify import format_health_report_html, get_telegram_config, send_html_message
from utils.utils import format_criteria_summary, log

_OFFSET_KEY = "telegram_update_offset"
_PAUSED_KEY = "paused"


def is_paused(conn: psycopg2.extensions.connection) -> bool:
    return (get_bot_state(conn, _PAUSED_KEY, "false") or "false").lower() == "true"


async def process_telegram_commands(
    client: httpx.AsyncClient,
    conn: psycopg2.extensions.connection,
) -> bool:
    """Poll pending Telegram commands with ``timeout=0`` and return current paused state."""
    try:
        token, allowed_chats = get_telegram_config()
    except ValueError:
        return False

    allowed_set = set(allowed_chats)
    raw_offset = get_bot_state(conn, _OFFSET_KEY)
    params: dict[str, int | list[str]] = {"timeout": 0, "limit": 20}
    if raw_offset and raw_offset.isdigit():
        params["offset"] = int(raw_offset)

    try:
        resp = await client.get(
            f"https://api.telegram.org/bot{token}/getUpdates",
            params=params,
            timeout=10.0,
        )
        if resp.status_code == 409:
            # Webhook configured elsewhere — silently skip polling
            return is_paused(conn)
        resp.raise_for_status()
        body = resp.json()
    except (httpx.HTTPError, ValueError) as exc:
        log(f"Could not poll Telegram commands: {exc}", "Commands")
        return is_paused(conn)

    updates = body.get("result") or []
    if not updates:
        return is_paused(conn)

    max_update_id = max(u.get("update_id", 0) for u in updates)
    set_bot_state(conn, _OFFSET_KEY, str(max_update_id + 1))

    for update in updates:
        msg = update.get("message") or update.get("channel_post") or {}
        chat_id = str((msg.get("chat") or {}).get("id", "")).strip()
        text = (msg.get("text") or "").strip()
        if not chat_id or chat_id not in allowed_set or not text.startswith("/"):
            continue

        cmd = text.split()[0].split("@")[0].lower()
        log(f"Received command {cmd} from chat {chat_id}", "Commands")

        if cmd == "/pause":
            set_bot_state(conn, _PAUSED_KEY, "true")
            await send_html_message(
                client,
                "⏸️ <b>House-Alert mis en pause.</b>\nEnvoyez /resume pour reprendre la veille.",
                chat_ids=[chat_id],
            )
        elif cmd == "/resume":
            set_bot_state(conn, _PAUSED_KEY, "false")
            await send_html_message(
                client,
                "▶️ <b>House-Alert réactivé !</b> La veille reprend immédiatement.",
                chat_ids=[chat_id],
            )
        elif cmd == "/criteria":
            summary = html.escape(format_criteria_summary())
            await send_html_message(
                client,
                f"🎯 <b>Critères de recherche actifs</b>\n\n{summary}",
                chat_ids=[chat_id],
            )
        elif cmd == "/status":
            rows = get_latest_scraper_health(conn)
            report = format_health_report_html(rows, paused=is_paused(conn))
            await send_html_message(client, report, chat_ids=[chat_id])
        elif cmd == "/help":
            help_text = (
                "🏠 <b>Commandes House-Alert</b>\n\n"
                "• /status — Santé et métriques des 18 agences\n"
                "• /criteria — Afficher les critères actifs\n"
                "• /pause — Suspendre les alertes\n"
                "• /resume — Reprendre les alertes\n\n"
                "<i>Les commandes sont traitées à chaque exécution planifiée (toutes les 5 min, 8h–22h).</i>"
            )
            await send_html_message(client, help_text, chat_ids=[chat_id])

    return is_paused(conn)
