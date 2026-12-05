"""Owner-only Telegram softmux bot for Android Termux."""

import asyncio
from datetime import timedelta
import getpass
from pathlib import Path
import shutil
import tempfile
import time
from uuid import uuid4

from telethon import TelegramClient, errors, events, types
from telethon.sessions import MemorySession


MAX_UPLOAD = 2_000_000_000
STORAGE_BUFFER = 64_000_000
CLEANUP_DELAY = 5 * 60
VIDEO_TYPES = {".mp4", ".mkv"}
SUBTITLE_TYPES = {".srt", ".ass"}


def extension(message):
    if message is None or message.file is None:
        return ""
    suffix = Path(message.file.name or "").suffix.lower()
    return suffix or (".mp4" if message.video else "")


def output_filename(original, custom=""):
    name = custom or original or "movie"
    name = "".join(
        "_" if character in '/\\:*?"<>|' else character
        for character in name if character.isprintable()
    ).strip(" .")
    suffix = Path(name).suffix
    if suffix.lower() in VIDEO_TYPES:
        name = name[:-len(suffix)].rstrip(" .")
    return (name or "movie") + ".mkv"


class JobProgress:
    def __init__(self, message):
        self.message = message

    async def show(self, text):
        try:
            async with asyncio.timeout(3):
                await self.message.edit(text)
        except (errors.RPCError, OSError, TimeoutError):
            # A failed status edit should never stop a movie transfer.
            pass

    def transfer(self, label):
        started = time.monotonic()
        next_update = started

        async def update(current, total):
            nonlocal next_update
            if total <= 0:
                return
            current = min(max(0, current), total)
            now = time.monotonic()
            if current < total and now < next_update:
                return
            next_update = now + 5
            percent = int(current * 100 // total)
            filled = percent // 10
            bar = "█" * filled + "░" * (10 - filled)
            amount = f"{current / 1_000_000:.1f} / {total / 1_000_000:.1f} MB"
            elapsed = now - started
            if elapsed >= 1 and current > 0 and current < total:
                speed = current / elapsed
                remaining = timedelta(seconds=round((total - current) / speed))
                amount += f" · {speed / 1_000:.0f} KB/s · ETA {remaining}"
            await self.show(f"{label}\n{bar} {percent}%\n{amount}")

        return update


async def softmux(video, subtitles, output):
    args = [
        "ffmpeg", "-nostdin", "-v", "error", "-i", str(video), "-i", str(subtitles),
        "-map", "1:s:0", "-map", "0:v", "-map", "0:a?",
    ]
    if video.suffix == ".mkv":
        args += ["-map", "0:s?", "-map", "0:t?"]
    args += [
        "-c", "copy", "-disposition:s", "-default", "-disposition:s:0",
        "+default", "-metadata:s:s:0", "title=Cine-buddy_malayalam Subtitles", str(output),
    ]
    process = await asyncio.create_subprocess_exec(*args)
    try:
        if await process.wait():
            raise RuntimeError("FFmpeg failed to mux the movie.")
    finally:
        if process.returncode is None:
            process.kill()
            await process.wait()


async def main():
    if shutil.which("ffmpeg") is None:
        raise SystemExit("Install FFmpeg first with pkg install ffmpeg.")
    api_id = int(input("Telegram API ID (my.telegram.org): ").strip())
    api_hash = getpass.getpass("Telegram API hash: ").strip()
    token = getpass.getpass("BotFather token for the separate mux bot: ").strip()
    owner = int(input("Your numeric Telegram user ID (ADMINS in your autofilter bot): ").strip())
    if api_id <= 0 or owner <= 0 or not api_hash or not token:
        raise SystemExit("Enter a valid API ID, API hash, bot token and Telegram user ID.")

    bot = TelegramClient(MemorySession(), api_id, api_hash)
    pending = None
    prompting = asyncio.Lock()
    active = None
    retry_file = None
    session_files = tempfile.TemporaryDirectory(prefix="softmux-")

    async def run_job(event, movie=None, subtitle_type="", filename=""):
        nonlocal retry_file
        progress = None
        try:
            async with asyncio.timeout(90 * 60):
                label = "Downloading the movie…" if movie is not None else "Uploading the finished MKV…"
                progress = JobProgress(await event.reply(label))
                if movie is not None:
                    with tempfile.TemporaryDirectory(dir=session_files.name) as directory:
                        work = Path(directory)
                        video = work / ("movie" + extension(movie))
                        subtitles = work / ("subtitles" + subtitle_type)
                        if not await bot.download_media(
                            movie, file=str(video),
                            progress_callback=progress.transfer("Downloading the movie…"),
                        ):
                            raise RuntimeError("Could not download the movie.")
                        await progress.show("Downloading the subtitles…")
                        if not await bot.download_media(event.message, file=str(subtitles)):
                            raise RuntimeError("Could not download the subtitles.")
                        await progress.show("Adding subtitles…")
                        output = work / "movie-subtitled.mkv"
                        await softmux(video, subtitles, output)
                        if output.stat().st_size > MAX_UPLOAD:
                            await progress.show("The finished MKV exceeds 2,000 MB.")
                            return
                        retained = Path(session_files.name) / f"{uuid4().hex}.mkv"
                        output.replace(retained)
                        retry_file = (retained, filename)
                    await progress.show("Uploading the finished MKV…")
                retained, upload_name = retry_file
                await bot.send_file(
                    event.chat_id, str(retained), force_document=True, reply_to=event.id,
                    attributes=[types.DocumentAttributeFilename(upload_name)],
                    progress_callback=progress.transfer("Uploading the finished MKV…"),
                )
                retry_file = None
                asyncio.get_running_loop().call_later(CLEANUP_DELAY, retained.unlink, True)
        except asyncio.CancelledError:
            if progress is not None:
                detail = " Use /retry to upload the finished MKV again." if retry_file else ""
                await progress.show("Job cancelled." + detail)
            return
        except Exception as exc:
            print(f"Movie job failed: {type(exc).__name__}", flush=True)
            if progress is not None:
                detail = (
                    "Upload failed. Use /retry to upload the finished MKV again."
                    if retry_file else
                    "The job failed. Check Termux, your phone’s free space and connection, then try again."
                )
                await progress.show(detail)
            return
        await progress.show("Done. The MKV is in this chat. The phone’s temporary copy will be removed in 5 minutes.")

    @bot.on(events.NewMessage(incoming=True, from_users=owner))
    async def handle(event):
        nonlocal active, pending, retry_file
        if not event.is_private:
            return
        command, _, custom = event.raw_text.strip().partition(" ")
        command = command.split("@", 1)[0]
        running = active is not None and not active.done()
        if command == "/cancel":
            if running:
                if not active.cancelling():
                    active.cancel()
                detail = " The finished MKV is available with /retry." if retry_file else ""
                await event.reply("Stopping the current job." + detail)
            elif pending is not None:
                pending = None
                await event.reply("Subtitle request cancelled.")
            else:
                await event.reply("No job is running.")
            return
        if command == "/retry":
            if running or prompting.locked():
                await event.reply("A movie job is already in progress.")
            elif retry_file is None:
                await event.reply("There is no finished MKV waiting to upload.")
            else:
                pending = None
                active = asyncio.create_task(run_job(event))
            return
        if command in ("/start", "/help"):
            await event.reply("Send me an MP4 or MKV, reply to it with /softmux, then reply to my prompt with an SRT or ASS file. To choose the output filename, use /softmux Your movie name. Use /cancel to stop a job or /retry to upload a saved MKV.")
            return

        if command == "/softmux":
            if running or prompting.locked():
                await event.reply("A movie is already being processed.")
                return
            async with prompting:
                movie = await event.get_reply_message()
                if extension(movie) not in VIDEO_TYPES:
                    await event.reply("Reply to an MP4 or MKV movie with /softmux.")
                    return
                if (movie.file.size or 0) >= MAX_UPLOAD:
                    await event.reply("Choose a movie under 2,000 MB so the MKV can fit Telegram’s upload limit.")
                    return
                prompt = await event.reply(
                    "Reply to this message with your .srt or .ass subtitle file within 10 minutes.",
                    buttons=types.ReplyKeyboardForceReply(single_use=True),
                )
                pending = (movie, prompt.id, time.monotonic() + 600, output_filename(movie.file.name, custom.strip()))
            return

        if pending is None or event.reply_to_msg_id != pending[1]:
            return
        if running or prompting.locked():
            return
        if time.monotonic() > pending[2]:
            pending = None
            await event.reply("This request expired. Reply to the movie with /softmux again.")
            return
        subtitle_type = extension(event.message)
        if subtitle_type not in SUBTITLE_TYPES:
            await event.reply("Please send an .srt or .ass document.")
            return

        movie, _, _, filename = pending
        required = 2 * (movie.file.size or 0) + (event.message.file.size or 0) + STORAGE_BUFFER
        available = shutil.disk_usage(session_files.name).free
        if available < required:
            await event.reply(
                f"Not enough free space on the phone. About {required / 1_000_000:.0f} MB required "
                f"and {available / 1_000_000:.0f} MB available. Free some space and reply with the subtitle again."
            )
            return
        pending = None
        if retry_file is not None:
            retry_file[0].unlink(missing_ok=True)
            retry_file = None
        active = asyncio.create_task(run_job(event, movie, subtitle_type, filename))

    try:
        await bot.start(bot_token=token)
        account = await bot.get_me()
        print(f"Ready. Open @{account.username} in Telegram.", flush=True)
        await bot.run_until_disconnected()
    finally:
        if active is not None and not active.done():
            if not active.cancelling():
                active.cancel()
            await asyncio.gather(active, return_exceptions=True)
        session_files.cleanup()
        await bot.disconnect()


if __name__ == "__main__":
    asyncio.run(main())
