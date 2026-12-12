"""Owner-only Telegram softmux bot for Android Termux."""

import argparse
import asyncio
import codecs
from contextlib import AsyncExitStack, asynccontextmanager
from datetime import timedelta
import fcntl
import getpass
from html import escape
import json
import math
import re
from pathlib import Path
from secrets import randbits
import shutil
import tempfile
from threading import Event
import time
from uuid import uuid4

from telethon import Button, TelegramClient, errors, events, functions, types
from telethon.sessions import MemorySession


SYNC_PREVIEW_SECONDS = 30
MAX_UPLOAD = 2_000_000_000
STORAGE_BUFFER = 64_000_000
CLEANUP_DELAY = 5 * 60
PROGRESS_INTERVAL = 5
TRANSFER_CHUNK_SIZE = 512 * 1024
DOWNLOAD_STALL_TIMEOUT = 45
MOVIE_DOWNLOAD_STREAMS = 4
LARGE_UPLOAD_STREAMS = 2
LARGE_UPLOAD_THRESHOLD = 10 * 1024 * 1024
VIDEO_TYPES = {".mp4", ".mkv"}
SUBTITLE_TYPES = {".srt", ".ass"}
AUDIO_TYPES = {".aac", ".ac3", ".eac3", ".flac", ".m4a", ".mka", ".mp3", ".ogg", ".opus", ".wav"}


BOT_COMMANDS = (
    ("merge", "Queue up to 10 videos and join them with /muxnow."),
    ("addaudio", "Reply to a video, then send audio tracks."),
    ("addsubs", "Reply to a video, then send SRT or ASS tracks."),
    ("extracttracks", "Reply to a video to list or extract its tracks."),
    ("muxnow", "Process the queued videos or tracks."),
    ("editsrt", "Add CineBuddy credits to an SRT and send it back."),
    ("softmux", "Add switchable subtitles. Reply to the movie."),
    ("hardmux", "Burn subtitles into the picture. Reply to the movie."),
    ("softmuxlocal", "Add switchable subtitles to a movie in Download/submux."),
    ("hardmuxlocal", "Burn subtitles into a movie in Download/submux."),
    ("syncpreview", "Preview another timestamp and subtitle delay."),
    ("encode", "Approve the sync preview and process the full movie."),
    ("retry", "Continue a saved download or retry uploading the finished MKV."),
    ("cancel", "Stop the current job and keep its progress."),
    ("discard", "Delete the saved job from the phone."),
    ("setthumb", "Reply to a photo to save it as the default thumbnail."),
    ("clearthumb", "Remove the default thumbnail."),
    ("commands", "Show all commands."),
    ("help", "Show how to use the bot."),
    ("start", "Get started with the bot."),
)


async def register_commands(bot, event):
    try:
        async with asyncio.timeout(5):
            await bot(functions.bots.SetBotCommandsRequest(
                scope=types.BotCommandScopePeer(peer=await event.get_input_chat()),
                lang_code="",
                commands=[types.BotCommand(command=name, description=description)
                          for name, description in BOT_COMMANDS],
            ))
    except (errors.RPCError, OSError, TimeoutError, ValueError) as exc:
        print(f"Could not set the Telegram command menu: {type(exc).__name__}", flush=True)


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


def keep_movie(source, folder, filename):
    folder.mkdir(parents=True, exist_ok=True)
    stem = Path(filename).stem
    with source.open("rb") as incoming:
        for number in range(1000):
            name = filename if number == 0 else f"{stem} ({number}).mkv"
            destination = folder / name
            try:
                outgoing = destination.open("xb")
            except FileExistsError:
                continue
            try:
                with outgoing:
                    shutil.copyfileobj(incoming, outgoing, length=1024 * 1024)
            except OSError:
                destination.unlink(missing_ok=True)
                raise
            return name
    raise OSError("Too many copies with the same filename.")


def local_movie(folder, filename):
    try:
        root = folder.resolve(strict=True)
        if not filename:
            files = [
                path.name for path in root.iterdir()
                if path.suffix.lower() in VIDEO_TYPES and path.is_file() and not path.is_symlink()
            ]
            if len(files) != 1:
                raise ValueError("Put one MP4 or MKV in Download/submux, or add its exact filename to the command.")
            filename = files[0]
        if "/" in filename or "\\" in filename:
            raise ValueError("Use the filename only, from Download/submux.")
        source = root / filename
        if source.suffix.lower() not in VIDEO_TYPES or source.is_symlink() or not source.is_file():
            raise ValueError("Movie not found. Use the exact MP4 or MKV filename from Download/submux.")
        with source.open("rb"):
            info = source.stat()
    except OSError:
        raise ValueError("I can’t read Download/submux. Run termux-setup-storage, allow access, and check the folder.") from None
    return source, info


def telegram_input(message, suffix):
    return {
        "message_id": message.id, "document_id": message.document.id,
        "extension": suffix, "size": message.file.size,
    }


def upload_caption(filename):
    return (
        f"{escape(filename)}\n\n"
        "Subtitle : Malayalam Subtitles ✅\n"
        'What is Muxed Subtitles : <a href="https://t.me/Cine_budd_y/722">CLICK HERE</a> 📝'
    )


class JobProgress:
    def __init__(self, message):
        self.message = message

    async def show(self, text, **kwargs):
        try:
            async with asyncio.timeout(3):
                await self.message.edit(text, **kwargs)
        except (errors.RPCError, OSError, TimeoutError):
            # A failed status edit should never stop a movie transfer.
            pass

    def encoding(self, duration, label="Burning subtitles into the video…"):
        started = time.monotonic()
        last_update = started - PROGRESS_INTERVAL

        async def update(encoded):
            nonlocal last_update
            now = time.monotonic()
            if now - last_update < PROGRESS_INTERVAL:
                return
            last_update = now
            elapsed = now - started
            speed = encoded / elapsed if elapsed > 0 else 0
            position = timedelta(seconds=int(encoded))
            text = label
            if duration:
                percent = min(99, int(encoded * 100 / duration))
                filled = percent // 10
                text += f"\n{'█' * filled}{'░' * (10 - filled)} {percent}%"
                text += f"\n{position} / {timedelta(seconds=int(duration))}"
                if speed > 0 and encoded < duration:
                    remaining = timedelta(seconds=math.ceil((duration - encoded) / speed))
                    text += f" · {speed:.2f}× · ETA {remaining}"
            else:
                text += f"\n{position} encoded · {speed:.2f}×"
            await self.show(text)

        return update

    @asynccontextmanager
    async def transfer(self, label, total=0, offset=0):
        current = offset

        def update(transferred, size):
            nonlocal current, total
            current = transferred
            total = size or total

        async def report():
            previous_time = time.monotonic()
            previous_bytes = offset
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


def stored_size(path):
    try:
        return path.stat().st_size
    except FileNotFoundError:
        return 0


async def download_input(bot, peer, saved, path, progress, label, streams=1):
    size = saved["size"]
    offset = stored_size(path)
    if offset == size:
        return
    if offset > size:
        raise OSError("Saved input is larger than expected. Discard this job.")
    message = await bot.get_messages(peer, ids=saved["message_id"])
    if not message or not message.document or message.document.id != saved["document_id"]:
        raise RuntimeError("Telegram source message is missing or changed.")
    if offset:
        await progress.show(f"{label} Resuming from {offset / 1_000_000:.1f} MB.")
    async with progress.transfer(label, size, offset) as update:
        try:
            await download_to_file(bot, message.document, path, size, offset, streams, update)
        except TimeoutError:
            if streams == 1 or offset % TRANSFER_CHUNK_SIZE or size - offset <= TRANSFER_CHUNK_SIZE:
                raise
            offset = stored_size(path)
            await progress.show(f"Parallel download stalled. Continuing from {offset / 1_000_000:.1f} MB with one stream…")
            await download_to_file(bot, message.document, path, size, offset, 1, update)


@asynccontextmanager
async def telegram_preview_source(bot, peer, saved):
    message = await bot.get_messages(peer, ids=saved["message_id"])
    if not message or not message.document or message.document.id != saved["document_id"]:
        raise ValueError("The Telegram source message is missing or changed.")
    size = saved["size"]
    chunk_size = TRANSFER_CHUNK_SIZE
    remaining = min(size - 1, 128 * 1024 * 1024)
    path = f"/{uuid4().hex}"
    clients = set()
    budget_exceeded = False

    async def serve(reader, writer):
        nonlocal remaining, budget_exceeded
        task = asyncio.current_task()
        clients.add(task)
        try:
            async with asyncio.timeout(DOWNLOAD_STALL_TIMEOUT):
                header = (await reader.readuntil(b"\r\n\r\n")).decode("ascii")
            request, *headers = header.split("\r\n")
            method, target, _ = request.split()
            if method not in ("GET", "HEAD") or target != path:
                writer.write(b"HTTP/1.1 404 Not Found\r\nConnection: close\r\n\r\n")
                return
            range_header = next((line[6:].strip() for line in headers if line.lower().startswith("range:")), None)
            bounds = re.fullmatch(r"bytes=(\d*)-(\d*)", range_header or "")
            start, end = 0, size - 1
            if bounds:
                first, last = bounds.groups()
                if first:
                    start = int(first)
                    if last:
                        end = min(end, int(last))
                elif last:
                    start = max(0, size - int(last))
            if (range_header is not None and not bounds) or not 0 <= start <= end:
                writer.write(f"HTTP/1.1 416 Range Not Satisfiable\r\nContent-Range: bytes */{size}\r\nConnection: close\r\n\r\n".encode())
                return
            status = "206 Partial Content" if bounds else "200 OK"
            content_range = f"Content-Range: bytes {start}-{end}/{size}\r\n" if bounds else ""
            writer.write(
                f"HTTP/1.1 {status}\r\nAccept-Ranges: bytes\r\n{content_range}"
                f"Content-Length: {end - start + 1}\r\nConnection: close\r\n\r\n".encode()
            )
            await writer.drain()
            if method == "HEAD":
                return
            offset = start // chunk_size * chunk_size
            download = bot.iter_download(
                message.document, offset=offset, request_size=chunk_size,
                limit=(end - offset) // chunk_size + 1, file_size=size,
            )
            async with download as stream:
                while offset <= end and not reader.at_eof():
                    cost = min(chunk_size, size - offset)
                    if cost > remaining:
                        budget_exceeded = True
                        return
                    remaining -= cost
                    async with asyncio.timeout(DOWNLOAD_STALL_TIMEOUT):
                        chunk = await anext(stream)
                        writer.write(chunk[max(0, start - offset):end - offset + 1])
                        await writer.drain()
                    offset += chunk_size
        except (OSError, ValueError, EOFError, StopAsyncIteration, asyncio.LimitOverrunError, errors.RPCError):
            pass
        finally:
            writer.close()
            clients.discard(task)

    server = await asyncio.start_server(serve, "127.0.0.1", 0)
    try:
        port = server.sockets[0].getsockname()[1]
        yield f"http://127.0.0.1:{port}{path}"
    except (RuntimeError, ValueError) as exc:
        if budget_exceeded:
            raise ValueError("This sample needs too much of the Telegram file. Try an earlier timestamp or use a local copy.") from exc
        raise
    finally:
        server.close()
        await server.wait_closed()
        for client in tuple(clients):
            client.cancel()
        await asyncio.gather(*clients, return_exceptions=True)


async def download_to_file(bot, document, path, size, offset, streams, update):
    chunk_size = TRANSFER_CHUNK_SIZE
    chunks = (size - offset + chunk_size - 1) // chunk_size
    lanes = min(streams, chunks) if offset % chunk_size == 0 else 1
    async with AsyncExitStack() as stack:
        downloads = []
        for lane in range(lanes):
            download = bot.iter_download(
                document,
                offset=offset + lane * chunk_size,
                request_size=chunk_size,
                stride=lanes * chunk_size,
                limit=(chunks - lane + lanes - 1) // lanes,
                file_size=size,
            )
            downloads.append(aiter(await stack.enter_async_context(download)))
        with path.open("ab", buffering=0) as file:
            for index in range(0, chunks, lanes):
                async with asyncio.timeout(DOWNLOAD_STALL_TIMEOUT):
                    async with asyncio.TaskGroup() as group:
                        tasks = [group.create_task(anext(download))
                                 for download in downloads[:min(lanes, chunks - index)]]
                for task in tasks:
                    chunk = task.result()
                    if len(chunk) != min(chunk_size, size - offset) or file.write(chunk) != len(chunk):
                        raise OSError("Could not save the expected chunk of downloaded data.")
                    offset += len(chunk)
                    update(offset, size)


async def upload_movie_parts(bot, path, filename, size, update):
    part_size = TRANSFER_CHUNK_SIZE
    count = (size + part_size - 1) // part_size
    file_id = randbits(63)
    uploaded = 0

    async def send_part(index, data):
        nonlocal uploaded
        if not await bot(functions.upload.SaveBigFilePartRequest(file_id, index, count, data)):
            raise OSError(f"Telegram did not accept upload part {index + 1}.")
        uploaded += len(data)
        update(uploaded, size)

    with path.open("rb") as file:
        for start in range(0, count, LARGE_UPLOAD_STREAMS):
            async with asyncio.TaskGroup() as group:
                for index in range(start, min(start + LARGE_UPLOAD_STREAMS, count)):
                    expected = min(part_size, size - index * part_size)
                    data = file.read(expected)
                    if len(data) != expected:
                        raise OSError("The finished MKV changed during upload.")
                    group.create_task(send_part(index, data))
    return types.InputFileBig(file_id, count, filename)


def normalize_srt(source, destination):
    data = source.read_bytes()
    encoding = "utf-8-sig"
    if data.startswith((codecs.BOM_UTF32_LE, codecs.BOM_UTF32_BE)):
        encoding = "utf-32"
    elif data.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        encoding = "utf-16"
    destination.write_bytes(data.decode(encoding).encode("utf-8"))


def add_cinebuddy_card(source, destination, cue_number, *, use_last_cue=False):
    normalize_srt(source, destination)
    text = destination.read_bytes().decode("utf-8")
    parts = re.split(r"((?:\r?\n)[ \t]*(?:\r?\n)+)", text)
    card = (
        "JOIN CINEBUDDY",
        "Telegram · @Cine_budd_y",
        "Instagram · @cine_budd_y",
        "Subtitle muxing · CineBuddy",
    )
    promo = re.compile(
        r"(?:https?://)?(?:www\.)?(?:malayalamsubtitles\.org/?"
        r"|facebook\.com/(?:msonepage|groups/msonesubs)/?)"
        r"|(?:എംസോൺ|എംസോണ്‍|msone)\s+(?:റിലീസ്|release)\s*[-–:]?\s*[0-9]+"
        r"|മലയാളം പരിഭാഷകൾക്ക് സന്ദർശിക്കുക"
        r"|(?:join\s+|follow\s+|visit\s+)?(?:goat\s+malayalam\s+subtitles|movie\s*mirror)[.!]?"
        r"|(?:https?://)?(?:www\.)?(?:moviemirror|goatmalayalamsubtitles)\.[a-z]{2,}(?:/[^\s]*)?"
        r"|(?:https?://)?(?:t\.me|instagram\.com|(?:www\.)?facebook\.com)/(?:goat[_-]?malayalam[_-]?subtitles|movie[_-]?mirror)/?",
        re.I,
    )
    matches = 0
    last_cue = None
    already_branded = False
    for index in range(0, len(parts), 2):
        block = parts[index]
        content = block.rstrip("\r\n")
        lines = content.splitlines()
        if len(lines) < 3 or not lines[0].strip().isdigit() or not re.match(r"^[ \t]*\d+:\d{2}:\d{2}[,.]\d{3}[ \t]*-->[ \t]*\d+:\d{2}:\d{2}[,.]\d{3}", lines[1]):
            continue
        body = lines[2:]
        last_cue = (index, block, content)
        branded = all(line in body for line in card)
        already_branded |= branded
        if cue_number == "auto":
            kept = [
                line for line in body
                if not promo.fullmatch(re.sub(r"</?(?:b|i|u|font)\b[^>]*>", "", line, flags=re.I).strip())
            ]
            if len(kept) == len(body):
                continue
            body = kept
        elif lines[0].strip() != str(cue_number):
            continue
        matches += 1
        newline = "\r\n" if "\r\n" in block else "\n"
        parts[index] = newline.join((*lines[:2], *body, *(() if branded else card))) + block[len(content):]
    if cue_number != "auto" and matches != 1:
        raise ValueError(f"SRT cue {cue_number} was not found uniquely. Check the cue number.")
    if use_last_cue and not matches and not already_branded:
        if last_cue is None:
            raise ValueError("No timed cues were found in this SRT.")
        index, block, content = last_cue
        newline = "\r\n" if "\r\n" in block else "\n"
        parts[index] = content + newline + newline.join(card) + block[len(content):]
    destination.write_bytes("".join(parts).encode("utf-8"))


def sync_timestamp(value):
    if not re.fullmatch(r"(?:[0-9]{1,3}:){0,2}[0-9]{1,5}", value):
        raise ValueError("Use a timestamp such as 12:30 or 01:12:30.")
    parts = list(map(int, value.split(":")))
    if any(part >= 60 for part in parts[1:]):
        raise ValueError("Minutes and seconds after a colon must be under 60.")
    return sum(part * 60**index for index, part in enumerate(reversed(parts)))


def retime_srt(source, destination, delay, start=0, length=None):
    timing = re.compile(r"^[ \t]*([0-9]+:[0-9]{2}:[0-9]{2}[,.][0-9]{3})[ \t]*-->[ \t]*([0-9]+:[0-9]{2}:[0-9]{2}[,.][0-9]{3})(.*)$")

    def milliseconds(value):
        h, m, s, ms = map(int, re.split(r"[:,.]", value))
        return ((h * 60 + m) * 60 + s) * 1000 + ms

    def timestamp(value):
        seconds, ms = divmod(value, 1000)
        minutes, seconds = divmod(seconds, 60)
        hours, minutes = divmod(minutes, 60)
        return f"{hours:02}:{minutes:02}:{seconds:02},{ms:03}"

    cues = []
    for block in re.split(r"\n[ \t]*\n", source.read_text(encoding="utf-8").strip()):
        lines = block.splitlines()
        match = timing.fullmatch(lines[1]) if len(lines) >= 3 else None
        if not match:
            continue
        begin, end = (milliseconds(value) + delay - start * 1000 for value in match.group(1, 2))
        begin = max(0, begin)
        if length is not None:
            end = min(math.ceil(length * 1000), end)
        if end > begin:
            cues.append("\n".join((
                str(len(cues) + 1), f"{timestamp(begin)} --> {timestamp(end)}{match[3]}", *lines[2:],
            )))
    destination.write_text("\n\n".join(cues) + "\n", encoding="utf-8")
    return bool(cues)


def automatic_preview_start(subtitles, duration):
    starts = []
    text = subtitles.read_text(encoding="utf-8")
    for block in re.split(r"\n[ \t]*\n", text.strip()):
        lines = block.splitlines()
        if len(lines) < 3:
            continue
        cue = re.match(r"[ \t]*([0-9]+:[0-9]{2}:[0-9]{2})[,.][0-9]{3}[ \t]*-->", lines[1])
        if not cue:
            continue
        seconds = sync_timestamp(cue[1])
        if duration is not None and seconds >= duration:
            continue
        dialogue = "JOIN CINEBUDDY" not in lines[2:] and any(
            re.search(r"[\u0d00-\u0d7f]", line) for line in lines[2:]
        )
        starts.append((not dialogue, seconds < 60, seconds))
    if not starts:
        raise ValueError("No subtitle cues were found within the video.")
    seconds = min(starts)[2]
    return max(0, seconds - 2)


@asynccontextmanager
async def make_sync_preview(video, subtitles, font, options, progress, *, burn=True, duration=None):
    start = options["--preview"]
    if duration is not None and start >= duration:
        raise ValueError("That timestamp is past the end of the movie.")
    with tempfile.TemporaryDirectory(dir=subtitles.parent) as directory:
        folder = Path(directory)
        preview_srt = folder / "preview.srt"
        length = min(SYNC_PREVIEW_SECONDS, duration - start) if duration is not None else SYNC_PREVIEW_SECONDS
        if not retime_srt(subtitles, preview_srt, options.get("--delay", 0), start, length):
            raise ValueError(f"There are no subtitle lines in those {SYNC_PREVIEW_SECONDS} seconds.")
        clip = folder / "clip.mp4"
        update = None
        if progress is not None:
            update = progress.encoding(length, "Creating the sync preview…")
            await update(0)
        await run_mux([
            "ffmpeg", "-nostdin", "-v", "error", "-ss", str(start), "-i", str(video),
            "-t", str(SYNC_PREVIEW_SECONDS), "-map", "0:V:0", "-map", "0:a:0?", "-map_metadata", "-1",
            "-c:v", "libx264", "-preset", "ultrafast", "-crf", "19", "-pix_fmt", "yuv420p",
            "-c:a", "aac", str(clip),
        ], update=update)
        if duration is not None:
            clip_duration = await video_duration(clip)
            if clip_duration is None or clip_duration + 1 < length:
                raise ValueError("The source did not provide a complete preview.")
        if burn:
            preview = folder / "sync-preview.mp4"
            await hardmux(clip, preview_srt, preview, font, options, progress=progress)
        else:
            preview = folder / "sync-preview.mkv"
            await softmux(clip, preview_srt, preview)
        yield preview


async def softmux(video, subtitles, output):
    with tempfile.TemporaryDirectory(dir=output.parent) as directory:
        subtitle_input = subtitles
        if subtitles.suffix.lower() == ".srt":
            subtitle_input = Path(directory) / "subtitle.srt"
            normalize_srt(subtitles, subtitle_input)
        args = [
            "ffmpeg", "-nostdin", "-v", "error", "-i", str(video), "-i", str(subtitle_input),
            "-map", "0:v", "-map", "0:a?", "-map", "1:s:0",
        ]
        if video.suffix == ".mkv":
            args += ["-map", "0:s?", "-map", "0:t?"]
        args += ["-c", "copy"]
        if subtitles.suffix.lower() == ".srt":
            args += ["-c:s:0", "srt"]
        args += [
            "-disposition:s", "-default", "-disposition:s:0", "+default",
            "-metadata:s:s:0", "title=Cine-buddy_malayalam Subtitles",
            "-metadata:s:s:0", "language=mal", str(output),
        ]
        await run_mux(args)


def malayalam_font():
    rachana = Path.home() / ".config/phone-softmux/Rachana-Regular.ttf"
    if rachana.is_file():
        return rachana
    directories = (
        Path.home() / ".config/phone-softmux",
        Path("/system/fonts"),
        Path("/product/fonts"),
        Path("/usr/share/fonts/truetype/noto"),
    )
    for family in ("NotoSerifMalayalam", "NotoSansMalayalam"):
        for directory in directories:
            for font in sorted(directory.glob(f"{family}*.ttf")):
                if "Bold" not in font.name:
                    return font
    return None


def hardmux_options(arguments):
    values = {}
    limits = {"--size": (10, 60), "--bottom": (0, 100), "--crf": (18, 30)}
    title = arguments.strip()
    while title.startswith("--"):
        parts = title.split(maxsplit=2)
        flag = parts[0]
        if flag not in limits or len(parts) < 2:
            raise ValueError("Use /hardmux [--size 10–60] [--bottom 0–100] [--crf 18–30] [Movie Name].")
        minimum, maximum = limits[flag]
        try:
            value = int(parts[1])
        except ValueError:
            value = minimum - 1
        if not minimum <= value <= maximum:
            raise ValueError(f"{flag} must be a whole number from {minimum} to {maximum}.")
        values[flag] = value
        title = parts[2] if len(parts) == 3 else ""
    return title, values


def render_rachana_srt(subtitle, font_path, width, height, options, report, stopped):
    from PIL import Image, ImageDraw, ImageFont, features

    if not features.check("raqm"):
        raise RuntimeError("Hardmux needs Pillow with libraqm support for Malayalam shaping.")
    scale = 4
    size = max(1, round(height * options.get("--size", 20) * 41 / (694 * 20)))
    font = ImageFont.truetype(str(font_path), size * scale, layout_engine=ImageFont.Layout.RAQM)
    line_height = round(size * 1.22)
    margin = round(height * options.get("--bottom", 36) / 360)
    band = min(height, math.ceil(min(height - margin, 8 * line_height) / 2) * 2)
    events = {0: []}

    def milliseconds(timestamp):
        hours, minutes, seconds, fraction = map(int, re.split(r"[:,.]", timestamp))
        return ((hours * 60 + minutes) * 60 + seconds) * 1000 + fraction

    timestamp = r"\d+:\d{2}:\d{2}[,.]\d{3}"
    cue = re.compile(rf"^({timestamp})\s+-->\s+({timestamp})[^\n]*\n(.+)", re.M | re.S)
    for index, block in enumerate(re.split(r"\n[ \t]*\n", subtitle.read_text(encoding="utf-8"))):
        match = cue.search(block)
        if not match:
            continue
        start, end = map(milliseconds, match.group(1, 2))
        if end <= start:
            continue
        lines = re.sub(r"</?(?:i|b|u|font)\b[^>]*>", "", match[3], flags=re.I).strip().splitlines()
        events.setdefault(start, []).append((index, lines))
        events.setdefault(end, []).append((index, None))

    if len(events) == 1:
        raise RuntimeError("No timed subtitle cues were found in the SRT.")
    active = {}
    Image.new("RGBA", (width, band)).save(subtitle.parent / "blank.png")
    entries = ["ffconcat version 1.0"]
    times = sorted(events)
    report(0, len(times))
    for index, start in enumerate(times):
        if stopped.is_set():
            return None
        for key, lines in events[start]:
            if lines is None:
                active.pop(key, None)
            else:
                active[key] = lines
        lines = []
        for cue_lines in active.values():
            for line in cue_lines:
                wrapped = ""
                for word in line.split():
                    candidate = f"{wrapped} {word}" if wrapped else word
                    if wrapped and font.getlength(candidate, language="ml") > width * scale * 0.9:
                        lines.append(wrapped)
                        wrapped = word
                    else:
                        wrapped = candidate
                if wrapped:
                    lines.append(wrapped)
        name = "blank.png"
        if lines:
            image = Image.new("RGBA", (width * scale, band * scale))
            draw = ImageDraw.Draw(image)
            first = band - len(lines) * line_height - round(size * 0.18)
            for row, line in enumerate(lines):
                position = (width * scale // 2, (first + row * line_height) * scale)
                style = dict(anchor="mt", font=font, language="ml", fill="white")
                draw.text(position, line, **style, stroke_width=7, stroke_fill="black")
                draw.text(position, line, **style, stroke_width=3, stroke_fill="white")
            name = f"cue-{index}.png"
            image.resize((width, band), Image.Resampling.LANCZOS).save(subtitle.parent / name, compress_level=1)
        entries.extend((f"file {name}", "option framerate 1000"))
        if index + 1 < len(times):
            entries.append(f"duration {(times[index + 1] - start) / 1000:.3f}")
        report(index + 1, len(times))
    (subtitle.parent / "overlay.ffconcat").write_text("\n".join(entries) + "\n", encoding="utf-8")
    return height - margin - band


async def hardmux(video, subtitles, output, font, options, progress=None):
    with tempfile.TemporaryDirectory(dir=output.parent) as directory:
        work = Path(directory)
        font_dir = work / "fonts"
        font_dir.mkdir()
        shutil.copyfile(font, font_dir / "Malayalam.ttf")
        subtitle = work / ("subtitle" + subtitles.suffix)
        if subtitle.suffix == ".srt":
            normalize_srt(subtitles, subtitle)
        else:
            shutil.copyfile(subtitles, subtitle)
        family = "Noto Serif Malayalam" if font.name.startswith("NotoSerif") else "Noto Sans Malayalam"
        if font.name == "Rachana-Regular.ttf":
            family = "Rachana"
        style = [
            f"FontName={family}", "Bold=0", "Alignment=2",
            "PrimaryColour=&H00FFFFFF", "OutlineColour=&H00000000", "BackColour=&H70000000",
            "BorderStyle=1", "Outline=0.75", "Shadow=0.45",
            f"FontSize={options.get('--size', 20)}",
            f"MarginV={options.get('--bottom', 36)}",
        ]
        subtitle_filter = f"subtitles={subtitle.name}:fontsdir=fonts:force_style='{','.join(style)}'"
        render_args = ["-map", "0:V:0", "-vf", subtitle_filter]
        if font.name == "Rachana-Regular.ttf" and subtitle.suffix == ".srt":
            dimensions = json.loads(await inspect_media(
                "ffprobe", "-v", "error", "-select_streams", "V:0",
                "-show_entries", "stream=width,height", "-of", "json", str(video),
            ))["streams"][0]
            current = (0, 0)
            stopped = Event()

            def report(completed, total):
                nonlocal current
                current = (completed, total)

            if progress is not None:
                await progress.show("Preparing Malayalam subtitles…\n░░░░░░░░░░ 0%")
            worker = asyncio.create_task(asyncio.to_thread(
                render_rachana_srt, subtitle, font, dimensions["width"], dimensions["height"], options,
                report, stopped,
            ))
            try:
                if progress is not None:
                    while not worker.done():
                        done, _ = await asyncio.wait((worker,), timeout=PROGRESS_INTERVAL)
                        if done:
                            break
                        completed, total = current
                        percent = min(99, completed * 100 // total) if total else 0
                        filled = percent // 10
                        await progress.show(
                            f"Preparing Malayalam subtitles…\n{'█' * filled}{'░' * (10 - filled)} {percent}%"
                        )
                y = await asyncio.shield(worker)
            except asyncio.CancelledError:
                stopped.set()
                await asyncio.gather(worker, return_exceptions=True)
                raise
            render_args = [
                "-f", "concat", "-safe", "0", "-i", "overlay.ffconcat",
                "-filter_complex", f"[0:V:0][1:v]overlay=y={y}:eof_action=pass[burned]", "-map", "[burned]",
            ]
        update = None
        if progress is not None:
            duration = await video_duration(video)
            update = progress.encoding(duration)
            await update(0)
        await run_mux([
            "ffmpeg", "-nostdin", "-v", "error", "-i", str(video),
            *render_args, "-map", "0:a?",
            "-c:v", "libx264", "-preset", "veryfast",
            "-crf", str(options.get("--crf", 23)), "-pix_fmt", "yuv420p",
            "-c:a", "copy", str(output),
        ], cwd=work, update=update)


async def run_mux(args, cwd=None, update=None):
    if update is not None:
        args = [args[0], "-nostats", "-progress", "pipe:1", *args[1:]]
    process = await asyncio.create_subprocess_exec(
        *args, cwd=cwd, stdout=asyncio.subprocess.PIPE if update is not None else None,
    )
    try:
        if update is not None:
            async for line in process.stdout:
                if line.startswith(b"out_time_us="):
                    value = line.partition(b"=")[2].strip()
                    if value.isdigit():
                        await update(int(value) / 1_000_000)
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


async def video_duration(path):
    try:
        data = json.loads(await inspect_media(
            "ffprobe", "-v", "error", "-select_streams", "V:0",
            "-show_entries", "stream=duration:format=duration", "-of", "json", str(path),
        ))
    except (OSError, TimeoutError, RuntimeError, ValueError):
        return None
    for entry in [*data.get("streams", []), data.get("format", {})]:
        try:
            duration = float(entry.get("duration", 0))
        except (TypeError, ValueError):
            continue
        if duration > 0 and math.isfinite(duration):
            return duration
    return None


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


def save_json(path, data):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=path.parent) as directory:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=directory, delete=False) as file:
            json.dump(data, file)
        Path(file.name).replace(path)


async def media_streams(path):
    probe = await inspect_media("ffprobe", "-v", "error", "-show_streams", "-of", "json", str(path))
    return json.loads(probe)["streams"]


async def combine_media(mode, inputs, output):
    args = ["ffmpeg", "-nostdin", "-v", "error"]
    if mode == "/merge":
        manifest = output.parent / "inputs.ffconcat"
        signatures = []
        for path in inputs:
            streams = await media_streams(path)
            signatures.append([
                tuple(stream.get(key) for key in (
                    "codec_type", "codec_name", "width", "height", "sample_rate", "channels", "time_base",
                ))
                for stream in streams if stream["codec_type"] in ("video", "audio", "subtitle")
            ])
        if any(signature != signatures[0] for signature in signatures[1:]):
            raise ValueError("These videos have different track layouts or formats. Choose matching clips.")
        manifest.write_text("".join(f"file {path.name}\n" for path in inputs), encoding="utf-8")
        args += ["-f", "concat", "-safe", "1", "-i", str(manifest), "-map", "0:v", "-map", "0:a?", "-map", "0:s?"]
    else:
        for path in inputs:
            args += ["-i", str(path)]
        args += ["-map", "0:v", "-map", "0:a?", "-map", "0:s?", "-map", "0:t?"]
        kind = "a" if mode == "/addaudio" else "s"
        for index in range(1, len(inputs)):
            args += ["-map", f"{index}:{kind}"]
    await run_mux([*args, "-c", "copy", str(output)])


async def main(setup=False, single_stream=False):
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
    storage = settings_path.parent / bot_id / str(owner)
    storage.mkdir(mode=0o700, parents=True, exist_ok=True)
    lock = (storage / "worker.lock").open("a")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        lock.close()
        raise SystemExit("This bot is already running in another Termux session.") from None

    local_folder = Path.home() / "storage/downloads/submux"
    work = storage / "current"
    checkpoint = work / "job.json"
    retained = work / "finished.mkv"
    pending = None
    srt_edit_until = None
    media_queue = None
    picker = None
    chosen = None
    saving = asyncio.Lock()
    prompting = asyncio.Lock()
    active = None

    def cleanup_sent(path):
        expires = int(path.name.split("-", 2)[1])
        delay = expires - time.time()
        if delay <= 0:
            shutil.rmtree(path, ignore_errors=True)
        else:
            asyncio.get_running_loop().call_later(delay, cleanup_sent, path)

    async def run_job(event):
        progress = None
        try:
            reply_id = event.message_id if isinstance(event, events.CallbackQuery.Event) else event.id
            job = json.loads(checkpoint.read_text(encoding="utf-8"))
            burn = job.get("mode") == "hardmux"
            async with asyncio.timeout((360 if burn else 90) * 60):
                if "--preview" in job.get("options", {}):
                    job.pop("preview_message", None)
                    save_json(checkpoint, job)
                label = "Uploading the finished MKV…" if retained.is_file() else "Preparing saved movie job…"
                progress = JobProgress(await event.reply(label))
                movie = job["movie"]
                video = work / ("movie" + movie["extension"])
                local_name = movie.get("local_name")
                subtitles = work / ("subtitles" + job["subtitle"]["extension"])
                output = work / "muxing.mkv"
                output.unlink(missing_ok=True)
                if not retained.is_file():
                    font = malayalam_font() if burn else None
                    if burn and font is None:
                        await progress.show("No Malayalam font found. Install the font described in the setup guide, then send /retry.")
                        return
                    source_size = movie["size"]
                    if local_name:
                        try:
                            video, info = local_movie(local_folder, local_name)
                        except ValueError as exc:
                            await progress.show(str(exc))
                            return
                        if (info.st_size, info.st_mtime_ns) != (source_size, movie["modified"]):
                            await progress.show("The local movie changed. Start a new local mux job for that file.")
                            return
                    previewing = "--preview" in job.get("options", {})
                    movie_remaining = 0 if local_name else max(0, source_size - stored_size(video))
                    required = (
                        (0 if previewing else source_size + movie_remaining)
                        + max(0, job["subtitle"]["size"] - stored_size(subtitles)) + STORAGE_BUFFER
                    )
                    if shutil.disk_usage(storage).free < required:
                        await progress.show(
                            f"Not enough free storage. Free space and send /retry. About {required / 1_000_000:.0f} MB is needed."
                        )
                        return
                    peer = await event.get_input_chat()
                    if not local_name and not previewing:
                        await progress.show("Downloading the movie…")
                        await download_input(
                            bot, peer, movie, video, progress, "Downloading the movie…",
                            streams=1 if single_stream else MOVIE_DOWNLOAD_STREAMS,
                        )
                    await progress.show("Downloading the subtitles…")
                    await download_input(bot, peer, job["subtitle"], subtitles, progress, "Downloading the subtitles…")
                    await progress.show("Burning subtitles into the video. This can take a while…" if burn else "Adding subtitles…")
                    edited = subtitles.with_name("cinebuddy-edited.srt")
                    shifted = subtitles.with_name("sync-adjusted.srt")
                    try:
                        options = job.get("options", {})
                        mux_subtitles = subtitles
                        if subtitles.suffix.lower() == ".srt":
                            try:
                                add_cinebuddy_card(subtitles, edited, options.get("--credits", "auto"))
                            except ValueError as exc:
                                await progress.show(str(exc) + " Start a new mux job with the correct cue number.")
                                return
                            mux_subtitles = edited
                        if "--preview" in options:
                            try:
                                await progress.show(f"Preparing the {SYNC_PREVIEW_SECONDS}-second sync preview…")
                                async with AsyncExitStack() as stack:
                                    source = video
                                    if not local_name and stored_size(video) != source_size:
                                        source = await stack.enter_async_context(telegram_preview_source(bot, peer, movie))
                                    duration = await video_duration(source)
                                    if options["--preview"] == "auto":
                                        options["--preview"] = automatic_preview_start(
                                            mux_subtitles, duration,
                                        )
                                        save_json(checkpoint, job)
                                    async with make_sync_preview(source, mux_subtitles, font, options, progress, burn=burn, duration=duration) as preview:
                                        label = "Uploading the sync preview…"
                                        await progress.show(label + "\n░░░░░░░░░░ 0%")
                                        async with progress.transfer(label, preview.stat().st_size) as update:
                                            preview_message = await bot.send_file(
                                                event.chat_id, str(preview), reply_to=reply_id,
                                                force_document=not burn, supports_streaming=burn,
                                                progress_callback=update,
                                                buttons=[
                                                    [Button.inline("−0.5 s Earlier", b"sync:earlier"),
                                                     Button.inline("Later +0.5 s", b"sync:later")],
                                                    [Button.inline("Try another scene", b"sync:scene"),
                                                     Button.inline("Approve & mux", b"sync:approve")],
                                                ],
                                                caption=(
                                                    f"Preview from {timedelta(seconds=options['--preview'])} "
                                                    f"with {options.get('--delay', 0):+d} ms delay.\n"
                                                    + ("" if burn else "Open the MKV in a player with subtitle track selection.\n")
                                                    + "/encode to approve. /syncpreview 12:30 +500 to test another timestamp or delay."
                                                ),
                                            )
                                        preview.replace(work / ("last-preview" + preview.suffix))
                                    job["preview_message"] = preview_message.id
                                    save_json(checkpoint, job)
                            except ValueError as exc:
                                await progress.show(f"{exc} Send /syncpreview with another timestamp.")
                                return
                            await progress.show("Preview sent. Waiting for /encode or /syncpreview.")
                            return
                        if options.get("--delay"):
                            if not retime_srt(mux_subtitles, shifted, options["--delay"]):
                                await progress.show("The subtitle delay leaves no cues. Start a new sync preview.")
                                return
                            mux_subtitles = shifted
                        if burn:
                            await hardmux(video, mux_subtitles, output, font, options, progress=progress)
                        else:
                            await softmux(video, mux_subtitles, output)
                        if output.stat().st_size > MAX_UPLOAD:
                            await progress.show("The finished MKV exceeds 2,000 MB. Use /discard to clear this job.")
                            return
                        if local_name:
                            _, info = local_movie(local_folder, local_name)
                            if (info.st_size, info.st_mtime_ns) != (source_size, movie["modified"]):
                                await progress.show("The movie changed during muxing. Start a new local job.")
                                return
                        output.replace(retained)
                    finally:
                        edited.unlink(missing_ok=True)
                        shifted.unlink(missing_ok=True)
                        output.unlink(missing_ok=True)
                if not local_name:
                    video.unlink(missing_ok=True)
                subtitles.unlink(missing_ok=True)
                await progress.show("Uploading the finished MKV…")
                upload_name = job["filename"]
                attributes = [types.DocumentAttributeFilename(upload_name)]
                thumb = None
                if thumbnail.is_file():
                    try:
                        attributes.append(await video_attribute(retained))
                        thumb = str(thumbnail)
                    except (OSError, TimeoutError, ValueError, RuntimeError, KeyError, IndexError) as exc:
                        print(f"Could not prepare the thumbnail: {type(exc).__name__}", flush=True)
                size = retained.stat().st_size
                async with progress.transfer("Uploading the finished MKV…", size) as update:
                    file = str(retained)
                    callback = update
                    if size > LARGE_UPLOAD_THRESHOLD and not single_stream:
                        file = await upload_movie_parts(bot, retained, upload_name, size, update)
                        callback = None
                    await bot.send_file(
                        event.chat_id, file, force_document=True, reply_to=reply_id,
                        mime_type="video/x-matroska",
                        attributes=attributes, thumb=thumb,
                        caption=upload_caption(upload_name), parse_mode="html",
                        progress_callback=callback,
                    )
                    expires = int(time.time()) + CLEANUP_DELAY + 1
                    sent = storage / f"sent-{expires}-{uuid4().hex}"
                    work.rename(sent)
                    cleanup_sent(sent)
        except asyncio.CancelledError:
            if progress is not None:
                await progress.show("Job stopped. Send /retry to continue from the saved files.")
            return
        except TimeoutError:
            if progress is not None:
                await progress.show("The transfer timed out. Send /retry to continue from the saved files.")
            return
        except Exception as exc:
            print(f"Movie job failed: {type(exc).__name__}", flush=True)
            detail = (
                "Upload failed. Send /retry to upload the saved MKV again."
                if retained.is_file() else
                "Job interrupted. Send /retry to continue from the saved files. Keep the original Telegram messages."
            )
            if progress is not None:
                await progress.show(detail)
            return
        await progress.show(
            "Done. Tap Keep in Downloads within 5 minutes to save a copy on your phone.",
            buttons=Button.inline("Keep in Downloads", f"keep:{sent.name}".encode()),
        )

    def picker_buttons(files, page):
        start = page * 8
        rows = [[Button.inline(name[:60], f"pick:{index}".encode())]
                for index, name in enumerate(files[start:start + 8], start)]
        navigation = []
        if page:
            navigation.append(Button.inline("Previous", f"page:{page - 1}".encode()))
        if start + 8 < len(files):
            navigation.append(Button.inline("Next", f"page:{page + 1}".encode()))
        return rows + ([navigation] if navigation else [])

    async def ask_for_subtitles(event, movie, filename, mode, options):
        nonlocal pending, srt_edit_until
        srt_edit_until = None
        local_name = movie.get("local_name")
        prompt = await event.reply(
            f"Using {local_name} from Download/submux.\nUpload name: {filename}\n"
            "Send your .srt or .ass document here within 10 minutes."
            if local_name else "Send your .srt or .ass subtitle document here within 10 minutes.",
            parse_mode=None,
        )
        pending = (movie, prompt.id, time.monotonic() + 600, filename, mode, options)

    def select_local(name):
        source, info = local_movie(local_folder, name)
        if info.st_size <= 0:
            raise ValueError("The local movie is empty. Finish downloading it first.")
        if info.st_size >= MAX_UPLOAD:
            raise ValueError("Choose a movie under 2,000 MB so the MKV can fit Telegram’s upload limit.")
        return {"local_name": source.name, "extension": source.suffix.lower(),
                "size": info.st_size, "modified": info.st_mtime_ns}

    async def handle_sync(event, command, custom):
        nonlocal active, pending
        running = active is not None and not active.done()
        if running or prompting.locked():
            await event.reply("Wait for the current job to finish or send /cancel.")
            return
        if not checkpoint.is_file():
            await event.reply("Start with /hardmux --preview 12:30 and send an SRT.")
            return
        job = json.loads(checkpoint.read_text(encoding="utf-8"))
        options = job.get("options", {})
        if "--preview" not in options:
            await event.reply("There is no saved sync preview. Start with /hardmux --preview 12:30.")
            return
        if command == "/encode":
            del options["--preview"]
        else:
            try:
                fields = custom.split()
                if not 1 <= len(fields) <= 2:
                    raise ValueError("Use /syncpreview 12:30 or /syncpreview 12:30 +500.")
                start = sync_timestamp(fields[0])
                delay = int(fields[1]) if len(fields) == 2 else options.get("--delay", 0)
                if abs(delay) > 600_000:
                    raise ValueError("Use a delay within ±600000 milliseconds.")
            except ValueError as exc:
                await event.reply(str(exc), parse_mode=None)
                return
            options.update({"--preview": start, "--delay": delay})
        save_json(checkpoint, job)
        pending = None
        active = asyncio.create_task(run_job(event))
        return

    @bot.on(events.CallbackQuery())
    async def handle_button(event):
        nonlocal picker, chosen, pending
        if not event.is_private or event.sender_id != owner:
            return
        action, _, value = event.data.decode("ascii", errors="replace").partition(":")
        if action == "keep" and re.fullmatch(r"sent-[0-9]+-[0-9a-f]{32}", value):
            if saving.locked():
                await event.answer("A copy is already being saved.")
                return
            async with saving:
                sent = storage / value
                try:
                    if int(value.split("-")[1]) <= time.time():
                        raise FileNotFoundError
                    job = json.loads((sent / "job.json").read_text(encoding="utf-8"))
                    await event.answer("Saving to Downloads…")
                    name = await asyncio.to_thread(
                        keep_movie, sent / "finished.mkv", local_folder.parent, job["filename"],
                    )
                except (OSError, ValueError, KeyError):
                    await event.respond("Could not save the copy. It may have expired, or Downloads may be full or inaccessible.")
                    return
                await event.respond(f"Saved in Downloads as {name}.", parse_mode=None)
            return
        if (active is not None and not active.done()) or prompting.locked():
            await event.answer("A movie job is already in progress.")
            return
        if action in ("pick", "page") and value.isdecimal():
            async with prompting:
                if picker is None or picker[0] != event.message_id or picker[1] <= time.monotonic():
                    await event.answer("Open a new movie picker.", alert=True)
                    return
                _, _, files, mode, options = picker
                index = int(value)
                if action == "page" and index * 8 < len(files):
                    await event.answer()
                    await event.edit(buttons=picker_buttons(files, index))
                elif action == "pick" and index < len(files):
                    try:
                        movie = select_local(files[index])
                    except ValueError as exc:
                        await event.answer(str(exc), alert=True)
                        return
                    picker = None
                    await event.answer()
                    prompt = await event.respond(
                        f"Selected {movie['local_name']}. Reply here with the upload name, or /same to keep it.",
                        buttons=Button.force_reply(), parse_mode=None,
                    )
                    chosen = (prompt.id, time.monotonic() + 600, movie, mode, options)
            return
        if action == "sync" and value in ("earlier", "later", "scene", "approve"):
            try:
                job = json.loads(checkpoint.read_text(encoding="utf-8"))
                options = job["options"]
                if job.get("preview_message") != event.message_id or "--preview" not in options:
                    raise ValueError
            except (OSError, ValueError, KeyError):
                await event.answer("Use the buttons on the latest preview.", alert=True)
                return
            delay = options.get("--delay", 0)
            if value == "approve":
                await handle_sync(event, "/encode", "")
            else:
                start = options["--preview"]
                if value == "scene":
                    start += SYNC_PREVIEW_SECONDS
                else:
                    delay += -500 if value == "earlier" else 500
                await handle_sync(event, "/syncpreview", f"{start} {delay}")
            await event.answer()

    async def send_edited_srt(event, message):
        if message is None or not message.document or extension(message) != ".srt":
            await event.reply("Send an .srt document, or reply to one with /editsrt.")
            return
        try:
            async with asyncio.timeout(300):
                with tempfile.TemporaryDirectory(dir=storage) as directory:
                    folder = Path(directory)
                    source = folder / "source.srt"
                    base = output_filename(message.file.name or "subtitles", "").removesuffix(".mkv")
                    base = base[:-4] if base.lower().endswith(".srt") else base
                    output = folder / (base + ".CineBuddy.srt")
                    if not await bot.download_media(message, file=str(source)):
                        raise OSError("Subtitle download failed.")
                    add_cinebuddy_card(source, output, "auto", use_last_cue=True)
                    await bot.send_file(event.chat_id, str(output), force_document=True, reply_to=event.id)
        except UnicodeError:
            await event.reply("I couldn’t read this subtitle encoding. Save the SRT as UTF-8 and try again.")
        except ValueError as exc:
            await event.reply(str(exc), parse_mode=None)
        except (OSError, TimeoutError, errors.RPCError):
            await event.reply("Couldn’t download or send the edited SRT. Try /editsrt again.")

    async def run_media_job(event, mode, items, choice=""):
        progress = JobProgress(await event.reply("Preparing media…"))
        try:
            sizes = [item["size"] for item in items]
            if shutil.disk_usage(storage).free < 2 * sum(sizes) + STORAGE_BUFFER:
                raise ValueError("Free more storage in Termux and try again.")
            async with asyncio.timeout(90 * 60):
                with tempfile.TemporaryDirectory(dir=storage) as directory:
                    folder = Path(directory)
                    peer = await event.get_input_chat()
                    inputs = []
                    for index, item in enumerate(items):
                        path = folder / f"input-{index}{item['extension']}"
                        label = f"Downloading file {index + 1} of {len(items)}…"
                        await progress.show(label)
                        await download_input(bot, peer, item, path, progress, label)
                        if mode == "/addsubs" and index and path.suffix == ".srt":
                            normalized = path.with_name(f"normalized-{index}.srt")
                            add_cinebuddy_card(path, normalized, "auto")
                            path = normalized
                        inputs.append(path)
                    if mode == "/extracttracks":
                        streams = await media_streams(inputs[0])
                        tracks = {str(stream["index"]): stream for stream in streams
                                  if stream["codec_type"] in ("audio", "subtitle")}
                        if not tracks:
                            raise ValueError("This video has no audio or subtitle tracks.")
                        if not choice:
                            lines = [
                                f"{index}. {stream['codec_type']} · {stream['codec_name']} · "
                                f"{stream.get('tags', {}).get('language', 'und')}"
                                for index, stream in tracks.items()
                            ]
                            await progress.show("Reply to the original video with /extracttracks NUMBER.\n" + "\n".join(lines))
                            return
                        if choice not in tracks:
                            raise ValueError("Track number not found. Use /extracttracks to list the tracks.")
                        stream = tracks[choice]
                        suffix = {"subrip": ".srt", "ass": ".ass", "ssa": ".ass"}.get(
                            stream["codec_name"], ".mka" if stream["codec_type"] == "audio" else ".mks",
                        )
                        output = folder / f"track-{choice}{suffix}"
                        await progress.show("Extracting the selected track…")
                        await run_mux(["ffmpeg", "-nostdin", "-v", "error", "-i", str(inputs[0]),
                                       "-map", f"0:{choice}", "-c", "copy", str(output)])
                    else:
                        output = folder / {"/merge": "merged.mkv", "/addaudio": "audio-added.mkv",
                                           "/addsubs": "subtitles-added.mkv"}[mode]
                        await progress.show("Combining media…")
                        await combine_media(mode, inputs, output)
                    size = output.stat().st_size
                    if size > MAX_UPLOAD:
                        raise ValueError("The output exceeds the 2,000 MB upload limit.")
                    label = "Uploading the result…"
                    await progress.show(label)
                    async with progress.transfer(label, size) as update:
                        source = str(output)
                        callback = update
                        if size > LARGE_UPLOAD_THRESHOLD and not single_stream:
                            source = await upload_movie_parts(bot, output, output.name, size, update)
                            callback = None
                        await bot.send_file(event.chat_id, source, force_document=True, reply_to=event.id,
                                            progress_callback=callback)
            await progress.show("Done. The result is in this chat.")
        except asyncio.CancelledError:
            await progress.show("Media operation cancelled.")
            raise
        except ValueError as exc:
            await progress.show(str(exc))
        except (OSError, RuntimeError, errors.RPCError):
            await progress.show("The media operation failed. Check that the files and tracks are supported, then try again.")

    @bot.on(events.NewMessage(incoming=True, from_users=owner))
    async def handle(event):
        nonlocal active, pending, picker, chosen, srt_edit_until, media_queue
        if not event.is_private:
            return
        command, _, custom = event.raw_text.strip().partition(" ")
        command = command.split("@", 1)[0]
        running = active is not None and not active.done()
        if command in ("/merge", "/addaudio", "/addsubs", "/extracttracks", "/muxnow"):
            if running or prompting.locked():
                await event.reply("A movie job is already in progress.")
                return
            async with prompting:
                if command == "/muxnow":
                    if media_queue is None or len(media_queue[1]) < 2:
                        await event.reply("Queue at least two files with /merge, /addaudio, or /addsubs first.")
                        return
                    mode, items = media_queue
                    media_queue = None
                    active = asyncio.create_task(run_media_job(event, mode, items))
                    return
                items = []
                if command != "/merge":
                    movie = await event.get_reply_message()
                    if extension(movie) not in VIDEO_TYPES or not movie.document or not movie.file.size:
                        await event.reply(f"Reply to an MP4 or MKV video with {command}.")
                        return
                    if movie.file.size >= MAX_UPLOAD:
                        await event.reply("Choose a movie smaller than 2,000 MB.")
                        return
                    items.append(telegram_input(movie, extension(movie)))
                if command == "/extracttracks":
                    active = asyncio.create_task(run_media_job(event, command, items, custom.strip()))
                    return
                pending = picker = chosen = srt_edit_until = None
                media_queue = (command, items)
                label = {"/merge": "MP4 or MKV clips in order",
                         "/addaudio": "audio documents", "/addsubs": "SRT or ASS documents"}[command]
                await event.reply(f"Send {label} here, then send /muxnow. Use /cancel to clear the queue.")
            return
        if command == "/cancel" and media_queue is not None and not running:
            media_queue = None
            await event.reply("Media queue cleared.")
            return
        if command in ("/editsrt", "/softmux", "/hardmux", "/softmuxlocal", "/hardmuxlocal"):
            media_queue = None
        if media_queue is not None and event.document and not running and not prompting.locked():
            mode, items = media_queue
            allowed = {"/merge": VIDEO_TYPES, "/addaudio": AUDIO_TYPES, "/addsubs": SUBTITLE_TYPES}[mode]
            suffix = extension(event.message)
            size = event.file.size
            limit = 10 if mode == "/merge" else 11
            if suffix not in allowed or not size:
                await event.reply("Send a supported file as a Telegram document.")
            elif len(items) >= limit:
                await event.reply("Queue is full. Send /muxnow.")
            elif sum(item["size"] for item in items) + size >= MAX_UPLOAD:
                await event.reply("The queued files must total less than 2,000 MB.")
            else:
                items.append(telegram_input(event.message, suffix))
                await event.reply(f"Queued {len(items)} files. Send another or /muxnow.")
            return
        if command == "/editsrt":
            if event.reply_to_msg_id:
                srt_edit_until = None
                await send_edited_srt(event, await event.get_reply_message())
            elif pending is not None and pending[2] > time.monotonic():
                await event.reply("Reply to the SRT with /editsrt, or cancel the pending mux request first.")
            else:
                srt_edit_until = time.monotonic() + 600
                await event.reply("Send the SRT here within 10 minutes. I’ll send back the CineBuddy edition.")
            return
        if srt_edit_until is not None:
            if srt_edit_until <= time.monotonic() or command in (
                "/cancel", "/discard", "/softmux", "/hardmux", "/softmuxlocal", "/hardmuxlocal",
            ):
                srt_edit_until = None
                if command == "/cancel" and not running and pending is None and picker is None and chosen is None:
                    await event.reply("SRT edit request cancelled.")
                    return
            elif extension(event.message) == ".srt":
                srt_edit_until = None
                await send_edited_srt(event, event.message)
                return
        if chosen is not None and (event.reply_to_msg_id == chosen[0] or command == "/same") and (command == "/same" or not command.startswith("/")) and not running and not prompting.locked():
            _, expires, movie, mode, options = chosen
            chosen = None
            if expires <= time.monotonic():
                await event.reply("The selection expired. Open the movie picker again.")
            elif event.raw_text.strip():
                title = "" if command == "/same" else event.raw_text.strip()
                async with prompting:
                    await ask_for_subtitles(event, movie, output_filename(movie["local_name"], title), mode, options)
            return
        if command == "/cancel":
            if running:
                if not active.cancelling():
                    active.cancel()
                await event.reply("Stopping the job. You can continue with /retry.")
            elif pending is not None or picker is not None or chosen is not None:
                pending = picker = chosen = None
                await event.reply("Subtitle request cancelled.")
            else:
                await event.reply("No job is running.")
            return
        if command in ("/syncpreview", "/encode"):
            await handle_sync(event, command, custom)
            return
        if command == "/retry":
            if running or prompting.locked():
                await event.reply("A movie job is already in progress.")
            elif not checkpoint.is_file():
                await event.reply("There is no saved job to retry.")
            else:
                if custom.strip():
                    try:
                        job = json.loads(checkpoint.read_text(encoding="utf-8"))
                        job["filename"] = output_filename(job["filename"], custom.strip())
                        save_json(checkpoint, job)
                    except (OSError, ValueError, KeyError, TypeError):
                        await event.reply("Could not update the saved job name. Send /retry to try its existing name.")
                        return
                pending = None
                active = asyncio.create_task(run_job(event))
            return
        if command == "/discard":
            if running or prompting.locked():
                await event.reply("Stop the current job with /cancel first.")
            else:
                pending = picker = chosen = None
                if work.exists():
                    shutil.rmtree(work)
                await event.reply("Saved job cleared from this phone.")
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
        if command == "/commands":
            await event.reply(
                "Submuxbot commands\n\n" + "\n".join(
                    f"/{name} — {description}" for name, description in BOT_COMMANDS
                ),
                parse_mode=None,
            )
            await register_commands(bot, event)
            return
        if command in ("/start", "/help"):
            await event.reply("Send me an MP4 or MKV, reply to it with /softmux, then send the SRT or ASS file here. Use /hardmux to burn subtitles into the picture. Use /softmuxlocal or /hardmuxlocal by itself to open the local movie picker. To choose the output filename, use /softmux Your movie name. For local files, use /hardmuxlocal Exact file.mkv | New name. Use /retry New name to rename a saved job. Use /cancel to pause a job, /retry to continue it, or /discard to clear saved files. Reply to a photo with /setthumb to save an upload thumbnail. Use /clearthumb to remove it. Use /editsrt to get an edited SRT by itself. Send /commands for the full list.")
            if command == "/start":
                await register_commands(bot, event)
            return

        if command in ("/softmux", "/hardmux", "/softmuxlocal", "/hardmuxlocal"):
            if running or prompting.locked():
                await event.reply("A movie is already being processed.")
                return
            async with prompting:
                local = command.endswith("local")
                mode = command[1:].removesuffix("local")
                if mode == "hardmux" and malayalam_font() is None:
                    await event.reply("No Malayalam font found. Install the font described in the setup guide first.")
                    return
                try:
                    credit_cue = None
                    preview_start = None
                    if custom.split(maxsplit=1)[:1] == ["--preview"]:
                        fields = custom.split(maxsplit=2)
                        if len(fields) < 2:
                            raise ValueError("Use --preview followed by a timestamp, such as 12:30.")
                        preview_start = sync_timestamp(fields[1])
                        custom = fields[2] if len(fields) == 3 else ""
                    if custom.strip().split(maxsplit=1)[:1] == ["--credits"]:
                        fields = custom.split(maxsplit=2)
                        if len(fields) < 2 or not re.fullmatch(r"auto|[1-9][0-9]{0,8}", fields[1]):
                            raise ValueError("Use --credits auto, or --credits followed by an existing SRT cue number.")
                        credit_cue = "auto" if fields[1] == "auto" else int(fields[1])
                        custom = fields[2] if len(fields) == 3 else ""
                    title, options = hardmux_options(custom) if mode == "hardmux" else (custom.strip(), {})
                    if preview_start is not None:
                        options["--preview"] = preview_start
                    if credit_cue is not None:
                        options["--credits"] = credit_cue
                    if local:
                        source_name, separator, upload_title = title.partition(" | ")
                        if separator and not upload_title.strip():
                            raise ValueError("Put the new upload name after |.")
                        if not title:
                            files = sorted(
                                (path.name for path in local_folder.iterdir()
                                 if path.suffix.lower() in VIDEO_TYPES and path.is_file() and not path.is_symlink()),
                                key=str.casefold,
                            )
                            if not files:
                                raise ValueError("Put an MP4 or MKV in Download/submux first.")
                            message = await event.reply("Choose a movie from Download/submux.", buttons=picker_buttons(files, 0))
                            pending = chosen = None
                            picker = (message.id, time.monotonic() + 600, files, mode, options)
                            return
                        movie = select_local(source_name.strip())
                        filename = output_filename(movie["local_name"], upload_title.strip())
                    else:
                        message = await event.get_reply_message()
                        suffix = extension(message)
                        if suffix not in VIDEO_TYPES or not message.document or not message.file.size:
                            raise ValueError(f"Reply to an MP4 or MKV movie with {command}.")
                        movie = telegram_input(message, suffix)
                        filename = output_filename(message.file.name, title)
                    if movie["size"] >= MAX_UPLOAD:
                        raise ValueError("Choose a movie under 2,000 MB so the MKV can fit Telegram’s upload limit.")
                except (OSError, ValueError) as exc:
                    detail = str(exc) if isinstance(exc, ValueError) else "I can’t read Download/submux. Check Termux storage access."
                    await event.reply(detail, parse_mode=None)
                    return
                picker = chosen = None
                await ask_for_subtitles(event, movie, filename, mode, options)
            return

        if pending is None or event.reply_to_msg_id not in (None, pending[1]):
            return
        if running or prompting.locked():
            return
        subtitle_type = extension(event.message)
        if subtitle_type not in SUBTITLE_TYPES:
            if event.reply_to_msg_id == pending[1]:
                await event.reply("Please send an .srt or .ass document.")
            return
        movie, _, expires, filename, mode, options = pending
        if time.monotonic() > expires:
            pending = None
            retry_command = f"/{mode}local" if "local_name" in movie else f"/{mode}"
            await event.reply(f"This request expired. Start again with {retry_command}.")
            return
        if "--preview" in options and subtitle_type != ".srt":
            await event.reply("Sync preview needs an SRT file. Send the SRT here.")
            return
        if "--credits" in options and subtitle_type != ".srt":
            await event.reply("The CineBuddy card needs an SRT file. Send the SRT here.")
            return
        subtitle = event.message
        if not subtitle.document or not subtitle.file.size:
            await event.reply("Telegram did not provide the subtitle file size. Send it as a document.")
            return
        movie_copies = 1 if "local_name" in movie else 2
        required = subtitle.file.size + STORAGE_BUFFER
        if subtitle_type != ".srt":
            required += movie_copies * movie["size"]
        available = shutil.disk_usage(storage).free
        if available < required:
            await event.reply(
                f"Not enough free space on the phone. About {required / 1_000_000:.0f} MB required "
                f"and {available / 1_000_000:.0f} MB available. Free some space and send the subtitle again."
            )
            return
        pending = None
        if work.exists():
            shutil.rmtree(work)
        if subtitle_type == ".srt":
            options.setdefault("--preview", "auto")
        job = {
            "filename": filename, "mode": mode, "options": options,
            "movie": movie, "subtitle": telegram_input(subtitle, subtitle_type),
        }
        save_json(checkpoint, job)
        active = asyncio.create_task(run_job(event))

    try:
        for completed in storage.glob("sent-[0-9]*-*"):
            cleanup_sent(completed)
        await bot.start(bot_token=token)
        account = await bot.get_me()
        if remember:
            try:
                save_json(settings_path, settings)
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
        try:
            await bot.disconnect()
        finally:
            lock.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--setup", action="store_true", help="enter login details again")
    parser.add_argument("--single-stream", action="store_true", help="transfer one chunk at a time")
    args = parser.parse_args()
    try:
        asyncio.run(main(setup=args.setup, single_stream=args.single_stream))
    except KeyboardInterrupt:
        print("\nBot stopped.")
