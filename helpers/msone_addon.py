"""Resolve a verified Msone release to a Malayalam Stremio add-on download."""
import asyncio
import gzip
import io
import json
import zlib
import re
import unicodedata
from urllib.parse import parse_qs, quote, unquote, urlsplit

API = "https://addon.malayalamsubtitles.org"
LIMIT = 3_000_000
PACK_LIMIT = 12_000_000
IMDB = re.compile(r"tt[0-9]{7,10}")
# Independently confirmed release mapping. Never match by number alone.
VERIFIED = {
    (728, "/genre/drama/310-to-yuma2007"): "tt0381849",
    (728, "/languages/english/310-to-yuma2007"): "tt0381849",
    (491, "/languages/english/saw-2004"): "tt0387564",
    (492, "/languages/english/death-by-hanging-1968"): "tt0063198",
    (493, "/languages/english/memories-of-underdevelopment-1968"): "tt0063291",
}
CINEMETA = "https://v3-cinemeta.strem.io"


class Unavailable(Exception):
    pass


async def fetch(url, stage, limit=LIMIT):
    # Keep signed URLs out of process arguments and diagnostic messages.
    if not re.fullmatch(r'https://[a-z0-9.-]+/[^\x00-\x20"\\\x7f]*', url):
        raise Unavailable("Invalid URL")
    try:
        proc = await asyncio.create_subprocess_exec(
            "curl", "-q", "-sS", "--globoff", "--proto", "=https", "--max-time", "30",
            "--max-filesize", str(limit), "-w", "\\n%{http_code}", "--config", "-",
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
    if proc.returncode or status != b"200" or not 0 < len(data) <= limit:
        raise Unavailable(f"{stage} transfer failed")
    if data.startswith(b"\x1f\x8b"):
        try:
            with gzip.GzipFile(fileobj=io.BytesIO(data)) as stream:
                data = stream.read(limit + 1)
        except (OSError, EOFError, zlib.error) as exc:
            raise Unavailable(f"{stage} invalid gzip") from exc
        if not 0 < len(data) <= limit:
            raise Unavailable(f"{stage} gzip size rejected")
    return data


async def rows(path, key, origin=API):
    body = await fetch(origin + path, key)
    try:
        result = json.loads(body)
    except ValueError as exc:
        raise Unavailable(f"Invalid {key} JSON") from exc
    if not isinstance(result, dict) or not isinstance(result.get(key), list):
        raise Unavailable(f"Invalid {key} response")
    return [item for item in result[key] if isinstance(item, dict)]


def title_key(name):
    name = unicodedata.normalize("NFKD", name.replace("&", " and "))
    name = "".join(c for c in name if not unicodedata.combining(c))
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
    query = quote(name, safe="") + ".json"
    try:
        catalog = await rows("/catalog/movie/msone-movies/search=" + query, "metas")
    except (Unavailable, ValueError):
        catalog = []
    ids, undated = candidates(catalog, name, year)
    if not ids:
        # Send only the public title. Never send the signed link or chat data.
        try:
            other = await rows("/catalog/movie/top/search=" + query, "metas", CINEMETA)
        except (Unavailable, ValueError) as exc:
            raise Unavailable("No Msone match and Cinemeta unavailable") from exc
        ids, _ = candidates(other, name, year)
        if undated:
            ids &= undated
    if len(ids) != 1:
        raise Unavailable("Multiple movie IDs" if ids else "No verified title and year")
    return ids.pop()


def candidates(catalog, name, year, kind="movie"):
    ids, undated = set(), set()
    for item in catalog:
        if item.get("type", kind) != kind:
            continue
        raw = item.get("name") or item.get("title")
        if not isinstance(raw, str):
            continue
        title = re.fullmatch(r"(.+?)\s*\(((?:19|20)\d{2})\)\s*", raw)
        if title_key(title[1] if title else raw) != name:
            continue
        date = str(item.get("year") or item.get("releaseInfo") or item.get("released")
                   or item.get("release_date") or "").strip()
        if kind == "series" and re.fullmatch(r"\d{4}[-–]\d{0,4}", date):
            date = date[:4]
        if title and title[2] != year:
            continue
        if date and not re.fullmatch(year + r"(?:-\d\d-\d\d(?:T.*)?)?", date):
            continue
        ident = item.get("imdb_id") or item.get("imdbId") or item.get("id")
        if isinstance(ident, str) and IMDB.fullmatch(ident):
            (ids if date or title else undated).add(ident)
    return ids, undated


async def download(page, number, hints=()):
    ident = await resolve(page, number, hints)
    if not IMDB.fullmatch(ident):
        raise Unavailable("Invalid IMDb ID")
    entries = await rows(f"/subtitles/movie/{ident}.json", "subtitles")
    matches = [item for item in entries if str(item.get("lang")).strip().casefold()
               in ("mal", "ml", "malayalam", "ml-in", "ml_in")]
    if not matches:
        raise Unavailable(f"{ident} · 0 Malayalam tracks of {len(entries)}")
    links = {}
    for item in matches:
        file_id, url = checked_link(item, ident)
        links.setdefault(file_id, url)
    if len(links) != 1:
        raise Unavailable(f"{ident} · {len(links)} different Malayalam files")
    return await fetch(next(iter(links.values())), "SRT")


def checked_link(item, ident, season=None, episode=1):
    url = item.get("url")
    prefixes = (ident + "-",) if season is None else (ident + "-", f"{ident}:{season}:{episode}-")
    if not isinstance(url, str) or not str(item.get("id", "")).startswith(prefixes):
        raise Unavailable("Subtitle identity mismatch")
    parsed = urlsplit(url)
    params = parse_qs(parsed.query, keep_blank_values=True)
    if (parsed.scheme != "https" or parsed.netloc != "malayalamsubtitles.org"
            or parsed.path != "/" or parsed.fragment or params.get("imdb_id") != [ident]
            or params.get("type") != ["movie" if season is None else "series"] or not params.get("sig", [""])[0]
            or len(params.get("wpdmdl", [])) != 1
            or not re.fullmatch(r"[0-9]+", params.get("wpdmdl", [""])[0])):
        raise Unavailable("Unexpected subtitle link")
    if season is not None and "season" in params and params["season"] != [str(season)]:
        raise Unavailable("Season mismatch")
    if season is not None and "episode" in params and params["episode"] != [str(episode)]:
        raise Unavailable("Episode mismatch")
    return params["wpdmdl"][0], url


# Release number, exact path -> series ID, premiere year, regular episode count.
SERIES = {
    (733, "/languages/english/game-of-thrones-season-6-2016"): ("tt0944947", 2011, 10),
    (788, "/languages/hindi/sacred-games-season-1-2018"): ("tt6077448", 2018, 8),
    (789, "/languages/english/westworld-season-1-2016"): ("tt0475784", 2016, 10),
    (802, "/languages/english/sherlock-season-3-2014"): ("tt1475582", 2010, 3),
}


def known_series(page, number):
    return SERIES.get((number, urlsplit(page).path.rstrip("/")))


async def series_id(page, number, hints, season):
    known = known_series(page, number)
    if len(hints) > 1 or (known and hints and known[0] not in hints):
        raise Unavailable("Conflicting series IDs")
    if known:
        return known[0]
    if hints:
        ident = next(iter(hints))
    else:
        slug = unquote(urlsplit(page).path.rstrip("/").split("/")[-1])
        match = re.fullmatch(r"(.+?)[-_ ]s(?:eason)?[-_ ]*\d{1,2}[-_ ]((?:19|20)\d{2})", slug, re.I)
        if not match:
            raise Unavailable("Series needs an IMDb link or title and year")
        name = title_key(match[1])
        catalog = await rows("/catalog/series/msone-series/search=" + quote(name, safe="") + ".json", "metas")
        ids, _ = candidates(catalog, name, match[2], "series")
        if not ids and season > 1:
            # Confirm later season year against episode metadata, not the series premiere.
            possible = {row.get("id") for row in catalog
                        if row.get("type", "series") == "series"
                        and isinstance(row.get("id"), str) and IMDB.fullmatch(row["id"])
                        and isinstance(row.get("name"), str) and title_key(row["name"]) == name}
            if len(possible) == 1:
                candidate = possible.pop()
                body = await fetch(f"{CINEMETA}/meta/series/{candidate}.json", "Series metadata")
                try:
                    meta = json.loads(body)["meta"]
                    if (meta["id"] == candidate and title_key(meta["name"]) == name
                            and any(str(v.get("season")) == str(season)
                                    and str(v.get("released", "")).startswith(match[2]+"-")
                                    for v in meta["videos"] if isinstance(v, dict))):
                        ids.add(candidate)
                except (ValueError, TypeError, KeyError, AttributeError):
                    pass
        if len(ids) != 1:
            raise Unavailable("No unique series match")
        ident = ids.pop()
    if not IMDB.fullmatch(ident):
        raise Unavailable("Invalid series ID")
    return ident


async def episode_file(ident, season, episode):
    entries = await rows(f"/subtitles/series/{ident}:{season}:{episode}.json", "subtitles")
    links = {}
    for entry in entries:
        if str(entry.get("lang")).strip().casefold() not in ("mal", "ml", "malayalam", "ml-in", "ml_in"):
            continue
        key, url = checked_link(entry, ident, season, episode)
        label = str(entry.get("label") or "")
        tags = re.findall(r"(?i)s(\d{1,2})[ ._-]*e(\d{1,3})", label)
        if any((int(a), int(b)) != (season, episode) for a,b in tags):
            continue
        bound = bool(tags or str(entry.get("id")).startswith(f"{ident}:{season}:{episode}-")
                     or {"season","episode"} <= parse_qs(urlsplit(url).query).keys())
        links.setdefault(key, (url, bound))
    if len(links) != 1:
        raise Unavailable("No unique Malayalam series link")
    url, bound = next(iter(links.values()))
    body = await fetch(url, "Series subtitle", PACK_LIMIT)
    if not body.startswith(b"PK") and not bound:
        raise Unavailable("Unverified episode number")
    return body
