"""Incremental read-only channel inventory. Never download media or join chats."""
import asyncio
import re
import unicodedata
import time

from helpers.store_selection import GAP, VIDEO

REFERENCES = (-1001639304104, -1001334003213)
EP = re.compile(r"\bs(\d{1,3})\s*e(\d{1,4})\b")
YEAR = re.compile(r"\b(?:19|20)\d{2}\b")
TECH = re.compile(r"\b(?:480p|720p|1080p|2160p|4k|bluray|webdl|web|webrip|hdrip|x26[45]|hevc|10bit|8bit|mkv|mp4)\b")
LOCK = asyncio.Lock()


def normalize(value):
    text = unicodedata.normalize("NFKC",value).casefold()
    text = re.sub(r"^(@[\w]+|https?://t\.me/\w+|ffh\b)[\s._|:-]*","",text.strip())
    return " ".join("".join(c if c.isalnum() or unicodedata.category(c).startswith("M")
                            else " " for c in text).split())


def identity(value):
    text = normalize(value)
    ep = EP.search(text)
    episode = f"S{int(ep[1]):02}E{int(ep[2]):02}" if ep else ""
    prefix = TECH.split(text[:ep.start()] if ep else text,1)[0].strip()
    year = next((m for m in YEAR.finditer(prefix) if m.start()>0),None)
    return (prefix[:year.start()].strip(),year[0],episode) if year else (prefix,"",episode)


def entry(chat, msg):
    media = msg.video or msg.document
    if not media or not media.file_size:
        return
    name = media.file_name or ""
    if not msg.video and not VIDEO.fullmatch(name) and not (media.mime_type or "").startswith("video/"):
        return
    caption = (msg.caption or "").strip().split("\n",1)[0]
    title,year,ep = identity(name)
    alt,other,episode = identity(caption)
    if not title or (not year and other and (alt == title or not ep)):
        title,year = alt,other
    return dict(_id=f"{chat}:{msg.id}",chat=chat,title=title[:300],year=year,
                episode=ep or episode,uid=media.file_unique_id,size=media.file_size)


def collision(plan, item, existing):
    title,year,_ = identity(plan["title"])
    episode = identity(item.get("episode",""))[2]
    for row in existing:
        if item.get("uid") and item["uid"] == row.get("uid"):
            return True
        if "year" in row:
            if not title or row["title"] != title or (year and row["year"] and row["year"] != year):
                continue
        if identity(row.get("episode",""))[2] != episode:
            continue
        if abs(item["size"] - row["size"]) < GAP:
            return True
    return False


def save(db, records):
    from pymongo import ReplaceOne
    if records:
        db.bulk_write([ReplaceOne({"_id":r["_id"]},r,upsert=True) for r in records],ordered=False)


async def sync(reader, db, chat, status):
    key = {"_id":f"cursor:{chat}"}
    state = await asyncio.to_thread(db.find_one,key) or {}
    high = state.get("high",0)
    offset = state.get("offset",0)
    newest = state.get("newest", high)
    records = []
    count = state.get("count",0)
    async for msg in reader.get_chat_history(chat, offset_id=offset):
        if msg.id <= high:
            break
        newest = max(newest,msg.id)
        data = entry(chat,msg)
        if data:
            records.append(data)
        count += 1
        if count % 500 == 0:
            await asyncio.to_thread(save,db,records)
            records = []
            await asyncio.to_thread(db.update_one,key,{"$set":dict(offset=msg.id,newest=newest,count=count)},upsert=True)
            await status(f"{chat} · {count} messages checked")
    await asyncio.to_thread(save,db,records)
    await asyncio.to_thread(db.replace_one,key,dict(key,high=newest),upsert=True)
    if offset:
        # Posts may have arrived while a previous scan was interrupted.
        await sync(reader,db,chat,status)


def lookup(db, chats, plan, rows):
    title = identity(plan["title"])[0]
    ids = [r["uid"] for r in rows if r.get("uid")]
    return list(db.find({"chat":{"$in":chats},"$or":[{"title":title},{"uid":{"$in":ids}}]}))


def remember(db, dest, post, plan, item):
    title,year,_ = identity(plan["title"])
    key = {"_id":f"{dest}:{post}"}
    db.update_one(key,{"$set":dict(chat=dest,title=title,year=year,episode=item.get("episode",""),
                                   uid=item["uid"],size=item["size"])},upsert=True)


# Store only the timestamp of a completed three-channel scan in memory.
# All duplicate decisions use MongoDB records, including our own recent sends.
_last = None
REFRESH_SECONDS = 30


async def check(reader, db, dest, plan, rows, status):
    global _last
    chats = list(dict.fromkeys((dest,*REFERENCES)))
    async with LOCK:
        same = _last and _last[0] is reader and _last[1] is db and _last[2] == chats
        if same and time.monotonic()-_last[3] < REFRESH_SECONDS:
            return await asyncio.to_thread(lookup,db,chats,plan,rows)
        _last = None
        if not same:
            await asyncio.to_thread(db.create_index,[("chat",1),("title",1)])
            await asyncio.to_thread(db.create_index,[("chat",1),("uid",1)])
        for chat in chats:
            await status(f"Checking {chat}")
            try:
                try:
                    peer = await reader.get_chat(chat)
                except Exception as exc:
                    if type(exc).__name__ != "PeerIdInvalid":
                        raise
                    # A fresh Pyrogram session may not have cached private peer IDs.
                    async for dialog in reader.get_dialogs():
                        if dialog.chat.id == chat:
                            break
                    peer = await reader.get_chat(chat)
                if peer.id != chat:
                    raise ValueError("Unexpected chat")
                await sync(reader,db,chat,status)
            except Exception as exc:
                await status(f"Blocked · {chat} · {type(exc).__name__}")
                raise
        _last = (reader,db,chats,time.monotonic())
        found = await asyncio.to_thread(lookup,db,chats,plan,rows)
        await status(f"{len(chats)} channels checked · {len(found)} possible matches")
        return found
