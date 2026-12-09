"""
geocode.py

Lightweight address geocoding for Parisian listings using the official French
Base Adresse Nationale (BAN) API (https://api-adresse.data.gouv.fr).
"""

from __future__ import annotations

from functools import lru_cache
import re

import requests

from utils.utils import log

_BAN_SEARCH_URL = "https://api-adresse.data.gouv.fr/search/"
_USER_AGENT = "House-Alert/1.0"
_TIMEOUT_SECONDS = 5
_MIN_SCORE = 0.35

# Bounding box covering Paris and immediate inner suburbs
_PARIS_LAT_RANGE = (48.75, 48.98)
_PARIS_LON_RANGE = (2.15, 2.55)

_ZOOM_BY_TYPE = {
    "housenumber": 16,
    "street": 15,
    "locality": 15,
    "municipality": 13,
}


@lru_cache(maxsize=128)
def geocode_address(address: str) -> tuple[float, float, int] | None:
    """Resolve a Parisian address to ``(latitude, longitude, zoom)`` for a minimap.

    Returns ``None`` when the address is too generic (e.g. bare ``"Paris"``),
    cannot be resolved with sufficient confidence, or if the geocoding service
    is unavailable.
    """
    raw = (address or "").strip()
    if not raw or re.fullmatch(r"paris(?:\s*,?\s*france)?", raw, re.IGNORECASE):
        return None

    params: dict[str, str | int] = {"q": raw, "limit": 1}

    postcode_match = re.search(r"\b(75\d{3})\b", raw)
    if postcode_match:
        postcode = postcode_match.group(1)
        params["postcode"] = postcode
        # If the string is only "Paris (75015)" / "Paris 15e (75015)" / "Paris 75015",
        # query the arrondissement directly so BAN returns the arrondissement centroid
        # rather than Paris 1er or a spurious street like "Voie S/19".
        remainder = re.sub(r"\bparis\b", "", raw, flags=re.IGNORECASE)
        remainder = re.sub(r"\b\d{1,2}\s*(?:er|ère|ème|e|è)\b", "", remainder, flags=re.IGNORECASE)
        remainder = re.sub(r"\barrondissement\b", "", remainder, flags=re.IGNORECASE)
        remainder = re.sub(r"[\(\)\s,\-]*75\d{3}[\(\)\s,\-]*", "", remainder).strip()
        if not remainder:
            arr = int(postcode[-2:])
            suffix = "er" if arr == 1 else "e"
            params["q"] = f"Paris {arr}{suffix} Arrondissement"

    try:
        response = requests.get(
            _BAN_SEARCH_URL,
            params=params,
            headers={"User-Agent": _USER_AGENT},
            timeout=_TIMEOUT_SECONDS,
        )
        response.raise_for_status()
        features = response.json().get("features", [])
    except (requests.RequestException, ValueError) as exc:
        log(f"Geocoding failed for '{raw}': {exc}", "Geocode")
        return None

    if not features:
        return None

    feature = features[0]
    props = feature.get("properties", {})
    score = props.get("score", 0.0)
    coords = feature.get("geometry", {}).get("coordinates", [])
    if len(coords) != 2 or score < _MIN_SCORE:
        return None

    lon, lat = float(coords[0]), float(coords[1])
    if not (
        _PARIS_LAT_RANGE[0] <= lat <= _PARIS_LAT_RANGE[1]
        and _PARIS_LON_RANGE[0] <= lon <= _PARIS_LON_RANGE[1]
    ):
        return None

    zoom = _ZOOM_BY_TYPE.get(props.get("type", ""), 14)
    return (lat, lon, zoom)
