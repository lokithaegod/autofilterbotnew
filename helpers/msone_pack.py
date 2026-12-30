"""Read season ZIPs in memory and keep the episode identity in Telegram names."""
import hashlib
import io
import re
import zipfile
import zlib
from dataclasses import dataclass
from urllib.parse import unquote, urlsplit

from helpers.msone_addon import LIMIT, PACK_LIMIT

MAX_EXPANDED = 32_000_000
MAX_SRT = 150
SEASON = re.compile(r"(?i)(?:^|[ ._-])s(?:eason)?[ ._-]*(\d{1,2})(?=$|[ ._-]|e\d)")
EPISODE = re.compile(
    r"(?i)(?<![a-z0-9])(?:s(?:eason)?[ ._-]*(\d{1,2})[ ._-]*)?"
    r"e(?:p(?:isode)?)?[ ._-]*(\d{1,3})(?!\d)")
CROSS = re.compile(r"(?i)(?<!\d)(\d{1,2})x(\d{1,3})(?!\d)")


@dataclass
class Pack:
    files: list
    rejected: int


def season_info(page):
    slug = unquote(urlsplit(page).path.rstrip("/").split("/")[-1])
    match = SEASON.search(slug)
    name = slug[:match.start()] if match else slug
    name = re.sub(r"[^\w.-]+", ".", name).strip("._-")[:90] or "Msone"
    return name, int(match[1]) if match else None


def episode_key(path, season):
    stem = path.replace("\\", "/").rsplit("/", 1)[-1][:-4]
    match = EPISODE.search(stem) or CROSS.search(stem)
    if match:
        return int(match[1]) if match[1] else season, int(match[2])
    numeric = re.fullmatch(r"\s*(\d{1,3})\s*", stem)
    return season, int(numeric[1]) if numeric and season is not None else None


def extract(data, page, validate, error):
    if len(data) > PACK_LIMIT:
        raise error("ZIP too large")
    title, season = season_info(page)
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        entries = [f for f in archive.infolist() if f.filename.lower().endswith(".srt")
                   and not f.filename.startswith("__MACOSX/") and not f.is_dir()]
        if (not entries or len(entries) > MAX_SRT or
                sum(f.file_size for f in entries) > MAX_EXPANDED):
            raise error("Check ZIP count or expanded size")
        keys = [episode_key(f.filename, season) for f in entries]
        episodic = season is not None or any(ep is not None for _, ep in keys)
        if len(entries) > 1 and not episodic:
            raise error("Multiple SRTs without episode labels")
        files, seen, used = [], set(), set()
        rejected = 0
        for entry, (s, ep) in zip(entries, keys):
            if (entry.flag_bits & 1 or entry.file_size > LIMIT or
                    (season is not None and s != season)):
                rejected += 1
                continue
            try:
                with archive.open(entry) as stream:
                    body = validate(stream.read(LIMIT + 1))
            except (error, zipfile.BadZipFile, RuntimeError, EOFError, OSError, zlib.error):
                rejected += 1
                continue
            if not episodic:
                return body
            digest = hashlib.sha256(body).digest()
            if digest in seen:
                continue
            seen.add(digest)
            if ep is None:
                leaf = entry.filename.replace("\\", "/").rsplit("/", 1)[-1][:-4]
                tag = re.sub(r"[^\w.-]+", ".", leaf).strip("._-")[:65] or "subtitle"
            else:
                tag = (f"S{s:02d}" if s is not None else "") + f"E{ep:02d}"
            root = f"{title}.{tag}"
            name = root
            version = 1
            while name.casefold() in used:
                version += 1
                name = f"{root}.v{version}"
            used.add(name.casefold())
            files.append(((s or 0, ep if ep is not None else 1000, version),
                          name + ".Malayalam.srt", body))
        if not files:
            raise error("No valid Malayalam SRT in ZIP")
        return Pack([(name, body) for _, name, body in sorted(files)], rejected)
