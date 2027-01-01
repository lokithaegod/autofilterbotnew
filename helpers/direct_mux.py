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
    ("the billionaire aka top secret", "2011"): "the billionaire",
    ("flu", "2013"): "the flu",
    ("guardians of the galaxy vol2", "2017"): "guardians of the galaxy vol 2",
    ("revolten", "2014"): "white god",
    ("3 10 to yuma", "2007"): "310 to yuma",
    ("tu jhoothi main makkar", "2023"): "tu jhoothi main makkaar",
    ("独行月球 moon man", "2022"): "moon man",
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


# Only fold styled Latin letters and digits for matching. Preserve other scripts.
_SMALL_CAPS = str.maketrans("ᴀʙᴄᴅᴇꜰɢʜɪᴊᴋʟᴍɴᴏᴘꞯʀꜱᴛᴜᴠᴡXʏᴢ", "ABCDEFGHIJKLMNOPQRSTUVWXYZ")
_STYLED = re.compile(r"[\U0001d400-\U0001d6a3\U0001d7ce-\U0001d7ff０-９Ａ-Ｚａ-ｚ]")


def fold_styled(text):
    if text.isascii():
        return text
    return _STYLED.sub(lambda m: unicodedata.normalize("NFKC", m.group()), text.translate(_SMALL_CAPS))


# Shortened subtitle titles can match only the listed year and a unique release.
_SHORT_TITLES = {
    "the super mario bros": "the super mario bros movie:2023",
    "tu jhoothi main makkar": "tu jhoothi main makkaar:2023",
    "tu joothi main makkar": "tu jhoothi main makkaar:2023",
}


def pairing_name(name):
    """Normalize Telegram separators for matching only. Keep original file identities."""
    name = fold_styled(unicodedata.normalize("NFC", name))
    name = re.sub(r"[\u200b\u200e\u200f\u2060\ufeff\u202a-\u202e\u2066-\u2069]", "", name)
    name = re.sub(r"[\u2010-\u2015\u2212]", "-", name)
    name = re.sub(r"[\s\u00b7\u2022\uff0e]+", " ", name).strip()
    name = re.sub(r"(?i)(?<![a-z0-9])(?:team|ടീം)[. _-]*g[φф]at(?![a-z0-9])", "TeamGoat", name)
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
            if subtitle:
                title_part = re.sub(r"(?i)(?:[. _-]+(?:malayalam|മലയാളം|msone|mal|(?:team|ടീം)[. _-]*goat))+$",
                                    "", title_part.strip(" ._-"))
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


def matching_name(name, subtitle, caption):
    """Use one unambiguous filename line to fill missing metadata, never for file I/O."""
    if not isinstance(caption, str) or not caption:
        return name
    suffix = r"\.(?:srt|ass|ssa|vtt|sub)$" if subtitle else r"\.(?:mkv|mp4|avi|mov|webm|m4v)$"
    lines = set()
    for line in caption[:4096].splitlines():
        line = re.sub(r"(?i)^file[ _]*name\s*[:=-]\s*", "", line.strip().lstrip("🎬📝📁📄 "))
        if 0 < len(line) <= 255 and not re.search(r"[/\\\x00-\x1f]", line) and re.search(suffix, line, re.I):
            lines.add(line)
    if len(lines) != 1:
        return name
    candidate = lines.pop()
    new = batch_media_key(candidate, subtitle)
    old = batch_media_key(name, subtitle)
    if not new or old == new or release_cut(name) != release_cut(candidate):
        return name
    title, ident = new.rsplit(":", 1)
    if ident == "?" or len(title) < 2:
        return name
    generic = re.fullmatch(r"(?i)(?:file|video|document|subtitle|sub|vid|movie|malayalam)[._ -]*\d*", name.rsplit(".", 1)[0])
    if generic and not episode_year(name) and not EPISODE_ONLY.search(name):
        return candidate
    if not old:
        return name
    original, marker = old.rsplit(":", 1)
    if title.replace(" ", "") != original.replace(" ", ""):
        return name
    if marker == "?" or (marker.isdigit() and ident.startswith("s") and episode_year(candidate) == marker):
        return candidate
    return name


def pair_name(post):
    return post.get("match_name") or post["name"]


def alias_for_pair(video, sub):
    """An owner can explicitly teach a title, never an episode or edition override."""
    left, right = pair_name(video), pair_name(sub)
    v, s = batch_media_key(left), batch_media_key(right, True)
    if not v or not s or v == s or release_cut(left) != release_cut(right):
        return None
    title, marker = v.rsplit(":", 1)
    alias, other = s.rsplit(":", 1)
    if marker == "?" or marker != other or max(len(title), len(alias)) > 160:
        return None
    if re.findall(r"\d+", title) != re.findall(r"\d+", alias):
        return None
    if marker.startswith("s"):
        if episode_year(left) != episode_year(right):
            return None
        marker = "series:" + (episode_year(left) or "?")
    return marker, alias, title


def remember_pair(review, choice, uid):
    if uid != int(Config.OWNER) or choice[2:] != (review.video, review.subtitle):
        return False
    rule = alias_for_pair(review.videos[review.video], review.subtitles[review.subtitle])
    if not rule or rule != review.alias:
        return False
    scope, alias, title = rule
    source = "trymoviesgsllery"
    try:
        aliases = load_title_aliases(source)
    except Exception:
        logger.exception("Could not check owner title aliases")
        return False
    if (scope, title) in aliases or aliases.get((scope, alias), title) != title:
        return False
    entry = {"kind": "channel_title_alias", "source": source, "scope": scope, "alias": alias, "title": title}
    try:
        result = Database.mergebot.channel_mux_settings.update_one(
            {"_id": f"{source}:title-alias:{scope}:{alias}"}, {"$setOnInsert": entry}, upsert=True)
    except Exception:
        logger.exception("Could not save owner title alias")
        return False
    return result.upserted_id is not None or aliases.get((scope, alias)) == title


def explain_miss(key, name, subtitles):
    if not key:
        return "Missing title or ambiguous episode number"
    if not subtitles:
        return "No usable subtitles in this batch"
    title, marker = key.rsplit(":", 1)
    same = []
    for other, filename, _ in subtitles:
        if not other:
            continue
        label, code = other.rsplit(":", 1)
        if title.replace(" ", "") != label.replace(" ", ""):
            continue
        if marker == code:
            if release_cut(name) != release_cut(filename):
                cuts = lambda n: ", ".join(sorted(release_cut(n))) or "unspecified"
                return f"Edition mismatch ({cuts(name)} vs {cuts(filename)}). Verify timing."
            a, b = episode_year(name), episode_year(filename)
            if marker.startswith("s") and a and b and a != b:
                return f"Series year mismatch · video {a}, subtitle {b}"
        same.append(code)
    if same:
        reason = "Season/episode" if marker.startswith("s") else "Year"
        return f"{reason} mismatch or ambiguity · video {marker}, subtitles {', '.join(sorted(set(same))[:6])}"
    return f"No unique title match · {key}"


def load_title_aliases(source):
    return {
        (entry["scope"], entry["alias"]): entry["title"]
        for entry in Database.mergebot.channel_mux_settings.find({"kind": "channel_title_alias", "source": source})
    }


def apply_title_alias(key, aliases, name=""):
    if not key:
        return None
    title, identifier = key.rsplit(":", 1)
    scope = "series" if identifier.startswith("s") else identifier
    if scope == "series":
        title = aliases.get(("series:" + (episode_year(name) or "?"), title), title)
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
    normalized = normalize_title(fold_styled(name))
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


def episode_typo(left, right):
    """One edit in one substantial word, excluding short titles and numbers."""
    a, b = left.split(), right.split()
    if min(len(left.replace(" ", "")), len(right.replace(" ", ""))) < 9 or len(a) != len(b):
        return False
    changed = [(x, y) for x, y in zip(a, b) if x != y]
    if len(changed) != 1:
        return False
    short, long = sorted(changed[0], key=len)
    if len(short) < 4 or not short.isalpha() or not long.isalpha():
        return False
    if len(long) == len(short) + 1:
        return any(long[:i] + long[i+1:] == short for i in range(len(long)))
    if len(long) != len(short):
        return False
    diff = [i for i, (x, y) in enumerate(zip(short, long)) if x != y]
    return len(diff) == 1 or (len(diff) == 2 and diff[1] == diff[0] + 1
                             and short[diff[0]:diff[1]+1] == long[diff[0]:diff[1]+1][::-1])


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
        elif sub_id == "?" and _SHORT_TITLES.get(sub_title) == video_key:
            if not any(key != video_key and key.rsplit(":", 1)[0] in (title, sub_title)
                       for key in video_keys):
                yearless.append(item)
        elif title == sub_title and "?" in (identifier, sub_id):
            known_years = {
                year for key in video_keys
                for name, year in [key.rsplit(":", 1)] if name == title and year.isdigit()
            }
            if sub_id.isdigit():
                known_years.add(sub_id)
            if len(known_years) < 2 and (identifier == "?" or identifier.isdigit()) and (sub_id == "?" or sub_id.isdigit()):
                yearless.append(item)
        elif identifier == sub_id and (identifier.isdigit() or identifier.startswith("s")) and min(len(title), len(sub_title)) >= 6:
            if identifier.startswith("s") and not episode_typo(title, sub_title):
                continue
            if sub_key in video_keys or (identifier.isdigit() and not similar_title(title, sub_title)):
                continue
            # A typo must resolve to a single distinct movie in this range.
            if not any(
                key != video_key and key.endswith(":" + identifier)
                and (episode_typo if identifier.startswith("s") else similar_title)(key.rsplit(":", 1)[0], sub_title)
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
