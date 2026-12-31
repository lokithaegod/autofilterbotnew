"""Private reply-to-video clips without permission to fetch the entire movie."""
import asyncio

from pyrogram import Client, filters
from pyrogram.errors import RPCError

from config import Config
from helpers.manual_preview import manual_preview
from helpers.media_cleanup import media_job, run_manual_mux
from helpers.subtitle_preview import parse_preview_time, PreviewStreamError
from helpers.telegram_flood import paced_send
from helpers.utils import UserSettings

active = set()
USAGE = "Reply to a video with /sample, /sample middle, /sample end or /sample 00:15:00."


async def send_clip(client, message, movie, position):
    uid = message.from_user.id
    status = await message.reply_text("Preparing a partial preview…")
    async with manual_preview(client, movie, uid, status, [], position, lambda: uid in active) as (path, start, _):
        await paced_send(uid, message.reply_document, str(path), media=True, caption=f"Sample from {start}")


@Client.on_message(filters.private & filters.command("sample"), group=-83)
@media_job
async def sample_command(client, message):
    await handle_sample(client, message)
    message.stop_propagation()


async def handle_sample(client, message):
    account = message.from_user
    uid = account.id
    if message.chat.id != uid:
        return
    user = await asyncio.to_thread(UserSettings, uid, account.first_name)
    if user.banned or (uid != int(Config.OWNER) and not user.allowed):
        return await message.reply_text("Preview access is restricted.")
    if uid in active:
        return await message.reply_text("A sample is already being prepared.")
    movie = message.reply_to_message
    media = movie and (movie.video or movie.document)
    if (not media or movie.chat.id != uid or len(message.command) > 2 or
            not (movie.video or (media.file_name or "").lower().endswith((".mp4", ".mkv", ".mov", ".webm", ".m4v")))):
        return await message.reply_text(USAGE)
    active.add(uid)
    try:
        position = message.command[1].lower() if len(message.command) == 2 else "beginning"
        if position not in ("beginning", "middle", "end"):
            position = parse_preview_time(position)
        await run_manual_mux(uid, send_clip(client, message, movie, position))
    except PreviewStreamError:
        await message.reply_text("Could not verify a partial sample. Try another timestamp. No full download started.")
    except ValueError as exc:
        await message.reply_text(str(exc)[:220])
    except (TimeoutError, OSError, RPCError) as exc:
        await message.reply_text(f"Sample failed ({type(exc).__name__}). {USAGE}")
    finally:
        active.discard(uid)
