import asyncio
import os
import time

from bot import (
    LOGGER,
    SUBTITLE_EXTENSIONS,
    UPLOAD_AS_DOC,
    UPLOAD_TO_DRIVE,
    SUBTITLE_VIDEO_EXTENSIONS,
    delete_all,
    formatDB,
    gDict,
    queueDB,
)
from config import Config
from hachoir.metadata import extractMetadata
from hachoir.parser import createParser
from helpers.manual_preview import cached_video, fallback_path
from helpers.partial_video import PartialVideo
from helpers.mux_integrity import MuxIntegrityError, verified_download
from helpers.display_progress import Progress, edit_mux_progress
from helpers.ffmpeg_helper import MergeSubNew, take_screen_shot
from helpers.rclone_upload import rclone_driver, rclone_upload
from helpers.uploader import uploadVideo
from helpers.utils import UserSettings
from PIL import Image
from pyrogram import Client
from pyrogram.errors.exceptions.flood_420 import FloodWait
from pyrogram.errors.rpc_error import UnknownError
from pyrogram.types import CallbackQuery, Message


async def mergeSub(c: Client, cb: CallbackQuery, new_file_name: str, remove_tracks=(), *, track_preset=None, identities=None):
    omess = cb.message.reply_to_message
    vid_list = list()
    await edit_mux_progress(cb.message, "⭕ Processing...")
    duration = 0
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
        await asyncio.sleep(5)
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
            if gDict[cb.message.chat.id] and cb.message.id in gDict[cb.message.chat.id]:
                return
            await edit_mux_progress(cb.message, f"Downloaded Sucessfully ... `{media.file_name}`")
            LOGGER.info(f"Downloaded Sucessfully ... {media.file_name}")
            await asyncio.sleep(5)
        except Exception as downloadErr:
            LOGGER.warning(f"Failed to download Error: {downloadErr}")
            reason = str(downloadErr) if isinstance(downloadErr, MuxIntegrityError) else "Download verification failed."
            await edit_mux_progress(cb.message, reason, final=True)
            return
        vid_list.append(f"{file_dl_path}")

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
        await edit_mux_progress(cb.message, "❌ Failed to add subs video !")
        await delete_all(root=f"downloads/{str(cb.from_user.id)}")
        queueDB.update({cb.from_user.id: {"videos": [], "subtitles": [], "audios": []}})
        formatDB.update({cb.from_user.id: None})
        return
    await edit_mux_progress(cb.message, "✅ Video muxed.")
    LOGGER.info(f"Video muxed for: {cb.from_user.first_name} ")
    await asyncio.sleep(3)
    file_size = os.path.getsize(subbed_video)
    os.rename(subbed_video, new_file_name)
    await edit_mux_progress(cb.message,
        f"🔄 Renaming Video to\n **{new_file_name.rsplit('/',1)[-1]}**"
    )
    await asyncio.sleep(3)
    merged_video_path = new_file_name
    if UPLOAD_TO_DRIVE[f"{cb.from_user.id}"]:
        await rclone_driver(omess, cb, merged_video_path)
        await delete_all(root=f"downloads/{str(cb.from_user.id)}")
        queueDB.update({cb.from_user.id: {"videos": [], "subtitles": [], "audios": []}})
        formatDB.update({cb.from_user.id: None})
        return
    if file_size > 2044723200 and Config.IS_PREMIUM == False:
        await edit_mux_progress(cb.message,
            f"Video is Larger than 2GB Can't Upload,\n\n Tell {Config.OWNER_USERNAME} to add premium account to get 4GB TG uploads"
        )
        await delete_all(root=f"downloads/{str(cb.from_user.id)}")
        queueDB.update({cb.from_user.id: {"videos": [], "subtitles": [], "audios": []}})
        formatDB.update({cb.from_user.id: None})
        return
    if Config.IS_PREMIUM and file_size > 4241280205:
        await edit_mux_progress(cb.message,
            f"Video is Larger than 4GB Can't Upload,\n\n Tell {Config.OWNER_USERNAME} to die with premium account"
        )
        await delete_all(root=f"downloads/{str(cb.from_user.id)}")
        queueDB.update({cb.from_user.id: {"videos": [], "subtitles": [], "audios": []}})
        formatDB.update({cb.from_user.id: None})
        return
    await edit_mux_progress(cb.message, "🎥 Extracting Video Data ...")

    duration = 1
    try:
        metadata = extractMetadata(createParser(merged_video_path))
        if metadata.has("duration"):
            duration = metadata.get("duration").seconds
    except Exception as er:
        await delete_all(root=f"downloads/{str(cb.from_user.id)}")
        queueDB.update({cb.from_user.id: {"videos": [], "subtitles": [], "audios": []}})
        formatDB.update({cb.from_user.id: None})
        await edit_mux_progress(cb.message, "⭕ Merged Video is corrupted")
        return
    try:
        user = UserSettings(cb.from_user.id, cb.from_user.first_name)
        thumb_id = user.thumbnail
        if thumb_id is None:
            raise Exception
        # thumb_id = await database.getThumb(cb.from_user.id)
        video_thumbnail = f"downloads/{str(cb.from_user.id)}_thumb.jpg"
        await c.download_media(message=str(thumb_id), file_name=video_thumbnail)
    except Exception as err:
        LOGGER.info("Generating thumb")
        video_thumbnail = await take_screen_shot(
            merged_video_path, f"downloads/{str(cb.from_user.id)}", (duration / 2)
        )
    width = 1280
    height = 720
    try:
        thumb = extractMetadata(createParser(video_thumbnail))
        height = thumb.get("height")
        width = thumb.get("width")
        img = Image.open(video_thumbnail)
        if width > height:
            img.resize((320, height))
        elif height > width:
            img.resize((width, 320))
        img.save(video_thumbnail)
        Image.open(video_thumbnail).convert("RGB").save(video_thumbnail, "JPEG")
    except:
        await delete_all(root=f"downloads/{str(cb.from_user.id)}")
        queueDB.update({cb.from_user.id: {"videos": [], "subtitles": [], "audios": []}})
        formatDB.update({cb.from_user.id: None})
        await edit_mux_progress(cb.message,
            "⭕ Merged Video is corrupted \n\n<i>Try setting custom thumbnail</i>",
        )
        return
    await uploadVideo(
        c=c,
        cb=cb,
        merged_video_path=merged_video_path,
        width=width,
        height=height,
        duration=duration,
        video_thumbnail=video_thumbnail,
        file_size=os.path.getsize(merged_video_path),
        upload_mode=UPLOAD_AS_DOC[f"{cb.from_user.id}"],
    )
    await cb.message.delete(True)
    await delete_all(root=f"downloads/{str(cb.from_user.id)}")
    queueDB.update({cb.from_user.id: {"videos": [], "subtitles": [], "audios": []}})
    formatDB.update({cb.from_user.id: None})
    return
