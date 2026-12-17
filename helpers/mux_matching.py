import re
from difflib import SequenceMatcher
from helpers.direct_mux import media_key, MOVIE_TITLE_ALIASES

EDITION = {
    "extended": r"extended(?: cut| edition)?",
    "theatrical": r"theatrical(?: cut| edition)?",
    "director": r"director s cut|directors cut",
    "unrated": r"unrated",
    "remastered": r"remastered",
}
def editions(name):
    name = re.sub(r"[^a-z0-9]+", " ", name.lower())
    return frozenset(k for k, pattern in EDITION.items() if re.search(r"\b(?:" + pattern + r")\b", name))

def canonical(title, year, aliases):
    title = MOVIE_TITLE_ALIASES.get((title, year), title)
    scope = year if year.isdigit() else "series"
    seen = set()
    while (scope, title) in aliases:
        if title in seen:
            return None
        seen.add(title)
        title = aliases[scope, title]
    return title

def candidate(video, subtitle, aliases):
    vk = media_key(video)
    sk = media_key(subtitle, True, allow_missing=True)
    if not vk or not sk:
        return None
    vt, vy = vk.rsplit(":", 1)
    st, sy = sk.rsplit(":", 1)
    if sy != "unknown" and vy != sy:
        return None
    if sy == "unknown" and not vy.isdigit():
        return None
    vt, st = canonical(vt, vy, aliases), canonical(st, vy, aliases)
    if not vt or not st:
        return None
    if vt == st:
        reason = "missing subtitle year" if sy == "unknown" else "exact or alias"
    elif (sy != "unknown" and vy.isdigit() and min(len(vt), len(st)) >= 8
          and re.findall(r"\d+", vt) == re.findall(r"\d+", st)
          and SequenceMatcher(None, vt, st, autojunk=False).ratio() >= .92):
        reason = "fuzzy title"
    else:
        return None
    ve, se = editions(video), editions(subtitle)
    if ve != se:
        return "edition differs or unspecified; " + reason
    return reason
