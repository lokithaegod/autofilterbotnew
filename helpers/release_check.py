"""Rank original subtitle timing across video releases without modifying media."""
import asyncio
import shutil
import tempfile
from time import monotonic
from pathlib import Path
from statistics import median

from helpers.display_progress import edit_mux_progress
from helpers.torrent_download import progress_text
from helpers.mux_integrity import probe_media, verified_download
from helpers.reference_flow import worker
from helpers.reference_sync import align
from helpers.repair import repair
from helpers.subtitle_export import catalog, export, IMAGE
from helpers.sync_check import Video

scan_slot = asyncio.Semaphore(1)


def rank_release(video, sub, reference=None):
    flag, evidence = sub.evidence(video)
    if flag == "🔴":
        return 3, 0, "🔴 Conflict · " + evidence
    if not reference:
        return 2, sub.rank(video), "🟡 Unverified · no usable English text track · " + evidence
    src = sub.cues
    if min(len(reference), len(src)) < 30:
        return 2, 3, "🟡 Too few reference cues"
    if len(src) > 6000:
        return 2, 3, "🟡 Over 6,000 cues · timing unverified"
    result = align(reference, src, "advanced")
    # Score the original cue times, never the corrected timeline.
    span = max(1, src[-1][0] - src[0][0])
    groups = [[], [], []]
    for i, (start, end, _) in enumerate(src):
        part = min(2, max(0, 3*(start-src[0][0]) // span))
        pair = result.links.get(i)
        good = False
        if pair:
            left, right = pair
            good = (abs(reference[left][0]-start) <= 450 and
                    abs(reference[right][1]-end) <= 800)
        groups[part].append(good)
    ratios = [sum(g)/len(g) if len(g) >= 5 else 0 for g in groups]
    coverage = len(result.links)/max(len(reference), len(src))
    score = min(*ratios, coverage)
    shifts = [result.cues[i][0]-src[i][0] for i in result.links]
    detail = "Start/mid/end " + "/".join(f"{r:.0%}" for r in ratios)
    if shifts:
        detail += f" · median shift {median(shifts)/1000:+.2f}s"
    if score >= .80 and flag == "🟢" and video.fps and not sub.repairs:
        return 0, -score, "🟢 Likely fit · " + detail
    if coverage >= .7 and min(ratios) < .5 and all(len(g) >= 5 for g in groups):
        return 3, -score, "🔴 Timing mismatch · " + detail
    return 1, -score, "🟡 Review · " + detail + " · " + evidence


class ReleaseProgress:
    """One Telegram status, separate file bytes from completed checks."""

    def __init__(self, control, media, index, count):
        self.control = control
        self.size = media.file_size or 0
        name = " ".join((media.file_name or "Video").split())[:100]
        filled = 10 * index // count
        self.header = (f"Checking video {index+1}/{count} · {name}\n"
                       f"{'█'*filled}{'░'*(10-filled)} {index}/{count} checked")
        self.started = None
        self.previous = self.next_edit = 0

    async def show(self, status):
        try:
            async with asyncio.timeout(4):
                await edit_mux_progress(self.control, f"{self.header}\n{status}\n/subtitle stop to cancel",
                                        final=True, parse_mode=None)
        except Exception:
            # Telegram edit failures must not interrupt downloads or change rankings.
            pass

    async def download(self, current, total):
        now = monotonic()
        if self.started is None or current < self.previous:
            self.started = now
            self.next_edit = 0
        self.previous = current
        total = total or self.size
        if now < self.next_edit and (not total or current < total):
            return
        self.next_edit = now + 10
        speed = int(current / max(.1, now-self.started))
        await self.show(progress_text("Downloading video", current, total, speed))


async def check_release(client, message, media, sub, folder, cached, progress):
    if scan_slot.locked():
        await progress.show("Waiting for a comparison slot…")
    async with scan_slot, asyncio.timeout(1800):
        with tempfile.TemporaryDirectory(dir=folder) as temp:
            path = cached
            if not path:
                if not media.file_size or shutil.disk_usage(temp).free < media.file_size + 1024**3:
                    raise ValueError("Insufficient temporary space or unknown size")
                await progress.download(0, media.file_size)
                path = await verified_download(client, message, file_name=Path(temp)/"source.video",
                                               verify_video=True, progress=progress.download)
            source = "Cached video" if cached else "Download complete"
            await progress.show(f"{source} · Checking FPS, duration and subtitle tracks…")
            info = await probe_media(path)
            video = Video.read((media.file_name or "Video").replace("\n", " "), info)
            tracks = [t for t in catalog(info["streams"], Path(video.name).name)
                      if t.language in ("English", "EN") and t.codec not in IMAGE]
            reference = None
            if tracks:
                await progress.show("Reading English subtitles and comparing start, middle and end…")
            for track in tracks[:3]:
                try:
                    srt = await export(path, temp, track)
                    if srt.stat().st_size <= 4_194_304:
                        cues, _ = repair(srt.read_bytes())
                        if not reference or len(cues) > len(reference):
                            reference = cues
                except (ValueError, OSError, TimeoutError):
                    continue
            async with worker:
                rank, score, note = await asyncio.to_thread(rank_release, video, sub, reference)
            return rank, score, video.summary().split("\n", 1)[1] + "\n" + note
