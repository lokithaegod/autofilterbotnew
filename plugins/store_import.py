"""Owner-only import from approved source bot histories. Never click ad buttons."""
import asyncio
import json
import logging
import os
import time
from helpers import store_imdb, store_phono, store_titles, store_inventory, store_search, store_daily as daily
from helpers.store_monitor import check
from helpers.store_auto import ready_files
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
inventory_db = Database.mergebot.store_inventory
lock = asyncio.Lock()
search_lock = asyncio.Lock()
delivery_ready = asyncio.Event()
list_ready = asyncio.Event()


def interval(config):
    return config.get("gap",1) if time.time() < config.get("slow_until",0) else 1


async def defer_store(exc):
    now = time.time()
    gap = min(30,max(4,interval(await auto_config())*2))
    until = now + max(1,int(exc.value)) + 2
    await asyncio.to_thread(jobs.update_one, {"_id":"autodelivery"},
        {"$max":{"cooldown":until,"slow_until":until+1800},
         "$set":{"gap":gap,"progress":f"FloodWait {exc.value}s · next gap {gap}s","at":now}},upsert=True)


async def wake_or_timeout(event, seconds):
    try:
        await asyncio.wait_for(event.wait(),timeout=seconds)
    except asyncio.TimeoutError:
        pass
    event.clear()

commands = ["storeimdb", "storelist", "storedaily", "storesearch", "storefiles", "storeauto", "storequeue", "storenext", "storehelp", "storelatest", "storemonitor", "storeids", "storewatch", "storechannel", "storeseries", "storeplan", "storescan", "storepublish", "storepause", "storeresume",
            "storestop", "storestatus", "storeretry"]


async def history(reader, plan, allowed=None):
    if plan.get("source") == store_search.BOT.lower() and "peer" in plan:
        peer = plan["peer"]
        if allowed is not None and peer not in allowed:
            raise ValueError("Enable ProSearch in STORE_SOURCES and renew /storeauto on")
        if (await reader.get_me()).id != plan["account"]:
            raise ValueError("Session changed")
        messages = await reader.get_messages(peer, [r["mid"] for r in plan["rows"]])
        expected = {r["mid"]: r for r in plan["rows"]}
        verified = []
        for msg in messages:
            if msg and not msg.outgoing and msg.from_user and msg.from_user.id == peer:
                item = store_search.parse(plan, msg)
                if item and item == expected.get(msg.id):
                    verified.append(item)
        return verified
    found = {}
    for handle in SOURCES:
        if plan.get("source") and handle.strip().lower() != plan["source"]:
            continue
        peer = await reader.get_users(handle.strip().lstrip("@"))
        if not peer.is_bot or (allowed is not None and peer.id not in allowed):
            raise ValueError("Invalid source")
        async for msg in reader.get_chat_history(peer.id, limit=500, offset_id=plan.get("last",-1)+1):
            if msg.id < plan.get("first", 0):
                break
            if allowed is not None and (getattr(msg, "outgoing", False) or not msg.from_user or msg.from_user.id != peer.id):
                continue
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
                            {"$set": {"at":time.time(), "progress":"Preview ready", "automatic":False, "approved": False, "picks": picks, "state": "preview", "code": uuid4().hex[:8]}})
    return picks


async def destination_chat(reader):
    dest = await reader.get_chat(DEST)
    pin = os.getenv("STORE_CHANNEL_ID")
    if not pin:
        settings = await asyncio.to_thread(jobs.find_one, {"_id":"destination"})
        pin = (settings or {}).get("channel_id")
    if not pin or dest.type != enums.ChatType.CHANNEL or dest.id != int(pin):
        raise ValueError("Check STORE_CHANNEL_ID")
    return dest


async def channel_records(reader, dest, plan, rows, client):
    async def report(note):
        key = {"_id":"inventory"}
        data = {"progress":note,"at":time.time()}
        if note.startswith("Blocked"):
            previous = await asyncio.to_thread(jobs.find_one,key) or {}
            if previous.get("error") != note or time.time()-previous.get("alert",0)>3600:
                await client.send_message(int(Config.OWNER), "CineBuddy · delivery paused · "+note)
                data.update(error=note,alert=time.time())
        await asyncio.to_thread(jobs.update_one,key,{"$set":data},upsert=True)

    return await store_inventory.check(reader, inventory_db,
                                       dest.id, plan, rows, report)


async def publish(reader, job, client=None):
    dest = await destination_chat(reader)
    if (await asyncio.to_thread(jobs.find_one, {"_id":"active"}))["state"] != "running":
        return
    if not job["picks"]:
        return await set_state("done")
    plan = job["plan"]
    existing = await channel_records(reader,dest,plan,job["picks"],client)
    existing.extend(await asyncio.to_thread(lambda:list(ledger.find({"title":plan["title"],"state":"sent"}))))
    sent = skipped = 0
    for index, item in enumerate(job["picks"]):
        if (await asyncio.to_thread(jobs.find_one, {"_id": "active"}))["state"] != "running":
            return
        if store_inventory.collision(plan,item,existing):
            skipped += 1
            continue
        await progress(f"Checking {index+1}/{len(job['picks'])}")
        msg = await reader.get_messages(item["chat"], item["mid"])
        media = msg.document or msg.video
        if (not media or msg.has_protected_content or media.file_unique_id != item["uid"]
                or media.file_name != item["name"] or media.file_size != item["size"]):
            raise ValueError("Source changed. Scan again")
        if job.get("automatic"):
            config = await auto_config()
            if not config.get("enabled") or config.get("cooldown",0)>time.time():
                return
            if (dest.id != config["destination"] or item["chat"] not in config["sources"]
                    or msg.outgoing or not msg.from_user or msg.from_user.id != item["chat"]):
                raise ValueError("Source or destination changed")
            if (await asyncio.to_thread(jobs.find_one, {"_id":"active"}))["state"] != "running":
                return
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
            await defer_store(exc)
            if job.get("automatic"):
                return
            raise ValueError("Flood wait. Retry after cooldown.")
        await asyncio.to_thread(ledger.update_one, key, {"$set": {"state": "sent", "post": post.id}})
        try:
            await asyncio.to_thread(store_inventory.remember,inventory_db,dest.id,post.id,plan,item)
        except Exception:
            store_inventory._last = None
            raise
        existing.append(item)
        sent += 1
        await progress(f"Sent {sent} · skipped {skipped}")
        if index+1 < len(job["picks"]):
            await asyncio.sleep(interval(config) if job.get("automatic") else 1)
    await progress(f"Sent {sent} · skipped {len(job['picks'])-sent}")
    await set_state("done")


async def progress(text):
    await asyncio.to_thread(jobs.update_one, {"_id":"active"},
                            {"$set":{"progress":text,"at":time.time()}})


async def set_state(state):
    await asyncio.to_thread(jobs.update_one, {"_id": "active"}, {"$set": {"state": state, "at":time.time()}})



async def auto_config():
    return await asyncio.to_thread(jobs.find_one, {"_id":"autodelivery"}) or {}


async def auto_status(message, **fields):
    await asyncio.to_thread(jobs.update_one, {"_id":"autodelivery"},
                            {"$set":{"progress":message, "at":time.time(), **fields}}, upsert=True)


async def auto_command(client, m, args):
    if args == ["off"]:
        await auto_status("Disabled by owner", enabled=False)
        return await m.reply_text("Auto delivery off. An in-flight send may finish.")
    if args != ["on"]:
        return await m.reply_text(f"/storeauto on forwards matching owner plans to @{DEST}. /storeauto off stops it.")
    reader = getattr(client, "history_reader", None)
    if not reader:
        return await m.reply_text("User session unavailable")
    destination = await destination_chat(reader)
    sources = []
    for handle in SOURCES:
        peer = await reader.get_users(handle.strip().lstrip("@"))
        if not peer.is_bot:
            raise ValueError("Invalid source")
        sources.append(peer.id)
    await auto_status("Enabled", enabled=True, destination=destination.id,
                      sources=sources, account=(await reader.get_me()).id)
    await asyncio.to_thread(jobs.update_one, {"_id":"feed"}, {"$set":{"enabled":True}}, upsert=True)
    await m.reply_text(f"Auto delivery to @{DEST} enabled for prepared plans. Source access remains manual.")


async def auto_tick(client):
    if lock.locked():
        return
    async with lock:
        settings = await auto_config()
        if not settings.get("enabled") or settings.get("cooldown",0)>time.time():
            return
        reader = getattr(client, "history_reader", None)
        if not reader:
            return await auto_status("User session unavailable")
        job = await asyncio.to_thread(jobs.find_one, {"_id":"active"})
        if not job or job["state"] in ("done","stopped"):
            job = await asyncio.to_thread(activate, jobs)
        if not job:
            return await auto_status("Idle. Waiting for owner catalogue plans")
        if job["state"] != "planned" and not (job["state"] == "running" and job.get("automatic")):
            return await auto_status("Manual batch: " + job["state"])
        plan = job["plan"]
        if plan.get("series_pattern"):
            return await auto_status("Direct season range requires /storescan")
        if (await reader.get_me()).id != settings["account"]:
            return await auto_status("Account changed", enabled=False)
        dest = await destination_chat(reader)
        if dest.id != settings["destination"]:
            return await auto_status("Channel changed", enabled=False)
        if plan.get("peer") and plan["peer"] not in settings["sources"]:
            return await auto_status("Add ProSearchM11Bot to STORE_SOURCES and renew /storeauto on")
        before = await asyncio.to_thread(lambda: list(ledger.find({"title":plan["title"]})))
        checked = await channel_records(reader,dest,plan,plan["rows"],client)
        checked.extend(r for r in before if r.get("state") == "sent")
        filtered = [r for r in plan["rows"] if r.get("display") or
                    not store_inventory.collision(plan,r,checked)]
        removed = len(plan["rows"])-len(filtered)
        plan = dict(plan,rows=filtered)
        rows = await history(reader, plan, settings["sources"]) if filtered else []
        picks, note = ready_files(plan, rows, before)
        if removed:
            note += f" · skipped {removed} existing or under 100 MB apart"
        await auto_status(note)
        if picks is None:
            if plan.get("peer") and not job.get("notified"):
                absent = [r["name"] for r in plan["rows"] if r not in rows]
                await client.send_message(int(Config.OWNER),
                    (plan["title"]+" · "+note+"\n"+"\n".join(absent)+"\nCheck /storestatus or /storestop.")[:4000],
                    parse_mode=enums.ParseMode.DISABLED)
                await asyncio.to_thread(jobs.update_one, {"_id":"active","state":job["state"]},
                                        {"$set":{"notified":True}})
            if note.startswith("Waiting") and job.get("url") and not job.get("notified"):
                await show_plan_to_owner(client, job, rows, before)
                await asyncio.to_thread(jobs.update_one, {"_id":"active","state":job["state"]},
                                        {"$set":{"notified":True}})
            return
        if not (await auto_config()).get("enabled"):
            return
        # Pause/stop can arrive during the network calls. Do not overwrite it.
        claim = await asyncio.to_thread(jobs.update_one,
            {"_id":"active","state":job["state"]},
            {"$set":{"state":"running" if picks else "done","automatic":True,
                     "picks":picks,"approved":False,"progress":note,"at":time.time()}})
        if not claim.matched_count or not picks:
            return
        await publish(reader, dict(job, picks=picks, automatic=True),client)
        state = await asyncio.to_thread(jobs.find_one, {"_id":"active"})
        if state["state"] == "done":
            await auto_status(state.get("progress","Done") + f" · {removed} prefiltered")


async def show_plan_to_owner(client, job, rows, before):
    import io
    lines = [f"{row['name']} · {row['size']} bytes" for row in select(job["plan"],before)
             if not any(match(row,x["name"],x["size"]) for x in rows)]
    doc = io.BytesIO("\n".join(lines).encode())
    doc.name = "source-files.txt"
    await client.send_document(int(Config.OWNER), doc, parse_mode=enums.ParseMode.DISABLED,
        caption="Complete normal source access for the listed files. Delivery resumes when all arrive.\n"+job["url"])


async def auto_worker(client):
    while True:
        try:
            await auto_tick(client)
        except FloodWait as exc:
            await defer_store(exc)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logging.warning("Automatic delivery: %s", type(exc).__name__)
            try:
                await auto_status("Check source/session/ledger: " + type(exc).__name__)
            except Exception:
                logging.warning("Unable to save automatic delivery status")
        await wake_or_timeout(delivery_ready,10)


async def daily_note(note, **fields):
    await asyncio.to_thread(jobs.update_one, daily.STATE,
        {"$set":{"progress":note, "at":time.time(), **fields}}, upsert=True)


async def daily_command(client, m, args):
    if args == ["off"]:
        await daily_note("Stopped by owner", enabled=False)
        return await m.reply_text("Daily searches off. /storeauto off stops queued delivery.")
    if args != ["on"]:
        return await m.reply_text("/storedaily on or off. Searches Wikidata titles via ProSearch and stages automatic posts.")
    config = await auto_config()
    reader = getattr(client, "history_reader", None)
    if not reader or not config.get("enabled"):
        return await m.reply_text("Check user session, /storechannel and /storeauto on first.")
    peer = await reader.get_users(store_search.BOT)
    if (not peer.is_bot or (await reader.get_me()).id != config["account"]
            or (await destination_chat(reader)).id != config["destination"]):
        return await m.reply_text("Check source, user session and destination.")
    await asyncio.to_thread(jobs.update_one, {"_id":"autodelivery","enabled":True},
                            {"$addToSet":{"sources":peer.id}})
    await daily_note("Ready", enabled=True, peer=peer.id, account=config["account"],
                     destination=config["destination"], refresh_retry=0)
    list_ready.set()
    return await m.reply_text(f"Daily search enabled. Selected files will be queued for @{DEST}.")


async def daily_tick(client):
    state = await asyncio.to_thread(jobs.find_one, daily.STATE) or {}
    if not state.get("enabled"):
        return
    config = await auto_config()
    if config.get("cooldown",0)>time.time():
        return
    if not config.get("enabled"):
        return await daily_note("Waiting for /storeauto on")
    if (state["peer"] not in config["sources"] or config["account"] != state["account"]
            or config["destination"] != state["destination"]):
        return await daily_note("Settings changed. Verify and use /storedaily on", enabled=False)
    today = daily.datetime.now(daily.IST).date()
    if search_lock.locked() or state.get("retry",0) > time.time():
        return
    if lock.locked():
        return
    if await asyncio.to_thread(jobs.find_one, {"queued":True}):
        return await daily_note("Waiting for delivery queue")
    active = await asyncio.to_thread(jobs.find_one, {"_id":"active"})
    if active and active["state"] not in ("done","stopped"):
        return await daily_note("Waiting for active batch")
    manual = state.get("owner_list")
    phono = state.get("phono", False)
    if not manual and not phono:
        fresh = await asyncio.to_thread(jobs.find_one, {"film":True,"last":{"$exists":False}})
        incomplete = state.get("date") != today.isoformat() or state.get("run")
        if incomplete or (not fresh and state.get("archive",today.year-1) >= 1900):
            if state.get("refresh_retry",0) <= time.time():
                await daily_note("Refreshing movie lists")
                try:
                    await asyncio.to_thread(daily.refresh, jobs, today, state)
                except Exception as exc:
                    return await daily_note("List refresh failed", refresh_error=daily.error_label(exc),
                                            refresh_retry=time.time()+900)
                state = await asyncio.to_thread(jobs.find_one, daily.STATE) or {}
                if not state.get("enabled"):
                    return
            if state.get("refresh_error"):
                # Only start Malayalam while other months are outstanding.
                first = await asyncio.to_thread(jobs.find_one, {"film":True,"last":{"$exists":False}},sort=daily.ORDER)
                if not first or first["year"] != state.get("list_year") or first["priority"] != 0:
                    return
    reader = getattr(client,"history_reader",None)
    if not reader:
        return await daily_note("User session unavailable")
    async with search_lock:
        async def report(note):
            current = await asyncio.to_thread(jobs.find_one, daily.STATE)
            if (not current or not current.get("enabled") or current.get("owner_list") != manual or current.get("phono",False) != phono
                    or current["peer"] != state["peer"]
                    or not (await auto_config()).get("enabled")):
                raise InterruptedError()
            await daily_note(note)

        try:
            await report("Checking movie queue")
        except InterruptedError:
            return
        if phono:
            movie, snapshot = await asyncio.to_thread(store_phono.take,jobs,state)
            if not movie:
                return await daily_note("PhonoFilm · " + snapshot["summary"],retry=snapshot["next_scan"])
        else:
            movie = store_titles.current(state) if manual else await asyncio.to_thread(daily.take, jobs, time.time())
        if manual and not movie:
            await daily_note("Owner list completed",enabled=False)
            return await client.send_message(int(Config.OWNER),"Owner list completed. Daily search stopped.")
        async def finish(count):
            if phono:
                await asyncio.to_thread(store_phono.finish,jobs,movie)
            elif manual:
                await asyncio.to_thread(store_titles.advance,jobs,movie)
            else:
                await asyncio.to_thread(daily.finish,jobs,movie,count,time.time())
        retry = "Moving to next title." if manual or phono else "Retry in 7 days."
        if not movie:
            return await daily_note("First pass complete or waiting for a reserved search")
        mixed = bool(manual and not phono and movie["original"] == "all")
        plan = store_search.request([movie.get("kind","movie"),"zz" if mixed else movie["original"],str(movie["year"]),movie["name"]])
        if mixed or (phono and movie["original"] == "zz"):
            plan["all_audio"] = True
        if manual or phono:
            plan["query"] = movie["name"]
        async def progress_movie(note):
            await report(movie["original"] + " · " + plan["title"] + " · " + note)
        async def alert(text):
            await client.send_message(int(Config.OWNER), plan["title"] + " · " + movie["original"] +
                                      "\n" + text, parse_mode=enums.ParseMode.DISABLED)
        missing_files = []
        async def missing(label, reason):
            missing_files.append(label)
            await alert(reason + " · " + label[:180])
        try:
            await progress_movie("Searching")
            await asyncio.wait_for(store_search.search(reader,plan,progress_movie,
                                   expected=(state["peer"],state["account"]), missing=missing, gap=interval(config)), 900)
            old = await asyncio.to_thread(lambda:list(ledger.find({"title":plan["title"]})))
            if not plan["rows"] and not missing_files:
                await alert("No eligible file. "+retry)
            if plan["rows"]:
                dest = await destination_chat(reader)
                existing = await channel_records(reader,dest,plan,plan["rows"],client)
                plan["rows"] = [r for r in plan["rows"] if not store_inventory.collision(plan,r,existing)]
            plan["rows"] = select(plan,old)
            await progress_movie("Checking selection")
            if plan["rows"]:
                await asyncio.to_thread(enqueue,jobs,plan)
                delivery_ready.set()
            await finish(len(plan["rows"]))
            await progress_movie(f"{len(plan['rows'])} queued")
        except InterruptedError:
            return
        except FloodWait as exc:
            await defer_store(exc)
            await daily_note("Telegram rate limit",retry=time.time()+exc.value+2)
        except ValueError as exc:
            if str(exc).startswith(("Access prompt", "Unexpected source")):
                await daily_note("Check ProSearch chat and resume with /storedaily on", enabled=False)
                if not manual and not phono:
                    await asyncio.to_thread(jobs.update_one, {"_id":movie["_id"]}, {"$set":{"due":0}})
                await alert("Daily search paused. Check @ProSearchM11Bot for join or verification. After completing it use /storedaily on.")
            else:
                await finish(0)
                await alert("No usable result. "+retry+" "+str(exc)[:120])
                await progress_movie("No usable result. "+retry)
        except asyncio.TimeoutError:
            await finish(0)
            await alert("Search timeout. "+retry)


async def daily_worker(client):
    while True:
        delay = 10
        try:
            imdb = await asyncio.to_thread(jobs.find_one, store_imdb.STATE) or {}
            if imdb.get("enabled") and imdb.get("next",0) <= time.time():
                await store_imdb.tick(jobs, client, int(Config.OWNER), imdb)
            await daily_tick(client)
            state = await asyncio.to_thread(jobs.find_one,daily.STATE) or {}
            if state.get("enabled"):
                config = await auto_config()
                if config.get("enabled"):
                    delay = max(interval(config),max(state.get("retry",0),config.get("cooldown",0))-time.time())
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logging.warning("Daily search: %s", type(exc).__name__)
            try:
                await daily_note("Check session and database · "+type(exc).__name__, retry=time.time()+900)
            except Exception:
                logging.warning("Daily status unavailable")
        await wake_or_timeout(list_ready,delay)


async def search_command(client, m, args):
    async def report(note):
        await asyncio.to_thread(jobs.update_one, {"_id":"search"},
                                {"$set":{"progress":note,"at":time.time()}}, upsert=True)

    reader = getattr(client, "history_reader", None)
    if not reader:
        return await m.reply_text("User session unavailable")
    if search_lock.locked():
        return await m.reply_text("Search busy. See /storestatus")
    try:
        plan = store_search.request(args)
    except ValueError:
        return await m.reply_text("/storesearch movie ml 2026 Dridam · movie, series or drama")
    async with search_lock:
        await report("Searching @ProSearchM11Bot")
        await m.reply_text("Searching @ProSearchM11Bot. See /storestatus for progress.")
        try:
            await asyncio.wait_for(store_search.search(reader, plan, report, gap=interval(await auto_config())), 900)
            old = await asyncio.to_thread(lambda: list(ledger.find({"title":plan["title"]})))
            plan["rows"] = select(plan, old)
            if plan["rows"]:
                await asyncio.to_thread(enqueue, jobs, plan)
                delivery_ready.set()
                note = f"{len(plan['rows'])} queued. See /storequeue or /storenext."
            else:
                note = "No eligible new files"
        except FloodWait as exc:
            await defer_store(exc)
            note = "Telegram cooldown. Check /storestatus."
        except Exception as exc:
            note = "Search stopped · " + type(exc).__name__ + ". Check ProSearch chat before retrying."
            if isinstance(exc, ValueError) and str(exc).startswith("Access prompt"):
                note = "Join or verification requested. Check ProSearch chat, then retry."
        await report(note)
        await m.reply_text(note)


async def start_mixed(client, m, titles, year):
    reader = getattr(client, "history_reader", None)
    if not reader:
        return await m.reply_text("User session unavailable. List unchanged.")
    peer = await reader.get_users(store_search.BOT)
    if not peer.is_bot:
        return await m.reply_text("Check ProSearch. List unchanged.")
    dest = await destination_chat(reader)
    account = (await reader.get_me()).id
    async with lock:
        job = await asyncio.to_thread(jobs.find_one, {"_id":"active"})
        if ((job and job.get("state") not in ("done","stopped"))
                or await asyncio.to_thread(jobs.find_one, {"queued":True})):
            return await m.reply_text("Finish pending deliveries first. Check /storequeue. List unchanged.")
        state = await asyncio.to_thread(jobs.find_one, daily.STATE, {"position":1,"names":1,"owner_list":1}) or {}
        if state.get("owner_list") and state.get("position",0) < len(state.get("names",[])):
            return await m.reply_text("Unfinished saved list. Resume with /storelist saved or finish it before importing another part.")
        await asyncio.to_thread(store_titles.install,jobs,titles,"all",year)
        await auto_status("Mixed list",enabled=True,sources=[peer.id],account=account,destination=dest.id)
        await daily_note("Mixed list ready",enabled=True,peer=peer.id,account=account,destination=dest.id)
    list_ready.set()
    return await m.reply_text(f"{len(titles)} unique valid titles · all languages. Searching ProSearch and sending eligible files to @{DEST}. /storestatus")


async def run(client, m):
    cmd, *args = m.command
    job = await asyncio.to_thread(jobs.find_one, {"_id": "active"})
    if cmd == "storeimdb":
        if args == ["off"]:
            await asyncio.to_thread(jobs.update_one,store_imdb.STATE,{"$set":{"enabled":False}})
            return await m.reply_text("Private IMDb reports off.")
        if not args or not re.fullmatch("(19|20)[0-9]{2}",args[0]):
            return await m.reply_text("/storeimdb 2026 en ko ta te kn ml hi or /storeimdb off")
        try:
            codes = store_imdb.languages(args[1:])
        except ValueError as exc:
            return await m.reply_text(str(exc))
        await daily_note("Stopped for private IMDb reports",enabled=False,retry=0)
        await auto_status("Stopped for private IMDb reports",enabled=False)
        for key in ("feed","webfiles"):
            await asyncio.to_thread(jobs.update_one,{"_id":key},{"$set":{"enabled":False}})
        await asyncio.to_thread(jobs.update_one,store_imdb.STATE,{"$set":dict(enabled=True,
            year=int(args[0]),languages=codes,token=uuid4().hex,progress="Scheduled",next=0)},upsert=True)
        list_ready.set()
        return await m.reply_text(f"Daily private IMDb report enabled ({' '.join(codes) or 'all'}). Search, site monitoring and auto delivery off. In-flight work may finish.")
    if cmd == "storelist":
        if search_lock.locked():
            return await m.reply_text("Search in progress. /storedaily off then retry after it stops.")
        async with search_lock:
            if args in (["phono"], ["saved"]) and not m.document:
                use_site = args == ["phono"]
                if not use_site and not (await asyncio.to_thread(jobs.find_one,daily.STATE) or {}).get("owner_list"):
                    return await m.reply_text("No saved TXT list.")
                await daily_note("PhonoFilm Latest" if use_site else "Saved list",enabled=False,phono=use_site,retry=0)
                return await m.reply_text("PhonoFilm Latest selected. Unknown original audio allows all languages. Existing deliveries remain. /storedaily on to begin."
                    if use_site else "Saved list selected. /storedaily on to resume.")
            if args == ["catalogue"] and not m.document:
                await asyncio.to_thread(jobs.update_one,daily.STATE,
                    {"$unset":{"owner_list":"","names":"","position":"","list_lang":""},
                     "$set":{"enabled":False,"phono":False,"retry":0,"progress":"Catalogue selected"}})
                return await m.reply_text("Catalogue mode selected. /storedaily on to start.")
            try:
                titles,lang,year = await store_titles.upload(m)
            except ValueError as exc:
                return await m.reply_text(str(exc)[:200],parse_mode=enums.ParseMode.DISABLED)
            if lang == "all":
                return await start_mixed(client,m,titles,year)
            await asyncio.to_thread(store_titles.install,jobs,titles,lang,year)
            return await m.reply_text(f"{len(titles)} titles · {lang} {year}. Only this list will be searched. "
                "Existing deliveries stay queued. /storedaily on to begin.")
    if cmd == "storedaily":
        return await daily_command(client, m, args)
    if cmd == "storesearch":
        if (await auto_config()).get("cooldown",0)>time.time():
            return await m.reply_text("Telegram cooldown active. Check /storestatus.")
        return await search_command(client, m, args)
    if cmd == "storefiles":
        if args not in (["on"], ["off"]):
            return await m.reply_text("Use /storefiles on or off. Automatic delivery also needs /storeauto on.")
        if args == ["on"]:
            from importlib.util import find_spec
            if find_spec("playwright") is None:
                return await m.reply_text("Install Playwright and Chromium on the VPS before enabling file lists.")
            await asyncio.to_thread(jobs.update_one, {"_id":"feed"}, {"$set":{"enabled":True}}, upsert=True)
        await asyncio.to_thread(jobs.update_one, {"_id":"webfiles"},
                                {"$set":{"enabled":args==["on"],"progress":"Setting changed","at":time.time()}},upsert=True)
        return await m.reply_text("Public file listing " + args[0] + ". Source ads require manual completion. /storeauto off stops sending.")
    if cmd == "storeauto":
        return await auto_command(client,m,args)
    if cmd == "storehelp":
        return await m.reply_text(
            "/storeimdb 2026 en ko ta te kn ml hi — omit codes for all. Private daily IMDb report only. Stops search and delivery. /storeimdb off to stop reports.\n"
            "/storelist phono — Latest titles via ProSearch. /storelist saved restores TXT.\n"
            "/storelist all 2026 — reply to TXT to start all-language search and automatic delivery.\n"
            "/storelist ml 2026 — reply to TXT, caption TXT or paste names. Use [series] Name (2026) for series. /storelist catalogue restores discovery.\n"
            "/storedaily on or off — daily movie searches and delivery\n"
            "/storesearch movie ml 2026 Dridam — query ProSearch and queue matches\n"
            "/storefiles on or off — read website file lists\n"
            "/storeauto on or off — automatic delivery of prepared plans\n"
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
        imdb = await asyncio.to_thread(jobs.find_one,store_imdb.STATE) or {}
        if imdb.get("enabled"):
            status += f"\nIMDb {imdb['year']} · {imdb['progress']}"
        inventory = await asyncio.to_thread(jobs.find_one, {"_id":"inventory"}) or {}
        status += f"\nChannels · {inventory.get('progress','idle')}{age(inventory)}"
        d = await asyncio.to_thread(jobs.find_one, daily.STATE) or {}
        status += f"\nDaily {'on' if d.get('enabled') else 'off'} · {d.get('progress','idle')}{age(d)}"
        if d.get("phono"):
            data = await asyncio.to_thread(jobs.find_one,store_phono.STATE) or {}
            status += f"\nPhonoFilm · {len(data.get('pending',[]))} left · {data.get('summary','waiting for scan')}"
        elif d.get("owner_list"):
            status += f"\nOwner list · {d['list_lang']} {d['list_year']} · {d['position']}/{len(d['names'])} checked"
        else:
            status += f"\nList {d.get('list_year','—')} · {d.get('date','—')} · {d.get('count',0)} movies · {d.get('refresh_error','')}"
            if d.get("refresh_error"):
                status += f"\nList retry in {max(0,int(d.get('refresh_retry',0)-time.time()))}s + worker interval"
        search = await asyncio.to_thread(jobs.find_one, {"_id":"search"}) or {}
        status += f"\nProSearch · {search.get('progress','idle')}{age(search)}"
        web = await asyncio.to_thread(jobs.find_one, {"_id":"webfiles"}) or {}
        status += f"\nFile lists {'on' if web.get('enabled') else 'off'} · {web.get('progress','idle')}{age(web)}"
        auto = await auto_config()
        status += f"\nSearch gap · {interval(auto)}s"
        if auto.get("cooldown",0)>time.time():
            status += f"\nFloodWait · {int(auto['cooldown']-time.time())+1}s remaining"
        status += f"\nAuto {'on' if auto.get('enabled') else 'off'} · {auto.get('progress','idle')}{age(auto)}"
        count = await asyncio.to_thread(jobs.count_documents, {"queued":True})
        status += f"\nWaiting: {count} · /storequeue"
        if job:
            if job.get("url"):
                status += "\n" + job["url"]
            status += f"\nTransfer {job['state']} · {len(job['picks'])} selected · {job.get('progress','')}{age(job)}"
            if job["state"] == "preview" and job["picks"]:
                status += f"\n/storepublish {job['code']}"
            if job["state"] in ("watching","running") and not lock.locked() and not job.get("automatic"):
                status += "\nInterrupted. Use /storewatch or /storeresume."
        return await m.reply_text(status)
    if cmd == "storeresume" and job and job.get("automatic") and job["state"] == "paused":
        await set_state("planned")
        return await m.reply_text("Resumed for the next automatic check")
    if cmd in ("storepause", "storestop"):
        if not job or job["state"] not in ("running","watching","paused","failed","planned","preview"):
            return await m.reply_text("No active transfer")
        if cmd == "storepause" and job["state"] == "planned" and (await auto_config()).get("enabled"):
            await asyncio.to_thread(jobs.update_one, {"_id":"active","state":"planned"}, {"$set":{"state":"paused","automatic":True}})
            return await m.reply_text("Auto batch paused")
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
            delivery_ready.set()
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
                await publish(client.history_reader, job,client)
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
