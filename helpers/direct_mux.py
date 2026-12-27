import asyncio
import logging
import unicodedata
import re
from difflib import SequenceMatcher

from PIL import Image
from pyrogram.errors import FloodWait, RPCError

from config import Config
from helpers.database import Database, getUserMergeSettings
from helpers.output_name import EPISODE, EPISODE_RANGE, MEDIA_SUFFIXES, RELEASE_DETAILS, strip_release_prefix, episode_markers


DESTINATION_CHANNEL_ID = -1001639304104
MAX_FILE_BYTES = 2_000_000_000
logger = logging.getLogger(__name__)
YEAR = re.compile(r"(?<!\w)(?:19|20)\d{2}(?!\w)")

MOVIE_TITLE_ALIASES = {
    ("terminator 2", "1991"): "terminator 2 judgment day",
    ("terminator 2 judgement day", "1991"): "terminator 2 judgment day",
    ("ghandi", "1982"): "gandhi",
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
    title = unicodedata.normalize("NFC", title)
    title = "".join(c if c.isalnum() or unicodedata.category(c).startswith("M") else " " for c in title)
    title = " ".join(title.split())
    return re.sub(r"\bspider man\b", "spiderman", title)


def pairing_name(name):
    """Normalize Telegram separators for matching only. Keep original file identities."""
    name = unicodedata.normalize("NFC", name)
    name = re.sub(r"[\u200b\u200e\u200f\u2060\ufeff\u202a-\u202e\u2066-\u2069]", "", name)
    name = re.sub(r"[\u2010-\u2015\u2212]", "-", name)
    name = re.sub(r"[\s\u00b7\u2022\uff0e]+", " ", name).strip()
    return re.sub(r"(?i)(?:[._ -]+(srt|mkv|mp4|ass|ssa|vtt))(?:[._ -]*\(\d+\))?\.\1$", r".\1", name)


def episode_year(name):
    stem = pairing_name(name)
    # Exclude the episode marker itself and numbers inside codec/quality tags.
    years = re.findall(r"(?i)(?<!\d)(?:19|20)\d{2}(?![a-z0-9])", EPISODE.sub(".", stem))
    return years[-1] if years else None


def strip_forwarded_credit(stem):
    """Remove a forwarded subtitle credit without folding Unicode in the title."""
    title, mark, credit = stem.rpartition("©")
    if not mark:
        return stem
    credit = unicodedata.normalize("NFKC", credit).strip(" ._-")
    if not re.fullmatch(r"(?i)@?(?:team|ടീം)[. _-]*goat", credit):
        return stem
    # Telegram forwards can retain the original extension before the credit.
    return re.sub(r"(?i)[. _-]+(?:srt|ass|ssa|vtt|sub)$", "", title.rstrip(" ._-"))


def media_key(name, subtitle=False, *, allow_yearless=False):
    name = pairing_name(name)
    stem = re.sub(r"(?i)(?:\.(?:srt|ass|ssa|vtt|sub))+$", "", name) if subtitle else MEDIA_SUFFIXES.sub("", name)
    if subtitle:
        stem = strip_forwarded_credit(stem)
    stem = strip_release_prefix(stem)
    episodes = list(EPISODE.finditer(stem))
    if episodes:
        if len(episodes) != 1:
            return None
        episode = episodes[0]
        if EPISODE_RANGE.search(stem):
            return None
        before = stem[:episode.start()].strip(" ._-[]()")
        title = before or stem[episode.end():]
        if subtitle:
            title = re.sub(r"(?i)(?<=malayalam)[. _-]*\(\d+\)$", "", title)
        title = re.sub(r"[()\[\]]", ".", title).strip(" ._-")
        title = RELEASE_DETAILS.split(title, maxsplit=1)[0]
        title = re.split(r"(?i)(?:^|[. _-])(?:10bit|hdr10|aac|h[. _-]?26[45]|amzn|dsnp)(?=$|[. _-])",
                         title, maxsplit=1)[0]
        if subtitle:
            title = re.sub(r"(?i)(?:[. _-]+(?:malayalam|മലയാളം|msone|mal))+$", "", title.strip(" ._-"))
            title = re.sub(r"(?i)(?<=\w)team[. _-]*goat$", "", title)
        title = strip_release_prefix(title, episode_title=True)
        title = re.sub(r"(?:[. _-]+|(?<=[^\W\d_]))(?:19|20)\d{2}[. _-]*$", "", title)
        if normalize_title(title) in ("malayalam", "മലയാളം", "msone", "teamgoat", "team goat"):
            return None
        identifier = f"s{int(episode[1])}e{int(episode[2])}"
    else:
        stem = re.sub(r"[()\[\]]", ".", stem)
        tags = RELEASE_DETAILS.search(stem)
        extra = re.search(r"(?i)[. _-](?:rarbg|yts|yify|dvdrip|remux|10bit|hdr10|aac|h[. _-]?26[45]|amzn|dsnp)(?=$|[. _-])", stem)
        if extra and (not tags or extra.start() < tags.start()):
            tags = extra
        title_part = stem[:tags.start()] if tags else stem
        years = list(YEAR.finditer(title_part.replace("_", ".")))
        if not years:
            title = normalize_title(re.split(r"(?i)[. _-]+msone(?:[. _-]|$)", title_part, maxsplit=1)[0])
            year = KNOWN_SUBTITLE_YEARS.get(title) if subtitle else None
            return f"{title}:{year or '?'}" if title and (year or allow_yearless) else None
        year = years[-1]
        title = title_part[:year.start()]
        identifier = year[0]
    title = normalize_title(title)
    title = MOVIE_TITLE_ALIASES.get((title, identifier), title)
    return f"{title}:{identifier}" if title else None


EPISODE_ONLY = re.compile(r"(?i)(?<![a-z0-9])e(?:p(?:isode)?[ ._-]*)?(\d{1,4})(?![a-z0-9])")


def assume_season_one(name):
    if (EPISODE.search(episode_markers(name)) or EPISODE_RANGE.search(name)
            or re.search(r"(?i)(?<![a-z0-9])(?:season|s)[._ -]*\d+", name)):
        return name
    matches = list(EPISODE_ONLY.finditer(name))
    if len(matches) != 1 or re.match(r"[ ._]*-[ ._]*\d+(?![a-z0-9])", name[matches[0].end():], re.I):
        return name
    match = matches[0]
    return f"{name[:match.start()]}S01E{match[1]}{name[match.end():]}"


def batch_media_key(name, subtitle=False):
    name = pairing_name(name)
    normalized = assume_season_one(name)
    if normalized == name and not EPISODE.search(episode_markers(name)) and EPISODE_ONLY.search(name):
        return None
    return media_key(normalized, subtitle, allow_yearless=True)


def load_title_aliases(source):
    return {
        (entry["scope"], entry["alias"]): entry["title"]
        for entry in Database.mergebot.channel_mux_settings.find({"kind": "channel_title_alias", "source": source})
    }


def apply_title_alias(key, aliases):
    if not key:
        return None
    title, identifier = key.rsplit(":", 1)
    scope = "series" if identifier.startswith("s") else identifier
    visited = []
    while (scope, title) in aliases and title not in visited:
        visited.append(title)
        title = aliases[scope, title]
    if title in visited:
        title = min(visited[visited.index(title):])
    return f"{title}:{identifier}"


CUT_PATTERNS = {
    "ultimate": r"\bultimate\b",
    "extended": r"\bextended\b",
    "director": r"\bdirectors cut\b",
    "theatrical": r"\btheatrical\b",
    "unrated": r"\b(?:unrated|uncut)\b",
    "final": r"\bfinal cut\b",
}


def release_cut(name):
    normalized = normalize_title(name)
    return {cut for cut, pattern in CUT_PATTERNS.items() if re.search(pattern, normalized)}


def similar_title(title, sub_title):
    if re.findall(r"\d+", title) != re.findall(r"\d+", sub_title):
        return False
    differences = [i for i, (left, right) in enumerate(zip(title, sub_title)) if left != right]
    transposed = (
        len(title) == len(sub_title) and len(differences) == 2
        and differences[1] == differences[0] + 1
        and title[differences[0]:differences[1] + 1] == sub_title[differences[0]:differences[1] + 1][::-1]
    )
    return transposed or SequenceMatcher(None, title, sub_title, autojunk=False).ratio() >= 0.92


def subtitle_candidates(video_key, video_name, subtitles, video_keys):
    if not video_key:
        return []
    title, identifier = video_key.rsplit(":", 1)
    video_cut = release_cut(video_name)
    exact, yearless, fuzzy = [], [], []
    series_year = episode_year(video_name) if identifier.startswith("s") else None
    compact = title.replace(" ", "")
    same_spelling = []
    for sub_key, sub_name, item in subtitles:
        if not sub_key:
            continue
        sub_title, sub_id = sub_key.rsplit(":", 1)
        if video_cut != release_cut(sub_name):
            continue
        if identifier.startswith("s") and identifier == sub_id:
            if series_year and episode_year(sub_name) not in (None, series_year):
                continue
            if (title != sub_title and len(compact) >= 6 and compact == sub_title.replace(" ", "")
                    and sub_key not in video_keys):
                same_spelling.append(item)
        if video_key == sub_key and identifier != "?":
            exact.append(item)
        elif title == sub_title and "?" in (identifier, sub_id):
            known_years = {
                year for key in video_keys
                for name, year in [key.rsplit(":", 1)] if name == title and year.isdigit()
            }
            if sub_id.isdigit():
                known_years.add(sub_id)
            if len(known_years) < 2 and (identifier == "?" or identifier.isdigit()) and (sub_id == "?" or sub_id.isdigit()):
                yearless.append(item)
        elif identifier.isdigit() and identifier == sub_id and min(len(title), len(sub_title)) >= 6:
            if sub_key in video_keys or not similar_title(title, sub_title):
                continue
            # A typo must resolve to a single distinct movie in this range.
            if not any(
                key != video_key and key.endswith(":" + identifier)
                and similar_title(key.rsplit(":", 1)[0], sub_title)
                for key in video_keys
            ):
                fuzzy.append(item)
    if same_spelling and not exact:
        # Word boundaries can disappear on forward. Refuse competing series.
        if any(key != video_key and key.replace(" ", "") == video_key.replace(" ", "")
               for key in video_keys):
            return []
        return same_spelling
    return exact or yearless or fuzzy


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
