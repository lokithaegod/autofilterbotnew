"""PhonoFilm Latest title discovery only. No detail or download requests."""
from urllib.error import HTTPError
import hashlib
import re
import time
from helpers.store_catalogue import latest, FEEDS
from helpers.store_search import request, words

STATE = {"_id": "phono_latest"}
END = re.compile(r"\s+(?:(?:\d{1,2}\.\d+|NR|N/A)\s+)?((?:19|20)\d\d)$", re.I)
UPDATE = re.compile(r"\s+((?:S\d{1,3}(?:E\d+(?:-E?\d+)?)?|Season\s+\d+|Episode\s+\d+)\b.*)$", re.I)


def card(feed, label):
    text = " ".join(label.split())
    end = END.search(text)
    if not end or re.search(r"\banime\b|https?://|@|[<>]", text, re.I):
        raise ValueError("Invalid listing")
    kind = "movie" if feed == "movie" else "series"
    name = text[:end.start()]
    change = UPDATE.search(name) if kind == "series" else None
    rev = words(change[1]) if change else ""
    if change:
        name = name[:change.start()]
    name = re.sub(r"\s+(?:all qualities )?(?:added|updated|completed)$", "", name, flags=re.I)
    # An image alt and the visible caption may both include the title.
    mid = len(name)//2
    if name[mid:mid+1] == " " and name[:mid] == name[mid+1:]:
        name = name[:mid]
    request([kind, "zz", end[1], name])
    key = hashlib.sha256(repr((kind, name.casefold(), end[1], rev)).encode()).hexdigest()
    return dict(key=key, name=name, kind=kind, year=int(end[1]))


def refresh(db, now):
    previous = db.find_one(STATE) or {}
    pending = {m["key"]:m for m in previous.get("pending", [])}
    seen = set(previous.get("seen", []))
    new, errors, skipped = {}, [], 0
    denied = False
    for feed in FEEDS:
        try:
            rows = latest(feed)
        except HTTPError as exc:
            errors.append(f"{feed} HTTP {exc.code}")
            denied |= exc.code == 403
            exc.close()
            continue
        except Exception as exc:
            errors.append(feed + " " + type(exc).__name__)
            continue
        for label in rows.values():
            try:
                item = card(feed, label)
            except ValueError:
                skipped += 1
                continue
            if item["key"] not in seen:
                new[item["key"]] = item
    # Keep a rolling history and never discard an unfinished search.
    history = list(dict.fromkeys(previous.get("seen", []) + list(new)))[-30000:]
    pending = list({**new, **pending}.values())
    data = dict(pending=pending, seen=history, next_scan=now+(600 if errors and not denied else 3600),
                summary=f"{len(new)} new · {skipped} skipped " + ", ".join(errors))
    if denied:
        data["summary"] += " · Access denied. Next scan in 1h."
        if len(errors) == len(FEEDS) and not pending:
            data["summary"] += " Use /storelist saved if a TXT list exists."
    db.update_one(STATE, {"$set":data}, upsert=True)
    return data


def take(db, state):
    now = time.time()
    data = db.find_one(STATE) or {}
    if now >= data.get("next_scan", 0):
        data = refresh(db, now)
    if not data["pending"]:
        return None, data
    movie = dict(data["pending"][0])
    code = state.get("list_lang") if any(m["name"].casefold() == movie["name"].casefold() and m["year"] == movie["year"] and m["kind"] == movie["kind"]
        for m in state.get("names", [])) else None
    if not code and movie["kind"] == "movie":
        codes = db.distinct("original", {"film":True,"year":movie["year"],"alpha":movie["name"].casefold()})
        if len(codes)==1:
            code = codes[0]
    movie["original"] = code or "zz"
    return movie, data


def finish(db, movie):
    db.update_one(STATE, {"$pull":{"pending":{"key":movie["key"]}}})
