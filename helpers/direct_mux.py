import asyncio
import logging
import re
from pathlib import Path

from PIL import Image
from pyrogram.errors import FloodWait, RPCError

from config import Config
from helpers.database import getUserMergeSettings
from helpers.output_name import MEDIA_SUFFIXES, RELEASE_DETAILS


DESTINATION_CHANNEL_ID = -1001639304104
MAX_FILE_BYTES = 2_000_000_000
logger = logging.getLogger(__name__)
EPISODE = re.compile(r"(?i)(?<![a-z0-9])s(\d{1,3})[ ._-]*e(\d{1,4})(?!\d)")
YEAR = re.compile(r"(?<!\w)(?:19|20)\d{2}(?!\w)")

MOVIE_TITLE_ALIASES = {
    ("qué tan lejos", "2006"): "que tan lejos",
    ("how much further", "2006"): "que tan lejos",
    ("el cuerpo", "2012"): "the body",
    ("el cuerpo aka the body", "2012"): "the body",
    ("el laberinto del fauno", "2006"): "pans labyrinth",
    ("auf der anderen seite", "2007"): "the edge of heaven",
}
KNOWN_SUBTITLE_YEARS = {
    "the color of paradise": "1999",
    "the edge of heaven": "2007",
}


def normalize_title(title):
    title = re.sub(r"['’]", "", title.casefold())
    return re.sub(r"[^\w]+|_", " ", title).strip()


def media_key(name, subtitle=False):
    stem = Path(name).stem if subtitle else MEDIA_SUFFIXES.sub("", name)
    stem = re.sub(r"(?i)^@(?:cine_budd_y|cc_links|cc)(?:[. _-]+|$)", "", stem)
    stem = re.sub(r"^(?:\[[^\]]+\][. _-]*)+", "", stem)
    episodes = list(EPISODE.finditer(stem))
    if episodes:
        if len(episodes) != 1:
            return None
        episode = episodes[0]
        if re.match(r"(?i)[ ._-]*e\d|[ ._]*-\d{1,4}(?![a-z0-9])", stem[episode.end():]):
            return None
        title = stem[:episode.start()]
        title = re.sub(r"[. _(-]+(?:19|20)\d{2}[) ._-]*$", "", title)
        identifier = f"s{int(episode[1])}e{int(episode[2])}"
    else:
        tags = RELEASE_DETAILS.search(stem)
        title_part = stem[:tags.start()] if tags else stem
        years = list(YEAR.finditer(title_part.replace("_", ".")))
        if not years:
            title = normalize_title(re.split(r"(?i)[. _-]+msone(?:[. _-]|$)", title_part, maxsplit=1)[0])
            year = KNOWN_SUBTITLE_YEARS.get(title) if subtitle else None
            return f"{title}:{year}" if year else None
        year = years[-1]
        title = title_part[:year.start()]
        identifier = year[0]
    title = normalize_title(title)
    title = MOVIE_TITLE_ALIASES.get((title, identifier), title)
    return f"{title}:{identifier}" if title else None


async def owner_thumbnail(client, folder):
    owner_settings = await asyncio.to_thread(getUserMergeSettings, int(Config.OWNER))
    file_id = (owner_settings or {}).get("thumbnail")
    if not file_id:
        return None
    try:
        source = await client.download_media(str(file_id), file_name=str(folder / "thumbnail-original.jpg"))
        if not source:
            return None
        thumbnail = folder / "thumbnail.jpg"
        with Image.open(source) as image:
            image.thumbnail((320, 320))
            image.convert("RGB").save(thumbnail, "JPEG", quality=85, optimize=True)
        return str(thumbnail) if thumbnail.stat().st_size < 200_000 else None
    except FloodWait:
        raise
    except (OSError, ValueError, RPCError):
        logger.warning("Could not prepare the owner's mux thumbnail.")
        return None
