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
    r"HDTV|x26[45]|h[. _-]?26[45]|HEVC|AV1)(?![a-z0-9])"
)


def output_name(name, extension="mkv"):
    safe = re.sub(r'[\\/:*?"<>|\x00-\x1f\x7f]', ".", name.strip())
    stem = MEDIA_SUFFIXES.sub("", safe).strip(" .")
    if not stem or not any(char.isalnum() for char in stem):
        raise ValueError("Enter a filename containing letters or numbers.")
    stem = stem.encode("utf-8")[:230].decode("utf-8", errors="ignore").rstrip(" .")
    return f"{stem}.{extension}"


def suggested_name(source_name, extension="mkv"):
    stem = MEDIA_SUFFIXES.sub("", source_name.strip())
    stem = re.sub(r"(?i)^(?:\s*\[[^\]]+\][. _-]*)+", "", stem)
    stem = re.sub(r"(?i)^(?:@cine_budd_y[. _-]*)+", "", stem)
    detail = RELEASE_DETAILS.search(stem)
    title = stem[:detail.start()] if detail else stem
    title = re.sub(r"[\s_.]+", ".", title).strip(" ._-")
    tags = TECHNICAL_TAGS.findall(stem[detail.start():]) if detail else []
    parts = [CHANNEL, title or "Video", *tags]
    return output_name(".".join(parts), extension)
