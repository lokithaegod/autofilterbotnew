"""Owner-only import from approved source bot histories. Never click ad buttons."""
import asyncio
import json
import logging
import os
import time
from helpers.store_monitor import check
from helpers.store_order import activate, enqueue, pending
import re
from uuid import uuid4

from pyrogram import Client, filters, enums
from pyrogram.errors import FloodWait

from config import Config
from helpers.database import Database
from helpers.store_selection import select, match, VIDEO

DEST = "moviesstorebotmg"
SOURCES = os.getenv("STORE_SOURCES", "IrisFileStore122Bot").split(",")
jobs = Database.mergebot.store_jobs
ledger = Database.mergebot.store_ledger
lock = asyncio.Lock()
commands = ["storequeue", "storenext", "storehelp", "storelatest", "storemonitor", "storeids", "storewatch", "storechannel", "storeseries", "storeplan", "storescan", "storepublish", "storepause", "storeresume",
            "storestop", "storestatus", "storeretry"]


async def history(reader, plan):
    found = {}
    for handle in SOURCES:
        if plan.get("source") and handle.strip().lower() != plan["source"]:
            continue
        peer = await reader.get_users(handle.strip().lstrip("@"))
        if not peer.is_bot:
            raise ValueError("Invalid source")
        async for msg in reader.get_chat_history(peer.id, limit=500, offset_id=plan.get("last",-1)+1):
            if msg.id < plan.get("first", 0):
                break
            media = msg.document or msg.video
            if not media or msg.has_protected_content or not media.file_name:
                continue
            name = media.file_name
            if not VIDEO.fullmatch(name) or not media.file_size:
                continue
            key = media.file_unique_id
            if not key or key in found:
                continue
            if plan.get("series_pattern"):
                ep = re.search(r"S\d{1,3}E\d{1,4}", name, re.I)
                q = re.search(r"(?<!\d)(480|720|1080|2160)p", name, re.I)
                title = " ".join(re.findall(r"[^\W_]+", name.casefold()))
                if ep and q and re.fullmatch(re.escape(plan["series_pattern"]) + r"(?: (?:19|20)\d{2})?",
                                              " ".join(re.findall(r"[^\W_]+", name[:ep.start()].casefold()))):
                    found[key] = dict(name=name, size=media.file_size, uid=key,
                                      chat=peer.id, mid=msg.id, audio=plan["tracks"],
                                      episode=ep[0], quality=int(q[1]))
                continue
            for row in plan["rows"]:
                if match(row, name, media.file_size):
                    found[key] = dict(row, size=media.file_size, uid=key,
                                      chat=peer.id, mid=msg.id)
                    break
    return list(found.values())


async def scan(reader, job):
    plan = job["plan"]
    old = await asyncio.to_thread(lambda: list(ledger.find({"title": plan["title"]})))
    rows = await history(reader, plan)
    picks = select(dict(plan, rows=rows), old)
    await asyncio.to_thread(jobs.update_one, {"_id": "active"},
                            {"$set": {"at":time.time(), "progress":"Preview ready", "approved": False, "picks": picks, "state": "preview", "code": uuid4().hex[:8]}})
    return picks


async def publish(reader, job):
    dest = await reader.get_chat(DEST)
    pin = os.getenv("STORE_CHANNEL_ID")
    if not pin:
        settings = await asyncio.to_thread(jobs.find_one, {"_id":"destination"})
        pin = (settings or {}).get("channel_id")
    if not pin or dest.type != enums.ChatType.CHANNEL or dest.id != int(pin):
        raise ValueError("Check STORE_CHANNEL_ID")
    for index, item in enumerate(job["picks"]):
        if (await asyncio.to_thread(jobs.find_one, {"_id": "active"}))["state"] != "running":
            return
        await progress(f"Checking {index+1}/{len(job['picks'])}")
        msg = await reader.get_messages(item["chat"], item["mid"])
        media = msg.document or msg.video
        if (not media or msg.has_protected_content or media.file_unique_id != item["uid"]
                or media.file_name != item["name"] or media.file_size != item["size"]):
            raise ValueError("Source changed. Scan again")
        record = dict(item, title=job["plan"]["title"], state="pending")
        # A crash after Telegram accepted a send must never trigger a blind repeat.
        key = {"_id": item["uid"]}
        result = await asyncio.to_thread(ledger.update_one, key, {"$setOnInsert": record}, upsert=True)
        if result.upserted_id is None:
            if (await asyncio.to_thread(ledger.find_one, key))["state"] == "sent":
                continue
            raise ValueError("Pending delivery needs reconciliation")
        try:
            post = await reader.forward_messages(dest.id, item["chat"], item["mid"])
        except FloodWait as exc:
            await asyncio.to_thread(ledger.delete_one, key)
            await asyncio.sleep(exc.value)
            raise ValueError("Flood wait finished. Use /storeretry")
        await asyncio.to_thread(ledger.update_one, key, {"$set": {"state": "sent", "post": post.id}})
        await progress(f"Sent {index+1}/{len(job['picks'])}")
        await asyncio.sleep(1)
    await set_state("done")


async def progress(text):
    await asyncio.to_thread(jobs.update_one, {"_id":"active"},
                            {"$set":{"progress":text,"at":time.time()}})


async def set_state(state):
    await asyncio.to_thread(jobs.update_one, {"_id": "active"}, {"$set": {"state": state, "at":time.time()}})


async def run(client, m):
    cmd, *args = m.command
    job = await asyncio.to_thread(jobs.find_one, {"_id": "active"})
    if cmd == "storehelp":
        return await m.reply_text(
            "/storequeue — view queue or attach JSON to stage. Add new for priority.\n"
            "/storenext — start the next batch when idle\n"
            "/storelatest — list new releases. Add all for all current listings.\n"
            "/storemonitor on or off — hourly listing updates\n"
            "/storechannel — verify destination\n"
            "/storeplan — attach catalogue.json with this caption\n"
            "/storeids IrisFileStore122Bot — recent source IDs\n"
            "/storeseries en en IrisFileStore122Bot 101 115 Example Show\n"
            "/storewatch or /storescan — wait or preview now\n"
            "/storepublish CODE — send approved files\n"
            "/storestatus /storepause /storeresume /storeretry /storestop")
    if cmd == "storequeue" and not m.document:
        items = await asyncio.to_thread(pending, jobs)
        lines = [f"Active: {job['plan']['title'][:120]} ({job['state']})"] if job else []
        for i, item in enumerate(items,1):
            label = "NEW" if item["fresh"] else str(item["year"] or "?")
            lines.append(f"{i}. {label} · {item['plan']['original']} · {item['plan']['title'][:120]}")
        return await m.reply_text("\n".join(lines) or "Queue empty", parse_mode=enums.ParseMode.DISABLED)
    if cmd == "storelatest":
        await m.reply_text("Checking Movie, Series and Asian listings…")
        return await m.reply_text(await check(jobs, client, int(Config.OWNER), args == ["all"]))
    if cmd == "storemonitor":
        if args not in (["on"], ["off"]):
            return await m.reply_text("Use /storemonitor on or /storemonitor off")
        await asyncio.to_thread(jobs.update_one, {"_id":"feed"},
                                {"$set":{"enabled":args == ["on"]}}, upsert=True)
        return await m.reply_text("Hourly private catalogue reports " + args[0])
    if cmd == "storeids":
        reader = getattr(client, "history_reader", None)
        if not reader or len(args)!=1 or args[0].lower() not in [s.strip().lower() for s in SOURCES]:
            return await m.reply_text("Use /storeids with a configured bot username")
        peer = await reader.get_users(args[0])
        if not peer.is_bot:
            raise ValueError
        lines = []
        async for msg in reader.get_chat_history(peer.id, limit=100):
            media = msg.document or msg.video
            if media and VIDEO.fullmatch(media.file_name or "") and not msg.has_protected_content:
                lines.append(f"{msg.id} {media.file_name[:110]}")
            if len(lines) >= 15:
                break
        return await m.reply_text("\n".join(lines) or "No videos", parse_mode=enums.ParseMode.DISABLED)
    if cmd == "storechannel":
        reader = getattr(client, "history_reader", None)
        if not reader:
            return await m.reply_text("User session unavailable")
        dest = await reader.get_chat(DEST)
        if dest.type != enums.ChatType.CHANNEL:
            return await m.reply_text("Unexpected destination type")
        if args == [str(dest.id)] and not os.getenv("STORE_CHANNEL_ID"):
            await asyncio.to_thread(jobs.update_one, {"_id":"destination"},
                                    {"$setOnInsert":{"channel_id":dest.id}}, upsert=True)
        settings = await asyncio.to_thread(jobs.find_one, {"_id":"destination"})
        pinned = os.getenv("STORE_CHANNEL_ID") or (settings or {}).get("channel_id")
        if pinned:
            result = "verified" if str(pinned) == str(dest.id) else "ID mismatch. Posting disabled."
            return await m.reply_text(f"@{DEST} · {dest.id} · {result}")
        return await m.reply_text(f"Verify @{DEST} and pin once with /storechannel {dest.id}")
    if cmd == "storestatus":
        feed = await asyncio.to_thread(jobs.find_one, {"_id":"feed"}) or {}
        def age(entry):
            return f" · {max(0,int(time.time()-entry['at']))}s ago" if entry.get("at") else ""
        status = f"Catalogue {'on' if feed.get('enabled') else 'off'} · {feed.get('progress','idle')}{age(feed)}"
        count = await asyncio.to_thread(jobs.count_documents, {"queued":True})
        status += f"\nWaiting: {count} · /storequeue"
        if job:
            status += f"\nTransfer {job['state']} · {len(job['picks'])} selected · {job.get('progress','')}{age(job)}"
            if job["state"] == "preview" and job["picks"]:
                status += f"\n/storepublish {job['code']}"
            if job["state"] in ("watching","running") and not lock.locked():
                status += "\nInterrupted. Use /storewatch or /storeresume."
        return await m.reply_text(status)
    if cmd in ("storepause", "storestop"):
        if not job or job["state"] not in ("running","watching","paused","failed","planned","preview"):
            return await m.reply_text("No active transfer")
        if cmd == "storepause" and job["state"] in ("planned","preview"):
            return await m.reply_text("Already waiting for owner input")
        await set_state("paused" if cmd == "storepause" else "stopped")
        return await m.reply_text("Stopped after current operation")
    if lock.locked():
        return await m.reply_text("Store busy")
    async with lock:
        job = await asyncio.to_thread(jobs.find_one, {"_id": "active"})
        if cmd == "storeseries":
            if job and job["state"] not in ("done","stopped"):
                return await m.reply_text("Finish or /storestop the active batch first")
            # Limit direct packs to the owner-specified source message range.
            original, track, source, first, last, *title = args
            if (track not in (original, "ta") or not title or int(first) < 1
                    or not 0 <= int(last) - int(first) < 500):
                raise ValueError
            pattern = " ".join(re.findall(r"[^\W_]+", " ".join(title).casefold()))
            if not pattern:
                raise ValueError
            plan = dict(kind="series", title=pattern, original=original, tracks=[track],
                        series_pattern=pattern, source=source.lstrip("@").lower(),
                        first=int(first), last=int(last), rows=[])
            job = dict(_id="active", plan=plan, picks=[], state="planned")
            await asyncio.to_thread(jobs.replace_one, {"_id":"active"}, job, upsert=True)
            return await m.reply_text("Series range ready. Use /storescan")
        if cmd in ("storeplan","storequeue"):
            if not m.document or m.document.file_size > 500000:
                return await m.reply_text("Send the catalogue JSON with caption /storeplan")
            data = await m.download(in_memory=True)
            plan = json.loads(data.getvalue())
            url, year = plan.get("url",""), plan.get("year")
            plan = {k: plan[k] for k in ("title","original","kind","rows")}
            if not isinstance(plan["title"], str) or not plan["title"].strip() or len(plan["rows"]) > 1000:
                raise ValueError
            plan["title"] = plan["title"].strip().casefold()[:240]
            fields = ("name","size","display","episode","audio","quality","kbps","subtitle_filter")
            plan["rows"] = [{k: r[k] for k in fields if k in r} for r in plan["rows"]]
            old = await asyncio.to_thread(lambda: list(ledger.find({"title":plan["title"]})))
            picks = select(plan, old)
            if not picks:
                return await m.reply_text("No eligible rows")
            plan["rows"] = picks
            await asyncio.to_thread(enqueue, jobs, plan, url, year, args == ["new"])
            if cmd == "storequeue" or (job and job["state"] not in ("done","stopped")):
                return await m.reply_text("Queued. /storequeue shows the order. /storenext starts when idle.")
        if cmd in ("storeplan","storenext"):
            job = await asyncio.to_thread(activate, jobs)
            if not job:
                return await m.reply_text("No waiting plans or batch already active. Check /storequeue")
            picks = job["picks"]
            header = f"{job['plan']['title'][:120]} · Complete normal access, then /storescan"
        elif not job:
            return await m.reply_text("Upload a catalogue with /storeplan first")
        elif not getattr(client, "history_reader", None):
            return await m.reply_text("User session unavailable")
        elif cmd == "storewatch":
            if job["state"] not in ("planned","watching","paused") or job.get("approved") or job["plan"].get("series_pattern"):
                return await m.reply_text("Start a new catalogue plan first")
            await set_state("watching")
            await m.reply_text("Checking for the planned files every 60s for up to 30 minutes.")
            for attempt in range(30):
                if attempt:
                    await asyncio.sleep(60)
                active = await asyncio.to_thread(jobs.find_one, {"_id": "active"})
                if active["state"] != "watching":
                    return
                rows = await history(client.history_reader, job["plan"])
                await progress(f"Scan {attempt+1}/30 · {len(rows)} matches")
                if all(any(match(r, x["name"], x["size"]) for x in rows)
                       for r in job["plan"]["rows"]):
                    break
            if (await asyncio.to_thread(jobs.find_one, {"_id": "active"}))["state"] != "watching":
                return
            picks = await scan(client.history_reader, job)
            job = await asyncio.to_thread(jobs.find_one, {"_id":"active"})
            header = f'/storepublish {job["code"]} → @{DEST}' if picks else "No matching files received"
        elif cmd == "storescan":
            picks = await scan(client.history_reader, job)
            job = await asyncio.to_thread(jobs.find_one, {"_id":"active"})
            header = f'/storepublish {job["code"]} → @{DEST}' if picks else "No matching files received"
        else:
            if cmd == "storepublish":
                if job["state"] != "preview" or args != [job["code"]] or not job["picks"]:
                    return await m.reply_text("Use /storescan for a fresh preview")
            elif job["state"] not in ("paused","failed","running") or not job.get("approved"):
                return await m.reply_text("Use /storescan first")
            await asyncio.to_thread(jobs.update_one, {"_id":"active"},
                                    {"$set":{"state":"running","approved":True}})
            try:
                await publish(client.history_reader, job)
            except Exception:
                await set_state("failed")
                raise
            final = await asyncio.to_thread(jobs.find_one, {"_id":"active"})
            if final and final["state"] == "done":
                following = await asyncio.to_thread(activate, jobs)
                if following:
                    await m.reply_text("Batch complete. Next priority plan is ready.")
                    return await show_plan(m, following["picks"],
                                           f"{following['plan']['title'][:120]} · Complete normal access, then /storescan")
            return await m.reply_text("Check /storestatus")
        await show_plan(m, picks, header)


async def show_plan(m, picks, header):
    import io
    report = io.BytesIO("\n".join(f'{r["name"]}  {r["size"]} bytes' for r in picks).encode() or b"Empty")
    report.name = "selection.txt"
    await m.reply_document(report, caption=f"{len(picks)} files. {header}", parse_mode=enums.ParseMode.DISABLED)


@Client.on_message(filters.private & filters.command(commands), group=-81)
async def store_command(client, message):
    if message.from_user and message.from_user.id == int(Config.OWNER):
        try:
            await run(client, message)
        except Exception as exc:
            logging.warning("Store operation failed: %s", type(exc).__name__)
            await message.reply_text(f"Store error ({type(exc).__name__}). Check plan, session, channel and pending records.")
    message.stop_propagation()
