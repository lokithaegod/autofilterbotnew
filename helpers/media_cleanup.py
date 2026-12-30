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
active_channel = set()
active_media_jobs = Counter()
active_manual_muxes = {}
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


async def run_manual_mux(user_id, operation):
    task = asyncio.create_task(operation)
    active_manual_muxes[task] = user_id
    try:
        result, = await asyncio.gather(task, return_exceptions=True)
        if isinstance(result, Exception):
            raise result
        return result
    finally:
        active_manual_muxes.pop(task, None)


async def cancel_manual_muxes(user_id):
    tasks = tuple(task for task, uid in active_manual_muxes.items() if uid == user_id and not task.done())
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
    channel = folder / "channel-mux"
    if channel.is_dir() and not channel.is_symlink():
        for entry in channel.iterdir():
            if not re.fullmatch(r"-?\d+_\d+", entry.name) or entry.is_symlink() or not entry.is_dir():
                continue
            try:
                if entry.name in active_channel or entry.stat().st_mtime > cutoff:
                    continue
                if any(p.lstat().st_mtime > cutoff for p in entry.rglob("*")):
                    continue
                if channel_protected(entry.name) or entry.name in active_channel:
                    deferred = True
                    continue
                shutil.rmtree(entry)
                removed += 1
            except OSError:
                deferred = True
    return removed, deferred


def channel_protected(name):
    from helpers.database import Database
    chat, post = map(int, name.split("_"))
    try:
        return Database.mergebot.channel_mux_posts.find_one(
            {"chat_id":chat, "range_video_message_id":post,
             "state":{"$in":["processing","pending","sending","failed","held"]}}, {"_id":1})
    except Exception:
        return True


async def daily_media_cleanup():
    while True:
        try:
            removed, deferred = await asyncio.to_thread(remove_expired_media)
            if removed:
                logger.info("Removed %s expired media paths from temporary storage.", removed)
        except OSError:
            logger.warning("Could not scan temporary media storage.", exc_info=True)
            deferred = True
        await asyncio.sleep(300 if deferred else MAX_AGE)
