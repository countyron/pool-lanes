#!/usr/bin/env python3
"""Pool Lanes scraper. Strict data publication, detailed mixed-week diagnostics."""
import json
import re
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo
from bs4 import BeautifulSoup
from playwright.sync_api import sync_playwright, TimeoutError as PlaywrightTimeoutError

ROOT = Path(__file__).resolve().parent
DATA = ROOT / "data"
DATA.mkdir(exist_ok=True)
SYDNEY = ZoneInfo("Australia/Sydney")
BASE = "https://www.northernbeaches.nsw.gov.au/things-to-do/swimming-pools/"
SOURCES = {
    "outdoor": BASE + "manly-aquatic-centre/lane-availability/outdoor-50m",
    "indoor": BASE + "manly-aquatic-centre/lane-availability/indoor-25m",
    "warringah": BASE + "warringah-aquatic-centre/lane-availability",
}
DAY_RE = re.compile(r"\b(Mon|Tue|Wed|Thu|Fri|Sat|Sun)\w*\s+(\d{1,2}(?:/\d{1,2})?)", re.I)
TIME_RE = re.compile(r"^\d{1,2}[.:]\d{2}$")
BLOCK_MARKERS = ("_incapsula_resource", "request unsuccessful", "incident id")
DAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]


def clean(value):
    return re.sub(r"\s+", " ", value or "").strip()


def monday_of_week():
    today = datetime.now(SYDNEY).date()
    return today - timedelta(days=today.weekday())


def save_json(path, payload):
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    tmp.replace(path)


def assess_dates(headers, pool):
    monday = monday_of_week()
    if len(headers) != 7 or [h["day"] for h in headers] != DAYS:
        raise ValueError(f"{pool}: Invalid weekday sequence or column count")
    checks = []
    for i, h in enumerate(headers):
        expected = monday + timedelta(days=i)
        try:
            parts = [int(x) for x in h["dateStr"].split("/")]
            if len(parts) not in (1, 2):
                raise ValueError("bad date")
            day = parts[0]
            month = parts[1] if len(parts) == 2 else expected.month
            valid = day == expected.day and month == expected.month
        except (ValueError, IndexError):
            valid = False
        checks.append({"day": DAYS[i], "published": h["full"],
                       "expected": expected.strftime("%a %d/%m"), "valid": valid})
    valid_count = sum(c["valid"] for c in checks)
    classification = "CURRENT" if valid_count == 7 else ("PARTIAL" if valid_count else "OUTDATED")
    print(f"{pool}: {classification}, verified dates {valid_count}/7", flush=True)
    for c in checks:
        if not c["valid"]:
            print(f"{pool}: date mismatch: {c['published']} (expected {c['expected']})", flush=True)
    return classification, checks


def parse_tables(html):
    soup = BeautifulSoup(html, "html.parser")
    # A legitimate page can mention Incapsula in scripts. Detect a block only
    # when there is no usable table, not just because a marker appears anywhere.
    tables = soup.find_all("table")
    print(f"HTML tables found: {len(tables)}", flush=True)
    candidates = []
    for table in tables:
        rows = table.find_all("tr")
        headers = []
        for row in rows:
            cells = row.find_all(["th", "td"], recursive=False)
            if len(cells) < 2 or "time" not in clean(cells[0].get_text()).lower():
                continue
            for cell in cells[1:]:
                label = clean(cell.get_text(" "))
                match = DAY_RE.search(label)
                if match:
                    headers.append({"day": match.group(1).title()[:3],
                                    "dateStr": match.group(2), "full": label})
            break
        if len(headers) != 7:
            continue
        data = {}
        for row in rows:
            cells = row.find_all("td", recursive=False)
            if len(cells) < 8:
                continue
            clock = clean(cells[0].get_text()).replace(".", ":").replace(" ", "")
            if not TIME_RE.fullmatch(clock):
                continue
            clock = clock.zfill(5)
            values = []
            for cell in cells[1:8]:
                value = re.sub(r"\s+", "", cell.get_text(" "))
                values.append("C" if value.lower() == "closed" else value)
            if len(values) == 7:
                data[clock] = values
        if len(data) >= 5:
            candidates.append({"headers": headers, "data": data})
    print(f"Candidate timetables: {len(candidates)}", flush=True)
    if not candidates:
        lower = html.lower()
        if any(marker in lower for marker in BLOCK_MARKERS):
            raise ValueError("Imperva/Incapsula block page")
        raise ValueError("No usable lane timetable found")
    return candidates


def fetch_page(page, name, url):
    print(f"{name}: Fetching {url}", flush=True)
    response = page.goto(url, wait_until="domcontentloaded", timeout=60000)
    if response and response.status >= 400:
        raise ValueError(f"HTTP {response.status}")
    page.wait_for_timeout(3000)
    try:
        page.wait_for_selector("table", timeout=8000)
    except PlaywrightTimeoutError:
        print(f"{name}: Table selector timed out", flush=True)
    html = page.content()
    print(f"{name}: Received {len(html)} characters", flush=True)
    return html


def main():
    now = datetime.now(timezone.utc).isoformat()
    print(f"POOL LANE SCRAPER STARTED: {now}", flush=True)
    statuses = {}
    successes = 0
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        context = browser.new_context(locale="en-AU", timezone_id="Australia/Sydney")
        for name, url in SOURCES.items():
            target = DATA / f"{name}.json"
            attempts = 2 if name == "outdoor" else 1
            error = None
            best_partial = None
            for attempt in range(1, attempts + 1):
                page = context.new_page()
                try:
                    candidates = parse_tables(fetch_page(page, name, url))
                    assessed = [(assess_dates(c["headers"], name), c) for c in candidates]
                    (kind, checks), chosen = max(assessed, key=lambda item: sum(c["valid"] for c in item[0][1]))
                    valid_days = [c["valid"] for c in checks]
                    valid_count = sum(valid_days)
                    if not valid_count:
                        error = f"{name}: OUTDATED timetable; 0/7 current-week dates"
                        best_partial = {"classification": "OUTDATED", "verifiedDays": [], "dateChecks": checks}
                        print(f"{name}: {error}; preserving previous data", flush=True)
                        break
                    safe_data = {time: [v if valid_days[i] else None for i, v in enumerate(values)]
                                 for time, values in chosen["data"].items()}
                    payload = {"source": name, "sourceUrl": url, "fetchedAt": now,
                               "headers": chosen["headers"], "data": safe_data,
                               "verification": {"status": kind.lower(), "days": valid_days,
                                                "weekStarting": monday_of_week().isoformat()}}
                    save_json(target, payload)
                    statuses[name] = {"ok": True, "classification": kind,
                                      "verifiedDays": [DAYS[i] for i, v in enumerate(valid_days) if v],
                                      "rows": len(safe_data), "fetchedAt": now, "dateChecks": checks}
                    successes += 1
                    print(f"{name}: {kind} - {valid_count}/7 days published safely", flush=True)
                    error = None
                    break
                except Exception as exc:
                    error = str(exc)
                    print(f"{name}: Attempt {attempt}/{attempts} failed: {error}", file=sys.stderr, flush=True)
                finally:
                    page.close()
            if error is not None:
                statuses[name] = {"ok": False, "error": error, "checkedAt": now,
                                  "preservedPrevious": target.exists()}
                if best_partial:
                    statuses[name].update(best_partial)
        browser.close()
    save_json(DATA / "status.json", {"checkedAt": now, "allSuccessful": successes == len(SOURCES),
                                      "successfulSources": successes, "sources": statuses})
    print(f"POOL LANE SCRAPER FINISHED: {successes}/{len(SOURCES)}", flush=True)
    return 0 if successes else 1


if __name__ == "__main__":
    sys.exit(main())
