"""Owner-only reporting. Persist aggregate counters, never logs or credentials."""
import asyncio
from datetime import datetime, timedelta, timezone
import logging
import os
from pathlib import Path
import shutil
import subprocess
import time

from config import Config
from helpers.database import Database
from helpers.telegram_flood import paced_send

IST = timezone(timedelta(hours=5, minutes=30))
boot = time.monotonic()
last_alert = {}
log = logging.getLogger(__name__)
stats = Database.mergebot.cine_daily
preferences = Database.mergebot.cine_preferences
saved = Database.mergebot.cine_batches


async def mode_for(uid):
    doc = await asyncio.to_thread(preferences.find_one, {"_id": uid})
    return (doc or {}).get("mode", "original")


async def count(**changes):
    try:
        await asyncio.to_thread(stats.update_one, {"_id": str(datetime.now(IST).date())},
                                {"$inc": changes}, upsert=True)
    except Exception:
        log.warning("Daily counter unavailable.")


async def alert(client, category):
    if time.monotonic()-last_alert.get(category, -3600) < 1800:
        return
    last_alert[category] = time.monotonic()
    owner = int(Config.OWNER)
    try:
        async with asyncio.timeout(12):
            await paced_send(owner, client.send_message, owner, "CineBuddy · "+category)
    except Exception:
        log.warning("Owner notification unavailable.")


async def capacity(client, folder, size):
    if shutil.disk_usage(folder).free < 2*(size or 0)+1_000_000_000:
        await alert(client, "Low disk space. Mux deferred.")
        raise OSError("Insufficient disk space.")


def temporary_bytes(folder):
    try:
        return sum(p.stat().st_size for p in Path(folder).rglob("*") if not p.is_symlink() and p.is_file())
    except OSError:
        return 0


def command(*args):
    try:
        return subprocess.check_output(args, text=True, stderr=subprocess.DEVNULL, timeout=4).strip()
    except (OSError, subprocess.SubprocessError):
        return ""


def local_health():
    from helpers.dialogue_model import load_encoder
    mem = {line.split(":")[0]: int(line.split()[1]) for line in Path("/proc/meminfo").read_text().splitlines()}
    cpu = os.cpu_count() or 1
    limit = Path("/sys/fs/cgroup/cpu.max")
    if limit.exists():
        quota, period = limit.read_text().split()
        if quota.isdigit():
            cpu = min(cpu, int(quota)/int(period))
    total, free = mem["MemTotal"]*1024, mem["MemAvailable"]*1024
    limit = Path("/sys/fs/cgroup/memory.max")
    if limit.exists() and limit.read_text().strip().isdigit():
        total = min(total, int(limit.read_text()))
        free = min(free, total-int(limit.with_name("memory.current").read_text()))
    backup = command("systemctl", "show", "cinebuddy-backup.service", "-p", "Result",
                     "-p", "ExecMainExitTimestamp", "-p", "LoadState")
    processes = command("ps", "-u", str(os.getuid()), "-o", "comm=").splitlines()
    model = Path(os.getenv("CINEBUDDY_E5_DIR", "/srv/cinebuddy/models/multilingual-e5-small"))
    ai = "E5 loaded" if load_encoder.cache_info().currsize else (
        "E5 files present, unverified" if all((model/n).is_file() for n in ("tokenizer.json", "model_quantized.onnx"))
        else "E5 files unavailable")
    tools = " · ".join(name+(" OK" if command(name, "-version") else " missing") for name in ("ffmpeg","ffprobe"))
    commit = command("git", "rev-parse", "--short", "HEAD") or "unknown"
    return (f"Build {commit} · uptime {timedelta(seconds=int(time.monotonic()-boot))}\n"
            f"CPU {cpu:g} · 1m load {os.getloadavg()[0]:.2f}\nRAM free {free/2**30:.2f}/{total/2**30:.2f} GiB\n"
            f"Disk free {shutil.disk_usage('.').free/2**30:.1f} GiB\n{tools}\n{ai}\n"
            + " · ".join(f"{p} ×{processes.count(p)}" for p in sorted(set(processes)) if p.startswith(("python","aria2","ffmpeg","ffprobe")))
            + "\nLast backup service run\n" + (backup or "unavailable"))


async def health(client):
    text = await asyncio.to_thread(local_health)
    try:
        await asyncio.wait_for(asyncio.to_thread(Database.mergebot.command, "ping"), 5)
        text += "\nMongoDB OK"
    except Exception:
        text += "\nMongoDB unavailable"
    reader = getattr(client, "history_reader", None)
    try:
        await asyncio.wait_for(reader.get_me(), 10)
        text += "\nTelegram user session OK"
    except Exception:
        text += "\nTelegram user session unavailable"
    return text+"\naria2 "+("running" if getattr(getattr(client,"torrent_service",None),"running",False) else "offline")


async def report(day):
    row = await asyncio.to_thread(stats.find_one, {"_id": str(day)}) or {}
    return (f"CineBuddy · batch and channel · {day} IST\n"
            f"Sent {row.get('sent',0)} · synced {row.get('synced',0)} · duplicates {row.get('duplicates',0)}\n"
            f"Failed attempts {row.get('failed',0)} · held {row.get('held',0)}\n"
            f"Temporary files cleared {row.get('freed',0)/1e9:.2f} GB")


async def monitor(client):
    owner = int(Config.OWNER)
    while True:
        await asyncio.sleep(300)
        try:
            day = datetime.now(IST).date()-timedelta(days=1)
            await asyncio.to_thread(stats.update_one, {"_id":str(datetime.now(IST).date())},
                                    {"$setOnInsert":{"sent":0}}, upsert=True)
            if await asyncio.to_thread(stats.find_one, {"_id":str(day),"reported":{"$ne":True}}):
                sent = await paced_send(owner, client.send_message, owner, await report(day))
                if sent:
                    await asyncio.to_thread(stats.update_one, {"_id":str(day)}, {"$set":{"reported":True}})
            if shutil.disk_usage(".").free < 5_000_000_000:
                await alert(client, "Less than 5 GB free.")
            if os.getenv("TORRENT_SERVICE") == "1" and not getattr(getattr(client,"torrent_service",None),"running",False):
                await alert(client, "Torrent service offline.")
            try:
                await asyncio.wait_for(client.history_reader.get_me(), 12)
            except Exception:
                await alert(client, "Telegram history reader offline.")
            if await asyncio.to_thread(command, "systemctl", "is-failed", "cinebuddy-backup.service") == "failed":
                await alert(client, "Backup failed. Check the backup service.")
        except Exception:
            log.warning("Health monitor cycle incomplete.")
