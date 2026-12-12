"""
parsing.py

Shared text parsing and normalization helpers for Parisian real estate listings:
postal codes, arrondissements, prices, surfaces, residential filtering, and
rich metadata extraction (rooms, furnished status, floor/elevator, DPE, CC/HC).
"""

from __future__ import annotations

import re

PARIS_POSTCODE_RE = re.compile(r"\b(750(?:0[1-9]|1[0-9]|20)|75116)\b")
PARIS_ARR_RE = re.compile(r"\bparis\s*0?(\d{1,2})\s*(?:er|ère|ème|eme|e|è|ᵉ)?\b", re.I)

NON_RESIDENTIAL_KEYWORDS = (
    "parking",
    "garage",
    "box",
    "emplacement",
    "stationnement",
    "local",
    "commerce",
    "commercial",
    "bureau",
    "bureaux",
    "boutique",
    "cave",
    "entrepôt",
    "entrepot",
)

RESIDENTIAL_KEYWORDS = (
    "appartement",
    "studio",
    "maison",
    "duplex",
    "triplex",
    "loft",
    "souplex",
    "chambre",
    "t1",
    "t2",
    "t3",
    "t4",
    "t5",
    "f1",
    "f2",
    "f3",
    "f4",
    "f5",
)

COLOCATION_KEYWORDS = ("colocation", "coloc", "chambre chez", "chambre en colocation")
BAIL_MOBILITE_KEYWORDS = ("bail mobilité", "bail mobilite", "bail étudiant", "bail etudiant")


def arrondissement_from_postcode(postcode: str) -> int | None:
    """Convert a Paris postcode ('75001'..'75020', '75116') into its arrondissement (1..20)."""
    if postcode == "75116":
        return 16
    if postcode.startswith("750") and len(postcode) == 5 and postcode.isdigit():
        arr = int(postcode[-2:])
        if 1 <= arr <= 20:
            return arr
    return None


def extract_paris_postcode(text: str) -> str | None:
    """Return the first valid Paris intra-muros postcode found in *text*, or None."""
    match = PARIS_POSTCODE_RE.search(text or "")
    return match.group(1) if match else None


def extract_paris_arrondissement(text: str) -> int | None:
    """Extract Paris arrondissement (1..20) from postcode or 'Paris Xe' mention."""
    if not text:
        return None
    postcode = extract_paris_postcode(text)
    if postcode:
        return arrondissement_from_postcode(postcode)
    arr_match = PARIS_ARR_RE.search(text)
    if arr_match:
        arr = int(arr_match.group(1))
        if 1 <= arr <= 20:
            return arr
    return None


def format_arrondissement(arr: int) -> str:
    """Format an arrondissement number with proper French ordinal ('1er', '2e'..'20e')."""
    return "1er" if arr == 1 else f"{arr}e"


def format_paris_address(text: str, *, fallback_url: str = "") -> tuple[str | None, int | None]:
    """Normalize a Paris location string into ``(address, arrondissement)``.

    Returns ``(None, None)`` when *text* does not refer to Paris intra-muros.
    """
    cleaned = (text or "").strip()
    combined = f"{cleaned} {fallback_url}".strip()

    postcode = extract_paris_postcode(combined)
    if postcode:
        arr = arrondissement_from_postcode(postcode)
        if arr is not None:
            return (f"Paris {format_arrondissement(arr)} ({postcode})", arr)

    arr = extract_paris_arrondissement(combined)
    if arr is not None:
        return (f"Paris {format_arrondissement(arr)} (750{arr:02d})", arr)

    if re.fullmatch(r"paris(?:\s*,?\s*france)?", cleaned, re.I):
        return ("Paris", None)

    return (None, None)


def parse_price(price: float | str) -> float:
    """Parse a listing price (numeric or raw string like '1 482,50 €') into a float.

    Returns ``0.0`` when the value cannot be parsed cleanly.
    """
    if isinstance(price, (int, float)):
        return float(price)
    if not isinstance(price, str):
        return 0.0

    # Normalize English thousands comma like '1,070€' -> '1070€'
    normalized = re.sub(r"(\d),(\d{3})\b", r"\1\2", price)
    # Remove spaces & non-breaking spaces
    normalized = re.sub(r"[\s\u00a0\u202f]+", "", normalized).replace(",", ".")
    match = re.search(r"\d+(?:\.\d+)?", normalized)
    if not match:
        return 0.0
    try:
        return float(match.group(0))
    except ValueError:
        return 0.0


def parse_size(size: float | str) -> float:
    """Parse a listing surface (numeric or raw string like '49,5 m²') into a float.

    Returns ``0.0`` when the value cannot be parsed cleanly.
    """
    if isinstance(size, (int, float)):
        return float(size)
    if not isinstance(size, str):
        return 0.0

    cleaned = re.sub(r"m(?:²|2)?.*$", "", size, flags=re.I)
    cleaned = re.sub(r"[\s\u00a0\u202f]+", "", cleaned).replace(",", ".")
    match = re.search(r"\d+(?:\.\d+)?", cleaned)
    if not match:
        return 0.0
    try:
        return float(match.group(0))
    except ValueError:
        return 0.0


def extract_size_m2(text: str) -> float:
    """Extract a surface area in m² from free text (e.g. 'Appartement 42,5 m²')."""
    if not text:
        return 0.0
    match = re.search(r"(\d+(?:[.,]\d+)?)\s*m\s*(?:²|2\b)", text, re.I)
    if not match:
        return 0.0
    return parse_size(match.group(1))


_PRICE_EUR_RE = re.compile(
    r"(?<!\d)("
    r"\d{1,3}(?:,\d{3})+(?:\.\d{1,2})?"
    r"|\d{1,3}(?:[\s\u00a0\u202f]\d{3})+(?:[.,]\d{1,2})?"
    r"|\d+(?:[.,]\d{1,2})?"
    r")\s*€"
)


def extract_price_eur(text: str) -> float:
    """Extract a Euro amount from free text (e.g. '2 368,12 €', '868,40 €', '1 550 €')."""
    if not text:
        return 0.0
    match = _PRICE_EUR_RE.search(text)
    if not match:
        return 0.0
    return parse_price(match.group(1))


def format_price(price_eur: float) -> str:
    """Format a numeric rent cleanly in French (e.g. '1 450 €' or '1 450,50 €')."""
    if price_eur <= 0:
        return "0 €"
    if abs(price_eur - round(price_eur)) < 0.01:
        formatted = f"{int(round(price_eur)):,}".replace(",", " ")
    else:
        formatted = f"{price_eur:,.2f}".replace(",", " ").replace(".", ",")
    return f"{formatted} €"


def format_size(size_m2: float) -> str:
    """Format a surface cleanly in French (e.g. '42 m²' or '42,5 m²')."""
    if size_m2 <= 0:
        return "0 m²"
    if abs(size_m2 - round(size_m2)) < 0.05:
        return f"{int(round(size_m2))} m²"
    return f"{size_m2:.1f}".replace(".", ",") + " m²"


def is_non_residential(text: str) -> bool:
    """Return True if *text* clearly indicates a parking, office, shop, or cellar."""
    lower = (text or "").lower()
    return any(re.search(rf"\b{re.escape(kw)}\b", lower) for kw in NON_RESIDENTIAL_KEYWORDS)


def is_residential(text: str) -> bool:
    """Return True if *text* contains a residential property keyword."""
    lower = (text or "").lower()
    return any(re.search(rf"\b{re.escape(kw)}\b", lower) for kw in RESIDENTIAL_KEYWORDS)


def is_colocation(text: str) -> bool:
    lower = (text or "").lower()
    return any(kw in lower for kw in COLOCATION_KEYWORDS)


def is_bail_mobilite(text: str) -> bool:
    lower = (text or "").lower()
    return any(kw in lower for kw in BAIL_MOBILITE_KEYWORDS)


def extract_metadata_from_text(text: str) -> dict[str, object]:
    """Best-effort extraction of structured apartment metadata from detail/card text.

    Extracts when unambiguously present:
      - ``rooms`` (int)
      - ``furnished`` (bool)
      - ``floor`` (str, e.g. '3e étage' or 'RDC')
      - ``has_elevator`` (bool)
      - ``dpe`` (str, 'A'..'G')
      - ``charges_included`` (bool)
    """
    meta: dict[str, object] = {}
    if not text:
        return meta

    # Rooms: "2 pièces", "3 pieces", "T2", "F3", "Studio"
    rooms_match = re.search(r"\b(\d+)\s*pi[eè]ces?\b", text, re.I)
    if rooms_match:
        rooms = int(rooms_match.group(1))
        if 1 <= rooms <= 12:
            meta["rooms"] = rooms
    else:
        tf_match = re.search(r"\b[TF]([1-9])\b", text)
        if tf_match:
            meta["rooms"] = int(tf_match.group(1))
        elif re.search(r"\bstudio\b", text, re.I):
            meta["rooms"] = 1

    # Furnished vs unfurnished (check negative first!)
    if re.search(r"\b(?:non[\s\-]+meubl[ée]e?|location\s+vide|lou[ée]\s+vide)\b", text, re.I):
        meta["furnished"] = False
    elif re.search(r"\bmeubl[ée]e?\b", text, re.I):
        meta["furnished"] = True

    # Floor
    if re.search(r"\b(?:rez[\s\-]+de[\s\-]+chauss[ée]e|rdc)\b", text, re.I):
        meta["floor"] = "RDC"
    else:
        floor_match = re.search(
            r"\b(\d{1,2})\s*(?:er|ère|ème|eme|e|è|ᵉ)?\s*[ée]tage\b"
            r"|\b[ée]tage\s*[:\-]?\s*(\d{1,2})\b",
            text,
            re.I,
        )
        if floor_match:
            fl = int(floor_match.group(1) or floor_match.group(2))
            if fl == 0:
                meta["floor"] = "RDC"
            elif 1 <= fl <= 35:
                meta["floor"] = f"{format_arrondissement(fl)} étage"

    # Elevator
    if re.search(r"\bsans\s+ascenseur\b|\bascenseur\s*[:\-]?\s*non\b", text, re.I):
        meta["has_elevator"] = False
    elif re.search(r"\bavec\s+ascenseur\b|\bascenseur\s*[:\-]?\s*oui\b", text, re.I):
        meta["has_elevator"] = True

    # DPE rating (strict pattern to avoid matching stray letters)
    dpe_match = re.search(
        r"\b(?:DPE|classe\s+[ée]nerg(?:ie|[ée]tique)|diagnostic\s+de\s+performance\s+[ée]nerg[ée]tique)"
        r"\s*[:\-]?\s*(?:classe\s+)?([A-G])\b",
        text,
        re.I,
    )
    if dpe_match:
        meta["dpe"] = dpe_match.group(1).upper()

    # Charges included (CC / HC)
    if re.search(r"\b(?:charges\s+comprises|c\.?\s*c\.?|cc/mois|€\s*cc)\b", text, re.I):
        meta["charges_included"] = True
    elif re.search(r"\b(?:hors\s+charges|h\.?\s*c\.?|€\s*hc)\b", text, re.I):
        meta["charges_included"] = False

    return meta


def apply_extracted_metadata(listing, text: str) -> None:
    """Populate any unset metadata fields on *listing* from *text*."""
    meta = extract_metadata_from_text(text)
    if listing.rooms is None and "rooms" in meta:
        listing.rooms = meta["rooms"]
    if listing.furnished is None and "furnished" in meta:
        listing.furnished = meta["furnished"]
    if listing.floor is None and "floor" in meta:
        listing.floor = meta["floor"]
    if listing.has_elevator is None and "has_elevator" in meta:
        listing.has_elevator = meta["has_elevator"]
    if listing.dpe is None and "dpe" in meta:
        listing.dpe = meta["dpe"]
    if listing.charges_included is None and "charges_included" in meta:
        listing.charges_included = meta["charges_included"]
