import asyncio
from collections import Counter
from functools import wraps
import logging
from pathlib import Path
import re
import shutil
import time

MAX_AGE = 24 * 60 * 60
logger = logging.getLogger(__name__)
active_media_jobs = Counter()
active_manual_muxes = set()
DOWNLOADS = Path("downloads")


def media_job(handler):
    @wraps(handler)
    async def protected(client, event, *args, **kwargs):
        user_id = event.from_user.id
        active_media_jobs[user_id] += 1
        try:
            return await handler(client, event, *args, **kwargs)
        finally:
            active_media_jobs[user_id] -= 1
            if not active_media_jobs[user_id]:
                del active_media_jobs[user_id]
    return protected


async def run_manual_mux(operation):
    task = asyncio.create_task(operation)
    active_manual_muxes.add(task)
    try:
        result, = await asyncio.gather(task, return_exceptions=True)
        if isinstance(result, Exception):
            raise result
        return result
    finally:
        active_manual_muxes.discard(task)


async def cancel_manual_muxes():
    tasks = tuple(task for task in active_manual_muxes if not task.done())
    for task in tasks:
        task.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)
    return len(tasks)


def remove_expired_media(folder=DOWNLOADS, now=None):
    cutoff = (time.time() if now is None else now) - MAX_AGE
    if not folder.is_dir() or folder.is_symlink():
        return 0, False
    removed = 0
    deferred = False
    for entry in folder.iterdir():
        match = re.fullmatch(r"([0-9]+)(?:_thumb\.jpg)?", entry.name)
        if not match or entry.is_symlink():
            continue
        if int(match[1]) in active_media_jobs:
            deferred = True
            continue
        try:
            if entry.stat().st_mtime > cutoff:
                continue
            if entry.is_dir():
                if any(
                    child.lstat().st_mtime > cutoff
                    for child in entry.rglob("*")
                ):
                    continue
                shutil.rmtree(entry)
            elif entry.is_file():
                entry.unlink()
            else:
                continue
            removed += 1
        except OSError:
            logger.warning("Could not clean an expired media path.", exc_info=True)
            deferred = True
    return removed, deferred


async def daily_media_cleanup():
    while True:
        try:
            removed, deferred = remove_expired_media()
            if removed:
                logger.info("Removed %s expired media paths from Render storage.", removed)
        except OSError:
            logger.warning("Could not scan temporary media storage.", exc_info=True)
            deferred = True
        await asyncio.sleep(300 if deferred else MAX_AGE)
