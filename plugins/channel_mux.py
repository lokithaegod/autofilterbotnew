import asyncio
import logging
import re
import shutil
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

from pymongo import ReturnDocument
from pyrogram import Client, enums, filters

from __init__ import SUBTITLE_EXTENSIONS, SUBTITLE_VIDEO_EXTENSIONS
from config import Config
from helpers.database import Database
from helpers.ffmpeg_helper import MergeSubNew
from helpers.output_name import MEDIA_SUFFIXES, RELEASE_DETAILS, suggested_name


SOURCE = "trymoviesgsllery"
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
    await asyncio.to_thread(
        posts.update_one,
        {"_id": f"{message.chat.id}:{message.id}"},
        {"$setOnInsert": {
            "source": SOURCE, "chat_id": message.chat.id, "message_id": message.id,
            "name": name, "subtitle": subtitle, "key": media_key(name, subtitle),
            "state": "pending", "attempts": 0,
        }},
        upsert=True,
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
            f"Channel mux is on for @{SOURCE}. Finished MKVs will come to this chat."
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
        + (f"\n\nReview post IDs: {', '.join(review)}. If a file never arrived in this chat, use /channelmux retry POST_ID." if review else "")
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
        posts.count_documents({**videos, "key": None}),
        posts.count_documents(review),
    ]
    return active.get("enabled", False), counts, [
        str(post["message_id"]) for post in posts.find(review, {"message_id": 1}).limit(12)
    ]


def claim_job():
    if not settings.find_one({"_id": SOURCE, "enabled": True}):
        return None
    now = datetime.now(UTC)
    eligible = {"$or": [
        {"state": "pending", "retry_at": {"$not": {"$gt": now}}},
        {"state": "processing", "lease_until": {"$lte": now}},
    ]}
    query = {"source": SOURCE, "subtitle": False, "key": {"$ne": None}, **eligible}
    for video in posts.find(query).sort("message_id", 1):
        matches = list(posts.find({
            "chat_id": video["chat_id"], "subtitle": True, "key": video["key"],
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


async def download_post(client, post, folder, role):
    path = folder / (f"{role}-{post['message_id']}" + Path(post["name"]).suffix.lower())
    marker = folder / f"{role}-{post['message_id']}.ready"
    if path.is_file() and marker.is_file():
        return str(path)
    message = await client.get_messages(post["chat_id"], post["message_id"])
    if message.empty:
        raise ValueError("The source post is unavailable.")
    partial = path.with_name(path.name + ".partial")
    result = await client.download_media(message, file_name=str(partial))
    if not result:
        raise ValueError("The source download failed.")
    Path(result).replace(path)
    marker.touch()
    return str(path)


async def process_job(client, video, subtitle):
    key = {"_id": video["_id"], "token": video["token"]}
    folder = Path("downloads/channel-mux") / f"{video['chat_id']}_{video['message_id']}"
    lease = asyncio.create_task(renew_lease(video))
    sending = False
    try:
        folder.mkdir(parents=True, exist_ok=True)
        source = await download_post(client, video, folder, "video")
        subs = await download_post(client, subtitle, folder, "subtitle")
        output = folder / suggested_name(video["name"])
        result = await MergeSubNew(source, subs, Config.OWNER, [source, subs], output_path=output)
        if not result:
            raise ValueError("FFmpeg could not mux the channel video.")
        update = await asyncio.to_thread(
            posts.update_one, {**key, "state": "processing"},
            {"$set": {"state": "sending", "lease_until": datetime.now(UTC) + LEASE}},
        )
        if not update.modified_count:
            return
        sending = True
        sent = await client.send_document(
            int(Config.OWNER), str(output), caption=output.name, parse_mode=enums.ParseMode.DISABLED,
        )
        if not sent:
            raise ValueError("Telegram did not confirm the upload.")
        await asyncio.to_thread(
            posts.update_one, key, {"$set": {
                "state": "done", "dm_message_id": sent.id, "completed_at": datetime.now(UTC),
            }},
        )
        try:
            await asyncio.to_thread(shutil.rmtree, folder)
        except OSError:
            logger.warning("Could not clean the completed channel mux directory.")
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
