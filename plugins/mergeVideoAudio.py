import os
import time

from bot import (AUDIO_EXTENSIONS, LOGGER,
                 VIDEO_EXTENSIONS, delete_all, formatDB, gDict, queueDB)
from config import Config
from helpers.display_progress import Progress, edit_mux_progress
from helpers.ffmpeg_helper import MergeAudio
from helpers.uploader import uploadVideo, mux_thumbnail
from helpers.cine_speed import Timer
from pyrogram import Client
from pyrogram.types import CallbackQuery, Message


async def mergeAudio(c: Client, cb: CallbackQuery, new_file_name: str):
    files_list = []
    timing = Timer("Audio mux")
    await edit_mux_progress(cb.message, "⭕ Processing...")
    video_mess = queueDB.get(cb.from_user.id)["videos"][0]
    list_message_ids = [video_mess, *queueDB[cb.from_user.id]["audios"]]
    if list_message_ids is None:
        await cb.answer("Queue Empty", show_alert=True)
        await cb.message.delete(True)
        return
    if not os.path.exists(f"downloads/{str(cb.from_user.id)}/"):
        os.makedirs(f"downloads/{str(cb.from_user.id)}/")
    all = len(list_message_ids)
    n=1
    msgs: list[Message] = await c.get_messages(
        chat_id=cb.from_user.id, message_ids=list_message_ids
    )
    messages = {m.id: m for m in msgs if m and not m.empty}
    if any(mid not in messages for mid in list_message_ids):
        await edit_mux_progress(cb.message, "Missing audio or video. Check the queue.", final=True)
        return
    for mid in list_message_ids:
        i = messages[mid]
        media = i.video or i.document or i.audio
        await edit_mux_progress(cb.message, f"📥 Starting Download of ... `{media.file_name}`")
        LOGGER.info(f"📥 Starting Download of ... {media.file_name}")
        currentFileNameExt = media.file_name.rsplit(sep=".")[-1].lower()
        if currentFileNameExt in VIDEO_EXTENSIONS:
            tmpFileName = "vid.mkv"
        elif currentFileNameExt in AUDIO_EXTENSIONS:
            tmpFileName = "audio." + currentFileNameExt
        file_dl_path = None
        try:
            c_time = time.time()
            prog = Progress(cb.from_user.id, c, cb.message)
            file_dl_path = await c.download_media(
                message=media,
                file_name=f"downloads/{str(cb.from_user.id)}/{str(i.id)}/{tmpFileName}",
                progress=prog.progress_for_pyrogram,
                progress_args=(f"🚀 Downloading: `{media.file_name}`", c_time, f"\n**Downloading: {n}/{all}**"),
            )
            if not file_dl_path:
                raise ValueError("Download incomplete")
            n+=1
            if cb.message.id in gDict.get(cb.message.chat.id, ()):
                return
            LOGGER.info(f"Downloaded Sucessfully ... {media.file_name}")
        except Exception as exc:
            LOGGER.warning("Download failed (%s)", type(exc).__name__)
            await edit_mux_progress(cb.message, "Download failed. Check the queue and retry.", final=True)
            return
        files_list.append(f"{file_dl_path}")

    timing.mark("Source checks + downloads")
    muxed_video = await MergeAudio(files_list[0], files_list, cb.from_user.id, status=cb.message)
    if muxed_video is None:
        await cb.message.edit("❌ Failed to add audio to video !")
        await delete_all(root=f"downloads/{str(cb.from_user.id)}")
        queueDB.update({cb.from_user.id: {"videos": [], "subtitles": [], "audios": []}})
        formatDB.update({cb.from_user.id: None})
        return
    LOGGER.info(f"Video muxed for: {cb.from_user.first_name} ")
    timing.mark("Mux + validation")
    file_size = os.path.getsize(muxed_video)
    os.rename(muxed_video, new_file_name)
    merged_video_path = new_file_name

    if file_size > 2044723200 and Config.IS_PREMIUM == False:
        await cb.message.edit(
            f"Video is Larger than 2GB Can't Upload,\n\n Tell {Config.OWNER_USERNAME} to add premium account to get 4GB TG uploads"
        )
        await delete_all(root=f"downloads/{str(cb.from_user.id)}")
        queueDB.update({cb.from_user.id: {"videos": [], "subtitles": [], "audios": []}})
        formatDB.update({cb.from_user.id: None})
        return
    if Config.IS_PREMIUM and file_size > 4241280205:
        await cb.message.edit(
            f"Video is Larger than 4GB Can't Upload,\n\n The file exceeds the Telegram upload limit."
        )
        await delete_all(root=f"downloads/{str(cb.from_user.id)}")
        queueDB.update({cb.from_user.id: {"videos": [], "subtitles": [], "audios": []}})
        formatDB.update({cb.from_user.id: None})
        return
    await edit_mux_progress(cb.message, "Preparing Telegram document…")
    video_thumbnail = await mux_thumbnail(c, cb.from_user, merged_video_path, f"downloads/{cb.from_user.id}")
    timing.mark("Upload preparation")
    delivered = await uploadVideo(c, cb, merged_video_path, video_thumbnail)
    if not delivered:
        await edit_mux_progress(cb.message, "Upload unconfirmed. Check Telegram before retrying.", final=True)
        return
    timing.mark("Upload + Telegram waits")
    timing.finish()
    await cb.message.delete(True)
    await delete_all(root=f"downloads/{str(cb.from_user.id)}")
    queueDB.update({cb.from_user.id: {"videos": [], "subtitles": [], "audios": []}})
    formatDB.update({cb.from_user.id: None})
    return
