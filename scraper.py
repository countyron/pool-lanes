#!/usr/bin/env python3
"""
Pool Lane Availability - Scheduled Scraper

Sources:
- Manly Outdoor 50m
- Manly Indoor 25m
- Warringah Aquatic Centre

Features:
- Automatic timetable retrieval
- Current-week date validation for all pools
- Incapsula block detection
- Outdoor retry
- Preserves previous data on failure
- Independent pool updates
- Multiple timetable selection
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

TIME_RE = re.compile(r"^\d{1,2}[.:]\d{2}$")

BLOCK_MARKERS = (
    "incapsula",
    "_incapsula_resource",
    "request unsuccessful",
    "incident id"
)


# ============================================================
# UTILITIES
# ============================================================

def clean_text(value):
    return re.sub(
        r"\s+",
        " ",
        value or ""
    ).strip()


def current_week_monday():
    today = datetime.now(SYDNEY).date()

    return today - timedelta(
        days=today.weekday()
    )


def save_json(path, payload):
    temporary = path.with_suffix(".json.tmp")

    temporary.write_text(
        json.dumps(
            payload,
            indent=2,
            ensure_ascii=False
        ) + "\n",
        encoding="utf-8"
    )

    temporary.replace(path)


# ============================================================
# TIMETABLE DATE VALIDATION
# ============================================================

def validate_timetable_dates(headers, pool):
    """
    Validate that a timetable matches the current week.

    Supports:
    - Manly: Mon 30/11
    - Warringah: MON 30

    Rejects:
    - Previous weeks
    - Future weeks
    - Incorrect weekday sequences
    - Inconsistent dates
    """

    monday = current_week_monday()

    expected_days = [
        "Mon",
        "Tue",
        "Wed",
        "Thu",
        "Fri",
        "Sat",
        "Sun"
    ]

    if len(headers) != 7:
        raise ValueError(
            f"{pool}: Expected 7 weekday columns, "
            f"received {len(headers)}"
        )

    actual_days = [
        header["day"]
        for header in headers
    ]

    if actual_days != expected_days:
        raise ValueError(
            f"{pool}: Invalid weekday sequence"
        )

    for index, header in enumerate(headers):

        expected = monday + timedelta(
            days=index
        )

        date_str = header["dateStr"]

        parts = date_str.split("/")

        try:
            day = int(parts[0])

            if len(parts) == 2:
                month = int(parts[1])

            elif len(parts) == 1:
                # Warringah may provide day only.
                month = expected.month

            else:
                raise ValueError("Invalid date format")

        except (ValueError, IndexError):
            raise ValueError(
                f"{pool}: Invalid date "
                f"'{date_str}'"
            )

        if (
            day != expected.day
            or month != expected.month
        ):
            raise ValueError(
                f"{pool}: Outdated timetable "
                f"'{header['full']}' "
                f"(expected {expected:%a %d/%m})"
            )

    return True


# ============================================================
# HTML TABLE PARSER
# ============================================================

def parse_tables(html):
    """
    Extract all candidate lane timetables.

    Returns a list because some Council pages
    contain both current-week and next-week tables.
    """

    html_lower = html.lower()

    if any(
        marker in html_lower
        for marker in BLOCK_MARKERS
    ):
        raise ValueError(
            "Imperva/Incapsula block page"
        )

    soup = BeautifulSoup(
        html,
        "html.parser"
    )

    candidates = []

    tables = soup.find_all("table")

    print(
        f"HTML tables found: {len(tables)}",
        flush=True
    )

    for table in tables:

        rows = table.find_all("tr")

        headers = []

        # Find the timetable header.
        for row in rows:

            cells = row.find_all(
                ["th", "td"],
                recursive=False
            )

            if len(cells) < 2:
                continue

            first = clean_text(
                cells[0].get_text()
            ).lower()

            if "time" not in first:
                continue

            for cell in cells[1:]:

                label = clean_text(
                    cell.get_text(" ")
                )

                match = DAY_RE.search(label)

                if match:

                    headers.append({
                        "day": match.group(1).title()[:3],
                        "dateStr": match.group(2),
                        "full": label
                    })

            break

        if len(headers) != 7:
            continue

        timetable = {}

        # Extract timetable values.
        for row in rows:

            cells = row.find_all(
                "td",
                recursive=False
            )

            if len(cells) < 2:
                continue

            clock = clean_text(
                cells[0].get_text()
            )

            clock = (
                clock
                .replace(".", ":")
                .replace(" ", "")
            )

            if not TIME_RE.fullmatch(clock):
                continue

            clock = clock.zfill(5)

            values = []

            for cell in cells[
                1:1 + len(headers)
            ]:

                value = re.sub(
                    r"\s+",
                    "",
                    cell.get_text(" ")
                )

                if value.lower() == "closed":
                    value = "C"

                values.append(value)

            if len(values) == len(headers):

                timetable[clock] = values

        if len(timetable) >= 5:

            candidates.append({
                "headers": headers,
                "data": timetable
            })

    if not candidates:
        raise ValueError(
            "No usable lane timetable found"
        )

    print(
        f"Candidate timetables: {len(candidates)}",
        flush=True
    )

    return candidates


# ============================================================
# SELECT CURRENT-WEEK TIMETABLE
# ============================================================

def select_current_table(candidates, pool):
    """
    Select the timetable matching the current week.

    Important for Warringah, which may provide
    current-week and next-week tables.
    """

    errors = []

    for candidate in candidates:

        try:

            validate_timetable_dates(
                candidate["headers"],
                pool
            )

            print(
                f"{pool}: Current-week timetable found",
                flush=True
            )

            return candidate

        except ValueError as error:

            errors.append(str(error))

    raise ValueError(
        f"{pool}: No valid current-week timetable. "
        + "; ".join(errors[:3])
    )


# ============================================================
# FETCH COUNCIL PAGE
# ============================================================

def fetch_page(page, name, url):

    print(
        f"{name}: Fetching {url}",
        flush=True
    )

    response = page.goto(
        url,
        wait_until="domcontentloaded",
        timeout=60000
    )

    if response and response.status >= 400:

        raise ValueError(
            f"HTTP {response.status}"
        )

    page.wait_for_timeout(3000)

    try:

        page.wait_for_selector(
            "table",
            timeout=8000
        )

    except PlaywrightTimeoutError:

        print(
            f"{name}: Table selector timed out",
            flush=True
        )

    html = page.content()

    print(
        f"{name}: Received "
        f"{len(html)} characters",
        flush=True
    )

    return html


# ============================================================
# MAIN SCRAPER
# ============================================================

def main():

    print(
        "========================================",
        flush=True
    )

    print(
        "POOL LANE SCRAPER STARTED",
        flush=True
    )

    print(
        "========================================",
        flush=True
    )

    now = datetime.now(
        timezone.utc
    ).isoformat()

    print(
        f"Started at: {now}",
        flush=True
    )

    status = {}

    successes = 0

    with sync_playwright() as playwright:

        browser = playwright.chromium.launch(
            headless=True
        )

        context = browser.new_context(
            locale="en-AU",
            timezone_id="Australia/Sydney"
        )

        for name, url in SOURCES.items():

            print(
                f"\nProcessing pool: {name}",
                flush=True
            )

            target = DATA / f"{name}.json"

            attempts = (
                2 if name == "outdoor"
                else 1
            )

            error = None

            for attempt in range(
                1,
                attempts + 1
            ):

                page = context.new_page()

                try:

                    html = fetch_page(
                        page,
                        name,
                        url
                    )

                    candidates = parse_tables(html)

                    parsed = select_current_table(
                        candidates,
                        name
                    )

                    payload = {
                        "source": name,
                        "sourceUrl": url,
                        "fetchedAt": now,
                        "headers": parsed["headers"],
                        "data": parsed["data"]
                    }

                    save_json(
                        target,
                        payload
                    )

                    status[name] = {
                        "ok": True,
                        "rows": len(parsed["data"]),
                        "fetchedAt": now
                    }

                    successes += 1

                    print(
                        f"{name}: SUCCESS - "
                        f"{len(parsed['data'])} rows saved",
                        flush=True
                    )

                    error = None

                    break

                except Exception as exc:

                    error = str(exc)

                    print(
                        f"{name}: Attempt "
                        f"{attempt}/{attempts} failed: "
                        f"{error}",
                        file=sys.stderr,
                        flush=True
                    )

                finally:

                    page.close()

            if error is not None:

                status[name] = {
                    "ok": False,
                    "error": error,
                    "checkedAt": now,
                    "preservedPrevious": target.exists()
                }

        browser.close()

    # Always update status.json.
    save_json(
        DATA / "status.json",
        {
            "checkedAt": now,
            "allSuccessful": (
                successes == len(SOURCES)
            ),
            "successfulSources": successes,
            "sources": status
        }
    )

    print(
        "\n========================================",
        flush=True
    )

    print(
        f"Successful sources: "
        f"{successes}/{len(SOURCES)}",
        flush=True
    )

    print(
        "POOL LANE SCRAPER FINISHED",
        flush=True
    )

    print(
        "========================================",
        flush=True
    )

    # Partial success is acceptable.
    return 0 if successes > 0 else 1


# ============================================================
# ENTRY POINT
# ============================================================

if __name__ == "__main__":
    sys.exit(main())
