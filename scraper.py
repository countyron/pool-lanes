#!/usr/bin/env python3
"""Refresh Northern Beaches pool lane tables and write stable JSON for GitHub Pages.

The scraper uses Chromium because Northern Beaches Council is protected by Imperva.
A failed source never overwrites that source's last successful JSON file.
"""

from __future__ import annotations

import json
import re
import sys
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from bs4 import BeautifulSoup
from playwright.sync_api import sync_playwright, TimeoutError as PlaywrightTimeoutError

DATA_DIR = Path(__file__).resolve().parent / "data"
DATA_DIR.mkdir(exist_ok=True)

SOURCES = {
    "outdoor": "https://www.northernbeaches.nsw.gov.au/things-to-do/swimming-pools/manly-aquatic-centre/lane-availability/outdoor-50m",
    "indoor": "https://www.northernbeaches.nsw.gov.au/things-to-do/swimming-pools/manly-aquatic-centre/lane-availability/indoor-25m",
    "warringah": "https://www.northernbeaches.nsw.gov.au/things-to-do/swimming-pools/warringah-aquatic-centre/lane-availability",
}

DAY_RE = re.compile(r"\b(Mon|Tue|Wed|Thu|Fri|Sat|Sun)\w*\s+(\d{1,2}(?:/\d{1,2})?)", re.I)
TIME_RE = re.compile(r"^\d{1,2}[.:]\d{2}$")
BLOCK_MARKERS = (
    "incapsula",
    "request unsuccessful",
    "incident id",
    "_incapsula_resource",
)


def clean_text(value: str) -> str:
    return re.sub(r"\s+", " ", value or "").strip()


def parse_table(html: str) -> dict[str, Any]:
    lower = html.lower()
    if any(marker in lower for marker in BLOCK_MARKERS):
        raise RuntimeError("Imperva/Incapsula returned a block page")

    soup = BeautifulSoup(html, "html.parser")
    best = None

    for table in soup.find_all("table"):
        rows = table.find_all("tr")
        header_cells = None

        for row in rows:
            cells = row.find_all(["th", "td"])
            if len(cells) >= 2 and "time" in clean_text(cells[0].get_text()).lower():
                header_cells = cells
                break

        if not header_cells:
            continue

        headers = []
        for cell in header_cells[1:]:
            text = clean_text(cell.get_text(" "))
            match = DAY_RE.search(text)
            if match:
                day = match.group(1).title()[:3]
                headers.append({"day": day, "dateStr": match.group(2), "full": text})

        if len(headers) < 5:
            continue

        data: dict[str, list[str]] = {}
        for row in rows:
            cells = row.find_all("td")
            if len(cells) < 2:
                continue

            raw_time = clean_text(cells[0].get_text()).replace(".", ":").replace(" ", "")
            if not TIME_RE.match(raw_time):
                continue
            if len(raw_time.split(":")[0]) == 1:
                raw_time = "0" + raw_time

            values = []
            for cell in cells[1 : 1 + len(headers)]:
                value = re.sub(r"\s+", "", cell.get_text(" ")).strip()
                if value.lower() == "closed":
                    value = "C"
                values.append(value)
            data[raw_time] = values

        candidate = {"headers": headers, "data": data}
        if len(data) >= 5 and (best is None or len(data) > len(best["data"])):
            best = candidate

    if not best:
        raise RuntimeError("No valid lane-availability table found")
    return best


def atomic_write(path: Path, payload: dict[str, Any]) -> None:
    temp = path.with_suffix(path.suffix + ".tmp")
    temp.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    temp.replace(path)


def fetch_page(page, name: str, url: str) -> str:
    response = page.goto(url, wait_until="domcontentloaded", timeout=60_000)
    if response and response.status >= 400:
        raise RuntimeError(f"HTTP {response.status}")

    # Give Drupal/Imperva and any deferred table markup time to settle.
    page.wait_for_timeout(4_000)
    try:
        page.wait_for_selector("table", timeout=20_000)
    except PlaywrightTimeoutError:
        pass

    html = page.content()
    print(f"{name}: received {len(html)} characters")
    return html


def main() -> int:
    checked_at = datetime.now(timezone.utc).isoformat()
    results: dict[str, dict[str, Any]] = {}
    failures = 0

    with sync_playwright() as p:
        browser = p.chromium.launch(
            headless=True,
            args=["--disable-blink-features=AutomationControlled"],
        )
        context = browser.new_context(
            locale="en-AU",
            timezone_id="Australia/Sydney",
            user_agent=(
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/131.0.0.0 Safari/537.36"
            ),
            viewport={"width": 1440, "height": 1200},
        )
        context.set_extra_http_headers({
            "Accept-Language": "en-AU,en;q=0.9",
            "Cache-Control": "no-cache",
        })
        page = context.new_page()

        for name, url in SOURCES.items():
            destination = DATA_DIR / f"{name}.json"
            try:
                html = fetch_page(page, name, url)
                parsed = parse_table(html)
                payload = {
                    "source": name,
                    "sourceUrl": url,
                    "fetchedAt": checked_at,
                    "headers": parsed["headers"],
                    "data": parsed["data"],
                }
                atomic_write(destination, payload)
                results[name] = {
                    "ok": True,
                    "rows": len(parsed["data"]),
                    "fetchedAt": checked_at,
                }
                print(f"{name}: wrote {len(parsed['data'])} time rows")
            except Exception as exc:
                failures += 1
                results[name] = {"ok": False, "error": str(exc), "checkedAt": checked_at}
                print(f"{name}: FAILED: {exc}", file=sys.stderr)
                # Preserve the last successful destination file.

        browser.close()

    status = {
        "checkedAt": checked_at,
        "allSuccessful": failures == 0,
        "sources": results,
    }
    atomic_write(DATA_DIR / "status.json", status)

    # Return failure only if every source failed. Partial success is still committed.
    return 1 if failures == len(SOURCES) else 0


if __name__ == "__main__":
    raise SystemExit(main())
