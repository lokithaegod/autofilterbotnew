"""Private operational commands. No shell or raw logs in replies."""
import asyncio
from collections import defaultdict
from datetime import datetime
import re
import time

from pyrogram import Client, filters, enums
from config import Config
from helpers import operations as ops
from helpers.destination import history, identity, matches
from helpers.direct_mux import media_key
from helpers.job_sync import MODES, decide
from plugins.channel_mux import SOURCE, posts, settings, can_select_range, range_lock
from plugins.batch_subtitles import batches, restore, batch_media_key


def season_report(files, pairs):
    seasons = defaultdict(lambda: defaultdict(list))
    lines = []
    for _, name, sub in files:
        key = batch_media_key(name, subtitle=sub)
        if not key or not re.fullmatch(r"s\d+e\d+", key.rsplit(":",1)[-1]):
            continue
        title, scope = key.rsplit(":",1)
        season, episode = map(int, scope[1:].split("e"))
        seasons[title,season][episode].append((name,sub))
    for (title,season), episodes in seasons.items():
        qualities = set()
        lines.append(f"{title} · S{season:02}")
        missing = [i for i in range(1,max(episodes)+1) if i not in episodes]
        if missing:
            lines.append(f"Missing {len(missing)} · {missing[:30]}")
        for episode, items in sorted(episodes.items()):
            videos = [name for name, sub in items if not sub]
            subs = len(items)-len(videos)
            for name in videos:
                qualities.update(re.findall(r"(?i)\d{3,4}p|4k",name.lower()))
            if len(videos)!=1 or subs!=1:
                note = ("missing video" if not videos else "missing subtitles" if not subs else "multiple versions")
                lines.append(f"E{episode:02} · {len(videos)} videos · {subs} subs · {note}")
        if len(qualities)>1:
            lines.append("Mixed quality · "+", ".join(sorted(qualities)))
    if len(seasons)>1:
        lines.append("Multiple seasons or series.")
    for _, v, s in pairs:
        if media_key(v[1],allow_yearless=True) != media_key(s[1],subtitle=True,allow_yearless=True):
            lines.append(f"Check pair · {v[1][:90]} → {s[1][:90]}")
    return "\n".join(lines) or "No numbered episodes found."


async def versions(client, message):
    post = message.reply_to_message
    media = post and (post.video or post.document)
    if not media or not media.file_name or not media.file_size:
        return "Reply to a video with /versions."
    return await compare_versions(client, media.file_name, media.file_size)


async def compare_versions(client, name, size):
    title, scope = identity(name)
    hits = await history.find_duplicates(client, {0:(name,size)})
    rows = [f"{title} · {scope} · {size:,} bytes",
            f"Skip · verified duplicate #{hits[0]}" if hits else "Eligible · use batch review to process.",
            "Indexed versions · post and size difference"]
    for number,(other,length) in list(history.files.get(title,{}).items())[::-1]:
        if length:
            flag = "skip" if matches(name,size,other,length) else "different"
            rows.append(f"#{number} · {length-size:+,} bytes · {flag} · {other[:100]}")
    return "\n".join(rows)


async def queue(client, message, args):
    uid = message.from_user.id
    owner = uid == int(Config.OWNER)
    if args == ["restore"]:
        return await restore(client,message)
    if args in (["pause"],["resume"]):
        async with range_lock(client):
            await asyncio.to_thread(settings.update_one, {"_id":SOURCE},
                                    {"$set":{"range_enabled":args[0]=="resume"}}, upsert=True)
        return "Paused after current job." if args[0]=="pause" else "Channel queue resumed."
    base = {"source":SOURCE,"range_subtitle":{"$exists":True}}
    if not owner:
        base["approved_by"] = uid
    if args == ["skip"]:
        current = getattr(client,"current_channel",None)
        if current:
            job, task = current
            result = await asyncio.to_thread(posts.update_one,
                {**base,"_id":job["_id"],"state":"processing","token":job["token"]},
                {"$set":{"state":"skipped"}})
            if result.modified_count:
                task.cancel()
                return "Skipped. Re-review the source range to requeue."
        return "No eligible current job. Uploads cannot be skipped."
    if len(args)==2 and re.fullmatch(r"[0-9]{1,10}",args[1]) and args[0] == "versions":
        job = await asyncio.to_thread(posts.find_one, {**base,"range_video_message_id":int(args[1])})
        if not job or not job.get("file_size"):
            return "No eligible job with known size."
        text = await compare_versions(client,job["name"],job["file_size"])
        if job["state"] == "pending":
            text = f"Move up /queue first {args[1]} or remove /queue remove {args[1]}\n"+text
        return text
    if len(args)==2 and re.fullmatch(r"[0-9]{1,10}",args[1]) and args[0] in ("first","remove","retry","original"):
        action = args[0]
        base.update(range_video_message_id=int(args[1]),state="pending")
        update = {"$set":{"priority":time.time_ns()}}
        if action=="remove":
            update = {"$set":{"state":"removed"}}
        if action in ("retry","original"):
            if action=="retry" and not owner:
                return "Only the owner can retry failed jobs."
            base["state"] = "failed" if action=="retry" else "held"
            update = {"$set":{"state":"pending","attempts":0},"$unset":{"last_error":"","retry_at":""}}
            if action=="original":
                update["$set"]["sync_mode"]="original"
        result = await asyncio.to_thread(posts.update_one,base,update)
        return "Queue updated." if result.modified_count else "No eligible post."
    base["state"] = {"$in":["processing","sending","failed","held","pending","changed"]}
    jobs = await asyncio.to_thread(lambda:list(posts.find(base).sort([("priority",-1),("range_video_message_id",1)]).limit(20)))
    rows = ["Channel · /queue pause or resume · /queue skip",
            "/queue versions ID · /queue first ID · /queue remove ID · /queue original ID for held jobs",
            "Owner /queue retry ID · Private /queue restore"]
    rows.extend(f"#{j['range_video_message_id']} {j['state']} · {j['name'][:90]}" for j in jobs)
    return "\n".join(rows)


@Client.on_callback_query(filters.regex(r"^cbjob:"), group=-4)
async def selection(client, query):
    try:
        uid = query.from_user.id
        if query.message and query.message.chat.id == uid and await asyncio.to_thread(can_select_range,query.from_user):
            _, token, choice = query.data.split(":",2)
            await query.answer(decide(uid,token,choice))
        else:
            await query.answer("Unavailable.")
    finally:
        query.stop_propagation()


@Client.on_message(filters.private & filters.command(["queue","syncmode","season","versions","health","report"]), group=-4)
async def controls(client, message):
    try:
        uid = message.from_user.id
        command,*args = [part.lower() for part in message.command]
        if not await asyncio.to_thread(can_select_range,message.from_user):
            text = "Approved accounts only."
        elif command in ("health","report"):
            if uid != int(Config.OWNER):
                text = "Owner only."
            elif command=="health":
                text = await ops.health(client)
            else:
                text = await ops.report(datetime.now(ops.IST).date())
        elif command=="queue":
            text = await queue(client,message,args)
        elif command=="versions":
            text = await versions(client,message)
        elif command=="season":
            batch = batches.get(uid)
            text = season_report(batch.files.values(),batch.pairs) if batch else "Collect files with /batchsubs first."
        else:
            if len(args)==1 and args[0] in MODES:
                await asyncio.to_thread(ops.preferences.update_one,{"_id":uid},{"$set":{"mode":args[0]}},upsert=True)
            text = ("New approvals · "+await ops.mode_for(uid)+"\n/syncmode original keeps timing. "
                    "auto reports confident corrections. review prompts only on uncertainty. "
                    "manual asks before each mux. Both auto and review hold uncertain jobs for approval.")
        await message.reply_text(text[:3900],parse_mode=enums.ParseMode.DISABLED)
    except Exception:
        await message.reply_text("Check the input and service availability. Use /health as owner.")
    message.stop_propagation()
