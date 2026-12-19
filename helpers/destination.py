"""Duplicate checks shared by channel ranges and direct-to-channel batches."""
import asyncio
from collections import defaultdict
from weakref import WeakValueDictionary

from pyrogram.errors import FloodWait
from helpers.direct_mux import DESTINATION_CHANNEL_ID, media_key
from helpers.mux_integrity import MuxIntegrityError

TOLERANCE = 10_000_000
_locks = WeakValueDictionary()


class Duplicate(Exception):
    pass


def identity(name):
    key = media_key(name, allow_yearless=True)
    if not key:
        raise MuxIntegrityError("Cannot identify the video for duplicate checking.")
    return key.rsplit(":", 1)


def destination_lock(name):
    # Keep concurrent jobs for the same title ordered through upload confirmation.
    title, _ = identity(name)
    return _locks.setdefault(title, asyncio.Lock())


def matches(name, size, other, other_size):
    if not size or not other_size or abs(size - other_size) > TOLERANCE:
        return False
    title, scope = identity(name)
    other_key = media_key(other, allow_yearless=True)
    if not other_key:
        return False
    other_title, other_scope = other_key.rsplit(":", 1)
    if title != other_title:
        return False
    if scope != other_scope and ("?" not in (scope, other_scope) or
                                 scope.startswith("s") or other_scope.startswith("s")):
        return False
    return True


class History:
    def __init__(self):
        self.lock = asyncio.Lock()
        self.latest = 0
        self.files = defaultdict(dict)
        self.resolved = False

    def remember(self, message):
        media = message.video or message.document
        if not media:
            return
        name = media.file_name or (message.caption or "").split("\n")[0]
        if not message.video and not (str(media.mime_type).startswith("video/") or
                                      name.lower().endswith((".mkv", ".mp4", ".avi", ".mov", ".webm", ".m4v"))):
            return
        key = media_key(name, allow_yearless=True)
        if key:
            self.files[key.rsplit(":", 1)[0]][message.id] = (name, media.file_size)

    async def refresh(self, reader):
        if not self.resolved:
            # A fresh string session may lack the private channel's access hash.
            async for dialog in reader.get_dialogs():
                if dialog.chat.id == DESTINATION_CHANNEL_ID:
                    self.resolved = True
                    break
            if not self.resolved:
                raise MuxIntegrityError("User session cannot see the destination channel.")
        newest = self.latest
        async for message in reader.get_chat_history(DESTINATION_CHANNEL_ID):
            if message.id <= self.latest:
                break
            self.remember(message)
            newest = max(newest, message.id)
        self.latest = newest

    async def check(self, client, name, size):
        reader = getattr(client, "history_reader", None)
        if not reader or not size:
            raise MuxIntegrityError("Duplicate check requires channel history access and video size.")
        title, _ = identity(name)
        async with self.lock:
            try:
                await self.refresh(reader)
                entries = self.files.get(title, {})
                for post_id, (other, length) in list(entries.items()):
                    if not matches(name, size, other, length):
                        continue
                    # Confirm cached hits in case a moderator deleted or edited a post.
                    post = await reader.get_messages(DESTINATION_CHANNEL_ID, post_id)
                    entries.pop(post_id)
                    if not post.empty:
                        self.remember(post)
                        if post_id in entries and matches(name, size, *entries[post_id]):
                            raise Duplicate(post_id)
            except (Duplicate, FloodWait, MuxIntegrityError):
                raise
            except Exception as exc:
                raise MuxIntegrityError("Could not verify destination history. Upload blocked.") from exc


history = History()
