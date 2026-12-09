"""
utils.py

Shared utilities: logging helper, price/size filter criteria, and validation logic.
"""

from __future__ import annotations

import re
from datetime import datetime

# Rental criteria: (minimum size in m², maximum price in €) based on 36 €/m²
# A listing is a match if it fits any of these brackets.
TARGET_HOUSES = [
    {"price": 900.0,  "sizeMin": 25.0},
    {"price": 1080.0, "sizeMin": 30.0},
    {"price": 1260.0, "sizeMin": 35.0},
    {"price": 1440.0, "sizeMin": 40.0},
    {"price": 1620.0, "sizeMin": 45.0},
    {"price": 1800.0, "sizeMin": 50.0},
    {"price": 1980.0, "sizeMin": 55.0},
]

MIN_SIZE = int(min(house["sizeMin"] for house in TARGET_HOUSES))
MAX_PRICE = int(max(house["price"] for house in TARGET_HOUSES))


def log(message: str = "Log", domain: str = "app") -> None:
    timestamp = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
    print(f"\033[90m{timestamp}\033[0m｜[House-Alert] [{domain}] {message}")


def parse_price(price: float | str) -> float:
    """Parse a listing price (numeric or raw string like '1 482,50 €') into a float."""
    if isinstance(price, str):
        return float(re.sub(r'[^\d.]', '', price.replace(" ", "").replace(",", ".")))
    return float(price)


def parse_size(size: float | str) -> float:
    """Parse a listing size (numeric or raw string like '49 m²') into a float."""
    if isinstance(size, str):
        return float(re.sub(r'm.*$', '', size).replace(" ", "").replace(",", "."))
    return float(size)


def check_price_in_range(price: float | str, size: float | str) -> bool:
    """
    Return True if the listing matches at least one target bracket.

    A bracket matches when:
      - the listing size >= bracket minimum size, AND
      - the listing price <= bracket maximum price.

    :param price: Listing price (numeric or raw string like "850 €").
    :param size:  Listing size  (numeric or raw string like "32 m²").
    :return: True if the listing fits any bracket; False otherwise.
    """
    price_val = parse_price(price)
    size_val = parse_size(size)

    if price_val <= 0 or size_val <= 0:
        return False

    for house in TARGET_HOUSES:
        if size_val >= house["sizeMin"] and price_val <= house["price"]:
            return True

    return False
