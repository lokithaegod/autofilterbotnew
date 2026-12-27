"""Select authorized catalogue rows without inspecting media."""
from bisect import bisect_right
from collections import defaultdict
import re

MB = 1_000_000
GAP = 100 * MB
VIDEO = re.compile(r".+\.(mkv|mp4|webm|avi|m4v|mov)$", re.I)
QUALITY = (720, 1080, 2160, 480)


def rank(row):
    label = row["name"].upper().replace("-", "").replace(".", "")
    source = next((v for k, v in (("REMUX", 5), ("BLURAY", 4), ("WEBDL", 3),
                                  ("WEBRIP", 2), ("HDTV", 1)) if k in label), 0)
    return source, row.get("kbps", 0), row["size"], row["name"]


def spaced(rows, cap=None):
    """Weighted interval scheduling. Maximize count first, then source and bitrate."""
    rows = sorted(rows, key=lambda r: (r["size"], rank(r)))
    sizes = [r["size"] for r in rows]
    # Each entry stores a score and a linked list, avoiding quadratic copying.
    empty = ((0, 0, 0, 0), None)
    prev = [empty] * (len(rows) + 1)
    for _ in range(cap or 1):
        dp = [empty]
        for i, row in enumerate(rows):
            j = bisect_right(sizes, sizes[i] - GAP, 0, i)
            score, chain = (prev if cap else dp)[j]
            source, rate, size, _ = rank(row)
            take = (score[0]+1, score[1]+source, score[2]+rate, score[3]+size)
            dp.append((take, (row, chain)) if take > dp[-1][0] else dp[-1])
        prev = dp
    chain = prev[-1][1]
    while chain:
        row, chain = chain
        yield row


def select(plan, sent=()):
    kind, original = plan["kind"], plan["original"].lower()
    if kind not in ("movie", "series", "drama") or not re.fullmatch("[a-z]{2}", original) or original == "un":
        raise ValueError("Check category and original audio")
    languages = list(dict.fromkeys([original, "ta", "multi"]))
    groups = defaultdict(dict)
    old = defaultdict(list)
    used = set()
    for existing, rows in ((True, sent), (False, plan["rows"])):
        for r in rows:
            name, size, q = r["name"], r["size"], r["quality"]
            if not VIDEO.fullmatch(name) or q not in QUALITY or type(size) is not int or size <= 0:
                continue
            if kind == "movie" and r.get("subtitle_filter") is not True and r.get("multi") is not True:
                continue
            episode = "" if kind == "movie" else r["episode"].upper()
            if episode and not re.fullmatch(r"S\d{1,3}E\d{1,4}", episode):
                raise ValueError("Invalid episode")
            if kind != "movie" and not episode:
                raise ValueError("Missing episode")
            key = name.casefold(), size
            if existing:
                used.add(key)
            for lang in sorted(set(r["audio"]) & set(languages)):
                group = episode, lang, q
                if existing:
                    old[group].append(size)
                else:
                    groups[group][key] = r
    chosen = []
    for ep in sorted({g[0] for g in groups}, key=lambda e: tuple(map(int, re.findall(r"\d+", e)))):
        for lang in languages:
            for q in QUALITY:
                if q == 480 and any(old[ep, lang, h] for h in QUALITY[:-1]):
                    continue
                prior = old[ep, lang, q]
                cap = 4 - len(prior) if lang != "ta" or original == "ta" else None
                if cap is not None and cap <= 0:
                    continue
                eligible = []
                for key, row in groups[ep, lang, q].items():
                    tracks = set(row["audio"]) & set(languages)
                    if key in used or (lang != original and original in tracks):
                        continue
                    if all(abs(row["size"] - n) >= GAP for a in tracks for n in old[ep, a, q]):
                        eligible.append(row)
                for row in spaced(eligible, cap):
                    chosen.append(row)
                    used.add((row["name"].casefold(), row["size"]))
                    for a in set(row["audio"]) & set(languages):
                        old[ep, a, q].append(row["size"])
    return chosen


def match(row, name, size):
    # Site labels are rounded, and some displays use binary units.
    if name != row["name"]:
        return False
    if "display" not in row:
        return size == row["size"]
    number, unit = row["display"].split()
    exponent = {"MB": 2, "GB": 3}[unit]
    digits = len(number.partition(".")[2])
    return any(abs(size / base**exponent - float(number)) <= 0.5 * 10**-digits + 1e-9
               for base in (1000, 1024))
