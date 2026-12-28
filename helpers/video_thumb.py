"""Give local video document uploads a frame if no custom cover was supplied."""
import asyncio
from contextlib import asynccontextmanager
import logging
from pathlib import Path
import subprocess
import tempfile


def frame(source, dest):
    for seconds in ("5", "0"):
        try:
            subprocess.run(["ffmpeg","-nostdin","-loglevel","error","-y",
                "-ss",seconds,"-i",str(source),"-map","0:V:0","-frames:v","1",
                "-vf","scale=320:320:force_original_aspect_ratio=decrease:force_divisible_by=2",
                "-threads","1","-q:v","4",str(dest)], check=True,timeout=12,
                stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
            if dest.is_file() and 0 < dest.stat().st_size < 200000:
                return str(dest)
        except (OSError, subprocess.SubprocessError):
            continue
    logging.warning("No video frame available for document thumbnail")


@asynccontextmanager
async def cover(operation, args, kwargs):
    name = getattr(operation,"__name__","")
    pos = {"send_document":1, "reply_document":0}.get(name)
    if pos is None or kwargs.get("thumb"):
        yield
        return
    source = kwargs.get("document",args[pos] if len(args)>pos else None)
    if not isinstance(source,(str,Path)) or Path(source).suffix.lower() not in (".mkv",".mp4",".webm",".avi",".mov",".m4v"):
        yield
        return
    with tempfile.TemporaryDirectory(prefix="cb-thumb-") as folder:
        thumb = await asyncio.to_thread(frame,Path(source).resolve(),Path(folder)/"cover.jpg")
        if thumb:
            kwargs["thumb"] = thumb
        yield
