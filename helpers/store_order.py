"""Durable, one-owner catalogue queue. Use the same store_jobs collection."""
import re
import unicodedata
from urllib.parse import urlsplit

LANGUAGES = ("en", "ko", "ja", "zh", "es", "fr", "ml", "ta", "hi")
YEAR = re.compile(r"(?<!\d)(?:18[89]\d|19\d\d|20\d\d)(?!\d)")
SORT = [("fresh", -1), ("year", -1), ("language", 1), ("alpha", 1), ("_id", 1)]


def canonical(raw):
    if not raw:
        return ""
    u = urlsplit(raw)
    if u.scheme != "https" or u.netloc != "phonofilm.cc" or not re.fullmatch(r"/content/[\w%-]+/?", u.path):
        raise ValueError("Invalid catalogue URL")
    return "https://phonofilm.cc" + u.path.rstrip("/")


def metadata(title, audio="", year=None):
    text = unicodedata.normalize("NFKC", title).casefold().strip()
    years = list(YEAR.finditer(text))
    if year is None and years and years[-1].start() > 0:
        year = int(years[-1][0])
        text = text[:years[-1].start()].strip()
    if year is not None and not YEAR.fullmatch(str(year)):
        raise ValueError("Invalid year")
    name = " ".join(re.findall(r"[^\W_]+", text))
    alpha = re.sub(r"[0-9]+", lambda m: m[0].zfill(16), name)
    rank = LANGUAGES.index(audio) if audio in LANGUAGES else len(LANGUAGES)
    return {"year":int(year or 0), "language":rank, "alpha":alpha}


def report_key(row):
    info = metadata(row["label"], row.get("original",""))
    return -row["fresh"], -info["year"], info["language"], info["alpha"], row["url"]


def enqueue(db, plan, url="", year=None, urgent=False):
    url = canonical(url)
    stamp = 0
    if url:
        for kind in ("movie","series","asian"):
            feed = db.find_one({"_id":"feed_"+kind}, {"arrivals":1}) or {}
            stamp = max(stamp, dict(feed.get("arrivals", [])).get(url,0))
    # One immutable plan per content and selection. An exact resubmit is idempotent.
    import hashlib
    import json
    signature = json.dumps(plan, sort_keys=True, ensure_ascii=False).encode()
    key = "plan_" + hashlib.sha256(signature).hexdigest()
    info = metadata(plan["title"], plan["original"], year)
    item = dict(plan=plan, url=url, queued=True, **info)
    db.update_one({"_id":key}, {"$setOnInsert":item, "$max":{"fresh":max(stamp,int(urgent))}}, upsert=True)


def pending(db):
    return list(db.find({"queued":True}, {"plan.rows":0}).sort(SORT).limit(10))


def activate(db):
    """Copy first, remove second. A restart between writes can safely retry."""
    current = db.find_one({"_id":"active"})
    if current and current["state"] not in ("done", "stopped"):
        return None
    if current and current.get("source_plan"):
        db.delete_one({"_id":current["source_plan"]})
    item = db.find_one({"queued":True}, sort=SORT)
    if not item:
        return None
    plan = item["plan"]
    job = dict(_id="active", plan=plan, picks=plan["rows"], state="planned",
               source_plan=item["_id"], fresh=item["fresh"], url=item["url"])
    db.replace_one({"_id":"active"}, job, upsert=True)
    db.delete_one({"_id":item["_id"]})
    return job
