"""Token-free movie lists, year and language ordering, and persistent retries."""
from datetime import date, datetime, timedelta, timezone
import re
import time

from helpers.store_search import request, words

LANGUAGES = ("ml", "ta", "te", "kn", "hi", "en", "ko", "ja")
IST = timezone(timedelta(hours=5, minutes=30))
STATE = {"_id": "daily_movies"}
ORDER = [("year",-1), ("priority",1), ("recent",-1), ("alpha",1), ("_id",1)]


def discover(start, end):
    import requests
    # Date windows keep the public query bounded without a result-count limit.
    query = f"""
    SELECT DISTINCT ?film ?title ?code ?released ?links WHERE {{
      {{ SELECT ?film ?released WHERE {{
      ?film wdt:P577 ?released . hint:Prior hint:rangeSafe true .
      FILTER(?released >= "{start}T00:00:00Z"^^xsd:dateTime &&
             ?released < "{end}T00:00:00Z"^^xsd:dateTime)
      }} }}
      VALUES ?type {{ wd:Q11424 wd:Q24869 wd:Q202866 }}
      ?film wdt:P31 ?type ; wdt:P364 ?language ; rdfs:label ?title ;
            wikibase:sitelinks ?links .
      ?language wdt:P218 ?code .
      FILTER(LANG(?title)="en")
      FILTER NOT EXISTS {{ ?film wdt:P31 wd:Q202866 ; wdt:P364 wd:Q5287 }}
      FILTER NOT EXISTS {{ ?film wdt:P577 ?prior . FILTER(?prior < ?released) }}
    }}"""
    response = requests.get("https://query.wikidata.org/sparql",
        params={"query": query, "format":"json"},
        headers={"User-Agent":"CineBuddyMovieList/1.0 (https://github.com/lokithaegod/autofilterbotnew)"},
        timeout=70, allow_redirects=False)
    response.raise_for_status()
    return [{k:v["value"] for k,v in row.items()} for row in response.json()["results"]["bindings"]]


def candidates(results, year, today):
    for movie in results:
        code = movie["code"]
        name = " ".join(movie["title"].split())
        key = movie["film"].rsplit("/",1)[-1]
        try:
            released = date.fromisoformat(movie["released"][:10])
            if (released.year != year or released > today or not re.fullmatch("Q[0-9]+",key)
                    or not words(name) or re.search(r"[@<>/]", name)
                    or (code not in LANGUAGES and int(movie["links"]) < 10)):
                continue
            request(["movie", code, str(year), name])
        except ValueError:
            continue
        yield dict(_id="wd_" + key, film=True, name=name, year=year, original=code,
                   priority=LANGUAGES.index(code) if code in LANGUAGES else len(LANGUAGES),
                   recent=released.isoformat() if year == today.year else "", alpha=name.casefold())


def error_label(exc):
    response = getattr(exc,"response",None)
    return f"HTTP {response.status_code}" if response is not None else type(exc).__name__


def window(start,end):
    """Split a timed-out query once. Never fan out rate limits or denials."""
    try:
        return discover(start,end)
    except Exception as exc:
        status = getattr(getattr(exc,"response",None),"status_code",None)
        if (end-start).days < 2 or (status not in (502,504) and type(exc).__name__ != "ReadTimeout"):
            raise
        middle = start+(end-start)//2
        time.sleep(2)
        left = discover(start,middle)
        time.sleep(1)
        return left + discover(middle,end)


def backup(db, year, today):
    from helpers.store_fallback import malayalam
    total = 0
    for released,name in malayalam(year):
        if released > today or re.search(r"[@<>/]",name):
            continue
        try:
            request(["movie","ml",str(year),name])
        except ValueError:
            continue
        alpha = name.casefold()
        key = f"wiki_ml_{year}_{alpha}"
        if db.find_one({"film":True,"year":year,"original":"ml","alpha":alpha}):
            continue
        db.update_one({"_id":key},{"$setOnInsert":dict(film=True,year=year,original="ml",
            name=name,alpha=alpha,priority=0,recent=released.isoformat(),due=0)},upsert=True)
        total += 1
    return total


def refresh(db, today, state):
    """Keep completed months on failure and retry only unfinished work."""
    live = state.get("date") != today.isoformat()
    year = today.year if live else state.get("archive", today.year-1)
    if year < 1900:
        return
    run = f"{today if live else 'archive'}-{year}"
    month_from = state.get("next_month",1) if state.get("run")==run else 1
    for month in range(month_from,13):
        start = date(year,month,1)
        if start > today:
            break
        end = min(today+timedelta(days=1), date(year+month//12,month%12+1,1))
        if not (db.find_one(STATE) or {}).get("enabled"):
            return
        db.update_one(STATE,{"$set":{"progress":f"Wikidata · {start:%Y-%m}","at":time.time(),
                                     "run":run,"next_month":month,"list_year":year}})
        try:
            results = window(start,end)
        except Exception as exc:
            code = error_label(exc)
            headers = getattr(getattr(exc,"response",None),"headers",{})
            delay = str(headers.get("Retry-After",""))
            seconds = max(900,int(delay) if delay.isdigit() else 0)
            if live and state.get("backup_day") != today.isoformat():
                try:
                    added = backup(db,year,today)
                    code += f" · Wikipedia ML +{added}"
                    if added:
                        db.update_one(STATE,{"$set":{"backup_day":today.isoformat()}})
                except Exception as other:
                    code += " · Wikipedia "+error_label(other)
            count = db.count_documents({"film":True,"year":year})
            db.update_one(STATE,{"$set":{"count":count,"refresh_error":f"{start:%Y-%m} · {code}",
                "refresh_retry":time.time()+seconds,"progress":"Partial list" if count else "List refresh failed",
                "at":time.time()}})
            return
        batch = {}
        for row in candidates(results,year,today):
            key = row["_id"]
            if key not in batch or row["priority"] < batch[key]["priority"]:
                batch[key] = row
        for key,movie in batch.items():
            movie.pop("_id")
            if movie["original"]=="ml":
                alias = f"wiki_ml_{year}_{movie['alpha']}"
                if db.find_one({"_id":alias}):
                    key = alias
            db.update_one({"_id":key},{"$set":movie,"$setOnInsert":{"due":0}},upsert=True)
        count = db.count_documents({"film":True,"year":year})
        db.update_one(STATE,{"$set":{"next_month":month+1,"count":count,"at":time.time()}})
        time.sleep(0.5)
    db.update_one(STATE, {"$set":{"date":today.isoformat(), "list_year":year,
        "archive":state.get("archive",year-1) if live else year-1, "run":"","next_month":1,
        "count":db.count_documents({"film":True,"year":year}),"refresh_retry":0,"refresh_error":""}})


def take(db, now):
    # Reserve the first unattempted movie. Do not jump languages after a crash.
    first = db.find_one({"film":True,"last":{"$exists":False}},sort=ORDER)
    if first:
        # Allow due retries from completed groups, without opening a later group.
        retry = db.find_one_and_update({"film":True, "last":{"$exists":True},
            "due":{"$lte":now}, "$or":[{"year":{"$gt":first["year"]}},
                {"year":first["year"],"priority":{"$lte":first["priority"]}}]},
            {"$set":{"due":now+1800}},sort=[("due",1),*ORDER])
        if retry:
            return retry
        query = {"_id":first["_id"],"due":{"$lte":now}}
    else:
        query = {"film":True,"due":{"$lte":now}}
    return db.find_one_and_update(query, {"$set":{"due":now+1800}}, sort=ORDER)


def finish(db, movie, count, now):
    db.update_one({"_id":movie["_id"]}, {"$set":{"due":now+(30 if count else 7)*86400,
                                                "last":now, "matches":count}})
