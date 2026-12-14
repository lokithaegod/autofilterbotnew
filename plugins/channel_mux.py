import asyncio
import logging
import re
import shutil
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

from PIL import Image
from pymongo import ReturnDocument
from pyrogram import Client, enums, filters
from pyrogram.errors import FloodWait, RPCError

from __init__ import SUBTITLE_EXTENSIONS, SUBTITLE_VIDEO_EXTENSIONS
from config import Config
from helpers.database import Database, getUserMergeSettings
from helpers.display_progress import stage_progress
from helpers.ffmpeg_helper import MergeSubNew
from helpers.mux_caption import mux_caption
from helpers.output_name import MEDIA_SUFFIXES, RELEASE_DETAILS, suggested_name


SOURCE = "trymoviesgsllery"
DESTINATION_CHANNEL_ID = -1001639304104
DESTINATION_LINK = f"https://t.me/c/{str(DESTINATION_CHANNEL_ID)[4:]}"
MAX_FILE_BYTES = 2_000_000_000
logger = logging.getLogger(__name__)
settings = Database.mergebot.channel_mux_settings
posts = Database.mergebot.channel_mux_posts
LEASE = timedelta(minutes=2)
EPISODE = re.compile(r"(?i)(?<![a-z0-9])s(\d{1,3})[ ._-]*e(\d{1,4})(?!\d)")
YEAR = re.compile(r"(?<!\w)(?:19|20)\d{2}(?!\w)")


def media_key(name, subtitle=False):
    stem = Path(name).stem if subtitle else MEDIA_SUFFIXES.sub("", name)
    stem = re.sub(r"(?i)^@cine_budd_y[. _-]*", "", stem)
    stem = re.sub(r"^(?:\[[^\]]+\][. _-]*)+", "", stem)
    episodes = list(EPISODE.finditer(stem))
    if episodes:
        if len(episodes) != 1:
            return None
        episode = episodes[0]
        if re.match(r"(?i)[ ._-]*e\d|[ ._]*-\d{1,4}(?![a-z0-9])", stem[episode.end():]):
            return None
        title = stem[:episode.start()]
        title = re.sub(r"[. _(-]+(?:19|20)\d{2}[) ._-]*$", "", title)
        identifier = f"s{int(episode[1])}e{int(episode[2])}"
    else:
        tags = RELEASE_DETAILS.search(stem)
        title_part = stem[:tags.start()] if tags else stem
        years = list(YEAR.finditer(title_part.replace("_", ".")))
        if not years:
            return None
        year = years[-1]
        title = title_part[:year.start()]
        identifier = year[0]
    title = re.sub(r"[^\w]+|_", " ", title.casefold()).strip()
    return f"{title}:{identifier}" if title else None


@Client.on_message(filters.channel & (filters.document | filters.video))
async def record_channel_media(client, message):
    if (message.chat.username or "").casefold() != SOURCE:
        return
    media = message.video or message.document
    name = media.file_name or ""
    extension = Path(name).suffix.lower().lstrip(".")
    subtitle = extension in SUBTITLE_EXTENSIONS
    if not subtitle and extension not in SUBTITLE_VIDEO_EXTENSIONS:
        return
    previous_key = f"{message.chat.id}:{message.id}"
    if await asyncio.to_thread(posts.find_one, {"_id": previous_key}, {"_id": 1}):
        return
    identity = media.file_unique_id
    post_id = f"{message.chat.id}:file:{identity}" if identity else previous_key
    size = media.file_size or 0
    oversized = size > MAX_FILE_BYTES
    inserted = await asyncio.to_thread(
        posts.update_one,
        {"_id": post_id},
        {"$setOnInsert": {
            "source": SOURCE, "chat_id": message.chat.id, "message_id": message.id,
            "name": name, "subtitle": subtitle, "key": media_key(name, subtitle),
            "state": "oversized" if oversized else "pending", "attempts": 0,
        }},
        upsert=True,
    )
    if oversized and inserted.upserted_id is not None:
        if await asyncio.to_thread(settings.find_one, {"_id": SOURCE, "enabled": True}):
            await client.send_message(
                int(Config.OWNER), f"Skipped channel file over the 2 GB limit.\n{name}",
                parse_mode=enums.ParseMode.DISABLED,
            )


@Client.on_message(filters.private & filters.command("channelmux"))
async def channel_mux_command(client, message):
    if message.from_user.id != int(Config.OWNER):
        return
    args = message.command[1:]
    if args in (["on"], ["off"]):
        enabled = args[0] == "on"
        await asyncio.to_thread(settings.update_one, {"_id": SOURCE}, {"$set": {"enabled": enabled}}, upsert=True)
        if enabled:
            await asyncio.to_thread(
                posts.update_many, {"source": SOURCE, "state": "failed"},
                {"$set": {"state": "pending", "attempts": 0}, "$unset": {"retry_at": ""}},
            )
        reply = (
            f"Channel mux is on for @{SOURCE}. Finished MKVs will be posted to channel {DESTINATION_CHANNEL_ID}."
            if enabled else "Channel mux is off. New posts are still recorded. The current job can finish."
        )
        await message.reply_text(reply)
        return
    if len(args) == 2 and args[0] == "retry" and args[1].isascii() and args[1].isdigit():
        result = await asyncio.to_thread(
            posts.update_one,
            {"source": SOURCE, "message_id": int(args[1]),
             "$or": [{"state": "failed"}, {"state": "sending", "lease_until": {"$lte": datetime.now(UTC)}}]},
            {"$set": {"state": "pending", "attempts": 0}, "$unset": {"retry_at": ""}},
        )
        await message.reply_text("Video queued again." if result.modified_count else "No failed or interrupted job with that post ID.")
        return
    if args:
        await message.reply_text("Use /channelmux on, /channelmux off, or /channelmux.")
        return
    state, counts, review = await asyncio.to_thread(channel_status)
    await message.reply_text(
        f"Channel mux is {'on' if state else 'off'} for @{SOURCE}.\n"
        f"Waiting or processing: {counts[0]}\nDelivered: {counts[1]}\n"
        f"Unmatched filenames: {counts[2]}\nNeed review: {counts[3]}\n\n"
        "Use /channelmux on to resume or /channelmux off to pause."
        + (f"\n\nReview post IDs: {', '.join(review)}. If a file never arrived in the destination channel, use /channelmux retry POST_ID." if review else "")
    )


def channel_status():
    active = settings.find_one({"_id": SOURCE}) or {}
    videos = {"source": SOURCE, "subtitle": False}
    now = datetime.now(UTC)
    review = {**videos, "$or": [
        {"state": "failed"},
        {"state": "sending", "lease_until": {"$lte": now}},
    ]}
    counts = [
        posts.count_documents({**videos, "key": {"$ne": None}, "state": {"$in": ["pending", "processing"]}}),
        posts.count_documents({**videos, "state": "done"}),
        posts.count_documents({**videos, "key": None, "state": "pending"}),
        posts.count_documents(review),
        posts.count_documents({"source": SOURCE, "state": "oversized"}),
    ]
    return active.get("enabled", False), counts, [
        str(post["message_id"]) for post in posts.find(review, {"message_id": 1}).limit(12)
    ]


def claim_job():
    now = datetime.now(UTC)
    if not settings.find_one({
        "_id": SOURCE, "enabled": True, "cooldown_until": {"$not": {"$gt": now}},
    }):
        return None
    eligible = {"$or": [
        {"state": "pending", "retry_at": {"$not": {"$gt": now}}},
        {"state": "processing", "lease_until": {"$lte": now}},
    ]}
    query = {"source": SOURCE, "subtitle": False, "key": {"$ne": None}, **eligible}
    for video in posts.find(query).sort("message_id", 1):
        matches = list(posts.find({
            "chat_id": video["chat_id"], "subtitle": True, "key": video["key"],
            "state": {"$ne": "oversized"},
        }).limit(2))
        if len(matches) != 1:
            continue
        token = uuid4().hex
        claimed = posts.find_one_and_update(
            {"_id": video["_id"], **eligible},
            {"$set": {"state": "processing", "token": token, "lease_until": now + LEASE}},
            return_document=ReturnDocument.AFTER,
        )
        if claimed:
            return claimed, matches[0]
    return None


async def renew_lease(job):
    while True:
        await asyncio.sleep(25)
        await asyncio.to_thread(
            posts.update_one, {"_id": job["_id"], "token": job["token"], "state": {"$in": ["processing", "sending"]}},
            {"$set": {"lease_until": datetime.now(UTC) + LEASE}},
        )


class FileTooLarge(ValueError):
    pass


async def download_post(client, post, folder, role, status):
    path = folder / (f"{role}-{post['message_id']}" + Path(post["name"]).suffix.lower())
    marker = folder / f"{role}-{post['message_id']}.ready"
    if path.is_file() and marker.is_file():
        if path.stat().st_size > MAX_FILE_BYTES:
            raise FileTooLarge(f"The cached {role} exceeds 2 GB.")
        return str(path)
    # Resolve the public username so a cold session can fetch the channel.
    message = await client.get_messages(SOURCE, post["message_id"])
    if message.empty:
        raise ValueError("The source post is unavailable.")
    if message.chat is None or message.chat.id != post["chat_id"]:
        raise ValueError("The source channel does not match the queued post.")
    media = message.video or message.document
    if media is None:
        raise ValueError("The source post no longer contains a video or document.")
    if (media.file_size or 0) > MAX_FILE_BYTES:
        raise FileTooLarge(f"The source {role} exceeds 2 GB.")
    partial = path.with_name(path.name + ".partial")
    result = await client.download_media(
        message, file_name=str(partial),
        progress=stage_progress(status, f"Downloading {role}…", unit="bytes", transfer_details=True, edit_interval=15),
    )
    if not result:
        raise ValueError("The source download failed.")
    if Path(result).stat().st_size > MAX_FILE_BYTES:
        raise FileTooLarge(f"The downloaded {role} exceeds 2 GB.")
    Path(result).replace(path)
    marker.touch()
    return str(path)


async def channel_thumbnail(client, folder):
    owner_settings = await asyncio.to_thread(getUserMergeSettings, int(Config.OWNER))
    file_id = (owner_settings or {}).get("thumbnail")
    if not file_id:
        return None
    try:
        source = await client.download_media(str(file_id), file_name=str(folder / "thumbnail-original.jpg"))
        if not source:
            return None
        thumbnail = folder / "thumbnail.jpg"
        with Image.open(source) as image:
            image.thumbnail((320, 320))
            image.convert("RGB").save(thumbnail, "JPEG", quality=85, optimize=True)
        return str(thumbnail) if thumbnail.stat().st_size < 200_000 else None
    except FloodWait:
        raise
    except (OSError, ValueError, RPCError):
        logger.warning("Could not prepare the owner's channel mux thumbnail.")
        return None


async def save_cooldown(error):
    until = datetime.now(UTC) + timedelta(seconds=max(1, error.value))
    await asyncio.to_thread(
        settings.update_one, {"_id": SOURCE}, {"$max": {"cooldown_until": until}},
    )
    logger.warning("Telegram rate limited channel mux until %s.", until.isoformat())
    return until


async def process_job(client, video, subtitle):
    key = {"_id": video["_id"], "token": video["token"]}
    folder = Path("downloads/channel-mux") / f"{video['chat_id']}_{video['message_id']}"
    lease = asyncio.create_task(renew_lease(video))
    sending = False
    status = None
    try:
        heading = f"Channel mux · Post {video['message_id']}\n{video['name']}"
        message = await client.send_message(
            int(Config.OWNER), f"{heading}\n\nPreparing download…",
            parse_mode=enums.ParseMode.DISABLED,
        )

        status_cooldown = None

        async def edit_status(text, **_kwargs):
            nonlocal status_cooldown
            if status_cooldown and datetime.now(UTC) < status_cooldown:
                return
            try:
                return await message.edit(f"{heading}\n\n{text}", parse_mode=enums.ParseMode.DISABLED)
            except FloodWait as exc:
                status_cooldown = await save_cooldown(exc)

        status = SimpleNamespace(edit=edit_status)
        folder.mkdir(parents=True, exist_ok=True)
        source = await download_post(client, video, folder, "video", status)
        subs = await download_post(client, subtitle, folder, "subtitle", status)
        output = folder / suggested_name(video["name"])
        result = await MergeSubNew(source, subs, Config.OWNER, [source, subs], status=status, output_path=output)
        if not result:
            raise ValueError("FFmpeg could not mux the channel video.")
        if output.stat().st_size > MAX_FILE_BYTES:
            raise FileTooLarge("The finished MKV exceeds 2 GB.")
        thumbnail = await channel_thumbnail(client, folder)
        update = await asyncio.to_thread(
            posts.update_one, {**key, "state": "processing"},
            {"$set": {"state": "sending", "lease_until": datetime.now(UTC) + LEASE}},
        )
        if not update.modified_count:
            return
        sending = True
        sent = await client.send_document(
            DESTINATION_CHANNEL_ID, str(output), thumb=thumbnail,
            caption=mux_caption(output.name), parse_mode=enums.ParseMode.DISABLED,
            progress=stage_progress(status, "Uploading MKV…", unit="bytes", transfer_details=True, edit_interval=15),
        )
        if not sent:
            raise ValueError("Telegram did not confirm the upload.")
        await asyncio.to_thread(
            posts.update_one, key, {"$set": {
                "state": "done", "delivery_chat_id": DESTINATION_CHANNEL_ID,
                "delivery_message_id": sent.id, "completed_at": datetime.now(UTC),
            }},
        )
        try:
            await asyncio.to_thread(shutil.rmtree, folder)
        except OSError:
            logger.warning("Could not clean the completed channel mux directory.")
        try:
            await status.edit(f"Delivered to channel\n{DESTINATION_LINK}/{sent.id}")
        except RPCError:
            logger.warning("Could not update the delivered channel mux status.")
    except asyncio.CancelledError:
        state = "sending" if sending else "processing"
        changes = {"lease_until": datetime.now(UTC)} if sending else {"state": "pending"}
        await asyncio.to_thread(
            posts.update_one, {**key, "state": state}, {"$set": changes},
        )
        raise
    except FloodWait as exc:
        until = await save_cooldown(exc)
        if not sending:
            await asyncio.to_thread(
                posts.update_one, {**key, "state": "processing"},
                {"$set": {"state": "pending", "retry_at": until}},
            )
    except FileTooLarge as exc:
        await asyncio.to_thread(posts.update_one, key, {"$set": {"state": "oversized"}})
        if folder.exists():
            await asyncio.to_thread(shutil.rmtree, folder)
        await status.edit(f"Skipped · {exc}")
    except Exception:
        logger.exception("Channel mux failed for source message %s", video["message_id"])
        if not sending:
            attempts = video["attempts"] + 1
            await asyncio.to_thread(
                posts.update_one, {**key, "state": "processing"}, {"$set": {
                    "state": "pending" if attempts < 3 else "failed",
                    "attempts": attempts, "retry_at": datetime.now(UTC) + timedelta(minutes=2),
                }},
            )
        if status:
            try:
                await status.edit(
                    "Upload could not be confirmed. Check the destination channel before retrying."
                    if sending else "Channel mux failed. Use /channelmux to check the queue."
                )
            except RPCError:
                pass
    finally:
        lease.cancel()
        await asyncio.gather(lease, return_exceptions=True)


async def channel_mux_worker(client):
    while True:
        try:
            job = await asyncio.to_thread(claim_job)
            if job:
                await process_job(client, *job)
                continue
        except Exception:
            logger.exception("Channel mux worker could not access its queue.")
        await asyncio.sleep(15)


async def pause_and_stop_channel_mux(client):
    await asyncio.to_thread(
        settings.update_one, {"_id": SOURCE}, {"$set": {"enabled": False}}, upsert=True,
    )
    worker = getattr(client, "channel_mux_task", None)
    if worker is not None:
        worker.cancel()
        await asyncio.gather(worker, return_exceptions=True)
        if client.channel_mux_task is not worker:
            return
    client.channel_mux_task = asyncio.create_task(channel_mux_worker(client))
