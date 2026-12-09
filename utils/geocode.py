"""
geocode.py

Async address geocoding for Parisian listings via the official French
Base Adresse Nationale (BAN) API (https://api-adresse.data.gouv.fr),
plus offline nearest Paris Métro / RER station lookup from official IDFM data.
"""

from __future__ import annotations

from functools import lru_cache
import json
import math
from pathlib import Path
import re

import httpx

from utils.utils import log

_BAN_SEARCH_URL = "https://api-adresse.data.gouv.fr/search/"
_USER_AGENT = "House-Alert/2.0"
_TIMEOUT_SECONDS = 5.0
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

_METRO_DATA_PATH = Path(__file__).resolve().parent / "data" / "paris_metro.json"
_GEOCODE_CACHE: dict[str, tuple[float, float, int] | None] = {}


@lru_cache(maxsize=1)
def _load_metro_stations() -> list[dict]:
    """Load the static IDFM Paris Métro / RER station coordinates."""
    try:
        with _METRO_DATA_PATH.open("r", encoding="utf-8") as fh:
            return json.load(fh)
    except OSError as exc:
        log(f"Could not load Paris Metro dataset ({_METRO_DATA_PATH}): {exc}", "Geocode")
        return []


def _haversine_meters(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Compute great-circle distance in meters between two WGS84 points."""
    r = 6_371_000.0
    phi1, phi2 = math.radians(lat1), math.radians(lat2)
    dphi = math.radians(lat2 - lat1)
    dlambda = math.radians(lon2 - lon1)
    a = math.sin(dphi / 2) ** 2 + math.cos(phi1) * math.cos(phi2) * math.sin(dlambda / 2) ** 2
    return 2 * r * math.atan2(math.sqrt(a), math.sqrt(1 - a))


def find_nearest_metro(
    lat: float,
    lon: float,
    *,
    max_distance_m: int = 900,
) -> tuple[str, list[str], int] | None:
    """Return ``(station_name, lines, distance_m)`` for the closest Métro/RER station.

    Returns ``None`` if no station is within *max_distance_m*.
    """
    stations = _load_metro_stations()
    if not stations:
        return None

    best_station: dict | None = None
    best_dist = float("inf")
    for station in stations:
        dist = _haversine_meters(lat, lon, station["lat"], station["lon"])
        if dist < best_dist:
            best_dist = dist
            best_station = station

    if best_station is None or best_dist > max_distance_m:
        return None

    rounded_dist = max(20, int(round(best_dist / 10.0) * 10))
    return (best_station["name"], best_station["lines"], rounded_dist)


def format_nearest_metro(coords: tuple[float, float, int] | None) -> str | None:
    """Format the nearest Métro/RER line only when coordinates are street/house-level precise.

    Avoids displaying a misleading station when coordinates are merely an
    arrondissement centroid (``zoom < 15``).
    """
    if coords is None:
        return None
    lat, lon, zoom = coords
    if zoom < 15:
        return None
    nearest = find_nearest_metro(lat, lon)
    if nearest is None:
        return None
    name, lines, dist_m = nearest
    lines_str = ", ".join(lines[:4])
    return f"{name} ({lines_str} · ~{dist_m} m)"


async def geocode_address(
    client: httpx.AsyncClient,
    address: str,
) -> tuple[float, float, int] | None:
    """Resolve a Parisian address to ``(latitude, longitude, zoom)`` for a minimap.

    Returns ``None`` when the address is too generic (e.g. bare ``"Paris"``),
    cannot be resolved with sufficient confidence, or if BAN is unavailable.
    """
    raw = (address or "").strip()
    if not raw or re.fullmatch(r"paris(?:\s*,?\s*france)?", raw, re.IGNORECASE):
        return None

    cache_key = raw.lower()
    if cache_key in _GEOCODE_CACHE:
        return _GEOCODE_CACHE[cache_key]

    params: dict[str, str | int] = {"q": raw, "limit": 1}

    postcode_match = re.search(r"\b(75\d{3})\b", raw)
    if postcode_match:
        postcode = postcode_match.group(1)
        params["postcode"] = postcode
        # If the string is only "Paris (75015)" / "Paris 15e (75015)" / "Paris 75015",
        # query the arrondissement directly so BAN returns the arrondissement centroid
        # rather than Paris 1er or a spurious street.
        remainder = re.sub(r"\bparis\b", "", raw, flags=re.IGNORECASE)
        remainder = re.sub(r"\b\d{1,2}\s*(?:er|ère|ème|eme|e|è)\b", "", remainder, flags=re.IGNORECASE)
        remainder = re.sub(r"\barrondissement\b", "", remainder, flags=re.IGNORECASE)
        remainder = re.sub(r"[\(\)\s,\-]*75\d{3}[\(\)\s,\-]*", "", remainder).strip()
        if not remainder:
            arr = 16 if postcode == "75116" else int(postcode[-2:])
            suffix = "er" if arr == 1 else "e"
            params["q"] = f"Paris {arr}{suffix} Arrondissement"

    try:
        response = await client.get(
            _BAN_SEARCH_URL,
            params=params,
            headers={"User-Agent": _USER_AGENT},
            timeout=_TIMEOUT_SECONDS,
        )
        response.raise_for_status()
        features = response.json().get("features", [])
    except (httpx.HTTPError, ValueError) as exc:
        log(f"Geocoding failed for '{raw}': {exc}", "Geocode")
        return None

    if not features:
        _GEOCODE_CACHE[cache_key] = None
        return None

    feature = features[0]
    props = feature.get("properties", {})
    score = props.get("score", 0.0)
    coords = feature.get("geometry", {}).get("coordinates", [])
    if len(coords) != 2 or score < _MIN_SCORE:
        _GEOCODE_CACHE[cache_key] = None
        return None

    lon, lat = float(coords[0]), float(coords[1])
    if not (
        _PARIS_LAT_RANGE[0] <= lat <= _PARIS_LAT_RANGE[1]
        and _PARIS_LON_RANGE[0] <= lon <= _PARIS_LON_RANGE[1]
    ):
        _GEOCODE_CACHE[cache_key] = None
        return None

    zoom = _ZOOM_BY_TYPE.get(props.get("type", ""), 14)
    result = (lat, lon, zoom)
    _GEOCODE_CACHE[cache_key] = result
    return result
