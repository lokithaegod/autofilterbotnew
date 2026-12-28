"""Use saved artwork only for local video documents."""
import asyncio
from contextlib import asynccontextmanager
import logging
from pathlib import Path
import tempfile

from PIL import Image

DOWNLOADS = Path("downloads")


def resize(source, dest):
    try:
        with Image.open(source) as image:
            image.thumbnail((320, 320))
            image.convert("RGB").save(dest, "JPEG", quality=85, optimize=True)
        if 0 < dest.stat().st_size < 200000:
            return str(dest)
    except (OSError, ValueError, Image.DecompressionBombError):
        logging.warning("Could not prepare saved thumbnail")


@asynccontextmanager
async def cover(operation, args, kwargs):
    name = getattr(operation, "__name__", "")
    pos = {"send_document": 1, "reply_document": 0}.get(name)
    source = kwargs.get("document", args[pos] if pos is not None and len(args) > pos else None)
    if (pos is None or kwargs.get("thumb") or not isinstance(source, (str, Path))
            or Path(source).suffix.lower() not in (".mkv", ".mp4", ".webm", ".avi", ".mov", ".m4v")):
        yield
        return
    bound = getattr(operation, "__self__", None)
    if name == "send_document":
        chat = kwargs.get("chat_id", args[0] if args else None)
        client = bound
    else:
        chat = getattr(getattr(bound, "chat", None), "id", None)
        client = getattr(bound, "_client", None)
    if not isinstance(chat, int) or chat <= 0:
        yield
        return
    with tempfile.TemporaryDirectory(prefix="cb-thumb-") as folder:
        cached = DOWNLOADS / f"{chat}_thumb.jpg"
        thumb = None
        if cached.is_file():
            thumb = await asyncio.to_thread(resize, cached, Path(folder) / "cover.jpg")
        if not thumb and client is not None:
            from config import Config
            if chat == int(Config.OWNER):
                from helpers.direct_mux import owner_thumbnail
                from helpers.telegram_flood import retry_flood_wait
                thumb = await retry_flood_wait("batch-download", owner_thumbnail, client, Path(folder))
        if thumb:
            kwargs["thumb"] = thumb
        yield
