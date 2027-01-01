"""CB Files subtitle metadata only. Backfill checkpoints never advance past failed writes."""
import asyncio
import logging
import time
from datetime import datetime, timezone
from pymongo import UpdateOne
from pyrogram.errors import FloodWait
from helpers.database import Database

log = logging.getLogger(__name__)
catalog = Database.mergebot.cb_subtitle_catalog
checkpoints = Database.mergebot.cb_subtitle_index


def save(rows):
    if rows:
        catalog.bulk_write([UpdateOne({"_id": f"{r['chat_id']}:{r['message_id']}"},
                                      {"$set": {k: v for k, v in r.items() if k != "_id"}},
                                      upsert=True) for r in rows], ordered=False)


def eligible(post):
    return post and post["subtitle"] and post["state"] != "oversized" and post["file_unique_id"]


async def scan(reader, source, parse):
    chat = await reader.get_chat(source)
    key = {"_id": chat.id}
    state = await asyncio.to_thread(checkpoints.find_one, key) or {}
    offset, latest = state.get("offset", 0), state.get("latest", 0)
    high = state.get("high", latest)
    while True:
        batch = [m async for m in reader.get_chat_history(chat.id, offset_id=offset, limit=100)]
        if batch and offset and min(m.id for m in batch) >= offset:
            raise ValueError("History did not advance")
        high = max([high] + [m.id for m in batch])
        rows = [p for m in batch if m.id > latest and m.chat and m.chat.id == chat.id
                and m.document and eligible(p := parse(m))]
        await asyncio.to_thread(save, rows)
        done = not batch or min(m.id for m in batch) <= latest
        offset = 0 if done else min(m.id for m in batch)
        await asyncio.to_thread(checkpoints.update_one, key, {"$set": {
            "offset": offset, "latest": high if done else latest, "high": high,
            "updated": datetime.now(timezone.utc)}}, upsert=True)
        if done:
            return
        await asyncio.sleep(.65)


async def refresh(client, source, parse):
    reader = getattr(client, "history_reader", None)
    if reader is None:
        client.cb_index_status = "History reader unavailable · partial index"
        return
    try:
        while True:
            try:
                await scan(reader, source, parse)
                client.cb_index_refresh = time.monotonic() + 30
                client.cb_index_status = "CB Files indexed"
                return
            except FloodWait as exc:
                client.cb_index_status = "Telegram wait · partial index"
                await asyncio.sleep(max(1, exc.value))
    except Exception:
        log.exception("Subtitle indexing paused")
        client.cb_index_status = "Index incomplete · retry Search channel"


def start(client, source, parse):
    task = getattr(client, "cb_index_task", None)
    if (not task or task.done()) and getattr(client, "cb_index_refresh", 0) <= time.monotonic():
        client.cb_index_status = "Indexing CB Files · repeat Search channel for updates"
        client.cb_index_task = asyncio.create_task(refresh(client, source, parse))


def snapshot(source, chat_id):
    rows = list(catalog.find({"source": source, "chat_id": chat_id}).sort("message_id", -1))
    return [r for r in rows if eligible(r)]
