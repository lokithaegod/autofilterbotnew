"""Persistent owner-controlled release checks. Only reports links privately."""
import asyncio
import io
import logging
import time

from helpers.store_catalogue import FEEDS, changes, latest

busy = asyncio.Lock()


async def check(db, client, owner, full=False):
    if busy.locked():
        return "A catalogue scan is already running."
    async with busy:
        report, errors, total, snapshots = [], [], 0, {}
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
            rows = cards if full or not prev else changes(dict(prev["cards"]), cards)
            report.extend(f"{kind} | {title}\n{url}\n" for url,title in rows.items())
            snapshots[kind] = list(cards.items())
        status = f"{total} listings · {len(report)} reported"
        if errors:
            status += " · unavailable " + ", ".join(errors)
        if report:
            doc = io.BytesIO("\n".join(report).encode())
            doc.name = "catalogue-links.txt"
            await client.send_document(owner, doc, caption=status)
        for kind, cards in snapshots.items():
            await asyncio.to_thread(db.replace_one, {"_id":"feed_" + kind},
                                    {"cards":cards}, upsert=True)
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
