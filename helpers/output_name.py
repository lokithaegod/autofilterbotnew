import re


CHANNEL = "@Cine_budd_y"
MEDIA_SUFFIXES = re.compile(r"(?:\.(?:mkv|mp4|webm|avi|mov|m4v))+$", re.IGNORECASE)
RELEASE_DETAILS = re.compile(
    r"(?i)(?:^|[. _-])(?:\d{3,4}p|2160p|4k|web[. _-]?(?:dl|rip)|"
    r"blu[. _-]?ray|br[. _-]?rip|bdrip|hdtv|x26[45]|hevc|av1)(?=$|[. _-])"
)
TECHNICAL_TAGS = re.compile(
    r"(?i)(?<![a-z0-9])(?:2160p|1080p|720p|480p|\d{3,4}p|4k|"
    r"NF|AMZN|DSNP|ATVP|HMAX|WEB[. _-]?(?:DL|Rip)|Blu[. _-]?Ray|BrRip|BDRip|"
    r"extended(?:[. _-]cut)?|director['’]?s[. _-]cut|theatrical|unrated|uncut|remastered|final[. _-]cut|"
    r"HDTV|x26[45]|h[. _-]?26[45]|HEVC|AV1)(?![a-z0-9])"
)


def output_name(name, extension="mkv"):
    safe = re.sub(r'[\\/:*?"<>|\x00-\x1f\x7f]', ".", name.strip())
    stem = MEDIA_SUFFIXES.sub("", safe).strip(" .")
    if not stem or not any(char.isalnum() for char in stem):
        raise ValueError("Enter a filename containing letters or numbers.")
    stem = stem.encode("utf-8")[:230].decode("utf-8", errors="ignore").rstrip(" .")
    return f"{stem}.{extension}"


# Recognize multi-part channel names before the generic @handle rule.
# Underscores can separate a known handle from the movie title.
_GROUP = (
    r"(?:team|ടീം)[. _-]*goat|movie[. _-]*mirror|ricky[. _-]*channel|"
    r"cinema[. _-]*company|(?:cinema|movie|cc)[. _-]*links?|wmr|cc"
)
_HANDLE = re.compile(
    rf"(?i)(?:\[|\()?(?:@(?:cine_budd_y|{_GROUP}|cinema|m)(?=$|[. _\-\])])"
    r"|@[a-z0-9]+(?:_(?!(?:19|20)\d{2}(?=$|[. _-])|s\d+e\d+|\d{3,4}p)[a-z0-9]+)*)"
    r"(?:\]|\))?"
)
_PREFIX = re.compile(rf"(?i)^(?:{_GROUP})[. _-]+")
_SCOPE = re.compile(r"(?i)^(?:(?:19|20)\d{2}|s\d+e\d+)(?:[. _-]|$)")
_SUFFIX = re.compile(rf"(?i)[. _-]+(?:{_GROUP})$")


def _keep_possible_title(match):
    handle = match.group()
    if handle.startswith("@") and handle.casefold() != CHANNEL.casefold():
        return "." + handle.partition("_")[2]
    return "."


def strip_release_prefix(stem):
    """Normalize channel tags identically for naming, pairing and duplicate checks."""
    original = stem
    stem = re.sub(r"(?i)(?<!\w)@[a-z0-9]+_(?=(?:the|a|an)[._ -])", ".", stem)
    stem = _HANDLE.sub(".", stem).strip(" ._-")
    # An unknown handle and title may share a single underscore-delimited
    # token. Never discard the entire title before a year or episode.
    if not stem or _SCOPE.match(stem) or RELEASE_DETAILS.match(stem):
        stem = _HANDLE.sub(_keep_possible_title, original).strip(" ._-")
    stem = re.sub(r"^(?:\[[^\]]+\][. _-]*)+", "", stem)
    while stem:
        rest = _PREFIX.sub("", stem)
        if rest == stem or not rest or _SCOPE.match(rest) or RELEASE_DETAILS.match(rest):
            break
        stem = rest
    # Only treat unmarked trailing words as tags after a year or episode.
    if re.search(r"(?i)[. _-](?:19\d\d|20\d\d|s\d+e\d+)[. _-]", stem):
        while match := _SUFFIX.search(stem):
            stem = stem[:match.start()]
    return stem


def suggested_name(source_name, extension="mkv"):
    stem = MEDIA_SUFFIXES.sub("", source_name.strip())
    stem = re.sub(r"(?i)^(?:\s*\[[^\]]+\][. _-]*)+", "", stem)
    stem = strip_release_prefix(stem)
    detail = RELEASE_DETAILS.search(stem)
    title = stem[:detail.start()] if detail else stem
    title = re.sub(r"[\s_.]+", ".", title).strip(" ._-")
    tags = TECHNICAL_TAGS.findall(stem[detail.start():]) if detail else []
    parts = [CHANNEL, title or "Video", *tags]
    return output_name(".".join(parts), extension)
