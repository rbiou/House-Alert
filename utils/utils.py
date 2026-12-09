"""
utils.py

Shared utilities: structured console logging and search criteria / filtering logic.
Edit the constants below directly to customize your rental search.
"""

from __future__ import annotations

from datetime import datetime

from utils.models import Listing
from utils.parsing import (
    extract_paris_arrondissement,
    is_bail_mobilite,
    is_colocation,
    parse_price,
    parse_size,
)

# ── Search criteria (edit directly here) ─────────────────────────────────────
# Continuous rent-per-m² rule (replaces discrete 5 m² step brackets so e.g.
# a 44 m² flat at 1 500 € = 34.1 €/m² is properly matched).
MIN_SIZE: int = 25              # Minimum surface in m²
MAX_SIZE: int | None = None     # Optional upper surface limit in m² (None = no limit)
MAX_PRICE: int = 1980           # Absolute monthly rent ceiling in €
MAX_PRICE_PER_SQM: float = 36.0 # Maximum rent per m² (€/m²)

# Optional fine-grained filters (set to None / empty set to disable)
ALLOWED_ARRONDISSEMENTS: set[int] | None = None  # e.g. {9, 10, 11, 12, 15} or None for all Paris
EXCLUDED_ARRONDISSEMENTS: set[int] = set()       # e.g. {16, 18}
FURNISHED: bool | None = None                    # True = meublé, False = non meublé, None = both
MIN_ROOMS: int | None = None                     # e.g. 2 for T2+, None = any
MAX_ROOMS: int | None = None                     # e.g. 4, None = any
EXCLUDED_DPE: set[str] = set()                   # e.g. {"F", "G"} to skip passoires thermiques
EXCLUDE_COLOCATION: bool = True                  # Skip shared apartments (colocations)
EXCLUDE_BAIL_MOBILITE: bool = False              # Skip bail mobilité / bail étudiant


def log(message: str = "Log", domain: str = "app") -> None:
    timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    print(f"\033[90m{timestamp}\033[0m｜[House-Alert] [{domain}] {message}")


def check_price_in_range(price: float | str, size: float | str) -> bool:
    """Return True if *(price, size)* satisfies the continuous rent/m² criteria."""
    price_val = parse_price(price)
    size_val = parse_size(size)

    if price_val <= 0 or size_val <= 0:
        return False
    if size_val < MIN_SIZE:
        return False
    if MAX_SIZE is not None and size_val > MAX_SIZE:
        return False
    if price_val > MAX_PRICE:
        return False
    if (price_val / size_val) > MAX_PRICE_PER_SQM:
        return False
    return True


def matches_criteria(listing: Listing) -> tuple[bool, str | None]:
    """Evaluate all configured criteria on *listing*.

    Returns ``(True, None)`` on a match, or ``(False, reason)`` when rejected.
    Unknown optional attributes (e.g. missing DPE or furnished flag) are NOT
    penalized so valid listings with sparse agency pages are never dropped.
    """
    price_val = listing.price_eur or parse_price(listing.price)
    size_val = listing.size_m2 or parse_size(listing.size)

    if not check_price_in_range(price_val, size_val):
        return (False, f"price/size out of range ({size_val:g} m², {price_val:g} €)")

    arr = listing.arrondissement or extract_paris_arrondissement(f"{listing.address} {listing.url}")
    if arr is not None:
        if ALLOWED_ARRONDISSEMENTS is not None and arr not in ALLOWED_ARRONDISSEMENTS:
            return (False, f"arrondissement {arr} not in ALLOWED_ARRONDISSEMENTS")
        if arr in EXCLUDED_ARRONDISSEMENTS:
            return (False, f"arrondissement {arr} excluded")

    if FURNISHED is not None and listing.furnished is not None and listing.furnished != FURNISHED:
        expected = "meublé" if FURNISHED else "non meublé"
        return (False, f"furnished filter ({expected})")

    if listing.rooms is not None:
        if MIN_ROOMS is not None and listing.rooms < MIN_ROOMS:
            return (False, f"rooms {listing.rooms} < {MIN_ROOMS}")
        if MAX_ROOMS is not None and listing.rooms > MAX_ROOMS:
            return (False, f"rooms {listing.rooms} > {MAX_ROOMS}")

    if EXCLUDED_DPE and listing.dpe and listing.dpe.upper() in {d.upper() for d in EXCLUDED_DPE}:
        return (False, f"DPE {listing.dpe} excluded")

    if EXCLUDE_COLOCATION and listing.raw_text and is_colocation(listing.raw_text):
        return (False, "colocation excluded")

    if EXCLUDE_BAIL_MOBILITE and listing.raw_text and is_bail_mobilite(listing.raw_text):
        return (False, "bail mobilité/étudiant excluded")

    return (True, None)


def format_criteria_summary() -> str:
    """Return a concise human-readable French summary of active search criteria."""
    size_range = f"≥ {MIN_SIZE} m²" if MAX_SIZE is None else f"{MIN_SIZE}–{MAX_SIZE} m²"
    lines = [
        f"• Surface : {size_range}",
        f"• Loyer max : {MAX_PRICE} € (plafond {MAX_PRICE_PER_SQM:g} €/m²)",
    ]
    if ALLOWED_ARRONDISSEMENTS:
        arrs = ", ".join(f"{a}e" if a > 1 else "1er" for a in sorted(ALLOWED_ARRONDISSEMENTS))
        lines.append(f"• Arrondissements : {arrs}")
    elif EXCLUDED_ARRONDISSEMENTS:
        arrs = ", ".join(f"{a}e" if a > 1 else "1er" for a in sorted(EXCLUDED_ARRONDISSEMENTS))
        lines.append(f"• Arrondissements exclus : {arrs}")
    else:
        lines.append("• Zone : Paris intra-muros (75001–75020)")
    if FURNISHED is not None:
        lines.append(f"• Ameublement : {'Meublé' if FURNISHED else 'Non meublé'}")
    if MIN_ROOMS is not None or MAX_ROOMS is not None:
        lines.append(f"• Pièces : {MIN_ROOMS or 1}–{MAX_ROOMS or '∞'}")
    if EXCLUDED_DPE:
        lines.append(f"• DPE exclus : {', '.join(sorted(EXCLUDED_DPE))}")
    return "\n".join(lines)
