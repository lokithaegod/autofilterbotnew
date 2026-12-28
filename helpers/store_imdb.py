"""Private IMDb list from the official non-commercial download files."""
import asyncio
import gzip
import io
import time
from urllib.request import urlopen

CREDIT = "Information courtesy of IMDb (https://www.imdb.com). Used with permission."
STATE = {"_id":"imdb_private"}


def rows(dataset):
    url = "https://datasets.imdbws.com/title." + dataset + ".tsv.gz"
    with urlopen(url, timeout=90) as stream, gzip.GzipFile(fileobj=stream) as data:
        if not data.readline().startswith(b"tconst\t"):
            raise ValueError("Invalid IMDb header")
        for line in data:
            yield line.rstrip(b"\r\n").split(b"\t")


def report(year):
    titles = {}
    for key, kind, title, _, adult, start, _, _, genres in rows("basics"):
        if start != str(year).encode() or kind not in (b"movie",b"tvSeries",b"tvMiniSeries"):
            continue
        if adult != b"0" or b"Animation" in genres.split(b","):
            continue
        titles[key] = ("[series] " if kind != b"movie" else "") + title.decode()
    if not titles:
        raise ValueError("Empty list")
    votes = {key:int(n) for key, _, n in rows("ratings") if key in titles}
    ordered = sorted(titles,key=lambda k:(-votes.get(k,0),titles[k].casefold(),k))
    lines = [CREDIT, ""] + [f"{titles[k]} ({year})" for k in ordered]
    result = io.BytesIO("\n".join(lines).encode())
    result.name = f"IMDb-{year}.txt"
    return result, len(titles)


async def tick(db, client, owner, state):
    query = dict(STATE, enabled=True, token=state["token"])
    async def note(progress, delay):
        await asyncio.to_thread(db.update_one,query,{"$set":{"progress":progress,"next":time.time()+delay}})
    await note("Reading IMDb datasets", 3600)
    try:
        doc, count = await asyncio.to_thread(report,state["year"])
        if await asyncio.to_thread(db.find_one,query):
            await client.send_document(owner,doc,caption=f"{count} titles by vote count. Private use only. "+CREDIT)
            await note(f"{count} titles sent",86400)
    except Exception as exc:
        await note("Failed · "+type(exc).__name__,max(3600,getattr(exc,"value",0)+2))
