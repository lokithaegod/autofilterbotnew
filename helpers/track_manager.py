"""Track choices shared by the private editor, batch presets and the final mux."""
from dataclasses import dataclass, field, replace
import re

LANGUAGES = {
    "eng": "English", "mal": "Malayalam", "tam": "Tamil", "hin": "Hindi",
    "tel": "Telugu", "kan": "Kannada", "kor": "Korean", "jpn": "Japanese",
    "spa": "Spanish", "fra": "French", "deu": "German", "ita": "Italian",
    "ara": "Arabic", "zho": "Chinese", "por": "Portuguese", "rus": "Russian",
    "ben": "Bengali", "mar": "Marathi", "tha": "Thai", "tur": "Turkish",
    "ind": "Indonesian", "urd": "Urdu", "und": "Unknown",
}
CODECS = {"subrip": "SRT", "mov_text": "SRT", "hdmv_pgs_subtitle": "PGS",
          "dvd_subtitle": "VobSub", "eac3": "EAC3", "truehd": "TrueHD"}


def clean_text(text, limit=100):
    return " ".join(str(text or "").replace("\x00", "").split())[:limit]


def language_code(text):
    code = text.strip().lower()
    for key, name in LANGUAGES.items():
        if code == name.lower():
            return key
    if not re.fullmatch("[a-z]{3}", code):
        raise ValueError("Use a three-letter language code, e.g. eng, mal or tam.")
    return code


@dataclass
class Track:
    source: int
    index: int
    kind: str
    codec: str
    original_language: str
    original_title: str
    channels: int = 0
    layout: str = ""
    bitrate: int = 0
    default: bool = False
    keep: bool = True
    custom: str = ""
    language: str = ""

    @property
    def key(self):
        return f"{self.source}:{self.index}"

    @property
    def signature(self):
        return [self.source, self.kind, self.codec, self.original_language, self.channels]

    @property
    def technical(self):
        codec = CODECS.get(self.codec, self.codec.upper())
        if self.kind == "subtitle":
            return codec
        layout = self.layout.split("(")[0]
        if not re.fullmatch(r"\d+\.\d+", layout):
            layout = {1: "1.0", 2: "2.0"}.get(self.channels, f"{self.channels}ch" if self.channels else "")
        return f"{codec} {layout}".strip()

    @property
    def language_name(self):
        return LANGUAGES.get(self.language, self.language.upper())

    @property
    def title(self):
        return self.custom or f"{self.language_name} {self.technical} | @Cine_budd_y"


@dataclass
class TrackPlan:
    tracks: list[Track] = field(default_factory=list)
    clean: bool = True

    @classmethod
    def build(cls, original, uploads):
        plan = cls()
        for source, info in enumerate([original, *uploads]):
            for s in info["streams"]:
                kind = s["codec_type"]
                if kind not in ("audio", "subtitle") or (source and kind != "subtitle"):
                    continue
                codec = s.get("codec_name")
                if not codec or codec == "unknown":
                    raise ValueError(f"Unidentified {kind} codec on track {s['index']}.")
                tags = s.get("tags", {})
                code = str(tags.get("language") or "und").lower()
                if not re.fullmatch("[a-z]{3}", code):
                    code = "und"
                br = str(s.get("bit_rate") or tags.get("BPS") or 0)
                plan.tracks.append(Track(
                    source, s["index"], kind, codec, code, clean_text(tags.get("title")),
                    s.get("channels", 0), s.get("channel_layout", ""), int(br) if br.isdigit() else 0,
                    bool(s.get("disposition", {}).get("default")), language="mal" if source else code,
                ))
        plan.tracks.sort(key=lambda t: (t.kind != "audio", not t.source))
        for kind in ("audio", "subtitle"):
            group = plan.group(kind)
            if group:
                preferred = next((t for t in group if t.default), group[0]) if kind == "audio" else group[0]
                plan.set_default(preferred)
        return plan

    def group(self, kind, kept=False):
        return [t for t in self.tracks if t.kind == kind and (t.keep or not kept)]

    def set_default(self, track):
        track.keep = True
        for t in self.group(track.kind):
            t.default = t is track

    def toggle(self, track):
        if track.keep and track.kind == "audio" and len(self.group("audio", True)) == 1:
            raise ValueError("Keep at least one audio track.")
        track.keep = not track.keep
        track.default = False
        remaining = self.group(track.kind, True)
        if remaining and not any(t.default for t in remaining):
            self.set_default(remaining[0])

    def move(self, track, step):
        group = self.group(track.kind)
        target = group.index(track) + step
        if 0 <= target < len(group):
            a, b = self.tracks.index(track), self.tracks.index(group[target])
            self.tracks[a], self.tracks[b] = self.tracks[b], self.tracks[a]

    def validate(self):
        for kind in ("audio", "subtitle"):
            kept = self.group(kind, True)
            if kind == "audio" and self.group(kind) and not kept:
                raise ValueError("Keep an audio track.")
            if kept and sum(t.default for t in kept) != 1:
                raise ValueError("Select one default track per type.")
        if not any(t.keep and t.source for t in self.tracks):
            raise ValueError("Keep at least one new subtitle for this mux.")

    def preset(self):
        self.validate()
        return {"clean": self.clean, "tracks": [
            {"key": t.key, "match": t.signature, "keep": t.keep, "default": t.default,
             "language": t.language, "custom": t.custom} for t in self.tracks
        ]}

    def apply(self, preset):
        # Match all inputs before changing anything. Never guess which audio to drop.
        lookup = {t.key: t for t in self.tracks}
        rows = preset["tracks"]
        if (len(rows) != len(lookup) or {r["key"] for r in rows} != set(lookup)
                or any(lookup[r["key"]].signature != r["match"] for r in rows)):
            raise ValueError("Track layout changed. Review this file separately.")
        updated = TrackPlan([replace(lookup[r["key"]]) for r in rows], preset["clean"])
        for t, row in zip(updated.tracks, rows):
            t.keep, t.default = row["keep"], row["default"]
            t.language, t.custom = language_code(row["language"]), clean_text(row["custom"])
        updated.validate()
        self.tracks, self.clean = updated.tracks, updated.clean

    def brand_batch(self):
        """Only subtitle inputs supplied by the mux job get the special title."""
        for kind, label in (("audio", "Audio"), ("subtitle", "Sub")):
            embedded = [t for t in self.group(kind, True) if not t.source]
            for number, t in enumerate(embedded, 1):
                if t.language in ("und", "mul", "zxx"):
                    detail = f"Track {number}"
                else:
                    detail = t.language_name
                    if sum(other.language == t.language for other in embedded) > 1:
                        detail += f" · Track {number}"
                t.custom = f"CineBuddy {label} · {detail}"
        for t in self.group("subtitle", True):
            if t.source:
                t.language = "mal"
                t.custom = "CineBuddy Malayalam Subtitle"

    def mux_args(self):
        self.validate()
        args = ["-map", "0:v:0", "-c", "copy"]
        if self.clean:
            args += ["-metadata", "title=", "-metadata", "comment=", "-metadata:s:v:0", "title="]
        for kind, spec in (("audio", "a"), ("subtitle", "s")):
            for n, t in enumerate(self.group(kind, True)):
                stream = f"{spec}:{n}"
                args += ["-map", t.key, f"-metadata:s:{stream}", f"title={t.title}",
                         f"-metadata:s:{stream}", f"language={t.language}",
                         f"-disposition:{stream}", "+default" if t.default else "-default"]
                if t.codec == "mov_text":
                    args += [f"-c:{stream}", "srt"]
        return args

    def verify(self, finished):
        for kind in ("audio", "subtitle"):
            streams = [s for s in finished["streams"] if s["codec_type"] == kind]
            tracks = self.group(kind, True)
            if len(streams) != len(tracks):
                raise ValueError(f"Unexpected output {kind} count.")
            for t, stream in zip(tracks, streams):
                tags = stream.get("tags", {})
                if (tags.get("title") != t.title or tags.get("language", "und") != t.language
                        or bool(stream.get("disposition", {}).get("default")) != t.default):
                    raise ValueError(f"Unexpected output {kind} metadata.")
