"""Stage a bounded, seekable local input for manual subtitle previews."""
import json
import math

from helpers.subtitle_preview import CHUNK_SIZE, PREVIEW_SECONDS, PreviewStreamError, media_command

# Matroska IDs used to find the first video track's keyframe index.
SEGMENT, SEEK_HEAD, CUES, CLUSTER = 0x18538067, 0x114D9B74, 0x1C53BB6B, 0x1F43B675


def element(data, offset):
    """Read an EBML ID and size, keeping offsets relative to the supplied buffer."""
    def vint(pos, maximum, strip):
        width = 9 - data[pos].bit_length()
        if width > maximum or pos + width > len(data):
            raise ValueError("Invalid EBML integer")
        value = int.from_bytes(data[pos:pos + width], "big")
        if strip:
            value &= (1 << (7 * width)) - 1
        return value, pos + width

    tag, pos = vint(offset, 4, False)
    length, pos = vint(pos, 8, True)
    return tag, pos, pos + length


def children(data, offset=0):
    while offset < len(data):
        tag, pos, offset = element(data, offset)
        if offset > len(data):
            break
        yield tag, data[pos:offset]


def number(data):
    if not 1 <= len(data) <= 8:
        raise ValueError("Invalid Matroska number")
    return int.from_bytes(data, "big")


def index_location(header):
    offset = 0
    while True:
        tag, base, offset = element(header, offset)
        if tag == SEGMENT:
            break
    scale, track, cues = 1_000_000, None, None
    for tag, body in children(header, base):
        if tag == CLUSTER:
            break
        if tag == SEEK_HEAD:
            for kind, entry in children(body):
                if kind == 0x4DBB:
                    fields = dict(children(entry))
                    if number(fields[0x53AB]) == CUES:
                        cues = base + number(fields[0x53AC])
        elif tag == 0x1549A966:  # Info
            for kind, value in children(body):
                if kind == 0x2AD7B1:
                    scale = number(value)
        elif tag == 0x1654AE6B:  # Tracks
            for kind, entry in children(body):
                if kind == 0xAE and track is None:
                    fields = dict(children(entry))
                    if number(fields[0x83]) == 1:
                        track = number(fields[0xD7])
    return base, cues, track, scale


async def keyframe_offset(staged, header, start):
    base, pos, track, scale = index_location(header)
    if pos is None or not track or not scale:
        return 0
    await staged.fill(pos, min(pos + 12, staged.video.size))
    with staged.path.open("rb") as file:
        file.seek(pos)
        tag, begin, end = element(file.read(12), 0)
    if tag != CUES or end > 4 * CHUNK_SIZE:
        return 0
    await staged.fill(pos, pos + end)
    with staged.path.open("rb") as file:
        file.seek(pos + begin)
        cues = file.read(end - begin)
    selected = 0
    for tag, point in children(cues):
        if tag != 0xBB:
            continue
        fields = list(children(point))
        if number(dict(fields)[0xB3]) * scale > start * 1_000_000:
            break
        for kind, value in fields:
            if kind == 0xB7:
                location = dict(children(value))
                if number(location[0xF7]) == track:
                    selected = base + number(location[0xF1])
    return selected


class LocalPreview:
    """Populate original byte offsets. Only PartialVideo.chunk may fetch video data."""

    def __init__(self, video, path):
        self.video = video
        self.path = path
        self.loaded = set()

    async def fill(self, begin, end):
        if not 0 <= begin < end <= self.video.size:
            raise PreviewStreamError("Invalid video index range.")
        for index in range(begin // CHUNK_SIZE, (end - 1) // CHUNK_SIZE + 1):
            if index in self.loaded:
                continue
            data = await self.video.chunk(index)
            with self.path.open("r+b") as out:
                out.seek(index * CHUNK_SIZE)
                out.write(data)
            self.loaded.add(index)

    async def packets(self, stream, interval, entries, *options):
        raw = await media_command(
            "ffprobe", "-v", "quiet", "-protocol_whitelist", "file", *options,
            "-read_intervals", interval, "-select_streams", stream,
            "-show_entries", f"packet={entries}", "-of", "json", str(self.path), timeout=15,
        )
        return json.loads(raw).get("packets", [])

    async def mp4(self, start, end, audio_index):
        # MP4 sample tables give exact byte ranges even with an empty mdat.
        # Disable bitstream parsing until the corresponding packets are present.
        for stream in ("v:0", "a:0" if audio_index is None else str(audio_index)):
            packets = await self.packets(stream, f"{start}%{end + 0.5}", "pos,size",
                                         "-fflags", "+noparse+nofillin")
            if not packets and stream == "v:0":
                raise PreviewStreamError("The MP4 index has no video here.")
            needed = set()
            for packet in packets:
                pos, length = int(packet["pos"]), int(packet["size"])
                if pos < 0 or length <= 0 or pos + length > self.video.size:
                    raise PreviewStreamError("Invalid MP4 packet range.")
                needed.update(range(pos // CHUNK_SIZE, (pos + length - 1) // CHUNK_SIZE + 1))
            for i in sorted(needed):
                await self.fill(i * CHUNK_SIZE, min((i + 1) * CHUNK_SIZE, self.video.size))

    async def contiguous(self, header, start_ms, end, duration):
        offset = 0
        if start_ms and header.startswith(b"\x1aE\xdf\xa3"):
            try:
                offset = await keyframe_offset(self, header, start_ms)
            except PreviewStreamError:
                raise
            except (IndexError, KeyError, ValueError):
                if not self.video.current():
                    raise
                offset = 0
        start = start_ms / 1000
        # Files without usable cues can still be previewed from a bounded prefix.
        span = end - (start if offset else 0)
        estimate = math.ceil(self.video.size * span * 1000 / duration) if duration else 2 * CHUNK_SIZE
        cursor = offset
        step = max(CHUNK_SIZE, min(estimate, 8 * CHUNK_SIZE))
        while cursor < self.video.size:
            stop = min(self.video.size, cursor + step)
            await self.fill(cursor, stop)
            packets = await self.packets("v:0", f"{start}%{end + 0.2}", "pts_time")
            times = [float(p["pts_time"]) for p in packets if "pts_time" in p]
            if times and min(times) <= start + 0.5 and max(times) >= end - 0.15:
                return
            if not self.video.current():
                raise ValueError("Queue changed.")
            cursor = stop
            step = min(4 * CHUNK_SIZE, step * 2)
        raise PreviewStreamError("The video segment is incomplete.")

    async def prepare(self, start_ms, duration, audio_index=None, seconds=PREVIEW_SECONDS):
        end = (start_ms + seconds * 1000) / 1000
        if duration:
            end = min(end, duration / 1000)
        with self.path.open("wb") as out:
            out.truncate(self.video.size)  # sparse file, no allocation for omitted ranges
        for i in self.video.header_chunks:
            await self.fill(i * CHUNK_SIZE, min((i + 1) * CHUNK_SIZE, self.video.size))
        with self.path.open("rb") as inp:
            header = inp.read(len(self.video.header_chunks) * CHUNK_SIZE)
        try:
            if header[4:8] == b"ftyp":
                await self.mp4(start_ms / 1000, end, audio_index)
            else:
                await self.contiguous(header, start_ms, end, duration)
        except PreviewStreamError:
            raise
        except (KeyError, IndexError, TimeoutError, ValueError) as exc:
            if not self.video.current():
                raise
            raise PreviewStreamError("Could not prepare a local video segment.") from exc
        if not self.video.current():
            raise ValueError("Queue changed.")
        return str(self.path)
