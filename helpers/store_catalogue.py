"""Read public listing cards only. No media requests or Telegram actions."""
from html.parser import HTMLParser
import re
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, build_opener

SITE = "https://phonofilm.cc"
FEEDS = ("movie", "series", "asian")


class Cards(HTMLParser):
    def __init__(self):
        super().__init__()
        self.rows = {}
        self.path = None
        self.parts = []

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "a":
            self.path = None
            url = urlsplit(attrs.get("href") or "")
            if url.netloc and url.netloc != "phonofilm.cc":
                return
            if url.scheme not in ("", "https") or not re.fullmatch(r"/content/[\w%-]+/?", url.path):
                return
            self.path = url.path.rstrip("/")
            self.parts = [attrs.get("aria-label") or ""]
        elif tag == "img" and self.path and not any(self.parts):
            self.parts.append(attrs.get("alt") or "")

    def handle_data(self, data):
        if self.path:
            self.parts.append(data)

    def handle_endtag(self, tag):
        if tag == "a" and self.path:
            label = " ".join(" ".join(self.parts).split())[:240]
            if label and not re.search(r"\banime\b", label, re.I):
                self.rows[SITE + self.path] = label
            self.path = None


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def latest(kind):
    if kind not in FEEDS:
        raise ValueError("Unsupported category")
    parser = Cards()
    with build_opener(NoRedirect()).open(SITE + "/latest?type=" + kind, timeout=15) as response:
        html = response.read(8_000_001)
    if len(html) > 8_000_000:
        raise ValueError("Page too large")
    parser.feed(html.decode("utf-8"))
    parser.close()
    if not parser.rows:
        raise ValueError("No listing cards")
    return parser.rows


def revision(label):
    # A rating change alone is not a release.
    return tuple(re.findall(r"\b(?:s\d+e\d+(?:-e?\d+)?|season\s*\d+|episode\s*\d+)\b", label.lower()))


def changes(previous, current):
    return {url: label for url, label in current.items()
            if url not in previous or (revision(label) and revision(label) != revision(previous[url]))}
