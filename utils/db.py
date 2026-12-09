"""
db.py

PostgreSQL persistence layer:
  - Backwards-compatible auto-migrations for ``public.alert``,
    ``public.scraper_run``, and ``public.bot_state``.
  - Single-query bulk preload of known listings (eliminates N+1 queries and
    avoids re-fetching detail pages for already-rejected listings).
  - Safe upserts with ``ON CONFLICT`` and automatic rollback on failure.
  - Scraper health telemetry and anomaly detection.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import psycopg2.extensions

from utils.models import ScraperRunResult
from utils.utils import log

# KnownListingCache maps provider -> {item_id: (status, price_eur, size_m2)}
KnownListingsMap = dict[str, dict[str, tuple[str, float | None, float | None]]]

_CONSECUTIVE_ERROR_THRESHOLD = 3
_CONSECUTIVE_ZERO_THRESHOLD = 6
_HEALTH_ALERT_COOLDOWN_HOURS = 6


def ensure_schema(conn: psycopg2.extensions.connection) -> None:
    """Create or safely migrate required tables without breaking existing data."""
    ddl = """
    CREATE TABLE IF NOT EXISTS public.alert (
        unique_id     TEXT      NOT NULL,
        provider      TEXT      NOT NULL,
        creation_date TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
        PRIMARY KEY (unique_id, provider)
    );
    ALTER TABLE public.alert ADD COLUMN IF NOT EXISTS status TEXT NOT NULL DEFAULT 'notified';
    ALTER TABLE public.alert ADD COLUMN IF NOT EXISTS price_eur DOUBLE PRECISION;
    ALTER TABLE public.alert ADD COLUMN IF NOT EXISTS size_m2 DOUBLE PRECISION;

    -- Backwards-compatibility: legacy public.alert tables created without a composite
    -- PRIMARY KEY / UNIQUE constraint need a unique index on (unique_id, provider)
    -- for ON CONFLICT upserts. Deduplicate any legacy duplicates first.
    DELETE FROM public.alert a
    USING public.alert b
    WHERE a.ctid > b.ctid
      AND a.unique_id = b.unique_id
      AND a.provider = b.provider;

    CREATE UNIQUE INDEX IF NOT EXISTS idx_alert_unique_id_provider
        ON public.alert (unique_id, provider);

    CREATE TABLE IF NOT EXISTS public.scraper_run (
        id                SERIAL    PRIMARY KEY,
        provider          TEXT      NOT NULL,
        run_at            TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
        duration_ms       INTEGER   NOT NULL,
        listings_found    INTEGER   NOT NULL DEFAULT 0,
        listings_matched  INTEGER   NOT NULL DEFAULT 0,
        listings_notified INTEGER   NOT NULL DEFAULT 0,
        status            TEXT      NOT NULL,
        error_message     TEXT
    );
    CREATE INDEX IF NOT EXISTS idx_scraper_run_provider_at
        ON public.scraper_run (provider, run_at DESC);

    CREATE TABLE IF NOT EXISTS public.bot_state (
        key        TEXT      PRIMARY KEY,
        value      TEXT      NOT NULL,
        updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
    );
    """
    try:
        with conn.cursor() as cur:
            cur.execute(ddl)
        conn.commit()
    except Exception:
        conn.rollback()
        raise


def load_known_listings(conn: psycopg2.extensions.connection) -> KnownListingsMap:
    """Load all previously seen listings in a single query."""
    known: KnownListingsMap = {}
    try:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT provider, unique_id, status, price_eur, size_m2 FROM public.alert"
            )
            for provider, item_id, status, price_eur, size_m2 in cur.fetchall():
                known.setdefault(provider, {})[item_id] = (status, price_eur, size_m2)
    except Exception as exc:
        conn.rollback()
        log(f"Failed to load known listings: {exc}", "DB")
        raise
    return known


def record_listing(
    conn: psycopg2.extensions.connection,
    item_id: str,
    provider: str,
    *,
    status: str = "notified",
    price_eur: float | None = None,
    size_m2: float | None = None,
) -> None:
    """Upsert a listing status ('notified' or 'skipped') safely with rollback guard."""
    sql = """
    INSERT INTO public.alert (unique_id, provider, creation_date, status, price_eur, size_m2)
    VALUES (%(id)s, %(provider)s, CURRENT_TIMESTAMP, %(status)s, %(price_eur)s, %(size_m2)s)
    ON CONFLICT (unique_id, provider) DO UPDATE SET
        status    = CASE
                        WHEN public.alert.status = 'notified' THEN 'notified'
                        ELSE EXCLUDED.status
                    END,
        price_eur = COALESCE(EXCLUDED.price_eur, public.alert.price_eur),
        size_m2   = COALESCE(EXCLUDED.size_m2, public.alert.size_m2)
    """
    try:
        with conn.cursor() as cur:
            cur.execute(
                sql,
                {
                    "id": item_id,
                    "provider": provider,
                    "status": status,
                    "price_eur": price_eur if price_eur and price_eur > 0 else None,
                    "size_m2": size_m2 if size_m2 and size_m2 > 0 else None,
                },
            )
        conn.commit()
    except Exception as exc:
        conn.rollback()
        log(f"Failed to record listing {provider}/{item_id}: {exc}", "DB")


def record_scraper_runs(
    conn: psycopg2.extensions.connection,
    results: list[ScraperRunResult],
) -> None:
    """Persist telemetry for all scrapers from the current cycle and prune old history."""
    if not results:
        return
    insert_sql = """
    INSERT INTO public.scraper_run (
        provider, duration_ms, listings_found, listings_matched,
        listings_notified, status, error_message
    )
    VALUES (
        %(provider)s, %(duration_ms)s, %(listings_found)s, %(listings_matched)s,
        %(listings_notified)s, %(status)s, %(error_message)s
    )
    """
    try:
        with conn.cursor() as cur:
            for res in results:
                cur.execute(
                    insert_sql,
                    {
                        "provider": res.provider,
                        "duration_ms": res.duration_ms,
                        "listings_found": res.listings_found,
                        "listings_matched": res.listings_matched,
                        "listings_notified": res.listings_notified,
                        "status": res.status,
                        "error_message": (res.error_message or "")[:500] or None,
                    },
                )
            cur.execute("DELETE FROM public.scraper_run WHERE run_at < NOW() - INTERVAL '14 days'")
        conn.commit()
    except Exception as exc:
        conn.rollback()
        log(f"Failed to record scraper runs: {exc}", "DB")


def get_bot_state(conn: psycopg2.extensions.connection, key: str, default: str | None = None) -> str | None:
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT value FROM public.bot_state WHERE key = %s", (key,))
            row = cur.fetchone()
            return row[0] if row else default
    except Exception as exc:
        conn.rollback()
        log(f"Failed to read bot_state[{key}]: {exc}", "DB")
        return default


def set_bot_state(conn: psycopg2.extensions.connection, key: str, value: str) -> None:
    sql = """
    INSERT INTO public.bot_state (key, value, updated_at)
    VALUES (%s, %s, CURRENT_TIMESTAMP)
    ON CONFLICT (key) DO UPDATE SET
        value = EXCLUDED.value,
        updated_at = CURRENT_TIMESTAMP
    """
    try:
        with conn.cursor() as cur:
            cur.execute(sql, (key, value))
        conn.commit()
    except Exception as exc:
        conn.rollback()
        log(f"Failed to write bot_state[{key}]: {exc}", "DB")


def detect_health_anomalies(
    conn: psycopg2.extensions.connection,
    results: list[ScraperRunResult],
) -> list[tuple[str, str]]:
    """Detect broken or silently-empty scrapers while respecting alert cooldowns.

    Returns a list of ``(provider, reason)`` anomalies that should trigger a Telegram alert.
    """
    anomalies: list[tuple[str, str]] = []
    candidates: list[tuple[str, str]] = []
    now = datetime.now(timezone.utc)
    cooldown = timedelta(hours=_HEALTH_ALERT_COOLDOWN_HOURS)

    try:
        with conn.cursor() as cur:
            for res in results:
                cur.execute(
                    """
                    SELECT status, listings_found, error_message
                    FROM public.scraper_run
                    WHERE provider = %s
                    ORDER BY run_at DESC
                    LIMIT %s
                    """,
                    (res.provider, max(_CONSECUTIVE_ERROR_THRESHOLD, _CONSECUTIVE_ZERO_THRESHOLD)),
                )
                recent = cur.fetchall()
                if not recent:
                    continue

                reason: str | None = None

                # 1. Consecutive hard errors
                if len(recent) >= _CONSECUTIVE_ERROR_THRESHOLD and all(
                    r[0] == "error" for r in recent[:_CONSECUTIVE_ERROR_THRESHOLD]
                ):
                    last_err = recent[0][2] or "Unknown error"
                    reason = (
                        f"{_CONSECUTIVE_ERROR_THRESHOLD} erreurs consécutives "
                        f"(dernière : {last_err[:120]})"
                    )

                # 2. Sudden drop to 0 listings on a previously active agency
                elif len(recent) >= _CONSECUTIVE_ZERO_THRESHOLD and all(
                    r[0] == "ok" and r[1] == 0 for r in recent[:_CONSECUTIVE_ZERO_THRESHOLD]
                ):
                    cur.execute(
                        """
                        SELECT MAX(listings_found)
                        FROM public.scraper_run
                        WHERE provider = %s AND run_at >= NOW() - INTERVAL '7 days'
                        """,
                        (res.provider,),
                    )
                    max_recent = cur.fetchone()[0] or 0
                    if max_recent > 0:
                        reason = (
                            f"0 annonce sur les {_CONSECUTIVE_ZERO_THRESHOLD} derniers runs "
                            f"(pic 7j : {max_recent}) — changement DOM ou blocage possible"
                        )

                if reason:
                    candidates.append((res.provider, reason))
    except Exception as exc:
        conn.rollback()
        log(f"Health anomaly check failed: {exc}", "DB")
        return anomalies

    for provider, reason in candidates:
        alert_key = f"health_alert:{provider}"
        last_alert_raw = get_bot_state(conn, alert_key)
        if last_alert_raw:
            try:
                last_dt = datetime.fromisoformat(last_alert_raw)
                if last_dt.tzinfo is None:
                    last_dt = last_dt.replace(tzinfo=timezone.utc)
                if now - last_dt < cooldown:
                    continue
            except ValueError:
                pass

        set_bot_state(conn, alert_key, now.isoformat())
        anomalies.append((provider, reason))

    return anomalies


def get_latest_scraper_health(conn: psycopg2.extensions.connection) -> list[dict]:
    """Fetch the latest status and 24h metrics for every monitored agency."""
    sql = """
    WITH latest AS (
        SELECT DISTINCT ON (provider)
            provider, run_at, duration_ms, listings_found, status, error_message
        FROM public.scraper_run
        ORDER BY provider, run_at DESC
    ),
    stats_24h AS (
        SELECT
            provider,
            COUNT(*) AS runs_24h,
            SUM(CASE WHEN status = 'error' THEN 1 ELSE 0 END) AS errors_24h,
            SUM(listings_notified) AS notified_24h
        FROM public.scraper_run
        WHERE run_at >= NOW() - INTERVAL '24 hours'
        GROUP BY provider
    )
    SELECT
        l.provider, l.run_at, l.duration_ms, l.listings_found, l.status, l.error_message,
        COALESCE(s.runs_24h, 0), COALESCE(s.errors_24h, 0), COALESCE(s.notified_24h, 0)
    FROM latest l
    LEFT JOIN stats_24h s ON s.provider = l.provider
    ORDER BY l.provider ASC
    """
    rows: list[dict] = []
    try:
        with conn.cursor() as cur:
            cur.execute(sql)
            for (
                provider,
                run_at,
                duration_ms,
                listings_found,
                status,
                error_message,
                runs_24h,
                errors_24h,
                notified_24h,
            ) in cur.fetchall():
                rows.append(
                    {
                        "provider": provider,
                        "run_at": run_at,
                        "duration_ms": duration_ms,
                        "listings_found": listings_found,
                        "status": status,
                        "error_message": error_message,
                        "runs_24h": runs_24h,
                        "errors_24h": errors_24h,
                        "notified_24h": notified_24h,
                    }
                )
    except Exception as exc:
        conn.rollback()
        log(f"Failed to fetch scraper health summary: {exc}", "DB")
    return rows
