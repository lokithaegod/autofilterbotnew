import asyncio
import logging
import re
import tempfile
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace

from pyrogram import enums
from pyrogram.errors import FloodWait, RPCError
from pyrogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from __init__ import SUBTITLE_EXTENSIONS, SUBTITLE_VIDEO_EXTENSIONS
from helpers.display_progress import stage_progress
from helpers.ffmpeg_helper import MergeSubNew
from helpers.mux_caption import mux_caption
from helpers.output_name import suggested_name
from helpers.subtitle_preview import PreviewStreamError, subtitle_preview
from helpers.utils import UserSettings
from plugins.channel_mux import DESTINATION_CHANNEL_ID, MAX_FILE_BYTES, channel_thumbnail, media_key


logger = logging.getLogger(__name__)
EPISODE = re.compile(r"(?i)(?<![a-z0-9])s(\d{1,3})[ ._-]*e(\d{1,4})(?!\d)")
EPISODE_RANGE = re.compile(r"(?i)e\d{1,4}(?:[ ._]*-?[ ._]*e\d|[ ._]*-\d{1,4}(?![a-z0-9]))")
batches = {}


@dataclass
class Batch:
    control: int
    files: dict = field(default_factory=dict)
    pairs: list = field(default_factory=list)
    stage: str = "collect"
    direct: bool = False
    task: asyncio.Task | None = None


def controls(*options):
    return InlineKeyboardMarkup([
        [InlineKeyboardButton(label, callback_data=f"batch:{action}")]
        for label, action in options
    ])


async def start_batch(message, *, direct=False):
    user_id = message.from_user.id
    if user_id in batches:
        await message.reply_text("A batch is already open. Use its buttons to continue or cancel.")
        return
    instructions = (
        "Send movie or episode videos and their subtitles, then tap Review batch."
        if direct else "Send episode videos and matching subtitle files, then tap Review batch."
    )
    control = await message.reply_text(instructions)
    if user_id in batches:
        await control.delete()
        return
    batches[user_id] = Batch(control.id, direct=direct)
    await control.edit_reply_markup(controls(
        ("Review batch", "review"), ("Cancel All" if direct else "Cancel batch", "cancel"),
    ))


async def cancel_direct_batch(user_id):
    batch = batches.get(user_id)
    if batch is None or not batch.direct:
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
        if not batch.direct:
            await message.reply_text("Finish or cancel the current batch before adding more files.")
        return True
    media = message.video or message.document
    name = (media.file_name or "") if media else ""
    ext = Path(name).suffix.lower().lstrip(".")
    if ext not in SUBTITLE_VIDEO_EXTENSIONS and ext not in SUBTITLE_EXTENSIONS:
        await message.reply_text("Send a supported video, SRT, or ASS file.")
        return True
    identity = (media.file_unique_id or message.id) if batch.direct else message.id
    batch.files.setdefault(identity, (message, name, ext in SUBTITLE_EXTENSIONS))
    if not batch.direct:
        await message.reply_text(f"Added to batch ({len(batch.files)} files).")
    return True


def match_episodes(files):
    groups = defaultdict(lambda: ([], []))
    issues = []
    for item in files:
        _, name, is_subtitle = item
        matches = EPISODE.findall(name)
        if len(matches) != 1 or EPISODE_RANGE.search(name):
            issues.append(f"Missing or ambiguous episode number · {name[:140]}")
            continue
        season, episode = map(int, matches[0])
        groups[season, episode][is_subtitle].append(item)
    pairs = []
    for (season, episode), (videos, subtitles) in sorted(groups.items()):
        label = f"S{season:02d}E{episode:02d}"
        if len(videos) == len(subtitles) == 1:
            pairs.append((label, videos[0], subtitles[0]))
        else:
            issues.append(f"{label} · {len(videos)} video(s), {len(subtitles)} subtitle file(s)")
    return pairs, issues


def match_direct_files(files):
    groups = defaultdict(lambda: ([], []))
    issues = []
    for item in files:
        message, name, is_subtitle = item
        media = message.video or message.document
        key = media_key(name, is_subtitle)
        if (media.file_size or 0) > MAX_FILE_BYTES:
            issues.append(f"Over 2 GB · {name[:180]}")
        elif key is None:
            issues.append(f"Missing title, year, or episode number · {name[:180]}")
        else:
            groups[key][is_subtitle].append(item)
    pairs = []
    for videos, subtitles in groups.values():
        if videos and len(subtitles) == 1:
            pairs.extend((video[1][:100], video, subtitles[0]) for video in videos)
        else:
            reason = "No matching video" if not videos else "No subtitle" if not subtitles else "Multiple subtitle matches"
            issues.extend(f"{reason} · {item[1][:180]}" for item in [*videos, *subtitles])
    return pairs, issues


async def send_summary(message, lines):
    chunk = ""
    for line in lines:
        if len(chunk) + len(line) > 3500:
            await message.reply_text(chunk, parse_mode=enums.ParseMode.DISABLED)
            chunk = ""
        chunk += line + "\n"
    if chunk:
        await message.reply_text(chunk, parse_mode=enums.ParseMode.DISABLED)


async def send_sample(client, status, pair):
    episode, video, subtitle = pair
    for attempt in range(2):
        try:
            async with subtitle_preview(client, video[0], [subtitle[0]], status=status) as (sample, start, _):
                await status.reply_document(
                    str(sample), caption=f"{episode} sample from {start}",
                    progress=stage_progress(status, "Uploading the batch sample…", unit="bytes"),
                )
            return
        except PreviewStreamError:
            if attempt:
                raise
            await status.edit("The video stream ended early. Retrying the batch sample…")


async def mux_batch(client, status, pairs, user, *, direct=False):
    failures = []
    edit_interval = 15 if direct else 3

    async def edit_direct_progress(text, **_kwargs):
        await status.edit(text, reply_markup=controls(("Cancel All", "cancel")))

    progress_status = SimpleNamespace(edit=edit_direct_progress) if direct else status
    for position, (episode, video, subtitle) in enumerate(pairs, 1):
        label = f"{episode} ({position}/{len(pairs)})"
        try:
            with tempfile.TemporaryDirectory(prefix="merge-batch-") as temp:
                folder = Path(temp)
                video_path = await client.download_media(
                    video[0], file_name=str(folder / f"video{Path(video[1]).suffix.lower()}"),
                    progress=stage_progress(progress_status, f"{label} · Downloading video…", unit="bytes", edit_interval=edit_interval),
                )
                await progress_status.edit(f"{label} · Downloading subtitles…")
                subtitle_path = await client.download_media(
                    subtitle[0], file_name=str(folder / f"sub{Path(subtitle[1]).suffix.lower()}"),
                )
                if not video_path or not subtitle_path:
                    raise ValueError("Download failed.")
                if direct and any(Path(path).stat().st_size > MAX_FILE_BYTES for path in (video_path, subtitle_path)):
                    raise ValueError("Downloaded file exceeds 2 GB.")
                output = folder / suggested_name(video[1])
                await progress_status.edit(f"{label} · Muxing…")
                result = await MergeSubNew(
                    video_path, subtitle_path, user.user_id, [video_path, subtitle_path],
                    status=progress_status, output_path=output,
                )
                if not result:
                    raise ValueError("Mux failed.")
                if direct and output.stat().st_size > MAX_FILE_BYTES:
                    raise ValueError("Finished MKV exceeds 2 GB.")
                thumbnail = None
                if direct:
                    thumbnail = await channel_thumbnail(client, folder)
                elif user.thumbnail:
                    try:
                        thumbnail = await client.download_media(str(user.thumbnail), file_name=str(folder / "thumb.jpg"))
                    except (OSError, RPCError):
                        logger.warning("Could not load batch thumbnail.")
                upload = {
                    "thumb": thumbnail,
                    "caption": mux_caption(output.name),
                    "parse_mode": enums.ParseMode.DISABLED,
                    "progress": stage_progress(progress_status, f"{label} · Uploading MKV…",
                                               unit="bytes", edit_interval=edit_interval),
                }
                if direct:
                    sent = await client.send_document(DESTINATION_CHANNEL_ID, str(output), **upload)
                else:
                    sent = await status.reply_document(str(output), **upload)
                if not sent:
                    raise ValueError("Upload failed.")
        except FloodWait:
            if direct:
                raise
            logger.exception("Batch episode rate limited (%s)", episode)
            failures.append(episode)
        except Exception:
            logger.exception("Batch episode failed (%s)", episode)
            failures.append(episode)
    unit = "files" if direct else "episodes"
    await status.edit(f"Batch finished. Sent {len(pairs) - len(failures)} of {len(pairs)} {unit}.")
    if failures:
        await send_summary(status, [f"Failed {unit}", *failures])


async def run_direct_batch(client, status, batch, user):
    try:
        await mux_batch(client, status, batch.pairs, user, direct=True)
    except FloodWait as exc:
        logger.warning("Direct mux batch stopped after Telegram requested a wait of %s seconds.", exc.value)
    except Exception:
        logger.exception("Direct mux batch failed.")
    finally:
        if batches.get(user.user_id) is batch and batch.stage != "cancelling":
            batches.pop(user.user_id)


async def batch_callback(client, callback, user):
    status = callback.message
    user_id = callback.from_user.id
    batch = batches.get(user_id)
    if status.chat.id != user_id or batch is None or batch.control != status.id:
        await callback.answer("This batch has expired.", show_alert=True)
        return
    action = callback.data.split(":", 1)[1]
    if action == "cancel" and batch.direct:
        result = await cancel_direct_batch(user_id)
        await callback.answer()
        await status.edit(result)
    elif action == "cancel" and batch.stage in ("collect", "choice", "approve"):
        batches.pop(user_id)
        await callback.answer()
        await status.edit("Batch cancelled.")
    elif action == "review" and batch.stage == "collect":
        matcher = match_direct_files if batch.direct else match_episodes
        pairs, issues = matcher(batch.files.values())
        if not pairs:
            await callback.answer("No unambiguous pairs yet.", show_alert=True)
            if issues:
                await send_summary(status, issues)
            return
        batch.pairs, batch.stage = pairs, "reviewing"
        await callback.answer()
        lines = ["Matched files" if batch.direct else "Matched episodes"]
        if batch.direct:
            lines.extend(f"{video[1][:180]} → {sub[1][:180]}" for _, video, sub in pairs)
        else:
            lines.extend(f"{episode} · {video[1][:180]} → {sub[1][:180]}" for episode, video, sub in pairs)
        if issues:
            lines.extend(["", "Files that will be skipped", *issues])
        await send_summary(status, lines)
        if batches.get(user_id) is not batch:
            return
        if batch.direct:
            batch.stage = "approve"
            await status.edit(f"Approve to mux {len(pairs)} file(s) and post them to Muxed files.",
                              reply_markup=controls(("Approve batch", "approve"), ("Cancel All", "cancel")))
            return
        batch.stage = "choice"
        await status.edit("Choose whether to create one sample from the first matched episode.",
                          reply_markup=controls(("Generate one 30-second sample", "sample"),
                                                ("Skip sample", "skip"), ("Cancel batch", "cancel")))
    elif action in ("sample", "skip") and batch.stage == "choice":
        batch.stage = "sampling"
        await callback.answer()
        note = "Sample skipped."
        if action == "sample":
            try:
                await send_sample(client, status, batch.pairs[0])
            except (OSError, TimeoutError, ValueError, RPCError) as exc:
                note = f"Could not create the sample. {exc}"
            else:
                note = "Sample sent. Check the sync before approving."
        batch.stage = "approve"
        await status.edit(f"{note}\nApprove to mux {len(batch.pairs)} matched episode(s).",
                          reply_markup=controls(("Approve batch", "approve"), ("Cancel batch", "cancel")))
    elif action == "approve" and batch.stage == "approve":
        batch.stage = "running"
        if batch.direct:
            await callback.answer("Starting batch mux.")
            await status.edit("Starting batch mux…", reply_markup=controls(("Cancel All", "cancel")))
            if batches.get(user_id) is batch and batch.stage == "running":
                batch.task = asyncio.create_task(run_direct_batch(client, status, batch, user))
            return
        try:
            await callback.answer("Starting batch mux.")
            await mux_batch(client, status, batch.pairs, user)
        finally:
            batches.pop(user_id, None)
    else:
        await callback.answer("This batch action is no longer available.", show_alert=True)
