"""Bounded Telegram reads for private subtitle review. Only approved jobs fill gaps."""
import asyncio
import json
import logging
import tempfile
from contextlib import aclosing
from pathlib import Path
from weakref import WeakValueDictionary

from pyrogram.errors import FloodWait, RPCError

from helpers.subtitle_preview import CHUNK_SIZE, PREVIEW_BUDGET, PREVIEW_SECONDS, PreviewStreamError, media_command, preview_video_source
from helpers.local_preview import LocalPreview

logger = logging.getLogger(__name__)
_locks = WeakValueDictionary()


class NeedsApproval(PreviewStreamError):
    """The requested operation cannot be completed within the partial budget."""


class PartialVideo:
    def __init__(self, client, movie, target, current):
        self.blocked = None
        self.retry_after = 0
        self.client = client
        self.movie = movie
        self.current = current
        self.size = (movie.video or movie.document).file_size
        self.count = (self.size + CHUNK_SIZE - 1) // CHUNK_SIZE
        self.folder = target.with_suffix(f".{self.size}.parts")
        self.lock = _locks.setdefault(self.folder, asyncio.Lock())
        self.limit = min(self.count - 1, PREVIEW_BUDGET // CHUNK_SIZE)

    def length(self, index):
        return min(CHUNK_SIZE, self.size - index * CHUNK_SIZE)

    async def stream_media(self, movie, *, offset, limit):
        """Loopback retries share the same cache, cancellation and unique chunk cap."""
        if movie is not self.movie:
            raise ValueError("Video changed.")
        for index in range(offset, offset + limit):
            yield await self.chunk(index)

    async def chunk(self, index):
        async with self.lock:
            if not self.current():
                raise ValueError("Queue changed.")
            if not 0 <= index < self.count:
                raise NeedsApproval("Invalid video range.")
            path = self.folder / str(index)
            if path.is_file() and path.stat().st_size == self.length(index):
                return path.read_bytes()
            # Count cached chunks across retries, seeks and concurrent requests.
            # Even the final short chunk counts, so a partial pass cannot finish the file.
            if sum(1 for p in self.folder.glob("*") if p.name.isdecimal()) >= self.limit:
                self.blocked = NeedsApproval("Partial read limit reached.")
                raise self.blocked
            if self.blocked and asyncio.get_running_loop().time() < self.retry_after:
                raise self.blocked
            self.blocked = None
            for attempt in range(2):
                try:
                    async with asyncio.timeout(25), aclosing(
                        self.client.stream_media(self.movie, offset=index, limit=1)
                    ) as stream:
                        data = await anext(stream)
                    if len(data) != self.length(index):
                        raise EOFError
                    break
                except FloodWait as exc:
                    self.retry_after = asyncio.get_running_loop().time() + max(1, exc.value)
                    self.blocked = ValueError(f"Telegram rate limit. Retry in {exc.value} seconds.")
                    raise self.blocked from exc
                except (StopAsyncIteration, EOFError, RPCError, OSError) as exc:
                    if attempt:
                        raise NeedsApproval("Telegram could not supply a video range.") from exc
                    if not self.current():
                        raise ValueError("Queue changed.") from exc
                    await asyncio.sleep(1)
                    if not self.current():
                        raise ValueError("Queue changed.") from exc
            if not self.current():
                raise ValueError("Queue changed.")
            self.folder.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(dir=self.folder, delete=False) as part:
                part.write(data)
            Path(part.name).replace(path)
            return data

    async def stage_preview(self, path, start, duration, audio_index=None, seconds=PREVIEW_SECONDS):
        return await LocalPreview(self, path).prepare(start, duration, audio_index, seconds)

    async def inspect(self):
        """Probe a prefix, or skip MP4 media atoms and read the actual moov range."""
        with tempfile.TemporaryDirectory(prefix="cb-probe-") as directory:
            path = Path(directory) / "header"
            first = await self.chunk(0)
            path.write_bytes(first)
            if first[4:8] == b"ftyp":
                try:
                    self.header_chunks = await self._mp4_header(path)
                    return await self._probe(path)
                except NeedsApproval:
                    if self.blocked or not self.current():
                        raise
                    # Some MP4 layouts are readable by the demuxer but not our atom walker.
                    self.header_chunks = [0]
                    async with preview_video_source(self, self.movie) as stream:
                        info = await self._probe(stream, streaming=True)
                    if self.blocked:
                        raise self.blocked
                    return info
            for index in range(min(8, self.limit)):
                if index:
                    data = await self.chunk(index)
                    with path.open("ab") as out:
                        out.write(data)
                # A truncated Tracks element can look like a valid but incomplete stream list.
                if first.startswith(b"\x1aE\xdf\xa3") and b"\x1fC\xb6u" not in path.read_bytes():
                    continue
                self.header_chunks = range(index + 1)
                try:
                    return await self._probe(path)
                except NeedsApproval:
                    continue
            raise NeedsApproval("Could not identify tracks from the video header.")

    async def _mp4_header(self, path):
        # Keep original offsets in a sparse temporary file. Never probe a partial moov.
        loaded = {0}

        async def fetch(start, end):
            for index in range(start // CHUNK_SIZE, (end - 1) // CHUNK_SIZE + 1):
                if index not in loaded:
                    if len(loaded) >= 16:
                        raise NeedsApproval("MP4 metadata exceeds the scan limit.")
                    data = await self.chunk(index)
                    with path.open("r+b") as out:
                        out.seek(index * CHUNK_SIZE)
                        out.write(data)
                    loaded.add(index)

        offset = 0
        for _ in range(128):
            if offset + 8 > self.size:
                break
            await fetch(offset, min(offset + 16, self.size))
            with path.open("rb") as inp:
                inp.seek(offset)
                header = inp.read(16)
            length = int.from_bytes(header[:4], "big")
            if length == 1:
                length = int.from_bytes(header[8:16], "big")
            if length < 8 or offset + length > self.size:
                break
            if header[4:8] == b"moov":
                await fetch(offset, offset + length)
                return sorted(loaded)
            offset += length
        raise NeedsApproval("Could not locate the MP4 track table.")

    @staticmethod
    async def _probe(path, *, streaming=False):
        options = ["-protocol_whitelist", "http,tcp", "-f", "mov"] if streaming else ["-protocol_whitelist", "file"]
        try:
            raw = await media_command(
                "ffprobe", "-v", "error", *options, "-show_entries",
                "stream=index,codec_type,codec_name,channels,channel_layout,bit_rate,width,height,avg_frame_rate,r_frame_rate:"
                "stream_tags=title,language,BPS:stream_disposition=default:format=duration",
                "-of", "json", str(path), timeout=12,
            )
            info = json.loads(raw)
            streams = info.get("streams", [])
            if any(s.get("codec_type") == "video" for s in streams):
                info["source_streams"] = streams
                info["streams"] = [{"index": s["index"], "tags": s.get("tags", {})}
                                   for s in streams if s.get("codec_type") == "subtitle"]
                return info
        except (ValueError, TimeoutError) as exc:
            raise NeedsApproval("Incomplete video metadata.") from exc
        raise NeedsApproval("No readable video track in the partial data.")

    async def download_media(self, source, *, file_name, progress=None, progress_args=()):
        """Called by verified_download only after explicit download or mux approval."""
        if not self.current():
            raise asyncio.CancelledError
        if not self.folder.is_dir():
            return await self.client.download_media(source, file_name=file_name, progress=progress,
                                                    progress_args=progress_args)
        parts = {int(p.name): p for p in self.folder.iterdir() if p.name.isdecimal()}
        try:
            with open(file_name, "wb") as out:
                index = 0
                while index < self.count:
                    if not self.current():
                        raise asyncio.CancelledError
                    if index in parts:
                        data = parts[index].read_bytes()
                        if len(data) != self.length(index):
                            raise EOFError
                        out.write(data)
                        index += 1
                        if progress:
                            await progress(out.tell(), self.size, *progress_args)
                        continue
                    end = min((i for i in parts if i > index), default=self.count)
                    async with aclosing(self.client.stream_media(self.movie, offset=index, limit=end - index)) as stream:
                        while index < end:
                            if not self.current():
                                raise asyncio.CancelledError
                            async with asyncio.timeout(45):
                                data = await anext(stream)
                            if len(data) != self.length(index):
                                raise EOFError
                            out.write(data)
                            index += 1
                            if progress:
                                await progress(out.tell(), self.size, *progress_args)
            return file_name
        except FloodWait:
            raise
        except (StopAsyncIteration, EOFError, RPCError, TimeoutError, ConnectionError, FileNotFoundError):
            if not self.current():
                raise asyncio.CancelledError
            logger.warning("Range completion failed. Retrying the approved download with Telegram.")
            return await self.client.download_media(source, file_name=file_name, progress=progress,
                                                    progress_args=progress_args)
