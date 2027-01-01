"""Owner-initiated numbered imports into the existing CB Files staging channel."""
import asyncio
import hashlib
import io
import logging
import re

from pymongo.errors import PyMongoError
from pyrogram import Client, enums, filters
from pyrogram.errors import FloodWait, Forbidden, Unauthorized

from config import Config
from helpers import msone, msone_pack
from helpers.database import Database
from helpers.cine_speed import Timer, report
from helpers.direct_mux import batch_media_key
from helpers.telegram_flood import paced_send

SOURCE = "msone_app"
DEST = "trymoviesgsllery"
ledger = Database.mergebot.msone_imports
lock = asyncio.Lock()
stop = asyncio.Event()
USAGE = "Reply to a ZIP or SRT with /msone file 509. Repair subtitles with /msone repair 728 788. Use /msone srt 491 493 for subtitles only, /msone 491 through latest, /msone 491 491 for one. Append manual for private SRT. Retry one release with /msone retry 733. Controls · /msone status, /msone stop, /msone resume"


async def deliver(dest, identity, operation, *args):
    key = f"{dest}:{identity}"
    row = await asyncio.to_thread(ledger.find_one_and_update, {"_id": key},
                                  {"$setOnInsert": {"state": "pending"}}, upsert=True)
    if row:
        if row["state"] != "sent":
            raise msone.Problem("Unconfirmed earlier send. Check CB Files before retrying.")
        return False
    try:
        result = await paced_send(dest, operation, dest, *args, media=True)
    except FloodWait:
        await asyncio.to_thread(ledger.delete_one, {"_id": key})
        raise
    await asyncio.to_thread(ledger.update_one, {"_id": key},
                            {"$set": {"state": "sent", "mid": result.id}})
    return True


async def fetch_subtitles(page, number, files):
    return await msone.download(page, number, getattr(files, "imdb_ids", ()),
                                getattr(files, "episodes", ()))


async def one(client, reader, peer, dest, number, auto):
    timing = Timer("Msone")
    page, files = await msone.collect(reader, peer, number)
    issue = getattr(files, "issue", None)
    if not files:
        if msone_pack.season_info(page)[1] is None:
            issue = issue or "No eligible movie (50 MB to 2 GB, excluding 480p)."
            return f"/{number} · {issue}\n{page}"
        issue = issue or "No eligible 720p or 1080p episode up to 2 GB."
    timing.mark("Source lookup")
    # Overlap only HTTP work. Telegram ZIP reads and sends stay sequential.
    prepared = None
    if not getattr(files, "archives", None) and not getattr(files, "srts", None):
        prepared = asyncio.create_task(fetch_subtitles(page, number, files))
    try:
        count = 0
        for uid, mid in files.items():
            count += await deliver(dest, uid, reader.forward_messages, peer, mid)
        timing.mark("Forwarding")
        summary = f"/{number} · {count} forwarded · {len(files)-count} already sent"
        if issue:
            summary += f" · {issue}"
        result = await send_subtitle(client, reader, dest, number, auto, page, summary, files,
                                     prepared=prepared)
        timing.mark("Remaining SRT work + send")
        timing.finish()
    finally:
        if prepared is not None:
            if not prepared.done():
                prepared.cancel()
            await asyncio.gather(prepared, return_exceptions=True)
    return result + "\n" + page if issue and page not in result else result


async def read_zip(account, message, page):
    doc = message.document
    if (not doc or not (doc.file_name or "").lower().endswith(".zip")
            or not 0 < (doc.file_size or 0) <= msone_pack.PACK_LIMIT or message.has_protected_content):
        raise msone.Problem("Expected an unprotected ZIP up to 12 MB")
    stream = await account.download_media(message, in_memory=True)
    if not stream:
        raise msone.Problem("Could not download ZIP")
    with stream:
        stream.seek(0)
        body = stream.read(msone_pack.PACK_LIMIT + 1)
    if not body.startswith(b"PK"):
        raise msone.Problem("Invalid ZIP")
    return await asyncio.to_thread(msone.subtitle, body, page)


async def read_srt(account, message, page):
    doc = message.document
    if (not doc or message.has_protected_content or not (doc.file_name or "").lower().endswith(".srt")
            or not 0 < (doc.file_size or 0) <= msone.LIMIT):
        raise msone.Problem("Expected an unprotected SRT up to 3 MB")
    stream = await account.download_media(message, in_memory=True)
    if not stream:
        raise msone.Problem("Could not download SRT")
    with stream:
        stream.seek(0)
        body = msone.validate_srt(stream.read(msone.LIMIT + 1))
    title, season = msone_pack.season_info(page)
    sid, ep = msone_pack.episode_key(doc.file_name, season)
    if season is None and ep is None:
        return body
    if season is None or sid != season or not ep:
        raise msone.Problem("SRT episode or season mismatch")
    return msone_pack.Pack([(f"{title}.S{season:02d}E{ep:02d}.Malayalam.srt", body)], 0)


async def source_subtitles(reader, page, files):
    archives = getattr(files, "archives", {})
    if len(archives) == 1:
        return await read_zip(reader, next(iter(archives.values())), page)
    docs = list(getattr(files, "srts", {}).values())
    if not docs or any(not d.document for d in docs) or len(docs) > msone_pack.MAX_SRT or sum(
            d.document.file_size for d in docs) > msone_pack.MAX_EXPANDED:
        raise msone.Problem("Check subtitle attachments")
    if len(docs) == 1:
        return await read_srt(reader, docs[0], page)
    if msone_pack.season_info(page)[1] is None:
        raise msone.Problem("Multiple movie subtitles")
    episodes, seen, rejected = {}, set(), 0
    for doc in docs:
        try:
            pack = await read_srt(reader, doc, page)
        except msone.Problem:
            rejected += 1
            continue
        name, body = pack.files[0]
        if name in episodes and episodes[name] != body:
            raise msone.Problem("Conflicting episode subtitles")
        if body not in seen:
            episodes[name] = body
            seen.add(body)
    if not episodes:
        raise msone.Problem("No valid episode attachments")
    return msone_pack.Pack(sorted(episodes.items()), rejected)


def index_subtitle(dest, key, name):
    match = batch_media_key(name, True)
    if match and not match.endswith(":?"):
        ledger.update_one({"_id": f"{dest}:{key}", "state": "sent"},
                          {"$set": {"subtitle_key": match, "channel_id": dest}})


async def send_subtitle(client, reader, dest, number, auto, page, summary, files, supplied=None, *, prepared=None):
    try:
        archives = getattr(files, "archives", {})
        if prepared is not None:
            data = await prepared
        elif supplied is not None:
            read = read_srt if (supplied.document.file_name or "").lower().endswith(".srt") else read_zip
            data = await read(client, supplied, page)
        elif archives or getattr(files, "srts", None):
            try:
                data = await source_subtitles(reader, page, files)
            except FloodWait:
                raise
            except Exception:
                data = await fetch_subtitles(page, number, files)
        else:
            data = await fetch_subtitles(page, number, files)
    except FloodWait:
        raise
    except Exception as exc:
        reason = str(exc) if isinstance(exc, msone.Problem) else type(exc).__name__
        logging.warning("Msone %s manual subtitle (%s)", number, reason)
        return f"{summary} · {reason}\nUpload the subtitle manually to CB Files\n{page}"
    pack = isinstance(data, msone_pack.Pack)
    slug = page.rstrip("/").split("/")[-1][:120]
    if number == 728 and slug == "310-to-yuma2007":
        slug = "310.to.Yuma.2007"
    items = data.files if pack else [(slug + ".Malayalam.srt", data)]
    sent = 0
    for name, body in items:
        file = io.BytesIO(body)
        file.name = name
        if auto:
            key = f"srt:{number}:{hashlib.sha256(body).hexdigest()}"
            sent += await deliver(dest, key, reader.send_document, file)
            await asyncio.to_thread(index_subtitle, dest, key, name)
        else:
            owner = int(Config.OWNER)
            await paced_send(owner, client.send_document, owner, file, media=True)
            sent += 1
    if pack:
        target = "uploaded" if auto else "sent privately"
        result = f"{summary} · {sent} SRT {target} · {len(items)-sent} already sent"
        known = msone.addon.known_series(page, number)
        expected = set(range(1, known[2]+1)) if known else getattr(files, "episodes", set())
        season = msone_pack.season_info(page)[1]
        found = {msone_pack.episode_key(name, season)[1] for name, _ in items}
        missing = sorted(expected - found)
        if missing:
            result += " · Missing SRT " + ", ".join(f"E{ep:02d}" for ep in missing)
        if data.rejected:
            result += f" · {data.rejected} entries skipped"
        if missing or data.rejected:
            result += f"\n{page}"
        return result
    if not auto:
        return summary + " · Forward the SRT to CB Files."
    return summary + (" · SRT uploaded" if sent else " · SRT already sent")


JOBS = Database.mergebot.msone_jobs


async def process_release(client, reader, peer, dest, number, auto, retry):
    while not stop.is_set():
        try:
            if not retry:
                return await one(client, reader, peer, dest, number, auto)
            page, files = await msone.collect(reader, peer, number, subtitles_only=True)
            return await send_subtitle(client, reader, dest, number, auto, page,
                                       f"/{number} · subtitle only", files)
        except FloodWait as wait:
            logging.warning("Msone /%s waiting %ss", number, wait.value)
            try:
                await asyncio.wait_for(stop.wait(), timeout=max(1, wait.value) + 1)
            except TimeoutError:
                continue
    return None


def resume_command(number, end, retry, replay):
    if replay:
        return f"/msone retry {number}"
    return f"/msone srt {number} {end}" if retry else "/msone resume"


def series_report(dest):
    lines = ["Confirmed SRT sends recorded by this bot"]
    for number, name in [(733, "Game of Thrones S6"), (788, "Sacred Games S1"),
                         (789, "Westworld S1"), (802, "Sherlock S3")]:
        query = {"_id": {"$regex": f"^{int(dest)}:srt:{number}:"}, "state": "sent"}
        count = ledger.count_documents(query)
        lines.append(f"/{number} {name} · {count} SRT")
    lines.append("Delivery records only. Manual uploads and deletions are not tracked.")
    return "\n".join(lines)


async def run(client, message, args):
    if args == ["series"]:
        reader = getattr(client, "history_reader", None)
        if not reader:
            raise msone.Problem("Telegram user session required.")
        channel = await reader.get_chat(DEST)
        return await message.reply_text(await asyncio.to_thread(series_report, channel.id))
    if args == ["stop"]:
        stop.set()
        return await message.reply_text("Stopping after this release." if lock.locked() else "No active import.")
    owner = int(Config.OWNER)
    replay = args[:1] == ["retry"]
    if replay:
        if len(args) != 2 or not re.fullmatch("[1-9][0-9]{0,5}", args[1]):
            return await message.reply_text("Use /msone retry RELEASE_NUMBER")
        args = [args[1], args[1]]
    repairs = []
    if args[:1] == ["repair"]:
        if not 2 <= len(args) <= 11 or not all(re.fullmatch("[1-9][0-9]{0,5}", a) for a in args[1:]):
            return await message.reply_text("Use /msone repair 728 788 for up to ten subtitle releases")
        repairs = list(dict.fromkeys(map(int, args[1:])))
        args = ["srt", str(repairs[0])]
    supplied = None
    if args[:1] in (["zip"], ["file"]):
        supplied = getattr(message, "reply_to_message", None)
        if (len(args) != 2 or not supplied or not supplied.document
                or not re.fullmatch("[1-9][0-9]{0,5}", args[1])):
            return await message.reply_text("Reply to a ZIP or SRT with /msone file RELEASE_NUMBER")
        args = ["srt", args[1]]
    retry = args[:1] == ["srt"]
    if retry:
        args = args[1:]
    resume = not retry and args == ["resume"]
    if resume or (not retry and args == ["status"]):
        job = await asyncio.to_thread(JOBS.find_one, {"_id": owner})
        if not job or job["next"] > job["end"]:
            return await message.reply_text("No unfinished Msone import.")
        start, end, auto = job["next"], job["end"], job["auto"]
        if not resume:
            state = "Running" if lock.locked() else "Paused · /msone resume"
            return await message.reply_text(f"{state} · next /{start} · end /{end}")
    else:
        auto = args[-1:] != ["manual"]
        if args[-1:] in (["auto"], ["manual"]):
            args = args[:-1]
        if len(args) not in (1, 2) or not all(re.fullmatch("[1-9][0-9]{0,5}", a) for a in args):
            return await message.reply_text(USAGE)
        start = int(args[0])
        end = int(args[1]) if len(args) == 2 else (start if retry else None)
        if end is not None and end < start:
            return await message.reply_text(USAGE)
    if lock.locked():
        return await message.reply_text("An Msone import is already running.")
    reader = getattr(client, "history_reader", None)
    if not reader:
        raise msone.Problem("Telegram user session required.")
    async with lock:
        stop.clear()
        source = await reader.get_users(SOURCE)
        channel = await reader.get_chat(DEST)
        if not source.is_bot or channel.type != enums.ChatType.CHANNEL:
            raise msone.Problem("Check @msone_app and CB Files. Nothing sent.")
        if supplied is not None:
            try:
                page, files = await msone.collect(reader, source.id, start, subtitles_only=True, supplied_zip=True)
            except msone.YearSkipped as exc:
                return await message.reply_text(f"/{start} · Skipped by year filter ({exc})")
            result = await send_subtitle(client, reader, channel.id, start, True, page,
                                         f"/{start} · attachment", files, supplied)
            return await message.reply_text(result, disable_web_page_preview=True)
        if end is None:
            await message.reply_text("Checking latest releases via /new…")
            end = await msone.latest(reader, source.id)
            if end < start:
                return await message.reply_text(f"Latest listed release /{end} is below /{start}.")
        if stop.is_set():
            return
        # Repairs must leave the regular import checkpoint intact.
        save_progress = not (retry or replay)
        if save_progress:
            await asyncio.to_thread(JOBS.update_one, {"_id": owner},
                                    {"$set": {"next": start, "end": end, "auto": auto}}, upsert=True)
        numbers = repairs or range(start, end+1)
        total = len(numbers)
        label = "Msone SRT" if retry else "Msone"
        progress = await message.reply_text(f"{label} · /{start} through /{end}") if total > 1 and not repairs else None
        pending = []
        failures = skipped = 0
        try:
            for number in numbers:
                if stop.is_set():
                    break
                failed = False
                try:
                    result = await process_release(client, reader, source.id, channel.id, number, auto, retry)
                    if result is None:
                        break
                except msone.YearSkipped as exc:
                    skipped += 1
                    result = f"/{number} · Skipped by year filter ({exc})"
                except msone.AccessRequired as exc:
                    command = f"/msone repair {number}" if repairs else resume_command(number, end, retry, replay)
                    raise msone.Problem(f"/{number} · {exc} · {command}") from exc
                except (Forbidden, Unauthorized, PyMongoError):
                    raise
                except Exception as exc:
                    # A failed release goes to review. Do not hide storage failures.
                    reason = str(exc) if isinstance(exc, msone.Problem) else type(exc).__name__
                    logging.warning("Msone /%s needs review (%s)", number, reason)
                    result = f"/{number} · {reason}"
                    failed = True
                if total == 1 or repairs:
                    await message.reply_text(result, disable_web_page_preview=True)
                elif failed or "https://" in result:
                    failures += 1
                    pending.append(result.replace("\nUpload the subtitle manually to CB Files", ""))
                    if len(pending) == 10:
                        await report_issues(message, pending)
                if save_progress:
                    await asyncio.to_thread(JOBS.update_one, {"_id": owner}, {"$set": {"next": number+1}})
                done = number - start + 1
                if progress and (done == 1 or done % 10 == 0) and done < total:
                    await progress.edit_text(f"{label} · {done}/{total} · Year skipped {skipped} · Needs review {failures}")
            else:
                if progress:
                    await progress.edit_text(f"{label} finished · {total}/{total} · Year skipped {skipped} · Needs review {failures}")
                return
        finally:
            if pending:
                await report_issues(message, pending)
        command = f"/msone repair {number}" if repairs else resume_command(number, end, retry, replay)
        await message.reply_text(f"Paused at /{number} · {command}")


async def report_issues(message, pending):
    report = f"Msone · Needs review ({len(pending)})\n\n" + "\n\n".join(pending)
    pending.clear()  # Never repeat a send with an uncertain outcome in finally.
    if len(report.encode("utf-16-le")) <= 8000:
        await message.reply_text(report, disable_web_page_preview=True, parse_mode=enums.ParseMode.DISABLED)
    else:
        document = io.BytesIO(report.encode())
        document.name = "msone-review.txt"
        await message.reply_document(document)


@Client.on_message(filters.private & filters.command(["msone", "speed"]), group=-82)
async def msone_command(client, message):
    if message.from_user and message.from_user.id == int(Config.OWNER):
        try:
            if message.command[0].split("@")[0].lower() == "speed":
                await message.reply_text(report())
            else:
                await run(client, message, message.command[1:])
        except msone.Problem as exc:
            await message.reply_text(str(exc))
        except FloodWait as exc:
            await message.reply_text(f"Paused. Retry after {exc.value}s.")
        except Exception as exc:
            logging.warning("Msone error %s", type(exc).__name__)
            await message.reply_text(f"Stopped ({type(exc).__name__}). Check source and CB Files before retrying.")
    message.stop_propagation()
