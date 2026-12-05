"""Owner-only Telegram softmux bot for Android Termux."""

import asyncio
import getpass
from pathlib import Path
import shutil
import tempfile
import time

from telethon import TelegramClient, events, types
from telethon.sessions import MemorySession


MAX_UPLOAD = 2_000_000_000
VIDEO_TYPES = {".mp4", ".mkv"}
SUBTITLE_TYPES = {".srt", ".ass"}


def extension(message):
    if message is None or message.file is None:
        return ""
    suffix = Path(message.file.name or "").suffix.lower()
    return suffix or (".mp4" if message.video else "")


async def softmux(video, subtitles, output):
    args = [
        "ffmpeg", "-nostdin", "-v", "error", "-i", str(video), "-i", str(subtitles),
        "-map", "1:s:0", "-map", "0:v", "-map", "0:a?",
    ]
    if video.suffix == ".mkv":
        args += ["-map", "0:s?", "-map", "0:t?"]
    args += [
        "-c", "copy", "-disposition:s", "-default", "-disposition:s:0",
        "+default", str(output),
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
    busy = asyncio.Lock()

    @bot.on(events.NewMessage(incoming=True, from_users=owner))
    async def handle(event):
        nonlocal pending
        if not event.is_private:
            return
        command = event.raw_text.split("@", 1)[0].strip()
        if command in ("/start", "/help"):
            await event.reply("Send me an MP4 or MKV, reply to it with /softmux, then reply to my prompt with an SRT or ASS file.")
            return

        if command == "/softmux":
            if busy.locked():
                await event.reply("A movie is already being processed.")
                return
            async with busy:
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
                pending = (movie, prompt.id, time.monotonic() + 600)
            return

        if pending is None or event.reply_to_msg_id != pending[1]:
            return
        if busy.locked():
            return
        if time.monotonic() > pending[2]:
            pending = None
            await event.reply("This request expired. Reply to the movie with /softmux again.")
            return
        subtitle_type = extension(event.message)
        if subtitle_type not in SUBTITLE_TYPES:
            await event.reply("Please send an .srt or .ass document.")
            return

        movie = pending[0]
        pending = None
        async with busy:
            try:
                async with asyncio.timeout(90 * 60):
                    await event.reply("Downloading the movie and subtitles to the phone…")
                    with tempfile.TemporaryDirectory(prefix="softmux-") as directory:
                        work = Path(directory)
                        video = work / ("movie" + extension(movie))
                        subtitles = work / ("subtitles" + subtitle_type)
                        if not await bot.download_media(movie, file=str(video)):
                            raise RuntimeError("Could not download the movie.")
                        if not await bot.download_media(event.message, file=str(subtitles)):
                            raise RuntimeError("Could not download the subtitles.")
                        output = work / "movie-subtitled.mkv"
                        await softmux(video, subtitles, output)
                        if output.stat().st_size > MAX_UPLOAD:
                            await event.reply("The finished MKV exceeds 2,000 MB.")
                            return
                        await event.reply("Uploading the finished MKV…")
                        await bot.send_file(event.chat_id, str(output), force_document=True, reply_to=event.id)
            except Exception as exc:
                print(f"Movie job failed: {type(exc).__name__}", flush=True)
                await event.reply("The job failed. Check your phone’s free space and connection, then try a smaller movie.")

    try:
        await bot.start(bot_token=token)
        account = await bot.get_me()
        print(f"Ready. Open @{account.username} in Telegram.", flush=True)
        await bot.run_until_disconnected()
    finally:
        await bot.disconnect()


if __name__ == "__main__":
    asyncio.run(main())
