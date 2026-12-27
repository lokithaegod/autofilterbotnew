"""Aria2 downloads and expiring HTTP delivery for approved Telegram users."""

import asyncio
import base64
import fcntl
import hashlib
import json
import os
import re
import secrets
import shutil
import time
import sys
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from urllib.parse import parse_qs, urlsplit


LINK_LIFETIME = 24 * 60 * 60
FALLBACK_DELAY = 30
METADATA_TIMEOUT = 180
METADATA_QUEUE_TIMEOUT = 300
MAX_METADATA = 4 * 1024 * 1024
PART_SIZE = 1_900_000_000


class TorrentError(Exception):
    pass


class MetadataExpired(TorrentError):
    """An active lookup ran out of time. Retrying is safe after cleanup."""


@dataclass
class Torrent:
    name: str
    digest: str
    data: bytes
    files: list


def parse_torrent(data):
    import libtorrent as lt

    if not data or len(data) > MAX_METADATA:
        raise TorrentError("Torrent metadata exceeds the 4 MiB limit.")
    try:
        metadata = lt.bdecode(data)
        info = metadata[b"info"]
        if not info.get(b"pieces"):
            raise TorrentError("Aria2 requires a torrent with a BitTorrent v1 info hash.")
        if b"symlink path" in info or b"l" in info.get(b"attr", b"") or any(
            b"symlink path" in item or b"l" in item.get(b"attr", b"")
            for item in info.get(b"files", [])
        ):
            raise TorrentError("Torrents containing symbolic links are unsupported.")
        # Preserve the info dictionary while stripping untrusted tracker and web-seed URLs.
        clean = lt.bencode({b"info": info})
        for components in ([info[b"name"]], *(item[b"path"] for item in info.get(b"files", []))):
            if any(
                not isinstance(part, bytes) or part in (b"", b".", b"..")
                or any(separator in part for separator in (b"/", bytes([92]), bytes([0])))
                for part in components
            ):
                raise TorrentError("The torrent contains an unsafe file path.")
        # Reject conflicting UTF-8 overrides so both parsers see the same paths.
        if b"name.utf-8" in info or any(b"path.utf-8" in item for item in info.get(b"files", [])):
            for item in info.get(b"files", []):
                if item.get(b"path.utf-8", item[b"path"]) != item[b"path"]:
                    raise TorrentError("The torrent contains conflicting file paths.")
            if info.get(b"name.utf-8", info[b"name"]) != info[b"name"]:
                raise TorrentError("The torrent contains conflicting names.")
        torrent = lt.torrent_info(clean)
        files = []
        for index in range(torrent.num_files()):
            path = torrent.files().file_path(index)
            relative = PurePosixPath(path)
            if relative.is_absolute() or ".." in relative.parts or "\\" in path or not relative.name:
                raise TorrentError("The torrent contains an unsafe file path.")
            files.append((path, torrent.files().file_size(index)))
        if not files or len(files) > 2000 or len({path for path, _ in files}) != len(files):
            raise TorrentError("The torrent must have 1–2,000 files with unique paths.")
        return Torrent(torrent.name(), str(torrent.info_hashes().v1), clean, files)
    except TorrentError:
        raise
    except (RuntimeError, TypeError, KeyError, AttributeError, ValueError) as exc:
        raise TorrentError("Invalid .torrent metadata.") from exc


def normalize_magnet(value):
    try:
        parsed = urlsplit(value)
        hashes = parse_qs(parsed.query).get("xt", [])
    except ValueError as exc:
        raise TorrentError("Invalid magnet link.") from exc
    for item in hashes if parsed.scheme == "magnet" else []:
        if re.fullmatch(r"urn:btih:(?:[0-9a-f]{40}|[a-z2-7]{32})", item, re.I):
            digest = item.split(":")[-1]
            if len(digest) == 32:
                digest = base64.b32decode(digest.upper()).hex()
            return f"magnet:?xt=urn:btih:{digest.lower()}"
    raise TorrentError("Send a magnet link with a BitTorrent v1 info hash.")


def safe_file(root, relative):
    candidate = root / relative
    resolved = candidate.resolve()
    if resolved != candidate.absolute() or not resolved.is_relative_to(root) or not resolved.is_file():
        raise TorrentError("Downloaded file is missing or unsafe.")
    return resolved


def write_part(source, destination, offset, limit):
    with source.open("rb") as original, destination.open("wb") as part:
        original.seek(offset)
        while limit:
            data = original.read(min(limit, 1024 * 1024))
            if not data:
                raise TorrentError("Downloaded file ended unexpectedly.")
            part.write(data)
            limit -= len(data)


class TorrentService:
    def __init__(self):
        self.root = Path(os.environ.get("TORRENT_DATA_DIR", "torrent-data")).resolve()
        self.public_url = os.environ.get("TORRENT_PUBLIC_URL", "").rstrip("/")
        self.http_port = int(os.environ.get("TORRENT_HTTP_PORT", "8765"))
        self.rpc_port = int(os.environ.get("TORRENT_RPC_PORT", "8766"))
        self.peer_port = int(os.environ.get("TORRENT_PEER_PORT", "6881"))
        self.limit = max(1, int(os.environ.get("TORRENT_CONCURRENT", "2")))
        self.max_bytes = int(os.environ.get("TORRENT_MAX_BYTES", str(30 * 1024**3)))
        self.storage = int(os.environ.get("TORRENT_STORAGE_BYTES", str(100 * 1024**3)))
        self.reserve = int(os.environ.get("TORRENT_DISK_RESERVE_BYTES", str(10 * 1024**3)))
        self.trackers = os.environ.get("TORRENT_TRUSTED_TRACKERS", "")
        self.secret = secrets.token_urlsafe(32)
        self.resolvers = asyncio.Semaphore(1)
        self.metadata_cache = {}
        self.entries = {}
        self.tokens = {}
        self.active = {}
        self.readers = {}
        self.running = False
        self.process = None
        self.http = None
        self.runner = None
        self.lock = None

    async def start(self):
        from aiohttp import ClientSession, ClientTimeout, web

        if self.public_url:
            public = urlsplit(self.public_url)
            if public.scheme != "https" or not public.hostname or public.username or public.query or public.fragment or public.path:
                raise TorrentError("TORRENT_PUBLIC_URL must be an HTTPS origin.")
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        if self.root.stat().st_mode & 0o077:
            raise TorrentError("The torrent data directory must have mode 0700.")
        self.lock = (self.root / ".service-lock").open("a")
        try:
            fcntl.flock(self.lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise TorrentError("The torrent directory is already in use.") from exc
        rpc_config = self.root / ".aria2.conf"
        rpc_config.unlink(missing_ok=True)
        fd = os.open(rpc_config, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        with os.fdopen(fd, "w") as config:
            config.write(f"rpc-secret={self.secret}\n")
        self.process = await asyncio.create_subprocess_exec(
            "aria2c", f"--conf-path={rpc_config}", "--enable-rpc",
            f"--rpc-listen-port={self.rpc_port}", "--rpc-listen-all=false",
            f"--listen-port={self.peer_port}", f"--dht-listen-port={self.peer_port}",
            f"--dht-file-path={self.root / 'dht.dat'}",
            "--enable-dht=true", "--enable-dht6=false", "--bt-enable-lpd=false",
            "--bt-max-peers=55", "--bt-request-peer-speed-limit=1M", "--seed-time=0", "--file-allocation=none",
            "--check-integrity=true", "--disk-cache=32M", "--max-overall-upload-limit=1M",
            "--allow-overwrite=false", "--auto-file-renaming=false",
            # Payload transfers remain capped by allocate(). Leave room for metadata.
            f"--max-concurrent-downloads={self.limit + 1}", f"--stop-with-process={os.getpid()}",
            stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL,
        )
        self.http = ClientSession(timeout=ClientTimeout(total=8), trust_env=False)
        for _ in range(50):
            if self.process.returncode is not None:
                raise TorrentError("Aria2 could not start.")
            try:
                await self.rpc("getVersion")
                break
            except (TorrentError, OSError, asyncio.TimeoutError):
                await asyncio.sleep(0.1)
        else:
            raise TorrentError("Aria2 RPC could not start.")
        await self.cleanup(recover=True)
        if self.public_url:
            app = web.Application()
            app.router.add_get("/torrent-download/{token}", self.serve)
            self.runner = web.AppRunner(app, access_log=None)
            await self.runner.setup()
            await web.TCPSite(self.runner, "127.0.0.1", self.http_port).start()
        self.running = True

    async def close(self):
        self.running = False
        if self.runner:
            await self.runner.cleanup()
        if self.process and self.process.returncode is None:
            self.process.terminate()
            try:
                await asyncio.wait_for(self.process.wait(), 5)
            except asyncio.TimeoutError:
                self.process.kill()
                await self.process.wait()
        if self.http:
            await self.http.close()
        if self.lock:
            self.lock.close()

    async def rpc(self, method, *params):
        url = f"http://127.0.0.1:{self.rpc_port}/jsonrpc"
        async with self.http.post(url, json={
            "jsonrpc": "2.0", "id": "torrent", "method": f"aria2.{method}",
            "params": [f"token:{self.secret}", *params],
        }) as response:
            data = await response.json(content_type=None)
        if "result" not in data:
            raise TorrentError("Aria2 could not perform the requested operation.")
        return data["result"]

    async def add(self, method, *args, options):
        gid = secrets.token_hex(8)
        request = asyncio.create_task(self.rpc(method, *args, {**options, "gid": gid}))
        try:
            return await asyncio.shield(request)
        except asyncio.CancelledError:
            with suppress(TorrentError, OSError, asyncio.TimeoutError):
                await request
            await self.remove(gid)
            raise

    async def remove(self, gid):
        with suppress(TorrentError):
            await self.rpc("forceRemove", gid)
        with suppress(TorrentError):
            await self.rpc("removeDownloadResult", gid)

    def options(self, folder):
        return {"dir": str(folder), "bt-tracker": self.trackers, "seed-time": "0"}

    def expire_metadata(self):
        now = time.monotonic()
        for key, (expires, _) in list(self.metadata_cache.items()):
            if expires <= now:
                del self.metadata_cache[key]

    async def metadata(self, magnet, folder, progress=None, *, owner=None):
        uri = normalize_magnet(magnet)
        cache_key = (owner, uri)
        self.expire_metadata()
        if owner is not None and cache_key in self.metadata_cache:
            # Peer counts from the earlier lookup would now be stale.
            return self.metadata_cache[cache_key][1], None
        try:
            return await self._lookup(uri, folder, progress, cache_key, 1)
        except MetadataExpired:
            # Do not reuse a partially written .torrent from a timed-out lookup.
            retry = folder / "retry"
            retry.mkdir(mode=0o700)
            try:
                return await self._lookup(uri, retry, progress, cache_key, 2)
            except MetadataExpired as exc:
                raise TorrentError(
                    "No metadata after two 3-minute lookups. Send a .torrent file or retry later."
                ) from exc

    async def tell_status(self, gid, fields):
        from aiohttp import ClientConnectionError

        # Retrying a read avoids losing a transfer after a brief local RPC failure.
        for attempt in range(3):
            try:
                return await self.rpc("tellStatus", gid, fields)
            except (TimeoutError, ConnectionError, ClientConnectionError) as exc:
                if attempt == 2:
                    raise TorrentError("Aria2 status request failed after three attempts.") from exc
                await asyncio.sleep(1 + attempt)

    def remember(self, uri, torrent, cache_key):
        owner, _ = cache_key
        if uri != "magnet:?xt=urn:btih:" + torrent.digest:
            raise TorrentError("Magnet metadata does not match the requested info hash.")
        if owner is not None:
            # Only verified, sanitized metadata. Bound entries and total bytes.
            self.metadata_cache[cache_key] = (time.monotonic() + 600, torrent)
            while (len(self.metadata_cache) > 8 or
                   sum(len(t.data) for _, t in self.metadata_cache.values()) > 8 * 1024**2):
                del self.metadata_cache[next(iter(self.metadata_cache))]

    async def fallback(self, uri, folder):
        async with self.resolvers:
            workspace = folder / "metadata-only"
            workspace.mkdir(mode=0o700)
            proc = await asyncio.create_subprocess_exec(
                sys.executable, "-I", str(Path(__file__).with_name("magnet_resolver.py").resolve()),
                stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL, env={"PATH": os.defpath}, cwd=workspace)
            try:
                trackers = [t.strip() for t in self.trackers.split(",") if t.strip()]
                request = json.dumps([uri, trackers, str(workspace.resolve())]).encode()
                data, _ = await proc.communicate(request)
                if data:
                    return await asyncio.to_thread(parse_torrent, data)
            finally:
                if proc.returncode is None:
                    with suppress(ProcessLookupError):
                        proc.kill()
                    await proc.wait()

    async def _lookup(self, uri, folder, progress, cache_key, attempt):
        fallback = None
        gid = await self.add("addUri", [uri], options={
            **self.options(folder), "bt-metadata-only": "true", "bt-save-metadata": "true",
            "follow-torrent": "false",
        })
        try:
            started = time.monotonic()
            next_update = started
            active_since = None
            async with asyncio.timeout(METADATA_QUEUE_TIMEOUT) as deadline:
                while True:
                    status = await self.tell_status(gid, ["status", "numSeeders", "connections"])
                    if status["status"] == "complete":
                        files = list(folder.glob("*.torrent"))
                        if len(files) != 1:
                            raise TorrentError("Aria2 did not return torrent metadata.")
                        if files[0].stat().st_size > MAX_METADATA:
                            raise TorrentError("Magnet metadata exceeds the 4 MiB limit.")
                        torrent = await asyncio.to_thread(parse_torrent, files[0].read_bytes())
                        self.remember(uri, torrent, cache_key)
                        return torrent, peer_counts(status)
                    if status["status"] in {"error", "removed"}:
                        raise TorrentError("Aria2 could not retrieve metadata. Try sending the .torrent file.")
                    now = time.monotonic()
                    if active_since is None and status["status"] == "active":
                        active_since = now
                        deadline.reschedule(asyncio.get_running_loop().time() + METADATA_TIMEOUT)
                    if active_since is not None and now-active_since >= FALLBACK_DELAY:
                        if fallback is None:
                            fallback = asyncio.create_task(self.fallback(uri, folder))
                            next_update = now
                        elif fallback.done():
                            # A missing or incompatible binding leaves aria2 running.
                            with suppress(Exception):
                                candidate = fallback.result()
                                if candidate:
                                    self.remember(uri, candidate, cache_key)
                                    return candidate, None
                    if progress and now >= next_update:
                        next_update = now + 15
                        state = {
                            "waiting": "Queued in aria2",
                            "paused": "Paused in aria2",
                        }.get(status["status"], "Waiting for magnet metadata")
                        queued = active_since is None
                        elapsed = int(now - (started if queued else active_since))
                        budget = METADATA_QUEUE_TIMEOUT if queued else METADATA_TIMEOUT
                        trackers = sum(bool(t.strip()) for t in self.trackers.split(","))
                        text = (f"{state} · {elapsed}s of {budget}s · Attempt {attempt}/2\n"
                                f"Peer connections · {int(status.get('connections') or 0)}\n"
                                f"Trusted trackers configured · {trackers}")
                        if fallback and not fallback.done():
                            text += "\nTrying libtorrent metadata alongside aria2"
                        # Telegram edits must never abort a healthy metadata fetch.
                        with suppress(Exception):
                            async with asyncio.timeout(5):
                                await progress(text)
                    await asyncio.sleep(2)
        except TimeoutError as exc:
            if active_since is None:
                raise TorrentError("Aria2 queue stayed busy for 5 minutes. Try again later.") from exc
            raise MetadataExpired() from exc
        finally:
            if fallback:
                fallback.cancel()
                await asyncio.gather(fallback, return_exceptions=True)
            await self.remove(gid)

    def allocate(self, owner, torrent, indexes, extra):
        size = sum(torrent.files[i][1] for i in indexes)
        if size > self.max_bytes:
            raise TorrentError("Selection exceeds the configured task size limit.")
        block = torrent.digest
        if block in self.active:
            raise TorrentError("This torrent already has an active transfer.")
        if len(self.active) >= self.limit:
            raise TorrentError("All transfer slots are busy. Try again later.")
        cached = next((entry for entry in self.entries.values()
                       if getattr(torrent, "etag", True) and entry["owner"] == owner
                       and entry["digest"] == block
                       and entry["expires"] > time.time()
                       and set(map(str, indexes)) <= entry["files"].keys()), None)
        reserved = sum(self.active.values())
        used = sum(entry["size"] for entry in self.entries.values())
        required = (0 if cached else size) + extra
        if required + reserved > shutil.disk_usage(self.root).free - self.reserve or used + reserved + required > self.storage:
            raise TorrentError("There is insufficient reserved storage for the selected files.")
        self.active[block] = required
        return cached

    async def sending_peers(self, gid):
        # Never publish or persist peer addresses. Diagnostics are optional.
        try:
            async with asyncio.timeout(2):
                peers = await self.rpc("getPeers", gid)
                return sum(int(peer.get("downloadSpeed") or 0) > 0 for peer in peers)
        except Exception:
            return None

    async def download(self, torrent, indexes, folder, progress):
        folder.mkdir(mode=0o700)
        gid = await self.add("addTorrent", base64.b64encode(torrent.data).decode(), [], options={
            **self.options(folder), "select-file": ",".join(str(index + 1) for index in indexes),
        })
        try:
            started = last_data = next_report = time.monotonic()
            previous = 0
            refreshes = 0
            paused_for_refresh = False
            async with asyncio.timeout(12 * 3600):
                while True:
                    status = await self.tell_status(gid, [
                        "status", "numSeeders", "connections", "completedLength", "totalLength", "downloadSpeed",
                    ])
                    now = time.monotonic()
                    done = int(status.get("completedLength") or 0)
                    state = status["status"]
                    if done > previous or int(status.get("downloadSpeed") or 0) or state != "active":
                        last_data = now
                    previous = done
                    if paused_for_refresh and state == "paused":
                        await self.rpc("unpause", gid)
                        paused_for_refresh = False
                    if state == "active" and now-last_data >= 120 and refreshes < 2 and not paused_for_refresh:
                        # Keep the same GID, output selection and partial pieces.
                        refreshes += 1
                        last_data = now
                        next_report = now
                        try:
                            await self.rpc("pause", gid)
                            paused_for_refresh = True
                        except TorrentError:
                            pass
                    if now >= next_report or state == "complete":
                        next_report = now + 15
                        sending = None
                        if state == "active":
                            sending = await self.sending_peers(gid) if int(status.get("connections") or 0) else 0
                        await progress(dict(status, elapsed=int(now-started), idle=int(now-last_data),
                                            sending=sending, refreshes=refreshes))
                    if status["status"] == "complete":
                        break
                    if status["status"] in {"error", "removed"}:
                        raise TorrentError("Aria2 reported a failed download.")
                    await asyncio.sleep(3)
        finally:
            await self.remove(gid)
        selected = {}
        for position in indexes:
            relative, size = torrent.files[position]
            file = safe_file(folder, relative)
            if file.stat().st_size != size:
                raise TorrentError("A downloaded file has an unexpected size.")
            selected[str(position)] = relative
        return selected

    def retain(self, folder, owner, torrent, selected):
        entry = {
            "folder": folder.name, "owner": owner, "digest": torrent.digest,
            "files": selected, "size": sum(
                max(path.stat().st_size, path.stat().st_blocks * 512)
                for path in (folder / "payload").rglob("*") if path.is_file()
            ),
            "expires": time.time() + LINK_LIFETIME, "links": {},
        }
        self.persist(entry)
        self.entries[folder.name] = entry
        return entry

    def persist(self, entry):
        folder = self.root / entry["folder"]
        temporary = folder / ".manifest.tmp"
        temporary.write_text(json.dumps(entry), encoding="utf-8")
        temporary.replace(folder / ".manifest.json")

    def link(self, entry, index):
        token = secrets.token_urlsafe(32)
        digest = hashlib.sha256(token.encode()).hexdigest()
        now = time.time()
        entry["expires"] = now + LINK_LIFETIME
        entry["links"][digest] = {"index": str(index), "expires": entry["expires"]}
        self.persist(entry)
        self.tokens[digest] = entry
        return f"{self.public_url}/torrent-download/{token}"

    async def serve(self, request):
        from aiohttp import web

        token = request.match_info["token"]
        if not re.fullmatch(r"[A-Za-z0-9_-]{43}", token):
            raise web.HTTPNotFound()
        digest = hashlib.sha256(token.encode()).hexdigest()
        entry = self.tokens.get(digest)
        if not entry or entry["expires"] <= time.time():
            raise web.HTTPNotFound()
        try:
            link = entry["links"][digest]
            if link["expires"] <= time.time():
                raise web.HTTPNotFound()
            relative = entry["files"][link["index"]]
            path = safe_file(self.root / entry["folder"] / "payload", relative)
        except (KeyError, TorrentError) as exc:
            raise web.HTTPNotFound() from exc

        from urllib.parse import quote

        class DownloadResponse(web.FileResponse):
            async def prepare(response, request):
                folder = entry["folder"]
                self.readers[folder] = self.readers.get(folder, 0) + 1
                try:
                    return await super().prepare(request)
                finally:
                    self.readers[folder] -= 1

        return DownloadResponse(path, headers={
            "Content-Disposition": f"attachment; filename*=UTF-8''{quote(path.name, safe='')}",
            "Content-Type": "application/octet-stream", "Cache-Control": "private, no-store",
            "X-Content-Type-Options": "nosniff", "Referrer-Policy": "no-referrer",
        })

    async def cleanup(self, recover=False):
        self.expire_metadata()
        if recover:
            for folder in self.root.iterdir():
                if not re.fullmatch(r"(?:data|work)-[a-f0-9]{24}", folder.name) or not folder.is_dir() or folder.is_symlink():
                    continue
                try:
                    entry = json.loads((folder / ".manifest.json").read_text())
                    if entry["folder"] != folder.name or not isinstance(entry["links"], dict):
                        raise ValueError("Invalid manifest")
                    self.entries[folder.name] = entry
                    self.tokens.update((key, entry) for key in entry["links"])
                except (OSError, ValueError, KeyError, TypeError):
                    await asyncio.to_thread(shutil.rmtree, folder)
        for folder, entry in list(self.entries.items()):
            expired = [key for key, link in entry["links"].items() if link["expires"] <= time.time()]
            for key in expired:
                self.tokens.pop(key, None)
                entry["links"].pop(key, None)
            if expired:
                self.persist(entry)
            if entry["expires"] > time.time() or entry["digest"] in self.active or self.readers.get(folder):
                continue
            for key in entry["links"]:
                self.tokens.pop(key, None)
            await asyncio.to_thread(shutil.rmtree, self.root / folder)
            self.entries.pop(folder, None)
            self.readers.pop(folder, None)


def peer_counts(status):
    seeders = int(status.get("numSeeders", 0))
    return seeders, max(0, int(status.get("connections", 0)) - seeders)


def duration_text(seconds):
    minutes, seconds = divmod(int(seconds), 60)
    hours, minutes = divmod(minutes, 60)
    return (f"{hours}h " if hours else "") + f"{minutes}m {seconds:02d}s"


def progress_text(label, done, total, speed, peers=None):
    fraction = min(1, done / total) if total else 0
    filled = int(10 * fraction)
    eta = "unknown"
    if total and done >= total:
        eta = "0s"
    elif speed and total:
        eta = duration_text((total - done + speed - 1) // speed)
    rate = (f"{speed} B/s" if speed < 1024 else
            f"{speed / 1024:.1f} KiB/s" if speed < 1024**2 else f"{speed / 1024**2:.2f} MiB/s")
    amount = f"{done / 1024**2:.1f} MiB" if done >= 1024**2 or not done else f"{done / 1024:.1f} KiB"
    size = f"{total / 1024**2:.1f} MiB" if total else "unknown"
    text = (
        f"{label}\n{'█' * filled}{'░' * (10 - filled)} {fraction:.1%}\n"
        f"{amount} / {size}\n{rate} · ETA {eta}"
    )
    if peers is not None:
        text += f"\nSeeders {peers[0]} · Other peers {peers[1]}"
    return text


def download_text(name, status, elapsed, idle, sending):
    state = status["status"]
    label = {"waiting": "Queued", "paused": "Paused", "complete": "Downloaded"}.get(state, "Downloading")
    speed = int(status.get("downloadSpeed") or 0)
    peers = peer_counts(status)
    text = progress_text(f"{label} · {name}", int(status.get("completedLength") or 0),
                         int(status.get("totalLength") or 0), speed, peers)
    text += f"\n{sum(peers)} connected"
    if sending is not None:
        text += f" · {sending} sending"
    text += f"\nElapsed {duration_text(elapsed)}"
    if status.get("refreshes"):
        text += f"\nPeer refresh attempts {status['refreshes']}/2"
    if state == "active" and not speed and idle >= 30 and not sending:
        reason = "Looking for peers" if not sum(peers) else "Waiting for peers to send data"
        text += f"\nNo data for {duration_text(idle)} · {reason}"
    return text
