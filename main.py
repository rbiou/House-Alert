"""
main.py

Async orchestrator and CLI entry point for House-Alert.

Modes:
  - Default        : polls Telegram commands, scrapes all 18 agencies concurrently,
                     filters against continuous criteria, sends Rich Messages,
                     persists state/telemetry to PostgreSQL, and alerts on anomalies.
  - --dry-run      : scrapes and evaluates criteria without touching DB or Telegram.
  - --preview      : sends up to 3 live sample Rich Messages without touching the DB.
  - --health-report: sends a Telegram health report of all agencies from DB history.
  - --agency SLUG  : restrict execution to one or more agency slugs (comma-separated
                     or repeated).
  - --list-agencies: list all registered agency slugs and exit.
"""

from __future__ import annotations

import argparse
import asyncio
import sys
import time
import traceback

import httpx
import psycopg2.extensions

from agencies import ALL_SCRAPERS, SCRAPERS_BY_SLUG
from agencies.base import AgencyScraper
from utils.commands import is_paused, process_telegram_commands
from utils.db import (
    KnownListingsMap,
    detect_health_anomalies,
    ensure_schema,
    get_latest_scraper_health,
    load_known_listings,
    record_listing,
    record_scraper_runs,
)
import utils.db_connexion as db_connexion
from utils.geocode import format_nearest_metro, geocode_address
from utils.http import create_async_client
from utils.models import Listing, ScraperRunResult
from utils.notify import (
    format_health_report_html,
    send_health_alert,
    send_html_message,
    send_notification,
)
from utils.utils import check_price_in_range, log, matches_criteria

_MAX_CONCURRENT_AGENCIES = 6
_PREVIEW_DEFAULT_SLUGS = ("laforet", "cdc", "inli")


def _select_scrapers(agency_args: list[str] | None) -> list[AgencyScraper]:
    if not agency_args:
        return list(ALL_SCRAPERS)

    requested: list[str] = []
    for raw in agency_args:
        for slug in raw.split(","):
            cleaned = slug.strip().lower()
            if cleaned:
                requested.append(cleaned)

    selected: list[AgencyScraper] = []
    unknown: list[str] = []
    for slug in requested:
        scraper = SCRAPERS_BY_SLUG.get(slug)
        if scraper is None:
            unknown.append(slug)
        elif scraper not in selected:
            selected.append(scraper)

    if unknown:
        valid = ", ".join(sorted(SCRAPERS_BY_SLUG))
        raise SystemExit(f"Unknown agency slug(s): {', '.join(unknown)}. Valid: {valid}")

    return selected


def _should_skip_known(
    listing: Listing,
    provider_cache: dict[str, tuple[str, float | None, float | None]],
) -> bool:
    """Return True if *listing* was already notified, or previously skipped and still out of range."""
    cached = provider_cache.get(listing.item_id)
    if cached is None:
        return False

    status, cached_price, cached_size = cached
    if status == "notified":
        return True

    # Previously rejected listing: skip re-fetching its detail page as long as
    # the stored (price, size) still fails current criteria.
    if status == "skipped" and cached_price and cached_size:
        if not check_price_in_range(cached_price, cached_size):
            return True

    return False


async def _run_single_agency(
    scraper: AgencyScraper,
    client: httpx.AsyncClient,
    semaphore: asyncio.Semaphore,
    db_lock: asyncio.Lock,
    notify_lock: asyncio.Lock,
    known_listings: KnownListingsMap,
    conn: psycopg2.extensions.connection | None,
    *,
    dry_run: bool = False,
) -> ScraperRunResult:
    result = ScraperRunResult(slug=scraper.slug, provider=scraper.provider)

    async with semaphore:
        started = time.perf_counter()
        try:
            log("Start scraping agency...", scraper.provider)
            listings = await scraper.scrape(client)
            result.listings_found = len(listings)
            log(f"{len(listings)} listing(s) found", scraper.provider)

            provider_cache = known_listings.get(scraper.provider, {})

            for listing in listings:
                if _should_skip_known(listing, provider_cache):
                    continue

                # Fast pre-filter BEFORE fetching detail pages / photos when card has price & size
                if listing.has_price_and_size:
                    ok, _reason = matches_criteria(listing)
                    if not ok:
                        if conn is not None and not dry_run:
                            async with db_lock:
                                record_listing(
                                    conn,
                                    listing.item_id,
                                    scraper.provider,
                                    status="skipped",
                                    price_eur=listing.price_eur,
                                    size_m2=listing.size_m2,
                                )
                        continue

                # Enrich with detail page (missing price/size, full gallery, DPE/rooms/furnished...)
                enriched = await scraper.enrich(client, listing)
                if enriched is None:
                    continue

                matched, _reason = matches_criteria(enriched)
                if not matched:
                    if conn is not None and not dry_run:
                        async with db_lock:
                            record_listing(
                                conn,
                                enriched.item_id,
                                scraper.provider,
                                status="skipped",
                                price_eur=enriched.price_eur,
                                size_m2=enriched.size_m2,
                            )
                    continue

                result.listings_matched += 1

                if dry_run:
                    coords = enriched.coords or await geocode_address(client, enriched.address)
                    metro = format_nearest_metro(coords)
                    metro_str = f" | 🚇 {metro}" if metro else ""
                    log(
                        f"[DRY-RUN] Match: {enriched.address} | {enriched.size} | "
                        f"{enriched.price} | {len(enriched.images)} photo(s){metro_str} => {enriched.url}",
                        scraper.provider,
                    )
                    continue

                log(
                    f"New listing: {enriched.address} - {enriched.size} - {enriched.price} => {enriched.url}",
                    scraper.provider,
                )
                async with notify_lock:
                    delivered = await send_notification(client, enriched)

                if delivered:
                    result.listings_notified += 1
                    if conn is not None:
                        async with db_lock:
                            record_listing(
                                conn,
                                enriched.item_id,
                                scraper.provider,
                                status="notified",
                                price_eur=enriched.price_eur,
                                size_m2=enriched.size_m2,
                            )
                else:
                    log(
                        f"Delivery failed for {enriched.item_id} — NOT marking notified so it retries next run",
                        scraper.provider,
                    )

        except Exception as exc:
            result.status = "error"
            result.error_message = f"{type(exc).__name__}: {exc}"
            log(f"Exception caught: {result.error_message}", scraper.provider)
            traceback.print_exc()

    result.duration_ms = int((time.perf_counter() - started) * 1000)
    return result


def _print_summary(results: list[ScraperRunResult], total_seconds: float) -> None:
    log("─" * 76, "Summary")
    log(
        f"{'Agency':<28} {'Status':<7} {'Found':>5} {'Match':>5} {'Sent':>5} {'Time':>7}",
        "Summary",
    )
    log("─" * 76, "Summary")
    for res in results:
        status_label = "OK" if res.status == "ok" else "ERROR"
        log(
            f"{res.provider:<28} {status_label:<7} {res.listings_found:>5} "
            f"{res.listings_matched:>5} {res.listings_notified:>5} {res.duration_ms / 1000:>6.1f}s",
            "Summary",
        )
    ok_count = sum(1 for r in results if r.status == "ok")
    total_found = sum(r.listings_found for r in results)
    total_matched = sum(r.listings_matched for r in results)
    total_sent = sum(r.listings_notified for r in results)
    log("─" * 76, "Summary")
    log(
        f"Done in {total_seconds:.1f}s — {ok_count}/{len(results)} agencies OK | "
        f"{total_found} found | {total_matched} matched | {total_sent} sent",
        "Summary",
    )


async def run_preview(agency_args: list[str] | None) -> None:
    """Send up to 3 live sample Rich Messages without touching the database."""
    scrapers = (
        _select_scrapers(agency_args)
        if agency_args
        else [SCRAPERS_BY_SLUG[s] for s in _PREVIEW_DEFAULT_SLUGS if s in SCRAPERS_BY_SLUG]
    )
    log(
        f"Running in preview mode (no DB reads/writes) on: {', '.join(s.slug for s in scrapers)}",
        "Preview",
    )

    sent = 0
    async with create_async_client() as client:
        for scraper in scrapers:
            if sent >= 3:
                break
            try:
                listings = await scraper.scrape(client)
            except Exception as exc:
                log(f"Preview scrape failed for {scraper.provider}: {exc}", "Preview")
                continue

            for listing in listings:
                if listing.has_price_and_size and not matches_criteria(listing)[0]:
                    continue
                enriched = await scraper.enrich(client, listing)
                if enriched is None or not matches_criteria(enriched)[0]:
                    continue
                log(
                    f"Preview ({scraper.provider}, {len(enriched.images)} photos): "
                    f"{enriched.address} - {enriched.size} - {enriched.price}",
                    "Preview",
                )
                if await send_notification(client, enriched):
                    sent += 1
                break

    log(f"Preview finished ({sent} notification(s) sent)", "Preview")


async def run_health_report() -> None:
    """Send an on-demand Telegram health report from PostgreSQL history."""
    conn = db_connexion.get_connexion()
    try:
        ensure_schema(conn)
        rows = get_latest_scraper_health(conn)
        paused = is_paused(conn)
        report_html = format_health_report_html(rows, paused=paused)
        async with create_async_client() as client:
            ok = await send_html_message(client, report_html)
        if not ok:
            raise SystemExit(1)
    finally:
        conn.close()


async def run_scrape(agency_args: list[str] | None, *, dry_run: bool = False) -> int:
    """Execute the full concurrent scraping pipeline. Returns process exit code."""
    scrapers = _select_scrapers(agency_args)
    started = time.perf_counter()

    conn: psycopg2.extensions.connection | None = None
    known_listings: KnownListingsMap = {}

    if not dry_run:
        conn = db_connexion.get_connexion()
        ensure_schema(conn)

    try:
        async with create_async_client() as client:
            if conn is not None:
                paused = await process_telegram_commands(client, conn)
                if paused:
                    log("Bot is currently paused via /pause — skipping scrape cycle.", "Main")
                    return 0
                known_listings = load_known_listings(conn)
                total_cached = sum(len(v) for v in known_listings.values())
                log(f"Loaded {total_cached} known listing(s) from database", "DB")

            semaphore = asyncio.Semaphore(_MAX_CONCURRENT_AGENCIES)
            db_lock = asyncio.Lock()
            notify_lock = asyncio.Lock()

            results = await asyncio.gather(
                *(
                    _run_single_agency(
                        scraper=scraper,
                        client=client,
                        semaphore=semaphore,
                        db_lock=db_lock,
                        notify_lock=notify_lock,
                        known_listings=known_listings,
                        conn=conn,
                        dry_run=dry_run,
                    )
                    for scraper in scrapers
                )
            )

            total_seconds = time.perf_counter() - started
            _print_summary(results, total_seconds)

            if conn is not None:
                record_scraper_runs(conn, results)
                anomalies = detect_health_anomalies(conn, results)
                if anomalies:
                    log(f"Detected {len(anomalies)} scraper health anomalie(s) — alerting", "Health")
                    await send_health_alert(client, anomalies)

            # Fail the run (exit 1) if every single agency errored out
            if results and all(r.status == "error" for r in results):
                log("All scrapers failed in this run!", "Main")
                return 1
            return 0
    finally:
        if conn is not None:
            conn.close()


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="house-alert",
        description="Monitor Parisian real estate agencies and send Telegram Rich Message alerts.",
    )
    parser.add_argument(
        "--preview",
        action="store_true",
        help="Send up to 3 live sample Telegram notifications without reading/writing the DB.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Scrape and evaluate criteria without touching the DB or sending Telegram alerts.",
    )
    parser.add_argument(
        "--health-report",
        action="store_true",
        help="Send a Telegram health status report of all agencies from DB history.",
    )
    parser.add_argument(
        "--agency",
        action="append",
        metavar="SLUG",
        help="Run only specific agency slug(s) (repeatable or comma-separated, e.g. --agency laforet,inli).",
    )
    parser.add_argument(
        "--list-agencies",
        action="store_true",
        help="Print all registered agency slugs and exit.",
    )
    return parser


def main() -> None:
    args = _build_parser().parse_args()

    if args.list_agencies:
        for scraper in ALL_SCRAPERS:
            print(f"{scraper.slug:<18} {scraper.provider}")
        return

    if args.health_report:
        asyncio.run(run_health_report())
        return

    if args.preview:
        asyncio.run(run_preview(args.agency))
        return

    exit_code = asyncio.run(run_scrape(args.agency, dry_run=args.dry_run))
    if exit_code != 0:
        sys.exit(exit_code)


if __name__ == "__main__":
    main()
