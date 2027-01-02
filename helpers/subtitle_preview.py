import asyncio
import json
import logging
import re
import tempfile
from contextlib import asynccontextmanager, nullcontext
from pathlib import Path
from uuid import uuid4

from pyrogram.errors import RPCError

from helpers.display_progress import edit_mux_progress, stage_progress

logger = logging.getLogger(__name__)

SUBTITLE_TITLE = "cinebuddy malayalam sub"
PREVIEW_SECONDS = 30
CHUNK_SIZE = 1024 * 1024
PREVIEW_BUDGET = 64 * CHUNK_SIZE
TIMING = re.compile(
    r"([0-9]+:[0-9]{2}:[0-9]{2}[,.][0-9]{3})\s*-->\s*"
    r"([0-9]+:[0-9]{2}:[0-9]{2}[,.][0-9]{3})"
)


def milliseconds(timestamp):
    hours, minutes, seconds, fraction = map(int, re.split(r"[:,.]", timestamp))
    return ((hours * 60 + minutes) * 60 + seconds) * 1000 + fraction


def timestamp(value):
    seconds, fraction = divmod(value, 1000)
    minutes, seconds = divmod(seconds, 60)
    hours, minutes = divmod(minutes, 60)
    return f"{hours:02}:{minutes:02}:{seconds:02},{fraction:03}"


def srt_cues(text):
    for block in re.split(r"\n[ \t]*\n", text.strip()):
        lines = block.splitlines()
        timing = TIMING.match(lines[1]) if len(lines) >= 3 else None
        if timing:
            yield milliseconds(timing[1]), milliseconds(timing[2]), "\n".join(lines[2:])


def clip_cues(cues, start, seconds=PREVIEW_SECONDS):
    result = []
    for begin, end, body in cues:
        begin = max(0, begin - start)
        end = min(seconds * 1000, end - start)
        if end > begin:
            result.append(f"{len(result) + 1}\n{timestamp(begin)} --> {timestamp(end)}\n{body}")
    return "\n\n".join(result) + "\n" if result else ""


@asynccontextmanager
async def preview_video_source(client, message):
    media = message.video or message.document
    size = media.file_size
    budget = min(PREVIEW_BUDGET, size)
    path = "/" + uuid4().hex
    clients = set()

    async def serve(reader, writer):
        nonlocal budget
        task = asyncio.current_task()
        clients.add(task)
        try:
            async with asyncio.timeout(20):
                header = (await reader.readuntil(b"\r\n\r\n")).decode("ascii")
            request, *headers = header.split("\r\n")
            method, target, _ = request.split()
            if method not in ("GET", "HEAD") or target != path:
                writer.write(b"HTTP/1.1 404 Not Found\r\nConnection: close\r\n\r\n")
                return
            range_value = next((line[6:].strip() for line in headers if line.lower().startswith("range:")), None)
            match = re.fullmatch(r"bytes=(\d+)-(\d*)", range_value or "")
            start = int(match[1]) if match else 0
            end = min(size - 1, int(match[2])) if match and match[2] else size - 1
            if (range_value is not None and not match) or not 0 <= start <= end:
                writer.write(f"HTTP/1.1 416 Range Not Satisfiable\r\nContent-Range: bytes */{size}\r\nConnection: close\r\n\r\n".encode())
                return
            status = "206 Partial Content" if match else "200 OK"
            content_range = f"Content-Range: bytes {start}-{end}/{size}\r\n" if match else ""
            writer.write(
                f"HTTP/1.1 {status}\r\nAccept-Ranges: bytes\r\n{content_range}"
                f"Content-Length: {end - start + 1}\r\nConnection: close\r\n\r\n".encode()
            )
            await writer.drain()
            if method == "HEAD":
                return
            offset = start // CHUNK_SIZE
            position = offset * CHUNK_SIZE
            limit = end // CHUNK_SIZE - offset + 1
            stream = client.stream_media(message, limit=limit, offset=offset)
            try:
                while position <= end and not reader.at_eof():
                    cost = min(CHUNK_SIZE, size - position)
                    if cost > budget:
                        return
                    budget -= cost
                    async with asyncio.timeout(25):
                        chunk = await anext(stream)
                        writer.write(chunk[max(0, start - position):end - position + 1])
                        await writer.drain()
                    position += CHUNK_SIZE
            finally:
                await stream.aclose()
        except (OSError, ValueError, EOFError, asyncio.LimitOverrunError, StopAsyncIteration, RPCError):
            pass
        finally:
            writer.close()
            clients.discard(task)

    server = await asyncio.start_server(serve, "127.0.0.1", 0)
    try:
        yield f"http://127.0.0.1:{server.sockets[0].getsockname()[1]}{path}"
    finally:
        server.close()
        await server.wait_closed()
        for task in tuple(clients):
            task.cancel()
        await asyncio.gather(*clients, return_exceptions=True)


async def media_duration(path):
    try:
        value = await media_command(
            "ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(path),
            timeout=20,
        )
        return float(value)
    except (ValueError, OSError, TimeoutError):
        return None


class PreviewStreamError(ValueError):
    pass


class MissingPacketTimestamp(ValueError):
    pass


_ffmpeg_slot = asyncio.Semaphore(1)


async def media_command(*args, **options):
    if args[0] == "ffmpeg":
        async with _ffmpeg_slot:
            return await _execute(*args, **options)
    return await _execute(*args, **options)


async def _execute(*args, timeout=150, progress=None, duration=None):
    if progress is not None:
        await progress(0, duration)
        args = (args[0], "-nostats", "-progress", "pipe:1", *args[1:])
    with tempfile.TemporaryFile() as error_log:
        process = await asyncio.create_subprocess_exec(
            *args, stdout=asyncio.subprocess.PIPE,
            stderr=error_log,
        )
        try:
            async with asyncio.timeout(timeout):
                if progress is None:
                    stdout, _ = await process.communicate()
                else:
                    stdout = b""
                    async for line in process.stdout:
                        key, _, value = line.strip().partition(b"=")
                        if key == b"out_time_us" and value.isdigit():
                            await progress(int(value) / 1_000_000, duration)
                    await process.wait()
            if process.returncode:
                error_log.seek(max(0, error_log.tell() - 4096))
                detail = error_log.read().decode("utf-8", errors="replace").strip()
                detail = re.sub(r"https?://[^\s'\"]+", "[redacted URL]", detail)
                logger.warning("%s exited with status %s: %s", args[0], process.returncode, detail or "(no stderr)")
                if "Stream ends prematurely" in detail:
                    raise PreviewStreamError("The video stream ended early.")
                if "non-monotonic dts" in detail.lower() or "non monotonically increasing dts" in detail.lower():
                    raise MissingPacketTimestamp("Non-monotonic DTS in output stream.")
                if "Can't write packet with unknown timestamp" in detail:
                    raise MissingPacketTimestamp("The muxer could not write a packet without a timestamp.")
                if args[0] == "ffprobe":
                    raise ValueError("FFprobe could not read video metadata.")
                raise ValueError(f"FFmpeg failed with status {process.returncode}. Check input tracks.")
            if progress is not None and duration:
                await progress(duration, duration)
            return stdout
        finally:
            if process.returncode is None:
                process.kill()
                await process.wait()


def parse_preview_time(text):
    match = re.fullmatch(r"(?:(\d{1,4}):)?([0-5]?\d):([0-5]\d)(?:[.,](\d{1,3}))?", text.strip())
    if not match:
        raise ValueError("Enter a timestamp like 00:42:15 or 42:15.")
    hours, minutes, seconds, fraction = match.groups()
    return ((int(hours or 0) * 60 + int(minutes)) * 60 + int(seconds)) * 1000 + int((fraction or "").ljust(3, "0"))


def preview_start(cues, duration, position):
    if isinstance(position, int):
        if duration and position >= duration:
            raise ValueError("The timestamp is past the end of the video.")
        return position
    if position == "end":
        if not duration:
            raise ValueError("Duration unknown. Choose a timestamp instead.")
        return max(0, duration - PREVIEW_SECONDS * 1000)
    starts = [begin for begin, end in cues if end > begin and (not duration or begin < duration)]
    if not starts:
        return 0 if position == "beginning" else (duration or 0) // 2
    if position == "beginning":
        return max(0, min(starts) - 2000)
    midpoint = (duration or max(end for _, end in cues)) // 2
    return max(0, min(starts, key=lambda start: abs(start - midpoint)) - 2000)


async def probe_preview_source(url):
    raw = await preview_command(
        url, "ffprobe", "-v", "error", "-select_streams", "s", "-show_entries",
        "stream=index:stream_tags=title,language:format=duration", "-of", "json", url,
    )
    try:
        return json.loads(raw)
    except json.JSONDecodeError as exc:
        raise PreviewStreamError("FFprobe returned invalid video metadata.") from exc


async def preview_command(source, *args, **kwargs):
    try:
        return await media_command(*args, **kwargs)
    except FileNotFoundError as exc:
        raise ValueError(f"{args[0]} is missing on the server.") from exc
    except (ValueError, TimeoutError) as exc:
        if source.startswith("http://"):
            raise PreviewStreamError(f"{args[0]} could not read the Telegram video stream.") from exc
        if isinstance(exc, TimeoutError):
            raise ValueError(f"{args[0]} timed out reading the downloaded video.") from exc
        raise


async def preview_subtitle_tracks(client, movie, *, local=None):
    async with (nullcontext(local) if local else preview_video_source(client, movie)) as url:
        return (await probe_preview_source(url)).get("streams", [])


async def verify_preview_video(sample, expected):
    # A subtitle or audio packet can make a truncated video appear 30 seconds long.
    try:
        raw = await media_command(
            "ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
            "packet=pts_time", "-of", "json", str(sample), timeout=15,
        )
        times = [float(p["pts_time"]) for p in json.loads(raw).get("packets", []) if "pts_time" in p]
    except (ValueError, TimeoutError) as exc:
        raise PreviewStreamError("Could not verify the local preview.") from exc
    if not times or min(times) > 0.5 or max(times) < expected - 0.5:
        raise PreviewStreamError("The local preview has incomplete video.")


@asynccontextmanager
async def subtitle_preview(client, movie, subtitles, status=None, position="beginning", *, local=None, partial=None, info=None,
                           catalog=None, audio_index=None, sync_cues=None, seconds=PREVIEW_SECONDS):
    with tempfile.TemporaryDirectory(prefix="merge-preview-") as directory:
        folder = Path(directory)
        tracks = [sync_cues] if sync_cues is not None else []
        for index, message in enumerate(subtitles):
            file = await client.download_media(message, file_name=str(folder / f"track-{index}"))
            if not file:
                raise ValueError("Could not download a subtitle file.")
            if catalog is not None:
                details = await media_command("ffprobe", "-v", "error", "-show_streams", "-of", "json", file)
                catalog["uploads"].append(json.loads(details))
            data = await media_command("ffmpeg", "-v", "error", "-i", file, "-map", "0:s:0", "-f", "srt", "-")
            tracks.append(list(srt_cues(data.decode("utf-8-sig"))))
        if status is not None:
            await edit_mux_progress(status, "Reading video duration and existing subtitle tracks…")
        source = nullcontext(local) if local or partial else preview_video_source(client, movie)
        async with source as url:
            info = info or await probe_preview_source(url)
            existing = info.get("streams", [])
            try:
                duration = round(float(info.get("format", {}).get("duration")) * 1000)
            except (ValueError, TypeError, OverflowError):
                duration = None
            cues = [(begin, end) for track in tracks for begin, end, _ in track]
            if tracks and not any(end > begin for begin, end in cues):
                raise ValueError("No timed subtitle cues were found.")
            start = preview_start(cues, duration, position)
            maps = ["-map", "0:v:0", "-map", "0:a:0?" if audio_index is None else f"0:{audio_index}"]
            inputs = []
            for track in tracks:
                text = clip_cues(track, start, seconds)
                if text:
                    path = folder / f"preview-{len(inputs)}.srt"
                    path.write_text(text, encoding="utf-8")
                    inputs.extend(("-i", str(path)))
                    maps.extend(("-map", f"{len(inputs) // 2}:s:0"))
            sample = folder / "subtitle-preview.mkv"
            metadata = []
            title, language = ("Sync check", "und") if sync_cues is not None else (SUBTITLE_TITLE, "mal")
            for index in range(len(inputs) // 2):
                metadata += [f"-metadata:s:s:{index}", f"title={title}",
                             f"-metadata:s:s:{index}", f"language={language}"]
            if inputs:
                metadata += ["-disposition:s:0", "default"]
            async def render(source, options):
                await preview_command(
                    source, "ffmpeg", "-nostdin", "-v", "error", *options,
                    "-ss", str(start / 1000), "-i", source, *inputs, *maps,
                    "-t", str(seconds), "-vf", r"scale=-2:min(480\,ih)",
                    "-c:v", "libx264", "-preset", "ultrafast", "-threads", "2", "-c:a", "aac",
                    "-c:s", "srt", *metadata, str(sample),
                    progress=stage_progress(status, "Creating the sync sample…") if status else None,
                    duration=seconds,
                )
                if partial:
                    expected = min(seconds, (duration - start) / 1000) if duration else seconds
                    await verify_preview_video(sample, expected)

            if not partial:
                await render(url, [])
            else:
                if status is not None:
                    await edit_mux_progress(status, "Reading only the selected video segment…")
                try:
                    staged = await partial.stage_preview(folder / "input.video", start, duration, audio_index, seconds)
                    try:
                        await render(staged, ["-protocol_whitelist", "file"])
                    except (ValueError, TimeoutError) as err:
                        raise PreviewStreamError("Incomplete staged preview.") from err
                except (PreviewStreamError, TimeoutError) as exc:
                    # Never retry queue changes, FloodWait, exhausted budgets or failed uploads.
                    if not partial.current() or partial.blocked:
                        raise
                    sample.unlink(missing_ok=True)
                    logger.info("Retrying preview via bounded local ranges (%s)", type(exc).__name__)
                    if status is not None:
                        await edit_mux_progress(status, "Retrying with a partial stream…")
                    async with preview_video_source(partial, movie) as stream:
                        try:
                            await render(stream, ["-protocol_whitelist", "http,tcp", "-format_whitelist", "mov,matroska,webm"])
                        except (ValueError, TimeoutError) as err:
                            if partial.blocked:
                                raise partial.blocked from err
                            if not partial.current():
                                raise ValueError("Queue changed.") from err
                            raise PreviewStreamError("Could not verify the partial clip. Try another timestamp.") from err
                if not partial.current():
                    raise ValueError("Queue changed.")
        yield sample, timestamp(start), existing
