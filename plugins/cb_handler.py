import asyncio
import time
import weakref
from pyrogram import enums, filters
from pyrogram.errors import RPCError
from pyrogram.types import (
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
)
from pyromod.exceptions import ListenerStopped, ListenerTimeout
from pyromod.types import ListenerTypes
from pyromod.listen import Client

from helpers import database
from helpers.display_progress import edit_mux_progress, stage_progress
from helpers.media_cleanup import media_job, run_manual_mux
from helpers.output_name import output_name, suggested_name
from helpers.subtitle_preview import PreviewStreamError, parse_preview_time
from helpers.partial_video import NeedsApproval
from helpers.manual_preview import manual_preview
from helpers.track_editor import Editor, media_ids
from helpers.track_presets import presets
from helpers.utils import UserSettings
from bot import (
    LOGGER,
    delete_all,
    formatDB,
    gDict,
    queueDB,
    replyDB,
    SUBTITLE_VIDEO_EXTENSIONS,
    showQueue,
)
from plugins.mergeVideo import mergeNow
from plugins.mergeVideoAudio import mergeAudio
from plugins.mergeVideoSub import mergeSub
from plugins.streams_extractor import streamsExtractor
from plugins.usettings import userSettings


pending_subtitle_previews = {}
subtitle_preview_choices = {}
full_download_choices = {}
active_subtitle_muxes = set()


def subtitle_queue(user_id):
    queue = queueDB.get(user_id) or {}
    return tuple(queue.get("videos", ())), tuple(queue.get("subtitles", ()))


def editor_view(editor):
    text, rows = editor.render()
    markup = InlineKeyboardMarkup([
        [InlineKeyboardButton(label, callback_data=data) for label, data in row] for row in rows
    ])
    return text, markup


async def queued_subtitles(client, chat, ids):
    messages = await client.get_messages(chat, list(ids))
    lookup = {m.id: m for m in messages if m}
    if any(mid not in lookup for mid in ids):
        raise ValueError("A subtitle is unavailable. Send it again.")
    return [lookup[mid] for mid in ids]


async def editor_sample(c, cb, editor, current, approved):
    videos, subtitles = editor.queue
    movie = await c.get_messages(cb.from_user.id, videos[0])
    uploads = await queued_subtitles(c, cb.from_user.id, subtitles)
    if media_ids([movie, *uploads]) != editor.identities:
        raise ValueError("Files changed. Start a new review.")
    if not current():
        return
    kept = {t.source for t in editor.plan.group("subtitle", True) if t.source}
    tracks = [m for n, m in enumerate(uploads, 1) if n in kept]
    if not tracks and not editor.listen:
        raise ValueError("Keep a new subtitle for the video preview.")
    await cb.message.edit("Preparing the selected track sample…")
    try:
        async with manual_preview(
            c, movie, cb.from_user.id, cb.message, tracks, editor.position, current,
            approved=approved, audio_index=editor.preview_index, audio_only=editor.listen,
        ) as (sample, start, _):
            if not current():
                return
            if editor.listen:
                await cb.message.reply_audio(str(sample), title=editor.track().title, caption=f"Sample from {start}")
            else:
                await cb.message.reply_document(str(sample), caption=f"Subtitle sample from {start}")
        editor.screen = "track" if editor.selected else "home"
        editor.note = "Sample sent. Review the selected tracks below."
    except PreviewStreamError as exc:
        editor.note = str(exc)
        editor.screen = "positions" if approved else "full"
        editor.expires = time.monotonic() + 600


async def editor_sync(c, cb, editor, current):
    from helpers.sync_session import open_editor_sync
    from helpers.telegram_flood import paced_send

    uid = cb.from_user.id
    videos, subtitles = editor.queue
    movie = await c.get_messages(uid, videos[0])
    uploads = await queued_subtitles(c, uid, subtitles)
    if not current() or media_ids([movie, *uploads]) != editor.identities:
        raise ValueError("Files changed. Reopen Merge Now.")
    candidates = [t.source for t in editor.plan.group("subtitle", True)
                  if t.source and (editor.screen != "track" or t.key == editor.selected)
                  and (uploads[t.source-1].document.file_name or "").lower().endswith(".srt")]
    if not candidates:
        raise ValueError("Keep an uploaded Malayalam SRT to sync.")
    if len(candidates) > 1:
        editor.screen, editor.kind, editor.page = "list", "subtitle", 0
        editor.note = "Choose the Malayalam track, then tap Sync this subtitle."
        return
    source = candidates[0]
    subtitle = uploads[source-1]
    if not 0 < (subtitle.document.file_size or 0) <= 4_000_000:
        raise ValueError("Sync supports SRT files up to 4 MB.")
    original_queue = editor.queue

    async def apply(path):
        if not current() or editor.busy or editor.queue != original_queue:
            return False
        editor.busy = True
        try:
            sent = await paced_send(uid, c.send_document, uid, str(path), media=True)
            if not sent or not sent.document or not current():
                return False
            identity = media_ids([sent])[0]
            queueDB[uid]["subtitles"][source-1] = sent.id
            editor.queue = subtitle_queue(uid)
            editor.identities[source] = identity
            editor.screen, editor.selected = "home", ""
            editor.note = f"Synced · {sent.document.file_name}. Preview or start mux."
            text, markup = editor_view(editor)
            try:
                await cb.message.edit(text, parse_mode=enums.ParseMode.DISABLED, reply_markup=markup)
            except RPCError:
                # The new SRT is queued even if Telegram cannot refresh the menu.
                await cb.message.reply_text("SRT updated. Reopen Merge Now to review it.")
            return True
        finally:
            editor.busy = False

    session = await open_editor_sync(c, uid, cb.message, movie, subtitle, apply)
    if not session:
        return
    editor.sync_session = weakref.ref(session)
    editor.note = "Use the sync menu below. Apply there before starting mux."


async def handle_editor(c, cb):
    user_id = cb.from_user.id
    key = (cb.message.chat.id, cb.message.id, user_id)
    editor = pending_subtitle_previews.get(key)
    parts = cb.data.split(":", 2)
    if (key[0] != user_id or not isinstance(editor, Editor) or editor.busy or
            editor.queue != subtitle_queue(user_id) or user_id in active_subtitle_muxes or
            len(parts) != 3 or parts[1] != str(editor.revision) or parts[2] not in editor.actions):
        await cb.answer("Use the latest track editor or reopen Merge Now.", show_alert=True)
        return
    action = parts[2]
    session = editor.sync_session and editor.sync_session()
    if session and session.current():
        await cb.answer("Apply or close subtitle sync first. Use /subtitle stop to exit.", show_alert=True)
        return
    editor.sync_session = None
    editor.busy = True

    def current():
        return pending_subtitle_previews.get(key) is editor and subtitle_queue(user_id) == editor.queue

    try:
        await cb.answer()
        editor.note = ""
        if not current():
            return
        if action == "cancel":
            pending_subtitle_previews.pop(key, None)
            queueDB[user_id] = {"videos": [], "subtitles": [], "audios": []}
            formatDB[user_id] = None
            await delete_all(root=f"downloads/{user_id}/")
            await cb.message.edit("Track review cancelled.")
            return
        if action == "sync":
            await editor_sync(c, cb, editor, current)
            return
        if action == "mux":
            settings = editor.plan.preset()
            pending_subtitle_previews.pop(key, None)
            active_subtitle_muxes.add(user_id)
            try:
                await run_manual_mux(cb.from_user.id, mergeSub(c, cb, editor.filename, track_preset=settings,
                                              identities=editor.identities))
            finally:
                active_subtitle_muxes.discard(user_id)
            return
        prompts = {
            "file": "Send a new filename.",
            "pattern": "Send a title pattern, e.g. {n} · {language} {format} | @Cine_budd_y.",
            "rename": "Send the new track title (up to 100 characters).",
            "language": "Send a language name or three-letter code, e.g. Malayalam, eng, tam or hin. This changes the label only.",
            "custom": "Send the sample start time, e.g. 00:15:30.",
        }
        text = ""
        if action in prompts:
            await cb.message.edit(prompts[action] + " You have 2 minutes. Send /back to go back.")
            reply = await c.listen(chat_id=user_id, user_id=user_id, filters=filters.text,
                                   listener_type=ListenerTypes.MESSAGE, timeout=120)
            if not current():
                return
            text = (reply.text or "").strip()
            if text == "/back":
                raise ValueError("No changes made.")
        if action in ("save", "delete", "auto"):
            if action == "save":
                value = editor.plan.preset()
            elif action == "auto":
                value = editor.store.get("auto") != editor.slot
            else:
                value = None
            editor.store = await presets(user_id, action, editor.slot, value)
            editor.screen = "presets"
            editor.note = "Preset settings updated."
        elif action in ("full", "retry", "beginning", "middle", "custom"):
            if action == "full" and time.monotonic() >= editor.expires:
                editor.screen = "positions"
                raise ValueError("Approval expired. Choose the position again.")
            if action not in ("retry", "full"):
                editor.position = parse_preview_time(text) if action == "custom" else action
            else:
                editor.screen = "positions"
            await editor_sample(c, cb, editor, current, action == "full")
        else:
            editor.change(action, text)
    except (ListenerStopped, ListenerTimeout, TimeoutError):
        editor.note = "Timed out. Please try again."
    except ValueError as exc:
        editor.note = str(exc)
    except (OSError, RPCError) as exc:
        LOGGER.warning("Track editor error: %s", type(exc).__name__)
        editor.note = "Telegram or the local file was unavailable. Please retry."
    finally:
        try:
            if current():
                old = editor.revision, editor.actions.copy()
                text, markup = editor_view(editor)
                try:
                    await cb.message.edit(text, parse_mode=enums.ParseMode.DISABLED, reply_markup=markup)
                except RPCError:
                    editor.revision, editor.actions = old
                    raise
        finally:
            editor.busy = False


async def proposed_name(c, cb):
    videos, _ = subtitle_queue(cb.from_user.id)
    if videos:
        movie = await c.get_messages(cb.message.chat.id, videos[0])
        media = movie.video or movie.document
        if media and media.file_name:
            return suggested_name(media.file_name)
    return suggested_name("Merged.Video")


async def show_output_name(c, cb):
    name = await proposed_name(c, cb)
    await cb.message.edit(
        f"Proposed filename\n{name}",
        parse_mode=enums.ParseMode.DISABLED,
        reply_markup=InlineKeyboardMarkup([
            [
                InlineKeyboardButton("Use this name", callback_data="rename_NO"),
                InlineKeyboardButton("Rename", callback_data="rename_YES"),
            ],
            [InlineKeyboardButton("Cancel", callback_data="cancel")],
        ]),
    )


def preview_choice_buttons(select_position=False):
    location = (
        [InlineKeyboardButton("Beginning", callback_data="preview_beginning"),
         InlineKeyboardButton("Middle", callback_data="preview_middle"),
         InlineKeyboardButton("End", callback_data="preview_end")]
        if select_position else
        [InlineKeyboardButton("Generate 30-second preview", callback_data="preview_generate")]
    )
    return InlineKeyboardMarkup([
        location,
        *([[InlineKeyboardButton("Custom time", callback_data="preview_custom")]] if select_position else []),
        [InlineKeyboardButton("Skip preview", callback_data="preview_skip"),
         InlineKeyboardButton("Cancel", callback_data="cancel")],
    ])


async def request_subtitle_approval(c, cb):
    user_id = cb.from_user.id
    queue = subtitle_queue(user_id)
    if not all(queue):
        await cb.message.edit("Send a video and at least one subtitle file first.")
        return
    key = (cb.message.chat.id, cb.message.id, user_id)
    if key in pending_subtitle_previews:
        return
    full_download_choices.pop(user_id, None)
    prompt = await cb.message.reply_text(
        "Would you like a 30-second subtitle preview?", reply_markup=preview_choice_buttons(),
    )
    subtitle_preview_choices[(prompt.chat.id, prompt.id, user_id)] = queue


async def prepare_subtitle_approval(c, cb, position):
    user_id = cb.from_user.id
    key = (cb.message.chat.id, cb.message.id, user_id)
    approved = cb.data == "partial_full"
    if cb.data in ("partial_full", "partial_retry", "partial_cancel"):
        choice = full_download_choices.get(user_id)
        if not choice or choice[0] != key or time.monotonic() >= choice[4]:
            await cb.answer("This download choice expired. Tap Merge Now again.", show_alert=True)
            return
        _, queue, position, identity, _ = full_download_choices.pop(user_id)
        if cb.data == "partial_cancel":
            await cb.answer("No full download started.")
            await cb.message.edit("Full download declined. Your queue is unchanged.")
            return
    else:
        queue = subtitle_preview_choices.pop(key, None)
    sampled = position != "skip"
    if queue is None or queue != subtitle_queue(user_id) or key in pending_subtitle_previews:
        await cb.answer("This choice expired or the queue changed. Tap Merge Now again.", show_alert=True)
        return
    full_download_choices.pop(user_id, None)
    pending_subtitle_previews[key] = None
    try:
        await cb.answer()
        if position == "custom":
            await cb.message.reply_text("Send the movie timestamp within 2 minutes, for example 00:42:15.")
            try:
                reply = await c.listen(
                    chat_id=cb.message.chat.id, user_id=user_id,
                    filters=filters.text, listener_type=ListenerTypes.MESSAGE, timeout=120,
                )
            except (TimeoutError, ListenerTimeout, ListenerStopped):
                raise ValueError("No timestamp received. Choose a sample position again.")
            position = parse_preview_time(reply.text if reply else "")
            if key not in pending_subtitle_previews or subtitle_queue(user_id) != queue:
                return
        if not approved:
            await edit_mux_progress(cb.message, "Preparing your 30-second subtitle sample…" if sampled
                                    else "Reading subtitle tracks from part of the video…")
        videos, subtitles = queue
        movie = await c.get_messages(cb.message.chat.id, videos[0])
        media = movie.video or movie.document
        if not media or not media.file_name:
            raise ValueError("The queued video is unavailable.")
        video_identity = (movie.id, media.file_unique_id, media.file_size)
        if approved and video_identity != identity:
            raise ValueError("The video changed. Please review the new file first.")
        filename = f"downloads/{user_id}/{suggested_name(media.file_name)}"
        tracks = await queued_subtitles(c, cb.message.chat.id, subtitles)
        identities = media_ids([movie, *tracks])
        if any(m.video or not m.document or (m.document.file_name or "").lower().rsplit(".", 1)[-1]
               not in ("srt", "mks", "mka", "ass") for m in tracks):
            raise ValueError("A subtitle file changed. Send the files again.")
        catalog = {}

        def current():
            return key in pending_subtitle_previews and subtitle_queue(user_id) == queue

        async with manual_preview(
            c, movie, user_id, cb.message, tracks, position, current, approved=approved, catalog=catalog,
        ) as (sample, start, existing):
            if not current():
                return
            if sampled:
                progress = stage_progress(cb.message, "Uploading the sample…", unit="bytes")
                await progress(0, sample.stat().st_size)
                await cb.message.reply_document(
                    str(sample), progress=progress,
                    caption=f"Sample from {start}. Open the MKV to check the timing. Subtitles appear where there are cues in the selected section.",
                )
        if key not in pending_subtitle_previews or subtitle_queue(user_id) != queue:
            return
        try:
            store = await presets(user_id)
        except ValueError:
            store = {"unavailable": True}
        editor = Editor.create(queue, identities, filename, catalog, store)
        if store.get("unavailable"):
            editor.note = "Presets unavailable. Review all tracks manually."
        if not current():
            return
        text, markup = editor_view(editor)
        prompt = await cb.message.reply_text(text, parse_mode=enums.ParseMode.DISABLED, reply_markup=markup)
        if current():
            for old_key in tuple(pending_subtitle_previews):
                if old_key[2] == user_id and old_key != key:
                    pending_subtitle_previews.pop(old_key, None)
            pending_subtitle_previews[(prompt.chat.id, prompt.id, user_id)] = editor
    except (NeedsApproval, PreviewStreamError) as exc:
        if key in pending_subtitle_previews and subtitle_queue(user_id) == queue:
            if approved:
                await cb.message.reply_text("The downloaded video could not be read. Check the source file.")
                return
            buttons = InlineKeyboardMarkup([
                [InlineKeyboardButton("Download full video", callback_data="partial_full")],
                [InlineKeyboardButton("Retry partial read", callback_data="partial_retry"),
                 InlineKeyboardButton("Cancel", callback_data="partial_cancel")],
            ])
            prompt = await cb.message.reply_text(
                f"{exc}\n{media.file_name[:160]} · {media.file_size / 1_000_000:.1f} MB\n"
                "Download the full video to continue? This choice expires in 10 minutes.",
                parse_mode=enums.ParseMode.DISABLED, reply_markup=buttons,
            )
            if key in pending_subtitle_previews and subtitle_queue(user_id) == queue:
                full_download_choices[user_id] = (
                    (prompt.chat.id, prompt.id, user_id), queue, position, video_identity, time.monotonic() + 600,
                )
    except (ValueError, OSError, TimeoutError) as exc:
        if key in pending_subtitle_previews and subtitle_queue(user_id) == queue:
            stage = "create the sample" if sampled else "read the subtitle tracks"
            prompt = await cb.message.reply_text(
                f"Could not {stage}. {exc}", reply_markup=preview_choice_buttons(select_position=sampled),
            )
            if key in pending_subtitle_previews and subtitle_queue(user_id) == queue:
                subtitle_preview_choices[(prompt.chat.id, prompt.id, user_id)] = queue
    finally:
        if key in pending_subtitle_previews and pending_subtitle_previews[key] is None:
            pending_subtitle_previews.pop(key)


@Client.on_callback_query()
@media_job
async def callback_handler(c: Client, cb: CallbackQuery):
    #     await cb_handler.cb_handler(c, cb)
    # async def cb_handler(c: Client, cb: CallbackQuery):
    if cb.data.startswith("sc:"):
        from config import Config
        from helpers.sync_session import sync_callback

        user = UserSettings(cb.from_user.id, cb.from_user.first_name)
        if user.banned or (cb.from_user.id != int(Config.OWNER) and not user.allowed):
            await cb.answer("You need access to the bot.", show_alert=True)
            return
        await sync_callback(c, cb)
        return
    if cb.data.startswith(("sx:", "extract_subtitle_")):
        from helpers.extract_session import subtitle_callback

        user = UserSettings(cb.from_user.id, cb.from_user.first_name)
        if user.banned or not user.allowed:
            await cb.answer("You need access to the bot.", show_alert=True)
            return
        mid = int(cb.data.split("_")[-1]) if cb.data.startswith("extract_") else None
        await subtitle_callback(c, cb, mid)
        return
    if cb.data.startswith("batch:"):
        from config import Config
        from plugins.batch_subtitles import batch_callback

        user = UserSettings(cb.from_user.id, cb.from_user.first_name)
        if user.banned or (user.user_id != int(Config.OWNER) and not user.allowed):
            await cb.answer("You need access to the bot.", show_alert=True)
            return
        await batch_callback(c, cb, user)
        return
    if cb.data in ("partial_full", "partial_retry", "partial_cancel"):
        await prepare_subtitle_approval(c, cb, None)
        return
    if cb.data == "preview_generate":
        key = (cb.message.chat.id, cb.message.id, cb.from_user.id)
        queue = subtitle_preview_choices.get(key)
        if queue is None or queue != subtitle_queue(cb.from_user.id):
            await cb.answer("This choice expired or the queue changed. Tap Merge Now again.", show_alert=True)
            return
        await cb.answer()
        prompt = await cb.message.reply_text(
            "Where should the 30-second sample start?", reply_markup=preview_choice_buttons(select_position=True),
        )
        if subtitle_preview_choices.get(key) == queue and subtitle_queue(cb.from_user.id) == queue:
            subtitle_preview_choices.pop(key, None)
            subtitle_preview_choices[(prompt.chat.id, prompt.id, cb.from_user.id)] = queue
        return
    if cb.data in ("preview_beginning", "preview_middle", "preview_end", "preview_custom", "preview_skip"):
        await prepare_subtitle_approval(c, cb, position=cb.data.split("_", 1)[1])
        return
    if cb.data.startswith(("replace_sub_video:", "keep_sub_video:")):
        user_id = cb.from_user.id
        if cb.message.chat.id != user_id:
            return
        action, old_id, new_id = cb.data.split(":")
        videos, _ = subtitle_queue(user_id)
        user = UserSettings(user_id, cb.from_user.first_name)
        if user_id in active_subtitle_muxes:
            await cb.answer("The full mux is already running.", show_alert=True)
            return
        if user.merge_mode != 3 or videos != (int(old_id),):
            await cb.answer("The queue changed. Send the video again.", show_alert=True)
            return
        if action == "keep_sub_video":
            await cb.answer("Kept the current video.")
            await cb.message.edit("Kept the current video. Send its subtitles or use its existing merge controls.")
            return
        video = await c.get_messages(user_id, int(new_id))
        media = video.video or video.document
        if not media or (media.file_name or "").rsplit(".", 1)[-1].lower() not in SUBTITLE_VIDEO_EXTENSIONS:
            await cb.answer("Send a supported video again, such as MKV, MP4, WebM, or AVI.", show_alert=True)
            return
        if user_id in active_subtitle_muxes or subtitle_queue(user_id)[0] != videos:
            await cb.answer("The queue changed. Send the video again.", show_alert=True)
            return
        queueDB[user_id]["videos"][:] = [video.id]
        queueDB[user_id]["subtitles"].clear()
        previous = replyDB.get(user_id)
        replyDB[user_id] = cb.message.id
        await cb.answer("Video replaced.")
        if previous and previous != cb.message.id:
            await c.delete_messages(user_id, previous)
        await cb.message.edit(
            f"Video replaced with {media.file_name}. Send the matching subtitles.",
            parse_mode=enums.ParseMode.DISABLED,
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("Cancel", callback_data="cancel")]]),
        )
        return
    if cb.data.startswith("tm:"):
        await handle_editor(c, cb)
        return
    if cb.data == "approve_subtitle_mux" or cb.data.startswith("subs_"):
        await cb.answer("Reopen Merge Now to review your tracks.", show_alert=True)
        return
    # Old keyboards may still exist after an upgrade. Keep the same review
    # and naming steps, with Telegram document delivery for every account.
    if cb.data in ("merge", "to_telegram", "document", "video", "to_drive"):
        if UserSettings(cb.from_user.id, cb.from_user.first_name).merge_mode == 3:
            await request_subtitle_approval(c, cb)
        else:
            await show_output_name(c, cb)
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
                "Send the new filename within 2 minutes."
            )
            try:
                res = await c.listen(
                    chat_id=cb.message.chat.id, user_id=cb.from_user.id,
                    filters=filters.text, listener_type=ListenerTypes.MESSAGE, timeout=120,
                )
                name = output_name(res.text if res else "")
            except (TimeoutError, ListenerTimeout, ListenerStopped, ValueError):
                await show_output_name(c, cb)
                return
            new_file_name = f"downloads/{cb.from_user.id}/{name}"
            if user.merge_mode == 1:
                await run_manual_mux(cb.from_user.id, mergeNow(c, cb, new_file_name))
            elif user.merge_mode == 2:
                await run_manual_mux(cb.from_user.id, mergeAudio(c, cb, new_file_name))
            elif user.merge_mode == 3:
                await request_subtitle_approval(c, cb)
            return

        if "NO" in cb.data:
            new_file_name = (
                f"downloads/{cb.from_user.id}/{await proposed_name(c, cb)}"
            )
            if user.merge_mode == 1:
                await run_manual_mux(cb.from_user.id, mergeNow(c, cb, new_file_name))
            elif user.merge_mode == 2:
                await run_manual_mux(cb.from_user.id, mergeAudio(c, cb, new_file_name))
            elif user.merge_mode == 3:
                await request_subtitle_approval(c, cb)

    elif cb.data == "cancel":
        full_download_choices.pop(cb.from_user.id, None)
        subtitle_preview_choices.pop((cb.message.chat.id, cb.message.id, cb.from_user.id), None)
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
            elif edata == 'all':
                await streamsExtractor(c, cb, media_mid, exAudios=True, exSubs=True)
        except Exception as e:
            LOGGER.error(e)
