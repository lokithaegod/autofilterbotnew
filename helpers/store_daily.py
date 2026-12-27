"""Daily release discovery. Keep movie IDs and retries separate from delivery jobs."""
from datetime import datetime, timedelta, timezone
import os
import re

from helpers.store_search import request, words

LANGUAGES = ("ml", "ta", "te", "kn", "hi", "en", "ko", "ja")
IST = timezone(timedelta(hours=5, minutes=30))
STATE = {"_id": "daily_movies"}


def discover(year, today, language):
    import requests
    params = {"primary_release_year": year, "primary_release_date.lte": today.isoformat(),
              "include_adult": "false", "language": "en-US", "page": 1,
              "sort_by": "popularity.desc" if language else "vote_average.desc"}
    if language:
        params["with_original_language"] = language
    else:
        params["vote_count.gte"] = 500
    response = requests.get("https://api.themoviedb.org/3/discover/movie", params=params,
                            headers={"Authorization": "Bearer " + os.environ["STORE_TMDB_TOKEN"]},
                            timeout=15, allow_redirects=False)
    response.raise_for_status()
    return response.json()["results"][:20]


def candidates(results, year, today, language):
    for rank, movie in enumerate(results):
        code = movie.get("original_language") or ""
        name = " ".join((movie.get("title") or "").split())
        try:
            released = datetime.strptime(movie.get("release_date") or "", "%Y-%m-%d").date()
            if (released.year != year or released > today or movie.get("adult")
                    or type(movie.get("id")) is not int or not words(name)
                    or (language and language != code) or re.search(r"[@<>/]", name)
                    or (code == "ja" and 16 in movie.get("genre_ids", []))):
                continue
            request(["movie", code, str(year), name])
        except ValueError:
            continue
        yield dict(_id="film_" + str(movie["id"]), film=True, name=name, year=year,
                   original=code, rank=rank, priority=LANGUAGES.index(code) if code in LANGUAGES else 8,
                   recent=released.isoformat() if year == today.year else "", alpha=name.casefold())


def refresh(db, today, state):
    """Retry partial refreshes without resetting completed searches."""
    archive = state.get("archive", today.year - 1)
    if archive < 1888 or archive >= today.year:
        archive = today.year - 1
    count = 0
    for year in (today.year, archive):
        batch = {}
        for lang in (*LANGUAGES, None):
            if not (db.find_one(STATE) or {}).get("enabled"):
                return
            results = discover(year, today, lang)
            for row in candidates(results, year, today, lang):
                batch.setdefault(row["_id"], row)
        for key, movie in batch.items():
            movie.pop("_id")
            db.update_one({"_id":key}, {"$set":movie, "$setOnInsert":{"due":0}}, upsert=True)
        count += len(batch)
    db.update_one(STATE, {"$set":{"date":today.isoformat(), "archive":archive-1,
                                  "count":count, "refresh_retry":0, "refresh_error":""}})


def take(db, now):
    # Reserve before sending a query. A restart can recover a stale reservation.
    # Fresh titles ahead of rechecks, except every fifth slot for overdue retries.
    queue = {"film":True, "due":{"$lte":now}}
    if int(now // 180) % 5:
        first = db.find_one_and_update({"film":True, "due":0},
            {"$set":{"due":now+1800}}, sort=[("year",-1),("recent",-1),
                                             ("priority",1),("alpha",1),("_id",1)])
        if first:
            return first
    return db.find_one_and_update(queue,
        {"$set":{"due":now+1800}}, sort=[("due",1), ("year",-1), ("recent",-1),
                                         ("priority",1), ("alpha",1), ("_id",1)])


def finish(db, movie, count, now):
    db.update_one({"_id":movie["_id"]}, {"$set":{"due":now+(30 if count else 7)*86400,
                                                "last":now, "matches":count}})
