import asyncio
import logging
import time

from pymongo.errors import PyMongoError
from pyrogram.errors import FloodWait

from helpers.database import Database


logger = logging.getLogger(__name__)
deadlines = {}


async def cooldown_remaining(key):
    if key not in deadlines:
        try:
            record = await asyncio.to_thread(
                Database.mergebot.telegram_cooldowns.find_one, {"_id": key}, {"until": 1},
            )
        except PyMongoError:
            logger.warning("Could not read Telegram cooldown for %s.", key, exc_info=True)
            record = None
        deadlines[key] = max(deadlines.get(key, 0), (record or {}).get("until", 0))
    return max(0, deadlines[key] - time.time())


async def remember_flood_wait(key, error):
    until = time.time() + max(1, error.value) + 1
    deadlines[key] = max(until, deadlines.get(key, 0))
    logger.warning("Telegram requested a wait of %s seconds for %s.", error.value, key)
    try:
        await asyncio.to_thread(
            Database.mergebot.telegram_cooldowns.update_one,
            {"_id": key}, {"$max": {"until": until}}, upsert=True,
        )
    except PyMongoError:
        logger.warning("Could not save Telegram cooldown for %s.", key, exc_info=True)


async def retry_flood_wait(key, operation, *args, **kwargs):
    while True:
        delay = await cooldown_remaining(key)
        if delay:
            await asyncio.sleep(delay)
            continue
        try:
            return await operation(*args, **kwargs)
        except FloodWait as error:
            await remember_flood_wait(key, error)
