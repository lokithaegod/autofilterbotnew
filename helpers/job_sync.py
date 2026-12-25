"""Opt-in English alignment for local copies in approved jobs."""
import asyncio
from pathlib import Path
from secrets import token_hex

from pyrogram import enums
from pyrogram.types import InlineKeyboardButton, InlineKeyboardMarkup
from helpers.highlights import highlights
from helpers.mux_integrity import probe_media
from helpers.reference_flow import worker
from helpers.reference_sync import align, SubtitleInputError
from helpers.repair import confidence, repair
from helpers.subtitle_export import catalog, export, IMAGE
from helpers.sync_check import Candidate, Video
from helpers.telegram_flood import paced_send

waiting = {}
MODES = ("original", "auto", "review", "manual")


class ReviewRequired(ValueError):
    pass


def decide(uid, token, action):
    item = waiting.get(token)
    if not item or item[0] != uid or action not in item[1] or item[2].full():
        return "Expired, busy or unavailable."
    item[2].put_nowait(action)
    return "Selected"


async def analyze(source, sub, name):
    folder = Path(sub).parent
    info = await probe_media(source)
    video = Video.read(name, info)
    if Path(sub).suffix.lower() != ".srt":
        return video, [], None, "Only SRT can be auto-aligned. Check the original track."
    if Path(sub).stat().st_size > 4_194_304:
        raise ReviewRequired("SRT exceeds the sync limit.")
    ml, changes = repair(Path(sub).read_bytes())
    report = f"ML {len(ml)} · {changes or 'no repairs'}"
    if video.duration and max(b for _, b, _ in ml) > video.duration:
        report += " · extends past video"
    tracks = [t for t in catalog(info["streams"], name)
              if t.codec not in IMAGE and t.language in ("English", "EN")]
    if not tracks:
        if not video.duration or max(b for _, b, _ in ml) < .8*video.duration:
            report += " · check duration or edition"
        return video, ml, None, report + "\nNo English text track. Dialogue sync unverified."
    en, edits = repair((await export(source, folder, tracks[0])).read_bytes())
    async with worker:
        try:
            result = await asyncio.to_thread(align, en, ml, "ai")
        except Exception:
            result = await asyncio.to_thread(align, en, ml, "advanced")
            report += " · dialogue model unavailable, timing only"
    report += "\n" + confidence(result, en) + " · " + result.model
    if edits:
        report += "\nEN · " + edits
    if len(tracks) > 1:
        report += f"\nMultiple references. Used #{tracks[0].index}."
    safe = (
        len(tracks) == 1 and len(ml) >= 30 and not changes and not edits
        and result.model == "Multilingual E5" and result.semantic >= .95*max(len(ml), len(en))
        and len(result.review) <= len(ml)*.03 and not video.uncertain
        and video.duration and result.cues[-1][1] <= video.duration
        and all(b-a >= 200 for a, b, _ in result.cues)
        and any("\u0d00" <= c <= "\u0d7f" for _, _, body in ml for c in body)
        and not any("\u0d00" <= c <= "\u0d7f" for _, _, body in en for c in body)
    )
    return video, ml, (result, bool(safe)), report


async def prepare(client, uid, mode, source, sub, name):
    if mode == "original":
        return sub
    try:
        video, ml, pair, report = await analyze(source, sub, name)
    except ReviewRequired:
        raise
    except (OSError, ValueError, TimeoutError) as exc:
        reason = str(exc) if isinstance(exc, SubtitleInputError) else "Could not read reference."
        raise ReviewRequired(reason) from exc
    corrected = Path(sub).with_name("Malayalam.synced.srt")
    cues = ml
    options = {"original": "Use original", "hold": "Hold for manual sync"}
    if pair:
        result, safe = pair
        cues = result.cues
        Candidate(corrected.name, cues).write(video, corrected)
        if safe and mode in ("auto", "review"):
            if mode == "auto":
                await paced_send(uid, client.send_message, uid, video.summary()+"\n"+report+"\nUsing corrected SRT.",
                                 parse_mode=enums.ParseMode.DISABLED)
            return str(corrected)
        options.update(mux="Approve corrected", srt="Download SRT",
                       earlier="Earlier 100 ms", later="Later 100 ms", reset="Reset adjustment")
        if len(result.sections) > 1:
            options["cut"] = "Preview next timing change"
    if cues:
        options.update(preview="Preview", compare="Original preview")
    if pair and result.review:
        options["lines"] = "Review flagged lines"
    token, queue = token_hex(8), asyncio.Queue(1)
    waiting[token] = uid, options, queue
    markup = InlineKeyboardMarkup([[InlineKeyboardButton(label, callback_data=f"cbjob:{token}:{key}")]
                                   for key, label in options.items()])
    async def send(text, **kwargs):
        return await paced_send(uid, client.send_message, uid, text, parse_mode=enums.ParseMode.DISABLED, **kwargs)
    try:
        async with asyncio.timeout(600):
            await send(video.summary()+"\n"+report+"\nChoose within 10 minutes or this job will be held.",
                       reply_markup=markup)
            index = cut = delay = 0
            first = True
            while True:
                action = "preview" if first and queue.empty() and cues and mode != "manual" else await queue.get()
                first = False
                if action == "original":
                    return sub
                if action == "mux":
                    return str(corrected)
                if action == "hold":
                    raise ReviewRequired("Manual sync requested.")
                if action in ("earlier", "later", "reset"):
                    proposed = 0 if action == "reset" else delay + (100 if action == "later" else -100)
                    if (result.cues[0][0]+proposed < 0 or
                            (video.duration and result.cues[-1][1]+proposed > video.duration)) and proposed:
                        await send("Adjustment would put dialogue outside the video.")
                        continue
                    delay = proposed
                    cues = [(a+delay,b+delay,text) for a,b,text in result.cues]
                    Candidate(corrected.name, cues).write(video, corrected)
                    await send(f"Extra delay {delay:+} ms. Preview before approval.")
                elif action == "lines":
                    lines = [f"#{i+1} · {ml[i][0]} → {cues[i][0]} ms · {ml[i][2][:140]}"
                             for i in result.review[index:index+8]]
                    index = index+8 if index+8 < len(result.review) else 0
                    await send("\n".join(lines))
                elif action == "srt":
                    await paced_send(uid, client.send_document, uid, str(corrected), media=True)
                else:
                    try:
                        points = None
                        if action == "cut":
                            cuts = result.sections[1:]
                            points = [max(0, cues[cuts[cut][0]][0]-5000)]
                            cut = (cut+1) % len(cuts)
                        async with highlights(source, ml if action=="compare" else cues, video.duration, starts=points) as path:
                            await paced_send(uid, client.send_document, uid, str(path), media=True,
                                             caption="Original" if action=="compare" or not pair else "Corrected")
                    except (OSError, ValueError):
                        await send("Preview failed. Hold for /subtitle sync or use the original.")
    except TimeoutError as exc:
        raise ReviewRequired("Review timed out.") from exc
    finally:
        waiting.pop(token, None)
