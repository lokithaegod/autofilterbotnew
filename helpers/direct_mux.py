import asyncio
import logging
import re
import unicodedata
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
    ("el cuerpo", "2012"): "the body",
    ("el cuerpo aka the body", "2012"): "the body",
    ("edge of heaven", "2007"): "the edge of heaven",
    ("auf der anderen seite", "2007"): "the edge of heaven",
    ("yasamin kiyisinda", "2007"): "the edge of heaven",
    ("pan s labyrinth", "2006"): "pans labyrinth",
    ("el laberinto del fauno", "2006"): "pans labyrinth",
    ("the colour of paradise", "1999"): "the color of paradise",
    ("color of paradise", "1999"): "the color of paradise",
    ("colour of paradise", "1999"): "the color of paradise",
    ("rang e khoda", "1999"): "the color of paradise",
    ("the color of god", "1999"): "the color of paradise",
    ("how much further", "2006"): "que tan lejos",
    ("how much farther", "2006"): "que tan lejos",
    ("lola rennt", "1998"): "run lola run",
    ("3 monkeys", "2008"): "three monkeys",
    ("uc maymun", "2008"): "three monkeys",
    ("silence of the lambs", "1991"): "the silence of the lambs",
    ("luo ye gui gen", "2007"): "getting home",
    ("落叶归根", "2007"): "getting home",
    ("godfather", "1972"): "the godfather",
    ("the godfather part 1", "1972"): "the godfather",
    ("the godfather part i", "1972"): "the godfather",
    ("godfather 1", "1972"): "the godfather",
    ("passion of the christ", "2004"): "the passion of the christ",
    ("the passion of christ", "2004"): "the passion of the christ",
    ("cidade de deus", "2002"): "city of god",
    ("hotaru no haka", "1988"): "grave of the fireflies",
    ("grave of fireflies", "1988"): "grave of the fireflies",
    ("time crimes", "2007"): "timecrimes",
    ("los cronocrimenes", "2007"): "timecrimes",
    ("motorcycle diaries", "2004"): "the motorcycle diaries",
    ("diarios de motocicleta", "2004"): "the motorcycle diaries",
    ("akira kurosawas dreams", "1990"): "dreams",
    ("yume", "1990"): "dreams",
    ("ncfom", "2007"): "no country for old men",
    ("stree2", "2024"): "stree 2",
    ("stree ii", "2024"): "stree 2",
    ("stree 2 sarkate ka aatank", "2024"): "stree 2",
}
KNOWN_SUBTITLE_YEARS = {
    "the body": "2012",
    "el cuerpo": "2012",
    "el cuerpo aka the body": "2012",
    "the edge of heaven": "2007",
    "edge of heaven": "2007",
    "auf der anderen seite": "2007",
    "yasamin kiyisinda": "2007",
    "pans labyrinth": "2006",
    "pan s labyrinth": "2006",
    "el laberinto del fauno": "2006",
    "the color of paradise": "1999",
    "the colour of paradise": "1999",
    "color of paradise": "1999",
    "colour of paradise": "1999",
    "rang e khoda": "1999",
    "the color of god": "1999",
}
EXTRA_RELEASE_DETAILS = re.compile(
    r"(?i)(?:^|[. _-])(?:dvd[. _-]?(?:rip|remux)|remastered|xvid|h[. _-]?26[45]|aac|ac3|dts|msone)(?=$|[. _-])"
)


def normalize_title(title):
    title = unicodedata.normalize("NFKD", title.casefold().replace("ı", "i"))
    title = "".join(c for c in title if not unicodedata.combining(c))
    title = re.sub(r"['’]", "", title)
    return re.sub(r"[^\w]+|_", " ", title).strip()


def media_key(name, subtitle=False, *, allow_missing=False):
    stem = Path(name).stem if subtitle else MEDIA_SUFFIXES.sub("", name)
    stem = re.sub(r"(?:\s*\(\d+\))+$", "", stem)
    stem = re.sub(r"(?i)^(?:(?:@(?:cine_budd_y|cc_links|cc)(?:[. _-]+|$)|\[(?:cc|cine_budd_y)\][. _-]*))+", "", stem)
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
        tags = min((m for m in (RELEASE_DETAILS.search(stem), EXTRA_RELEASE_DETAILS.search(stem)) if m), key=lambda m: m.start(), default=None)
        title_part = stem[:tags.start()] if tags else stem
        years = list(YEAR.finditer(title_part.replace("_", ".")))
        if not years:
            title = normalize_title(re.split(r"(?i)[. _-]+msone(?:[. _-]|$)", title_part, maxsplit=1)[0])
            year = ("unknown" if allow_missing else KNOWN_SUBTITLE_YEARS.get(title)) if subtitle else None
            canonical = MOVIE_TITLE_ALIASES.get((title, year), title)
            return f"{canonical}:{year}" if year else None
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
