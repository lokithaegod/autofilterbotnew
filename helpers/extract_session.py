"""Private, revision-bound /extract subtitle menus and bounded previews."""
import asyncio
import logging
import secrets
import tempfile
from pathlib import Path

from pyrogram import enums, filters
from pyrogram.errors import RPCError
from pyrogram.types import InlineKeyboardButton, InlineKeyboardMarkup
from pyromod.exceptions import ListenerStopped, ListenerTimeout
from pyromod.types import ListenerTypes

from helpers.display_progress import stage_progress
from helpers.manual_preview import cached_video
from helpers.media_cleanup import run_manual_mux
from helpers.mux_integrity import probe_media, verified_download
from helpers.partial_video import PartialVideo, NeedsApproval
from helpers.subtitle_export import IMAGE, catalog, export, first_lines, rename
from helpers.subtitle_preview import CHUNK_SIZE
from helpers.telegram_flood import paced_send

logger = logging.getLogger(__name__)
sessions = {}
PAGE = 6


class Session:
    def __init__(self, client, message, movie):
        self.message = message
        self.uid = message.chat.id
        self.movie = movie
        self.media = movie.video or movie.document
        self.name = self.media.file_name or "Video"
        self.local = cached_video(self.uid, movie)
        folder = Path("downloads") / str(self.uid)
        folder.mkdir(parents=True, exist_ok=True)
        self.temp = tempfile.TemporaryDirectory(prefix="extract-", dir=folder)
        self.target = Path(self.temp.name) / "source.video"
        self.partial = PartialVideo(client, movie, self.target, lambda: sessions.get(self.uid) is self)
        self.tracks = []
        self.selected = None
        self.page = 0
        self.original = False
        self.pending = None
        self.actions = set()
        self.token = ""
        self.busy = False
        self.timer = None
        self.expires = 0

    def close(self):
        if self.timer:
            self.timer.cancel()
        if sessions.get(self.uid) is self:
            sessions.pop(self.uid)
        self.temp.cleanup()

    async def show(self, note=""):
        self.token = secrets.token_hex(5)
        self.actions.clear()
        rows = []

        def row(*buttons):
            rows.append([InlineKeyboardButton(label, callback_data=f"sx:{self.token}:{key}")
                         for label, key in buttons])
            self.actions.update(key for _, key in buttons)

        lines = ["💬 Subtitle Extractor", self.name[:160]]
        if note:
            lines.extend(["", note])
        if self.pending:
            lines.append(f"Download and verify the full video ({self.media.file_size/1e6:.1f} MB) "
                         f"to {self.pending}? Approval expires in 10 minutes.")
            row(("Download full video", "approve"))
            if self.tracks:
                row(("‹ Back", "back"))
            else:
                row(("Retry partial scan", "retry"))
        elif self.tracks:
            lines.append("Output · " + ("Original codec" if self.original else "SRT"))
            row(("Switch to SRT" if self.original else "Original format", "format"))
            if self.selected:
                t = self.selected
                lines.extend([t.label, t.filename(self.original)])
                if t.codec in IMAGE:
                    lines.append("Image subtitles need OCR for SRT. Use Original format.")
                else:
                    row(("Preview first 5 lines", "preview"))
                if self.original or t.codec not in IMAGE:
                    row(("Extract this track", "one"))
                row(("Rename", "rename"), ("‹ Tracks", "list"))
            else:
                lines.append(f"{len(self.tracks)} tracks · select one or extract all.")
                for t in self.tracks[self.page*PAGE:(self.page+1)*PAGE]:
                    row((t.label, f"pick{t.index}"))
                nav = []
                if self.page:
                    nav.append(("‹ Previous", "prev"))
                if (self.page+1)*PAGE < len(self.tracks):
                    nav.append(("Next ›", "next"))
                if nav:
                    row(*nav)
                images = sum(t.codec in IMAGE for t in self.tracks)
                if images and not self.original:
                    lines.append(f"{images} image track(s) require OCR and will be skipped in SRT mode.")
                if self.original or images < len(self.tracks):
                    row(("Extract all originals" if self.original else "Extract all as SRT", "all"))
        row(("Close" if self.local else "Cancel", "cancel"))
        await self.message.edit("\n".join(lines), parse_mode=enums.ParseMode.DISABLED,
                                reply_markup=InlineKeyboardMarkup(rows))

    async def scan(self):
        if self.local:
            streams = (await probe_media(self.local))["streams"]
        else:
            try:
                streams = (await self.partial.inspect())["source_streams"]
            except NeedsApproval:
                self.pending = "scan tracks"
                return "Partial scan unavailable."
        self.tracks = catalog(streams, self.name)
        if not self.tracks and not self.local:
            self.pending = "check for subtitles"
            return "No subtitle tracks detected in the partial scan."
        if not self.tracks:
            await self.message.edit("No embedded subtitles found.")
            self.close()
        return ""

    async def preview(self):
        with tempfile.TemporaryDirectory(dir=self.temp.name) as folder:
            source = self.local
            if not source:
                source = Path(folder) / "prefix.video"
                with source.open("wb") as out:
                    # Include cached MP4 metadata even when moov follows the media.
                    chunks = set(range(min(8, self.partial.limit)))
                    chunks.update(getattr(self.partial, "header_chunks", ()))
                    for i in sorted(chunks):
                        try:
                            out.seek(i * CHUNK_SIZE)
                            out.write(await self.partial.chunk(i))
                        except NeedsApproval:
                            continue
            try:
                path = await export(source, folder, self.selected, preview=True)
                return "First subtitle lines\n" + first_lines(path)
            except (ValueError, TimeoutError):
                if self.local:
                    return "No readable text preview. Try Original format."
                self.pending = "preview this track"
                return "The partial video has no readable cues."

    async def deliver(self, client, all_tracks):
        tracks = self.tracks if all_tracks else [self.selected]
        failed, skipped, sent = [], [], 0
        for t in tracks:
            if not self.original and t.codec in IMAGE:
                skipped.append(str(t.index))
                continue
            try:
                with tempfile.TemporaryDirectory(dir=self.temp.name) as folder:
                    path = await export(self.local, folder, t, original=self.original)
                    result = await paced_send(self.uid, client.send_document, self.uid, str(path),
                                              caption=t.label, media=True, parse_mode=enums.ParseMode.DISABLED)
                    if not result:
                        raise ValueError("Upload interrupted.")
                    sent += 1
            except (RPCError, ValueError, TimeoutError, OSError) as exc:
                logger.warning("Subtitle export failed for stream %s (%s)", t.index, type(exc).__name__)
                failed.append(str(t.index))
        summary = f"Sent {sent} of {len(tracks)}."
        if skipped:
            summary += " Needs OCR · " + ", ".join(skipped)[:180]
        if failed:
            summary += " Failed · " + ", ".join(failed)[:180] + ". Retry or change format."
        return summary

    async def act(self, client, action):
        if action == "cancel":
            self.close()
            await self.message.edit("Subtitle extractor closed.")
            return
        if action == "approve":
            operation, self.pending = self.pending, None
            latest = await client.get_messages(self.uid, self.movie.id)
            media = latest and (latest.video or latest.document)
            if not media or (media.file_unique_id, media.file_size) != (self.media.file_unique_id, self.media.file_size):
                self.close()
                await self.message.edit("Video changed. Reply with /extract again.")
                return
            await self.message.edit("Downloading the approved video…")
            self.partial.movie = latest
            progress = stage_progress(self.message, "Downloading…", unit="bytes", transfer_details=True)
            path = await run_manual_mux(self.uid, verified_download(self.partial, latest, file_name=self.target,
                                                           verify_video=True, progress=progress))
            if isinstance(path, asyncio.CancelledError):
                self.close()
                await self.message.edit("Download cancelled.")
                return
            self.local = path
            previous = [(t.index, t.codec, t.language) for t in self.tracks]
            old = self.tracks
            note = await self.scan()
            if not self.tracks or not previous:
                return note
            if previous != [(t.index, t.codec, t.language) for t in self.tracks]:
                self.selected, self.page = None, 0
                return "Track list changed. Review again."
            self.tracks = old
            action = {"preview this track": "preview", "extract this track": "one",
                      "extract all tracks": "all"}[operation]
        if action in ("scan", "retry"):
            self.pending = None
            return await self.scan()
        if action == "back":
            self.pending = None
        elif action.startswith("pick"):
            self.selected = next(t for t in self.tracks if t.index == int(action[4:]))
        elif action == "list":
            self.selected = None
        elif action in ("prev", "next"):
            self.page += 1 if action == "next" else -1
        elif action == "format":
            self.original = not self.original
        elif action == "rename":
            await self.message.edit("Send a filename within 2 minutes. The extension is automatic. /back to cancel.")
            reply = await client.listen(chat_id=self.uid, user_id=self.uid, filters=filters.text,
                                        listener_type=ListenerTypes.MESSAGE, timeout=120)
            if reply.text.strip() != "/back":
                rename(self.tracks, self.selected, reply.text)
        elif action == "preview":
            return await self.preview()
        elif action in ("one", "all"):
            if not self.local:
                self.pending = "extract all tracks" if action == "all" else "extract this track"
                return "A complete export needs the entire video."
            await self.message.edit("Extracting and sending subtitles…")
            return await self.deliver(client, action == "all")
        return ""


async def subtitle_callback(client, cb, mid=None):
    uid = cb.from_user.id
    session = sessions.get(uid)
    if cb.message.chat.id != uid or (session and session.busy):
        await cb.answer("Use your private chat and wait for the current operation.", show_alert=True)
        return
    if mid is None:
        _, _, data = cb.data.partition(":")
        token, _, action = data.partition(":")
        if session and asyncio.get_running_loop().time() >= session.expires:
            session.close()
            session = None
        if (not session or cb.message.id != session.message.id or token != session.token
                or action not in session.actions):
            await cb.answer("Expired. Use the latest menu or /extract again.", show_alert=True)
            return
    else:
        action = "scan"
        previous = session
        try:
            movie = await client.get_messages(uid, mid)
            session = Session(client, cb.message, movie)
        except (AttributeError, ValueError, OSError, RPCError):
            await cb.answer("Video unavailable. Send it again.", show_alert=True)
            return
        if previous and sessions.get(uid) is previous and not previous.busy:
            previous.close()
        if uid in sessions:
            session.close()
            await cb.answer("Use the latest menu.", show_alert=True)
            return
        sessions[uid] = session
    session.busy = True
    if session.timer:
        session.timer.cancel()
    try:
        await cb.answer()
        try:
            note = await session.act(client, action)
        except (ListenerStopped, ListenerTimeout, TimeoutError):
            note = "Timed out. Please try again."
        except (ValueError, OSError, RPCError) as exc:
            logger.warning("Subtitle operation failed (%s)", type(exc).__name__)
            note = "Operation failed. Retry or reopen /extract."
            if not session.local and not session.tracks:
                session.pending = "scan tracks"
        if sessions.get(uid) is session:
            await session.show(note)
    finally:
        session.busy = False
        if sessions.get(uid) is session:
            loop = asyncio.get_running_loop()
            session.expires = loop.time() + 600
            session.timer = loop.call_at(session.expires, session.close)
