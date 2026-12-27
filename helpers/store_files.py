"""Optional public listing reader. Never opens media, Telegram links or adverts."""
import asyncio
import os
import re
import time
from decimal import Decimal
from urllib.parse import urlsplit

from helpers.store_catalogue import FEEDS, revision
from helpers.store_order import canonical, enqueue, report_key
from helpers.store_selection import select

LANG = dict(english="en", korean="ko", japanese="ja", chinese="zh", spanish="es",
            french="fr", malayalam="ml", tamil="ta", hindi="hi", italian="it",
            german="de", portuguese="pt", thai="th", mandarin="zh")
VIDEO = re.compile(r".+\.(?:mkv|mp4|avi|webm|m4v|mov)$", re.I)
CATEGORY = re.compile(r"(?im)^\s*(Movie|Film|Series|TV Show)\b[^\n]{0,60}?\b((?:19|20)\d\d)\b")


def details(text):
    meta = CATEGORY.search(text)
    if not meta or re.search(r"(?im)^\s*Anime\b", text):
        raise ValueError("category")
    kind = "movie" if meta[1].lower() in ("film","movie") else "series"
    lang = re.search(r"(?i)\boriginal (?:language|audio)\s*:?\s*([a-z]+)", text)
    code = lang[1].lower() if lang else ""
    return kind, int(meta[2]), LANG.get(code, code if len(code)==2 else "")


def lookup(title, year, kind):
    token = os.getenv("STORE_TMDB_TOKEN")
    if not token:
        return ""
    import requests
    movie = kind == "movie"
    response = requests.get("https://api.themoviedb.org/3/search/" + ("movie" if movie else "tv"),
                            params={"query":title, "year" if movie else "first_air_date_year":year},
                            headers={"Authorization":"Bearer "+token},timeout=10,allow_redirects=False)
    response.raise_for_status()
    hits = [r for r in response.json()["results"]
            if title.casefold() in {str(r.get(k)).casefold() for k in
                                    ("title","original_title","name","original_name")}
            and str(r.get("release_date" if movie else "first_air_date",""))[:4]==str(year)]
    if len(hits)!=1:
        return ""
    code = hits[0].get("original_language","")
    if code=="ja" and 16 in hits[0].get("genre_ids",[]):
        raise ValueError("anime")
    return code


def read_rows(text, kind, language, quality):
    lines = [s.strip() for s in text.split("Available Downloads")[-1].split("Download subtitles")[0].splitlines()]
    starts = [i for i,s in enumerate(lines) if VIDEO.fullmatch(s)]
    rows = []
    for start, end in zip(starts, starts[1:]+[len(lines)]):
        name = lines[start]
        tags = " ".join(lines[start+1:min(end,start+18)])
        if kind=="movie" and not re.search(r"\bSUB\b",tags):
            continue
        size = re.search(r"\b(\d+(?:\.\d+)?)\s*(MB|GB)\b",tags)
        resolution = re.search(r"\b(480|720|1080|2160)p\b", tags, re.I)
        ep = re.search(r"S\d{1,3}E\d{1,4}", name, re.I)
        if not size or not resolution or int(resolution[1])!=quality or (kind!="movie" and not ep):
            continue
        codes = set(re.findall(r"\b[A-Z]{2}\b",tags.split("kbps")[0])) - {"MB","GB","TV"}
        tracks = sorted({language,"ta"} & {c.lower() for c in codes})
        if not tracks:
            continue
        rate = re.search(r"(\d+)\s*kbps",tags,re.I)
        rows.append(dict(name=name, quality=quality, audio=tracks, episode=ep[0] if ep else "",
                         size=int(Decimal(size[1])*(10**9 if size[2]=="GB" else 10**6)),
                         display=size[1]+" "+size[2],kbps=int(rate[1]) if rate else 0,
                         subtitle_filter=kind=="movie"))
    return rows


async def restrict(route):
    req = route.request
    u = urlsplit(req.url)
    if (u.scheme=="https" and u.hostname in ("phonofilm.cc","www.phonofilm.cc")
            and req.resource_type in ("document","script","stylesheet","xhr","fetch")
            and not re.search(r"\.(?:mkv|mp4|zip|srt)$",u.path,re.I)
            and (req.resource_type!="document" or u.path.startswith("/content/"))):
        return await route.continue_()
    await route.abort()


async def scrape(page, url):
    if not canonical(url):
        raise ValueError("URL")
    response = await page.goto(url, wait_until="domcontentloaded",timeout=25000)
    if not response or not response.ok or canonical(page.url)!=url:
        raise ValueError("page unavailable")
    page.set_default_timeout(6000)
    title = (await page.locator("h1").first.inner_text()).strip()
    body = page.locator("body")
    kind, year, language = details(await body.inner_text())
    language = language or await asyncio.to_thread(lookup,title,year,kind)
    if not re.fullmatch("[a-z]{2}",language) or language=="un":
        raise ValueError("unknown original language")
    await page.get_by_role("button",name="Download",exact=True).click()
    free = page.get_by_role("button",name=re.compile(r"^Download\s+Free$",re.I))
    heading = page.get_by_text("Available Downloads",exact=True)
    await heading.or_(free).first.wait_for(state="visible")
    if not await heading.is_visible():
        await free.click()
    await heading.wait_for(state="visible")
    rows = []
    for q in (720,1080,2160,480):
        option = page.get_by_text(re.compile(r"^"+str(q)+r"p\s*\(\d+\)$",re.I))
        if await option.count()!=1 or not await option.is_visible():
            continue
        await option.click()
        if kind=="movie":
            sub = page.get_by_text(re.compile(r"^Subtitle\s*\(\d+\)$",re.I))
            if await sub.count()==1 and await sub.is_visible():
                active = await sub.evaluate(r"""el => {
                    const b=el.closest('button,[role=button]') || el;
                    const rgb=getComputedStyle(b).backgroundColor.match(/\d+/g);
                    return b.getAttribute('aria-pressed')==='true' ||
                      (rgb && rgb.slice(0,3).every(n=>Number(n)>200));
                }""")
                if not active:
                    await sub.click()
        # Only SUB-tagged movie rows are accepted, even if the site's toggle changed.
        previous = []
        for _ in range(5):
            await asyncio.sleep(.5)
            current = read_rows(await body.inner_text(), kind, language,q)
            if current and previous==current:
                rows.extend(current)
                break
            previous = current
    if not rows:
        raise ValueError("no tagged files or season pack")
    if len(rows)>1000 or any(len(r["name"])>255 for r in rows):
        raise ValueError("oversized listing")
    return dict(title=f"{title[:200]} {year}".casefold(),original=language,kind=kind,rows=rows), year


def next_card(db, now):
    seen = {}
    for kind in FEEDS:
        feed = db.find_one({"_id":"feed_"+kind}) or {}
        stamps = dict(feed.get("arrivals",[]))
        for url,label in feed.get("cards",[]):
            fresh = stamps.get(url,0)
            if url not in seen or seen[url]["fresh"] < fresh:
                seen[url] = dict(url=url,label=label,fresh=fresh)
    delays = {r["url"]:r for r in db.find({"file_scan":True},{"url":1,"retry":1,"version":1})}
    for item in sorted(seen.values(),key=report_key):
        old = delays.get(item["url"],{})
        version = str((item["fresh"], revision(item["label"])))
        if old.get("version")!=version or old.get("retry",0)<=now:
            return item["url"],version
    return None


async def collect(db):
    from playwright.async_api import async_playwright
    target = await asyncio.to_thread(next_card, db, time.time())
    if not target:
        return "Waiting for new catalogue cards"
    url, version = target
    async with async_playwright() as pw:
        binary = os.getenv("STORE_CHROMIUM") or None
        browser = await pw.chromium.launch(headless=True,executable_path=binary,chromium_sandbox=True)
        try:
            page = await browser.new_page(accept_downloads=False, service_workers="block")
            await page.route("**/*",restrict)
            plan, year = await asyncio.wait_for(scrape(page,url),90)
        except Exception as exc:
            reason = str(exc) if type(exc) is ValueError else type(exc).__name__
            await record(db,url,version,reason,21600)
            return "Skipped "+url+" · "+reason[:70]
        finally:
            await browser.close()
    if not (await asyncio.to_thread(db.find_one,{"_id":"webfiles"}) or {}).get("enabled"):
        return "Disabled"
    from helpers.database import Database
    old = await asyncio.to_thread(lambda:list(Database.mergebot.store_ledger.find({"title":plan["title"]})))
    plan["rows"] = select(plan,old)
    if plan["rows"]:
        await asyncio.to_thread(enqueue,db,plan,url,year)
    result = f"{len(plan['rows'])} selected · {url}"
    await record(db,url,version,result,7*86400)
    return result


async def record(db,url,version,result,delay):
    await asyncio.to_thread(db.update_one,{"_id":"scan:"+url},
                            {"$set":dict(file_scan=True,url=url,version=version,
                                         retry=time.time()+delay,result=result)},upsert=True)


async def file_worker(db):
    while True:
        try:
            if (await asyncio.to_thread(db.find_one,{"_id":"webfiles"}) or {}).get("enabled"):
                try:
                    note = await collect(db)
                except Exception as exc:
                    note = "Browser setup or scan failed: "+type(exc).__name__
                await asyncio.to_thread(db.update_one,{"_id":"webfiles"},
                                        {"$set":{"at":time.time(),"progress":note}})
        except Exception:
            import logging
            logging.warning("Website listing database unavailable")
        await asyncio.sleep(90)
