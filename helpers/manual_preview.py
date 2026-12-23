"""Manual track selection and preview with a verified local fallback."""
import asyncio
import errno
import re
from contextlib import asynccontextmanager
from pathlib import Path

from pyrogram.errors import FloodWait, RPCError

from helpers.display_progress import edit_mux_progress, stage_progress
from helpers.media_cleanup import run_manual_mux
from helpers.mux_integrity import verified_download
from helpers.partial_video import PartialVideo
from helpers.subtitle_preview import preview_subtitle_tracks, subtitle_preview


def fallback_path(user_id, movie):
    media = movie.video or movie.document
    if not media or not media.file_size or not re.fullmatch(r"[\w-]+", media.file_unique_id or ""):
        raise ValueError("Video identity or size unavailable. Send the video again.")
    return Path("downloads") / str(user_id) / str(movie.id) / f"verified-{media.file_unique_id}.video"


def cached_video(user_id, movie):
    path = fallback_path(user_id, movie)
    try:
        if path.is_file() and path.stat().st_size == (movie.video or movie.document).file_size:
            return str(path.absolute())
    except FileNotFoundError:
        pass
    return None


async def download_source(client, movie, user_id, status, current):
    label = "Downloading and verifying the approved video…"
    await edit_mux_progress(status, label)
    progress = stage_progress(status, label, unit="bytes", transfer_details=True)

    async def update(done, total):
        if not current():
            raise asyncio.CancelledError
        await progress(done, total)

    try:
        return await verified_download(
            PartialVideo(client, movie, fallback_path(user_id, movie), current), movie,
            file_name=fallback_path(user_id, movie), verify_video=True,
            progress=update,
        )
    except FloodWait as exc:
        raise ValueError(f"Telegram rate limit. Retry in {exc.value} seconds.") from exc
    except RPCError as exc:
        raise ValueError(f"Telegram download failed ({type(exc).__name__}). Send the video again.") from exc
    except OSError as exc:
        if exc.errno == errno.ENOSPC:
            raise ValueError("Insufficient disk space for the full video.") from exc
        raise ValueError("Could not save or verify the video on the server.") from exc


@asynccontextmanager
async def manual_preview(client, movie, user_id, status, tracks, position, current, *, approved=False):
    if not current():
        raise ValueError("Queue changed.")
    local = cached_video(user_id, movie)
    if not local and approved:
        local = await run_manual_mux(download_source(client, movie, user_id, status, current))
        if isinstance(local, asyncio.CancelledError) or not local or not current():
            raise ValueError("Video download cancelled.")
    partial = info = None
    if not local:
        partial = PartialVideo(client, movie, fallback_path(user_id, movie), current)
        info = await partial.inspect()
    if not current():
        raise ValueError("Queue changed.")
    if position == "skip":
        existing = info["streams"] if info else await preview_subtitle_tracks(client, movie, local=local)
        yield None, None, existing
    else:
        async with subtitle_preview(client, movie, tracks, status=status, position=position,
                                    local=local, partial=partial, info=info) as result:
            yield result
