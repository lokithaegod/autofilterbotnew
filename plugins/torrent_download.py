import asyncio
import logging
import os
import secrets
import shutil
import time
from contextlib import suppress
from dataclasses import dataclass, field
from pathlib import Path

from pyrogram import Client, enums, filters
from pyrogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from config import Config
from helpers.database import Database
from helpers.display_progress import edit_mux_progress
from helpers.telegram_flood import paced_send
from helpers.torrent_download import (
    MAX_METADATA, PART_SIZE, TorrentError, TorrentService, normalize_magnet,
    download_text, parse_torrent, peer_counts, progress_text, safe_file, write_part,
)
from helpers.utils import UserSettings
from helpers.http_input import DirectFile, inspect_link, fetch_file

logger = logging.getLogger(__name__)
settings = Database.mergebot.torrent_settings
PARSE = enums.ParseMode.DISABLED
PAGE_SIZE = 8


@dataclass
class Request:
    key: str
    user: int
    message: object
    account: object
    created: float = field(default_factory=time.monotonic)
    torrent: object = None
    selected: set = field(default_factory=set)
    counts: tuple | None = None
    page: int = 0
    task: object = None


def permitted(user):
    config = UserSettings(user.id, user.first_name)
    return not config.banned and (config.allowed or user.id == int(Config.OWNER))


async def feature_enabled():
    record = await asyncio.to_thread(settings.find_one, {"_id": "enabled"})
    return bool(record["value"]) if record else False


def keyboard(job, selecting=False, running=False, direct=False):
    def button(label, action):
        return InlineKeyboardButton(label, callback_data=f"tor:{job.key}:{action}")

    rows = []
    if selecting:
        first = job.page * PAGE_SIZE
        for index, (path, size) in enumerate(job.torrent.files[first:first + PAGE_SIZE], first):
            mark = "✓" if index in job.selected else "○"
            rows.append([button(f"{mark} {Path(path).name[:35]} · {size / 1024**2:.1f} MiB", f"f{index}")])
        previous = [button("Previous", "prev")] if job.page else []
        following = [button("Next", "next")] if first + PAGE_SIZE < len(job.torrent.files) else []
        if previous or following:
            rows.append(previous + following)
        rows.append([button("All files", "all"), button("Clear selection", "none")])
        rows.append([button("Done", "menu")])
    elif not running:
        if direct:
            rows.append([button("🔗 Direct Download Link", "direct")])
        rows.append([button("📥 Telegram File", "telegram")])
        if not isinstance(job.torrent, DirectFile):
            rows.append([button("📂 Select Files", "select")])
    rows.append([button("❌ Cancel Task", "cancel")])
    return InlineKeyboardMarkup(rows)


def summary(job):
    torrent = job.torrent
    size = sum(torrent.files[index][1] for index in job.selected)
    total = sum(size for _, size in torrent.files)
    if isinstance(torrent, DirectFile):
        return f"{torrent.name} · {size/1024**2:.1f} MiB · HTTP"
    peers = (
        f"Connected seeders: {job.counts[0]} · leechers: {job.counts[1]}"
        if job.counts is not None else "Peer counts become available once Aria2 connects."
    )
    return (
        f"{torrent.name[:240]}\n"
        f"Selected {len(job.selected)}/{len(torrent.files)} files · {size / 1024**2:.1f} / {total / 1024**2:.1f} MiB\n"
        f"{peers}"
    )


async def torrent_service_loop(client):
    service = None
    client.torrent_requests = {}
    try:
        service = TorrentService()
        client.torrent_service = service
        await service.start()
        while True:
            await asyncio.sleep(30)
            for key, job in list(client.torrent_requests.items()):
                if job.task is None and time.monotonic() - job.created >= 900:
                    client.torrent_requests.pop(key, None)
            try:
                await service.cleanup()
            except OSError:
                logger.warning("Torrent cleanup failed and will retry.")
    except asyncio.CancelledError:
        raise
    except Exception:
        logger.error("Torrent service could not start or stopped unexpectedly.")
    finally:
        jobs = [job.task for job in client.torrent_requests.values() if job.task]
        for task in jobs:
            task.cancel()
        await asyncio.gather(*jobs, return_exceptions=True)
        if service:
            await service.close()


def is_torrent(_, __, message):
    return bool(
        message.text and message.text.lower().startswith("magnet:?")
        or message.document and (message.document.file_name or "").lower().endswith(".torrent")
    )


@Client.on_message(filters.private & filters.create(is_torrent), group=-5)
async def torrent_input(client, message):
    await receive_input(client, message)
    message.stop_propagation()


@Client.on_message(filters.private & filters.command("fetch"), group=-5)
async def direct_input(client, message):
    if message.from_user.id == int(Config.OWNER):
        if len(message.command) == 2:
            await receive_input(client, message, link=message.command[1])
        else:
            await message.reply_text("Use /fetch https://example.org/file.mp4")
    message.stop_propagation()


async def receive_input(client, message, link=None):
    user = message.from_user
    if not await asyncio.to_thread(permitted, user):
        return
    service = getattr(client, "torrent_service", None)
    if not service or not service.running or not await feature_enabled():
        await paced_send(message.chat.id, message.reply_text, "Torrent downloads are disabled or unavailable.")
        return
    if message.document and not 0 < (message.document.file_size or 0) <= MAX_METADATA:
        await paced_send(message.chat.id, message.reply_text, "Send a .torrent file smaller than 4 MiB.")
        return
    if message.text and not link:
        try:
            normalize_magnet(message.text.strip())
        except TorrentError as error:
            await paced_send(message.chat.id, message.reply_text, str(error))
            return
    requests = client.torrent_requests
    if any(job.user == user.id for job in requests.values()) or len(requests) >= service.limit * 3:
        await paced_send(message.chat.id, message.reply_text, "Finish or cancel an existing torrent request first.")
        return
    key = secrets.token_hex(12)
    job = requests[key] = Request(key, user.id, message, user)
    start_task(client, job, read_metadata(client, service, job, link))


def start_task(client, job, coroutine, release=None):
    task = job.task = asyncio.create_task(coroutine)

    def remove_abandoned_request(finished):
        if job.task is finished and client.torrent_requests.get(job.key) is job:
            client.torrent_requests.pop(job.key)
            if release:
                release()

    task.add_done_callback(remove_abandoned_request)


async def read_metadata(client, service, job, link=None):
    message = job.message
    folder = service.root / f"work-{job.key}"
    try:
        job.message = await paced_send(
            job.user, message.reply_text, "Checking direct file…" if link else "Reading torrent metadata. Submit only files you are authorized to download and distribute.",
            reply_markup=keyboard(job, running=True),
        )
        if link:
            async with asyncio.timeout(45):
                job.torrent = await inspect_link(link, service.max_bytes)
        elif message.document:
            data = await client.download_media(message, in_memory=True)
            if not data:
                raise TorrentError("Could not read the torrent file.")
            job.torrent = await asyncio.to_thread(parse_torrent, data.getvalue())
        else:
            folder.mkdir(mode=0o700)

            async def report(text):
                await edit_mux_progress(job.message, text, reply_markup=keyboard(job, running=True),
                                        parse_mode=PARSE)

            job.torrent, job.counts = await service.metadata(message.text.strip(), folder, progress=report, owner=job.user)
        job.selected.update(range(len(job.torrent.files)))
        await job.message.edit(summary(job), parse_mode=PARSE, reply_markup=keyboard(job, direct=bool(service.public_url)))
        job.created = time.monotonic()
        job.task = None
    except asyncio.CancelledError:
        client.torrent_requests.pop(job.key, None)
        raise
    except Exception as error:
        client.torrent_requests.pop(job.key, None)
        text = str(error) if isinstance(error, TorrentError) else ("Could not verify direct link." if link else "Could not read torrent metadata.")
        if job.message is not message:
            try:
                async with asyncio.timeout(8):
                    await job.message.edit(text, parse_mode=PARSE, reply_markup=None)
                return
            except Exception:
                logger.warning("Could not replace torrent metadata status.")
        await paced_send(job.user, message.reply_text, text, parse_mode=PARSE)
    finally:
        if folder.exists():
            await asyncio.to_thread(shutil.rmtree, folder)


@Client.on_message(filters.private & filters.command("torrent"), group=-5)
async def torrent_admin(client, message):
    args = message.command[1:]
    if message.from_user.id == int(Config.OWNER) and args in (["on"], ["off"]):
        service = getattr(client, "torrent_service", None)
        if args == ["on"] and (not service or not service.running):
            await paced_send(message.chat.id, message.reply_text, "Configure and start the VPS torrent service first.")
        else:
            enabled = args == ["on"]
            await asyncio.to_thread(settings.update_one, {"_id": "enabled"}, {"$set": {"value": enabled}}, upsert=True)
            await paced_send(message.chat.id, message.reply_text, f"New torrent requests {'enabled' if enabled else 'disabled'}.")
    elif await asyncio.to_thread(permitted, message.from_user):
        await paced_send(message.chat.id, message.reply_text, "Send a magnet link or .torrent file directly in this chat.")
    message.stop_propagation()


@Client.on_callback_query(filters.regex(r"^tor:[0-9a-f]{24}:(?:[a-z]+|f[0-9]{1,4})$"), group=-5)
async def torrent_callback(client, query):
    await handle_callback(client, query)
    query.stop_propagation()


async def handle_callback(client, query):
    _, key, action = query.data.split(":")
    job = getattr(client, "torrent_requests", {}).get(key)
    user = query.from_user
    if not job or job.user != user.id:
        await query.answer("This torrent request has expired or belongs to another user.", show_alert=True)
        return
    if action == "cancel":
        if job.task:
            job.task.cancel()
        else:
            client.torrent_requests.pop(key, None)
        await query.answer("Task cancelled.")
        await edit_mux_progress(query.message, "Torrent task cancelled.", final=True)
        return
    if job.task or not job.torrent:
        await query.answer("This torrent task is already running.")
        return
    allowed = await asyncio.to_thread(permitted, user) and await feature_enabled()
    if not allowed:
        await query.answer("Torrent downloads are disabled or your access has changed.", show_alert=True)
        return
    if job.task or client.torrent_requests.get(key) is not job:
        await query.answer("This torrent request is no longer available.")
        return
    service = client.torrent_service
    if action in {"direct", "telegram"}:
        if not job.selected or (action == "direct" and not service.public_url):
            await query.answer("Select at least one file and an available delivery option.", show_alert=True)
            return
        indexes = sorted(job.selected)
        extra = PART_SIZE if action == "telegram" and any(job.torrent.files[i][1] > PART_SIZE for i in indexes) else 0
        try:
            cached = service.allocate(job.user, job.torrent, indexes, extra)
        except TorrentError as error:
            await query.answer(str(error), show_alert=True)
            return
        start_task(
            client, job, transfer(client, service, job, indexes, cached, action),
            release=lambda: service.active.pop(job.torrent.digest, None),
        )
        await query.answer("Transfer started.")
        return
    selecting = action != "menu"
    if action.startswith("f") and action[1:].isdigit():
        index = int(action[1:])
        if 0 <= index < len(job.torrent.files):
            job.selected.symmetric_difference_update({index})
    elif action == "all":
        job.selected = set(range(len(job.torrent.files)))
    elif action == "none":
        job.selected.clear()
    elif action == "next":
        job.page = min(job.page + 1, (len(job.torrent.files) - 1) // PAGE_SIZE)
    elif action == "prev":
        job.page = max(0, job.page - 1)
    job.created = time.monotonic()
    await query.answer()
    from pyrogram.errors import MessageNotModified

    with suppress(MessageNotModified):
        await query.message.edit(summary(job), parse_mode=PARSE, reply_markup=keyboard(job, selecting=selecting, direct=bool(service.public_url)))


async def transfer(client, service, job, indexes, cached, action):
    folder = service.root / f"data-{job.key}"
    workspace = service.root / f"work-{job.key}"
    retained = False
    async def download_progress(status):
        job.counts = peer_counts(status)
        text = download_text(job.torrent.name[:240], status, status["elapsed"], status["idle"], status["sending"])
        # A slow Telegram edit should not interrupt an active aria2 download.
        try:
            async with asyncio.timeout(5):
                await edit_mux_progress(job.message, text, reply_markup=keyboard(job, running=True), parse_mode=PARSE)
        except Exception:
            logger.warning("Torrent progress edit unavailable.")

    try:
        await edit_mux_progress(job.message, "Preparing download…", reply_markup=keyboard(job, running=True), final=True)
        entry = cached
        if entry:
            await edit_mux_progress(job.message, "Reusing cached download…", reply_markup=keyboard(job, running=True))
        else:
            folder.mkdir(mode=0o700)
            if isinstance(job.torrent, DirectFile):
                async def report(text):
                    with suppress(Exception):
                        async with asyncio.timeout(5):
                            await edit_mux_progress(job.message, text, reply_markup=keyboard(job, running=True), parse_mode=PARSE)
                selected = await fetch_file(job.torrent, folder / "payload", report)
            else:
                selected = await service.download(job.torrent, indexes, folder / "payload", download_progress)
            entry = service.retain(folder, job.user, job.torrent, selected)
            retained = True
        if not await feature_enabled() or not await asyncio.to_thread(permitted, job.account):
            raise TorrentError("Access changed before delivery.")
        if action == "direct":
            for index in indexes:
                name = Path(entry["files"][str(index)]).name
                await paced_send(job.user, job.message.reply_text,
                                  f"{name[:240]}\n{service.link(entry, index)}",
                                  parse_mode=PARSE, disable_web_page_preview=True)
        else:
            workspace.mkdir(mode=0o700)
            for index in indexes:
                path = safe_file(service.root / entry["folder"] / "payload", entry["files"][str(index)])
                await upload(client, job, path, workspace)
        await edit_mux_progress(job.message, "Torrent delivery complete.", final=True)
    except asyncio.CancelledError:
        raise
    except Exception as error:
        from helpers.operations import alert
        await alert(client, "Torrent delivery failed.")
        logger.warning("Torrent delivery failed (%s).", type(error).__name__)
        await paced_send(job.user, job.message.reply_text, str(error) if isinstance(error, TorrentError) else "Torrent delivery failed.")
    finally:
        service.active.pop(job.torrent.digest, None)
        client.torrent_requests.pop(job.key, None)
        for directory in (workspace, *(() if retained else (folder,))):
            if directory.exists():
                await asyncio.to_thread(shutil.rmtree, directory)


async def upload(client, job, path, workspace):
    async def send(file, streaming=False):
        started = time.monotonic()

        async def progress(current, total):
            await edit_mux_progress(
                job.message, progress_text(
                    f"Uploading {file.name[:200]}", current, total,
                    int(current / max(1, time.monotonic() - started)),
                ), reply_markup=keyboard(job, running=True), parse_mode=PARSE,
            )

        operation = client.send_video if streaming else client.send_document
        options = {"supports_streaming": True} if streaming else {}
        await paced_send(job.user, operation, job.user, str(file), media=True, progress=progress, **options)

    size = path.stat().st_size
    if size <= PART_SIZE:
        await send(path, streaming=await streamable(path))
        return
    part_base = path.name.encode("utf-8")[:220].decode("utf-8", errors="ignore")
    for index, offset in enumerate(range(0, size, PART_SIZE), 1):
        part = workspace / f"{part_base}.part{index:03d}"
        try:
            writing = asyncio.create_task(asyncio.to_thread(
                write_part, path, part, offset, min(PART_SIZE, size - offset),
            ))
            try:
                await asyncio.shield(writing)
            except asyncio.CancelledError:
                await writing
                raise
            await send(part)
        finally:
            part.unlink(missing_ok=True)


async def streamable(path):
    if path.suffix.lower() != ".mp4":
        return False
    try:
        proc = await asyncio.create_subprocess_exec(
            "ffprobe", "-v", "error", "-protocol_whitelist", "file", "-show_entries", "stream=codec_type,codec_name",
            "-of", "csv=p=0", str(path), stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
        )
    except FileNotFoundError:
        return False
    try:
        output, _ = await asyncio.wait_for(proc.communicate(), 10)
    except (asyncio.TimeoutError, asyncio.CancelledError):
        if proc.returncode is None:
            proc.kill()
            await proc.wait()
        if asyncio.current_task().cancelling():
            raise
        return False
    streams = {tuple(line.split(",")[:2]) for line in output.decode().splitlines() if "," in line}
    return proc.returncode == 0 and ("h264", "video") in streams and all(
        kind != "audio" or codec == "aac" for codec, kind in streams if kind in {"video", "audio"}
    )
