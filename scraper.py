#!/usr/bin/env python3
"""Scheduled lane scraper. Keeps prior data on blocks or invalid dates."""
import json
import re
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo
from bs4 import BeautifulSoup
from playwright.sync_api import sync_playwright, TimeoutError as PlaywrightTimeoutError

ROOT = Path(__file__).resolve().parent
DATA = ROOT / 'data'
DATA.mkdir(exist_ok=True)
SOURCES = {
    'outdoor': 'https://www.northernbeaches.nsw.gov.au/things-to-do/swimming-pools/manly-aquatic-centre/lane-availability/outdoor-50m',
    'indoor': 'https://www.northernbeaches.nsw.gov.au/things-to-do/swimming-pools/manly-aquatic-centre/lane-availability/indoor-25m',
    'warringah': 'https://www.northernbeaches.nsw.gov.au/things-to-do/swimming-pools/warringah-aquatic-centre/lane-availability',
}
DAY_RE = re.compile(r'\b(Mon|Tue|Wed|Thu|Fri|Sat|Sun)\w*\s+(\d{1,2}(?:/\d{1,2})?)', re.I)
TIME_RE = re.compile(r'^\d{1,2}[.:]\d{2}$')
BLOCK = ('incapsula', '_incapsula_resource', 'request unsuccessful', 'incident id')
SYDNEY = ZoneInfo('Australia/Sydney')


def text(value):
    return re.sub(r'\s+', ' ', value or '').strip()


def parse_table(html):
    if any(marker in html.lower() for marker in BLOCK):
        raise ValueError('Imperva/Incapsula block page')
    soup = BeautifulSoup(html, 'html.parser')
    best = None
    for table in soup.find_all('table'):
        rows = table.find_all('tr')
        headers = []
        for row in rows:
            cells = row.find_all(['th', 'td'], recursive=False)
            if len(cells) >= 2 and 'time' in text(cells[0].get_text()).lower():
                for cell in cells[1:]:
                    label = text(cell.get_text(' '))
                    match = DAY_RE.search(label)
                    if match:
                        headers.append({'day': match.group(1).title()[:3], 'dateStr': match.group(2), 'full': label})
                break
        if len(headers) < 5:
            continue
        rows_out = {}
        for row in rows:
            cells = row.find_all('td', recursive=False)
            if len(cells) < 2:
                continue
            clock = text(cells[0].get_text()).replace('.', ':').replace(' ', '')
            if not TIME_RE.fullmatch(clock):
                continue
            clock = clock.zfill(5)
            values = []
            for cell in cells[1:1 + len(headers)]:
                value = re.sub(r'\s+', '', cell.get_text(' '))
                values.append('C' if value.lower() == 'closed' else value)
            if len(values) == len(headers):
                rows_out[clock] = values
        if len(rows_out) >= 5 and (best is None or len(rows_out) > len(best['data'])):
            best = {'headers': headers, 'data': rows_out}
    if best is None:
        raise ValueError('No usable lane timetable found')
    return best


def validate_outdoor_dates(headers):
    """Fail closed if any dated Outdoor column is inconsistent or stale.

    The source may show a mix of current and old dates; a single bad
    column makes the weekly grid unsafe to label as live.
    """
    today = datetime.now(SYDNEY).date()
    monday = today - timedelta(days=today.weekday())
    expected_days = ['Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat', 'Sun']
    if len(headers) != 7 or [h['day'] for h in headers] != expected_days:
        raise ValueError('Outdoor headers are not a complete Monday-Sunday week')
    for index, header in enumerate(headers):
        parts = header['dateStr'].split('/')
        if len(parts) != 2:
            raise ValueError('Outdoor date lacks month: ' + header['full'])
        expected = monday + timedelta(days=index)
        if (int(parts[0]), int(parts[1])) != (expected.day, expected.month):
            raise ValueError(f"Outdoor stale/inconsistent header {header['full']!r}; expected {expected:%a %d/%m}")


def save_json(path, value):
    tmp = path.with_suffix('.json.tmp')
    tmp.write_text(json.dumps(value, indent=2, ensure_ascii=False) + '\n', encoding='utf-8')
    tmp.replace(path)


def fetch(page, name, url):
    response = page.goto(url, wait_until='domcontentloaded', timeout=60000)
    if response and response.status >= 400:
        raise ValueError(f'HTTP {response.status}')
    page.wait_for_timeout(3000)
    try:
        page.wait_for_selector('table', timeout=8000)
    except PlaywrightTimeoutError:
        pass
    html = page.content()
    print(f'{name}: received {len(html)} characters', flush=True)
    return html


def main():
    now = datetime.now(timezone.utc).isoformat()
    status = {}
    successes = 0
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        context = browser.new_context(locale='en-AU', timezone_id='Australia/Sydney')
        page = context.new_page()
        for name, url in SOURCES.items():
            target = DATA / f'{name}.json'
            attempts = 2 if name == 'outdoor' else 1
            error = None
            for attempt in range(1, attempts + 1):
                try:
                    parsed = parse_table(fetch(page, name, url))
                    if name == 'outdoor':
                        validate_outdoor_dates(parsed['headers'])
                    save_json(target, {
                        'source': name, 'sourceUrl': url, 'fetchedAt': now,
                        'headers': parsed['headers'], 'data': parsed['data'],
                    })
                    status[name] = {'ok': True, 'rows': len(parsed['data']), 'fetchedAt': now}
                    successes += 1
                    print(f"{name}: wrote {len(parsed['data'])} rows", flush=True)
                    error = None
                    break
                except Exception as exc:
                    error = str(exc)
                    print(f'{name}: attempt {attempt}/{attempts} failed: {error}', file=sys.stderr, flush=True)
                    if attempt < attempts:
                        page.close()
                        page = context.new_page()
            if error is not None:
                status[name] = {'ok': False, 'error': error, 'checkedAt': now, 'preservedPrevious': target.exists()}
        browser.close()
    save_json(DATA / 'status.json', {'checkedAt': now, 'allSuccessful': successes == 3, 'successfulSources': successes, 'sources': status})
    print(f'Successful sources: {successes}/3', flush=True)
    return 0 if successes else 1


if __name__ == '__main__':
    sys.exit(main())
