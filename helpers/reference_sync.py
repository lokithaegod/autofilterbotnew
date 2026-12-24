"""Order-preserving alignment of Malayalam cues to English reference times."""
from bisect import bisect_left
from collections import Counter
from dataclasses import dataclass
from statistics import median
import re

from helpers.dialogue_model import dialogue_model
from helpers.subtitle_preview import TIMING, milliseconds


class SubtitleInputError(ValueError):
    """Safe to display without revealing subtitle text or server paths."""


_STAMP = r"[0-9]+:[0-5][0-9]:[0-5][0-9][,.][0-9]{1,3}"
_RANGE = re.compile(rf"({_STAMP})\s*-->\s*({_STAMP})(?:\s+.*)?")


def _time(stamp):
    clock, fraction = stamp.replace(".", ",").split(",")
    return milliseconds(clock + "," + fraction.ljust(3, "0"))


def parse_srt(data, *, reference=False):
    """Read complete cues without silently dropping dialogue or styling."""
    encoding = "utf-16" if data.startswith((b"\xff\xfe", b"\xfe\xff")) else "utf-8-sig"
    try:
        text = data.decode(encoding)
    except UnicodeDecodeError as exc:
        raise SubtitleInputError(f"Cannot decode byte {exc.start}. Save as UTF-8 or UTF-16 with BOM.") from exc
    lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    result = []
    i = number = 0
    while i < len(lines):
        if not lines[i].strip():
            i += 1
            continue
        number += 1
        if number > 6000:
            raise SubtitleInputError("More than 6,000 cues. Use a shorter track.")
        numbered = lines[i].strip().isdigit()
        if numbered:
            i += 1
        timing = _RANGE.fullmatch(lines[i].strip()) if i < len(lines) else None
        if not timing:
            raise SubtitleInputError(f"Cue {number}, line {i+1}: expected an SRT timestamp.")
        a, b = map(_time, timing.groups())
        if b <= a:
            raise SubtitleInputError(f"Cue {number}, line {i+1}: end must be after start.")
        if result and a < result[-1][0]:
            raise SubtitleInputError(f"Cue {number}, line {i+1}: starts before the preceding cue.")
        i += 1
        start = i
        while i < len(lines) and lines[i].strip():
            # Some exporters omit the blank line before a numbered cue.
            if (i > start and lines[i].strip().isdigit() and i+1 < len(lines)
                    and _RANGE.fullmatch(lines[i+1].strip())):
                break
            if _RANGE.fullmatch(lines[i].strip()) or TIMING.match(lines[i].strip()):
                raise SubtitleInputError(f"Cue {number}, line {i+1}: missing text or cue separator.")
            i += 1
        if i == start:
            # An embedded English track can contain timed blank screen clears.
            # Ignore only separated, numbered blanks. Never drop a Malayalam cue
            # or treat the next numeric index as dialogue for a broken block.
            if reference and numbered:
                while i < len(lines) and not lines[i].strip():
                    i += 1
                if i == len(lines) or (i+1 < len(lines) and lines[i].strip().isdigit()
                                       and _RANGE.fullmatch(lines[i+1].strip())):
                    continue
            raise SubtitleInputError(f"Cue {number}: missing subtitle text.")
        result.append((a, b, "\n".join(lines[start:i])))
    if not result:
        raise SubtitleInputError("No subtitle cues found.")
    return result


def nearest(starts, t):
    pos = bisect_left(starts, t)
    if pos == len(starts) or (pos and t - starts[pos-1] < starts[pos] - t):
        return pos - 1
    return pos


def timing_fit(ref, src, basic):
    """Vote for offsets at common playback speeds, then refine matched time anchors."""
    x, y = [a for a, _, _ in src], [a for a, _, _ in ref]
    sample = x[::max(1, len(x)//100)]
    speeds = {1.}
    if not basic and len(x) > 1 and len(y) > 1:
        speeds.update((24/25, 25/24, 960/1001, 1001/960, 1000/1001, 1001/1000))
        if x[-1] > x[0]:
            ratio = (y[-1]-y[0]) / (x[-1]-x[0])
            if .85 <= ratio <= 1.15:
                speeds.add(ratio)
    best = None
    for scale in sorted(speeds):
        votes = Counter()
        for a in sample:
            k = bisect_left(y, a * scale)
            for b in y[max(0, k-40):k+41]:
                votes[round((b-a*scale)/500)] += 1
        options = {k*500 for k, _ in votes.most_common(6)}
        options.update([0, y[0]-scale*x[0], y[-1]-scale*x[-1]])
        for offset in options:
            errors = [abs(y[nearest(y, t)]-t) for t in (scale*a+offset for a in sample)]
            score = sum(max(0, 1-e/1500) for e in errors)
            key = (round(score, 5), -abs(scale-1), -abs(offset))
            if best is None or key > best[0]:
                best = key, scale, offset
    _, scale, offset = best
    for _ in range(2):
        pairs = [(a, y[nearest(y, scale*a+offset)]) for a in x]
        pairs = [(a, b) for a, b in pairs if abs(b-scale*a-offset) <= 1300]
        if not pairs:
            break
        if not basic and len(pairs) >= 4:
            half = len(pairs)//2
            slopes = [(d-b)/(c-a) for (a, b), (c, d) in zip(pairs, pairs[half:]) if c-a > 5000]
            if slopes and abs(median(slopes)-scale) < .02:
                scale = median(slopes)
        offset = median(b-scale*a for a, b in pairs)
    return scale, offset


# Bounds keep section detection linear in cue count even for very dense files.
_WINDOW = 24
_SUPPORT = 10


def _local_anchors(ref, src, scale, offset):
    """Find independent timing evidence before trying to align dialogue."""
    starts = [a for a, _, _ in ref]
    hits = {}
    for lo in sorted({*range(0, len(src)-_WINDOW+1, 8), len(src)-_WINDOW}):
        votes = Counter()
        for a, b, _ in src[lo:lo+_WINDOW]:
            center = bisect_left(starts, a*scale+offset)
            for x, y, _ in ref[max(0, center-18):center+19]:
                delta = x-a*scale
                if abs(delta-offset) <= 30000:
                    bucket = round(delta/150)
                    votes[bucket] += 1
                    if abs((y-x)-(b-a)*scale) <= 300:
                        votes[bucket] += 1
        if not votes:
            continue
        def strength(k):
            return votes[k-1]+votes[k]+votes[k+1]
        peak = max(votes, key=lambda k: (strength(k), -abs(k*150-offset)))
        runner = max((strength(k) for k in votes if abs(k-peak) > 4), default=0)
        # Repeated, evenly spaced dialogue can support several equally good shifts.
        if strength(peak) < max(12, runner+3):
            continue
        matches = []
        for i in range(lo, lo+_WINDOW):
            a = src[i][0]*scale
            j = nearest(starts, a+peak*150)
            if abs(starts[j]-a-peak*150) <= 300 and (not matches or j > matches[-1][1]):
                matches.append((i, j))
        if len(matches) >= _SUPPORT:
            for i, j in matches:
                hits.setdefault(i, Counter())[j] += 1
    anchors = []
    for i in sorted(hits):
        j = hits[i].most_common(1)[0][0]
        if not anchors or j > anchors[-1][1]:
            anchors.append((i, j))
    return anchors


def section_fit(ref, src, scale, offset):
    """Estimate a common speed and sustained changes in the local time offset."""
    fallback = scale, [(0, round(offset))]
    if min(len(src), len(ref)) < 2*_WINDOW:
        return fallback
    anchors = _local_anchors(ref, src, scale, offset)
    if len(anchors) < max(2*_SUPPORT, len(src)//4):
        return fallback
    # Short baseline slopes are less affected by cuts than a whole-film slope.
    slopes = []
    for span in (8, 16, 24):
        for (i, j), (k, l) in zip(anchors, anchors[span:]):
            elapsed = src[k][0]-src[i][0]
            if elapsed >= 15000 and k-i <= 3*span:
                slopes.append((ref[l][0]-ref[j][0])/elapsed)
    if slopes:
        speed = median(slopes)
        if abs(speed-scale) <= .01:
            scale = speed
    if abs(scale-fallback[0]) > .001:
        refined = _local_anchors(ref, src, scale, offset)
        if len(refined) >= len(anchors):
            anchors = refined

    def errors(speed):
        return [ref[j][0]-src[i][0]*speed for i, j in anchors]

    if abs(scale - 1) < .0002:
        scale = 1.0
    residual = errors(scale)
    proposals = []
    for pos in range(_SUPPORT, len(anchors)-_SUPPORT+1):
        left = residual[pos-_SUPPORT:pos]
        right = residual[pos:pos+_SUPPORT]
        a, b = median(left), median(right)
        gap = abs(a-b)
        if gap < 155:
            continue
        tolerance = min(260, max(180, gap*.65))
        if min(sum(abs(t-a) <= tolerance for t in left),
               sum(abs(t-b) <= tolerance for t in right)) < 8:
            continue
        # Requiring an abrupt jump avoids splitting continuous FPS drift.
        if abs(median(left[-3:])-median(right[:3])) < gap*.65:
            continue
        def cost(values, center):
            return sum(min(400, abs(t-center)) for t in values)
        gain = cost(left+right, median(left+right)) - cost(left, a) - cost(right, b)
        if gain >= 650:
            proposals.append((gain, pos))
    cuts = []
    for _, pos in sorted(proposals, reverse=True):
        if all(abs(pos-old) >= _SUPPORT for old in cuts):
            cuts.append(pos)
    if not cuts:
        return fallback
    bounds = [0, *sorted(cuts), len(anchors)]
    # Refit across longer distances now that no slope needs to cross a cut.
    slopes = []
    for lo, hi in zip(bounds, bounds[1:]):
        half = (hi-lo)//2
        for (i, j), (k, l) in zip(anchors[lo:lo+half], anchors[hi-half:hi]):
            elapsed = src[k][0]-src[i][0]
            if elapsed >= 30000:
                slopes.append((ref[l][0]-ref[j][0])/elapsed)
    if slopes and abs(median(slopes)-scale) < .002:
        scale = median(slopes)
    if abs(scale - 1) < .0002:
        scale = 1.0
    residual = errors(scale)
    starts = [a for a, _, _ in ref]
    sections = []
    for lo, hi in zip(bounds, bounds[1:]):
        shift = round(median(residual[lo:hi]))
        start = 0
        if lo:
            previous, old_shift = sections[-1]
            if abs(shift-old_shift) < 150:
                continue
            # Refine the cut using all nearby cues, including those not selected
            # by the window votes. Prefer a silence if the evidence is tied.
            first = max(previous+1, anchors[lo-4][0]+1)
            last = anchors[lo+3][0]
            def error(i, delta):
                t = src[i][0]*scale + delta
                j = nearest(starts, t)
                end = src[i][1]*scale + delta
                return min(400, abs(starts[j]-t)) + .35*min(800, abs(ref[j][1]-end))
            score = 0
            choices = []
            for i in range(first, last+1):
                silence = src[i][0]-src[i-1][1]
                if src[i][0]*scale+shift > src[i-1][0]*scale+old_shift:
                    choices.append((score + min(100, silence/65), i))
                score += error(i, shift) - error(i, old_shift)
            if not choices:
                return fallback
            start = max(choices)[1]
        sections.append((start, shift))
    return (scale, sections) if len(sections) > 1 else fallback


@dataclass
class Result:
    cues: list
    links: dict
    review: list
    scale: float
    shift: int
    model: str
    semantic: int
    sections: list


def align(ref, src, method):
    if method not in ("basic", "advanced", "ai") or not ref or not src:
        raise ValueError("Choose a method and two nonempty tracks.")
    scale, offset = timing_fit(ref, src, method == "basic")
    starts = [a for a, _, _ in ref]
    sections = [(0, round(offset))]
    if method != "basic":
        scale, sections = section_fit(ref, src, scale, offset)
    projected = []
    for n, (lo, shift) in enumerate(sections):
        hi = sections[n+1][0] if n+1 < len(sections) else len(src)
        delta = shift if len(sections) > 1 else offset
        projected.extend((round(scale*a + delta), round(scale*b + delta)) for a, b, _ in src[lo:hi])
    boundaries = {i for i, _ in sections[1:]}
    anchors = [(i, nearest(starts, a)) for i, (a, _) in enumerate(projected)]
    anchors = [(i, j) for i, j in anchors if abs(starts[j]-projected[i][0]) < 750]
    model = dialogue_model(ref, src, anchors) if method == "ai" else None

    # Sparse dynamic programming. Each prefix stores its best chain of disjoint matches.
    tree = [(0., None)] * (len(ref)+1)

    def best(end):
        item = (0., None)
        while end:
            if tree[end][0] > item[0]:
                item = tree[end]
            end -= end & -end
        return item

    def add(end, item):
        while end < len(tree):
            if item[0] > tree[end][0]:
                tree[end] = item
            end += end & -end

    pending = {}
    for i, (a, b) in enumerate(projected):
        for end, item in pending.pop(i, ()):
            add(end, item)
        center = nearest(starts, a)
        radius = 30 if model else 3
        indices = list(range(max(0, center-radius), min(len(ref), center+radius+1)))
        scores = model.scores(i, indices) if model else {}
        # Identical repeated lines have identical vectors. Prefer the nearest occurrence,
        # but keep ambiguous repeats in the review list.
        top = max(scores, key=lambda j: (scores[j], -abs(starts[j]-a))) if scores else None
        runner = max((s for j, s in scores.items() if ref[j][2] != ref[top][2]), default=0)
        repeated = top is not None and sum(ref[j][2] == ref[top][2] for j in scores) > 1
        reliable = top is not None and scores[top] >= .55 and scores[top] - runner >= .035
        # A repeated phrase in a different scene must not displace a supported
        # section or drag its unmatched neighbours along with it.
        if boundaries and reliable and abs(starts[top]-a) > 1200:
            reliable = False
        for j in indices:
            semantic = reliable and j == top
            if not semantic and abs(starts[j]-a) > (1200 if boundaries else 2400):
                continue
            previous, chain = best(j)
            for m, n in ((1, 1), (1, 2), (2, 1)):
                if i+m > len(src) or j+n > len(ref) or (m == 2 and i+1 in boundaries):
                    continue
                grouped = n+m > 2
                if grouped and (method == "basic" or abs(starts[j]-a) > 800):
                    continue
                stop = ref[j+n-1][1]
                if grouped and (abs(stop-projected[i+m-1][1]) > 850 or stop-starts[j] > 14000):
                    continue
                error = abs(starts[j]-a) + .45*abs(stop-projected[i+m-1][1])
                weight = 2 - min(2.5, error/1100) - .35*grouped
                if semantic:
                    weight += 4
                elif reliable:
                    weight -= 1.8
                if weight <= 0:
                    continue
                link = (chain, i, j, m, n, semantic, error, repeated)
                pending.setdefault(i+m, []).append((j+n, (previous + weight, link)))
    for end, item in pending.get(len(src), ()):
        add(end, item)
    chain = best(len(ref))[1]
    links, uncertain, semantic_count = {}, set(), 0
    while chain:
        chain, i, j, m, n, semantic, error, repeated = chain
        left, right = starts[j], ref[j+n-1][1]
        if semantic:
            semantic_count += 1
        for k in range(i, i+m):
            links[k] = (j, j+n-1)
            if (repeated or m+n > 2 or (error > 900 and (boundaries or not semantic))
                    or (model and not semantic)):
                uncertain.add(k)
            if method != "basic":
                # Preserve distinct Malayalam cues when one English line covers both.
                projected[k] = (left+(right-left)*(k-i)//m, left+(right-left)*(k-i+1)//m)
    # Unmatched lines are retained. Interpolate between surrounding anchors when possible.
    unmatched = set(range(len(src))) - links.keys()
    uncertain.update(unmatched)
    for cut in boundaries:
        uncertain.update((cut-1, cut))
    if method != "basic":
        keys = sorted(links)
        cut_points = sorted(boundaries)
        for i in unmatched:
            pos = bisect_left(keys, i)
            if 0 < pos < len(keys):
                lo, hi = keys[pos-1], keys[pos]
                if bisect_left(cut_points, lo+1) != bisect_left(cut_points, hi+1):
                    continue
                fraction = (src[i][0]-src[lo][0])/max(1, src[hi][0]-src[lo][0])
                left = round(projected[lo][0]*(1-fraction) + projected[hi][0]*fraction)
                projected[i] = (left, left + projected[i][1]-projected[i][0])
    result = []
    for i, ((start, end), (_, _, body)) in enumerate(zip(projected, src)):
        if start < 0 or (result and start <= result[-1][0]):
            start = result[-1][0]+1 if result else 0
            uncertain.add(i)
        if result and start < result[-1][1]:
            result[-1] = (result[-1][0], start, result[-1][2])
            uncertain.add(i-1)
        if end <= start:
            uncertain.add(i)
        result.append((start, max(start+1, end), body))
    return Result(result, links, sorted(uncertain), scale, sections[0][1],
                  model.label if model else "", semantic_count, sections)
