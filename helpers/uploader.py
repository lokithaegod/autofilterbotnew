import asyncio
import os
import time

from __init__ import LOGGER
from bot import LOGCHANNEL, userBot
from config import Config
from pyrogram import Client, enums
from pyrogram.types import CallbackQuery, Message

from helpers.display_progress import Progress
from helpers.mux_caption import mux_caption
from helpers.telegram_flood import paced_send


async def uploadVideo(
    c: Client,
    cb: CallbackQuery,
    merged_video_path,
    video_thumbnail,
):
    filename = os.path.basename(merged_video_path)
    # Report your errors in telegram group (@yo_codes).
    if Config.IS_PREMIUM:
        try:
            sent_ = None
            prog = Progress(cb.from_user.id, c, cb.message)
            async with userBot:
                c_time = time.time()
                sent_: Message = await userBot.send_document(
                    chat_id=int(LOGCHANNEL),
                    document=merged_video_path,
                    thumb=video_thumbnail,
                    caption=f"{mux_caption(f'`{filename}`')}\n\nMerged for: <a href='tg://user?id={cb.from_user.id}'>{cb.from_user.first_name}</a>",
                    progress=prog.progress_for_pyrogram,
                    progress_args=(
                        f"Uploading: `{merged_video_path.rsplit('/',1)[-1]}`",
                        c_time,
                    ),
                )
                if sent_ is not None:
                    copied = await paced_send(
                        cb.message.chat.id, c.copy_message, media=True,
                        chat_id=cb.message.chat.id,
                        from_chat_id=sent_.chat.id,
                        message_id=sent_.id,
                        caption=mux_caption(filename),
                        parse_mode=enums.ParseMode.DISABLED,
                    )
                    return bool(copied)
                return False
        except Exception as err:
            LOGGER.warning("Premium document upload failed (%s)", type(err).__name__)
            return False
    else:
        try:
            sent_ = None
            prog = Progress(cb.from_user.id, c, cb.message)
            c_time = time.time()
            sent_: Message = await paced_send(
                cb.message.chat.id, c.send_document, media=True,
                chat_id=cb.message.chat.id,
                document=merged_video_path,
                thumb=video_thumbnail,
                caption=mux_caption(filename),
                parse_mode=enums.ParseMode.DISABLED,
                progress=prog.progress_for_pyrogram,
                progress_args=(
                    f"Uploading: `{merged_video_path.rsplit('/',1)[-1]}`",
                    c_time,
                ),
            )
        except Exception as err:
            LOGGER.warning("Document upload failed (%s)", type(err).__name__)
            return False
        if not sent_:
            return False
        if Config.LOGCHANNEL is not None:
            try:
                media = sent_.video or sent_.document
                await sent_.copy(
                    chat_id=int(LOGCHANNEL),
                    caption=f"{mux_caption(f'`{media.file_name}`')}\n\nMerged for: <a href='tg://user?id={cb.from_user.id}'>{cb.from_user.first_name}</a>",
                )
            except Exception as exc:
                LOGGER.warning("Delivered document but log copy failed (%s)", type(exc).__name__)
        return True


async def mux_thumbnail(client, user, video, folder):
    """Prepare artwork off the event loop. A missing thumbnail need not block delivery."""
    from pathlib import Path
    from helpers.ffmpeg_helper import take_screen_shot
    from helpers.video_thumb import resize
    from helpers.utils import UserSettings
    from helpers.subtitle_preview import media_duration

    dest = Path(folder) / "mux-cover.jpg"
    try:
        settings = await asyncio.to_thread(UserSettings, user.id, user.first_name)
        if settings.thumbnail:
            path = await client.download_media(message=str(settings.thumbnail),
                                               file_name=f"downloads/{user.id}_thumb.jpg")
            if path:
                thumb = await asyncio.to_thread(resize, Path(path), dest)
                if thumb:
                    return thumb
    except Exception as exc:
        LOGGER.warning("Saved thumbnail unavailable (%s)", type(exc).__name__)
    try:
        duration = await media_duration(video)
        path = await take_screen_shot(video, folder, (duration or 1) / 2)
        if path:
            return await asyncio.to_thread(resize, Path(path), dest)
    except Exception as exc:
        LOGGER.warning("Frame thumbnail unavailable (%s)", type(exc).__name__)
    return None


async def uploadFiles(
    c: Client,
    cb: CallbackQuery,
    up_path,
    n,
    all
):
    try:
        sent_ = None
        prog = Progress(cb.from_user.id, c, cb.message)
        c_time = time.time()
        sent_: Message = await c.send_document(
            chat_id=cb.message.chat.id,
            document=up_path,
            caption=up_path.rsplit('/',1)[-1],
            parse_mode=enums.ParseMode.DISABLED,
            progress=prog.progress_for_pyrogram,
            progress_args=(
                f"Uploading: `{up_path.rsplit('/',1)[-1]}`",
                c_time,
                f"\n**Uploading: {n}/{all}**"
            ),
        )
        if sent_ is not None:
            if Config.LOGCHANNEL is not None:
                media = sent_.video or sent_.document
                await sent_.copy(
                    chat_id=int(LOGCHANNEL),
                    caption=f"`{media.file_name}`\n\nExtracted by: <a href='tg://user?id={cb.from_user.id}'>{cb.from_user.first_name}</a>",
                )
    except:
        1    
    1
