"""Subtitle discovery and export. Stream indices are absolute FFmpeg indices."""
import re
from dataclasses import dataclass
from pathlib import Path

from helpers.output_name import output_name, RELEASE_DETAILS, MEDIA_SUFFIXES
from helpers.subtitle_preview import media_command, TIMING
from helpers.track_manager import LANGUAGES, CODECS

IMAGE = {"hdmv_pgs_subtitle", "dvd_subtitle", "dvb_subtitle", "xsub"}
ORIGINAL = {"ass": "ass", "ssa": "ass", "subrip": "srt", "webvtt": "vtt",
            "mov_text": "mp4", "hdmv_pgs_subtitle": "sup"}


@dataclass
class Subtitle:
    index: int
    codec: str
    language: str
    stem: str

    @property
    def label(self):
        codec = "MOV_TEXT" if self.codec == "mov_text" else CODECS.get(self.codec, self.codec.upper())
        return f"#{self.index} · {self.language} · {codec}"

    def filename(self, original=False):
        ext = ORIGINAL.get(self.codec, "mks") if original else "srt"
        return output_name(self.stem, ext)


def rename(tracks, track, text):
    stem = re.sub(r"(?i)\.(srt|ass|ssa|vtt|mks|sup|mp4)$", "", text.strip())
    stem = output_name(stem, "srt")[:-4]
    if any(t is not track and t.stem.casefold() == stem.casefold() for t in tracks):
        raise ValueError("That name belongs to another track.")
    track.stem = stem


def catalog(streams, name):
    base = MEDIA_SUFFIXES.sub("", name or "Video")
    base = re.sub(r"^(?:\[[^\]]+\]|@\w+)[ ._-]*", "", base)
    detail = RELEASE_DETAILS.search(base)
    base = re.sub(r"[ ._]+", ".", base[:detail.start()] if detail else base).strip(".-")
    base = base.encode()[:160].decode(errors="ignore") or "Video"
    tracks = []
    for stream in streams:
        if stream.get("codec_type") != "subtitle":
            continue
        code = (stream.get("tags", {}).get("language") or "und").lower()
        lang = LANGUAGES.get(code, code.upper() if re.fullmatch("[a-z]{2,3}", code) else "Unknown")
        index = stream["index"]
        stem = f"{base}.{lang}"
        if any(t.stem == stem for t in tracks):
            stem += f".{index}"
        tracks.append(Subtitle(index, stream.get("codec_name", "unknown"), lang, stem))
    return tracks


def first_lines(path):
    lines = []
    with open(path, encoding="utf-8-sig") as source:
        inside = False
        for line in source:
            line = line.strip()
            if not line:
                inside = False
            elif TIMING.fullmatch(line):
                inside = True
            elif inside:
                lines.append(line[:240])
                if len(lines) == 5:
                    break
    if not lines:
        raise ValueError("No readable subtitle cues found.")
    return "\n".join(lines)


async def export(source, folder, track, *, original=False, preview=False):
    if not original and track.codec in IMAGE:
        raise ValueError("Image subtitle needs OCR. Choose Original.")
    path = Path(folder) / track.filename(original)
    args = ["ffmpeg", "-nostdin", "-v", "error", "-protocol_whitelist", "file",
            "-i", str(source), "-map", f"0:{track.index}", "-map_metadata", "-1",
            "-map_chapters", "-1", "-c:s", "copy" if original else "srt"]
    if path.suffix == ".mks":
        args += ["-f", "matroska"]
    if not preview:
        args += ["-xerror"]
    if preview:
        args += ["-frames:s", "5"]
    await media_command(*args, "-y", str(path), timeout=45 if preview else 300)
    if not path.is_file() or not path.stat().st_size:
        raise ValueError("Empty subtitle track.")
    if path.suffix == ".srt":
        first_lines(path)
    return path
