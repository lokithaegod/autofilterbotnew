"""English reference workflow. Reuses the private check's timer and approval gate."""
import asyncio
import logging
from pathlib import Path

from pyrogram import enums

from helpers.direct_mux import media_key, release_cut
from helpers.media_cleanup import run_manual_mux
from helpers.mux_integrity import MuxIntegrityError, verified_download
from helpers.output_name import output_name, suggested_name
from helpers.reference_sync import SubtitleInputError, align
from helpers.repair import repair, confidence
from helpers.subtitle_export import IMAGE, catalog, export
from helpers.subtitle_preview import PreviewStreamError, timestamp
from helpers.sync_check import Candidate
from helpers.telegram_flood import paced_send

logger = logging.getLogger(__name__)
worker = asyncio.Semaphore(1)


class ReferenceFlow:
    apply_to_editor = None
    reference_mode = False
    page = 0
    result = None
    method = ""

    def reference_menu(self, lines, row):
        if self.screen in ("methods", "summary"):
            lines.extend(getattr(self, "repairs", []))
        if self.screen == "methods":
            row(("Save repaired Malayalam copy", "clean"))
        if self.screen == "collect":
            if self.apply_to_editor:
                lines.append("Using your /addsubs selection. You can send a separate English SRT here.")
            else:
                lines.append("Send a video with English subtitles, then the Malayalam SRT. "
                             "Or send English SRT first, then Malayalam SRT. A video is optional with two SRTs.")
            if self.movie:
                media = self.movie.video or self.movie.document
                lines.append("Video · " + (media.file_name or "received")[:100])
            for i, message in enumerate(self.files):
                role = "Malayalam" if i or (self.movie and len(self.files) == 1) else "English"
                lines.append(f"{role} · {message.document.file_name[:100]}")
            if len(self.files) == 2:
                if self.apply_to_editor:
                    row(("Use English SRT", "external"))
                else:
                    row(("Use English SRT", "external"), ("Swap files", "swap"))
            elif self.movie and self.files:
                row(("Find English tracks", "scanref"))
            lines.append("UTF-8 or UTF-16 SRT · 4 MB and 6,000 cues per file. /subtitle stop to exit.")
        elif self.screen == "tracks":
            lines.append("Choose the English text track. Image subtitles require OCR.")
            for track in self.tracks[self.page*6:self.page*6+6]:
                row((track.label, f"eng{track.index}"))
            self.pages(row, len(self.tracks), 6)
            row(("‹ Files", "files"))
        elif self.screen == "methods":
            lines.append(f"English · {len(self.english)} cues\nMalayalam · {len(self.malayalam)} cues")
            lines.append("Basic applies a constant shift. Advanced detects timing changes by section and corrects speed. "
                         "AI also checks bilingual dialogue locally. Review uncertain lines before muxing.")
            row(("Basic", "basic"), ("Advanced", "advanced"))
            row(("AI dialogue sync", "ai"))
            row(("‹ Files", "files"))
        elif self.screen == "review":
            lines.append("Review uncertain cues · original → adjusted")
            for i in self.result.review[self.page*4:self.page*4+4]:
                match = self.result.links.get(i)
                english = (" / ".join(c[2] for c in self.english[match[0]:match[1]+1])
                           if match else "Unmatched · estimated timing")
                lines.append(f"#{i+1} · {timestamp(self.malayalam[i][0])} → {timestamp(self.result.cues[i][0])}\n"
                             f"{english[:130]}\n{self.malayalam[i][2][:150]}")
            self.pages(row, len(self.result.review), 4)
            row(("‹ Results", "summary"))
        else:
            result = self.result
            lines.append(confidence(result, self.english))
            lines.append(f"{self.method.title()} · {len(result.cues)} Malayalam cues preserved\n"
                         f"Matched by alignment · {len(result.links)}\n"
                         f"Unmatched · {len(result.cues)-len(result.links)}\n"
                         f"Review · {len(result.review)}\n"
                         f"Speed factor {result.scale:.6f}")
            if len(result.sections) == 1:
                lines.append(f"Estimated shift {result.shift/1000:+.3f}s")
            else:
                lines.append(f"{len(result.sections)} timing sections · original time → offset after speed correction")
                for index, shift in result.sections[:8]:
                    lines.append(f"{timestamp(self.malayalam[index][0])} → {shift/1000:+.3f}s")
                if len(result.sections) > 8:
                    lines.append(f"… and {len(result.sections)-8} more sections")
                lines.append("Review the lines around each timing change before muxing.")
            en_name = self.video.name if len(self.files) == 1 else self.files[0].document.file_name
            ml_name = self.files[-1].document.file_name
            en_key = media_key(en_name, subtitle=len(self.files) == 2, allow_yearless=True)
            ml_key = media_key(ml_name, subtitle=True, allow_yearless=True)
            scopes = {key.rsplit(":", 1)[-1] for key in (en_key, ml_key) if key}
            if (len(scopes - {"?"}) > 1 or release_cut(en_name) != release_cut(ml_name)
                    or len(result.links) < .75 * max(len(self.english), len(self.malayalam))):
                lines.append("⚠ Possible different edit, episode or year. Check the reference and review before muxing.")
            if result.model:
                lines.append(f"{result.model} · {result.semantic} dialogue anchors. "
                             "Other matches use timing and need review.")
            if result.review:
                row(("Review uncertain lines", "review"))
            if self.movie:
                row(("3-point preview", "p3"), ("6-point preview", "p6"))
                self.scene_buttons(lines, row)
                if self.apply_to_editor:
                    row(("✅ Apply to /addsubs and send SRT", "apply"))
                else:
                    row(("Mux and send MKV", "mux"))
            row(("Send synced SRT", "sendref"), ("Reset / change method", "methods"))

    def pages(self, row, total, count):
        nav = []
        if self.page:
            nav.append(("‹ Previous", "prev"))
        if (self.page+1)*count < total:
            nav.append(("Next ›", "next"))
        if nav:
            row(*nav)

    async def read_track(self, client, message, *, reference=False):
        path = self.folder / f"input-{message.id}.srt"
        await verified_download(client, message, file_name=path)
        return self.clean_input(path, reference)

    def clean_input(self, path, reference):
        cues, report = repair(path.read_bytes())
        if report:
            self.repairs.append(("EN · " if reference else "ML · ") + report)
        return cues

    async def load_pair(self, client, track=None):
        self.repairs = []
        label = f"English track #{track.index}" if track else "English SRT"
        try:
            if track:
                path = await export(self.local, self.folder, track)
                english = self.clean_input(path, True)
            else:
                english = await self.read_track(client, self.files[0], reference=True)
            label = "Malayalam SRT"
            malayalam = await self.read_track(client, self.files[-1])
        except SubtitleInputError as exc:
            return f"{label}: {exc}"
        except MuxIntegrityError:
            return f"{label}: download verification failed. Please resend the file."
        except (OSError, ValueError):
            return f"{label}: could not read the file. Try another track or a separate SRT."
        self.english, self.malayalam = english, malayalam

    def embedded(self):
        streams = self.info.get("source_streams", self.info["streams"])
        tracks = [track for track in catalog(streams, self.video.name)
                  if track.codec not in IMAGE and track.language in ("English", "EN", "Unknown")]
        return sorted(tracks, key=lambda track: track.language == "Unknown")

    async def reference_action(self, client, action, done):
        if action == "clean":
            path = self.folder / "Malayalam.repaired.srt"
            Candidate(path.name, self.malayalam).write(self.video, path)
            await paced_send(self.uid, client.send_document, self.uid, str(path), media=True)
            return "Repaired copy · original timing before alignment."
        if action == "swap":
            self.files.reverse()
        elif action == "files":
            self.screen, self.page, self.selected = "collect", 0, None
        elif action in ("prev", "next"):
            self.page += 1 if action == "next" else -1
        elif action in ("review", "summary", "methods"):
            self.screen, self.page = action, 0
            if action == "methods":
                self.selected = self.result = None
        elif action in ("external", "scanref"):
            if self.movie and not self.video:
                await self.control.edit("Reading video metadata from a partial scan…")
                try:
                    await self.inspect(client)
                except (PreviewStreamError, TimeoutError):
                    if self.local:
                        raise
                    self.pending = (action, 0)
                    return
            if action == "scanref":
                self.tracks = self.embedded()
                if not self.tracks:
                    return "No English or unlabelled text track found. Send an external English SRT and check the file order."
                self.screen, self.page = "tracks", 0
                return
            if error := await self.load_pair(client):
                return error
            if self.reversed_languages():
                return "These files appear reversed. Swap them and try again."
            self.screen = "methods"
        elif action.startswith("eng"):
            index = int(action[3:])
            track = next(t for t in self.tracks if t.index == index)
            if not self.local:
                self.pending = (action, 0)
                return "Extracting the complete reference requires the full video."
            if track not in self.embedded():
                self.screen = "collect"
                return "Track details changed. Scan the video again."
            await self.control.edit("Extracting English reference…")
            if error := await self.load_pair(client, track):
                return error
            if self.reversed_languages():
                return "Check the reference language and send a Malayalam SRT."
            self.screen = "methods"
        elif action in ("basic", "advanced", "ai"):
            await self.control.edit("Aligning subtitles locally…")
            try:
                async with worker:
                    result = await asyncio.to_thread(align, self.english, self.malayalam, action)
            except Exception as exc:
                logger.warning("Reference sync failed (%s)", type(exc).__name__)
                return "Could not run this method. Check the inputs or choose another method."
            self.result, self.method = result, action
            self.selected = Candidate(self.files[-1].document.file_name, result.cues)
            self.screen = "summary"
        elif action in ("p3", "p6"):
            return await self.samples(client, int(action[1]), done)
        elif action == "apply" and self.apply_to_editor:
            path = self.folder / output_name(Path(self.selected.name).stem + ".synced", "srt")
            self.selected.write(self.video, path)
            if not await self.apply_to_editor(path):
                return "Track review changed or is busy. Reopen the editor before applying."
            self.close()
            await self.control.edit("Synced SRT applied. Use Start mux in the track editor.")
        elif action in ("sendref", "mux"):
            if action == "mux" and not self.local:
                self.pending = (action, 0)
                return "Muxing requires the complete video."
            name = output_name(Path(self.selected.name).stem + ".synced", "srt")
            path = self.folder / name
            self.selected.write(self.video, path)
            caption = f"Malayalam · {len(self.result.review)} cues flagged for review"
            if action == "mux":
                from helpers.ffmpeg_helper import MergeSubNew
                if Path(self.local).stat().st_size >= 2_000_000_000:
                    return "This private upload exceeds 2 GB. Save the SRT and use /addsubs."
                output = self.folder / suggested_name(self.video.name)
                await self.control.edit("Muxing and verifying the reviewed file…")
                result = await run_manual_mux(self.uid, MergeSubNew(
                    str(self.local), str(path), self.uid, [str(self.local), str(path)],
                    output_path=output, status=self.control, track_preset="option_c"))
                if not result or isinstance(result, asyncio.CancelledError):
                    return "Mux cancelled or failed."
                if output.stat().st_size > 2_000_000_000:
                    output.unlink()
                    return "Output exceeds 2 GB. Save the SRT and use /addsubs."
                path, caption = output, output.name
            try:
                sent = await paced_send(self.uid, client.send_document, self.uid, str(path), media=True,
                                         caption=caption, parse_mode=enums.ParseMode.DISABLED)
                return "Sent to this chat." if sent else "Upload interrupted."
            finally:
                path.unlink(missing_ok=True)

    def reversed_languages(self):
        def has_ml(cues):
            return any("\u0d00" <= c <= "\u0d7f" for _, _, text in cues[:80] for c in text)
        return has_ml(self.english) and not has_ml(self.malayalam)
