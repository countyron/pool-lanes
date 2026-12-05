#!/usr/bin/env python3
"""
Pool Lane Availability - Scheduled Scraper

Sources:
- Manly Outdoor 50m
- Manly Indoor 25m
- Warringah Aquatic Centre

Features:
- Automatic timetable retrieval
- Current-week date validation
- Incapsula block detection
- Outdoor retry
- Preserves previous data on failure
- Independent pool updates
- GitHub Actions compatible
"""

import json
import re
import sys

from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from bs4 import BeautifulSoup
from playwright.sync_api import (
    sync_playwright,
    TimeoutError as PlaywrightTimeoutError
)


# ============================================================
# CONFIGURATION
# ============================================================

ROOT = Path(__file__).resolve().parent

DATA = ROOT / "data"
DATA.mkdir(exist_ok=True)

SYDNEY = ZoneInfo("Australia/Sydney")

SOURCES = {
    "outdoor": (
        "https://www.northernbeaches.nsw.gov.au/"
        "things-to-do/swimming-pools/manly-aquatic-centre/"
        "lane-availability/outdoor-50m"
    ),

    "indoor": (
        "https://www.northernbeaches.nsw.gov.au/"
        "things-to-do/swimming-pools/manly-aquatic-centre/"
        "lane-availability/indoor-25m"
    ),

    "warringah": (
        "https://www.northernbeaches.nsw.gov.au/"
        "things-to-do/swimming-pools/warringah-aquatic-centre/"
        "lane-availability"
    )
}


DAY_RE = re.compile(
    r"\b(Mon|Tue|Wed|Thu|Fri|Sat|Sun)\w*\s+"
    r"(\d{1,2}(?:/\d{1,2})?)",
    re.I
)

TIME_RE = re.compile
