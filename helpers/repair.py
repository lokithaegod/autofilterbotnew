"""Conservative SRT repairs. Never write back to an input."""
from collections import Counter
import re

from helpers.reference_sync import SubtitleInputError
from helpers.subtitle_preview import timestamp

CLOCK = r"-?\d{1,4}:\d{1,2}:\d{1,2}(?:[.,]\d{1,3})?"
SPAN = re.compile(rf"({CLOCK})\s*-->\s*({CLOCK})(?:\s+.*)?")


def millis(raw):
    h, m, s = raw.lstrip("-").split(":")
    sec, _, ms = s.replace(".", ",").partition(",")
    return (-1 if raw.startswith("-") else 1) * (
        ((int(h)*60+int(m))*60+int(sec))*1000 + int(ms.ljust(3, "0")))


def repair(data, *, limit=6000):
    if len(data) > 4_194_304:
        raise SubtitleInputError("Track exceeds 4 MB.")
    fixes = Counter()
    encoding = "utf-16" if data.startswith((b"\xff\xfe", b"\xfe\xff")) else "utf-8-sig"
    try:
        text = data.decode(encoding)
    except UnicodeError as exc:
        raise SubtitleInputError("Use UTF-8 or UTF-16 with BOM.") from exc
    if encoding == "utf-16":
        fixes["converted UTF-16"] += 1
    lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    rows, seen = [], set()
    i = n = 0
    while i < len(lines):
        if not lines[i].strip():
            i += 1
            continue
        n += 1
        if n > limit:
            raise SubtitleInputError(f"More than {limit:,} cues.")
        if lines[i].strip() != str(n):
            fixes["renumbered"] += 1
        if lines[i].strip().isdigit():
            i += 1
        span = i < len(lines) and SPAN.fullmatch(lines[i].strip())
        if not span:
            raise SubtitleInputError(f"Cue {n}, line {i+1}: expected an SRT timestamp.")
        a, b = map(millis, span.groups())
        if a < 0 < b:
            fixes["negative starts clipped"] += 1
            a = 0
        if b <= a or a < 0:
            raise SubtitleInputError(f"Cue {n}, line {i+1}: end must be after start.")
        if (timestamp(a), timestamp(b)) != span.groups():
            fixes["timestamps normalized"] += 1
        i += 1
        start = i
        while i < len(lines) and lines[i].strip():
            line = lines[i].strip()
            if SPAN.fullmatch(line) or (i > start and line.isdigit() and i+1 < len(lines)
                                        and SPAN.fullmatch(lines[i+1].strip())):
                fixes["missing separators"] += 1
                break
            if "-->" in line and re.match(r"-?\d+:", line):
                raise SubtitleInputError(f"Check timing on line {i+1}.")
            i += 1
        row = (a, b, "\n".join(lines[start:i]))
        if i == start:
            fixes["empty"] += 1
        elif row in seen:
            fixes["exact duplicates"] += 1
        else:
            rows.append(row)
            seen.add(row)
    if not rows:
        raise SubtitleInputError("No subtitle cues found.")
    ordered = sorted(rows, key=lambda x: x[0])
    if ordered != rows:
        fixes["order restored"] += 1
    for i, (a, b, body) in enumerate(ordered[:-1]):
        next_start = ordered[i+1][0]
        if next_start < b:
            if next_start-a >= 300 and b-next_start <= 250:
                ordered[i] = a, next_start, body
                fixes["short overlaps trimmed"] += 1
            else:
                fixes["overlaps retained for review"] += 1
    return ordered, ", ".join(f"{v} {k}" for k, v in fixes.items())


def confidence(result, english):
    return (f"Timing confidence estimate · {1-len(result.review)/len(result.cues):.0%} "
            f"of ML cues unflagged\nEN {len(english)} · ML {len(result.cues)} · "
            f"{len(result.sections)} sections · {len(result.links)} matched · "
            f"{len(result.review)} uncertain")
