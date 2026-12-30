"""Resolve a verified Msone release to a Malayalam Stremio add-on download."""
import asyncio
import json
import re
from urllib.parse import parse_qs, quote, unquote, urlsplit

API = "https://addon.malayalamsubtitles.org"
LIMIT = 3_000_000
IMDB = re.compile(r"tt[0-9]{7,10}")
# Independently confirmed release mapping. Never match by number alone.
VERIFIED = {(491, "/languages/english/saw-2004"): "tt0387564"}


class Unavailable(Exception):
    pass


async def fetch(url, stage):
    # Keep signed URLs out of process arguments and diagnostic messages.
    if not re.fullmatch(r'https://[a-z.]+/[^\x00-\x20"\\\x7f]*', url):
        raise Unavailable("Invalid URL")
    try:
        proc = await asyncio.create_subprocess_exec(
            "curl", "-q", "-sS", "--globoff", "--proto", "=https", "--max-time", "30",
            "--max-filesize", str(LIMIT), "-w", "\\n%{http_code}", "--config", "-",
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL)
    except OSError as exc:
        raise Unavailable("curl unavailable") from exc
    try:
        out, _ = await proc.communicate(f'url = "{url}"\n'.encode())
    finally:
        if proc.returncode is None:
            proc.kill()
            await proc.wait()
    data, _, status = out.rpartition(b"\n")
    if status != b"200" and re.fullmatch(rb"[1-5]\d\d", status):
        raise Unavailable(f"{stage} HTTP {status.decode()}")
    if proc.returncode or status != b"200" or not 0 < len(data) <= LIMIT:
        raise Unavailable(f"{stage} transfer failed")
    return data


async def rows(path, key):
    result = json.loads(await fetch(API + path, key))
    if not isinstance(result, dict) or not isinstance(result.get(key), list):
        raise Unavailable(f"Invalid {key} response")
    return [item for item in result[key] if isinstance(item, dict)]


def title_key(name):
    return " ".join(re.findall(r"[^\W_]+", name.casefold()))


async def resolve(page, number, hints):
    path = urlsplit(page).path.rstrip("/")
    known = VERIFIED.get((number, path))
    if len(hints) > 1 or (known and hints and known not in hints):
        raise Unavailable("Conflicting IMDb IDs")
    slug = unquote(path.split("/")[-1])
    if re.search(r"(?i)(?:^|[-_ ])(?:season|episodes?|s\d+|ep?\d+|s\d+ep?\d+)(?:[-_ ]|$)", slug):
        raise Unavailable("Series requires release page")
    if hints or known:
        return next(iter(hints), known)
    match = re.fullmatch(r"(.+)[-_ ]((?:19|20)\d{2})", slug)
    if not match:
        raise Unavailable("No clear title and year")
    title, year = match.groups()
    name = title_key(title)
    if not name:
        raise Unavailable("Empty title")
    catalog = await rows("/catalog/movie/msone-movies/search=" + quote(name, safe="") + ".json", "metas")
    ids = set()
    for item in catalog:
        if item.get("type", "movie") != "movie" or title_key(str(item.get("name"))) != name:
            continue
        date = str(item.get("year") or item.get("releaseInfo") or item.get("released") or "")
        if not re.fullmatch(year + r"(?:-\d\d-\d\d(?:T.*)?)?", date):
            continue
        ident = item.get("imdb_id") or item.get("id")
        if isinstance(ident, str) and IMDB.fullmatch(ident):
            ids.add(ident)
    if len(ids) != 1:
        raise Unavailable("No unique catalogue match")
    return ids.pop()


async def download(page, number, hints=()):
    ident = await resolve(page, number, hints)
    if not IMDB.fullmatch(ident):
        raise Unavailable("Invalid IMDb ID")
    entries = await rows(f"/subtitles/movie/{ident}.json", "subtitles")
    matches = [item for item in entries if item.get("lang") in ("mal", "ml")]
    if len(matches) != 1:
        raise Unavailable("No unique Malayalam subtitle")
    item = matches[0]
    url = item.get("url")
    if not isinstance(url, str) or not str(item.get("id", "")).startswith(ident + "-"):
        raise Unavailable("Subtitle identity mismatch")
    parsed = urlsplit(url)
    params = parse_qs(parsed.query, keep_blank_values=True)
    if (parsed.scheme != "https" or parsed.netloc != "malayalamsubtitles.org"
            or parsed.path != "/" or parsed.fragment or params.get("imdb_id") != [ident]
            or params.get("type") != ["movie"] or not params.get("sig", [""])[0]
            or not re.fullmatch(r"[0-9]+", params.get("wpdmdl", [""])[0])):
        raise Unavailable("Unexpected subtitle link")
    return await fetch(url, "SRT")
