import os
import time

from bot import (
    LOGGER,
    SUBTITLE_EXTENSIONS,
    SUBTITLE_VIDEO_EXTENSIONS,
    delete_all,
    formatDB,
    gDict,
    queueDB,
)
from config import Config
from helpers.manual_preview import cached_video, fallback_path
from helpers.partial_video import PartialVideo
from helpers.mux_integrity import MuxIntegrityError, verified_download
from helpers.display_progress import Progress, edit_mux_progress
from helpers.ffmpeg_helper import MergeSubNew
from helpers.uploader import uploadVideo, mux_thumbnail
from helpers.cine_speed import Timer
from pyrogram import Client
from pyrogram.types import CallbackQuery, Message


async def mergeSub(c: Client, cb: CallbackQuery, new_file_name: str, remove_tracks=(), *, track_preset=None, identities=None):
    vid_list = list()
    timing = Timer("Addsubs")
    await edit_mux_progress(cb.message, "⭕ Processing...")
    video_mess = queueDB.get(cb.from_user.id)["videos"][0]
    list_message_ids = [video_mess, *queueDB.get(cb.from_user.id)["subtitles"]]
    if list_message_ids is None:
        await cb.answer("Queue Empty", show_alert=True)
        await cb.message.delete(True)
        return
    if not os.path.exists(f"downloads/{str(cb.from_user.id)}/"):
        os.makedirs(f"downloads/{str(cb.from_user.id)}/")
    msgs: list[Message] = await c.get_messages(
        chat_id=cb.from_user.id, message_ids=list_message_ids
    )
    messages = {message.id: message for message in msgs}
    if identities is not None:
        current = [(m.id, (m.video or m.document).file_unique_id, (m.video or m.document).file_size)
                   for mid in list_message_ids if (m := messages.get(mid)) and (m.video or m.document)]
        if current != identities:
            await edit_mux_progress(cb.message, "Media changed. Open the track editor again.", final=True)
            return
    all = len(msgs)
    n=1
    for message_id in list_message_ids:
        i = messages[message_id]
        media = i.video or i.document
        if message_id == video_mess:
            cached = cached_video(cb.from_user.id, i)
            if cached:
                await edit_mux_progress(cb.message, "Reusing the verified video download…")
                vid_list.append(cached)
                n += 1
                continue
        await edit_mux_progress(cb.message, f"📥 Starting Download of ... `{media.file_name}`")
        LOGGER.info(f"📥 Starting Download of ... {media.file_name}")
        currentFileNameExt = media.file_name.rsplit(sep=".")[-1].lower()
        if currentFileNameExt in SUBTITLE_VIDEO_EXTENSIONS:
            tmpFileName = f"vid.{currentFileNameExt}"
        elif currentFileNameExt in SUBTITLE_EXTENSIONS:
            tmpFileName = "sub." + currentFileNameExt
        file_dl_path = None
        try:
            c_time = time.time()
            prog = Progress(cb.from_user.id, c, cb.message)
            downloader = c
            if message_id == video_mess:
                downloader = PartialVideo(c, i, fallback_path(cb.from_user.id, i), lambda: not prog.is_cancelled)
            file_dl_path = await verified_download(
                downloader, media, verify_video=currentFileNameExt in SUBTITLE_VIDEO_EXTENSIONS,
                file_name=f"downloads/{str(cb.from_user.id)}/{str(i.id)}/{tmpFileName}",
                progress=prog.progress_for_pyrogram,
                progress_args=(f"🚀 Downloading: `{media.file_name}`", c_time,f"\n**Downloading: {n}/{all}**"),
            )
            n+=1
            if cb.message.id in gDict.get(cb.message.chat.id, ()):
                return
            LOGGER.info(f"Downloaded Sucessfully ... {media.file_name}")
        except Exception as downloadErr:
            LOGGER.warning(f"Failed to download Error: {downloadErr}")
            reason = str(downloadErr) if isinstance(downloadErr, MuxIntegrityError) else "Download verification failed."
            await edit_mux_progress(cb.message, reason, final=True)
            return
        vid_list.append(f"{file_dl_path}")

    timing.mark("Source checks + downloads")
    try:
        subbed_video = await MergeSubNew(
            filePath=vid_list[0],
            subPath=vid_list[1],
            user_id=cb.from_user.id,
            file_list=vid_list,
            remove_tracks=remove_tracks, track_preset=track_preset,
            status=cb.message,
        )
    except (ValueError, OSError, TimeoutError) as error:
        LOGGER.warning("Manual subtitle mux failed: %s", error)
        if track_preset is not None:
            await edit_mux_progress(cb.message, "Could not verify the selected tracks. Review the file and retry.",
                                    final=True)
            return
        subbed_video = None
    _cache = list()
    if subbed_video is None:
        await edit_mux_progress(cb.message, "❌ Failed to add subs video !", final=True)
        await delete_all(root=f"downloads/{str(cb.from_user.id)}")
        queueDB.update({cb.from_user.id: {"videos": [], "subtitles": [], "audios": []}})
        formatDB.update({cb.from_user.id: None})
        return
    LOGGER.info(f"Video muxed for: {cb.from_user.first_name} ")
    timing.mark("Mux + validation")
    file_size = os.path.getsize(subbed_video)
    os.rename(subbed_video, new_file_name)
    merged_video_path = new_file_name
    if file_size > 2044723200 and Config.IS_PREMIUM == False:
        await edit_mux_progress(cb.message,
            f"Video is Larger than 2GB Can't Upload,\n\n Tell {Config.OWNER_USERNAME} to add premium account to get 4GB TG uploads", final=True
        )
        await delete_all(root=f"downloads/{str(cb.from_user.id)}")
        queueDB.update({cb.from_user.id: {"videos": [], "subtitles": [], "audios": []}})
        formatDB.update({cb.from_user.id: None})
        return
    if Config.IS_PREMIUM and file_size > 4241280205:
        await edit_mux_progress(cb.message,
            f"Video is Larger than 4GB Can't Upload,\n\n The file exceeds the Telegram upload limit.", final=True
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
