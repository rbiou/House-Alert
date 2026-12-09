"""
agencies/__init__.py

Central registry of all monitored Parisian real estate agency scrapers.
To add a new agency, implement an ``AgencyScraper`` subclass in ``agencies/``
and register an instance in ``ALL_SCRAPERS``.
"""

from __future__ import annotations

from agencies.base import AgencyScraper
from agencies.brews import BrewsScraper
from agencies.ca import CaScraper
from agencies.cattalanjohnson import CattalanJohnsonScraper
from agencies.cdc import CdcScraper
from agencies.century21 import Century21Scraper
from agencies.citya import CityaScraper
from agencies.concordia import ConcordiaScraper
from agencies.dupleix import DupleixScraper
from agencies.etoile import EtoileScraper
from agencies.gestia import GestiaScraper
from agencies.gtf import GtfScraper
from agencies.immopolis import ImmopolisScraper
from agencies.inli import InliScraper
from agencies.laforet import LaforetScraper
from agencies.oralia import OraliaScraper
from agencies.pgi import PgiScraper
from agencies.pichet import PichetScraper
from agencies.wizi import WiziScraper

ALL_SCRAPERS: list[AgencyScraper] = [
    InliScraper(),
    CdcScraper(),
    GestiaScraper(),
    PichetScraper(),
    CityaScraper(),
    CaScraper(),
    OraliaScraper(),
    EtoileScraper(),
    PgiScraper(),
    CattalanJohnsonScraper(),
    ConcordiaScraper(),
    GtfScraper(),
    BrewsScraper(),
    DupleixScraper(),
    WiziScraper(),
    LaforetScraper(),
    Century21Scraper(),
    ImmopolisScraper(),
]

SCRAPERS_BY_SLUG: dict[str, AgencyScraper] = {s.slug: s for s in ALL_SCRAPERS}
