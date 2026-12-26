import asyncio
import json
import logging
import math
import tempfile
from pathlib import Path

from pyrogram.errors import InternalServerError

from helpers.subtitle_preview import media_command

logger = logging.getLogger(__name__)


class MuxIntegrityError(ValueError):
    pass


async def verified_download(client, source, *, file_name, verify_video=False, **kwargs):
    media = getattr(source, "video", None) or getattr(source, "document", None) or source
    expected = getattr(media, "file_size", None)
    target = Path(file_name).absolute()
    target.parent.mkdir(parents=True, exist_ok=True)
    for attempt in range(3):
        with tempfile.TemporaryDirectory(prefix=".incoming-", dir=target.parent) as temporary:
            download = Path(temporary) / target.name
            try:
                result = await client.download_media(source, file_name=str(download), **kwargs)
                actual = download.stat().st_size if result and download.is_file() else 0
                if actual and (not expected or actual == expected):
                    if verify_video:
                        await check_video(download)
                    download.replace(target)
                    return str(target)
                failure = f"Downloaded {actual} bytes; expected {expected or 'a nonempty file'}."
            except MuxIntegrityError as exc:
                failure = str(exc)
            except (InternalServerError, TimeoutError, ConnectionError) as exc:
                failure = f"Telegram download interrupted ({type(exc).__name__})."
            logger.warning("Download integrity check failed on attempt %s: %s", attempt + 1, failure)
        if attempt < 2:
            await asyncio.sleep(2 ** attempt)
    raise MuxIntegrityError(f"Download failed after 3 attempts. {failure}")


async def check_video(path):
    metadata = await probe_media(path)
    if not any(s.get("codec_type") == "video" for s in metadata.get("streams", [])):
        raise MuxIntegrityError("FFprobe found no video track. Check the original file.")


async def probe_media(path, *, deep=False):
    try:
        data = await media_command(
            "ffprobe", "-v", "error", "-show_streams", "-show_format", "-of", "json",
            *(("-probesize", "32000000", "-analyzeduration", "30000000") if deep else ()),
            str(path), timeout=45,
        )
        info = json.loads(data)
    except (ValueError, OSError, TimeoutError) as exc:
        raise MuxIntegrityError("FFprobe could not read the file. Check for a damaged or unsupported source.") from exc
    return info


def _mux_layout(info):
    streams = info.get("streams") if isinstance(info, dict) else None
    if not isinstance(streams, list) or not streams:
        raise MuxIntegrityError("FFprobe returned no streams.")
    layout = set()
    for stream in streams:
        if not isinstance(stream, dict) or not stream.get("codec_type") or not isinstance(stream.get("index"), int):
            raise MuxIntegrityError("FFprobe returned incomplete track metadata.")
        if stream["codec_type"] in ("audio", "subtitle", "video"):
            layout.add((stream["index"], stream["codec_type"]))
    return layout


async def probe_mux_input(path):
    """Retry missing codec metadata locally, without re-downloading the video."""
    info = await probe_media(path)
    layout = _mux_layout(info)
    for deep in (False, True):
        missing = next((s for s in info["streams"] if s["codec_type"] in ("audio", "subtitle")
                        and s.get("codec_name") in (None, "", "unknown")), None)
        if missing is None:
            return info
        if deep:
            raise MuxIntegrityError(
                f"Unknown {missing['codec_type']} codec on track {missing['index']}. No tracks were dropped."
            )
        info = await probe_media(path, deep=True)
        if not layout.issubset(_mux_layout(info)):
            raise MuxIntegrityError("Track layout changed between FFprobe scans.")


def video_duration(metadata, video):
    value = video.get("duration")
    if value in (None, "N/A"):
        stamp = video.get("tags", {}).get("DURATION", "")
        try:
            hours, minutes, seconds = map(float, stamp.split(":"))
            value = hours * 3600 + minutes * 60 + seconds
        except ValueError:
            value = metadata.get("format", {}).get("duration")
    try:
        duration = float(value)
    except (ValueError, TypeError) as exc:
        raise MuxIntegrityError("Video duration could not be verified.") from exc
    if not math.isfinite(duration) or duration <= 0:
        raise MuxIntegrityError("Video duration is invalid.")
    return duration


async def validate_mux(source, output, original, *, preserve_audio=True, minimum_ratio=0.75, expected_subtitles=None, expected_audio=None):
    if expected_audio is not None and len(expected_audio) < sum(
        s["codec_type"] == "audio" for s in original["streams"]
    ):
        # A large intentionally removed soundtrack can exceed the normal size allowance.
        # Check the retained packet payloads below instead of assuming a size ratio.
        minimum_ratio = 0
        inputs = ["-map", "0:v:0"]
        for stream in expected_audio:
            inputs += ["-map", f"0:{stream['index']}"]
        async def payload(path, mapping):
            return await media_command("ffmpeg", "-v", "error", "-i", str(path), *mapping,
                                       "-c", "copy", "-f", "streamhash", "-", timeout=600)
        if await payload(source, inputs) != await payload(output, ["-map", "0:v:0", "-map", "0:a?"]):
            raise MuxIntegrityError("Retained media packets changed.")
    if Path(output).stat().st_size < Path(source).stat().st_size * minimum_ratio:
        raise MuxIntegrityError("Muxed output is unexpectedly smaller than the source.")
    finished = await probe_media(output)
    source_video = next((s for s in original["streams"] if s["codec_type"] == "video"), None)
    output_video = next((s for s in finished["streams"] if s["codec_type"] == "video"), None)
    if not source_video or not output_video:
        raise MuxIntegrityError("The source or output has no video stream.")
    fields = ("codec_name", "width", "height")
    if any(source_video.get(field) != output_video.get(field) for field in fields):
        raise MuxIntegrityError("The video codec or dimensions changed unexpectedly.")
    def subtitle_codecs(metadata):
        return [s.get("codec_name") for s in metadata["streams"] if s["codec_type"] == "subtitle"]

    if expected_subtitles is None:
        expected_subtitles = subtitle_codecs(original)
    if subtitle_codecs(finished) != expected_subtitles:
        raise MuxIntegrityError("Subtitle track count or codecs differ from the requested output.")
    if not preserve_audio and any(s["codec_type"] == "audio" for s in finished["streams"]):
        raise MuxIntegrityError("Audio removal failed.")
    if preserve_audio:
        def audio_signature(metadata):
            return [
                (s.get("codec_name"), s.get("channels"), s.get("sample_rate"))
                for s in metadata["streams"] if s["codec_type"] == "audio"
            ]
        if audio_signature(original if expected_audio is None else {"streams": expected_audio}) != audio_signature(finished):
            raise MuxIntegrityError("Audio tracks changed unexpectedly.")
    duration = video_duration(original, source_video)
    output_duration = video_duration(finished, output_video)
    if abs(duration - output_duration) > max(2.0, duration * 0.005):
        raise MuxIntegrityError("Muxed video duration differs from the source.")
    for fraction in (0.15, 0.95):
        progress = await media_command(
            "ffmpeg", "-nostdin", "-v", "error", "-xerror", "-ss", str(output_duration * fraction),
            "-threads", "1", "-i", str(output), "-map", "0:v:0", "-frames:v", "1",
            "-progress", "pipe:1", "-f", "null", "-", timeout=30,
        )
        if not any(line.startswith(b"frame=") and line[6:].strip().isdigit() and int(line[6:]) > 0
                   for line in progress.splitlines()):
            raise MuxIntegrityError("Muxed video could not be played at a seek point.")
    return finished
