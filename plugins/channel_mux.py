import asyncio
from dataclasses import replace
import hashlib
import logging
import re
import shutil
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

from pymongo import ReturnDocument
from pyrogram import Client, enums, filters
from pyrogram.errors import FloodWait
from pyrogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from __init__ import SUBTITLE_EXTENSIONS, SUBTITLE_VIDEO_EXTENSIONS
from config import Config
from helpers.mux_integrity import MuxIntegrityError, check_video, verified_download
from helpers.database import Database
from helpers import direct_mux, subtitle_catalog
from helpers.channel_review import Review, ask_input
from helpers.cine_speed import Timer
from helpers.channel_progress import ChannelProgress, bar
from helpers.destination import Duplicate, destination_lock, history
from helpers.direct_mux import DESTINATION_CHANNEL_ID, MAX_FILE_BYTES, episode_year, media_key, assume_season_one, batch_media_key, owner_thumbnail, release_cut, subtitle_candidates, apply_title_alias, load_title_aliases
from helpers.ffmpeg_helper import MergeSubNew
from helpers.mux_caption import mux_caption
from helpers.output_name import suggested_name
from helpers.direct_mux import matching_name, pair_name, alias_for_pair, remember_pair, explain_miss
from helpers.telegram_flood import paced_send
from helpers.utils import UserSettings
from helpers import operations as ops
from helpers.job_sync import prepare, ReviewRequired
from helpers.media_cleanup import active_channel


SOURCE = "trymoviesgsllery"
POST_UPLOAD_PAUSE = 2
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
    if subtitle_catalog.eligible(post):
        await asyncio.to_thread(subtitle_catalog.save, [post])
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
    parsed = matching_name(name, subtitle, getattr(message, "caption", None))
    identity = media.file_unique_id
    post_id = f"{message.chat.id}:file:{identity}" if identity else f"{message.chat.id}:{message.id}"
    return {
        "_id": post_id, "source": SOURCE, "chat_id": message.chat.id, "message_id": message.id,
        "name": name, "subtitle": subtitle, "match_name": parsed, "key": batch_media_key(parsed, subtitle),
        "state": "oversized" if (media.file_size or 0) > MAX_FILE_BYTES else "pending",
        "attempts": 0, "file_size": media.file_size, "file_unique_id": identity,
    }


MAX_RANGE_POSTS = 500
POST_LINK = re.compile(r"(?:https?://)?t\.me/(?:" + SOURCE + r"|c/([0-9]{1,16}))/([0-9]{1,10})/?(?:[?#]\S*)?", re.I)
RANGE_USAGE = f"Send /channelmux https://t.me/{SOURCE}/100 https://t.me/{SOURCE}/150. Both posts are included."


async def unique_subtitles(client, candidates, messages):
    """Collapse reuploads only after checking the complete bytes of small files."""
    groups = {}
    for post in candidates.values():
        size = post.get("file_size")
        if post["subtitle"] and post["key"] and size and 0 < size <= 2_000_000:
            key = (post["key"], episode_year(pair_name(post)), frozenset(release_cut(pair_name(post))),
                   size, Path(post["name"]).suffix.lower())
            groups.setdefault(key, []).append(post)
    unique = dict(candidates)
    budget = 32_000_000
    for group in groups.values():
        if len(group) < 2:
            continue
        seen = set()
        for post in group:
            size = post["file_size"]
            if size > budget:
                break
            budget -= size
            try:
                data = await client.download_media(messages[post["_id"]], in_memory=True)
                if not data:
                    continue
                with data:
                    content = data.getvalue()
                if len(content) != size:
                    continue
                digest = hashlib.sha256(content).digest()
            except FloodWait:
                raise
            except Exception:
                logger.warning("Could not compare subtitle #%s", post["message_id"])
                continue
            if digest in seen:
                unique.pop(post["_id"])
            seen.add(digest)
    return unique


async def include_repairs(client, chat_id, candidates, messages):
    """Look up confirmed CB Files SRTs without widening the selected video range."""
    keys = {p["key"] for p in candidates.values() if not p["subtitle"] and p["key"]
            and not p["key"].endswith(":?")}
    keys -= {p["key"] for p in candidates.values() if p["subtitle"]}
    if not keys:
        return

    def lookup():
        rows = Database.mergebot.msone_imports.find(
            {"channel_id": chat_id, "state": "sent", "subtitle_key": {"$in": list(keys)}},
            {"mid":1,"subtitle_key":1})
        grouped = {}
        for row in rows:
            grouped.setdefault(row["subtitle_key"], []).append(row)
        return {v[0]["mid"]:v[0] for v in grouped.values() if len(v)==1 and v[0].get("mid")}

    records = await asyncio.to_thread(lookup)
    ids = list(records)
    budget = 32_000_000
    for offset in range(0, len(ids), 100):
        for message in await client.get_messages(SOURCE, ids[offset:offset+100]):
            row = records.get(message.id)
            post = channel_media(message)
            if (not row or not post or post["chat_id"] != chat_id or not post["subtitle"]
                    or message.has_protected_content or post["key"] != row["subtitle_key"]
                    or post["_id"] in candidates or not post["name"].lower().endswith(".srt")
                    or not 0 < (post["file_size"] or 0) <= min(budget, 3_000_000)):
                continue
            budget -= post["file_size"]
            stream = await client.download_media(message, in_memory=True)
            if not stream:
                continue
            with stream:
                content = stream.getvalue()
            if (len(content) != post["file_size"]
                    or hashlib.sha256(content).hexdigest() != row["_id"].rsplit(":", 1)[-1]):
                continue
            post["recovered"] = True
            candidates[post["_id"]] = post
            messages[post["_id"]] = message


async def review_exclusions(client, videos):
    checks, excluded = {}, {}
    for video in videos:
        if video["subtitle"] or video["state"] == "oversized":
            continue
        number = video["message_id"]
        if not video.get("file_size") or not batch_media_key(video["name"]):
            excluded[number] = "Cannot verify destination copy without a title and file size"
        else:
            checks[number] = (video["name"], video["file_size"])
    hits = await history.find_duplicates(client, checks)
    for number, post_id in hits.items():
        excluded[number] = f"Duplicate in Muxed files · post #{post_id}"
    return excluded


async def review_range(client, message, links, *, manual=False):
    chat_id = message.chat.id
    user_id = message.from_user.id
    if manual:
        if len(links) != 2 or not all(re.fullmatch(r"[1-9][0-9]{0,9}", x) and int(x) <= 2147483647 for x in links):
            await paced_send(chat_id, message.reply_text, "Use /channelmux pair VIDEO_ID SUBTITLE_ID")
            return
        links = [f"https://t.me/{SOURCE}/{x}" for x in links]
    endpoints = [POST_LINK.fullmatch(link) for link in links]
    if len(endpoints) != 2 or not all(endpoints):
        await paced_send(chat_id, message.reply_text, RANGE_USAGE)
        return
    start, end = (int(endpoint[2]) for endpoint in endpoints)
    video_id, subtitle_id = start, end
    if manual:
        start = end = video_id
    if not 0 < start <= end <= 2_147_483_647 or end - start >= MAX_RANGE_POSTS:
        await paced_send(chat_id, message.reply_text, f"Use ascending post links spanning at most {MAX_RANGE_POSTS} post IDs.")
        return
    if range_lock(client).locked():
        await paced_send(chat_id, message.reply_text, "Another range request is in progress.")
        return
    async with range_lock(client):
        state = await asyncio.to_thread(settings.find_one, {"_id": SOURCE}) or {}
        cooldown = state.get("cooldown_until")
        if cooldown and cooldown.replace(tzinfo=UTC) > datetime.now(UTC):
            await paced_send(chat_id, message.reply_text, f"Telegram requested a wait until {cooldown:%Y-%m-%d %H:%M:%S} UTC.")
            return
        candidates = {}
        messages = {}
        try:
            source = await client.get_chat(SOURCE)
            if any(endpoint[1] and source.id != int("-100" + endpoint[1]) for endpoint in endpoints):
                await paced_send(chat_id, message.reply_text, "Both links must point to the configured source channel.")
                return
            for first in range(start, end + 1, 100):
                ids = [video_id, subtitle_id] if manual else list(range(first, min(first + 100, end + 1)))
                batch = await client.get_messages(SOURCE, ids)
                for item in batch:
                    post = channel_media(item)
                    if post and post["chat_id"] == source.id and post["message_id"] in ids:
                        candidates.setdefault(post["_id"], post)
                        messages.setdefault(post["_id"], item)
            if manual:
                selected = {(post["message_id"], post["subtitle"]) for post in candidates.values()}
                if selected != {(video_id, False), (subtitle_id, True)}:
                    await paced_send(chat_id, message.reply_text, "Choose a source video ID followed by an accessible SRT or ASS post ID.")
                    return
            else:
                candidates = await unique_subtitles(client, candidates, messages)
                try:
                    await include_repairs(client, source.id, candidates, messages)
                except FloodWait:
                    raise
                except Exception:
                    logger.exception("Could not load supplemental Msone subtitles")
            exclusions = await review_exclusions(client, candidates.values())
        except MuxIntegrityError:
            logger.exception("Destination review failed")
            await paced_send(chat_id, message.reply_text, "Cannot verify Muxed files. Check channel access and submit the range again.")
            return
        except FloodWait as exc:
            until = await save_cooldown(exc)
            await paced_send(chat_id, message.reply_text, f"Telegram requested a wait until {until:%Y-%m-%d %H:%M:%S} UTC. Review the range again after that.")
            return
        except Exception:
            logger.exception("Could not read the selected channel range.")
            await paced_send(chat_id, message.reply_text, "Could not read the source channel posts. Check the links and that the bot can access the channel.")
            return

        reasons = {}
        blocked = [f"#{p['message_id']} {p['name'][:140]} · {exclusions[p['message_id']]}"
                   for p in candidates.values() if p["message_id"] in exclusions]
        if manual and blocked:
            await paced_send(chat_id, message.reply_text, blocked[0], parse_mode=enums.ParseMode.DISABLED)
            return
        candidates = {k: p for k, p in candidates.items() if p["message_id"] not in exclusions}
        pairs, skipped = await asyncio.to_thread(
            match_range, candidates.values(), manual=manual, reasons=reasons, blocked=blocked,
        )
        reviews = range_reviews(client)
        previous = reviews.get(user_id)
        combined = False
        if manual and not pairs:
            await paced_send(chat_id, message.reply_text,
                             "\n".join(skipped) + "\nUse Fix unmatched files in the batch review to choose a subtitle.",
                             parse_mode=enums.ParseMode.DISABLED)
            return
        selected = {v["message_id"]: sub["message_id"] for v, sub in pairs}
        videos = {p["message_id"]: p for p in candidates.values()
                  if not p["subtitle"] and (p["message_id"] in selected or p["message_id"] in reasons)}
        subtitles = {p["message_id"]: p for p in candidates.values()
                     if p["subtitle"] and p["state"] != "oversized"}
        manual_ids = frozenset(selected) if manual else frozenset()
        if manual and previous:
            if previous.channel != source.id or not previous.start <= video_id <= previous.end:
                await paced_send(chat_id, message.reply_text,
                                 "This video is outside your pending range. Approve or cancel that review first.")
                return
            start, end = previous.start, previous.end
            selected = {**previous.selected, **selected}
            videos = {**previous.videos, **videos}
            subtitles = {**previous.subtitles, **subtitles}
            reasons, blocked = previous.reasons, previous.blocked
            manual_ids |= previous.manual
            combined = True
        review = Review(start, end, source.id, videos, subtitles, selected, reasons, blocked, manual_ids)
        await asyncio.to_thread(lambda: review.prepare(direct_mux, load_title_aliases(SOURCE)))
        text, markup = review_message(review)
        inferred = [str(vid) for vid, sid in selected.items()
                    if any(assume_season_one(pair_name(post)) != pair_name(post)
                           for post in (videos[vid], subtitles[sid]))]
        if inferred:
            ids = ", ".join(inferred[:8]) + ("…" if len(inferred) > 8 else "")
            text = f"Check Season 1 assumption for video posts {ids} before approval.\n" + text
        await paced_send(chat_id, message.reply_text, text, parse_mode=enums.ParseMode.DISABLED,
                         reply_markup=markup)
        reviews[user_id] = review
        subtitle_catalog.start(client, SOURCE, channel_media)
        if manual and not combined:
            view = await asyncio.to_thread(settings.find_one, {"_id": f"{SOURCE}:range-view:{user_id}"})
            if view and not (view["chat_id"] == source.id and view["start"] <= video_id <= view["end"]):
                await asyncio.to_thread(settings.delete_one, {"_id": f"{SOURCE}:range-view:{user_id}"})
        else:
            await asyncio.to_thread(
                settings.update_one, {"_id": f"{SOURCE}:range-view:{user_id}"},
                {"$set": {"chat_id": source.id, "start": start, "end": end}}, upsert=True,
            )


def review_message(review):
    text, rows = review.render()
    return text, InlineKeyboardMarkup([
        [InlineKeyboardButton(label, callback_data=data) for label, data in row]
        for row in rows
    ])


def existing_video(video):
    legacy_id = f"{video['chat_id']}:{video['message_id']}"
    return posts.find_one({"_id": legacy_id}) or posts.find_one({"_id": video["_id"]})


def rejection_reason(video, matches, subtitles):
    if matches:
        return "multiple subtitle matches " + ", ".join(f"#{p['message_id']}" for p in matches[:8])
    return explain_miss(video["key"], pair_name(video), subtitles)


def match_range(candidates, *, manual=False, reasons=None, blocked=None):
    candidates = list(candidates)
    aliases = load_title_aliases(SOURCE)
    for post in candidates:
        post["key"] = apply_title_alias(post["key"], aliases, pair_name(post))
    subtitles = [
        (post["key"], pair_name(post), post) for post in candidates
        if post["subtitle"] and post["key"] and post["state"] != "oversized"
    ]
    video_keys = {post["key"] for post in candidates if not post["subtitle"] and post["key"]}
    pairs = []
    skipped = []
    for video in sorted(candidates, key=lambda post: post["message_id"]):
        if video["subtitle"]:
            continue
        eligible = [entry for entry in subtitles if not entry[2].get("recovered") or entry[0] == video["key"]]
        matches = subtitle_candidates(video["key"], pair_name(video), eligible, video_keys)
        existing = existing_video(video)
        if video["state"] == "oversized":
            reason = "over 2 GB"
        elif existing and existing["state"] not in ("changed","removed","skipped") and (existing["state"] != "pending" or existing.get("range_subtitle")):
            reason = f"already {existing['state']}" if existing["state"] != "pending" else "already approved"
        elif manual and len(subtitles) == 1 and video["key"] == subtitles[0][0]:
            pairs.append((video, subtitles[0][2]))
            continue
        elif len(matches) != 1:
            reason = rejection_reason(video, matches, subtitles)
            if reasons is not None:
                reasons[video["message_id"]] = reason
        else:
            pairs.append((video, matches[0]))
            continue
        skipped.append(f"#{video['message_id']} {video['name'][:140]} · {reason}")
        if blocked is not None and reasons is not None and video["message_id"] not in reasons:
            blocked.append(skipped[-1])
    return pairs, skipped


def approve_range(pairs, uid=None, mode="original"):
    queued = 0
    for video, subtitle in pairs:
        existing = existing_video(video)
        if existing and existing["state"] not in ("changed","removed","skipped") and (existing["state"] != "pending" or existing.get("range_subtitle")):
            continue
        if existing and existing["state"] in ("changed","removed","skipped"):
            reset = posts.update_one({"_id":existing["_id"], "state":existing["state"]},
                                     {"$set": {k:v for k,v in video.items() if k != "_id"},
                                      "$unset":{"range_subtitle":"", "retry_at":"", "priority":"", "last_error":""}})
            if not reset.modified_count:
                continue
        if not existing:
            posts.update_one({"_id": video["_id"]}, {"$setOnInsert": video}, upsert=True)
        result = posts.update_one(
            {"_id": (existing or video)["_id"], "state": "pending", "range_subtitle": {"$exists": False}},
            {"$set": {
                "range_subtitle": {k:subtitle.get(k) for k in ("chat_id","message_id","name","file_size","file_unique_id","_id")},
                "approved_by": uid or int(Config.OWNER), "sync_mode": mode,
                "file_unique_id": video.get("file_unique_id"), "file_size": video.get("file_size"),
                "name": video["name"],
                "range_video_message_id": video["message_id"],
            }},
        )
        queued += result.modified_count
    if queued or posts.find_one({"source": SOURCE, "state": "pending", "range_subtitle": {"$exists": True}}):
        settings.update_one({"_id": SOURCE}, {"$set": {"range_enabled": True}}, upsert=True)
    return queued


@Client.on_callback_query(filters.regex(r"^cmrange:(?:select|[0-9a-f]{32}:[0-9]{1,2})$"), group=-1)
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
        token, index = query.data.split(":")[1:]
        reviews = range_reviews(client)
        review = reviews.get(user_id)
        if not review or review.token != token or int(index) >= len(review.actions):
            await paced_send(chat_id, query.message.reply_text, "Use your latest batch review or submit the range again.")
            return
        choice = review.actions[int(index)]
        action = choice[0]
        if action in ("search", "jump", "global", "attach"):
            await ask_input(query.message, review, action)
            return
        excluded = {}
        if action in ("approve", "confirm", "remember", "apply_series"):
            try:
                excluded = await review_exclusions(client, review.videos.values())
            except (FloodWait, MuxIntegrityError) as exc:
                wait = f" Wait {exc.value}s." if isinstance(exc, FloodWait) else ""
                await paced_send(chat_id, query.message.reply_text,
                                 "Cannot verify Muxed files. Review unchanged." + wait + " Please retry.")
                return
        if excluded:
            skipped = [f"#{i} {review.videos[i]['name'][:140]} · {reason}" for i, reason in excluded.items()]
            updated = replace(review.move(("home", 0, 0, 0)),
                              videos={i: v for i, v in review.videos.items() if i not in excluded},
                              selected={i: s for i, s in review.selected.items() if i not in excluded},
                              manual=review.manual.difference(excluded), blocked=review.blocked + skipped)
            text, markup = await asyncio.to_thread(review_message, updated)
            await query.message.edit_text("Destination changed. Review the updated batch.\n" + text,
                                          parse_mode=enums.ParseMode.DISABLED, reply_markup=markup)
            reviews[user_id] = updated
            return
        if action not in ("approve", "cancel"):
            if action == "remember" and not await asyncio.to_thread(remember_pair, review, choice, user_id):
                await paced_send(chat_id, query.message.reply_text, "Alias could not be saved. Use Confirm pair for this video only.")
                return
            updated = await review_move(client, review, choice)
            if action == "check" and user_id == int(Config.OWNER):
                updated.alias = alias_for_pair(updated.videos[updated.video], updated.subtitles[updated.subtitle])
            text, markup = await asyncio.to_thread(review_message, updated)
            await query.message.edit_text(text, parse_mode=enums.ParseMode.DISABLED, reply_markup=markup)
            reviews[user_id] = updated
            return
        if action == "cancel":
            del reviews[user_id]
            await query.message.edit_text("Range review cancelled.")
            return
        pairs = review.pairs
        queued = await asyncio.to_thread(approve_range, pairs, user_id, await ops.mode_for(user_id))
        channel_wakeup(client).set()
        del reviews[user_id]
        try:
            await query.message.edit_text(f"Batch approved. Queued {queued} of {len(pairs)} videos.")
        except Exception:
            logger.warning("Could not close the approval message", exc_info=True)
        await open_dashboard(client, query.message, query.from_user,
                             intro=f"Queued {queued} of {len(pairs)} selected videos.",
                             ids=[v["message_id"] for v, _ in pairs])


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


ALIAS_USAGE = (
    "Use /channelmux alias YEAR | alternate title | matching title for a movie, "
    "or /channelmux alias series | alternate title | matching title for a series."
)


async def save_title_alias(message, user_id, value):
    chat_id = message.chat.id
    if user_id != int(Config.OWNER):
        await paced_send(chat_id, message.reply_text, "Only the owner can add title aliases.")
        return
    lines = [line for line in value.splitlines() if line.strip()]
    if not lines or len(lines) > 50:
        await paced_send(chat_id, message.reply_text, ALIAS_USAGE + " Send at most 50 lines.")
        return
    entries = {}
    for number, line in enumerate(lines, 1):
        parts = [part.strip() for part in line.split("|")]
        if len(parts) != 3:
            await paced_send(chat_id, message.reply_text, f"Line {number} is invalid. " + ALIAS_USAGE)
            return
        scope, alternate, matching = parts
        scope = scope.casefold()
        if (scope != "series" and not re.fullmatch(r"(?:19|20)[0-9]{2}", scope)
                or any(not title or len(title) > 160 for title in (alternate, matching))):
            await paced_send(chat_id, message.reply_text, f"Line {number} is invalid. " + ALIAS_USAGE)
            return
        identifier = "s1e1" if scope == "series" else scope
        suffix = "S01E01" if scope == "series" else scope
        keys = [media_key(f"{title}.{suffix}.mkv") for title in (alternate, matching)]
        if any(not key or key.rsplit(":", 1)[1] != identifier for key in keys):
            await paced_send(chat_id, message.reply_text, f"Line {number}: use plain titles without release tags or episode numbers.")
            return
        alias, title = (key.rsplit(":", 1)[0] for key in keys)
        if alias != title:
            entries[scope, alias] = title
    if entries:
        from pymongo import UpdateOne

        await asyncio.to_thread(settings.bulk_write, [
            UpdateOne(
                {"_id": f"{SOURCE}:title-alias:{scope}:{alias}"},
                {"$set": {"kind": "channel_title_alias", "source": SOURCE,
                          "scope": scope, "alias": alias, "title": title}},
                upsert=True,
            )
            for (scope, alias), title in entries.items()
        ])
    await paced_send(chat_id, message.reply_text, f"Saved {len(entries)} alias(es). Submit the range again to review matches.")


def retry_failed_range(uid):
    if int(Config.OWNER) != uid:
        return "Only the owner can retry failed jobs."
    view = settings.find_one({"_id": f"{SOURCE}:range-view:{uid}"})
    if not view:
        return "No selected range. Use /channelmux retry POST_ID."
    start, end = view["start"], view["end"]
    result = posts.update_many(
        {"source": SOURCE, "chat_id": view["chat_id"], "subtitle": False,
         "approved_by": uid, "state": "failed", "range_subtitle": {"$exists": True},
         "range_video_message_id": {"$gte": start, "$lte": end}},
        {"$set": {"state": "pending", "attempts": 0},
         "$unset": {"retry_at": "", "last_error": ""}})
    return (f"Posts {start}–{end} · Requeued {result.modified_count} failed jobs. "
            "Unconfirmed uploads excluded. If paused, use /channelmux on.")


@Client.on_message(filters.private & filters.command("channelmux"))
async def channel_mux_command(client, message):
    user = message.from_user
    if not await asyncio.to_thread(can_select_range, user):
        await paced_send(message.chat.id, message.reply_text, "Only the owner and approved members can select channel ranges.")
        return
    args = message.command[1:]
    if args[:1] == ["pair"]:
        await review_range(client, message, args[1:], manual=True)
        return
    if args[:1] == ["alias"]:
        parts = message.text.split(maxsplit=2)
        await save_title_alias(message, user.id, parts[2] if len(parts) > 2 else "")
        return
    if args[:1] == ["range"]:
        await review_range(client, message, args[1:])
        return
    if len(args) == 2 and args[0] != "retry":
        await review_range(client, message, args)
        return
    if args == ["cancel"]:
        await pause_and_stop_channel_mux(client, user.id, clear_reviews=False)
        await paced_send(
            message.chat.id, message.reply_text,
            "Your channel jobs are paused. Resume with /channelmux on. "
            "Check interrupted uploads before asking the owner to retry.",
        )
        return
    if args == ["retryall"]:
        reply = await asyncio.to_thread(retry_failed_range, user.id)
        channel_wakeup(client).set()
        await paced_send(chat_id, message.reply_text, reply)
        return
    if user.id != int(Config.OWNER) and args[:1] == ["retry"]:
        await paced_send(message.chat.id, message.reply_text, "Only the owner can retry failed jobs.")
        return
    if args in (["on"], ["off"]):
        enabled = args[0] == "on"
        await set_channel_enabled(client, user.id, enabled)
        reply = ("Your channel queue resumed." if enabled else
                 "Your channel queue is paused. Your current job can finish.")
        if enabled:
            await open_dashboard(client, message, user, show_all=True, intro=reply)
        else:
            await paced_send(message.chat.id, message.reply_text, reply)
        return
    if len(args) == 2 and args[0] == "retry" and args[1].isascii() and args[1].isdigit():
        result = await asyncio.to_thread(
            posts.update_one,
            {"source": SOURCE, "range_subtitle": {"$exists": True},
             "range_video_message_id": int(args[1]), "$or": [{"state": "failed"}, {"state": "sending", "lease_until": {"$lte": datetime.now(UTC)}}]},
            {"$set": {"state": "pending", "attempts": 0}, "$unset": {"retry_at": "", "last_error": ""}},
        )
        if result.modified_count:
            channel_wakeup(client).set()
        await paced_send(message.chat.id, message.reply_text, "Video queued again." if result.modified_count else "No failed or interrupted job with that post ID.")
        return
    if args and args != ["all"]:
        await paced_send(message.chat.id, message.reply_text, "Use /channelmux all, /channelmux on, /channelmux off, /channelmux cancel, /channelmux range, or /channelmux.")
        return
    await open_dashboard(client, message, user, show_all=bool(args))


async def open_dashboard(client, message, account, *, show_all=False, ids=None, intro=""):
    user_id = account.id
    if not hasattr(client, "channel_displays"):
        client.channel_displays = {}
    displays = client.channel_displays
    markup = InlineKeyboardMarkup([[InlineKeyboardButton("Select post range", callback_data="cmrange:select")]])

    async def snapshot():
        live = getattr(client, "channel_progress", None)
        if live:
            live = (live.token, live.render())
        return await asyncio.to_thread(queue_snapshot, user_id, show_all=show_all, ids=ids, live=live)

    text, active = await snapshot()
    initial = f"{intro}\n{text}" if intro else text
    sent = await paced_send(message.chat.id, message.reply_text, initial,
                            parse_mode=enums.ParseMode.DISABLED, reply_markup=markup)
    previous = displays.pop(user_id, None)
    if previous:
        previous.cancel()
    if not active or not sent:
        return

    async def refresh():
        last = initial
        try:
            while True:
                await asyncio.sleep(6)
                if not await asyncio.to_thread(can_select_range, account):
                    break
                updated, running = await snapshot()
                if updated != last:
                    try:
                        await sent.edit_text(updated, parse_mode=enums.ParseMode.DISABLED, reply_markup=markup)
                    except FloodWait as exc:
                        await asyncio.sleep(max(1, exc.value))
                        continue
                    last = updated
                if not running:
                    break
        except Exception:
            logger.warning("Live channel display stopped", exc_info=True)
        finally:
            if displays.get(user_id) is asyncio.current_task():
                displays.pop(user_id, None)

    displays[user_id] = asyncio.create_task(refresh())


def range_progress(user_id, *, show_all=False):
    return queue_snapshot(user_id, show_all=show_all)[0]


def queue_snapshot(user_id, *, show_all=False, ids=None, live=None):
    selection = None if show_all or ids is not None else settings.find_one({"_id": f"{SOURCE}:range-view:{user_id}"})
    queue = settings.find_one({"_id": SOURCE}) or {}
    query = {"source": SOURCE, "subtitle": False, "range_subtitle": {"$exists": True}}
    heading = "Approved channel ranges"
    paused = set(queue.get("paused_users", []))
    if user_id in paused:
        heading += " · Your jobs paused (/channelmux on)"
    if ids is not None:
        query.update(range_video_message_id={"$in": ids})
        heading = "Selected batch"
    elif selection:
        start, end = selection["start"], selection["end"]
        query.update(chat_id=selection["chat_id"], range_video_message_id={"$gte": start, "$lte": end})
        heading = f"Posts {start}–{end} · /channelmux all shows every range"
    now = datetime.now(UTC)
    jobs = posts.find(query, {
        "name": 1, "state": 1, "lease_until": 1, "range_video_message_id": 1,
        "token": 1, "last_error": 1, "approved_by": 1,
    })
    delivered = waiting = duplicates = paused_count = 0
    review = []
    current = []
    errors = []
    for job in jobs:
        state = job["state"]
        lease = job.get("lease_until")
        expired = lease is not None and lease.replace(tzinfo=UTC) <= now
        if state in ("skipped", "removed"):
            continue
        if state == "done":
            delivered += 1
        elif state == "duplicate":
            duplicates += 1
        elif state == "pending" or (state == "processing" and expired):
            waiting += 1
            if job.get("approved_by", int(Config.OWNER)) in paused:
                paused_count += 1
            if job.get("last_error"):
                errors.append(f"#{job['range_video_message_id']} · {job['last_error']} · retry pending")
        elif state in ("processing", "sending") and not expired:
            stage = "Uploading" if state == "sending" else "Processing"
            if live and live[0] == job.get("token"):
                stage = live[1]
            current.append(f"🎬 #{job['range_video_message_id']} · {job['name'][:180]}\n{stage}")
        else:
            review.append(str(job["range_video_message_id"]))
            detail = {"sending": "Upload unconfirmed", "oversized": "Over 2 GB"}.get(state)
            errors.append(f"#{job['range_video_message_id']} {job['name'][:54]} · {detail or job.get('last_error') or state}")
    total = delivered + duplicates + waiting + len(current) + len(review)
    finished = delivered + duplicates + len(review)
    percent = 100 * finished // total if total else 0
    runnable = queue.get("range_enabled") and waiting > paused_count
    status = "running" if current or runnable else "paused"
    if total and finished == total:
        status = "finished with errors" if review else "complete"
    lines = [
        f"{heading} · {status}",
        f"Queue {total} · Sent {delivered} · Waiting {waiting} · Active {len(current)}",
        f"Duplicates {duplicates} · Need review {len(review)}",
        f"{bar(percent)}  {finished}/{total} processed",
        "",
        *current[:3],
    ]
    if paused_count:
        lines.append(f"{paused_count} waiting for their approving account to resume")
    if waiting and not current and not paused_count:
        lines.append("Waiting for the next job" if runnable else "Paused · /channelmux on to resume")
    if errors:
        lines.extend(["", "⚠️ Errors and retries", *errors[:6]])
        if len(errors) > 6:
            lines.append(f"+ {len(errors) - 6} more")
    lines.extend(["", "/channelmux all · /channelmux on · /channelmux off · /channelmux cancel"])
    if review and user_id == int(Config.OWNER):
        lines.append(f"Review post IDs: {', '.join(review[:12])}. Check /queue. Retry only after verifying delivery.")
    if not total:
        lines.append("No approved videos in this view.")
    return "\n".join(lines), bool(current or runnable)


def claim_job():
    now = datetime.now(UTC)
    queue = settings.find_one({
        "_id": SOURCE, "range_enabled": True, "cooldown_until": {"$not": {"$gt": now}},
    })
    if not queue:
        return None
    paused = queue.get("paused_users", [])
    allowed = {"$nin": paused}
    # Older jobs without an approver belong to the owner.
    if int(Config.OWNER) in paused:
        allowed["$exists"] = True
    job = posts.find_one_and_update(
        {
            "source": SOURCE, "subtitle": False, "range_subtitle": {"$exists": True},
            "approved_by": allowed,
            "$or": [
                {"state": "pending", "retry_at": {"$not": {"$gt": now}}},
                {"state": "processing", "lease_until": {"$lte": now}},
            ],
        },
        {"$set": {"state": "processing", "token": uuid4().hex, "lease_until": now + LEASE}},
        sort=[("priority", -1), ("range_video_message_id", 1)],
        return_document=ReturnDocument.AFTER,
    )
    if job:
        job["message_id"] = job["range_video_message_id"]
        return job, job["range_subtitle"]
    return None


async def renew_lease(job):
    while True:
        await asyncio.sleep(25)
        await asyncio.to_thread(
            posts.update_one, {"_id": job["_id"], "token": job["token"], "state": {"$in": ["processing", "sending"]}},
            {"$set": {"lease_until": datetime.now(UTC) + LEASE}},
        )


class SourceChanged(ValueError):
    pass


class FileTooLarge(ValueError):
    pass


async def download_post(client, post, folder, role, live):
    live.stage(f"Checking {role}")
    path = folder / (f"{role}-{post['message_id']}" + Path(post["name"]).suffix.lower())
    marker = folder / f"{role}-{post['message_id']}.ready"
    # Resolve the public username so a cold session can fetch the channel.
    peer = post["chat_id"] if role == "subtitle" and post["chat_id"] > 0 else SOURCE
    message = await client.get_messages(peer, post["message_id"])
    if message.empty:
        raise SourceChanged("Source unavailable. Review again.")
    if message.chat is None or message.chat.id != post["chat_id"] or message.id != post["message_id"]:
        raise ValueError("The source channel does not match the queued post.")
    media = message.video or message.document
    if media is None:
        raise SourceChanged("Source media missing. Review again.")
    expected = post.get("file_unique_id") or (post.get("_id") or "").partition(":file:")[2]
    if (not expected or media.file_name != post["name"] or (expected and media.file_unique_id != expected)
            or (post.get("file_size") and post["file_size"] != media.file_size)):
        raise SourceChanged("Source changed. Review this range again.")
    if (media.file_size or 0) > MAX_FILE_BYTES:
        raise FileTooLarge(f"The source {role} exceeds 2 GB.")
    if role == "video":
        live.stage("Checking destination for duplicates")
        await history.check(client, post["name"], media.file_size)
    identity = media.file_unique_id
    if (identity and media.file_size and path.is_file() and marker.is_file()
            and marker.read_text() == identity and path.stat().st_size == media.file_size):
        if role != "video":
            return str(path)
        try:
            await check_video(path)
            return str(path)
        except MuxIntegrityError:
            marker.unlink(missing_ok=True)
    result = await verified_download(client, message, file_name=str(path), verify_video=role == "video",
                                     progress=live.stage(f"Downloading {role}"))
    if Path(result).stat().st_size > MAX_FILE_BYTES:
        raise FileTooLarge(f"The downloaded {role} exceeds 2 GB.")
    marker.write_text(identity or "")
    return result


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
    active_channel.add(folder.name)
    lease = asyncio.create_task(renew_lease(video))
    sending = False
    live = client.channel_progress = ChannelProgress(video["token"])
    timing = Timer("Channel mux")
    try:
        async with destination_lock(video["name"]):
            folder.mkdir(parents=True, exist_ok=True)
            await ops.capacity(client, folder, video.get("file_size"))
            source = await download_post(client, video, folder, "video", live)
            if subtitle["chat_id"] > 0 and subtitle["chat_id"] != video.get("approved_by"):
                raise SourceChanged("Subtitle belongs to another account.")
            subs = await download_post(client, subtitle, folder, "subtitle", live)
            timing.mark("Source checks + downloads")
            live.stage("Checking subtitle timing")
            original = subs
            subs = await prepare(client, video.get("approved_by", int(Config.OWNER)), video.get("sync_mode","original"),
                                 source, subs, video["name"])
            output = folder / suggested_name(video["name"])
            timing.mark("Sync")
            live.stage("Probing media")
            result = await MergeSubNew(source, subs, Config.OWNER, [source, subs], output_path=output, live=live, brand_batch=True)
            if not result:
                raise ValueError("FFmpeg could not mux the channel video.")
            if output.stat().st_size > MAX_FILE_BYTES:
                raise FileTooLarge("The finished MKV exceeds 2 GB.")
            timing.mark("Mux + validation")
            live.stage("Preparing upload and checking duplicates")
            thumbnail = await owner_thumbnail(client, folder)
            await history.check(client, video["name"], output.stat().st_size)
            update = await asyncio.to_thread(
                posts.update_one, {**key, "state": "processing"},
                {"$set": {"state": "sending", "lease_until": datetime.now(UTC) + LEASE}},
            )
            if not update.modified_count:
                return
            sending = True
            timing.mark("Upload preparation")
            sent = await paced_send(
                DESTINATION_CHANNEL_ID, client.send_document, DESTINATION_CHANNEL_ID, str(output),
                media=True, thumb=thumbnail, progress=live.stage("Uploading MKV"),
                caption=mux_caption(output.name), parse_mode=enums.ParseMode.DISABLED,
            )
            if not sent:
                raise ValueError("Telegram did not confirm the upload.")
            timing.mark("Upload + Telegram waits")
            history.remember(sent)
        await asyncio.to_thread(
            posts.update_one, key, {"$set": {
                "state": "done", "delivery_chat_id": DESTINATION_CHANNEL_ID,
                "delivery_message_id": sent.id, "completed_at": datetime.now(UTC),
            }},
        )
        try:
            size = ops.temporary_bytes(folder)
            await asyncio.to_thread(shutil.rmtree, folder)
            await ops.count(freed=size)
        except OSError:
            logger.warning("Could not clean the completed channel mux directory.")
        await ops.count(sent=1, synced=int(original != subs))
        timing.finish()
        return True
    except (SourceChanged, ReviewRequired) as exc:
        state = "changed" if isinstance(exc, SourceChanged) else "held"
        await asyncio.to_thread(posts.update_one, {**key, "state":"processing"},
                                {"$set":{"state":state, "last_error":str(exc)[:120]}})
        await ops.count(held=1)
        await ops.alert(client, f"Post #{video['message_id']} · {exc}")
    except Duplicate as duplicate:
        await ops.count(duplicates=1)
        await asyncio.to_thread(
            posts.update_one, {**key, "state": "processing"},
            {"$set": {"state": "duplicate", "delivery_chat_id": DESTINATION_CHANNEL_ID,
                      "delivery_message_id": duplicate.args[0], "completed_at": datetime.now(UTC)}},
        )
        await asyncio.to_thread(shutil.rmtree, folder, ignore_errors=True)
        logger.info("Skipped source %s, already posted as %s", video["message_id"], duplicate)
    except asyncio.CancelledError:
        state = "sending" if sending else "processing"
        changes = {"lease_until": datetime.now(UTC)} if sending else {"state": "pending"}
        await asyncio.to_thread(
            posts.update_one, {**key, "state": state}, {"$set": changes},
        )
        raise
    except FloodWait as exc:
        until = await save_cooldown(exc)
        if sending:
            await asyncio.to_thread(posts.update_one, {**key, "state": "sending"},
                                    {"$set": {"lease_until": datetime.now(UTC)}})
        else:
            await asyncio.to_thread(
                posts.update_one, {**key, "state": "processing"},
                {"$set": {"state": "pending", "retry_at": until, "last_error": "Telegram rate limit"}},
            )
    except FileTooLarge:
        await asyncio.to_thread(posts.update_one, key, {"$set": {"state": "oversized"}})
        if folder.exists():
            await asyncio.to_thread(shutil.rmtree, folder)
    except Exception as exc:
        await ops.count(failed=1)
        detail = str(exc)[:200] if isinstance(exc, MuxIntegrityError) else type(exc).__name__
        await ops.alert(client, "Channel upload unconfirmed. Check destination first." if sending else
                        f"Channel job #{video['message_id']} · {live.label} failed · {detail}")
        logger.exception("Channel mux failed for source message %s", video["message_id"])
        if sending:
            await asyncio.to_thread(
                posts.update_one, {**key, "state": "sending"},
                {"$set": {"lease_until": datetime.now(UTC), "last_error": "Upload unconfirmed"}},
            )
        else:
            attempts = video["attempts"] + 1
            await asyncio.to_thread(
                posts.update_one, {**key, "state": "processing"}, {"$set": {
                    "last_error": f"{live.label} · {detail}",
                    "state": "pending" if attempts < 3 else "failed",
                    "attempts": attempts, "retry_at": datetime.now(UTC) + timedelta(minutes=2),
                }},
            )
    finally:
        active_channel.discard(folder.name)
        if client.channel_progress is live:
            client.channel_progress = None
        lease.cancel()
        await asyncio.gather(lease, return_exceptions=True)


def channel_wakeup(client):
    if not hasattr(client, "channel_queue_event"):
        client.channel_queue_event = asyncio.Event()
    return client.channel_queue_event


async def channel_mux_worker(client):
    wake = channel_wakeup(client)
    while True:
        wake.clear()
        try:
            # Serialize claim and registration with personal pause/cancel.
            async with channel_control_lock(client):
                job = await asyncio.to_thread(claim_job)
                if job:
                    task = asyncio.create_task(process_job(client, *job))
                    client.current_channel = (job[0], task)
            if job:
                try:
                    completed, = await asyncio.gather(task, return_exceptions=True)
                    if isinstance(completed, Exception):
                        raise completed
                finally:
                    client.current_channel = None
                if completed is True:
                    await asyncio.sleep(POST_UPLOAD_PAUSE)
                continue
        except Exception:
            logger.exception("Channel mux worker could not access its queue.")
        try:
            await asyncio.wait_for(wake.wait(), timeout=15)
        except TimeoutError:
            pass


def channel_control_lock(client):
    if not hasattr(client, "channel_control_lock"):
        client.channel_control_lock = asyncio.Lock()
    return client.channel_control_lock


async def set_channel_enabled(client, uid, enabled, *, interrupt=False):
    async with channel_control_lock(client):
        changes = {"$pull" if enabled else "$addToSet": {"paused_users": uid}}
        if enabled:
            changes["$set"] = {"range_enabled": True, "automation_enabled": False}
        await asyncio.to_thread(settings.update_one, {"_id": SOURCE}, changes, upsert=True)
        if enabled:
            channel_wakeup(client).set()
        current = getattr(client, "current_channel", None)
        if interrupt and not enabled and current:
            job, task = current
            if job.get("approved_by", int(Config.OWNER)) == uid and not task.done():
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
                # Covers cancellation before process_job entered its try block.
                await asyncio.to_thread(
                    posts.update_one,
                    {"_id": job["_id"], "token": job["token"], "state": "processing"},
                    {"$set": {"state": "pending"}},
                )


async def pause_and_stop_channel_mux(client, uid, *, clear_reviews=True):
    await set_channel_enabled(client, uid, False, interrupt=True)
    if clear_reviews:
        async with range_lock(client):
            range_reviews(client).pop(uid, None)


async def with_catalog(client, review):
    subtitle_catalog.start(client, SOURCE, channel_media)
    try:
        source = await client.get_chat(SOURCE)
        if not review.private and source.id != review.channel:
            raise ValueError("Source changed")
        def expand():
            rows = subtitle_catalog.snapshot(SOURCE, source.id)
            status = f"{client.cb_index_status} · {len(rows)} subtitle posts"
            return review.expanded(rows, direct_mux, load_title_aliases(SOURCE), status)
        return await asyncio.to_thread(expand)
    except Exception:
        logger.exception("Could not load CB Files index")
        return replace(review, catalog="Channel unavailable · showing cached and batch files")


async def review_move(client, review, choice):
    action = choice[0]
    if action == "find":
        expanded = await with_catalog(client, review)
        return await asyncio.to_thread(expanded.find_missing)
    if action == "subs" and not review.catalog:
        review = await with_catalog(client, review)
    return review.move(choice)


async def attach_subtitle(client, message, review):
    doc = getattr(message, "document", None)
    if doc:
        name = doc.file_name or ""
        if (Path(name).suffix.lower().lstrip(".") not in SUBTITLE_EXTENSIONS
                or not doc.file_unique_id or not 0 < (doc.file_size or 0) <= MAX_FILE_BYTES):
            raise ValueError("Send a supported subtitle file.")
        post = dict(name=name, subtitle=True, message_id=message.id, chat_id=message.chat.id,
                    file_size=doc.file_size, file_unique_id=doc.file_unique_id,
                    _id=f"{message.chat.id}:{message.id}")
        if review.private:
            post["item"] = (message, name, True)
        sid = message.id if review.private else -message.id
    else:
        link = POST_LINK.fullmatch((message.text or "").strip())
        if not link:
            raise ValueError("Reply with a CB Files post link or subtitle file.")
        try:
            source = await client.get_chat(SOURCE)
            if ((link[1] and int("-100" + link[1]) != source.id)
                    or (not review.private and source.id != review.channel)):
                raise ValueError
            post = channel_media(await client.get_messages(SOURCE, int(link[2])))
            if (not subtitle_catalog.eligible(post) or post["chat_id"] != source.id
                    or post["message_id"] != int(link[2])):
                raise ValueError
        except Exception as exc:
            raise ValueError("Cannot verify that CB Files subtitle. Check the link or send the file.") from exc
        sid = -post["message_id"] if review.private else post["message_id"]
    old = review.subtitles.get(sid)
    if old and old.get("file_unique_id") != post["file_unique_id"]:
        raise ValueError("Source changed. Review this batch again.")
    updated = replace(review, subtitles={**review.subtitles, sid: post})
    await asyncio.to_thread(lambda: updated.prepare(direct_mux, load_title_aliases(SOURCE)))
    updated = updated.move(("check", 0, review.video, sid))
    if message.from_user.id == int(Config.OWNER):
        updated.alias = alias_for_pair(updated.videos[updated.video], post)
    return updated


async def answer_review(client, message, review, markup_for):
    try:
        kind = review.prompt[1]
        if kind == "attach":
            updated = await attach_subtitle(client, message, review)
        else:
            updated = review.answer(kind, message.text)
            if kind == "global" or (kind == "search" and review.screen == "subs"):
                updated = await with_catalog(client, updated)
    except ValueError as exc:
        await ask_input(message, review, review.prompt[1], str(exc))
        return None, None
    text, markup = await asyncio.to_thread(markup_for, updated)
    sent = await paced_send(message.chat.id, message.reply_text, text,
                            parse_mode=enums.ParseMode.DISABLED, reply_markup=markup)
    return updated, sent.id


@Client.on_message(filters.private & (filters.text | filters.document) & ~filters.me, group=-86)
async def review_input(client, message):
    await handle_review_input(client, message)


async def handle_review_input(client, message):
    reply = message.reply_to_message_id
    uid = message.chat.id
    if not message.from_user or message.from_user.id != uid or (message.text or "").startswith("/"):
        return
    from plugins.batch_subtitles import batches, private_markup

    batch = batches.get(uid)
    reviews = range_reviews(client)
    if not reply:
        doc = getattr(message, "document", None)
        if not doc or Path(doc.file_name or "").suffix.lower() != ".srt":
            return
        current = batch.review if batch and not batch.direct and batch.stage == "pairing" else None
        prompts = [r.prompt for r in (current, reviews.get(uid)) if r and len(r.prompt) == 3
                   and r.prompt[1] == "attach" and r.prompt[2] >= time.monotonic()]
        if len(prompts) != 1 or (batch and not current):
            return
        reply = prompts[0][0]

    def pending(review):
        return (review and review.prompt and review.prompt[0] == reply
                and (message.text or review.prompt[1] == "attach"))

    if batch and not batch.direct and batch.stage == "pairing" and pending(batch.review):
        batch.stage = "editing"
        try:
            if await asyncio.to_thread(can_select_range, message.from_user) and batches.get(uid) is batch:
                updated, control = await answer_review(client, message, batch.review, private_markup)
                if updated:
                    batch.review, batch.control = updated, control
        finally:
            if batch.stage == "editing":
                batch.stage = "pairing"
    elif pending(reviews.get(uid)):
        async with range_lock(client):
            review = reviews.get(uid)
            if pending(review) and await asyncio.to_thread(can_select_range, message.from_user):
                updated, _ = await answer_review(client, message, review, review_message)
                if updated and reviews.get(uid) is review:
                    reviews[uid] = updated
    else:
        return
    message.stop_propagation()
