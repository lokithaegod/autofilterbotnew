"""Read one numbered Msone reply and its public subtitle link."""
import asyncio
import io
import re
import zipfile
from html.parser import HTMLParser
from urllib.parse import urljoin, urlsplit

from helpers.store_selection import VIDEO

RELEASE = re.compile(r"(?:റിലീസ്|release)\s*(?:no\.?|number)?\s*[-–—:#]*\s*(\d+)\b", re.I)
PAGE = re.compile(r"https://(?:www\.)?malayalamsubtitles\.org/languages/[\w%./-]+", re.I)
LIMIT = 3_000_000


class Problem(Exception):
    pass


def parse(messages, number):
    files, links, releases = {}, set(), []
    for m in messages:
        text = m.text or m.caption or ""
        found = RELEASE.findall(text)
        if found:
            releases.extend(map(int, found))
        links.update(PAGE.findall(text))
        for entity in (getattr(m, "entities", None) or getattr(m, "caption_entities", None) or []):
            if PAGE.fullmatch(entity.url or ""):
                links.add(entity.url)
        media = m.document or m.video
        if (not media or m.has_protected_content or not media.file_unique_id
                or not VIDEO.fullmatch(media.file_name or "")):
            continue
        if 450_000_000 <= (media.file_size or 0) <= 2_000_000_000:
            files[media.file_unique_id] = m.id
    if releases and releases != [number]:
        raise Problem("Unexpected release in source chat. Check the bot reply.")
    if len(links) > 1:
        raise Problem("Multiple subtitle pages. Check the source chat.")
    if releases and links:
        return links.pop(), files


async def collect(reader, peer, number):
    sent = await reader.send_message(peer, f"/{number}")
    previous = None
    result = None
    for delay in (2, 2, 3, 3, 4, 5, 6):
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
        result = parse(replies, number)
        ids = [m.id for m in replies]
        if result and result[1] and previous == ids and delay >= 3:
            return result
        previous = ids
    if result:
        return result
    raise Problem("No verified release and page. Check the source chat for access prompts.")


def allowed(url):
    p = urlsplit(url)
    return p.scheme == "https" and p.netloc in ("malayalamsubtitles.org", "www.malayalamsubtitles.org")


class Page(HTMLParser):
    def __init__(self):
        super().__init__()
        self.links = set()
        self.text = []

    def handle_data(self, data):
        self.text.append(data)

    def handle_starttag(self, tag, attrs):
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
                break
            data = bytearray()
            async for chunk in response.content.iter_chunked(65536):
                data.extend(chunk)
                if len(data) > LIMIT:
                    raise Problem("File too large")
            return url, bytes(data)
    raise Problem("No public download")


def subtitle(data):
    if data.startswith(b"PK"):
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            entries = [f for f in archive.infolist() if f.filename.lower().endswith(".srt")]
            if len(entries) != 1 or entries[0].file_size > LIMIT:
                raise Problem("Check archive manually")
            with archive.open(entries[0]) as stream:
                data = stream.read(LIMIT + 1)
    text = data.decode("utf-8-sig")
    if (len(data) > LIMIT or "\x00" in text or
            not re.match(r"\s*\d+\s+\d{1,2}:\d\d:\d\d[,.]\d{3}\s*-->\s*\d{1,2}:\d\d:\d\d[,.]\d{3}", text)
            or not re.search(r"[\u0d00-\u0d7f]", text)):
        raise Problem("No clear Malayalam SRT")
    return data


async def download(page, number):
    from helpers.http_input import session
    async with asyncio.timeout(20), session() as client:
        url, data = await read(client, page)
        doc = Page()
        doc.feed(data.decode("utf-8"))
        if set(RELEASE.findall(" ".join(doc.text))) != {str(number)} or len(doc.links) != 1:
            raise Problem("Check download page manually")
        _, body = await read(client, urljoin(url, doc.links.pop()))
        return subtitle(body)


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
