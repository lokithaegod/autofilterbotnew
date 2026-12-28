"""Private IMDb list from the official non-commercial download files."""
import asyncio
import gzip
import io
import time
from urllib.request import urlopen

CREDIT = "Information courtesy of IMDb (https://www.imdb.com). Used with permission."
STATE = {"_id":"imdb_private"}


def bar(percent):
    filled = percent // 10
    return "▰"*filled + "▱"*(10-filled) + f" {percent}%"


def estimate(dataset, done, size, elapsed):
    low, weight = (0,90) if dataset == "basics" else (90,8)
    if not size:
        return f"{dataset} · {done//1000000} MB · {int(elapsed)}s elapsed"
    percent = min(low+weight, low + int(weight*done/size))
    eta = f" · ~{max(1,round(elapsed*(100-percent)/percent))}s left" if percent and elapsed >= 3 else ""
    return f"{bar(percent)} · {dataset}{eta}"


class Meter:
    def __init__(self, stream, dataset, update, start):
        self.stream, self.dataset, self.update, self.start = stream, dataset, update, start
        self.size = int(stream.headers.get("Content-Length") or 0)
        self.done = self.last = 0

    def read(self, n=-1):
        chunk = self.stream.read(n)
        self.done += len(chunk)
        now = time.monotonic()
        if now-self.last >= 1:
            self.update(estimate(self.dataset,self.done,self.size,now-self.start))
            self.last = now
        return chunk


def rows(dataset, update, start):
    url = "https://datasets.imdbws.com/title." + dataset + ".tsv.gz"
    with urlopen(url, timeout=90) as stream, gzip.GzipFile(fileobj=Meter(stream,dataset,update,start)) as data:
        if not data.readline().startswith(b"tconst\t"):
            raise ValueError("Invalid IMDb header")
        for line in data:
            yield line.rstrip(b"\r\n").split(b"\t")


def report(year, update=lambda text: None):
    start = time.monotonic()
    titles = {}
    for key, kind, title, _, adult, release_year, _, _, genres in rows("basics",update,start):
        if release_year != str(year).encode() or kind not in (b"movie",b"tvSeries",b"tvMiniSeries"):
            continue
        if adult != b"0":
            continue
        titles[key] = ("[series] " if kind != b"movie" else "") + title.decode()
    if not titles:
        raise ValueError("Empty list")
    votes = {key:int(n) for key, _, n in rows("ratings",update,start) if key in titles}
    update(bar(98)+" · Sorting")
    ordered = sorted(titles,key=lambda k:(-votes.get(k,0),titles[k].casefold(),k))
    header = (CREDIT+"\n\n").encode()
    parts = [io.BytesIO()]
    parts[0].write(header)
    for key in ordered:
        line = f"{titles[key]} ({year})\n".encode()
        if parts[-1].tell()+len(line)>1000000:
            parts.append(io.BytesIO())
            parts[-1].write(header)
        parts[-1].write(line)
    for i,doc in enumerate(parts,1):
        doc.name = f"IMDb-{year}" + (f"-{i}" if len(parts)>1 else "") + ".txt"
        doc.seek(0)
    return parts, len(titles)


async def tick(db, client, owner, state):
    query = dict(STATE, enabled=True, token=state["token"])
    async def note(progress, delay):
        await asyncio.to_thread(db.update_one,query,{"$set":{"progress":progress,"next":time.time()+delay}})
    msg = None
    latest = [bar(0)+" · Starting"]
    async def display(text):
        nonlocal msg
        if msg:
            try:
                await msg.edit_text(f"IMDb {state['year']} · {text}")
            except Exception:
                msg = None  # A failed progress edit must not discard the report.
    try:
        await note(latest[0],3600)
        try:
            msg = await client.send_message(owner,f"IMDb {state['year']} · {latest[0]}")
        except Exception:
            pass
        task = asyncio.create_task(asyncio.to_thread(report,state["year"],latest.append))
        last = latest[0]
        while not task.done():
            await asyncio.wait([task],timeout=10)
            if not task.done() and latest[-1] != last and await asyncio.to_thread(db.find_one,query):
                last = latest[-1]
                await note(last,3600)
                await display(last)
        docs,count = await task
        for i,doc in enumerate(docs or [],1):
            if not await asyncio.to_thread(db.find_one,query):
                return await display("Stopped")
            await client.send_document(owner,doc,caption=f"{count} titles by vote count · {i}/{len(docs)}. Private use only. "+CREDIT)
        if docs:
            text = f"{bar(100)} · {count} titles sent"
            await note(text,86400)
            await display(text)
    except Exception as exc:
        text = "Failed · "+type(exc).__name__
        await note(text,max(3600,getattr(exc,"value",0)+2))
        await display(text)
