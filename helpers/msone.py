"""Read one numbered Msone reply and its public subtitle link."""
import asyncio
import codecs
import io
import os
import re
from html.parser import HTMLParser
from urllib.parse import unquote, urljoin, urlsplit

from helpers import msone_addon as addon, msone_pack
from helpers.store_selection import VIDEO

RELEASE = re.compile(r"(?:റിലീസ്|release)\s*(?:no\.?|number)?\s*[-–—:#]*\s*(\d+)\b", re.I)
PAGE = re.compile(r"https://(?:www\.)?malayalamsubtitles\.org/(?:languages|genre)/[\w%./-]+", re.I)
LIMIT = addon.LIMIT
MOVIE_MIN = 50_000_000
VIDEO_MAX = 2_000_000_000
QUALITY = re.compile(r"(?i)(?<!\d)(\d{3,4})[ ._-]*p(?![a-z])|(?<!\d)\d{3,4}[x×](\d{3,4})(?!\d)")


def video_quality(media, caption="", heading=None):
    for text in (media.file_name or "", caption):
        values = {int(a or b) for a, b in QUALITY.findall(text)}
        if values:
            return values.pop() if len(values) == 1 else 0
    return getattr(media, "height", None) or heading



class Problem(Exception):
    pass


class AccessRequired(Problem):
    """The source explicitly requests user action."""


ACCESS = re.compile(
    r"\b(?:please|must|need to|required to)\s+(?:join|subscribe to)\s+(?:our|the|this|my|all|below)\b"
    r"|\b(?:verify (?:yourself|you are human)|complete (?:the )?captcha)\b"
    r"|(?:ചാനലിൽ|ചാനലിൽ ആദ്യം)\s+ജോയിൻ ചെയ്യ", re.I)


class YearSkipped(Exception):
    """An intentional exclusion, not a failed download."""


YEAR = r"(?:18|19|20)[0-9]{2}"
FILE_YEAR = re.compile(rf"(?<![^\W_])({YEAR})(?![^\W_])")


def check_year(page, replies):
    # Only the page slug and title lines are authoritative. Release numbers,
    # synopsis dates, ratings and quality labels are not release years.
    slug = unquote(urlsplit(page).path.rstrip("/").split("/")[-1])
    years = set()
    match = re.search(rf"[-_. ]({YEAR})$", slug)
    if match:
        years.add(int(match[1]))
    for msg in replies:
        text = msg.text or msg.caption or ""
        heading = RELEASE.search(text)
        if not heading:
            continue
        lines = [line.strip() for line in text[heading.end():].splitlines() if line.strip()]
        for line in lines[:2]:
            match = re.search(rf"^.+[\[(]({YEAR})[\])]$", line)
            if match:
                years.add(int(match[1]))
    if not years:
        for msg in replies:
            media = msg.document or msg.video
            if media and VIDEO.fullmatch(media.file_name or ""):
                years.update(map(int, FILE_YEAR.findall(media.file_name)))
    if len(years) != 1:
        raise YearSkipped("unknown or conflicting year")
    year = years.pop()
    if year <= 1990:
        raise YearSkipped(str(year))
    return year


class ReleaseFiles(dict):
    def __init__(self):
        super().__init__()
        self.imdb_ids = set()
        self.archives = {}
        self.srts = {}
        self.episodes = set()
        self.qualities = {}
        self.issue = None


def parse(messages, number, verified_page=None):
    files, links, releases = ReleaseFiles(), set(), []
    heading = None
    for m in sorted(messages, key=lambda row: getattr(row, "id", 0)):
        text = m.text or m.caption or ""
        if not (m.document or m.video):
            match = QUALITY.match(text.strip())
            if match:
                heading = int(match[1] or match[2])
        found = RELEASE.findall(text)
        if found:
            releases.extend(map(int, found))
        links.update(PAGE.findall(text))
        for entity in (getattr(m, "entities", None) or getattr(m, "caption_entities", None) or []):
            if PAGE.fullmatch(entity.url or ""):
                links.add(entity.url)
        if found or PAGE.search(text):
            urls = [text]
            urls.extend(e.url or "" for e in (getattr(m, "entities", None)
                        or getattr(m, "caption_entities", None) or []))
            for row in getattr(getattr(m, "reply_markup", None), "inline_keyboard", []) or []:
                urls.extend(button.url or "" for button in row)
            for url in urls:
                files.imdb_ids.update(re.findall(
                    r"(?<!\S)https?://(?:www\.|m\.)?imdb\.com/title/(tt[0-9]{7,10})\b", url))
        media = m.document or m.video
        if (media and not m.has_protected_content and media.file_unique_id
                and (media.file_name or "").lower().endswith(".zip")
                and 0 < (media.file_size or 0) <= msone_pack.PACK_LIMIT):
            files.archives[media.file_unique_id] = m
        if (media and not m.has_protected_content and media.file_unique_id
                and (media.file_name or "").lower().endswith(".srt")
                and 0 < (media.file_size or 0) <= LIMIT):
            files.srts[media.file_unique_id] = m
        if (not media or m.has_protected_content or not media.file_unique_id
                or not VIDEO.fullmatch(media.file_name or "")):
            continue
        quality = video_quality(media, getattr(m, "caption", "") or "", heading)
        files.qualities[media.file_unique_id] = quality
        if quality not in (0, 480) and MOVIE_MIN <= (media.file_size or 0) <= VIDEO_MAX:
            files[media.file_unique_id] = m.id
    if releases and releases != [number]:
        raise Problem("Unexpected release in source chat. Check the bot reply.")
    if len(links) > 1:
        raise Problem("Multiple subtitle pages. Check the source chat.")
    if verified_page:
        if links and verified_page not in links:
            raise Problem("Subtitle page changed during pagination.")
        return verified_page, files
    if releases and links:
        return links.pop(), files


NEXT = re.compile(r"Next\s+page\s*:\s*(/([1-9][0-9]{0,5})_{1,2}page([1-9][0-9]{0,5}))", re.I)


def next_command(replies, number, index):
    commands = set()
    for message in replies:
        text = (message.text or message.caption or "").strip()
        if not re.match(r"Next\s+page\s*:", text, re.I):
            continue
        match = NEXT.fullmatch(text)
        if not match or int(match[2]) != number or int(match[3]) != index + 1:
            raise Problem("Unexpected next page. Check the source chat.")
        commands.add(match[1])
    if len(commands) > 1:
        raise Problem("Conflicting next pages.")
    return next(iter(commands), None)


async def collect(reader, peer, number, *, subtitles_only=False, supplied_zip=False):
    command, index, page = f"/{number}", 1, None
    files = ReleaseFiles()
    choices = {}
    while command:
        try:
            if index == 1:
                sent = await reader.send_message(peer, command)
            else:
                # Pyrogram Markdown can strip the double underscore in /733__page2.
                from pyrogram.enums import ParseMode
                sent = await reader.send_message(peer, command, parse_mode=ParseMode.DISABLED)
            (page, batch), replies = await read_page(reader, peer, number, sent, page, subtitles_only=subtitles_only)
            if index == 1:
                year = check_year(page, replies)
                season = msone_pack.season_info(page)[1]
                known = addon.known_series(page, number)
            for msg in replies:
                media = msg.document or msg.video
                if not media or msg.has_protected_content or not VIDEO.fullmatch(media.file_name or ""):
                    continue
                sid, ep = msone_pack.episode_key(media.file_name, season)
                dates = FILE_YEAR.findall(media.file_name)
                years = {year}
                if known and ep and sid == season:
                    years.add(known[1])
                if (dates and int(dates[-1]) not in years) or (season and sid != season):
                    batch.pop(media.file_unique_id, None)
                    continue
                if season and ep and 1 <= ep <= msone_pack.MAX_SRT:
                    files.episodes.add(ep)
                    quality = batch.qualities.get(media.file_unique_id)
                    if quality in (720, 1080) and 0 < (media.file_size or 0) <= VIDEO_MAX:
                        # Lower resolution wins here. Use source order for equal qualities.
                        candidate = (quality, msg.id, media.file_unique_id)
                        if ep not in choices or candidate < choices[ep]:
                            choices[ep] = candidate
            files.archives.update(batch.archives)
            files.srts.update(batch.srts)
            if season is None:
                files.update(batch)
            files.imdb_ids.update(batch.imdb_ids)
            if subtitles_only and (supplied_zip or files.archives or msone_pack.season_info(page)[1] is None):
                break
            command = next_command(replies, number, index)
        except AccessRequired:
            raise
        except (Problem, TimeoutError, ConnectionError) as exc:
            if not page:
                raise
            reason = str(exc) if isinstance(exc, Problem) else type(exc).__name__
            files.issue = f"Partial release · page {index} · {reason}"
            break
        index += 1
    for ep in sorted(choices):
        _, mid, uid = choices[ep]
        files[uid] = mid
    if choices and files.episodes - choices.keys():
        missing = sorted(files.episodes - choices.keys())
        reason = "No eligible 720p/1080p video for " + ", ".join(f"E{n:02d}" for n in missing)
        files.issue = f"{files.issue} · {reason}" if files.issue else reason
    return page, files


async def read_page(reader, peer, number, sent, verified_page, *, subtitles_only=False):
    previous = None
    result = None
    # Re-read the same request on a delayed reply. Sending it twice can mix replies.
    for delay in (2, 3, 3, 4, 5, 6, 8, 12, 17):
        await asyncio.sleep(delay)
        replies = []
        async for m in reader.get_chat_history(peer, limit=80):
            if m.id == sent.id:
                break
            if m.id < sent.id or m.outgoing:
                raise Problem("Source chat changed. Retry this release alone.")
            if m.from_user and m.from_user.id == peer:
                replies.append(m)
        else:
            raise Problem("Could not isolate the requested reply.")
        if any(not (m.document or m.video) and ACCESS.search(m.text or m.caption or "")
               and not RELEASE.search(m.text or m.caption or "") for m in replies):
            raise AccessRequired("Check the access prompt in @msone_app.")
        result = parse(replies, number, verified_page)
        ids = [m.id for m in replies]
        has_media = any((m.document or m.video) and VIDEO.fullmatch((m.document or m.video).file_name or "") for m in replies)
        if result and previous == ids and delay >= 3:
            if has_media or result[1].srts or result[1].archives or (subtitles_only and msone_pack.season_info(result[0])[1] is None):
                return result, replies
        previous = ids
    if result and (not verified_page or has_media or result[1].srts or result[1].archives):
        return result, replies
    if verified_page:
        raise Problem("Missing media on next page. Check the source chat.")
    raise Problem("No verified release and page after waiting.")


def allowed(url):
    p = urlsplit(url)
    return p.scheme == "https" and p.netloc in ("malayalamsubtitles.org", "www.malayalamsubtitles.org")


class Page(HTMLParser):
    def __init__(self):
        super().__init__()
        self.has_button = False
        self.links = set()
        self.text = []

    def handle_data(self, data):
        self.text.append(data)

    def handle_starttag(self, tag, attrs):
        if dict(attrs).get("id") == "review-button":
            self.has_button = True
        href = dict(attrs).get("href") or ""
        if tag == "a" and re.search(r"/downloads?/|[?&]wpdmdl=|\.srt(?:$|\?)|\.zip(?:$|\?)", href, re.I):
            self.links.add(href)


async def read(client, url):
    for _ in range(4):
        if not allowed(url):
            break
        async with client.get(url, allow_redirects=False) as response:
            if response.status in (301, 302, 303, 307, 308) and response.headers.get("Location"):
                url = urljoin(url, response.headers["Location"])
                continue
            if response.status != 200:
                raise Problem(f"Direct file HTTP {response.status}")
            data = bytearray()
            async for chunk in response.content.iter_chunked(65536):
                data.extend(chunk)
                if len(data) > msone_pack.PACK_LIMIT:
                    raise Problem("File too large")
            return url, bytes(data)
    raise Problem("Direct file redirect rejected")


def decode_srt(data):
    if len(data) > LIMIT:
        raise Problem("SRT too large")
    if data.startswith((b"Rar!", b"7z\xbc\xaf")):
        raise Problem("Unsupported RAR/7z archive")
    if data.startswith((codecs.BOM_UTF32_LE, codecs.BOM_UTF32_BE)):
        encoding = "utf-32"
    elif data.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        encoding = "utf-16"
    elif data.startswith(b"\x00\x00\x00") or data[1:4] == b"\x00\x00\x00":
        encoding = "utf-32-be" if data.startswith(b"\x00") else "utf-32-le"
    elif b"\x00" in data[:2]:
        encoding = "utf-16-be" if data.startswith(b"\x00") else "utf-16-le"
    else:
        encoding = "utf-8-sig"
    try:
        text = data.decode(encoding)
    except UnicodeDecodeError as exc:
        raise Problem(f"SRT invalid {encoding} at byte {exc.start}") from None
    # Preserve the existing digest for all previously accepted UTF-8 files.
    return text, data if encoding == "utf-8-sig" else text.encode("utf-8")


def subtitle(data, page=""):
    if data.startswith(b"PK"):
        return msone_pack.extract(data, page, validate_srt, Problem)
    return validate_srt(data)


def validate_srt(data):
    text, data = decode_srt(data)
    if (len(data) > LIMIT or "\x00" in text or
            not re.match(r"\s*\d+\s+\d{1,2}:\d\d:\d\d[,.]\d{3}\s*-->\s*\d{1,2}:\d\d:\d\d[,.]\d{3}", text)
            or not re.search(r"[\u0d00-\u0d7f]", text)):
        raise Problem("No clear Malayalam SRT")
    return data


async def click_subtitle(tab, number):
    heading = tab.locator("#release-number")
    if RELEASE.findall(await heading.inner_text()) != [str(number)]:
        raise Problem("Release mismatch")
    button = tab.locator("#review-button")
    if not allowed(tab.url) or (await button.inner_text()).strip() != "പരിഭാഷ":
        raise Problem("Unknown subtitle button")
    async with tab.expect_download(timeout=20000) as event:
        await button.click()
    item = await event.value
    if not allowed(item.url.removeprefix("blob:")):
        raise Problem("Unexpected download host")
    path = await item.path()
    if path is None or path.stat().st_size > msone_pack.PACK_LIMIT:
        raise Problem("Check download size")
    with path.open("rb") as stream:
        return subtitle(stream.read(msone_pack.PACK_LIMIT + 1), tab.url)


async def browser_download(url, number):
    from playwright.async_api import async_playwright

    async def restrict(route):
        if allowed(route.request.url) and route.request.resource_type not in ("image", "media", "font"):
            await route.continue_()
        else:
            await route.abort()

    async with async_playwright() as pw:
        browser = await pw.chromium.launch(headless=True, chromium_sandbox=True,
                                           executable_path=os.getenv("STORE_CHROMIUM") or None)
        try:
            async with asyncio.timeout(45):
                tab = await browser.new_page(accept_downloads=True, service_workers="block")
                tab.set_default_timeout(10000)
                await tab.context.route("**/*", restrict)
                return await release_download(tab, url, number)
        finally:
            await browser.close()


async def release_download(tab, url, number):
    try:
        response = await tab.goto(url, wait_until="load", timeout=20000)
    except Exception as exc:
        raise Problem(f"Release navigation failed ({type(exc).__name__})") from exc
    if not response or not allowed(tab.url):
        raise Problem("Release page unavailable or redirected off site")
    if response.status != 200:
        raise Problem(f"Release page HTTP {response.status}")
    doc = Page()
    doc.feed(await tab.content())
    if doc.has_button:
        return await click_subtitle(tab, number)
    if set(RELEASE.findall(" ".join(doc.text))) != {str(number)} or len(doc.links) != 1:
        raise Problem("No verified button or unique file link")
    from helpers.http_input import session
    async with asyncio.timeout(20), session() as client:
        _, body = await read(client, urljoin(tab.url, doc.links.pop()))
        return subtitle(body, url)


async def series_download(page, number, season, hints, episodes):
    ident = await addon.series_id(page, number, hints, season)
    known = addon.known_series(page, number)
    expected = set(range(1, known[2]+1)) if known else set(episodes)
    title = msone_pack.season_info(page)[0]
    items, seen, total = [], set(), 0
    failure = "No verified season subtitles"
    for ep in sorted(expected | {1}):
        try:
            raw = await addon.episode_file(ident, season, ep)
            item = await asyncio.to_thread(subtitle, raw, page)
            if isinstance(item, msone_pack.Pack):
                if len(item.files) > 1:
                    return item
                name, item = item.files[0]
                if msone_pack.episode_key(name, season) != (season, ep):
                    raise Problem("Episode ZIP mismatch")
            if ep not in expected or item in seen:
                raise Problem("Unverified or repeated episode")
            total += len(item)
            if total > msone_pack.MAX_EXPANDED:
                raise Problem("Season subtitles too large")
            seen.add(item)
            items.append((f"{title}.S{season:02d}E{ep:02d}.Malayalam.srt", item))
        except (addon.Unavailable, Problem) as exc:
            failure = str(exc)
            if "HTTP 429" in failure or (not items and ep >= 3 and len(expected) > 10):
                break
    if not items:
        raise Problem(failure)
    return msone_pack.Pack(items, len(expected)-len(items))


async def download(page, number, hints=(), episodes=()):
    if not PAGE.fullmatch(page) or not allowed(page):
        raise Problem("Unexpected release URL")
    try:
        _, season = msone_pack.season_info(page)
        if season is not None:
            return await series_download(page, number, season, hints, episodes)
        return subtitle(await addon.download(page, number, hints), page)
    except Exception as exc:
        reason = str(exc) if isinstance(exc, (addon.Unavailable, Problem)) else type(exc).__name__
    try:
        return await browser_download(page, number)
    except Exception as exc:
        fallback = str(exc) if isinstance(exc, Problem) else type(exc).__name__
        raise Problem(f"Add-on {reason} · {fallback}") from None


COMMAND = re.compile(r"(?<![\w/])/([1-9]\d{0,5})(?![\w/])")
START = re.compile(r"https?://t\.me/msone_app\?start=([1-9]\d{0,5})(?!\w)", re.I)


def latest_numbers(message):
    text = message.text or message.caption or ""
    numbers = RELEASE.findall(text) + COMMAND.findall(text) + START.findall(text)
    for entity in (getattr(message, "entities", None) or getattr(message, "caption_entities", None) or []):
        numbers.extend(START.findall(entity.url or ""))
    for row in getattr(getattr(message, "reply_markup", None), "inline_keyboard", []) or []:
        for button in row:
            numbers.extend(COMMAND.findall(button.text))
            numbers.extend(RELEASE.findall(button.text))
            numbers.extend(START.findall(button.url or ""))
    return {int(n) for n in numbers if 0 < int(n) <= 999999}


async def latest(reader, peer):
    sent = await reader.send_message(peer, "/new")
    previous = None
    for delay in (2, 2, 3, 4, 5, 6):
        await asyncio.sleep(delay)
        numbers = set()
        async for m in reader.get_chat_history(peer, limit=80):
            if m.id == sent.id:
                break
            if m.id < sent.id or m.outgoing:
                raise Problem("Source chat changed during /new. Retry alone.")
            if m.from_user and m.from_user.id == peer:
                numbers.update(latest_numbers(m))
        else:
            raise Problem("Could not isolate /new.")
        if numbers and previous == numbers:
            return max(numbers)
        previous = numbers
    raise Problem("Cannot read latest release from /new. Supply start and end numbers.")
