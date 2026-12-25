"""Frame-rate metadata, cue retiming and evidence for manual subtitle comparison."""
import re
from dataclasses import dataclass
from fractions import Fraction

from helpers.direct_mux import media_key, release_cut, similar_title
from helpers.subtitle_preview import timestamp

RATES = {"23.976": Fraction(24000, 1001), "24": Fraction(24), "25": Fraction(25),
         "29.97": Fraction(30000, 1001), "30": Fraction(30), "50": Fraction(50),
         "59.94": Fraction(60000, 1001), "60": Fraction(60)}
SECONDS = 10


def rate(value):
    try:
        fps = Fraction(str(value))
        return fps if 0 < fps <= 1000 else None
    except (ValueError, ZeroDivisionError):
        return None


def fps_label(fps):
    return f"{float(fps):.3f}".rstrip("0").rstrip(".") if fps else "unknown"


@dataclass
class Video:
    name: str
    fps: Fraction | None
    nominal: Fraction | None
    duration: int
    resolution: str

    @classmethod
    def read(cls, name, info):
        stream = next((s for s in info.get("source_streams", info.get("streams", []))
                       if s.get("codec_type") == "video" and not s.get("disposition", {}).get("attached_pic")), None)
        if not stream:
            raise ValueError("No video stream found.")
        try:
            duration = max(0, round(float(info.get("format", {}).get("duration")) * 1000))
        except (ValueError, TypeError, OverflowError):
            duration = 0
        nominal = rate(stream.get("r_frame_rate"))
        return cls(name, rate(stream.get("avg_frame_rate")) or nominal, nominal, duration,
                   f"{stream.get('width', '?')}×{stream.get('height', '?')}")

    @property
    def uncertain(self):
        return self.fps and self.nominal and abs(self.fps - self.nominal) > Fraction(1, 100)

    def summary(self):
        length = timestamp(self.duration)[:-4] if self.duration else "unknown duration"
        text = f"{self.name[:140]}\n{fps_label(self.fps)} fps · {self.resolution} · {length}"
        if self.uncertain:
            text += f"\nNominal {fps_label(self.nominal)} fps differs. Possible variable rate. Check samples."
        return text


@dataclass
class Candidate:
    name: str
    cues: list
    source: Fraction | None = None
    delay: int = 0
    repairs: str = ""

    def adjusted(self, video):
        if self.source and not video.fps:
            raise ValueError("Video FPS is unknown.")
        if not self.source and not self.delay and self.cues:
            return self.cues
        factor = self.source / video.fps if self.source else Fraction(1)
        result = []
        for begin, end, body in self.cues:
            start = max(0, round(begin * factor) + self.delay)
            stop = round(end * factor) + self.delay
            if stop > start:
                result.append((start, stop, body))
        if not result:
            raise ValueError("No cues left. Reset the delay.")
        return result

    def write(self, video, path):
        with path.open("w", encoding="utf-8") as out:
            for n, (start, stop, body) in enumerate(self.adjusted(video), 1):
                out.write(f"{n}\n{timestamp(start)} --> {timestamp(stop)}\n{body}\n\n")

    def evidence(self, video):
        # An SRT timeline does not establish the source FPS or prove synchronization.
        hint = re.search(r"(?i)(?<!\d)(23[.,]976|29[.,]97|59[.,]94|24|25|30|50|60)[ ._-]*fps\b", self.name.replace("_", " "))
        name = self.name if not hint else self.name[:hint.start()] + self.name[hint.end():]
        name = re.sub(r"(?i)(?:[. _-]+(?:english|malayalam|eng|mal|sub|tamil|tam))+(?=\.[^.]+$)", "", name)
        a = media_key(video.name, allow_yearless=True)
        b = media_key(name, subtitle=True, allow_yearless=True)
        good, warnings, conflicts = [], [], []
        if a and b:
            x, y = a.rsplit(":", 1)
            u, v = b.rsplit(":", 1)
            if y != v and "?" not in (y, v):
                conflicts.append("episode/year differs")
            elif y == v and y != "?":
                good.append("episode/year matches")
            if x == u:
                good.append("title matches")
            elif similar_title(x, u):
                warnings.append("similar title")
            else:
                warnings.append("check title")
        cuts = release_cut(video.name), release_cut(name)
        if cuts[0] != cuts[1]:
            warnings.append("check edition")
        release = r"(?i)(?<![a-z0-9])(blu[. _-]?ray|web[. _-]?(?:dl|rip)|hdtv|dvdrip)(?![a-z0-9])"
        tags = [re.search(release, item) for item in (video.name, name)]
        if all(tags):
            first, second = [re.sub(r"[. _-]", "", tag[0].lower()) for tag in tags]
            if first != second:
                warnings.append("release differs")
            else:
                good.append("release matches")
        if hint:
            label = hint[1].replace(",", ".")
            msg = label + " fps in name"
            if video.fps and abs(RATES[label] - video.fps) > Fraction(1, 100) and not self.source:
                warnings.append(msg + " differs")
            else:
                good.append(msg)
        cues = self.adjusted(video)
        last = max(end for _, end, _ in cues)
        if video.duration and last > video.duration + 1000:
            conflicts.append(f"ends {(last-video.duration)/1000:.1f}s late")
        elif video.duration and last < video.duration * 0.8:
            warnings.append("ends early")
        if video.uncertain:
            warnings.append("check rate")
        status = "🔴" if conflicts else "🟡" if warnings or "title matches" not in good or not video.duration else "🟢"
        return status, " · ".join(conflicts + warnings + good) or "insufficient evidence"

    def rank(self, video):
        status, _ = self.evidence(video)
        return {"🟢": 0, "🟡": 1, "🔴": 2}[status]


def sample_starts(cues, duration, count):
    """Pick a cue in each region, keeping sparse or short files free of repeats."""
    length = duration or max(end for _, end, _ in cues)
    result = []
    for i in range(count):
        lo, hi = length*i//count, length*(i+1)//count
        target = (lo + hi)//2
        choices = [max(lo, a) for a, b, _ in cues if a < hi and b > lo]
        if choices:
            point = min(choices, key=lambda a: abs(a - target))
            start = max(0, min(point - 2000, length - SECONDS*1000))
            if not result or start - result[-1] >= 1000:
                result.append(start)
    return result
