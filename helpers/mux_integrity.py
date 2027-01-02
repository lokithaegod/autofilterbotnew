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


async def packet_times(path):
    raw = await media_command(
        "ffprobe", "-v", "error", "-fflags", "+genpts", "-select_streams", "v:0", "-show_packets",
        "-show_entries", "packet=pts_time,duration_time", "-of", "csv=p=0", str(path), timeout=600)
    def parse():
        from array import array
        stamps = array("d")
        end = -math.inf
        for line in raw.splitlines():
            if not line:
                continue
            pts, length, *_ = line.split(b",")
            start = float(pts)
            span = 0 if length == b"N/A" else float(length)
            if not math.isfinite(start) or not math.isfinite(span) or span < 0:
                raise ValueError("Invalid packet time")
            stamps.append(start)
            end = max(end, start + span)
        if len(stamps) < 2 or end <= min(stamps):
            raise ValueError("Missing video timeline")
        return stamps, end - min(stamps)
    return await asyncio.to_thread(parse)


async def check_payloads(source, output, expected_audio, preserve_audio):
    inputs = ["-map", "0:v:0"]
    outputs = inputs.copy()
    if preserve_audio:
        outputs += ["-map", "0:a?"]
        if expected_audio is None:
            inputs += ["-map", "0:a?"]
        else:
            for stream in expected_audio:
                inputs += ["-map", f"0:{stream['index']}"]

    async def payload(path, mapping):
        digest = await media_command("ffmpeg", "-nostdin", "-v", "error", "-xerror", "-i", str(path),
                                     *mapping, "-c", "copy", "-f", "streamhash", "-", timeout=900)
        if not digest.strip():
            raise MuxIntegrityError("Missing stream hashes.")
        return digest
    if await payload(source, inputs) != await payload(output, outputs):
        raise MuxIntegrityError("Retained media packets changed.")


async def verify_timeline(source, output, summary):
    try:
        before, src = await packet_times(source)
        after, dst = await packet_times(output)
    except (ValueError, TimeoutError, OSError) as exc:
        raise MuxIntegrityError(f"{summary} · Cannot verify packet times.") from exc
    if len(before) != len(after) or abs(src - dst) > .1:
        raise MuxIntegrityError(f"{summary} · Video packets {len(before)}/{len(after)}, {src:.3f}/{dst:.3f}s")
    shift = after[0] - before[0]
    if abs(shift) > .1 or any(abs(b - a - shift) > .05 for a, b in zip(before, after)):
        raise MuxIntegrityError(f"{summary} · Video timestamps changed.")
    return dst


def subtitle_overrun(metadata, duration):
    last = 0
    for stream in metadata["streams"]:
        if stream.get("codec_type") == "subtitle":
            try:
                last = max(last, video_duration({}, stream))
            except MuxIntegrityError:
                continue
    return max(0, last - duration)


async def validate_mux(source, output, original, *, preserve_audio=True, minimum_ratio=0.75, expected_subtitles=None, expected_audio=None, repaired=False):
    removed = expected_audio is not None and len(expected_audio) < sum(
        s["codec_type"] == "audio" for s in original["streams"]
    )
    if removed:
        # A large intentionally removed soundtrack can exceed the normal size allowance.
        # Check the retained packet payloads below instead of assuming a size ratio.
        minimum_ratio = 0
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
    delta = output_duration - duration
    mismatch = abs(delta) > max(2.0, duration * 0.005)
    summary = f"Duration source {duration:.3f}s, output {output_duration:.3f}s, delta {delta:+.3f}s"
    if mismatch or repaired:
        logger.warning("%s · verifying video packet times", summary)
        output_duration = await verify_timeline(source, output, summary)
    if removed or mismatch or repaired:
        try:
            await check_payloads(source, output, expected_audio, preserve_audio)
        except (ValueError, TimeoutError, OSError) as exc:
            raise MuxIntegrityError(f"{summary} · Retained media packets changed or unverifiable.") from exc
    overrun = subtitle_overrun(finished, output_duration)
    if overrun > .5:
        logger.warning("Subtitle track extends %.3fs beyond video · %s", overrun, summary)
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
