import asyncio
import logging
import re
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace

from pyrogram import Client, enums, filters
from pyrogram.errors import FloodWait, RPCError
from pyrogram.types import InlineKeyboardButton, InlineKeyboardMarkup
from pyromod.exceptions import ListenerStopped, ListenerTimeout
from pyromod.types import ListenerTypes

from __init__ import SUBTITLE_EXTENSIONS, SUBTITLE_VIDEO_EXTENSIONS
from config import Config
from helpers import direct_mux
from helpers.channel_review import Review, ask_input
from helpers.direct_mux import matching_name, alias_for_pair, remember_pair, explain_miss
from helpers.cine_speed import Timer
from helpers.mux_integrity import MuxIntegrityError, verified_download
from contextlib import nullcontext
from helpers.destination import Duplicate, destination_lock, history
from helpers.direct_mux import DESTINATION_CHANNEL_ID, MAX_FILE_BYTES, pairing_name, EPISODE_ONLY, assume_season_one, batch_media_key, owner_thumbnail, subtitle_candidates, apply_title_alias, load_title_aliases
from helpers.display_progress import edit_mux_progress, stage_progress
from helpers.ffmpeg_helper import MergeSubNew
from helpers import operations as ops
from helpers.job_sync import prepare, ReviewRequired
from uuid import uuid4
from helpers.mux_caption import mux_caption
from helpers.output_name import EPISODE, EPISODE_RANGE, episode_markers, suggested_name, clean_site_tag
from helpers.subtitle_preview import parse_preview_time
from helpers.telegram_flood import paced_send, retry_flood_wait
from helpers.utils import UserSettings
from helpers.track_presets import presets


logger = logging.getLogger(__name__)
batches = {}


@dataclass
class Batch:
    control: int
    files: dict = field(default_factory=dict)
    pairs: list = field(default_factory=list)
    stage: str = "collect"
    direct: bool = False
    task: asyncio.Task | None = None
    sample_index: int = 0
    warned_unsupported: bool = False
    review: Review | None = None
    track_preset: dict | str | None = None
    recovery: str | None = None
    track_label: str = "CineBuddy · keep all"


def controls(*options):
    return InlineKeyboardMarkup([
        [InlineKeyboardButton(label, callback_data=f"batch:{action}")]
        for label, action in options
    ])


async def start_batch(message, *, direct=False):
    user_id = message.from_user.id
    if user_id in batches:
        await send_batch_reply(message, "A batch is already open. Use its buttons to continue or cancel.")
        return
    instructions = (
        "Send movie or episode videos and their subtitles, then tap Review batch. Files are collected without individual replies."
        if direct else "Send movies or episodes and their subtitles, then tap Review batch. Files are collected without individual replies. Finished files come back to this chat."
    )
    if direct:
        instructions += "\nCommands: /dmmux review, /dmmux approve, /dmmuxcancel."
    control = await send_batch_reply(
        message,
        instructions,
        reply_markup=controls(("Review batch", "review"), ("Cancel All" if direct else "Cancel batch", "cancel")),
    )
    if user_id in batches:
        await control.delete()
        return
    batches[user_id] = Batch(control.id, direct=direct)


async def cancel_direct_batch(user_id, *, any_batch=False):
    batch = batches.get(user_id)
    if batch is None or (not batch.direct and not any_batch):
        return "No direct mux batch is open."
    if batch.stage == "cancelling":
        return "Cancellation is already in progress."
    batch.stage = "cancelling"
    if batch.task is not None:
        batch.task.cancel()
        await asyncio.gather(batch.task, return_exceptions=True)
    if batches.get(user_id) is batch:
        batches.pop(user_id)
    return "Batch cancelled. Files already posted remain in Muxed files."


async def collect_batch_file(message):
    batch = batches.get(message.from_user.id)
    if batch is None:
        return False
    if batch.stage != "collect":
        return True
    media = message.video or message.document
    name = (media.file_name or "") if media else ""
    ext = Path(name).suffix.lower().lstrip(".")
    if ext not in SUBTITLE_VIDEO_EXTENSIONS and ext not in SUBTITLE_EXTENSIONS:
        if not batch.warned_unsupported:
            batch.warned_unsupported = True
            await send_batch_reply(message, "Unsupported files are skipped. Send video, SRT, or ASS files.")
        return True
    identity = media.file_unique_id or message.id
    batch.files.setdefault(identity, (message, name, ext in SUBTITLE_EXTENSIONS))
    return True


def item_name(item):
    message, name, subtitle = item
    return matching_name(name, subtitle, getattr(message, "caption", None))


def match_episodes(files, aliases=None, reasons=None):
    eligible, issues = [], []
    for item in files:
        name = item_name(item)
        normalized = episode_markers(assume_season_one(pairing_name(name)))
        if len(EPISODE.findall(normalized)) != 1 or EPISODE_RANGE.search(normalized):
            if reasons is not None and not item[2]:
                reasons[item[0].id] = "Missing or ambiguous episode number"
            issues.append(f"Missing or ambiguous episode number · {name[:140]}")
            continue
        eligible.append(item)
    pairs, unmatched = match_direct_files(eligible, aliases or {}, reasons)
    labeled = []
    for _, video, subtitle in pairs:
        season, episode = map(int, EPISODE.search(episode_markers(assume_season_one(pairing_name(item_name(video))))).groups())
        labeled.append(((season, episode), video, subtitle))
    labeled.sort(key=lambda pair: pair[0])
    return [(f"S{s:02d}E{e:02d}", v, sub) for (s, e), v, sub in labeled], issues + unmatched


def match_direct_files(files, aliases=None, reasons=None):
    aliases = load_title_aliases("trymoviesgsllery") if aliases is None else aliases
    videos, subtitles, issues = [], [], []
    for item in files:
        message, name, is_subtitle = item
        media = message.video or message.document
        name = item_name(item)
        key = apply_title_alias(batch_media_key(name, is_subtitle), aliases, name)
        if (media.file_size or 0) > MAX_FILE_BYTES:
            issues.append(f"Over 2 GB · {name[:180]}")
        elif key is None:
            if reasons is not None and not is_subtitle:
                reasons[message.id] = "Missing title or ambiguous episode number"
            issues.append(f"Missing title or ambiguous episode number · {name[:180]}")
        else:
            (subtitles if is_subtitle else videos).append((key, name, item))
    pairs = []
    used = set()
    video_keys = {key for key, _, _ in videos}
    for key, name, video in videos:
        matches = subtitle_candidates(key, name, subtitles, video_keys)
        if len(matches) == 1:
            pairs.append((name[:100], video, matches[0]))
            used.add(id(matches[0]))
        else:
            reason = "No compatible subtitle" if not matches else "Multiple subtitle matches"
            if reasons is not None:
                reasons[video[0].id] = (f"{len(matches)} possible subtitles · {key}" if matches
                                        else explain_miss(key, name, subtitles))
            issues.append(f"{reason} · {name[:180]}")
    issues.extend(f"No matched video · {name[:180]}" for _, name, item in subtitles if id(item) not in used)
    return pairs, issues


def match_private_batch(files, reasons=None):
    episodes, movies = [], []
    for item in files:
        name = pairing_name(item_name(item))
        (episodes if EPISODE.search(episode_markers(name)) or EPISODE_ONLY.search(name) or EPISODE_RANGE.search(name) else movies).append(item)
    aliases = load_title_aliases("trymoviesgsllery")
    episode_pairs, episode_issues = match_episodes(episodes, aliases, reasons)
    movie_pairs, movie_issues = match_direct_files(movies, aliases, reasons)
    return episode_pairs + movie_pairs, episode_issues + movie_issues


async def send_batch_reply(message, text, **kwargs):
    return await paced_send(message.chat.id, message.reply_text, text, **kwargs)


async def send_summary(message, lines):
    chunk = ""
    for line in lines:
        line = clean_site_tag(line)
        if len(chunk) + len(line) > 3500:
            await send_batch_reply(message, chunk, parse_mode=enums.ParseMode.DISABLED)
            chunk = ""
        chunk += line + "\n"
    if chunk:
        await send_batch_reply(message, chunk, parse_mode=enums.ParseMode.DISABLED)


async def send_sample(client, status, pair, position):
    _, video, subtitle = pair
    from helpers.manual_preview import manual_preview

    uid = status.chat.id
    batch = batches.get(uid)

    def current():
        return batch is not None and batches.get(uid) is batch and batch.stage == "sampling"

    async with manual_preview(client, video[0], uid, status, [subtitle[0]], position, current) as (sample, start, _):
        if current():
            await paced_send(
                uid, status.reply_document, str(sample), media=True,
                caption=f"{display_filename(video[1])[:180]}\nSample from {start}",
                progress=stage_progress(status, "Uploading the batch sample…", unit="bytes"),
            )


def fingerprint(item):
    msg, name, _ = item
    media = msg.video or msg.document
    fields = [msg.id, name, media.file_unique_id, media.file_size]
    if item[2] and getattr(getattr(msg, "chat", None), "id", 0) < 0:
        fields.append(msg.chat.id)
    return fields


async def refresh_item(client, uid, stored, subtitle):
    if subtitle and len(stored) == 5:
        msg = await client.get_messages("trymoviesgsllery", stored[0])
        return checked_item(msg, stored[4], stored, True)
    msg = await client.get_messages(uid, stored[0])
    return checked_item(msg, uid, stored, subtitle)


def checked_item(msg, uid, stored, subtitle):
    if not msg or msg.empty or msg.chat.id != uid or not (msg.video or msg.document):
        raise ReviewRequired("Source missing.")
    item = (msg, (msg.video or msg.document).file_name, subtitle)
    if fingerprint(item) != stored:
        raise ReviewRequired("Source changed. Review again.")
    return item


async def refresh_pair(client, uid, video, subtitle):
    if len(subtitle) == 5:
        return (await retry_flood_wait("batch-download", refresh_item, client, uid, video, False),
                await retry_flood_wait("batch-download", refresh_item, client, uid, subtitle, True))
    ids = [video[0], subtitle[0]]
    messages = await retry_flood_wait("batch-download", client.get_messages, uid, ids)
    by_id = {msg.id: msg for msg in messages if msg and not msg.empty}
    return (checked_item(by_id.get(ids[0]), uid, video, False),
            checked_item(by_id.get(ids[1]), uid, subtitle, True))


async def batch_subtitle(client, item, folder, cache):
    # Reuse only the verified original bytes, never a previous video's sync.
    key = tuple(fingerprint(item))
    path = folder / ("sub" + Path(item[1]).suffix.lower())
    if key in cache:
        await asyncio.to_thread(path.write_bytes, cache[key])
        return str(path)
    result = await retry_flood_wait("batch-download", verified_download, client, item[0],
                                    file_name=str(path))
    if result and key[2] and 0 < (key[3] or 0) <= 2_000_000:
        data = await asyncio.to_thread(Path(result).read_bytes)
        if len(data) == key[3]:
            if len(cache) >= 4:
                cache.pop(next(iter(cache)))
            cache[key] = data
    return result


async def restore(client, message):
    uid = message.from_user.id
    if uid in batches:
        return "Close the current batch first."
    doc = await asyncio.to_thread(ops.saved.find_one, {"uid":uid, "jobs.state":"waiting"}, sort=[("_id",1)])
    if not doc:
        return "No unfinished private batch. Unconfirmed uploads are excluded."
    batch = Batch(message.id, recovery=doc["_id"], track_preset=doc.get("preset"),
                  track_label="Restored settings · check preset before approval")
    unavailable = 0
    for index, job in enumerate(doc["jobs"]):
        if job["state"] != "waiting":
            continue
        try:
            video = await refresh_item(client, uid, job["video"], False)
            sub = await refresh_item(client, uid, job["sub"], True)
            batch.pairs.append((job["label"], video, sub))
        except ReviewRequired:
            unavailable += 1
            await asyncio.to_thread(ops.saved.update_one,
                {"_id":doc["_id"], "uid":uid, f"jobs.{index}.state":"waiting"},
                {"$set":{f"jobs.{index}.state":"changed"}})
    if not batch.pairs:
        return "Saved files changed or disappeared. Send them again in a new batch."
    if uid in batches:
        return "A batch is already open."
    batch.stage = "reviewing"
    batches[uid] = batch
    try:
        await send_summary(message, [f"{display_filename(v[1])[:140]} → {display_filename(s[1])[:140]}" for _,v,s in batch.pairs])
        await batch_approval_prompt(batch, message, f"Recovered {len(batch.pairs)} waiting pairs. "
                                     f"Changed or missing · {unavailable}. Check any unconfirmed uploads separately.")
    except BaseException:
        if batches.get(uid) is batch:
            batches.pop(uid)
        raise
    return "Restored waiting jobs only. Press Approve to continue."


async def mux_batch(client, status, pairs, user, *, direct=False, track_preset=None):
    uid = user.user_id
    mode = await ops.mode_for(uid)
    run = uuid4().hex
    if not direct:
        batch = batches.get(uid)
        jobs = [dict(label=str(label),video=fingerprint(v),sub=fingerprint(s),state="waiting") for label,v,s in pairs]
        record = dict(uid=uid, jobs=jobs, preset=track_preset, run=run)
        key = batch.recovery if batch and batch.recovery else run
        if key == run:
            await asyncio.to_thread(ops.saved.insert_one, dict(record, _id=key))
        else:
            await asyncio.to_thread(ops.saved.update_one, {"_id":key,"uid":uid}, {"$set":record})
        if batch:
            batch.recovery = key

    async def checkpoint(index, state):
        if not direct:
            change = await asyncio.to_thread(ops.saved.update_one, {"_id":key,"uid":uid,"run":run},
                                            {"$set":{f"jobs.{index-1}.state":state}})
            if not change.matched_count:
                raise RuntimeError("Batch checkpoint unavailable.")
    failures = []
    skipped = []
    edit_interval = 15

    async def edit_batch_progress(text, **_kwargs):
        markup = controls(("Cancel All", "cancel")) if direct else None
        await edit_mux_progress(status, text, reply_markup=markup)

    progress_status = SimpleNamespace(edit=edit_batch_progress)
    subtitle_cache = {}
    saved_artwork = None
    for position, (episode, video, subtitle) in enumerate(pairs, 1):
        label = f"{display_filename(episode)} ({position}/{len(pairs)})"
        try:
            timing = Timer("Batch mux")
            video, subtitle = await refresh_pair(client, uid, fingerprint(video), fingerprint(subtitle))
            guard = destination_lock(video[1]) if direct else nullcontext()
            async with guard:
                with tempfile.TemporaryDirectory(prefix="merge-batch-") as temp:
                    if direct:
                        await progress_status.edit(f"{label} · Checking destination history…")
                        media = video[0].video or video[0].document
                        await history.check(client, video[1], media.file_size)
                    folder = Path(temp)
                    await ops.capacity(client, folder, (video[0].video or video[0].document).file_size)
                    video_path = await retry_flood_wait(
                        "batch-download", verified_download, client, video[0], verify_video=True, file_name=str(folder / f"video{Path(video[1]).suffix.lower()}"),
                        progress=stage_progress(progress_status, f"{label} · Downloading video…", unit="bytes", edit_interval=edit_interval),
                    )
                    await progress_status.edit(f"{label} · Downloading subtitles…")
                    subtitle_path = await batch_subtitle(client, subtitle, folder, subtitle_cache)
                    if not video_path or not subtitle_path:
                        raise ValueError("Download failed.")
                    if direct and any(Path(path).stat().st_size > MAX_FILE_BYTES for path in (video_path, subtitle_path)):
                        raise ValueError("Downloaded file exceeds 2 GB.")
                    timing.mark("Source checks + downloads")
                    original = subtitle_path
                    subtitle_path = await prepare(client, uid, mode, video_path, subtitle_path, video[1])
                    timing.mark("Sync")
                    output = folder / suggested_name(video[1])
                    await progress_status.edit(f"{label} · Muxing…")
                    result = await MergeSubNew(
                        video_path, subtitle_path, user.user_id, [video_path, subtitle_path],
                        status=progress_status, output_path=output, track_preset=track_preset, brand_batch=True,
                    )
                    if not result:
                        raise ValueError("Mux failed.")
                    if direct and output.stat().st_size > MAX_FILE_BYTES:
                        raise ValueError("Finished MKV exceeds 2 GB.")
                    timing.mark("Mux + validation")
                    thumbnail = None
                    if direct:
                        thumbnail = await retry_flood_wait("batch-download", owner_thumbnail, client, folder)
                    elif user.thumbnail:
                        try:
                            thumb_path = folder / "thumb.jpg"
                            thumb_id = str(user.thumbnail)
                            if saved_artwork and saved_artwork[0] == thumb_id:
                                await asyncio.to_thread(thumb_path.write_bytes, saved_artwork[1])
                                thumbnail = str(thumb_path)
                            else:
                                thumbnail = await retry_flood_wait(
                                    "batch-download", client.download_media, thumb_id, file_name=str(thumb_path),
                                )
                                if thumbnail and 0 < Path(thumbnail).stat().st_size < 200_000:
                                    saved_artwork = (thumb_id, await asyncio.to_thread(Path(thumbnail).read_bytes))
                        except (OSError, RPCError):
                            thumbnail = None
                            logger.warning("Could not load batch thumbnail.")
                    upload = {
                        "thumb": thumbnail,
                        "caption": mux_caption(output.name),
                        "parse_mode": enums.ParseMode.DISABLED,
                        "progress": stage_progress(progress_status, f"{label} · Uploading MKV…",
                                                   unit="bytes", edit_interval=edit_interval),
                    }
                    if direct:
                        await history.check(client, video[1], output.stat().st_size)
                    await checkpoint(position, "sending")
                    timing.mark("Upload preparation")
                    try:
                        if direct:
                            sent = await paced_send(
                                DESTINATION_CHANNEL_ID, client.send_document, DESTINATION_CHANNEL_ID, str(output),
                                media=True, **upload,
                            )
                        else:
                            sent = await paced_send(status.chat.id, status.reply_document, str(output), media=True, **upload)
                        if not sent:
                            raise ValueError("Telegram did not confirm delivery.")
                        if direct:
                            history.remember(sent)
                        timing.mark("Upload + Telegram waits")
                        await checkpoint(position, "sent")
                        timing.finish()
                        await ops.count(sent=1, synced=int(original != subtitle_path))
                        cleared = ops.temporary_bytes(folder)
                    except Exception:
                        await ops.count(failed=1)
                        await ops.alert(client, "Batch upload unconfirmed. Check delivery before retry.")
                        logger.exception("Batch upload was not confirmed for %s", video[1])
                        failures.append(f"Check the destination before retrying · {display_filename(video[1])[:180]}")
                        continue
                await ops.count(freed=cleared)
        except ReviewRequired as exc:
            failures.append(f"{display_filename(video[1])[:140]} · {exc}")
            await ops.count(held=1)
        except Duplicate as duplicate:
            await ops.count(duplicates=1)
            skipped.append(f"Existing post {duplicate} · {display_filename(video[1])[:180]}")
        except Exception as exc:
            await ops.count(failed=1)
            detail = str(exc)[:200] if isinstance(exc, MuxIntegrityError) else type(exc).__name__
            await ops.alert(client, f"Batch download or mux failed · {detail}")
            logger.exception("Batch episode failed (%s)", episode)
            reason = f" · {exc}" if isinstance(exc, MuxIntegrityError) else ""
            if track_preset and isinstance(exc, ValueError) and not reason:
                reason = " · Check preset compatibility and track layout."
            failures.append(display_filename(video[1])[:180] + reason)
    if not direct:
        await asyncio.to_thread(ops.saved.delete_one, {"_id":key,"run":run,"jobs.state":{"$nin":["waiting","sending"]}})
    unit = "files"
    await edit_mux_progress(status, f"Batch finished. Sent {len(pairs) - len(failures) - len(skipped)} of {len(pairs)} {unit}. Duplicates skipped: {len(skipped)}.", final=True)
    if skipped:
        await send_summary(status, ["Duplicates skipped", *skipped])
    if failures:
        await send_summary(status, [f"Failed {unit}", *failures])


async def run_direct_batch(client, status, batch, user):
    try:
        await mux_batch(client, status, batch.pairs, user, direct=True, track_preset=batch.track_preset)
    except FloodWait as exc:
        logger.warning("Direct mux batch stopped after Telegram requested a wait of %s seconds.", exc.value)
    except Exception:
        logger.exception("Direct mux batch failed.")
    finally:
        if batches.get(user.user_id) is batch and batch.stage != "cancelling":
            batches.pop(user.user_id)


async def confirm_inferred_seasons(batch, message):
    inferred = {
        item[1]: assume_season_one(item_name(item))
        for _, video, subtitle in batch.pairs
        for item in (video, subtitle)
        if assume_season_one(item_name(item)) != item_name(item)
    }
    if not inferred:
        return False
    batch.stage = "confirm_season"
    await send_summary(message, ["Files interpreted as Season 1", *(
        f"{name[:150]} → {normalized[:150]}" for name, normalized in inferred.items()
    )])
    if batches.get(message.chat.id) is batch and batch.stage == "confirm_season":
        await batch_prompt(batch, message, "confirm_season", "Confirm Season 1 for the files listed above.",
                           [("Confirm Season 1", "confirm_season"), ("Cancel batch", "cancel")])
    return True


async def direct_approval_prompt(batch, message):
    await batch_prompt(batch, message, "approve",
                       f"Tracks · {batch.track_label}\nApprove to mux {len(batch.pairs)} file(s), or send /dmmux approve.",
                       [("Approve batch", "approve"), ("🎛 Track presets", "tracks"), ("Cancel All", "cancel")])


async def direct_batch_action(client, message, user, action):
    batch = batches.get(user.user_id)
    if batch is None or not batch.direct:
        await send_batch_reply(message, "Open a direct batch with /dmmux first.")
        return
    if action == "review" and batch.stage in ("collect", "approve"):
        pairs, issues = await asyncio.to_thread(match_direct_files, tuple(batch.files.values()))
        batch.pairs = pairs
        batch.stage = "reviewing" if pairs else "collect"
        lines = [f"{display_filename(video[1])[:180]} → {display_filename(sub[1])[:180]}" for _, video, sub in pairs]
        if issues:
            lines.extend(["Files that will be skipped", *issues])
        await send_summary(message, lines)
        if batches.get(user.user_id) is batch and batch.stage == "reviewing":
            if not await confirm_inferred_seasons(batch, message):
                await direct_approval_prompt(batch, message)
        elif not pairs:
            await send_batch_reply(message, "No unambiguous video and subtitle pairs yet.")
    elif action == "confirm_season" and batch.stage == "confirm_season":
        batch.stage = "reviewing"
        await direct_approval_prompt(batch, message)
    elif action == "approve" and batch.stage == "confirm_season":
        await send_batch_reply(message, "Tap Confirm Season 1 before approving this batch.")
    elif action == "approve" and batch.stage == "approve":
        batch.stage = "running"
        try:
            status = await send_batch_reply(
                message,
                "Starting batch mux…", reply_markup=controls(("Cancel All", "cancel")),
            )
        except Exception:
            if batches.get(user.user_id) is batch and batch.stage == "running":
                batch.stage = "approve"
            raise
        if batches.get(user.user_id) is batch and batch.stage == "running":
            batch.control = status.id
            batch.task = asyncio.create_task(run_direct_batch(client, status, batch, user))
    else:
        await send_batch_reply(message, "Send /dmmux review before approving, or /dmmuxcancel to stop.")


async def batch_prompt(batch, message, stage, text, buttons):
    prompt = await send_batch_reply(message, text, reply_markup=controls(*buttons), parse_mode=enums.ParseMode.DISABLED)
    if batches.get(message.chat.id) is batch:
        batch.control, batch.stage = prompt.id, stage


async def batch_sample_prompt(batch, message):
    await batch_prompt(batch, message, "choice", "Choose a sample or continue to batch approval.",
                       [("Generate 30-second sample", "sample"), ("Skip sample", "skip"),
                        ("Cancel batch", "cancel")])


async def batch_approval_prompt(batch, message, note):
    await batch_prompt(batch, message, "approve",
                       f"{note}\nTracks · {batch.track_label}\nApprove to mux {len(batch.pairs)} matched file(s).",
                       [("Approve batch", "approve"), ("🎛 Track presets", "tracks"), ("Generate another sample", "sample"),
                        ("Cancel batch", "cancel")])


async def choose_sample_file(batch, message, page):
    page_size = 8
    start = page * page_size
    buttons = [
        (f"{index + 1}. {display_filename(pair[1][1])[:55]}", f"sample_file:{index}")
        for index, pair in enumerate(batch.pairs[start:start + page_size], start)
    ]
    if page:
        buttons.append(("Previous page", f"sample_page:{page - 1}"))
    if start + page_size < len(batch.pairs):
        buttons.append(("Next page", f"sample_page:{page + 1}"))
    buttons.extend([("Back to approval", "skip"), ("Cancel batch", "cancel")])
    await batch_prompt(batch, message, "sample_file", "Choose a video version for the 30-second sample.", buttons)


def display_filename(name):
    # Keep the source fingerprint intact for Telegram refresh and recovery.
    name = clean_site_tag(name)
    return re.sub(r"(?i)(\.(?:mkv|mp4|webm|avi|mov|m4v|srt|ass|ssa|vtt))\1+$", r"\1", name)


def private_review(batch, automatic):
    videos, subtitles, blocked = {}, {}, []
    for item in batch.files.values():
        message, name, is_subtitle = item
        if ((message.video or message.document).file_size or 0) > MAX_FILE_BYTES:
            blocked.append(f"Over 2 GB · {name[:180]}")
            continue
        target = subtitles if is_subtitle else videos
        target[message.id] = {"file_unique_id": getattr(message.video or message.document, "file_unique_id", None),
                              "name": display_filename(name), "item": item, "match_name": item_name(item)}
    for index, (episode, video, _) in enumerate(automatic):
        if video[0].id in videos:
            videos[video[0].id].update(order=index, label=episode)
    selected = {v[0].id: sub[0].id for _, v, sub in automatic
                if v[0].id in videos and sub[0].id in subtitles}
    manual = frozenset()
    if batch.review:
        # Returning to collection must not undo a confirmed correction.
        for vid in batch.review.manual:
            sid = batch.review.selected[vid]
            if vid in videos and sid not in subtitles:
                subtitles[sid] = batch.review.subtitles[sid]
            if vid in videos and sid in subtitles:
                selected[vid] = sid
                manual |= {vid}
    return Review(0, 0, 0, videos, subtitles, selected, {}, blocked, manual, private=True)


def private_markup(review):
    text, rows = review.render()
    return text, InlineKeyboardMarkup([
        [InlineKeyboardButton(label, callback_data=data) for label, data in row]
        for row in rows
    ])


async def start_private_review(batch, status):
    batch.stage = "reviewing"
    try:
        reasons = {}
        automatic, _ = await asyncio.to_thread(match_private_batch, tuple(batch.files.values()), reasons)
        if batches.get(status.chat.id) is not batch:
            return
        review = private_review(batch, automatic)
        await asyncio.to_thread(lambda: review.prepare(direct_mux, load_title_aliases("trymoviesgsllery")))
        if batches.get(status.chat.id) is not batch:
            return
        review.reasons.update(reasons)
        text, markup = private_markup(review)
        prompt = await send_batch_reply(status, text, reply_markup=markup, parse_mode=enums.ParseMode.DISABLED)
        batch.control, batch.review, batch.stage = prompt.id, review, "pairing"
    finally:
        if batch.stage == "reviewing":
            batch.stage = "collect"


@Client.on_callback_query(filters.regex(r"^pbpair:[0-9a-f]{32}:[0-9]{1,2}$"), group=-2)
async def private_pair_callback(client, callback):
    await handle_private_pair(callback, client)
    callback.stop_propagation()


async def resolve_pairs(client, ordered):
    remote = {s["message_id"]: s for _, s in ordered if "item" not in s}
    items = {}
    ids = list(remote)
    for start in range(0, len(ids), 100):
        messages = await retry_flood_wait("batch-download", client.get_messages, "trymoviesgsllery",
                                          ids[start:start + 100])
        for msg in messages:
            if not msg or msg.empty or msg.id not in remote:
                raise ReviewRequired("Subtitle unavailable")
            post = remote[msg.id]
            stored = [msg.id, post["name"], post["file_unique_id"], post["file_size"], post["chat_id"]]
            items[msg.id] = checked_item(msg, post["chat_id"], stored, True)
    if items.keys() != remote.keys():
        raise ReviewRequired("Incomplete subtitle lookup")
    return [(v.get("label", v["name"][:100]), v["item"], s.get("item") or items[s["message_id"]])
            for v, s in ordered]


async def handle_private_pair(callback, client=None):
    account, status = callback.from_user, callback.message
    batch = batches.get(account.id)
    _, token, index = callback.data.split(":")
    if (not status or status.chat.id != account.id or not batch or batch.direct
            or batch.stage != "pairing" or status.id != batch.control or not batch.review
            or token != batch.review.token or int(index) >= len(batch.review.actions)):
        await callback.answer("Use your latest private batch review.", show_alert=True)
        return
    user = UserSettings(account.id, account.first_name)
    if user.banned or (account.id != int(Config.OWNER) and not user.allowed):
        await callback.answer("Batch access is restricted.", show_alert=True)
        return
    choice = batch.review.actions[int(index)]
    action = choice[0]
    batch.stage = "editing"
    try:
        await callback.answer()
        if batches.get(account.id) is not batch:
            return
        if action in ("search", "jump", "global", "attach"):
            await ask_input(status, batch.review, action)
            return
        if action == "cancel":
            batches.pop(account.id)
            await status.edit_text("Private batch cancelled.")
        elif action == "collect":
            await batch_prompt(batch, status, "collect", "Send more videos or subtitles, then review the batch.",
                               [("Review batch", "review"), ("Cancel batch", "cancel")])
        elif action == "approve":
            ordered = sorted(batch.review.pairs, key=lambda pair: pair[0].get("order", len(batch.files)))
            try:
                batch.pairs = await resolve_pairs(client, ordered)
            except (RPCError, ReviewRequired, ValueError):
                await status.reply_text("Could not verify a CB Files subtitle. Check access or change the pair.")
                return
            if batches.get(account.id) is not batch:
                return
            if not await confirm_inferred_seasons(batch, status):
                await batch_sample_prompt(batch, status)
        else:
            if action == "remember":
                if not await asyncio.to_thread(remember_pair, batch.review, choice, account.id):
                    await status.reply_text("Alias could not be saved. Use Confirm pair for this video only.")
                    return
            from plugins.channel_mux import review_move
            updated = await review_move(client, batch.review, choice)
            if action == "check" and account.id == int(Config.OWNER):
                updated.alias = alias_for_pair(updated.videos[updated.video], updated.subtitles[updated.subtitle])
            text, markup = await asyncio.to_thread(private_markup, updated)
            await status.edit_text(text, parse_mode=enums.ParseMode.DISABLED, reply_markup=markup)
            batch.review = updated
    finally:
        if batch.stage in ("editing", "confirm_season") and batch.control == status.id:
            batch.stage = "pairing"


async def batch_callback(client, callback, user):
    status = callback.message
    user_id = callback.from_user.id
    batch = batches.get(user_id)
    if status.chat.id != user_id or batch is None or batch.control != status.id:
        await callback.answer("This batch has expired.", show_alert=True)
        return
    action, _, argument = callback.data.split(":", 1)[1].partition(":")
    if action in ("tracks", "use") and batch.stage == "approve":
        batch.stage = "selecting_tracks"
        try:
            await callback.answer()
            if action == "tracks":
                buttons = [("CineBuddy · keep all", "use:original")]
                buttons.extend((f"Saved preset {i}", f"use:{i}") for i in "123")
                buttons.append(("Back", "use:back"))
                await batch_prompt(batch, status, "approve",
                                   "CineBuddy assigns all track titles. Presets may remove tracks. "
                                   "Files with different layouts will fail safely.", buttons)
                return
            if argument in ("1", "2", "3"):
                settings = (await presets(user_id)).get("slots", {}).get(argument)
                if not settings:
                    raise ValueError("Empty preset. Save settings in the single-file editor first.")
                removed = sum(not row["keep"] for row in settings["tracks"])
                batch.track_preset = settings
                batch.track_label = f"CineBuddy · preset {argument} · {removed} removed per file · matching layouts only"
            elif argument == "c":
                batch.track_preset, batch.track_label = "option_c", "CineBuddy · keep all"
            elif argument == "original":
                batch.track_preset, batch.track_label = None, "CineBuddy · keep all"
            if batches.get(user_id) is batch:
                if batch.direct:
                    await direct_approval_prompt(batch, status)
                else:
                    await batch_approval_prompt(batch, status, "Review the selected settings.")
        except ValueError as exc:
            await send_batch_reply(status, str(exc))
        finally:
            if batch.stage == "selecting_tracks":
                batch.stage = "approve"
        return
    if batch.direct:
        if action == "cancel":
            result = await cancel_direct_batch(user_id)
            await callback.answer()
            await send_batch_reply(status, result)
        else:
            await callback.answer()
            await direct_batch_action(client, status, user, action)
        return
    if action == "cancel" and batch.stage in ("collect", "choice", "approve", "sample_file", "sample_position", "confirm_season"):
        batches.pop(user_id)
        await callback.answer()
        await send_batch_reply(status, "Batch cancelled.")
    elif action == "review" and batch.stage == "collect":
        if not batch.files:
            await callback.answer("Send videos and subtitles first.", show_alert=True)
            return
        await callback.answer()
        if batches.get(user_id) is batch and batch.stage == "collect":
            from plugins.channel_mux import SOURCE, channel_media, subtitle_catalog
            subtitle_catalog.start(client, SOURCE, channel_media)
            await start_private_review(batch, status)
    elif action == "confirm_season" and batch.stage == "confirm_season":
        batch.stage = "reviewing"
        await callback.answer()
        await batch_sample_prompt(batch, status)
    elif (action == "sample" and batch.stage in ("choice", "approve")) or (
        action == "sample_page" and batch.stage == "sample_file"
        and argument.isascii() and argument.isdigit() and int(argument) * 8 < len(batch.pairs)
    ):
        batch.stage = "sampling"
        await callback.answer()
        await choose_sample_file(batch, status, int(argument) if argument else 0)
    elif action == "sample_file" and batch.stage == "sample_file" and (
        argument.isascii() and argument.isdigit() and int(argument) < len(batch.pairs)
    ):
        batch.sample_index = int(argument)
        batch.stage = "sampling"
        await callback.answer()
        await batch_prompt(batch, status, "sample_position",
                           f"Choose a start point for {display_filename(batch.pairs[batch.sample_index][1][1])}.",
                           [("Beginning", "sample_at:beginning"), ("Middle", "sample_at:middle"), ("End", "sample_at:end"),
                            ("Custom start time", "sample_at:custom"), ("Back to approval", "skip"),
                            ("Cancel batch", "cancel")])
    elif action == "skip" and batch.stage in ("choice", "sample_file", "sample_position"):
        batch.stage = "sampling"
        await callback.answer()
        await batch_approval_prompt(batch, status, "Continue when you’re ready.")
    elif action == "sample_at" and batch.stage == "sample_position" and argument in ("beginning", "middle", "end", "custom"):
        batch.stage = "sampling"
        await callback.answer()
        try:
            position = argument
            if position == "custom":
                await send_batch_reply(status, "Send the start time within two minutes, for example 00:12:30.")
                reply = await client.listen(
                    chat_id=status.chat.id, user_id=user_id, filters=filters.text,
                    listener_type=ListenerTypes.MESSAGE, timeout=120,
                )
                position = parse_preview_time(reply.text if reply else "")
            if batches.get(user_id) is not batch:
                return
            batch.task = asyncio.create_task(send_sample(client, status, batch.pairs[batch.sample_index], position))
            result, = await asyncio.gather(batch.task, return_exceptions=True)
            if isinstance(result, Exception):
                raise result
            note = "Sample sent. Check the sync before approving."
        except (OSError, TimeoutError, ValueError, RPCError, ListenerTimeout, ListenerStopped) as exc:
            note = f"Could not create the sample. {exc}"
        if batches.get(user_id) is batch and batch.stage != "cancelling":
            batch.task = None
            await batch_approval_prompt(batch, status, note)
    elif action == "approve" and batch.stage == "approve":
        batch.stage = "running"
        try:
            await callback.answer("Starting batch mux.")
            if batches.get(user_id) is batch and batch.stage == "running":
                batch.task = asyncio.create_task(mux_batch(client, status, batch.pairs, user, track_preset=batch.track_preset))
                result, = await asyncio.gather(batch.task, return_exceptions=True)
                if isinstance(result, Exception):
                    raise result
        finally:
            if batches.get(user_id) is batch and batch.stage != "cancelling":
                batches.pop(user_id)
    else:
        await callback.answer("This batch action is no longer available.", show_alert=True)
