from helpers.mux_integrity import check_video, MuxIntegrityError
import asyncio
import os
import time

from bot import (LOGGER, delete_all, formatDB,
                 gDict, queueDB)
from config import Config
from hachoir.metadata import extractMetadata
from hachoir.parser import createParser
from helpers.display_progress import Progress, edit_mux_progress
from helpers.ffmpeg_helper import MergeSub, MergeVideo
from helpers.uploader import uploadVideo, mux_thumbnail
from helpers.cine_speed import Timer
from pyrogram import Client
from pyrogram.types import CallbackQuery


async def mergeNow(c: Client, cb: CallbackQuery, new_file_name: str):
    vid_list = list()
    sub_list = list()
    sIndex = 0
    timing = Timer("Video join")
    await edit_mux_progress(cb.message, "⭕ Processing...")
    duration = 0
    list_message_ids = queueDB.get(cb.from_user.id)["videos"]
    list_message_ids.sort()
    list_subtitle_ids = queueDB.get(cb.from_user.id)["subtitles"]
    # list_subtitle_ids.sort()
    LOGGER.info(Config.IS_PREMIUM)
    LOGGER.info(f"Videos: {list_message_ids}")
    LOGGER.info(f"Subs: {list_subtitle_ids}")
    if list_message_ids is None:
        await cb.answer("Queue Empty", show_alert=True)
        await cb.message.delete(True)
        return
    if not os.path.exists(f"downloads/{str(cb.from_user.id)}/"):
        os.makedirs(f"downloads/{str(cb.from_user.id)}/")
    input_ = f"downloads/{str(cb.from_user.id)}/input.txt"
    all = len(list_message_ids)
    n=1
    for i in await c.get_messages(
chat_id=cb.from_user.id, message_ids=list_message_ids ):
        media = i.video or i.document
        await edit_mux_progress(cb.message, f"📥 Starting Download of ... `{media.file_name}`")
        LOGGER.info(f"📥 Starting Download of ... {media.file_name}")
        file_dl_path = None
        sub_dl_path = None
        try:
            c_time = time.time()
            prog = Progress(cb.from_user.id, c, cb.message)
            file_dl_path = await c.download_media(
                message=media,
                file_name=f"downloads/{str(cb.from_user.id)}/{str(i.id)}/vid.mkv",  # fix for filename with single quote(') in name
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
        if list_subtitle_ids[sIndex] is not None:
            a = await c.get_messages(
                chat_id=cb.from_user.id, message_ids=list_subtitle_ids[sIndex]
            )
            sub_dl_path = await c.download_media(
                message=a,
                file_name=f"downloads/{str(cb.from_user.id)}/{str(a.id)}/",
            )
            LOGGER.info("Got sub: %s", a.document.file_name)
            file_dl_path = await MergeSub(file_dl_path, sub_dl_path, cb.from_user.id)
            LOGGER.info("Added subs")
        sIndex += 1

        try:
            metadata = await asyncio.to_thread(lambda: extractMetadata(createParser(file_dl_path)))
            if metadata.has("duration"):
                duration += metadata.get("duration").seconds
            vid_list.append(f"file '{file_dl_path}'")
        except Exception:
            await delete_all(root=f"downloads/{str(cb.from_user.id)}")
            queueDB.update(
                {cb.from_user.id: {"videos": [], "subtitles": [], "audios": []}}
            )
            formatDB.update({cb.from_user.id: None})
            await cb.message.edit("⚠️ Video is corrupted")
            return

    _cache = list()
    for i in range(len(vid_list)):
        if vid_list[i] not in _cache:
            _cache.append(vid_list[i])
    vid_list = _cache
    LOGGER.info(f"Trying to merge videos user {cb.from_user.id}")
    await edit_mux_progress(cb.message, f"🔀 Trying to merge videos ...")
    with open(input_, "w") as _list:
        _list.write("\n".join(vid_list))
    timing.mark("Source checks + downloads")
    merged_video_path = await MergeVideo(
        input_file=input_, user_id=cb.from_user.id, message=cb.message, format_="mkv", duration=duration
    )
    if merged_video_path is None:
        await cb.message.edit("❌ Failed to merge video !")
        await delete_all(root=f"downloads/{str(cb.from_user.id)}")
        queueDB.update({cb.from_user.id: {"videos": [], "subtitles": [], "audios": []}})
        formatDB.update({cb.from_user.id: None})
        return
    try:
        await check_video(merged_video_path)
    except MuxIntegrityError as exc:
        await cb.message.edit(str(exc))
        return
    LOGGER.info(f"Video merged for: {cb.from_user.first_name} ")
    timing.mark("Mux + validation")
    file_size = os.path.getsize(merged_video_path)
    os.rename(merged_video_path, new_file_name)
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
