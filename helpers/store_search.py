"""Bounded owner-initiated ProSearch queries over the existing user session."""
import asyncio
import re

from helpers.store_files import LANG
from helpers.store_selection import VIDEO

BOT = "ProSearchM11Bot"
SIZE = re.compile(r"^\s*\[\d+(?:\.\d+)?\s*(?:MB|GB|MiB|GiB)\]\s*", re.I)
NEXT = re.compile(r"next\s*\[(\d+)/(\d+)\]", re.I)
QUALITY = re.compile(r"(?<!\d)(480|720|1080|2160)p(?!\d)", re.I)
EP = re.compile(r"(?<![a-z0-9])s(\d{1,3})e(\d{1,4})(?![a-z0-9])", re.I)
LANGS = dict(LANG, telugu="te", kannada="kn", eng="en", tam="ta", mal="ml",
             hin="hi", kor="ko", tel="te", kan="kn", jpn="ja", spa="es")
GATE = re.compile(r"\b(?:join|subscribe|verification|verify|watch ads|captcha)\b", re.I)


def words(s):
    return " ".join(re.findall(r"[^\W_]+", s.casefold()))


def request(args):
    kind, original, year, *parts = args
    title = " ".join(parts).strip()
    if (kind not in ("movie", "series", "drama") or not re.fullmatch("[a-z]{2}", original)
            or original == "un" or not re.fullmatch(r"(19|20)\d\d", year)
            or not words(title) or len(title) > 150 or title.startswith("/")
            or "anime" in words(title).split()):
        raise ValueError("Invalid search")
    return dict(title=f"{title} {year}".casefold(), original=original, kind=kind,
                source=BOT.lower(), rows=[])


def matches(plan, name):
    title = words(plan["title"])
    label = words(name)
    if "anime" in label.split():
        return False
    base = title.rsplit(" ",1)[0]+" "
    return label.startswith(title+" ") or (plan["kind"]!="movie" and
        label.startswith(base) and EP.match(label[len(base):]) is not None)


def parse(plan, msg):
    media = msg.document or msg.video
    if not media or msg.has_protected_content or not media.file_unique_id or not media.file_size:
        return
    name = media.file_name or ""
    if not VIDEO.fullmatch(name) or not matches(plan, name):
        return
    label = words(name)
    prefix = words(plan["title"])
    if not label.startswith(prefix+" "):
        prefix = prefix.rsplit(" ",1)[0]
    tail = label[len(prefix):]
    quality = QUALITY.search(tail)
    ep = EP.search(tail)
    if not quality or bool(ep) == (plan["kind"] == "movie"):
        return
    # Ignore promotional links and subtitle descriptions when inferring audio.
    caption = (msg.caption or "").split("Latest Updates")[0]
    audio = [line for line in caption.splitlines() if "🔊" in line or "🔉" in line
             or "🎙" in line or "🎧" in line or re.match(r"(?i)^\s*audio\b", line)]
    tags = set(words(" ".join(audio) or tail).split())
    tracks = {LANGS.get(tag, tag) for tag in tags} & {plan["original"], "ta"}
    multi = bool(re.search(r"\bmulti(?:audio|lang(?:uage)?)?\b", words(tail+" "+caption)))
    if plan.get("all_audio") and not tracks and not multi:
        tracks = {"zz"}  # Unrestricted language pool, still require ESUB.
    esub = bool(re.search(r"\b(?:e|eng|english)\s*sub(?:title)?s?\b", words(tail+" "+caption)))
    if not multi and (not tracks or not esub):
        return
    return dict(name=name, size=media.file_size, uid=media.file_unique_id,
                mid=msg.id, chat=msg.from_user.id, quality=int(quality[1]),
                audio=sorted(tracks) or ["multi"], multi=multi, subtitle_filter=esub,
                episode=f"S{int(ep[1]):02}E{int(ep[2]):02}" if ep else "")


def buttons(msg):
    return [b for row in getattr(msg.reply_markup, "inline_keyboard", []) for b in row]


async def wait(reader, peer, floor, previous=None, file=False):
    for seconds in (1,1,2,2,3,3,3,5,5,5):
        await asyncio.sleep(seconds)
        async for m in reader.get_chat_history(peer, limit=12):
            if m.id < floor:
                break
            if m.outgoing or not m.from_user or m.from_user.id != peer:
                continue
            if not file and previous is None and m.id > floor:
                if m.document or m.video:
                    return m
                if re.search(r"no results? found",m.text or "",re.I):
                    raise ValueError("No results found")
            keys = buttons(m)
            if file and m.id > floor and (m.document or m.video):
                return m
            if GATE.search((m.text or "") + " " + " ".join(b.text for b in keys if not SIZE.match(b.text))):
                raise ValueError("Access prompt. Check ProSearch chat, then retry.")
            if not file and any(SIZE.match(b.text) for b in keys):
                if [b.callback_data for b in keys] != previous:
                    return m
    raise ValueError("No new result in 30s. Check ProSearch chat.")


async def search(reader, plan, progress, expected=None, missing=None, gap=1):
    peer = await reader.get_users(BOT)
    if not peer.is_bot:
        raise ValueError("Unexpected source")
    plan["peer"] = peer.id
    plan["account"] = (await reader.get_me()).id
    if expected and expected != (plan["peer"], plan["account"]):
        raise ValueError("Unexpected source or account")
    query = await reader.send_message(peer.id, plan.get("query",plan["title"]), parse_mode=None)
    page = await wait(reader, peer.id, query.id)
    if page.document or page.video:
        row = parse(plan,page)
        plan["rows"] = [row] if row else []
        return
    seen = set()
    rows = {}
    for number in range(1, 21):
        keys = buttons(page)
        more = None
        await progress(f"Page {number} · {len(seen)} checked · {len(rows)} eligible")
        for b in keys:
            if not b.callback_data:
                continue
            nav = NEXT.search(b.text)
            if nav and int(nav[1]) == number < int(nav[2]):
                more = b
            label = SIZE.sub("", b.text)
            title = words(plan["title"].rsplit(" ", 1)[0])
            if (label == b.text or not words(label).startswith(title + " ") or not QUALITY.search(label)
                    or b.callback_data in seen):
                continue
            if len(seen) >= 100:
                raise ValueError("Over 100 candidates. Narrow the query.")
            seen.add(b.callback_data)
            await progress(f"Page {number} · file {len(seen)} · {len(rows)} eligible")
            if gap > 1:
                await asyncio.sleep(gap-1)
            next_id = None
            async for latest in reader.get_chat_history(peer.id, limit=1):
                next_id = latest.id
            if not next_id:
                raise ValueError("Missing chat history")
            try:
                result = await reader.request_callback_answer(peer.id, page.id, b.callback_data)
            except asyncio.TimeoutError:
                # Some bots deliver media without acknowledging the button.
                result = None
            if GATE.search(getattr(result, "message", "") or ""):
                raise ValueError("Access prompt. Check ProSearch chat, then retry.")
            try:
                received = await wait(reader, peer.id, next_id, file=True)
            except ValueError as exc:
                if not missing or not str(exc).startswith("No new result"):
                    raise
                await missing(label, "No file received in 30s")
                continue
            if missing and received.has_protected_content:
                await missing(label, "Forwarding restricted")
            item = parse(plan, received)
            if item:
                rows[item["uid"]] = item
        if not more:
            plan["rows"] = list(rows.values())
            return
        await progress(f"Opening page {number+1}")
        if gap > 1:
            await asyncio.sleep(gap-1)
        result = await reader.request_callback_answer(peer.id, page.id, more.callback_data)
        if GATE.search(getattr(result, "message", "") or ""):
            raise ValueError("Access prompt. Check ProSearch chat, then retry.")
        page = await wait(reader, peer.id, page.id, [b.callback_data for b in keys])
    raise ValueError("More than 20 pages. Narrow the query.")
