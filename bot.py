from dotenv import load_dotenv

load_dotenv(
    "config.env",
    override=True,
)
import asyncio
import tempfile
from pathlib import Path
import os
import shutil
import time

import psutil
import pyromod
from PIL import Image
from pyrogram import Client, filters,enums
from pyrogram.errors import (
    RPCError,
    InputUserDeactivated,
    PeerIdInvalid,
    UserIsBlocked,
)
from pyrogram.types import (
    BotCommand,
    BotCommandScopeAllPrivateChats,
    BotCommandScopeChat,
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
    User,
)

from __init__ import (
    AUDIO_EXTENSIONS,
    BROADCAST_MSG,
    LOGGER,
    MERGE_MODE,
    SUBTITLE_EXTENSIONS,
    SUBTITLE_VIDEO_EXTENSIONS,
    VIDEO_EXTENSIONS,
    bMaker,
    formatDB,
    gDict,
    queueDB,
    replyDB,
)
from config import Config
from helpers import database
from helpers.mux_integrity import probe_media, validate_mux, verified_download
from helpers.display_progress import edit_mux_progress, stage_progress
from helpers.telegram_flood import paced_send, retry_flood_wait
from helpers.media_cleanup import daily_media_cleanup, media_job
from helpers.subtitle_preview import media_command, media_duration
from helpers.utils import UserSettings, get_readable_file_size, get_readable_time

botStartTime = time.time()
parent_id = Config.GDRIVE_FOLDER_ID


MEDIA_COMMANDS = {
    "merge": (1, "Join videos into one file", "Send the videos in order, then tap Merge Now."),
    "addaudio": (2, "Add audio tracks to a video", "Send the video, then the audio tracks. Tap Merge Now."),
    "addsubs": (3, "Add subtitles with a 30-second preview",
                "Send the video, then the subtitle files. Tap Merge Now to get a preview before approving."),
}
BOT_MENU = [
    *[BotCommand(name, description) for name, (_, description, _) in MEDIA_COMMANDS.items()],
    BotCommand("cancel", "Stop my muxes and pause my channel jobs"),
    BotCommand("queue", "Manage channel jobs or restore your batch"),
    BotCommand("syncmode", "Set subtitle synchronization for new approvals"),
    BotCommand("season", "Check collected episodes and subtitles"),
    BotCommand("versions", "Reply to a video to compare destination versions"),
    BotCommand("subtitle", "/subtitle sync for English reference or /subtitle check for FPS"),
    BotCommand("fps", "Reply to a video to check its frame rate"),
    BotCommand("sample", "Reply to a video for a 30-second clip, e.g. /sample 00:15:00"),
    BotCommand("batchsubs", "Mux movies or episodes with matching subtitles"),
    BotCommand("removesubs", "Reply to a video to remove embedded subtitles"),
    BotCommand("removeaudio", "Reply to a video to remove embedded audio"),
    BotCommand("extract", "Reply to a video to extract audio or subtitles"),
    BotCommand("settings", "Choose a media mode"),
    BotCommand("login", "Sign in with the bot password"),
    BotCommand("help", "Show how to use the bot"),
    BotCommand("start", "Open the bot"),
]


OWNER_MENU = [*BOT_MENU, BotCommand("storehelp", "Catalogue and transfers"), BotCommand("health","Server health"), BotCommand("report","Daily totals"), BotCommand("dmmux", "Mux private batches to Muxed files"),
    BotCommand("channelmux", "Control automatic channel muxing"),
    BotCommand("cancelall", "Stop my muxes"), BotCommand("speed", "Recent processing times"),
    BotCommand("ffmpeg", "Apply stream-copy metadata options")]


class MergeBot(Client):
    def start(self):
        super().start()
        from plugins.channel_mux import channel_mux_worker

        from helpers.operations import monitor
        from helpers.store_monitor import monitor as monitor_catalogue
        from plugins.store_import import auto_worker, daily_worker
        from helpers.store_files import file_worker
        self.store_files_task = self.loop.create_task(file_worker(database.Database.mergebot.store_jobs))
        self.store_daily_task = self.loop.create_task(daily_worker(self))
        self.store_auto_task = self.loop.create_task(auto_worker(self))
        self.catalogue_task = self.loop.create_task(monitor_catalogue(database.Database.mergebot.store_jobs, self, int(Config.OWNER)))
        self.monitor_task = self.loop.create_task(monitor(self))
        self.channel_mux_task = self.loop.create_task(channel_mux_worker(self))
        self.media_cleanup_task = self.loop.create_task(daily_media_cleanup())
        if os.getenv("TORRENT_SERVICE") == "1":
            from plugins.torrent_download import torrent_service_loop

            self.torrent_service_task = self.loop.create_task(torrent_service_loop(self))
        try:
            self.set_bot_commands(BOT_MENU, scope=BotCommandScopeAllPrivateChats())
            self.set_bot_commands(
                OWNER_MENU,
                scope=BotCommandScopeChat(chat_id=int(Config.OWNER)),
            )
        except Exception:
            LOGGER.warning("Could not register the Telegram command menu.")
        try:
            self.send_message(chat_id=int(Config.OWNER), text="<b>Bot Started!</b>")
        except Exception as err:
            LOGGER.error("Boot alert failed! Please start bot in PM")
        return LOGGER.info("Bot Started!")

    def stop(self):
        for name in ("store_daily_task", "store_files_task", "store_auto_task", "catalogue_task", "media_cleanup_task", "channel_mux_task", "monitor_task"):
            task = getattr(self, name, None)
            if task is not None:
                task.cancel()
        torrent_task = getattr(self, "torrent_service_task", None)
        if torrent_task is not None:
            torrent_task.cancel()
            self.loop.run_until_complete(asyncio.gather(torrent_task, return_exceptions=True))
        reader = getattr(self, "history_reader", None)
        if reader is not None and reader.is_connected:
            reader.stop()
        super().stop()
        return LOGGER.info("Bot Stopped")


mergeApp = MergeBot(
    name="merge-bot",
    api_hash=Config.API_HASH,
    api_id=Config.TELEGRAM_API,
    bot_token=Config.BOT_TOKEN,
    workers=300,
    plugins=dict(root="plugins"),
    app_version="5.0+yash-mergebot",
)


if os.path.exists("downloads") == False:
    os.makedirs("downloads")


@mergeApp.on_message(filters.command(["log"]) & filters.user(Config.OWNER_USERNAME))
async def sendLogFile(c: Client, m: Message):
    await m.reply_document(document="./mergebotlog.txt")
    return


@mergeApp.on_message(filters.command(["login"]) & filters.private)
async def loginHandler(c: Client, m: Message):
    user = UserSettings(m.from_user.id, m.from_user.first_name)
    if user.banned:
        await m.reply_text(text=f"**Banned User Detected!**\n  🛡️ Unfortunately you can't use me\n\nContact: 🈲 @{Config.OWNER_USERNAME}", quote=True)
        return
    if user.user_id == int(Config.OWNER):
        user.allowed = True
    if user.allowed:
        await m.reply_text(text=f"**Dont Spam**\n  ⚡ You can use me!!", quote=True)
    else:
        try:
            passwd = m.text.split(" ", 1)[1]
        except:
            await m.reply_text("**Command:**\n  `/login <password>`\n\n**Usage:**\n  `password`: Get the password from owner",quote=True,parse_mode=enums.parse_mode.ParseMode.MARKDOWN)
        passwd = passwd.strip()
        if passwd == Config.PASSWORD:
            user.allowed = True
            await m.reply_text(
                text=f"**Login passed ✅,**\n  ⚡ Now you can use me!!", quote=True
            )
        else:
            await m.reply_text(
                text=f"**Login failed ❌,**\n  🛡️ Unfortunately you can't use me\n\nContact: 🈲 @{Config.OWNER_USERNAME}",
                quote=True,
            )
    user.set()
    del user
    return


@mergeApp.on_message(filters.command(["stats"]) & filters.private)
async def stats_handler(c: Client, m: Message):
    currentTime = get_readable_time(time.time() - botStartTime)
    total, used, free = shutil.disk_usage(".")
    total = get_readable_file_size(total)
    used = get_readable_file_size(used)
    free = get_readable_file_size(free)
    sent = get_readable_file_size(psutil.net_io_counters().bytes_sent)
    recv = get_readable_file_size(psutil.net_io_counters().bytes_recv)
    cpuUsage = psutil.cpu_percent(interval=0.5)
    memory = psutil.virtual_memory().percent
    disk = psutil.disk_usage("/").percent
    stats = (
        f"<b>╭「 💠 BOT STATISTICS 」</b>\n"
        f"<b>│</b>\n"
        f"<b>├⏳ Bot Uptime : {currentTime}</b>\n"
        f"<b>├💾 Total Disk Space : {total}</b>\n"
        f"<b>├📀 Total Used Space : {used}</b>\n"
        f"<b>├💿 Total Free Space : {free}</b>\n"
        f"<b>├🔺 Total Upload : {sent}</b>\n"
        f"<b>├🔻 Total Download : {recv}</b>\n"
        f"<b>├🖥 CPU : {cpuUsage}%</b>\n"
        f"<b>├⚙️ RAM : {memory}%</b>\n"
        f"<b>╰💿 DISK : {disk}%</b>"
    )
    await m.reply_text(text=stats, quote=True)


@mergeApp.on_message(
    filters.command(["broadcast"])
    & filters.private
    & filters.user(Config.OWNER_USERNAME)
)
async def broadcast_handler(c: Client, m: Message):
    msg = m.reply_to_message
    if msg is None:
        await m.reply_text("Reply to the message you want to broadcast.")
        return
    cursor = await database.broadcast()
    recipients = await asyncio.to_thread(list, cursor)
    recipients = [user for user in recipients if user["_id"] != int(Config.OWNER)]
    total = len(recipients)
    status = await m.reply_text(BROADCAST_MSG.format(total, 0), quote=True)
    success = 0
    for user in recipients:
        uid = user["_id"]
        try:
            await retry_flood_wait("broadcast-copy", msg.copy, chat_id=uid)
        except (InputUserDeactivated, UserIsBlocked, PeerIdInvalid):
            await database.deleteUser(uid)
            LOGGER.info("Removed unavailable broadcast recipient %s.", uid)
        except Exception:
            LOGGER.exception("Broadcast copy failed for recipient %s.", uid)
        else:
            success += 1
        await edit_mux_progress(status, BROADCAST_MSG.format(total, success))
        await asyncio.sleep(3)
    await edit_mux_progress(
        status, BROADCAST_MSG.format(total, success) + f"**Failed: {total - success}**\n\nBroadcast completed.",
        final=True,
    )


@mergeApp.on_message(filters.command(["start"]) & filters.private)
async def start_handler(c: Client, m: Message):
    if m.from_user.id == int(Config.OWNER):
        try:
            await c.set_bot_commands(OWNER_MENU, scope=BotCommandScopeChat(chat_id=m.chat.id))
        except Exception:
            LOGGER.warning("Could not refresh the owner’s Telegram command menu.")
    user = UserSettings(m.from_user.id, m.from_user.first_name)

    if m.from_user.id != int(Config.OWNER):
        if user.allowed is False:
            res = await m.reply_text(
                text=f"Hi **{m.from_user.first_name}**\n\n 🛡️ Unfortunately you can't use me\n\n**Contact: 🈲 @{Config.OWNER_USERNAME}** ",
                quote=True,
            )
            return
    else:
        user.allowed = True
        user.set()
    res = await m.reply_text(
        text=f"Hi **{m.from_user.first_name}**\n\n ⚡ I am a file/video merger bot\n\n😎 I can merge Telegram files!, And upload it to telegram\n\n**Owner: 🈲 @{Config.OWNER_USERNAME}** ",
        quote=True,
    )
    del user


@mergeApp.on_message(filters.command(["fps", "subtitle"]) & filters.private)
@media_job
async def check_subtitle_sync(c: Client, m: Message):
    from helpers.sync_session import sync_command

    user = UserSettings(m.from_user.id, m.from_user.first_name)
    if user.banned or (m.from_user.id != int(Config.OWNER) and not user.allowed):
        await m.reply_text("Use /login first.")
        return
    await sync_command(c, m)


@mergeApp.on_message(filters.command(list(MEDIA_COMMANDS)) & filters.private)
async def select_media_mode(c: Client, m: Message):
    user_id = m.from_user.id
    user = UserSettings(uid=user_id, name=m.from_user.first_name)
    if user_id != int(Config.OWNER) and not user.allowed:
        await m.reply("Use /login with the bot password first.")
        return
    mode, _, instructions = MEDIA_COMMANDS[m.command[0].lower()]
    if mode != user.merge_mode and any((queueDB.get(user_id) or {}).values()):
        await m.reply(
            "Clear the current queue before switching modes, then send the command again.",
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("Clear queue", callback_data="cancel")]]),
        )
        return
    from helpers.sync_session import stop_collecting
    stop_collecting(user_id)
    user.merge_mode = mode
    user.set()
    await m.reply(instructions)


@mergeApp.on_message(filters.command("batchsubs") & filters.private)
async def batch_subtitles_handler(c: Client, m: Message):
    from plugins.batch_subtitles import start_batch

    user = UserSettings(m.from_user.id, m.from_user.first_name)
    if user.banned or (user.user_id != int(Config.OWNER) and not user.allowed):
        await m.reply_text("Use /login with the bot password first.")
        return
    from helpers.sync_session import stop_collecting
    stop_collecting(m.from_user.id)
    await start_batch(m)


@mergeApp.on_message(filters.command(["dmmux", "dmmuxcancel"]) & filters.private)
async def direct_mux_handler(c: Client, m: Message):
    if m.from_user.id != int(Config.OWNER):
        return
    from plugins.batch_subtitles import cancel_direct_batch, direct_batch_action, start_batch

    args = m.command[1:]
    if m.command[0].lower() == "dmmuxcancel" or args == ["cancel"]:
        await m.reply_text(await cancel_direct_batch(m.from_user.id))
    elif args in (["review"], ["approve"]):
        await direct_batch_action(c, m, UserSettings(m.from_user.id, m.from_user.first_name), args[0])
    elif not args:
        from helpers.sync_session import stop_collecting
        stop_collecting(m.from_user.id)
        await start_batch(m, direct=True)
    else:
        await m.reply_text("Use /dmmux, /dmmux review, /dmmux approve, or /dmmuxcancel.")


@mergeApp.on_message(filters.command(["cancelall", "cancel"]) & filters.private)
async def cancel_all_muxes_handler(c: Client, m: Message):
    from helpers.media_cleanup import cancel_manual_muxes
    from plugins.batch_subtitles import cancel_direct_batch
    from plugins.channel_mux import pause_and_stop_channel_mux, can_select_range

    uid = m.from_user.id
    jobs = [cancel_manual_muxes(uid), cancel_direct_batch(uid, any_batch=True)]
    if await asyncio.to_thread(can_select_range, m.from_user):
        jobs.append(pause_and_stop_channel_mux(c, uid))
    await asyncio.gather(*jobs)
    reply = "Only your active muxes were targeted."
    if len(jobs) == 3:
        reply += " Your channel queue is paused. Resume with /channelmux on."
    await m.reply_text(reply)


@mergeApp.on_message(
    (filters.document | filters.video | filters.audio) & filters.private & ~filters.me
)
@media_job
async def files_handler(c: Client, m: Message):
    user_id = m.from_user.id
    user = UserSettings(user_id, m.from_user.first_name)
    if user_id != int(Config.OWNER):
        if user.allowed is False:
            res = await m.reply_text(
                text=f"Hi **{m.from_user.first_name}**\n\n 🛡️ Unfortunately you can't use me\n\n**Contact: 🈲 @{Config.OWNER_USERNAME}** ",
                quote=True,
            )
            return
    from helpers.sync_session import collect
    if not user.banned and await collect(m):
        return
    from plugins.batch_subtitles import collect_batch_file

    if not user.banned and await collect_batch_file(m):
        return
    if user.merge_mode == 4: # extract_mode
        return
    input_ = f"downloads/{str(user_id)}/input.txt"
    if os.path.exists(input_):
        await m.reply_text("Sorry Bro,\nAlready One process in Progress!\nDon't Spam.")
        return
    media = m.video or m.document or m.audio
    if media.file_name is None:
        await m.reply_text("File Not Found")
        return
    currentFileNameExt = media.file_name.rsplit(sep=".")[-1].lower()
    if currentFileNameExt in "conf":
        await m.reply_text(
            text="**💾 Config file found, Do you want to save it?**",
            reply_markup=InlineKeyboardMarkup(
                [
                    [
                        InlineKeyboardButton("✅ Yes", callback_data=f"rclone_save"),
                        InlineKeyboardButton("❌ No", callback_data="rclone_discard"),
                    ]
                ]
            ),
            quote=True,
        )
        return
    # if MERGE_MODE.get(user_id) is None:
    #     userMergeMode = database.getUserMergeSettings(user_id)
    #     if userMergeMode is not None:
    #         MERGE_MODE[user_id] = userMergeMode
    #     else:
    #         database.setUserMergeMode(uid=user_id, mode=1)
    #         MERGE_MODE[user_id] = 1

    if user.merge_mode == 1:

        if queueDB.get(user_id, None) is None:
            formatDB.update({user_id: currentFileNameExt})
        if formatDB.get(
            user_id, None
        ) is not None and currentFileNameExt != formatDB.get(user_id):
            await m.reply_text(
                f"First you sent a {formatDB.get(user_id).upper()} file so now send only that type of file.",
                quote=True,
            )
            return
        if currentFileNameExt not in VIDEO_EXTENSIONS:
            await m.reply_text(
                "This Video Format not Allowed!\nOnly send MP4 or MKV or WEBM.",
                quote=True,
            )
            return
        editable = await m.reply_text("Please Wait ...", quote=True)
        MessageText = "Okay,\nNow Send Me Next Video or Press **Merge Now** Button!"

        if queueDB.get(user_id, None) is None:
            queueDB.update({user_id: {"videos": [], "subtitles": [], "audios": []}})
        if (
            len(queueDB.get(user_id)["videos"]) >= 0
            and len(queueDB.get(user_id)["videos"]) < 10
        ):
            queueDB.get(user_id)["videos"].append(m.id)
            queueDB.get(m.from_user.id)["subtitles"].append(None)

            # LOGGER.info(
            #     queueDB.get(user_id)["videos"], queueDB.get(m.from_user.id)["subtitles"]
            # )

            if len(queueDB.get(user_id)["videos"]) == 1:
                reply_ = await editable.edit(
                    "**Send me some more videos to merge them into single file**",
                    reply_markup=InlineKeyboardMarkup(
                        bMaker.makebuttons(["Cancel"], ["cancel"])
                    ),
                )
                replyDB.update({user_id: reply_.id})
                return
            if queueDB.get(user_id, None)["videos"] is None:
                formatDB.update({user_id: currentFileNameExt})
            if replyDB.get(user_id, None) is not None:
                await c.delete_messages(
                    chat_id=m.chat.id, message_ids=replyDB.get(user_id)
                )
            if len(queueDB.get(user_id)["videos"]) == 10:
                MessageText = "Okay, Now Just Press **Merge Now** Button Plox!"
            markup = await makeButtons(c, m, queueDB)
            reply_ = await editable.edit(
                text=MessageText, reply_markup=InlineKeyboardMarkup(markup)
            )
            replyDB.update({user_id: reply_.id})
        elif len(queueDB.get(user_id)["videos"]) > 10:
            markup = await makeButtons(c, m, queueDB)
            await editable.text(
                "Max 10 videos allowed", reply_markup=InlineKeyboardMarkup(markup)
            )

    elif user.merge_mode == 2:
        editable = await m.reply_text("Please Wait ...", quote=True)
        MessageText = (
            "Okay,\nNow Send Me Some More <u>Audios</u> or Press **Merge Now** Button!"
        )

        if queueDB.get(user_id, None) is None:
            queueDB.update({user_id: {"videos": [], "subtitles": [], "audios": []}})
        if len(queueDB.get(user_id)["videos"]) == 0:
            queueDB.get(user_id)["videos"].append(m.id)
            # if len(queueDB.get(user_id)["videos"])==1:
            reply_ = await editable.edit(
                text="Now, Send all the audios you want to merge",
                reply_markup=InlineKeyboardMarkup(
                    bMaker.makebuttons(["Cancel"], ["cancel"])
                ),
            )
            replyDB.update({user_id: reply_.id})
            return
        elif (
            len(queueDB.get(user_id)["videos"]) >= 1
            and currentFileNameExt in AUDIO_EXTENSIONS
        ):
            queueDB.get(user_id)["audios"].append(m.id)
            if replyDB.get(user_id, None) is not None:
                await c.delete_messages(
                    chat_id=m.chat.id, message_ids=replyDB.get(user_id)
                )
            markup = await makeButtons(c, m, queueDB)

            reply_ = await editable.edit(
                text=MessageText, reply_markup=InlineKeyboardMarkup(markup)
            )
            replyDB.update({user_id: reply_.id})
        else:
            await m.reply("This Filetype is not valid")
            return

    elif user.merge_mode == 3:

        MessageText = "Okay,\nNow Send Me Some More <u>Subtitles</u> or Press **Merge Now** Button!"
        if queueDB.get(user_id, None) is None:
            queueDB.update({user_id: {"videos": [], "subtitles": [], "audios": []}})
        videos = queueDB[user_id]["videos"]
        if not videos:
            if currentFileNameExt not in SUBTITLE_VIDEO_EXTENSIONS:
                await m.reply("Send a video (such as MKV, MP4, or AVI) first, then the subtitle files.")
                return
            videos.append(m.id)
            reply_ = await m.reply_text(
                "Now send the subtitles you want to merge.",
                reply_markup=InlineKeyboardMarkup(bMaker.makebuttons(["Cancel"], ["cancel"])),
                quote=True,
            )
            replyDB[user_id] = reply_.id
            return
        elif currentFileNameExt in SUBTITLE_EXTENSIONS:
            queueDB[user_id]["subtitles"].append(m.id)
            markup = await makeButtons(c, m, queueDB)
            previous_reply = replyDB.get(user_id)
            reply_ = await m.reply_text(MessageText, reply_markup=InlineKeyboardMarkup(markup), quote=True)
            replyDB[user_id] = reply_.id
            if previous_reply is not None:
                try:
                    await c.delete_messages(chat_id=m.chat.id, message_ids=previous_reply)
                except RPCError:
                    LOGGER.debug("Could not remove the previous subtitle controls.", exc_info=True)
        elif currentFileNameExt in SUBTITLE_VIDEO_EXTENSIONS:
            current_id = videos[0]
            current = await c.get_messages(m.chat.id, current_id)
            current_media = current.video or current.document
            current_name = current_media.file_name if current_media else "the previous video"
            await m.reply_text(
                f"Already queued: {current_name}\n\n"
                "Replace it with this video or keep it? Replacing also clears its queued subtitles.",
                parse_mode=enums.ParseMode.DISABLED,
                reply_markup=InlineKeyboardMarkup([[
                    InlineKeyboardButton("Replace video", callback_data=f"replace_sub_video:{current_id}:{m.id}"),
                    InlineKeyboardButton("Keep current video", callback_data=f"keep_sub_video:{current_id}:{m.id}"),
                ]]),
                quote=True,
            )
        else:
            await m.reply("Send a supported subtitle file for the currently queued video.")


@mergeApp.on_message(filters.photo & filters.private & ~filters.me)
@media_job
async def photo_handler(c: Client, m: Message):
    user = UserSettings(m.chat.id, m.from_user.first_name)
    # if m.from_user.id != int(Config.OWNER):
    if not user.allowed:
        res = await m.reply_text(
            text=f"Hi **{m.from_user.first_name}**\n\n 🛡️ Unfortunately you can't use me\n\n**Contact: 🈲 @{Config.OWNER_USERNAME}** ",
            quote=True,
        )
        del user
        return
    thumbnail = m.photo.file_id
    msg = await m.reply_text("Saving Thumbnail. . . .", quote=True)
    user.thumbnail = thumbnail
    user.set()
    # await database.saveThumb(m.from_user.id, thumbnail)
    LOCATION = f"downloads/{m.from_user.id}_thumb.jpg"
    await c.download_media(message=m, file_name=LOCATION)
    await msg.edit_text(text="✅ Custom Thumbnail Saved!")
    del user


track_edits = set()


@mergeApp.on_message(filters.command(["removesubs", "removeaudio", "ffmpeg"]) & filters.private)
@media_job
async def edit_media_tracks(c: Client, m: Message):
    user_id = m.from_user.id
    user = UserSettings(uid=user_id, name=m.from_user.first_name)
    owner = user_id == int(Config.OWNER)
    if user.banned or (not owner and not user.allowed):
        await m.reply("Use /login with the bot password first.")
        return
    command = m.command[0].lower()
    custom = command == "ffmpeg"
    if custom and not owner:
        await m.reply("Only the owner can use /ffmpeg.")
        return
    track_type = "audio" if command == "removeaudio" else "subtitle"
    stream_type = "a" if track_type == "audio" else "s"
    options = ["-map", f"-0:{stream_type}"]
    label = f"Removing embedded {track_type} tracks"
    suffix = f".no-{track_type}"
    if custom:
        options = parse_copy_options(m.command[1:])
        if options is None:
            await m.reply(
                'Reply to an MKV or MP4 with /ffmpeg -metadata "title=New title". '
                'Supported options are -metadata title=… or comment=…, -map_metadata -1, and -map_chapters -1.'
            )
            return
        label, suffix = "Applying stream-copy options", ".custom"
    source = m.reply_to_message
    media = (source.video or source.document) if source else None
    filename = Path(media.file_name or "video.mp4").name if media else ""
    extension = Path(filename).suffix.lower()
    if not media or extension not in (".mkv", ".mp4"):
        await m.reply("Reply to an MKV or MP4 with this command.")
        return
    if not media.file_size or media.file_size > 2_000_000_000:
        await m.reply("Choose a video under 2,000 MB.")
        return
    if user_id in track_edits:
        await m.reply("A media edit is already running.")
        return
    track_edits.add(user_id)
    status = None
    try:
        status = await m.reply("Downloading the video…")
        async with asyncio.timeout(60 * 60):
            with tempfile.TemporaryDirectory(prefix="merge-track-edit-") as directory:
                folder = Path(directory)
                if shutil.disk_usage(folder).free < 2 * media.file_size:
                    await status.edit("There is too little free storage for this video.")
                    return
                download = stage_progress(status, "Downloading the video…", unit="bytes")
                path = await verified_download(
                    c, source, verify_video=True, file_name=str(folder / ("source" + extension)), progress=download,
                )
                original = await probe_media(path)
                if not custom and not any(stream["codec_type"] == track_type for stream in original["streams"]):
                    await status.edit(f"This file has no embedded {track_type} tracks.")
                    return
                output = folder / (Path(filename).stem[:150] + suffix + extension)
                await media_command(
                    "ffmpeg", "-nostdin", "-v", "error", "-xerror", "-i", path, "-map", "0",
                    *options, "-c", "copy", str(output), timeout=900,
                    progress=stage_progress(status, label + "…"), duration=await media_duration(path),
                )
                await validate_mux(
                    path, output, original, preserve_audio=custom or track_type != "audio",
                    minimum_ratio=0.75 if custom else 0,
                    expected_subtitles=[] if command == "removesubs" else None,
                )
                if output.stat().st_size > 2_000_000_000:
                    await status.edit("Finished file exceeds the 2 GB upload limit.")
                    return
                upload = stage_progress(status, "Uploading the verified video…", unit="bytes")
                await paced_send(m.chat.id, m.reply_document, str(output), media=True, progress=upload)
        await status.edit("Done. Verified video uploaded.")
    except (ValueError, OSError, TimeoutError, RPCError) as exc:
        LOGGER.warning("Media edit failed: %s", exc)
        if status:
            await status.edit("Media edit failed. Check the bot log for the processing error.")
    finally:
        track_edits.discard(user_id)


def parse_copy_options(args):
    if not args or len(args) % 2 or len(args) > 12:
        return None
    for option, value in zip(args[::2], args[1::2]):
        if option in ("-map_metadata", "-map_chapters") and value == "-1":
            continue
        key, separator, text = value.partition("=")
        if option != "-metadata" or key not in ("title", "comment") or not separator or len(text) > 200 or not text.isprintable():
            return None
    return args


@mergeApp.on_message(filters.command(["extract"]) & filters.private)
async def media_extracter(c: Client, m: Message):
    user = UserSettings(uid=m.from_user.id, name=m.from_user.first_name)
    if not user.allowed:
        return
    if m.reply_to_message is None:
        await m.reply("Reply to a video with /extract.")
        return
    media = m.reply_to_message.video or m.reply_to_message.document
    if not media or not media.file_name:
        await m.reply("Reply to a video with /extract.")
        return
    mid = m.reply_to_message.id
    markup = bMaker.makebuttons(
        set1=["Audio", "Subtitle", "Cancel"],
        set2=[f"extract_audio_{mid}", f"extract_subtitle_{mid}", "cancel"],
        isCallback=True,
        rows=2,
    )
    await m.reply(
        "Choose which tracks to extract.",
        quote=True,
        reply_markup=InlineKeyboardMarkup(markup),
    )


@mergeApp.on_message(filters.command(["help"]) & filters.private)
async def help_msg(c: Client, m: Message):
    await m.reply_text(
        text="""**Follow These Steps:

1) Send me the custom thumbnail (optional).
2) Send two or more Your Videos Which you want to merge
3) After sending all files select merge options
4) Select the upload mode.
5) Select rename if you want to give custom file name else press default**""",
        quote=True,
        reply_markup=InlineKeyboardMarkup(
            [[InlineKeyboardButton("Close 🔐", callback_data="close")]]
        ),
    )


@mergeApp.on_message(filters.command(["about"]) & filters.private)
async def about_handler(c: Client, m: Message):
    await m.reply_text(
        text="""
**ᴡʜᴀᴛ's ɴᴇᴡ:**
👨‍💻 ʙᴀɴ/ᴜɴʙᴀɴ ᴜsᴇʀs
👨‍💻 ᴇxᴛʀᴀᴄᴛ ᴀʟʟ ᴀᴜᴅɪᴏs ᴀɴᴅ sᴜʙᴛɪᴛʟᴇs ғʀᴏᴍ ᴛᴇʟᴇɢʀᴀᴍ ᴍᴇᴅɪᴀ
👨‍💻 ᴍᴇʀɢᴇ ᴠɪᴅᴇᴏ + ᴀᴜᴅɪᴏ 
👨‍💻 ᴍᴇʀɢᴇ ᴠɪᴅᴇᴏ + sᴜʙᴛɪᴛʟᴇs
👨‍💻 ᴜᴘʟᴏᴀᴅ ᴛᴏ ᴅʀɪᴠᴇ ᴜsɪɴɢ ʏᴏᴜʀ ᴏᴡɴ ʀᴄʟᴏɴᴇ ᴄᴏɴғɪɢ
👨‍💻 ᴍᴇʀɢᴇᴅ ᴠɪᴅᴇᴏ ᴘʀᴇsᴇʀᴠᴇs ᴀʟʟ sᴛʀᴇᴀᴍs ᴏғ ᴛʜᴇ ғɪʀsᴛ ᴠɪᴅᴇᴏ ʏᴏᴜ sᴇɴᴅ (ɪ.ᴇ ᴀʟʟ ᴀᴜᴅɪᴏᴛʀᴀᴄᴋs/sᴜʙᴛɪᴛʟᴇs)
➖➖➖➖➖➖➖➖➖➖➖➖➖
**ғᴇᴀᴛᴜʀᴇs**
🔰 ᴍᴇʀɢᴇ ᴜᴘᴛᴏ 𝟷𝟶 ᴠɪᴅᴇᴏ ɪɴ ᴏɴᴇ 
🔰 ᴜᴘʟᴏᴀᴅ ᴀs ᴅᴏᴄᴜᴍᴇɴᴛs/ᴠɪᴅᴇᴏ
🔰 ᴄᴜsᴛᴏᴍs ᴛʜᴜᴍʙɴᴀɪʟ sᴜᴘᴘᴏʀᴛ
🔰 ᴜsᴇʀs ᴄᴀɴ ʟᴏɢɪɴ ᴛᴏ ʙᴏᴛ ᴜsɪɴɢ ᴘᴀssᴡᴏʀᴅ
🔰 ᴏᴡɴᴇʀ ᴄᴀɴ ʙʀᴏᴀᴅᴄᴀsᴛ ᴍᴇssᴀɢᴇ ᴛᴏ ᴀʟʟ ᴜsᴇʀs
		""",
        quote=True,
        reply_markup=InlineKeyboardMarkup(
            [
                [InlineKeyboardButton("👨‍💻Developer👨‍💻", url="https://t.me/yashoswalyo")],
                [
                    InlineKeyboardButton(
                        "🏘Source Code🏘", url="https://github.com/yashoswalyo/MERGE-BOT"
                    ),
                    InlineKeyboardButton(
                        "🤔Deployed By🤔", url=f"https://t.me/{Config.OWNER_USERNAME}"
                    ),
                ],
                [InlineKeyboardButton("Close 🔐", callback_data="close")],
            ]
        ),
    )


@mergeApp.on_message(
    filters.command(["savethumb", "setthumb", "savethumbnail"]) & filters.private
)
@media_job
async def save_thumbnail(c: Client, m: Message):
    if m.reply_to_message:
        if m.reply_to_message.photo:
            await photo_handler(c, m.reply_to_message)
        else:
            await m.reply(text="Please reply to a valid photo")
    else:
        await m.reply(text="Please reply to a message")
    return


@mergeApp.on_message(filters.command(["showthumbnail"]) & filters.private)
@media_job
async def show_thumbnail(c: Client, m: Message):
    try:
        user = UserSettings(m.from_user.id, m.from_user.first_name)
        thumb_id = user.thumbnail
        LOCATION = f"downloads/{str(m.from_user.id)}_thumb.jpg"
        if os.path.exists(LOCATION):
            await m.reply_photo(
                photo=LOCATION, caption="🖼️ Your custom thumbnail", quote=True
            )
        elif thumb_id is not None :
            await c.download_media(message=str(thumb_id), file_name=LOCATION)
            await m.reply_photo(
                photo=LOCATION, caption="🖼️ Your custom thumbnail", quote=True
            )
        else: 
            await m.reply_text(text="❌ Custom thumbnail not found", quote=True)
        del user
    except Exception as err:
        LOGGER.info(err)
        await m.reply_text(text="❌ Custom thumbnail not found", quote=True)


@mergeApp.on_message(filters.command(["deletethumbnail"]) & filters.private)
@media_job
async def delete_thumbnail(c: Client, m: Message):
    try:
        user = UserSettings(m.from_user.id, m.from_user.first_name)
        user.thumbnail = None
        user.set()
        if os.path.exists(f"downloads/{str(m.from_user.id)}"):
            os.remove(f"downloads/{str(m.from_user.id)}")
            await m.reply_text("✅ Deleted Sucessfully", quote=True)
            del user
        else: raise Exception("Thumbnail file not found")
    except Exception as err:
        await m.reply_text(text="❌ Custom thumbnail not found", quote=True)

@mergeApp.on_message(filters.command(["ban","unban"]) & filters.private)
async def ban_user(c:Client,m:Message):
    incoming=m.text.split(' ')[0]
    if incoming == '/ban':
        if m.from_user.id == int(Config.OWNER):
            try:
                abuser_id = int(m.text.split(" ")[1])
                if abuser_id == int(Config.OWNER):
                    await m.reply_text("I can't ban you master,\nPlease don't abandon me. ",quote=True)
                else:
                    try:
                        user_obj: User = await c.get_users(abuser_id)
                        udata  = UserSettings(uid=abuser_id,name=user_obj.first_name)
                        udata.banned=True
                        udata.allowed=False
                        udata.set()
                        await m.reply_text(f"Pooof, {user_obj.first_name} has been **BANNED**",quote=True)
                        acknowledgement = f"""
Dear {user_obj.first_name},
I found your messages annoying and forwarded them to our team of moderators for inspection. The moderators have confirmed the report and your account is now banned.

While the account is banned, you will not be able to do certain things, like merging videos/audios/subtitles or extract audios from Telegram media.

Your account can be released only by @{Config.OWNER_USERNAME}."""
                        try:
                            await c.send_message(
                                chat_id=abuser_id,
                                text=acknowledgement
                            )
                        except Exception as e:
                            await m.reply_text(f"An error occured while sending acknowledgement\n\n`{e}`",quote=True)
                            LOGGER.error(e)
                    except Exception as e:
                        LOGGER.error(e)
            except:
                await m.reply_text("**Command:**\n  `/ban <user_id>`\n\n**Usage:**\n  `user_id`: User ID of the user",quote=True,parse_mode=enums.parse_mode.ParseMode.MARKDOWN)
        else:
            await m.reply_text("**(Only for __OWNER__)\nCommand:**\n  `/ban <user_id>`\n\n**Usage:**\n  `user_id`: User ID of the user",quote=True,parse_mode=enums.parse_mode.ParseMode.MARKDOWN)
        return
    elif incoming == '/unban':
        if m.from_user.id == int(Config.OWNER):
            try:
                abuser_id = int(m.text.split(" ")[1])
                if abuser_id == int(Config.OWNER):
                    await m.reply_text("I can't ban you master,\nPlease don't abandon me. ",quote=True)
                else:
                    try:
                        user_obj: User = await c.get_users(abuser_id)
                        udata  = UserSettings(uid=abuser_id,name=user_obj.first_name)
                        udata.banned=False
                        udata.allowed=True
                        udata.set()
                        await m.reply_text(f"Pooof, {user_obj.first_name} has been **UN_BANNED**",quote=True)
                        release_notice = f"""
Good news {user_obj.first_name}, the ban has been uplifted on your account. You're free as a bird!"""
                        try:
                            await c.send_message(
                                chat_id=abuser_id,
                                text=release_notice
                            )
                        except Exception as e:
                            await m.reply_text(f"An error occured while sending release notice\n\n`{e}`",quote=True)
                            LOGGER.error(e)                      
                    except Exception as e:
                        LOGGER.error(e)
            except:
                await m.reply_text("**Command:**\n  `/unban <user_id>`\n\n**Usage:**\n  `user_id`: User ID of the user",quote=True,parse_mode=enums.parse_mode.ParseMode.MARKDOWN)
        else:
            await m.reply_text("**(Only for __OWNER__)\nCommand:**\n  `/unban <user_id>`\n\n**Usage:**\n  `user_id`: User ID of the user",quote=True,parse_mode=enums.parse_mode.ParseMode.MARKDOWN)
        return
async def showQueue(c: Client, cb: CallbackQuery):
    try:
        markup = await makeButtons(c, cb.message, queueDB)
        await cb.message.edit(
            text="Okay,\nNow Send Me Next Video or Press **Merge Now** Button!",
            reply_markup=InlineKeyboardMarkup(markup),
        )
    except ValueError:
        await cb.message.edit("Send Some more videos")
    return


async def delete_all(root):
    try:
        shutil.rmtree(root)
    except Exception as e:
        LOGGER.info(e)


async def makeButtons(bot: Client, m: Message, db: dict):
    markup = []
    user = UserSettings(m.chat.id, m.chat.first_name)
    if user.merge_mode == 1:
        for i in await bot.get_messages(
            chat_id=m.chat.id, message_ids=db.get(m.chat.id)["videos"]
        ):
            media = i.video or i.document or None
            if media is None:
                continue
            else:
                markup.append(
                    [
                        InlineKeyboardButton(
                            f"{media.file_name}",
                            callback_data=f"showFileName_{i.id}",
                        )
                    ]
                )

    elif user.merge_mode == 2:
        msgs: list[Message] = await bot.get_messages(
            chat_id=m.chat.id, message_ids=db.get(m.chat.id)["audios"]
        )
        msgs.insert(
            0,
            await bot.get_messages(
                chat_id=m.chat.id, message_ids=db.get(m.chat.id)["videos"][0]
            ),
        )
        for i in msgs:
            media = i.audio or i.document or i.video or None
            if media is None:
                continue
            else:
                markup.append(
                    [
                        InlineKeyboardButton(
                            f"{media.file_name}",
                            callback_data=f"tryotherbutton",
                        )
                    ]
                )

    elif user.merge_mode == 3:
        msgs: list[Message] = await bot.get_messages(
            chat_id=m.chat.id, message_ids=db.get(m.chat.id)["subtitles"]
        )
        msgs.insert(
            0,
            await bot.get_messages(
                chat_id=m.chat.id, message_ids=db.get(m.chat.id)["videos"][0]
            ),
        )
        for i in msgs:
            media = i.video or i.document or None

            if media is None:
                continue
            else:
                markup.append(
                    [
                        InlineKeyboardButton(
                            f"{media.file_name}",
                            callback_data=f"tryotherbutton",
                        )
                    ]
                )

    markup.append([InlineKeyboardButton("🔗 Merge Now", callback_data="merge")])
    markup.append([InlineKeyboardButton("💥 Clear Files", callback_data="cancel")])
    return markup


LOGCHANNEL = Config.LOGCHANNEL
try:
    if Config.USER_SESSION_STRING is None:
        raise KeyError
    LOGGER.info("Starting USER Session")
    userBot = Client(
        name="merge-bot-user",
        session_string=Config.USER_SESSION_STRING,
        no_updates=True,
    )

except KeyError:
    userBot = None
    LOGGER.warning("No User Session, Default Bot session will be used")


if __name__ == "__main__":
    Config.IS_PREMIUM = False
    try:
        if userBot is not None:
            userBot.start()
            mergeApp.history_reader = userBot
            userBot.send_message(
                chat_id=int(LOGCHANNEL),
                text="Bot booted with Premium Account,\n\n  Thanks for using <a href='https://github.com/yashoswalyo/merge-bot'>this repo</a>",
                disable_web_page_preview=True,
            )
            user = userBot.get_me()
            Config.IS_PREMIUM = user.is_premium
    except Exception as err:
        LOGGER.error(f"{err}")
        Config.IS_PREMIUM = False
        pass

    mergeApp.run()
