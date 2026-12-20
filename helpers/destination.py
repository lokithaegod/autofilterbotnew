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

    async def find_duplicates(self, client, videos):
        """Refresh once per batch and verify likely hits against current Telegram posts."""
        if not videos:
            return {}
        reader = getattr(client, "history_reader", None)
        if not reader:
            raise MuxIntegrityError("Destination history access is required.")
        async with self.lock:
            try:
                await self.refresh(reader)
                hits = {}
                for key, (name, size) in videos.items():
                    if not size:
                        raise MuxIntegrityError("Video size is required for duplicate checking.")
                    title, _ = identity(name)
                    for post_id, (other, length) in self.files.get(title, {}).items():
                        if matches(name, size, other, length):
                            hits[post_id] = title
                ids = list(hits)
                for start in range(0, len(ids), 100):
                    batch = ids[start:start + 100]
                    posts = await reader.get_messages(DESTINATION_CHANNEL_ID, batch)
                    if len(posts) != len(batch):
                        raise MuxIntegrityError("Incomplete destination lookup.")
                    for post_id, post in zip(batch, posts):
                        if not post.empty and post.id != post_id:
                            raise MuxIntegrityError("Unexpected destination post.")
                        self.files[hits[post_id]].pop(post_id, None)
                        if not post.empty:
                            self.remember(post)
                duplicates = {}
                for key, (name, size) in videos.items():
                    title, _ = identity(name)
                    for post_id, (other, length) in self.files.get(title, {}).items():
                        if matches(name, size, other, length):
                            duplicates[key] = post_id
                            break
                return duplicates
            except (FloodWait, MuxIntegrityError):
                raise
            except Exception as exc:
                raise MuxIntegrityError("Could not verify destination history.") from exc

    async def check(self, client, name, size):
        duplicates = await self.find_duplicates(client, {0: (name, size)})
        if 0 in duplicates:
            raise Duplicate(duplicates[0])


history = History()
