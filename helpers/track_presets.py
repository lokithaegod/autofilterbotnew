"""Per-user presets in a dedicated MongoDB collection, separate from bot settings."""
import asyncio
import logging

from helpers.database import Database

logger = logging.getLogger(__name__)


async def presets(user_id, operation="read", slot="", value=None):
    if operation != "read" and slot not in ("1", "2", "3"):
        raise ValueError("Invalid preset slot.")
    def perform():
        collection = Database.mergebot.track_presets
        key = {"_id": int(user_id)}
        if operation == "save":
            collection.update_one(key, {"$set": {f"slots.{slot}": value}}, upsert=True)
        elif operation == "delete":
            collection.update_one(key, {"$unset": {f"slots.{slot}": ""}})
            collection.update_one({**key, "auto": slot}, {"$unset": {"auto": ""}})
        elif operation == "auto":
            collection.update_one(key, {"$set": {"auto": slot if value else ""}}, upsert=True)
        doc = collection.find_one(key)
        return doc if isinstance(doc, dict) else {}
    try:
        return await asyncio.to_thread(perform)
    except Exception as exc:
        logger.warning("Preset storage error (%s)", type(exc).__name__)
        raise ValueError("Preset storage unavailable. Retry or use manual settings.") from exc
