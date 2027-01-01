"""Channel batch review. Only actions displayed on the current screen are valid."""
from dataclasses import dataclass, field, replace
from uuid import uuid4
import re
import time
import unicodedata
from difflib import SequenceMatcher
from functools import lru_cache

from helpers.output_name import clean_site_tag

PAGE = 6


def label(post):
    name = " ".join(clean_site_tag(post["name"]).split())
    return name if len(name) <= 45 else name[:30] + "…" + name[-12:]


def words(text):
    text = unicodedata.normalize("NFKC", text).casefold()
    text = re.sub(r"s0*(\d+)[ ._-]*e0*(\d+)", r"s\1e\2", text)
    return " ".join("".join(c if c.isalnum() or unicodedata.category(c).startswith("M")
                            else " " for c in text).split())


@dataclass(frozen=True)
class Info:
    title: str = ""
    marker: str = ""
    year: str = ""
    cut: frozenset = frozenset()
    source: str = ""
    explicit: bool = False

    @property
    def series(self):
        return self.marker.startswith("s")

    @property
    def season(self):
        return self.marker.partition("e")[0] if self.series else ""


def metadata(post, subtitle, mux, aliases):
    name = mux.pair_name(post)
    key = mux.apply_title_alias(mux.batch_media_key(name, subtitle), aliases, name)
    title, _, marker = (key or "").rpartition(":")
    year = marker if marker.isdigit() else mux.episode_year(name) or ""
    tag = re.search(r"(?i)blu[ ._-]?ray|br[ ._-]?rip|web[ ._-]?(?:dl|rip)|hdtv|dvdrip", name)
    source = words(tag[0]).replace(" ", "") if tag else ""
    return Info(title, marker, year, frozenset(mux.release_cut(name)), source,
                bool(mux.EPISODE.search(mux.pairing_name(name))))


@lru_cache(maxsize=16384)
def titles(title):
    return frozenset(t.strip() for t in re.split(r"\b(?:aka|a k a)\b", title) if t.strip())


def same_title(left, right):
    return bool(titles(left.title) & titles(right.title))


@lru_cache(maxsize=32768)
def likeness(a, b):
    if a == b:
        return 1
    if not a or not b or min(len(a), len(b)) < .6 * max(len(a), len(b)):
        return 0
    if re.findall(r"\d+", a) != re.findall(r"\d+", b):
        return 0
    return SequenceMatcher(None, a[:160], b[:160]).ratio()


def query_rank(terms, text):
    tokens = text.split()
    rank = 0
    for term in terms:
        if term in tokens:
            continue
        if re.fullmatch(r"s\d+e\d+|(?:19|20)\d{2}", term):
            return None
        if term in text:
            rank += 1
        elif len(term) >= 4 and any(likeness(term, t) >= (.75 if len(term) == 4 else .8)
                                    for t in tokens if len(t) >= 4):
            rank += 2
        else:
            return None
    return rank


def score(video, sub):
    if not video.title or not sub.title or video.series != sub.series:
        return 0
    if video.series and video.marker != sub.marker:
        return 0
    if video.year and sub.year and video.year != sub.year:
        return 0
    if video.cut != sub.cut:
        return 0
    similarity = max((likeness(a, b) for a in titles(video.title)
                      for b in titles(sub.title)), default=0)
    if similarity < .68:
        return 0
    return (round(100 * similarity) + 40 * same_title(video, sub)
            + 20 * bool(video.year and video.year == sub.year)
            + 10 * bool(video.source and video.source == sub.source) + int(video.series))


@dataclass
class Review:
    start: int
    end: int
    channel: int
    videos: dict
    subtitles: dict
    selected: dict
    reasons: dict
    blocked: list
    manual: frozenset = frozenset()
    screen: str = "home"
    page: int = 0
    video: int = 0
    subtitle: int = 0
    token: str = field(default_factory=lambda: uuid4().hex)
    actions: list = field(default_factory=list)
    private: bool = False
    alias: tuple | None = None

    info: dict = field(default_factory=dict)
    query: str = ""
    mode: str = "all"
    origin: tuple = ()
    prompt: tuple = ()
    catalog: str = ""
    found: frozenset = frozenset()
    search_text: dict = field(default_factory=dict)

    def expanded(self, records, mux, aliases, status):
        # Private and channel message numbers can overlap. Keep imported IDs separate.
        subs, info, texts = self.subtitles.copy(), self.info.copy(), self.search_text.copy()
        known = {p.get("file_unique_id") for p in subs.values()}
        for post in records:
            if post.get("file_unique_id") and post["file_unique_id"] in known:
                continue
            sid = -post["message_id"] if self.private else post["message_id"]
            if sid in subs:
                continue
            subs[sid] = post
            info[True, sid] = metadata(post, True, mux, aliases)
            texts[True, sid] = self.index_text(post, info[True, sid])
            known.add(post.get("file_unique_id"))
        return replace(self, subtitles=subs, info=info, search_text=texts,
                       catalog=status, token=uuid4().hex, prompt=(), actions=[])

    @staticmethod
    def index_text(post, info):
        return words(" ".join((post["name"], post.get("match_name") or "", info.title, info.marker)))

    def find_missing(self):
        groups = {}
        for sid in self.subtitles:
            sub = self.info[True, sid]
            groups.setdefault(sub.marker if sub.series else sub.year, set()).add(sub)
        found = set()
        for vid in self.videos.keys() - self.selected.keys():
            v = self.info[False, vid]
            keys = [v.marker] if v.series else ([v.year, ""] if v.year else list(groups))
            if any(score(v, sub) for k in keys for sub in groups.get(k, ())):
                found.add(vid)
        return replace(self.move(("missing", 0, 0, 0)), found=frozenset(found),
                       mode="suggested", query="")

    def prepare(self, mux, aliases):
        self.info = {(sub, i): metadata(post, sub, mux, aliases)
                     for sub, posts in ((False, self.videos), (True, self.subtitles))
                     for i, post in posts.items()}

        self.search_text = {(sub, i): self.index_text(post, self.info[sub, i])
                            for sub, posts in ((False, self.videos), (True, self.subtitles))
                            for i, post in posts.items()}

    def listing(self):
        if self.screen == "blocked":
            return self.blocked, set()
        subs = self.screen == "subs"
        posts = self.subtitles if subs else self.videos
        used = set(self.selected.values()) if subs else set(self.selected)
        video = self.info.get((False, self.video), Info())
        terms = words(self.query).split()
        result, scores, ranks = [], {}, {}
        for i in sorted(posts):
            if self.screen == "missing" and i in used or self.screen == "matched" and i not in used:
                continue
            info = self.info.get((subs, i), Info())
            if self.mode == "suggested" and i not in self.found:
                continue
            if self.mode == "unused" and i in used:
                continue
            if self.mode == "movies" and info.series or self.mode == "series" and not info.series:
                continue
            if self.mode == "title" and not same_title(video, info):
                continue
            if self.mode == "year" and (not video.year or video.year != info.year):
                continue
            if self.mode == "episode" and (not video.series or video.marker != info.marker):
                continue
            if terms:
                text = self.search_text.get((subs, i)) or self.index_text(posts[i], info)
                if subs and same_title(video, info):
                    text += " " + words(video.title)
                rank = query_rank(terms, text)
                if rank is None:
                    continue
                ranks[i] = rank
            result.append(i)
            if subs and self.mode != "plain":
                scores[i] = score(video, info)
        if terms:
            result.sort(key=ranks.get)
        best_rank = min(ranks.values(), default=0)
        top = sorted((i for i in result if scores.get(i) and ranks.get(i, 0) == best_rank), key=lambda i: (ranks.get(i, 0), -scores[i]))[:5]
        if self.mode == "best":
            return top, set(top)
        return top + [i for i in result if i not in top], set(top)

    def series_pairs(self):
        left = self.info.get((False, self.video), Info())
        right = self.info.get((True, self.subtitle), Info())
        if (not left.series or left.marker != right.marker or not left.explicit or not right.explicit
                or left.cut != right.cut or (left.year and right.year and left.year != right.year)):
            return {}
        by_episode = {}
        for sid in self.subtitles:
            sub = self.info[True, sid]
            if (sub.explicit and sub.title == right.title and sub.season == right.season
                    and sub.year == right.year and sub.cut == right.cut):
                by_episode.setdefault(sub.marker, []).append(sid)
        out = {}
        for vid in sorted(self.videos):
            v = self.info[False, vid]
            if (vid in self.selected or not v.explicit or v.title != left.title
                    or v.season != left.season or v.cut != left.cut or v.year != left.year):
                continue
            matches = by_episode.get(v.marker, ())
            if len(matches) == 1:
                out[vid] = matches[0]
        if self.selected.get(self.video, out.get(self.video)) != self.subtitle:
            return {}
        return out

    def answer(self, kind, value):
        value = " ".join(value.split())
        if kind in ("global", "search"):
            if not words(value) or len(value) > 100:
                raise ValueError("Enter a title, year or episode in up to 100 characters.")
            return replace(self, query=value, mode="all" if kind == "global" else self.mode, page=0, prompt=(), token=uuid4().hex, actions=[])
        pages = max(1, (len(self.listing()[0])+PAGE-1)//PAGE)
        if not re.fullmatch("[0-9]{1,6}", value) or not 1 <= int(value) <= pages:
            raise ValueError(f"Enter a page from 1 to {pages}.")
        return replace(self, page=int(value)-1, prompt=(), token=uuid4().hex, actions=[])

    @property
    def pairs(self):
        return [(self.videos[v], self.subtitles[self.selected[v]]) for v in sorted(self.selected)]

    def move(self, action):
        screen, page, video, subtitle = action
        options = dict(screen=screen, page=page, video=video, subtitle=subtitle,
                       token=uuid4().hex, actions=[], alias=None, prompt=())
        if screen.startswith("filter_"):
            mode = screen[7:]
            options.update(screen=self.screen, video=self.video, mode=mode,
                           query="" if mode == "plain" else self.query)
        elif screen == "subs" and self.screen in ("missing", "matched"):
            options.update(origin=(self.screen, self.page, self.mode, self.query), mode="all", query="")
        elif screen == "return":
            previous, pos, mode, query = self.origin
            options.update(screen=previous, page=pos, mode=mode, query=query, origin=())
        elif screen == "home":
            options.update(query="", mode="all", origin=())
        elif screen == "apply_series":
            pairs = self.series_pairs()
            options.update(screen="home", selected={**self.selected, **pairs},
                           manual=self.manual.union(pairs), query="", mode="all", origin=())
        if screen in ("confirm", "remember"):
            options.update(screen="home", selected={**self.selected, video: subtitle},
                           manual=self.manual | {video}, query="", mode="all", origin=())
        return replace(self, **options)

    def warning(self, sid):
        v = self.info.get((False, self.video), Info())
        s = self.info.get((True, sid), Info())
        if v.source and s.source and v.source != s.source:
            return f"⚠ {v.source.upper()} / {s.source.upper()} · Verify timing"
        return ""

    def render(self):
        rows = []
        self.actions.clear()

        def button(text, screen, page=0, video=0, subtitle=0):
            prefix = "pbpair" if self.private else "cmrange"
            data = f"{prefix}:{self.token}:{len(self.actions)}"
            self.actions.append((screen, page, video, subtitle))
            return text, data

        missing = sorted(self.videos.keys() - self.selected.keys())
        matched = len(self.selected)
        heading = "Private batch · Files return to this chat" if self.private else f"Posts {self.start}–{self.end}"
        lines = [f"🎬 CineBuddy · {heading}",
                 f"Videos {len(self.videos) + len(self.blocked)} · Subtitles {len(self.subtitles)}",
                 f"Matched {matched} · Unmatched {len(missing)} · Skipped {len(self.blocked)}", ""]
        if self.catalog:
            lines.append(self.catalog)
        if self.screen == "home":
            if self.manual:
                lines.append(f"Manual pairs included · {len(self.manual)}")
            if missing:
                lines.append("Fix unmatched files or approve only the matched videos.")
                rows.append([button(f"🔧 Fix unmatched files ({len(missing)})", "missing")])
                rows.append([button("🔎 Find all missing", "find")])
            if matched:
                rows.append([button(f"📋 View matched files ({matched})", "matched")])
            if self.blocked:
                rows.append([button(f"Skipped files ({len(self.blocked)})", "blocked")])
            if matched:
                label_text = "Continue to preview" if self.private else "Approve matched files"
                rows.append([button(f"✅ {label_text} ({matched})", "approve")])
            else:
                lines.append("No matches ready for approval.")
            if self.private:
                rows.append([button("➕ Add more files", "collect")])
            rows.append([button("Cancel batch" if self.private else "Cancel review", "cancel")])
        elif self.screen == "series_review":
            pairs = self.series_pairs()
            lines.append(f"Pair {len(pairs)} unmatched videos in this season? Existing pairs stay unchanged.")
            lines.append("Only unique episode matches are included. Verify timing before approval.")
            for vid, sid in list(pairs.items())[:8]:
                lines.append(f"{label(self.videos[vid])} → {label(self.subtitles[sid])}")
            if len(pairs) > 8:
                lines.append(f"+ {len(pairs)-8} more. Check View matched files before approval.")
            if pairs:
                rows.append([button(f"✅ Pair {len(pairs)} videos", "apply_series", 0, self.video, self.subtitle)])
            rows.append([button("‹ Back to pair", "check", self.page, self.video, self.subtitle)])
        elif self.screen == "check":
            v, sub = self.videos[self.video], self.subtitles[self.subtitle]
            lines.extend(["🎬 " + v["name"][:500], "📝 " + sub["name"][:500],
                          "", "Manual pairing overrides automatic matching. Check the title, year, episode and edition. Timing may differ.",
                          "This changes only this video. Nothing is queued until batch approval."])
            warning = self.warning(self.subtitle)
            if warning:
                lines.append(warning)
            rows.append([button("✅ Confirm pair", "confirm", 0, self.video, self.subtitle)])
            pairs = self.series_pairs()
            if pairs and (len(pairs) > 1 or self.video in self.selected):
                rows.append([button("⚡ Pair entire season", "series_review", self.page, self.video, self.subtitle)])
            if self.alias:
                scope, alias, title = self.alias
                lines.append(f"Remember now for future batches ({scope}): {alias} → {title}")
                rows.append([button("✅ Confirm & remember", "remember", 0, self.video, self.subtitle)])
            rows.append([button("‹ Choose another subtitle", "subs", self.page, self.video)])
            rows.append([button("Back to batch", "home")])
        else:
            items, top = self.listing()
            if self.screen == "subs":
                lines.extend(["🎬 " + self.videos[self.video]["name"][:250], "Choose a subtitle."])
                if not self.subtitles:
                    lines.append("Back to batch → Add more files to send subtitles." if self.private else
                                 "No usable subtitles. Select a range that includes the subtitle posts.")
            elif self.screen == "blocked":
                lines.append("Skipped files")
            else:
                lines.append("Choose a video to set or change its subtitle.")
            if self.screen != "blocked":
                if self.mode == "suggested":
                    lines.append(f"Suggestions for {len(items)} unmatched videos. Choose each pair to confirm.")
                if self.query:
                    lines.append(f"Search · {self.query}")
                if self.mode not in ("all", "plain"):
                    lines.append(f"Filter · {self.mode}")
                if top:
                    lines.append("⭐ Suggested matches · check timing")
                if not items:
                    lines.append("No results. Try Show all.")
            offset = self.page * PAGE
            for number, item in enumerate(items[offset:offset + PAGE], 1):
                if self.screen == "blocked":
                    lines.append(item[:230])
                    continue
                if self.screen == "subs":
                    post = self.subtitles[item]
                    star = "⭐ " if item in top else ""
                    lines.append(f"{number}. {star}{post['name'][:200]}")
                    if star and self.warning(item):
                        lines.append(self.warning(item))
                    rows.append([button(f"{number}. {star}{label(post)}", "check", self.page, self.video, item)])
                else:
                    post = self.videos[item]
                    detail = self.reasons.get(item, "No automatic match")
                    if item in self.selected:
                        detail = "→ " + self.subtitles[self.selected[item]]["name"][:155]
                    sources = [post]
                    if item in self.selected:
                        sources.append(self.subtitles[self.selected[item]])
                    for source in sources:
                        if source.get("match_name") and source["match_name"] != source.get("item", (None, source["name"]))[1]:
                            detail += "\nCaption · " + source["match_name"][:85]
                    lines.append(f"{number}. {post['name'][:155]}\n{detail[:160]}")
                    rows.append([button(f"{number}. {label(post)}", "subs", 0, item)])
            if self.screen != "blocked":
                target = "subtitle" if self.screen == "subs" else "video"
                rows.append([button(f"🔍 Search {target}", "search"), button("Show all", "filter_plain")])
                if self.screen == "subs":
                    rows.append([button("🌐 Search channel", "global"), button("📎 Add SRT / link", "attach")])
                    rows.append([button("⭐ Best matches", "filter_best")])
                    rows.append([button("Same title", "filter_title"), button("Same year", "filter_year"),
                                 button("Same episode", "filter_episode")])
                filters = [button("Movies", "filter_movies"), button("Series", "filter_series")]
                if self.screen == "subs":
                    filters.append(button("Unpaired", "filter_unused"))
                rows.append(filters)
            nav = []
            last = (len(items)-1)//PAGE
            if offset:
                nav.append(button("« First", self.screen, 0, self.video))
                nav.append(button("‹ Previous", self.screen, self.page - 1, self.video))
            if offset + PAGE < len(items):
                nav.append(button("Next ›", self.screen, self.page + 1, self.video))
                nav.append(button("Last »", self.screen, last, self.video))
            if nav:
                lines.append(f"Page {self.page + 1} of {(len(items) + PAGE - 1) // PAGE}")
                rows.append(nav)
                rows.append([button("🔢 Jump to page", "jump")])
            if self.screen == "subs" and self.origin:
                rows.append([button("‹ Back to videos", "return")])
            rows.append([button("Back to batch", "home")])
        return "\n".join(clean_site_tag(line) for line in lines), rows


async def ask_input(message, review, kind, error=""):
    from pyrogram.types import ForceReply
    from helpers.telegram_flood import paced_send
    target = "subtitle" if review.screen == "subs" else "video"
    hint = ("Reply with the page number." if kind == "jump" else
            f"Search {target} · Reply with a title, year or episode (e.g. S01E05).")
    if kind == "attach":
        hint = "Reply with a CB Files post link or subtitle. You can also forward an SRT within 2 minutes."
    if kind == "global":
        hint = "Search CB Files and batch · Reply with a title, year or episode."
    sent = await paced_send(message.chat.id, message.reply_text, error or hint, reply_markup=ForceReply())
    review.prompt = (sent.id, kind, time.monotonic() + 120) if kind == "attach" else (sent.id, kind)
