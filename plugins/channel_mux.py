import asyncio
import logging
import re
import shutil
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

from pymongo import ReturnDocument
from pyrogram import Client, enums, filters
from pyrogram.errors import FloodWait
from pyrogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from __init__ import SUBTITLE_EXTENSIONS, SUBTITLE_VIDEO_EXTENSIONS
from config import Config
from helpers.database import Database
from helpers.direct_mux import DESTINATION_CHANNEL_ID, MAX_FILE_BYTES, media_key, owner_thumbnail
from helpers.ffmpeg_helper import MergeSubNew
from helpers.mux_caption import mux_caption
from helpers.output_name import suggested_name
from helpers.telegram_flood import paced_send
from helpers.utils import UserSettings


SOURCE = "trymoviesgsllery"
POST_UPLOAD_PAUSE = 10
logger = logging.getLogger(__name__)
settings = Database.mergebot.channel_mux_settings
posts = Database.mergebot.channel_mux_posts
LEASE = timedelta(minutes=2)


@Client.on_message(filters.channel & (filters.document | filters.video))
async def record_channel_media(client, message):
    if (message.chat.username or "").casefold() != SOURCE:
        return
    post = channel_media(message)
    if post is None:
        return
    legacy_id = f"{message.chat.id}:{message.id}"
    if await asyncio.to_thread(posts.find_one, {"_id": legacy_id}, {"_id": 1}):
        return
    await asyncio.to_thread(
        posts.update_one, {"_id": post["_id"]}, {"$setOnInsert": post}, upsert=True,
    )


def channel_media(message):
    if message.empty or not message.chat or (message.chat.username or "").casefold() != SOURCE:
        return None
    media = message.video or message.document
    if not media:
        return None
    name = media.file_name or ""
    extension = Path(name).suffix.lower().lstrip(".")
    subtitle = extension in SUBTITLE_EXTENSIONS
    if not subtitle and extension not in SUBTITLE_VIDEO_EXTENSIONS:
        return None
    identity = media.file_unique_id
    post_id = f"{message.chat.id}:file:{identity}" if identity else f"{message.chat.id}:{message.id}"
    return {
        "_id": post_id, "source": SOURCE, "chat_id": message.chat.id, "message_id": message.id,
        "name": name, "subtitle": subtitle, "key": media_key(name, subtitle),
        "state": "oversized" if (media.file_size or 0) > MAX_FILE_BYTES else "pending",
        "attempts": 0,
    }


MAX_RANGE_POSTS = 500
POST_LINK = re.compile(r"(?:https?://)?t\.me/(?:" + SOURCE + r"|c/([0-9]{1,16}))/([0-9]{1,10})/?(?:[?#]\S*)?", re.I)
RANGE_USAGE = f"Send /channelmux https://t.me/{SOURCE}/100 https://t.me/{SOURCE}/150. Both posts are included."


async def review_range(client, message, links):
    chat_id = message.chat.id
    user_id = message.from_user.id
    endpoints = [POST_LINK.fullmatch(link) for link in links]
    if len(endpoints) != 2 or not all(endpoints):
        await paced_send(chat_id, message.reply_text, RANGE_USAGE)
        return
    start, end = (int(endpoint[2]) for endpoint in endpoints)
    if not 0 < start <= end <= 2_147_483_647 or end - start >= MAX_RANGE_POSTS:
        await paced_send(chat_id, message.reply_text, f"Use ascending post links spanning at most {MAX_RANGE_POSTS} post IDs.")
        return
    if range_lock(client).locked():
        await paced_send(chat_id, message.reply_text, "Another range request is in progress.")
        return
    async with range_lock(client):
        state = await asyncio.to_thread(settings.find_one, {"_id": SOURCE}) or {}
        if state.get("automation_enabled"):
            await paced_send(chat_id, message.reply_text, "Automatic channel mux is on. The owner can pause it with /channelmux off before you review a range.")
            return
        cooldown = state.get("cooldown_until")
        if cooldown and cooldown.replace(tzinfo=UTC) > datetime.now(UTC):
            await paced_send(chat_id, message.reply_text, f"Telegram requested a wait until {cooldown:%Y-%m-%d %H:%M:%S} UTC.")
            return
        candidates = {}
        try:
            source = await client.get_chat(SOURCE)
            if any(endpoint[1] and source.id != int("-100" + endpoint[1]) for endpoint in endpoints):
                await paced_send(chat_id, message.reply_text, "Both links must point to the configured source channel.")
                return
            for first in range(start, end + 1, 100):
                batch = await client.get_messages(SOURCE, list(range(first, min(first + 100, end + 1))))
                for item in batch:
                    post = channel_media(item)
                    if post and post["chat_id"] == source.id:
                        candidates.setdefault(post["_id"], post)
        except FloodWait as exc:
            until = await save_cooldown(exc)
            await paced_send(chat_id, message.reply_text, f"Telegram requested a wait until {until:%Y-%m-%d %H:%M:%S} UTC. Review the range again after that.")
            return
        except Exception:
            logger.exception("Could not read the selected channel range.")
            await paced_send(chat_id, message.reply_text, "Could not read the source channel posts. Check the links and that the bot can access the channel.")
            return

        pairs, skipped = await asyncio.to_thread(match_range, candidates.values())
        range_reviews(client).pop(user_id, None)
        lines = [f"Posts {start}–{end}: {len(pairs)} matched video(s), {len(skipped)} skipped."]
        for video, subtitle in pairs:
            lines.append(f"#{video['message_id']} {video['name'][:140]} → #{subtitle['message_id']} {subtitle['name'][:140]}")
        lines.extend(skipped)
        page = ""
        for line in lines:
            if len(page) + len(line) > 1600:
                await paced_send(chat_id, message.reply_text, page, parse_mode=enums.ParseMode.DISABLED)
                page = ""
            page += line + "\n"
        await paced_send(chat_id, message.reply_text, page, parse_mode=enums.ParseMode.DISABLED)
        if pairs:
            token = uuid4().hex
            range_reviews(client)[user_id] = (token, pairs)
            await paced_send(
                chat_id, message.reply_text, "Approve these matches to mux and send them to Muxed files.",
                reply_markup=InlineKeyboardMarkup([
                    [InlineKeyboardButton("Approve range", callback_data=f"cmrange:approve:{token}")],
                    [InlineKeyboardButton("Cancel review", callback_data=f"cmrange:cancel:{token}")],
                ]),
            )


def existing_video(video):
    legacy_id = f"{video['chat_id']}:{video['message_id']}"
    return posts.find_one({"_id": legacy_id}) or posts.find_one({"_id": video["_id"]})


def match_range(candidates):
    subtitles = {}
    for post in candidates:
        if post["subtitle"] and post["key"] and post["state"] != "oversized":
            subtitles.setdefault(post["key"], []).append(post)
    pairs = []
    skipped = []
    for video in sorted(candidates, key=lambda post: post["message_id"]):
        if video["subtitle"]:
            continue
        matches = subtitles.get(video["key"], [])
        existing = existing_video(video)
        if video["state"] == "oversized":
            reason = "over 2 GB"
        elif existing and (existing["state"] != "pending" or existing.get("range_subtitle")):
            reason = f"already {existing['state']}" if existing["state"] != "pending" else "already approved"
        elif len(matches) != 1:
            reason = "multiple matching subtitles" if matches else "no matching subtitle in this range"
        else:
            pairs.append((video, matches[0]))
            continue
        skipped.append(f"#{video['message_id']} {video['name'][:140]} · {reason}")
    return pairs, skipped


def approve_range(pairs):
    queued = 0
    for video, subtitle in pairs:
        existing = existing_video(video)
        if existing and (existing["state"] != "pending" or existing.get("range_subtitle")):
            continue
        if not existing:
            posts.update_one({"_id": video["_id"]}, {"$setOnInsert": video}, upsert=True)
        result = posts.update_one(
            {"_id": (existing or video)["_id"], "state": "pending", "range_subtitle": {"$exists": False}},
            {"$set": {
                "range_subtitle": {field: subtitle[field] for field in ("chat_id", "message_id", "name")},
                "range_video_message_id": video["message_id"],
            }},
        )
        queued += result.modified_count
    if queued or posts.find_one({"source": SOURCE, "state": "pending", "range_subtitle": {"$exists": True}}):
        settings.update_one({"_id": SOURCE}, {"$set": {"range_enabled": True}}, upsert=True)
    return queued


@Client.on_callback_query(filters.regex(r"^cmrange:(?:select|(?:approve|cancel):[0-9a-f]{32})$"), group=-1)
async def channel_range_callback(client, query):
    await handle_range_callback(client, query)
    query.stop_propagation()


async def handle_range_callback(client, query):
    user_id = query.from_user.id
    if (not query.message or query.message.chat.type != enums.ChatType.PRIVATE
            or not await asyncio.to_thread(can_select_range, query.from_user)):
        await query.answer("Only the owner and approved members can review a channel range in DM.", show_alert=True)
        return
    chat_id = query.message.chat.id
    if query.data == "cmrange:select":
        await query.answer()
        await paced_send(chat_id, query.message.reply_text, RANGE_USAGE)
        return
    await query.answer()
    async with range_lock(client):
        action, token = query.data.split(":")[1:]
        reviews = range_reviews(client)
        review = reviews.get(user_id)
        if review is None or review[0] != token:
            await paced_send(chat_id, query.message.reply_text, "This range review has expired.")
            return
        if action == "cancel":
            del reviews[user_id]
            await paced_send(chat_id, query.message.reply_text, "Range review cancelled.")
            return
        queued = await asyncio.to_thread(approve_range, review[1])
        del reviews[user_id]
        await paced_send(chat_id, query.message.reply_text, f"Queued {queued} selected video(s). Check progress with /channelmux.")


def can_select_range(account):
    user = UserSettings(account.id, account.first_name)
    return not user.banned and (account.id == int(Config.OWNER) or user.allowed)


def range_reviews(client):
    if not hasattr(client, "channel_range_reviews"):
        client.channel_range_reviews = {}
    return client.channel_range_reviews


def range_lock(client):
    if not hasattr(client, "channel_range_lock"):
        client.channel_range_lock = asyncio.Lock()
    return client.channel_range_lock


@Client.on_message(filters.private & filters.command("channelmux"))
async def channel_mux_command(client, message):
    user = message.from_user
    if not await asyncio.to_thread(can_select_range, user):
        await paced_send(message.chat.id, message.reply_text, "Only the owner and approved members can select channel ranges.")
        return
    args = message.command[1:]
    if args[:1] == ["range"]:
        await review_range(client, message, args[1:])
        return
    if len(args) == 2 and args[0] != "retry":
        await review_range(client, message, args)
        return
    if user.id != int(Config.OWNER) and args != ["on"]:
        if args:
            await paced_send(message.chat.id, message.reply_text, "Only the owner can pause channel muxing or retry failed jobs. " + RANGE_USAGE)
        else:
            await paced_send(
                message.chat.id, message.reply_text, await asyncio.to_thread(range_progress),
                reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("Select post range", callback_data="cmrange:select")]]),
            )
        return
    if args in (["on"], ["off"]):
        enabled = args[0] == "on"
        async with range_lock(client):
            if enabled:
                range_reviews(client).clear()
            changes = {"automation_enabled": enabled, "range_enabled": enabled}
            await asyncio.to_thread(settings.update_one, {"_id": SOURCE}, {"$set": changes}, upsert=True)
        reply = (
            f"Channel mux is on for @{SOURCE}. Finished MKVs will be posted to channel {DESTINATION_CHANNEL_ID}."
            if enabled else "Channel mux is off. New posts are still recorded. The current job can finish."
        )
        await paced_send(message.chat.id, message.reply_text, reply)
        return
    if len(args) == 2 and args[0] == "retry" and args[1].isascii() and args[1].isdigit():
        result = await asyncio.to_thread(
            posts.update_one,
            {"source": SOURCE, "$and": [{"$or": [
                {"range_video_message_id": int(args[1])},
                {"message_id": int(args[1]), "range_video_message_id": {"$exists": False}},
             ]}], "$or": [{"state": "failed"}, {"state": "sending", "lease_until": {"$lte": datetime.now(UTC)}}]},
            {"$set": {"state": "pending", "attempts": 0}, "$unset": {"retry_at": ""}},
        )
        await paced_send(message.chat.id, message.reply_text, "Video queued again." if result.modified_count else "No failed or interrupted job with that post ID.")
        return
    if args:
        await paced_send(message.chat.id, message.reply_text, "Use /channelmux on, /channelmux off, /channelmux range, or /channelmux.")
        return
    state, range_enabled, counts, review = await asyncio.to_thread(channel_status)
    progress = await asyncio.to_thread(range_progress)
    await paced_send(
        message.chat.id, message.reply_text,
        f"Automatic channel mux is {'on' if state else 'off'} for @{SOURCE}.\n"
        f"Approved range queue: {'enabled' if range_enabled else 'paused'}.\n"
        f"Waiting or processing: {counts[0]}\nDelivered: {counts[1]}\n"
        f"Unmatched filenames: {counts[2]}\nNeed review: {counts[3]}\nOver 2 GB: {counts[4]}\n\n"
        f"{progress}\n\n"
        "Use /channelmux on to resume or /channelmux off to pause."
        + (f"\n\nReview post IDs: {', '.join(review)}. If a file never arrived in the destination channel, use /channelmux retry POST_ID." if review else ""),
        reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("Select post range", callback_data="cmrange:select")]]),
    )


def range_progress():
    now = datetime.now(UTC)
    counts = {
        row["_id"]: row["count"]
        for row in posts.aggregate([
            {"$match": {"source": SOURCE, "subtitle": False, "range_subtitle": {"$exists": True}}},
            {"$group": {"_id": {"$cond": [
                {"$and": [{"$eq": ["$state", "sending"]}, {"$lte": ["$lease_until", now]}]},
                "uncertain", "$state",
            ]}, "count": {"$sum": 1}}},
        ])
    }
    total = sum(counts.values())
    if not total:
        return "No channel range videos have been queued."
    delivered = counts.get("done", 0)
    waiting = counts.get("pending", 0)
    active = counts.get("processing", 0) + counts.get("sending", 0)
    needs_review = sum(counts.get(state, 0) for state in ("failed", "oversized", "uncertain"))
    filled = 10 * delivered // total
    bar = "█" * filled + "░" * (10 - filled)
    return (
        f"Approved channel ranges · all jobs\n"
        f"{bar}  {delivered}/{total} delivered\n"
        f"Waiting: {waiting} · Processing: {active} · Need review: {needs_review}"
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
    return active.get("automation_enabled", False), active.get("range_enabled", False), counts, [
        str(post.get("range_video_message_id", post["message_id"]))
        for post in posts.find(review, {"message_id": 1, "range_video_message_id": 1}).limit(12)
    ]


def claim_job():
    now = datetime.now(UTC)
    active = settings.find_one({"_id": SOURCE, "cooldown_until": {"$not": {"$gt": now}}})
    if not active or not (active.get("automation_enabled") or active.get("range_enabled")):
        return None
    eligible = {"$or": [
        {"state": "pending", "retry_at": {"$not": {"$gt": now}}},
        {"state": "processing", "lease_until": {"$lte": now}},
    ]}
    query = {"source": SOURCE, "subtitle": False, "key": {"$ne": None}, **eligible}
    if not active.get("automation_enabled"):
        query["range_subtitle"] = {"$exists": True}
    for video in posts.find(query).sort("message_id", 1):
        selected_subtitle = video.get("range_subtitle")
        matches = [selected_subtitle] if selected_subtitle else list(posts.find({
            "chat_id": video["chat_id"], "subtitle": True, "key": video["key"],
            "state": {"$ne": "oversized"},
        }).limit(2))
        if len(matches) != 1:
            continue
        token = uuid4().hex
        claimed = posts.find_one_and_update(
            {"_id": video["_id"], "range_subtitle": selected_subtitle, **eligible},
            {"$set": {"state": "processing", "token": token, "lease_until": now + LEASE}},
            return_document=ReturnDocument.AFTER,
        )
        if claimed:
            if selected_subtitle:
                claimed["message_id"] = claimed["range_video_message_id"]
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


async def download_post(client, post, folder, role):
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
    )
    if not result:
        raise ValueError("The source download failed.")
    if Path(result).stat().st_size > MAX_FILE_BYTES:
        raise FileTooLarge(f"The downloaded {role} exceeds 2 GB.")
    Path(result).replace(path)
    marker.touch()
    return str(path)


async def save_cooldown(error):
    until = datetime.now(UTC) + timedelta(seconds=max(1, error.value))
    await asyncio.to_thread(
        settings.update_one, {"_id": SOURCE}, {"$max": {"cooldown_until": until}}, upsert=True,
    )
    logger.warning("Telegram rate limited channel mux until %s.", until.isoformat())
    return until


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
        if output.stat().st_size > MAX_FILE_BYTES:
            raise FileTooLarge("The finished MKV exceeds 2 GB.")
        thumbnail = await owner_thumbnail(client, folder)
        update = await asyncio.to_thread(
            posts.update_one, {**key, "state": "processing"},
            {"$set": {"state": "sending", "lease_until": datetime.now(UTC) + LEASE}},
        )
        if not update.modified_count:
            return
        sending = True
        sent = await paced_send(
            DESTINATION_CHANNEL_ID, client.send_document, DESTINATION_CHANNEL_ID, str(output),
            media=True, thumb=thumbnail,
            caption=mux_caption(output.name), parse_mode=enums.ParseMode.DISABLED,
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
        return True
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
    except FileTooLarge:
        await asyncio.to_thread(posts.update_one, key, {"$set": {"state": "oversized"}})
        if folder.exists():
            await asyncio.to_thread(shutil.rmtree, folder)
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
                if await process_job(client, *job):
                    await asyncio.sleep(POST_UPLOAD_PAUSE)
                continue
        except Exception:
            logger.exception("Channel mux worker could not access its queue.")
        await asyncio.sleep(15)


async def pause_and_stop_channel_mux(client):
    async with range_lock(client):
        range_reviews(client).clear()
        await asyncio.to_thread(
            settings.update_one, {"_id": SOURCE},
            {"$set": {"automation_enabled": False, "range_enabled": False}}, upsert=True,
        )
    worker = getattr(client, "channel_mux_task", None)
    if worker is not None:
        worker.cancel()
        await asyncio.gather(worker, return_exceptions=True)
        if client.channel_mux_task is not worker:
            return
    client.channel_mux_task = asyncio.create_task(channel_mux_worker(client))
