import logging
import re
import tempfile
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path

from pyrogram import enums
from pyrogram.errors import RPCError
from pyrogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from __init__ import SUBTITLE_EXTENSIONS, SUBTITLE_VIDEO_EXTENSIONS
from helpers.display_progress import stage_progress
from helpers.ffmpeg_helper import MergeSubNew
from helpers.mux_caption import mux_caption
from helpers.output_name import suggested_name
from helpers.subtitle_preview import PreviewStreamError, subtitle_preview
from helpers.utils import UserSettings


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


def controls(*options):
    return InlineKeyboardMarkup([
        [InlineKeyboardButton(label, callback_data=f"batch:{action}")]
        for label, action in options
    ])


async def start_batch(message):
    user_id = message.from_user.id
    if user_id in batches:
        await message.reply_text("A batch is already open. Use its buttons to continue or cancel.")
        return
    control = await message.reply_text("Send episode videos and matching subtitle files, then tap Review batch.")
    if user_id in batches:
        await control.delete()
        return
    batches[user_id] = Batch(control.id)
    await control.edit_reply_markup(controls(("Review batch", "review"), ("Cancel batch", "cancel")))


async def collect_batch_file(message):
    batch = batches.get(message.from_user.id)
    if batch is None:
        return False
    if batch.stage != "collect":
        await message.reply_text("Finish or cancel the current batch before adding more files.")
        return True
    media = message.video or message.document
    name = (media.file_name or "") if media else ""
    ext = Path(name).suffix.lower().lstrip(".")
    if ext not in SUBTITLE_VIDEO_EXTENSIONS and ext not in SUBTITLE_EXTENSIONS:
        await message.reply_text("Send a supported video, SRT, or ASS file.")
        return True
    batch.files[message.id] = (message, name, ext in SUBTITLE_EXTENSIONS)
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


async def mux_batch(client, status, pairs, user):
    failures = []
    for position, (episode, video, subtitle) in enumerate(pairs, 1):
        label = f"{episode} ({position}/{len(pairs)})"
        try:
            with tempfile.TemporaryDirectory(prefix="merge-batch-") as temp:
                folder = Path(temp)
                video_path = await client.download_media(
                    video[0], file_name=str(folder / f"video{Path(video[1]).suffix.lower()}"),
                    progress=stage_progress(status, f"{label} · Downloading video…", unit="bytes"),
                )
                await status.edit(f"{label} · Downloading subtitles…")
                subtitle_path = await client.download_media(
                    subtitle[0], file_name=str(folder / f"sub{Path(subtitle[1]).suffix.lower()}"),
                )
                if not video_path or not subtitle_path:
                    raise ValueError("Download failed.")
                output = folder / suggested_name(video[1])
                await status.edit(f"{label} · Muxing…")
                result = await MergeSubNew(
                    video_path, subtitle_path, user.user_id, [video_path, subtitle_path],
                    status=status, output_path=output,
                )
                if not result:
                    raise ValueError("Mux failed.")
                thumbnail = None
                if user.thumbnail:
                    try:
                        thumbnail = await client.download_media(str(user.thumbnail), file_name=str(folder / "thumb.jpg"))
                    except (OSError, RPCError):
                        logger.warning("Could not load batch thumbnail.")
                sent = await status.reply_document(
                    str(output), thumb=thumbnail, caption=mux_caption(output.name), parse_mode=enums.ParseMode.DISABLED,
                    progress=stage_progress(status, f"{label} · Uploading MKV…", unit="bytes"),
                )
                if not sent:
                    raise ValueError("Upload failed.")
        except Exception:
            logger.exception("Batch episode failed (%s)", episode)
            failures.append(episode)
    await status.edit(f"Batch finished. Sent {len(pairs) - len(failures)} of {len(pairs)} episodes.")
    if failures:
        await send_summary(status, ["Failed episodes", *failures])


async def batch_callback(client, callback, user):
    status = callback.message
    user_id = callback.from_user.id
    batch = batches.get(user_id)
    if status.chat.id != user_id or batch is None or batch.control != status.id:
        await callback.answer("This batch has expired.", show_alert=True)
        return
    action = callback.data.split(":", 1)[1]
    if action == "cancel" and batch.stage in ("collect", "choice", "approve"):
        batches.pop(user_id)
        await callback.answer()
        await status.edit("Batch cancelled.")
    elif action == "review" and batch.stage == "collect":
        pairs, issues = match_episodes(batch.files.values())
        if not pairs:
            await callback.answer("No unambiguous episode pairs yet.", show_alert=True)
            if issues:
                await send_summary(status, issues)
            return
        batch.pairs, batch.stage = pairs, "reviewing"
        await callback.answer()
        lines = ["Matched episodes"]
        lines.extend(f"{episode} · {video[1][:180]} → {sub[1][:180]}" for episode, video, sub in pairs)
        if issues:
            lines.extend(["", "Files that will be skipped", *issues])
        await send_summary(status, lines)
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
        try:
            await callback.answer("Starting batch mux.")
            await mux_batch(client, status, batch.pairs, user)
        finally:
            batches.pop(user_id, None)
    else:
        await callback.answer("This batch action is no longer available.", show_alert=True)
