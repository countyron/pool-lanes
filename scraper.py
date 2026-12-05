#!/usr/bin/env python3
from __future__ import annotations
import json, re, sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from bs4 import BeautifulSoup
from playwright.sync_api import sync_playwright, TimeoutError as PlaywrightTimeoutError

DATA_DIR=Path(__file__).resolve().parent/'data'; DATA_DIR.mkdir(exist_ok=True)
SOURCES={
'outdoor':'https://www.northernbeaches.nsw.gov.au/things-to-do/swimming-pools/manly-aquatic-centre/lane-availability/outdoor-50m',
'indoor':'https://www.northernbeaches.nsw.gov.au/things-to-do/swimming-pools/manly-aquatic-centre/lane-availability/indoor-25m',
'warringah':'https://www.northernbeaches.nsw.gov.au/things-to-do/swimming-pools/warringah-aquatic-centre/lane-availability'}
DAY_RE=re.compile(r'\b(Mon|Tue|Wed|Thu|Fri|Sat|Sun)\w*\s+(\d{1,2}(?:/\d{1,2})?)',re.I)
TIME_RE=re.compile(r'^\d{1,2}[.:]\d{2}$')
BLOCK_MARKERS=('incapsula','request unsuccessful','incident id','_incapsula_resource')
def clean(v): return re.sub(r'\s+',' ',v or '').strip()
def parse_table(html:str)->dict[str,Any]:
    low=html.lower()
    if any(m in low for m in BLOCK_MARKERS): raise RuntimeError('Imperva/Incapsula returned a block page')
    soup=BeautifulSoup(html,'html.parser'); best=None
    for table in soup.find_all('table'):
        rows=table.find_all('tr'); header=None
        for row in rows:
            cells=row.find_all(['th','td'])
            if len(cells)>=2 and 'time' in clean(cells[0].get_text()).lower(): header=cells; break
        if not header: continue
        headers=[]
        for cell in header[1:]:
            text=clean(cell.get_text(' ')); m=DAY_RE.search(text)
            if m: headers.append({'day':m.group(1).title()[:3],'dateStr':m.group(2),'full':text})
        if len(headers)<5: continue
        data={}
        for row in rows:
            cells=row.find_all('td')
            if len(cells)<2: continue
            t=clean(cells[0].get_text()).replace('.',':').replace(' ','')
            if not TIME_RE.match(t): continue
            if len(t.split(':')[0])==1: t='0'+t
            vals=[]
            for cell in cells[1:1+len(headers)]:
                v=re.sub(r'\s+','',cell.get_text(' ')).strip()
                if v.lower()=='closed': v='C'
                vals.append(v)
            data[t]=vals
        if len(data)>=5 and (best is None or len(data)>len(best['data'])): best={'headers':headers,'data':data}
    if not best: raise RuntimeError('No valid lane-availability table found')
    return best
def write(path,payload):
    tmp=path.with_suffix(path.suffix+'.tmp'); tmp.write_text(json.dumps(payload,indent=2,ensure_ascii=False)+'\n',encoding='utf-8'); tmp.replace(path)
def fetch(page,name,url):
    r=page.goto(url,wait_until='domcontentloaded',timeout=60000)
    if r and r.status>=400: raise RuntimeError(f'HTTP {r.status}')
    page.wait_for_timeout(4000)
    try: page.wait_for_selector('table',timeout=20000)
    except PlaywrightTimeoutError: pass
    html=page.content(); print(f'{name}: received {len(html)} characters'); return html
def main():
    checked=datetime.now(timezone.utc).isoformat(); results={}; successes=0
    with sync_playwright() as p:
        browser=p.chromium.launch(headless=True,args=['--disable-blink-features=AutomationControlled'])
        ctx=browser.new_context(locale='en-AU',timezone_id='Australia/Sydney',user_agent='Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36',viewport={'width':1440,'height':1200})
        ctx.set_extra_http_headers({'Accept-Language':'en-AU,en;q=0.9','Cache-Control':'no-cache'}); page=ctx.new_page()
        for name,url in SOURCES.items():
            dest=DATA_DIR/f'{name}.json'
            try:
                parsed=parse_table(fetch(page,name,url)); payload={'source':name,'sourceUrl':url,'fetchedAt':checked,'headers':parsed['headers'],'data':parsed['data']}; write(dest,payload); successes+=1
                results[name]={'ok':True,'rows':len(parsed['data']),'fetchedAt':checked}; print(f"{name}: wrote {len(parsed['data'])} time rows")
            except Exception as e:
                results[name]={'ok':False,'error':str(e),'checkedAt':checked,'preservedPrevious':dest.exists()}; print(f'{name}: FAILED: {e}',file=sys.stderr)
        browser.close()
    write(DATA_DIR/'status.json',{'checkedAt':checked,'allSuccessful':successes==len(SOURCES),'successfulSources':successes,'sources':results})
    if successes==0: return 1
    print(f'Successful sources: {successes}/{len(SOURCES)}')
    return 0
if __name__=='__main__': raise SystemExit(main())
