"""Owner-specified search titles, independent of the discovery catalogue."""
import re
import time
from uuid import uuid4
from helpers.store_daily import STATE
from helpers.store_search import request


def parse(text, language, year):
    if not re.fullmatch(r"(19|20)\d{2}",year):
        raise ValueError("Use a four-digit year")
    titles = {}
    from helpers.store_imdb import CREDIT
    for number,line in enumerate(text.splitlines(),1):
        name = " ".join(line.split())
        if not name or name == CREDIT:
            continue
        kind = "series" if name.casefold().startswith("[series] ") else "movie"
        name = re.sub(r"^\[(?:movie|series)\] ", "", name,flags=re.I)
        suffix = re.search(r"\s+\(((?:19|20)\d{2})\)$",name)
        release = suffix[1] if suffix else year
        if suffix:
            name = name[:suffix.start()]
        try:
            if name.startswith("/") or "://" in name or name.startswith("@"):
                raise ValueError()
            request([kind,"zz" if language=="all" else language,release,name])
        except ValueError:
            if language == "all":
                continue
            raise ValueError(f"Check line {number}, language code and year") from None
        titles.setdefault((kind,name.casefold(),release),dict(name=name,kind=kind,year=int(release)))
    if not titles:
        raise ValueError("Empty list")
    return list(titles.values())


def install(db, titles, lang, year):
    # Keep the cursor and names together. Replacing a list never deletes catalogue rows.
    db.update_one(STATE,{"$set":dict(enabled=False,phono=False,retry=0,owner_list=uuid4().hex,names=titles,
        list_lang=lang,list_year=int(year),position=0,progress="List ready. /storedaily on",
        at=time.time())},upsert=True)


def current(state):
    i = state["position"]
    if i < len(state["names"]):
        return dict(state["names"][i], original=state["list_lang"],
                    owner_list=state["owner_list"], position=i)


def advance(db, movie):
    db.update_one(dict(STATE,owner_list=movie["owner_list"],position=movie["position"]),
                  {"$inc":{"position":1}})


async def upload(m):
    header,_,body = (m.caption or m.text or "").partition("\n")
    parts = header.split()
    if len(parts)!=3:
        raise ValueError("Use /storelist ml 2026 as a TXT reply, a TXT caption, or followed by one name per line.")
    _,lang,year = parts
    source = m
    if not m.document and not body.strip():
        source = getattr(m, "reply_to_message", None)
        if not getattr(source, "document", None):
            raise ValueError("Reply to a TXT file with /storelist ml 2026 or paste names below the command.")
    if source.document:
        if not (source.document.file_name or "").lower().endswith(".txt") or not 0 < (source.document.file_size or 0) <= 1_000_000:
            raise ValueError("Use a UTF-8 .txt file up to 1 MB")
        data = await source.download(in_memory=True)
        if not data:
            raise ValueError("Cannot read file")
        try:
            body = data.getvalue().decode("utf-8-sig")
        except UnicodeDecodeError:
            raise ValueError("Save the TXT file as UTF-8 and try again.") from None
    import asyncio
    return await asyncio.to_thread(parse,body,lang.lower(),year),lang.lower(),year
