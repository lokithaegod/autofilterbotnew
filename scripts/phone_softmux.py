"""Owner-only Telegram softmux bot for Android Termux."""

import argparse
import asyncio
from contextlib import asynccontextmanager
from datetime import timedelta
import getpass
import json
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
PROGRESS_INTERVAL = 5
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

    @asynccontextmanager
    async def transfer(self, label, total=0):
        current = 0

        def update(transferred, size):
            nonlocal current, total
            current = transferred
            total = size or total

        async def report():
            previous_time = time.monotonic()
            previous_bytes = 0
            while True:
                await asyncio.sleep(PROGRESS_INTERVAL)
                now = time.monotonic()
                transferred = current
                speed = max(0, transferred - previous_bytes) / (now - previous_time)
                previous_bytes, previous_time = transferred, now
                status = f"{transferred / 1_000_000:.1f} MB · {speed / 1_000:.0f} KB/s (recent)"
                if total > 0:
                    percent = min(100, int(transferred * 100 / total))
                    filled = percent // 10
                    bar = "█" * filled + "░" * (10 - filled)
                    status = f"{bar} {percent}%\n{transferred / 1_000_000:.1f} / {total / 1_000_000:.1f} MB · {speed / 1_000:.0f} KB/s (recent)"
                    if speed > 0 and transferred < total:
                        remaining = timedelta(seconds=round((total - transferred) / speed))
                        status += f" · ETA {remaining}"
                if speed == 0 and (not total or transferred < total):
                    status += "\nWaiting for data…"
                await self.show(f"{label}\n{status}")

        reporter = asyncio.create_task(report())
        try:
            yield update
        finally:
            reporter.cancel()
            await asyncio.gather(reporter, return_exceptions=True)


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


async def inspect_media(*args):
    process = await asyncio.create_subprocess_exec(
        *args, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
    )
    try:
        async with asyncio.timeout(15):
            output, _ = await process.communicate()
        if process.returncode:
            raise RuntimeError(f"{args[0]} could not read the media.")
        return output
    finally:
        if process.returncode is None:
            process.kill()
            await process.wait()


async def save_thumbnail(bot, image, destination):
    destination.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=destination.parent) as directory:
        work = Path(directory)
        source = await bot.download_media(image, file=str(work / "image"))
        if not source:
            raise RuntimeError("Could not download the image.")
        output = work / "thumbnail.jpg"
        for size in (320, 240, 160):
            await inspect_media(
                "ffmpeg", "-nostdin", "-v", "error", "-y", "-i", source,
                "-frames:v", "1", "-vf", f"scale={size}:{size}:force_original_aspect_ratio=decrease",
                "-q:v", "8", "-threads", "1", str(output),
            )
            if 0 < output.stat().st_size < 20_000:
                output.replace(destination)
                return
    raise RuntimeError("Could not make a small enough JPEG thumbnail.")


async def video_attribute(path):
    data = await inspect_media(
        "ffprobe", "-v", "error", "-select_streams", "V:0",
        "-show_entries", "stream=width,height:format=duration", "-of", "json", str(path),
    )
    video = json.loads(data)
    stream = video["streams"][0]
    duration = video.get("format", {}).get("duration", "0")
    return types.DocumentAttributeVideo(
        duration=float(duration) if duration != "N/A" else 0,
        w=stream["width"], h=stream["height"],
    )


def read_settings(path, setup):
    if not setup:
        try:
            with path.open(encoding="utf-8") as file:
                return json.load(file), False
        except FileNotFoundError:
            pass
        except (OSError, ValueError):
            raise SystemExit("Could not read the saved login. Run python phone_softmux.py --setup.") from None

    settings = {
        "api_id": input("Telegram API ID (my.telegram.org): ").strip(),
        "api_hash": getpass.getpass("Telegram API hash: ").strip(),
        "token": getpass.getpass("BotFather token for the separate mux bot: ").strip(),
        "owner": input("Your numeric Telegram user ID (ADMINS in your autofilter bot): ").strip(),
    }
    remember = input("Remember this login in Termux on this phone? [y/N] ").strip().lower() in ("y", "yes")
    return settings, remember


def save_settings(path, settings):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=path.parent) as directory:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=directory, delete=False) as file:
            json.dump(settings, file)
        Path(file.name).replace(path)


async def main(setup=False):
    if shutil.which("ffmpeg") is None:
        raise SystemExit("Install FFmpeg first with pkg install ffmpeg.")
    settings_path = Path.home() / ".config" / "phone-softmux" / "login.json"
    settings, remember = read_settings(settings_path, setup)
    try:
        api_id = int(settings["api_id"])
        owner = int(settings["owner"])
        api_hash = settings["api_hash"].strip()
        token = settings["token"].strip()
    except (AttributeError, KeyError, TypeError, ValueError):
        raise SystemExit("Enter a numeric API ID and Telegram user ID. Run python phone_softmux.py --setup to try again.") from None
    bot_id, separator, secret = token.partition(":")
    if api_id <= 0 or owner <= 0 or not api_hash or not (bot_id.isascii() and bot_id.isdecimal() and separator and secret):
        raise SystemExit("Enter a valid API ID, API hash, bot token and Telegram user ID.")

    bot = TelegramClient(MemorySession(), api_id, api_hash)
    thumbnail = settings_path.parent / bot_id / "thumbnail.jpg"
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
                        async with progress.transfer("Downloading the movie…", movie.file.size or 0) as update:
                            if not await bot.download_media(movie, file=str(video), progress_callback=update):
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
                attributes = [types.DocumentAttributeFilename(upload_name)]
                thumb = None
                if thumbnail.is_file():
                    try:
                        attributes.append(await video_attribute(retained))
                        thumb = str(thumbnail)
                    except (OSError, TimeoutError, ValueError, RuntimeError, KeyError, IndexError) as exc:
                        print(f"Could not prepare the thumbnail: {type(exc).__name__}", flush=True)
                async with progress.transfer("Uploading the finished MKV…", retained.stat().st_size) as update:
                    await bot.send_file(
                        event.chat_id, str(retained), force_document=True, reply_to=event.id,
                        attributes=attributes, thumb=thumb,
                        progress_callback=update,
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
        if command in ("/setthumb", "/clearthumb"):
            if running or prompting.locked():
                await event.reply("Wait for the current job to finish before changing the thumbnail.")
                return
            async with prompting:
                if command == "/clearthumb":
                    thumbnail.unlink(missing_ok=True)
                    await event.reply("Saved thumbnail removed.")
                    return
                image = await event.get_reply_message()
                mime = (image.file.mime_type or "") if image and image.file else ""
                if not mime.startswith("image/"):
                    await event.reply("Send an image here, then reply to that image with /setthumb.")
                    return
                try:
                    async with asyncio.timeout(60):
                        await save_thumbnail(bot, image, thumbnail)
                except (errors.RPCError, OSError, TimeoutError, RuntimeError) as exc:
                    print(f"Thumbnail save failed: {type(exc).__name__}", flush=True)
                    await event.reply("Could not save that image as a thumbnail. Try a JPEG or PNG.")
                    return
                await event.reply("Thumbnail saved for future MKV uploads. Use /clearthumb to remove it.")
            return
        if command in ("/start", "/help"):
            await event.reply("Send me an MP4 or MKV, reply to it with /softmux, then reply to my prompt with an SRT or ASS file. To choose the output filename, use /softmux Your movie name. Use /cancel to stop a job or /retry to upload a saved MKV. Reply to a photo with /setthumb to save an upload thumbnail. Use /clearthumb to remove it.")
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
        if remember:
            try:
                save_settings(settings_path, settings)
                print("Login saved on this phone.", flush=True)
            except OSError:
                print("Could not save the login. The bot can still run for this session.", flush=True)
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
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--setup", action="store_true", help="enter login details again")
    try:
        asyncio.run(main(setup=parser.parse_args().setup))
    except KeyboardInterrupt:
        print("\nBot stopped.")
