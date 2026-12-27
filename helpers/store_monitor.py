"""Persistent owner-controlled release checks. Only reports links privately."""
import asyncio
import io
import logging
import time

from helpers.store_order import report_key
from helpers.store_catalogue import FEEDS, changes, latest

busy = asyncio.Lock()


async def check(db, client, owner, full=False):
    if busy.locked():
        return "A catalogue scan is already running."
    async with busy:
        report, errors, total, snapshots = [], [], 0, {}
        batch = int(time.time())
        for kind in FEEDS:
            await asyncio.to_thread(db.update_one, {"_id":"feed"},
                                    {"$set":{"progress":kind,"at":time.time()}}, upsert=True)
            try:
                cards = await asyncio.to_thread(latest, kind)
            except Exception as exc:
                errors.append(f"{kind} ({type(exc).__name__})")
                continue
            total += len(cards)
            prev = await asyncio.to_thread(db.find_one, {"_id":"feed_" + kind})
            delta = changes(dict(prev["cards"]), cards) if prev else {}
            rows = cards if full or not prev else delta
            arrivals = dict((prev or {}).get("arrivals", []))
            arrivals = {url:arrivals[url] for url in cards if url in arrivals}
            for url in delta:
                arrivals[url] = batch
            report.extend(dict(kind=kind, label=title, url=url, fresh=arrivals.get(url,0))
                          for url,title in rows.items())
            snapshots[kind] = {"cards":list(cards.items()), "arrivals":list(arrivals.items())}
        report.sort(key=report_key)
        status = f"{total} listings · {len(report)} reported"
        if errors:
            status += " · unavailable " + ", ".join(errors)
        if report:
            lines = [f"{r['kind']} | {r['label']}\n{r['url']}\n" for r in report]
            doc = io.BytesIO("\n".join(lines).encode())
            doc.name = "catalogue-links.txt"
            await client.send_document(owner, doc, caption=status)
        for kind, cards in snapshots.items():
            await asyncio.to_thread(db.replace_one, {"_id":"feed_" + kind},
                                    cards, upsert=True)
            recent = [url for url, stamp in cards["arrivals"] if stamp == batch]
            if recent:
                await asyncio.to_thread(db.update_many, {"queued":True, "url":{"$in":recent}},
                                        {"$max":{"fresh":batch}})
        await asyncio.to_thread(db.update_one, {"_id":"feed"},
                                {"$set":{"progress":status,"at":time.time(),"last":time.time()}})
        return status


async def monitor(db, client, owner):
    while True:
        try:
            state = await asyncio.to_thread(db.find_one, {"_id":"feed"})
            if state and state.get("enabled") and time.time()-state.get("last",0) >= 3600:
                await check(db, client, owner)
        except Exception as exc:
            logging.warning("Catalogue monitor failed: %s", type(exc).__name__)
            await asyncio.sleep(540)
        await asyncio.sleep(60)
