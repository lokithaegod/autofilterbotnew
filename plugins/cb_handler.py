import asyncio
import os
from pyrogram import filters
from pyrogram.errors import MessageNotModified
from pyrogram.types import (
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
)
from pyromod.types import ListenerTypes
from pyromod.listen import Client

from helpers import database
from helpers.display_progress import stage_progress
from helpers.media_cleanup import media_job
from helpers.subtitle_preview import subtitle_preview
from helpers.utils import UserSettings
from bot import (
    LOGGER,
    UPLOAD_AS_DOC,
    UPLOAD_TO_DRIVE,
    delete_all,
    formatDB,
    gDict,
    queueDB,
    showQueue,
)
from plugins.mergeVideo import mergeNow
from plugins.mergeVideoAudio import mergeAudio
from plugins.mergeVideoSub import mergeSub
from plugins.streams_extractor import streamsExtractor
from plugins.usettings import userSettings


pending_subtitle_previews = {}


def subtitle_queue(user_id):
    queue = queueDB.get(user_id) or {}
    return tuple(queue.get("videos", ())), tuple(queue.get("subtitles", ()))


def subtitle_picker(tracks, removed, page=0):
    start = page * 8
    rows = []
    for number, track in enumerate(tracks[start:start + 8], start + 1):
        index = track["index"]
        tags = track.get("tags", {})
        label = " · ".join(filter(None, (tags.get("language"), tags.get("title")))) or "Unlabeled"
        state = "Remove" if index in removed else "Keep"
        rows.append([InlineKeyboardButton(f"{state} {number} · {label}"[:60],
                                          callback_data=f"subs_toggle:{page}:{index}")])
    navigation = []
    if page:
        navigation.append(InlineKeyboardButton("Previous", callback_data=f"subs_page:{page - 1}"))
    if start + 8 < len(tracks):
        navigation.append(InlineKeyboardButton("Next", callback_data=f"subs_page:{page + 1}"))
    if navigation:
        rows.append(navigation)
    if tracks:
        rows.append([
            InlineKeyboardButton("Keep all", callback_data="subs_keep"),
            InlineKeyboardButton("Remove all", callback_data="subs_remove"),
        ])
    rows.append([
        InlineKeyboardButton("Approve & mux", callback_data="approve_subtitle_mux"),
        InlineKeyboardButton("Cancel", callback_data="cancel"),
    ])
    return InlineKeyboardMarkup(rows)


async def request_subtitle_approval(c, cb, filename):
    user_id = cb.from_user.id
    videos, subtitles = subtitle_queue(user_id)
    if not videos or not subtitles:
        await cb.message.edit("Send a video and at least one subtitle file first.")
        return
    key = (cb.message.chat.id, cb.message.id, user_id)
    if key in pending_subtitle_previews:
        return
    pending_subtitle_previews[key] = None
    try:
        await cb.message.edit("Preparing your 30-second subtitle sample…")
        movie = await c.get_messages(cb.message.chat.id, videos[0])
        tracks = await c.get_messages(cb.message.chat.id, list(subtitles))
        async with subtitle_preview(c, movie, tracks, status=cb.message) as (sample, start, existing):
            if key not in pending_subtitle_previews or subtitle_queue(user_id) != (videos, subtitles):
                pending_subtitle_previews.pop(key, None)
                await cb.message.edit("The queue changed. Start a new preview.")
                return
            progress = stage_progress(cb.message, "Uploading the sample…", unit="bytes")
            await progress(0, sample.stat().st_size)
            await cb.message.reply_document(
                str(sample), progress=progress,
                caption=f"Sample from {start}. Open the MKV and select a subtitle track to check sync.",
            )
        pending_subtitle_previews[key] = (filename, (videos, subtitles), existing, set())
        await cb.message.edit(
            "Watch the sample above. Tap an existing track to toggle Keep or Remove before approving."
            if existing else "Watch the sample above before approving. The original video has no subtitle tracks.",
            reply_markup=subtitle_picker(existing, set()),
        )
    except (ValueError, OSError, TimeoutError) as exc:
        pending_subtitle_previews.pop(key, None)
        await cb.message.edit(f"Could not make the sample. {exc}")


@Client.on_callback_query()
@media_job
async def callback_handler(c: Client, cb: CallbackQuery):
    #     await cb_handler.cb_handler(c, cb)
    # async def cb_handler(c: Client, cb: CallbackQuery):
    if cb.data == "approve_subtitle_mux" or cb.data.startswith("subs_"):
        key = (cb.message.chat.id, cb.message.id, cb.from_user.id)
        request = pending_subtitle_previews.get(key)
        if request is None or subtitle_queue(cb.from_user.id) != request[1]:
            pending_subtitle_previews.pop(key, None)
            await cb.answer("This preview expired or the queue changed. Start the preview again.", show_alert=True)
            return
        filename, _, tracks, removed = request
        if cb.data == "approve_subtitle_mux":
            pending_subtitle_previews.pop(key)
            await cb.answer("Starting the full mux.")
            await mergeSub(c, cb, filename, remove_tracks=tuple(sorted(removed)))
            return
        page = 0
        indices = {track["index"] for track in tracks}
        if cb.data.startswith("subs_toggle:"):
            _, page, index = cb.data.split(":")
            page, index = int(page), int(index)
            if index not in indices:
                return
            removed.symmetric_difference_update({index})
        elif cb.data.startswith("subs_page:"):
            page = int(cb.data.split(":")[1])
        elif cb.data == "subs_keep":
            removed.clear()
        elif cb.data == "subs_remove":
            removed.update(indices)
        await cb.answer()
        try:
            await cb.message.edit_reply_markup(subtitle_picker(tracks, removed, page))
        except MessageNotModified:
            pass
        return
    if cb.data == "merge":
        await cb.message.edit(
            text="Where do you want to upload?",
            reply_markup=InlineKeyboardMarkup(
                [
                    [
                        InlineKeyboardButton(
                            "📤 To Telegram", callback_data="to_telegram"
                        ),
                        InlineKeyboardButton("🌫️ To Drive", callback_data="to_drive"),
                    ],
                    [InlineKeyboardButton("⛔ Cancel ⛔", callback_data="cancel")],
                ]
            ),
        )
        return

    elif cb.data == "to_drive":
        try:
            urc = await database.getUserRcloneConfig(cb.from_user.id)
            await c.download_media(
                message=urc, file_name=f"userdata/{cb.from_user.id}/rclone.conf"
            )
        except Exception:
            await cb.message.reply_text("Rclone not Found, Unable to upload to drive")
        if os.path.exists(f"userdata/{cb.from_user.id}/rclone.conf") is False:
            await cb.message.delete()
            await delete_all(root=f"downloads/{cb.from_user.id}/")
            queueDB.update(
                {cb.from_user.id: {"videos": [], "subtitles": [], "audios": []}}
            )
            formatDB.update({cb.from_user.id: None})
            return
        UPLOAD_TO_DRIVE.update({f"{cb.from_user.id}": True})
        await cb.message.edit(
            text="Okay I'll upload to drive\nDo you want to rename? Default file name is **[@yashoswalyo]_merged.mkv**",
            reply_markup=InlineKeyboardMarkup(
                [
                    [
                        InlineKeyboardButton("👆 Default", callback_data="rename_NO"),
                        InlineKeyboardButton("✍️ Rename", callback_data="rename_YES"),
                    ],
                    [InlineKeyboardButton("⛔ Cancel ⛔", callback_data="cancel")],
                ]
            ),
        )
        return

    elif cb.data == "to_telegram":
        UPLOAD_TO_DRIVE.update({f"{cb.from_user.id}": False})
        await cb.message.edit(
            text="How do yo want to upload file",
            reply_markup=InlineKeyboardMarkup(
                [
                    [
                        InlineKeyboardButton("🎞️ Video", callback_data="video"),
                        InlineKeyboardButton("📁 File", callback_data="document"),
                    ],
                    [InlineKeyboardButton("⛔ Cancel ⛔", callback_data="cancel")],
                ]
            ),
        )
        return

    elif cb.data == "document":
        UPLOAD_AS_DOC.update({f"{cb.from_user.id}": True})
        await cb.message.edit(
            text="Do you want to rename? Default file name is **[@yashoswalyo]_merged.mkv**",
            reply_markup=InlineKeyboardMarkup(
                [
                    [
                        InlineKeyboardButton("👆 Default", callback_data="rename_NO"),
                        InlineKeyboardButton("✍️ Rename", callback_data="rename_YES"),
                    ],
                    [InlineKeyboardButton("⛔ Cancel ⛔", callback_data="cancel")],
                ]
            ),
        )
        return

    elif cb.data == "video":
        UPLOAD_AS_DOC.update({f"{cb.from_user.id}": False})
        await cb.message.edit(
            text="Do you want to rename? Default file name is **[@yashoswalyo]_merged.mkv**",
            reply_markup=InlineKeyboardMarkup(
                [
                    [
                        InlineKeyboardButton("👆 Default", callback_data="rename_NO"),
                        InlineKeyboardButton("✍️ Rename", callback_data="rename_YES"),
                    ],
                    [InlineKeyboardButton("⛔ Cancel ⛔", callback_data="cancel")],
                ]
            ),
        )
        return

    elif cb.data.startswith("rclone_"):
        if "save" in cb.data:
            message_id = cb.message.reply_to_message.document.file_id
            LOGGER.info(message_id)
            await c.download_media(
                message=cb.message.reply_to_message,
                file_name=f"./userdata/{cb.from_user.id}/rclone.conf",
            )
            await database.addUserRcloneConfig(cb, message_id)
        else:
            await cb.message.delete()
        return

    elif cb.data.startswith("rename_"):
        user = UserSettings(cb.from_user.id, cb.from_user.first_name)
        if "YES" in cb.data:
            await cb.message.edit(
                "Current filename: **[@yashoswalyo]_merged.mkv**\n\nSend me new file name without extension: You have 1 minute"
            )
            res: Message = await c.listen(chat_id=cb.message.chat.id, filters=filters.text, listener_type=ListenerTypes.MESSAGE, timeout=120, user_id=cb.from_user.id)
            if res.text:
                new_file_name = f"downloads/{str(cb.from_user.id)}/{res.text}.mkv"
                await res.delete(True)
            if user.merge_mode == 1:
                await mergeNow(c, cb, new_file_name)
            elif user.merge_mode == 2:
                await mergeAudio(c, cb, new_file_name)
            elif user.merge_mode == 3:
                await request_subtitle_approval(c, cb, new_file_name)
            return

        if "NO" in cb.data:
            new_file_name = (
                f"downloads/{str(cb.from_user.id)}/[@yashoswalyo]_merged.mkv"
            )
            if user.merge_mode == 1:
                await mergeNow(c, cb, new_file_name)
            elif user.merge_mode == 2:
                await mergeAudio(c, cb, new_file_name)
            elif user.merge_mode == 3:
                await request_subtitle_approval(c, cb, new_file_name)

    elif cb.data == "cancel":
        pending_subtitle_previews.pop((cb.message.chat.id, cb.message.id, cb.from_user.id), None)
        await delete_all(root=f"downloads/{cb.from_user.id}/")
        queueDB.update({cb.from_user.id: {"videos": [], "subtitles": [], "audios": []}})
        formatDB.update({cb.from_user.id: None})
        await cb.message.edit("Sucessfully Cancelled")
        await asyncio.sleep(5)
        await cb.message.delete(True)
        return

    elif cb.data.startswith("gUPcancel"):
        cmf = cb.data.split("/")
        chat_id, mes_id, from_usr = cmf[1], cmf[2], cmf[3]
        if int(cb.from_user.id) == int(from_usr):
            await c.answer_callback_query(
                cb.id, text="Going to Cancel . . . 🛠", show_alert=False
            )
            gDict[int(chat_id)].append(int(mes_id))
        else:
            await c.answer_callback_query(
                callback_query_id=cb.id,
                text="⚠️ Opps ⚠️ \n I Got a False Visitor 🚸 !! \n\n 📛 Stay At Your Limits !!📛",
                show_alert=True,
                cache_time=0,
            )
        await delete_all(root=f"downloads/{cb.from_user.id}/")
        queueDB.update({cb.from_user.id: {"videos": [], "subtitles": [], "audios": []}})
        formatDB.update({cb.from_user.id: None})
        return

    elif cb.data == "close":
        await cb.message.delete(True)
        try:
            await cb.message.reply_to_message.delete(True)
        except Exception as err:
            pass

    elif cb.data.startswith("showFileName_"):
        message_id = int(cb.data.rsplit("_", 1)[-1])
        LOGGER.info(queueDB.get(cb.from_user.id)["videos"])
        LOGGER.info(queueDB.get(cb.from_user.id)["subtitles"])
        sIndex = queueDB.get(cb.from_user.id)["videos"].index(message_id)
        m = await c.get_messages(chat_id=cb.message.chat.id, message_ids=message_id)
        if queueDB.get(cb.from_user.id)["subtitles"][sIndex] is None:
            try:
                await cb.message.edit(
                    text=f"File Name: {m.video.file_name}",
                    reply_markup=InlineKeyboardMarkup(
                        [
                            [
                                InlineKeyboardButton(
                                    "❌ Remove",
                                    callback_data=f"removeFile_{str(m.id)}",
                                ),
                                InlineKeyboardButton(
                                    "📜 Add Subtitle",
                                    callback_data=f"addSub_{str(sIndex)}",
                                ),
                            ],
                            [InlineKeyboardButton("🔙 Back", callback_data="back")],
                        ]
                    ),
                )
            except Exception:
                await cb.message.edit(
                    text=f"File Name: {m.document.file_name}",
                    reply_markup=InlineKeyboardMarkup(
                        [
                            [
                                InlineKeyboardButton(
                                    "❌ Remove",
                                    callback_data=f"removeFile_{str(m.id)}",
                                ),
                                InlineKeyboardButton(
                                    "📜 Add Subtitle",
                                    callback_data=f"addSub_{str(sIndex)}",
                                ),
                            ],
                            [InlineKeyboardButton("🔙 Back", callback_data="back")],
                        ]
                    ),
                )
            return
        else:
            sMessId = queueDB.get(cb.from_user.id)["subtitles"][sIndex]
            s = await c.get_messages(chat_id=cb.message.chat.id, message_ids=sMessId)
            try:
                await cb.message.edit(
                    text=f"File Name: {m.video.file_name}\n\nSubtitles: {s.document.file_name}",
                    reply_markup=InlineKeyboardMarkup(
                        [
                            [
                                InlineKeyboardButton(
                                    "❌ Remove File",
                                    callback_data=f"removeFile_{str(m.id)}",
                                ),
                                InlineKeyboardButton(
                                    "❌ Remove Subtitle",
                                    callback_data=f"removeSub_{str(sIndex)}",
                                ),
                            ],
                            [InlineKeyboardButton("🔙 Back", callback_data="back")],
                        ]
                    ),
                )
            except Exception:
                await cb.message.edit(
                    text=f"File Name: {m.document.file_name}\n\nSubtitles: {s.document.file_name}",
                    reply_markup=InlineKeyboardMarkup(
                        [
                            [
                                InlineKeyboardButton(
                                    "❌ Remove File",
                                    callback_data=f"removeFile_{str(m.id)}",
                                ),
                                InlineKeyboardButton(
                                    "❌ Remove Subtitle",
                                    callback_data=f"removeSub_{str(sIndex)}",
                                ),
                            ],
                            [InlineKeyboardButton("🔙 Back", callback_data="back")],
                        ]
                    ),
                )
            return

    elif cb.data.startswith("addSub_"):
        sIndex = int(cb.data.split(sep="_")[1])
        vMessId = queueDB.get(cb.from_user.id)["videos"][sIndex]
        rmess = await cb.message.edit(
            text=f"Send me a subtitle file, you have 1 minute",
            reply_markup=InlineKeyboardMarkup(
                [
                    [
                        InlineKeyboardButton(
                            "🔙 Back", callback_data=f"showFileName_{vMessId}"
                        )
                    ]
                ]
            ),
        )
        subs: Message = await c.listen(
            chat_id=cb.message.chat.id, filters=filters.document, listener_type=ListenerTypes.MESSAGE, timeout=120, user_id=cb.from_user.id
        )
        if subs is not None:
            media = subs.document or subs.video
            if media.file_name.rsplit(".")[-1] not in "srt":
                await subs.reply_text(
                    text=f"Please go back first",
                    reply_markup=InlineKeyboardMarkup(
                        [
                            [
                                InlineKeyboardButton(
                                    "🔙 Back", callback_data=f"showFileName_{vMessId}"
                                )
                            ]
                        ]
                    ),
                    quote=True,
                )
                return
            queueDB.get(cb.from_user.id)["subtitles"][sIndex] = subs.id
            await subs.reply_text(
                f"Added {subs.document.file_name}",
                reply_markup=InlineKeyboardMarkup(
                    [
                        [
                            InlineKeyboardButton(
                                "🔙 Back", callback_data=f"showFileName_{vMessId}"
                            )
                        ]
                    ]
                ),
                quote=True,
            )
            await rmess.delete(True)
            LOGGER.info("Added sub to list")
        return

    elif cb.data.startswith("removeSub_"):
        sIndex = int(cb.data.rsplit("_")[-1])
        vMessId = queueDB.get(cb.from_user.id)["videos"][sIndex]
        queueDB.get(cb.from_user.id)["subtitles"][sIndex] = None
        await cb.message.edit(
            text=f"Subtitle Removed Now go back or send next video",
            reply_markup=InlineKeyboardMarkup(
                [
                    [
                        InlineKeyboardButton(
                            "🔙 Back", callback_data=f"showFileName_{vMessId}"
                        )
                    ]
                ]
            ),
        )
        LOGGER.info("Sub removed from list")
        return

    elif cb.data == "back":
        await showQueue(c, cb)
        return

    elif cb.data.startswith("removeFile_"):
        sIndex = queueDB.get(cb.from_user.id)["videos"].index(
            int(cb.data.split("_", 1)[-1])
        )
        queueDB.get(cb.from_user.id)["videos"].remove(int(cb.data.split("_", 1)[-1]))
        await showQueue(c, cb)
        return

    elif cb.data.startswith("ch@ng3M0de_"):
        uid = cb.data.split("_")[1]
        user = UserSettings(int(uid), cb.from_user.first_name)
        mode = int(cb.data.split("_")[2])
        user.merge_mode = mode
        user.set()
        await userSettings(
            cb.message, int(uid), cb.from_user.first_name, cb.from_user.last_name, user
        )
        return

    elif cb.data == "tryotherbutton":
        await cb.answer(text="Try other button → ☛")
        return

    elif cb.data.startswith("setThumbnail_"):
        uid = int(cb.data.split("_")[1])
        if cb.from_user.id != uid or cb.message.chat.id != uid:
            await cb.answer("Open /settings in your private chat with the bot.", show_alert=True)
            return
        user = UserSettings(uid, cb.from_user.first_name)
        if not user.allowed or user.banned:
            await cb.answer("You need access to the bot to set a thumbnail.", show_alert=True)
            return
        await cb.answer()
        await cb.message.reply_text(
            "Send an image as a Telegram photo to save it as your upload thumbnail."
        )
        return

    elif cb.data.startswith("toggleEdit_"):
        uid = int(cb.data.split("_")[1])
        user = UserSettings(uid, cb.from_user.first_name)
        user.edit_metadata = False if user.edit_metadata else True
        user.set()
        await userSettings(
            cb.message, uid, cb.from_user.first_name, cb.from_user.last_name, user
        )
        return

    elif cb.data.startswith('extract'):
        edata = cb.data.split('_')[1]
        media_mid = int(cb.data.split('_')[2])
        try:
            if edata == 'audio':
                LOGGER.info('audio')
                await streamsExtractor(c, cb, media_mid, exAudios=True)
            elif edata == 'subtitle':
                await streamsExtractor(c, cb, media_mid, exSubs=True)
            elif edata == 'all':
                await streamsExtractor(c, cb, media_mid, exAudios=True, exSubs=True)
        except Exception as e:
            LOGGER.error(e)
