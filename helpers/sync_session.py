"""Opt-in private subtitle checks, separate from all mux and batch queues."""
import asyncio
import logging
import secrets
import tempfile
from pathlib import Path

from pyrogram import enums
from pyrogram.errors import RPCError
from pyrogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from helpers.display_progress import stage_progress
from helpers.manual_preview import cached_video, fallback_path
from helpers.release_check import ReleaseProgress, check_release
from helpers.media_cleanup import run_manual_mux
from helpers.mux_integrity import probe_media, verified_download
from helpers.output_name import output_name
from helpers.partial_video import PartialVideo
from helpers.reference_flow import ReferenceFlow, worker, align, export
from helpers.highlights import highlights
from helpers.repair import repair, confidence
from helpers.subtitle_preview import parse_preview_time
from helpers.subtitle_preview import PreviewStreamError, media_command, srt_cues, subtitle_preview, timestamp
from helpers.sync_check import Candidate, RATES, SECONDS, Video, fps_label, sample_starts
from helpers.telegram_flood import paced_send

logger = logging.getLogger(__name__)
sessions = {}
VIDEO = {".mkv", ".mp4", ".avi", ".mov", ".m4v", ".webm", ".ts"}
SUBS = {".srt", ".ass", ".ssa", ".vtt"}
HELP = ("Use /subtitle sync to time Malayalam to English. Use /subtitle check, send one subtitle with up to 10 videos or one video with up to 10 subtitles, then tap Compare. "
        "Use /subtitle stop to exit. Reply to a video with /fps for FPS alone.")


def video_media(message):
    if not message:
        return None
    if message.video:
        return message.video
    doc = message.document
    if doc and Path(doc.file_name or "").suffix.lower() in VIDEO:
        return doc


async def read_sub(client, message, folder):
    doc = message.document
    path = folder / ("sub-" + str(message.id) + Path(doc.file_name).suffix.lower())
    await verified_download(client, message, file_name=path)
    if path.suffix == ".srt" and path.stat().st_size <= 4_194_304:
        cues, repairs = repair(path.read_bytes(), limit=30000)
        return Candidate(doc.file_name, cues, repairs=repairs)
    data = await media_command("ffmpeg", "-nostdin", "-v", "error", "-protocol_whitelist", "file",
                               "-f", {".srt": "srt", ".vtt": "webvtt"}.get(path.suffix, "ass"),
                               "-i", str(path), "-map", "0:s:0", "-f", "srt", "-", timeout=25)
    cues = [(a, b, text) for a, b, text in srt_cues(data.decode("utf-8-sig")) if b > a]
    if not cues or len(cues) > 30000:
        raise ValueError("No readable cues.")
    return Candidate(doc.file_name, cues)


class Check(ReferenceFlow):
    def __init__(self, uid, control, movie=None):
        self.uid, self.control, self.movie = uid, control, movie
        self.more_movies = []
        self.ranking = []
        self.only_fps = movie is not None
        self.screen = "scan" if self.only_fps else "collect"
        self.files, self.candidates = [], []
        self.info = self.video = self.partial = self.local = self.selected = None
        self.pending = self.timer = None
        self.busy = False
        self.token, self.actions = "", set()
        self.expires = 0
        self.lock = asyncio.Lock()
        base = Path("downloads") / str(uid)
        base.mkdir(parents=True, exist_ok=True)
        self.work = tempfile.TemporaryDirectory(prefix="sync-", dir=base)
        self.folder = Path(self.work.name)

    def current(self):
        return sessions.get(self.uid) is self

    def close(self):
        if self.timer:
            self.timer.cancel()
        if self.current():
            sessions.pop(self.uid)
        self.work.cleanup()

    def arm(self):
        if self.timer:
            self.timer.cancel()
        loop = asyncio.get_running_loop()
        self.expires = loop.time() + 600
        self.timer = loop.call_at(self.expires, self.close)

    async def show(self, note=""):
        lines, rows, actions = ["🎯 Subtitle sync check"], [], set()
        token = secrets.token_hex(5)

        def row(*items):
            rows.append([InlineKeyboardButton(label, callback_data=f"sc:{token}:{key}") for label, key in items])
            actions.update(key for _, key in items)

        if self.reference_mode:
            lines = ["🎯 English → Malayalam sync"]
        if self.video:
            lines.append(self.video.summary())
        if note:
            lines.append(note[:400])
        if self.pending:
            media = video_media(self.movie)
            reason = "" if self.reference_mode else "Partial read incomplete. "
            lines.append(f"{reason}Download the full {media.file_size/1e6:.1f} MB video "
                         "and continue? Approval expires in 10 minutes.")
            if self.pending[0] == "measure" or self.pending[0].startswith(("eng", "mux", "combined", "burn", "original", "at", "boundary", "prevscene", "nextscene")):
                row(("Download full video", "approve"))
            else:
                row(("Download full video", "approve"), ("Retry partial", "retry"))
            if self.selected or self.reference_mode:
                row(("‹ Back", "back"))
        elif self.reference_mode:
            self.reference_menu(lines, row)
        elif self.screen == "collect":
            lines.append("Send 1 subtitle + up to 10 videos, or 1 video + up to 10 subtitles. Any order.")
            movies = [self.movie, *self.more_movies] if self.movie else []
            for i, movie in enumerate(movies, 1):
                media = video_media(movie)
                lines.append(f"Video {i} · {(media.file_name or 'received')[:100]}")
            lines += [f"Sub {i} · {m.document.file_name[:90]}" for i, m in enumerate(self.files, 1)]
            if self.more_movies:
                if self.files:
                    size = sum(video_media(m).file_size or 0 for m in movies)
                    lines.append(f"Checks full videos one at a time (up to {size/1e9:.2f} GB). No mux or changes.")
                    row(("Download & compare videos", "releases"))
            else:
                if self.movie and self.files:
                    row(("Compare subtitles", "scan"))
                if len(self.files) <= 2 and all(m.document.file_name.lower().endswith(".srt") for m in self.files):
                    row(("English → Malayalam sync", "reference"))
            lines.append("Only this session collects files. It expires after 10 minutes of inactivity.")
        elif self.screen == "ranked":
            lines.append(f"██████████ {len(self.ranking)}/{len(self.ranking)} processed")
            lines.append("Original timing vs English cues · estimates only. SRT has no reliable FPS. Pick a video to review.")
            for rank, score, i, detail in self.ranking:
                media = video_media(([self.movie] + self.more_movies)[i])
                name = (media.file_name or "Video").replace("\n", " ")
                lines.append(f"#{i+1} {name[:84]} · {(media.file_size or 0)/1e6:.0f} MB\n{detail[:190]}")
                if rank < 4:
                    row((f"Review #{i+1} · {name[:32]}", f"release{i}"))
            row(("Back to files", "files"))
        elif self.screen == "scan":
            row(("Retry scan", "scan"))
        elif self.screen == "results":
            lines.append("🟢 Filename and timeline compatible · 🟡 Check · 🔴 Conflict\nDialogue offset unverified. Use English sync or preview.")
            for n, sub in enumerate(self.candidates, 1):
                flag, evidence = sub.evidence(self.video)
                lines.append(f"{flag} {n}. {sub.name[:84]}\n{evidence[:125]}")
                row((f"{flag} {n} · {sub.name[:40]}", f"pick{n}"))
        elif self.screen == "rates":
            lines.append("Choose the FPS the subtitle was timed for. SRT has no reliable FPS field. "
                         "Only convert when you know the source rate.")
            keys = list(RATES)
            for i in range(0, len(keys), 2):
                row(*[(key, "rate" + key) for key in keys[i:i+2]])
            row(("‹ Back", "back"))
        else:
            sub = self.selected
            cues = sub.adjusted(self.video)
            flag, evidence = sub.evidence(self.video)
            lines.extend([sub.name[:150], f"{flag} {evidence}",
                          f"{len(cues)} cues · {timestamp(cues[0][0])} – {timestamp(max(b for _, b, _ in cues))}",
                          (f"{fps_label(sub.source)} → {fps_label(self.video.fps)} fps" if sub.source else "Original speed")
                          + f" · delay {sub.delay:+d} ms"])
            if self.video.fps:
                row(("Convert FPS", "rates"), ("Reset timing", "reset"))
            else:
                row(("Reset timing", "reset"))
            row(("−500 ms", "minus"), ("−100", "earlier"), ("+100", "later"), ("+500 ms", "plus"))
            row(("3-point preview", "p3"), ("6-point preview", "p6"))
            if sub.repairs:
                lines.append("Repaired working copy · "+sub.repairs)
            if len(cues) <= 6000 and self.embedded():
                row(("Measure English timing", "measure"))
            lines.append("Filename and duration cannot verify dialogue timing.")
            self.scene_buttons(lines, row)
            row(("Send adjusted SRT", "send"), ("‹ Results", "results"))
            lines.append("Positive delay shows subtitles later. The original file stays unchanged.")
        row(("Close", "close"))
        text = "\n\n".join(lines)
        markup = InlineKeyboardMarkup(rows)
        try:
            await self.control.edit(text, reply_markup=markup, parse_mode=enums.ParseMode.DISABLED)
        except (RPCError, OSError) as exc:
            # A progress edit may already have removed the previous keyboard.
            if not self.current():
                return
            logger.warning("Replacing subtitle menu after %s", type(exc).__name__)
            self.control = await self.control.reply_text(
                text, quote=False, reply_markup=markup, parse_mode=enums.ParseMode.DISABLED)
        self.token, self.actions = token, actions

    async def inspect(self, client):
        media = video_media(self.movie)
        self.local = self.local or cached_video(self.uid, self.movie)
        if not self.partial:
            target = fallback_path(self.uid, self.movie) if self.apply_to_editor else self.folder / "source.video"
            self.partial = PartialVideo(client, self.movie, target, self.current)
        self.info = await probe_media(self.local) if self.local else await self.partial.inspect()
        self.video = Video.read(media.file_name or "Video", self.info)
        if not self.video.fps and not self.local and not self.reference_mode:
            raise PreviewStreamError("Partial FPS unavailable.")

    async def download(self, client):
        fresh = await client.get_messages(self.uid, self.movie.id)
        media, old = video_media(fresh), video_media(self.movie)
        if not media or (media.file_unique_id, media.file_size) != (old.file_unique_id, old.file_size):
            self.close()
            await self.control.edit("Video changed. Start a new check.")
            return
        self.partial.movie = fresh
        await self.control.edit("Downloading and verifying the approved video…")
        target = fallback_path(self.uid, fresh) if self.apply_to_editor else self.folder / "source.video"
        path = await run_manual_mux(self.uid, verified_download(
            self.partial, fresh, file_name=target, verify_video=True,
            progress=stage_progress(self.control, "Downloading…", unit="bytes", transfer_details=True)))
        if isinstance(path, asyncio.CancelledError):
            self.close()
            await self.control.edit("Download cancelled.")
            return
        self.local = path
        await self.inspect(client)

    async def samples(self, client, count, done):
        cues = self.selected.adjusted(self.video)
        starts = sample_starts(cues, self.video.duration, count)
        if not starts:
            return "No cues overlap this video. Check the timing."
        await self.control.edit(f"Preparing {len(starts)} sync samples…")
        for i, start in enumerate(starts):
            if i < done:
                continue
            try:
                async with subtitle_preview(client, self.movie, [], position=start, local=self.local,
                                            partial=None if self.local else self.partial, info=self.info,
                                            sync_cues=cues, seconds=SECONDS) as (path, stamp, _):
                    caption = f"{i+1}/{len(starts)} · {stamp} · {self.selected.name[:100]}\nOpen the MKV with subtitles enabled."
                    try:
                        sent = await paced_send(self.uid, client.send_document, self.uid, str(path), media=True,
                                                caption=caption, parse_mode=enums.ParseMode.DISABLED)
                    except (RPCError, OSError) as exc:
                        logger.warning("Sync preview upload %s failed (%s)", i+1, type(exc).__name__)
                        sent = None
                    if not sent:
                        return (f"Preview {i+1}/{len(starts)} upload could not be confirmed. "
                                "Check the chat before retrying the preview.")
            except (PreviewStreamError, TimeoutError):
                if self.local:
                    raise
                self.pending = (f"p{count}", i)
                return f"Sent {i} of {len(starts)} previews."
        return f"Sent {len(starts)} of {count} requested points. Empty or repeated sections are skipped."

    def scene_buttons(self, lines, row):
        row(("Combined 3 × 10s", "combined"), ("Burn preview only", "burn"))
        row(("Original preview", "original"), ("Earlier 10s", "prevscene"), ("Later 10s", "nextscene"))
        if self.reference_mode and len(self.result.sections) > 1:
            row(("Next timing change", "boundary"))
        lines.append("For a specific scene use /subtitle at 00:12:34. Combined scenes need the full video.")

    async def scene(self, client, action):
        if not self.local:
            self.pending = (action, 0)
            return "Scene comparison needs a local video."
        cues = self.selected.adjusted(self.video)
        points = sample_starts(cues, self.video.duration, 3)
        if not points:
            return "No visible subtitle cues."
        point = getattr(self, "cursor", points[0])
        if action == "boundary":
            sections = self.result.sections[1:]
            i = getattr(self, "boundary_index", 0) % len(sections)
            point = cues[sections[i][0]][0]-5000
            self.boundary_index = i+1
        elif action == "original":
            cues = self.malayalam if self.reference_mode else self.selected.cues
        elif action == "at":
            point = self.custom
        elif action in ("prevscene", "nextscene"):
            point += 10000 if action == "nextscene" else -10000
        combined = action in ("combined", "burn")
        self.cursor = max(0, min(point, self.video.duration-10000)) if self.video.duration else max(0, point)
        starts = points if combined else [self.cursor]
        caption = ("Original" if action == "original" else "Adjusted") + " · " + ", ".join(map(timestamp, starts))
        async with highlights(self.local, cues, self.video.duration, starts=starts, burn=action=="burn") as path:
            sent = await paced_send(self.uid, client.send_document, self.uid, str(path), media=True, caption=caption)
        return caption if sent else "Preview delivery unconfirmed."

    async def act(self, client, action):
        done = 0
        if action == "files":
            self.screen = "collect"
            return
        if action == "releases":
            sub = await read_sub(client, self.files[0], self.folder)
            self.ranking = []
            movies = [self.movie, *self.more_movies]
            for i, movie in enumerate(movies):
                if not self.current():
                    return
                media = video_media(movie)
                progress = ReleaseProgress(self.control, media, i, len(movies))
                try:
                    rank, score, detail = await check_release(
                        client, movie, media, sub, self.folder, cached_video(self.uid, movie), progress)
                except Exception as exc:
                    logger.warning("Release check failed (%s)", type(exc).__name__)
                    rank, score, detail = 4, 0, "⚪ Could not verify this video"
                self.ranking.append((rank, score, i, detail))
            self.ranking.sort()
            self.screen = "ranked"
            return
        if action.startswith("release"):
            self.movie = [self.movie, *self.more_movies][int(action[7:])]
            self.more_movies.clear()
            action = "scan"
        if action == "reference":
            self.reference_mode = True
            return
        if action == "close":
            self.close()
            await self.control.edit("Subtitle check closed.")
            return
        if action == "back":
            self.pending = None
            if not self.reference_mode:
                self.screen = "track"
        if action in ("retry", "approve"):
            approved = action == "approve"
            action, done = self.pending
            if approved:
                if not self.local:
                    await self.download(client)
                if not self.current():
                    return
            self.pending = None
        if action == "measure":
            if not self.local:
                self.pending = (action, 0)
                return "Reading English dialogue requires the full video."
            tracks = [t for t in self.embedded() if t.language != "Unknown"]
            if not tracks:
                return "No labelled English text track. Select the reference using /subtitle sync."
            track = tracks[0]
            path = await export(self.local, self.folder, track)
            english, _ = repair(path.read_bytes())
            cues = self.selected.adjusted(self.video)
            async with worker:
                result = await asyncio.to_thread(align, english, cues, "advanced")
            if len(result.links) < .7*max(len(english),len(cues)):
                return "Weak timing overlap. Check the episode and edition. Try /subtitle sync."
            offsets = [result.cues[i][0]-cues[i][0] for i in sorted(result.links)]
            from statistics import median
            return (f"Track #{track.index} · proposed shift {median(offsets)/1000:+.3f}s "
                    f"({min(offsets)/1000:+.2f} to {max(offsets)/1000:+.2f}s)\n"
                    +confidence(result, english)+"\nTiming only. Use /subtitle sync for dialogue review.")
        if action in ("combined", "burn", "original", "at", "boundary", "prevscene", "nextscene"):
            return await self.scene(client, action)
        if self.reference_mode:
            return await self.reference_action(client, action, done)
        if action == "scan":
            self.screen = "scan"
            await self.control.edit("Checking video metadata…")
            try:
                if not self.video or not self.video.fps:
                    await self.inspect(client)
            except (PreviewStreamError, TimeoutError):
                if self.local:
                    raise
                self.pending = ("scan", 0)
                return
            if self.only_fps:
                self.close()
                await self.control.edit(self.video.summary(), parse_mode=enums.ParseMode.DISABLED)
                return
            failed = []
            self.candidates = []
            for message in self.files:
                try:
                    self.candidates.append(await read_sub(client, message, self.folder))
                except (ValueError, OSError, TimeoutError, RPCError):
                    failed.append(message.document.file_name[:50])
            self.candidates.sort(key=lambda sub: sub.rank(self.video))
            self.screen = "results" if self.candidates else "collect"
            if not self.candidates:
                self.files.clear()
            if failed:
                return "Unreadable subtitles · " + ", ".join(failed)
        elif action.startswith("pick"):
            self.selected = self.candidates[int(action[4:])-1]
            self.screen = "track"
        elif action in ("results", "rates"):
            self.screen = action
        elif action in ("p3", "p6"):
            return await self.samples(client, int(action[-1]), done)
        elif action == "send":
            sub = self.selected
            name = output_name(Path(sub.name).stem + ".sync", "srt")
            target = self.folder / name
            sub.write(self.video, target)
            sent = await paced_send(self.uid, client.send_document, self.uid, str(target), media=True,
                                    caption="Sync check · UTF-8 SRT")
            if not sent:
                raise ValueError("SRT upload interrupted.")
            return "SRT sent. Close this check and use /addsubs to mux it."
        elif action in ("plus", "minus", "earlier", "later", "reset") or action.startswith("rate"):
            sub = self.selected
            before = sub.source, sub.delay
            if action == "reset":
                sub.source, sub.delay = None, 0
            elif action.startswith("rate"):
                sub.source = RATES[action[4:]]
            else:
                sub.delay += {"plus": 500, "minus": -500, "earlier": -100, "later": 100}[action]
            try:
                sub.adjusted(self.video)
            except ValueError:
                sub.source, sub.delay = before
                raise
            self.screen = "track"


async def run(session, client, action):
    session.busy = True
    if session.timer:
        session.timer.cancel()
    try:
        try:
            if action == "releases":
                session.scan_task = asyncio.create_task(session.act(client, action))
                try:
                    note = await session.scan_task
                except asyncio.CancelledError:
                    if session.current():
                        session.close()
                    if asyncio.current_task().cancelling():
                        raise
                    return
                finally:
                    session.scan_task = None
            else:
                note = await session.act(client, action)
        except (ValueError, OSError, TimeoutError, RPCError) as exc:
            logger.warning("Sync action %s failed (%s)", action, type(exc).__name__)
            note = "Could not complete this action. Check the file or timing and retry."
            if session.local:
                session.pending = None
        if session.current():
            await session.show(note)
    finally:
        session.busy = False
        if session.current():
            session.arm()


async def open_editor_sync(client, uid, message, movie, subtitle, apply):
    if uid in sessions:
        raise ValueError("Finish the current sync or use /subtitle stop first.")
    control = await message.reply_text("Opening subtitle sync…")
    if uid in sessions:
        await control.edit("Use your latest sync check.")
        return
    session = sessions[uid] = Check(uid, control)
    session.reference_mode = True
    session.movie = movie
    session.files = [subtitle]
    session.apply_to_editor = apply
    await run(session, client, "scanref")
    return session


async def sync_command(client, message):
    uid = message.from_user.id
    cmd = [arg.lower() for arg in message.command]
    previous = sessions.get(uid)
    if cmd[:2] == ["subtitle", "at"]:
        if not previous or not previous.movie or previous.busy or previous.pending or previous.screen not in ("summary", "track"):
            return await message.reply_text("Select a subtitle or sync result first.")
        try:
            point = parse_preview_time(cmd[2] if len(cmd) == 3 else "")
            if previous.video.duration and point >= previous.video.duration:
                raise ValueError("Timestamp is outside this video.")
        except ValueError as exc:
            return await message.reply_text(str(exc))
        async with previous.lock:
            if previous.current() and previous.selected:
                previous.custom = point
                await run(previous, client, "at")
        return
    if cmd not in (["subtitle", "sync"], ["subtitle", "check"], ["subtitle", "stop"], ["fps"]):
        await message.reply_text(HELP)
        return
    if cmd == ["subtitle", "stop"] and getattr(previous, "scan_task", None):
        previous.scan_task.cancel()
        await message.reply_text("Stopping video comparison…")
        return
    if previous and (previous.busy or previous.lock.locked()):
        await message.reply_text("A check is running. Wait for it to finish.")
        return
    if cmd == ["subtitle", "stop"]:
        if previous:
            previous.close()
        await message.reply_text("Subtitle check closed.")
        return
    movie = None
    if cmd == ["fps"]:
        movie = message.reply_to_message
        if not video_media(movie):
            await message.reply_text("Reply to a video with /fps.")
            return
        if previous:
            await message.reply_text("Close your current check with /subtitle stop first.")
            return
    if previous:
        previous.close()
    control = await message.reply_text("Opening subtitle check…")
    if uid in sessions:
        await control.edit("Use your latest check.")
        return
    session = sessions[uid] = Check(uid, control, movie)
    session.reference_mode = cmd == ["subtitle", "sync"]
    if movie:
        await run(session, client, "scan")
    else:
        session.arm()
        await session.show()


def stop_collecting(uid):
    session = sessions.get(uid)
    if session and session.screen == "collect" and not session.busy:
        session.close()


async def collect(message):
    uid = message.from_user.id
    session = sessions.get(uid)
    if not session or session.screen != "collect" or session.only_fps or message.outgoing:
        return False
    async with session.lock:
        if not session.current() or session.screen != "collect":
            return False
        if session.busy or session.pending:
            await message.reply_text("Finish the current check or go back before sending another file.")
            return True
        doc = message.document
        if video_media(message):
            if session.movie:
                if session.reference_mode or len(session.files) > 1 or len(session.more_movies) >= 9:
                    await message.reply_text("Compare up to 10 videos with one subtitle in /subtitle check.")
                    return True
                if any(m.id == message.id for m in [session.movie, *session.more_movies]):
                    return True
                session.more_movies.append(message)
            else:
                session.movie = message
        elif doc and Path(doc.file_name or "").suffix.lower() in SUBS:
            if session.more_movies and session.files:
                await message.reply_text("Multiple videos use one subtitle. Restart /subtitle check to replace it.")
                return True
            if session.reference_mode and (len(session.files) >= 2 or
                                           Path(doc.file_name).suffix.lower() != ".srt" or
                                           not doc.file_size or doc.file_size > 4_000_000):
                await message.reply_text("Send up to two SRTs of 4 MB each. Restart with /subtitle sync to replace files.")
                return True
            if not doc.file_size or doc.file_size > 4_000_000 or len(session.files) >= 10:
                await message.reply_text("Maximum 10 subtitle files, up to 4 MB each.")
                return True
            if all(m.id != message.id for m in session.files):
                if session.apply_to_editor:
                    session.files.insert(0, message)
                else:
                    session.files.append(message)
        else:
            await message.reply_text(HELP)
            return True
        session.arm()
        await session.show()
        return True


async def sync_callback(client, cb):
    uid = cb.from_user.id
    session = sessions.get(uid)
    token, _, action = cb.data[3:].partition(":")
    if session and (session.busy or session.lock.locked()):
        await cb.answer("Still working. Wait for the menu to update.")
        return
    if (not session or not cb.message or cb.message.chat.id != uid
            or cb.message.id != session.control.id or session.token != token or action not in session.actions
            or asyncio.get_running_loop().time() >= session.expires):
        await cb.answer("Use the latest subtitle check.", show_alert=True)
        return
    session.busy = True
    try:
        try:
            await cb.answer()
        except (RPCError, OSError) as exc:
            # Acknowledging the spinner is separate from executing a validated action.
            logger.warning("Sync callback acknowledgement failed (%s)", type(exc).__name__)
        if session.current() and asyncio.get_running_loop().time() < session.expires:
            await run(session, client, action)
    finally:
        session.busy = False
