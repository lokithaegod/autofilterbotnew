"""Channel batch review. Only actions displayed on the current screen are valid."""
from dataclasses import dataclass, field, replace
from uuid import uuid4

from helpers.output_name import clean_site_tag

PAGE = 6


def label(post):
    name = " ".join(clean_site_tag(post["name"]).split())
    return name if len(name) <= 45 else name[:30] + "…" + name[-12:]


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

    @property
    def pairs(self):
        return [(self.videos[v], self.subtitles[self.selected[v]]) for v in sorted(self.selected)]

    def move(self, action):
        screen, page, video, subtitle = action
        options = dict(screen=screen, page=page, video=video, subtitle=subtitle,
                       token=uuid4().hex, actions=[], alias=None)
        if screen in ("confirm", "remember"):
            options.update(screen="home", selected={**self.selected, video: subtitle},
                           manual=self.manual | {video})
        return replace(self, **options)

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
        if self.screen == "home":
            if self.manual:
                lines.append(f"Manual pairs included · {len(self.manual)}")
            if missing:
                lines.append("Fix unmatched files or approve only the matched videos.")
                rows.append([button(f"🔧 Fix unmatched files ({len(missing)})", "missing")])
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
        elif self.screen == "check":
            v, sub = self.videos[self.video], self.subtitles[self.subtitle]
            lines.extend(["🎬 " + v["name"][:500], "📝 " + sub["name"][:500],
                          "", "Manual pairing overrides automatic matching. Check the title, year, episode and edition. Timing may differ.",
                          "This changes only this video. Nothing is queued until batch approval."])
            rows.append([button("✅ Confirm pair", "confirm", 0, self.video, self.subtitle)])
            if self.alias:
                scope, alias, title = self.alias
                lines.append(f"Remember now for future batches ({scope}): {alias} → {title}")
                rows.append([button("✅ Confirm & remember", "remember", 0, self.video, self.subtitle)])
            rows.append([button("‹ Choose another subtitle", "subs", self.page, self.video)])
            rows.append([button("Back to batch", "home")])
        else:
            if self.screen == "subs":
                items = sorted(self.subtitles)
                lines.extend(["🎬 " + self.videos[self.video]["name"][:250], "Choose a subtitle."])
                if not items:
                    lines.append("Back to batch → Add more files to send subtitles." if self.private else
                                 "No usable subtitles. Select a range that includes the subtitle posts.")
            elif self.screen == "blocked":
                items = self.blocked
                lines.append("Skipped files")
            else:
                items = missing if self.screen == "missing" else sorted(self.selected)
                lines.append("Choose a video to set or change its subtitle.")
            offset = self.page * PAGE
            for number, item in enumerate(items[offset:offset + PAGE], 1):
                if self.screen == "blocked":
                    lines.append(item[:230])
                    continue
                if self.screen == "subs":
                    post = self.subtitles[item]
                    lines.append(f"{number}. {post['name'][:200]}")
                    rows.append([button(f"{number}. {label(post)}", "check", self.page, self.video, item)])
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
            nav = []
            if offset:
                nav.append(button("‹ Previous", self.screen, self.page - 1, self.video))
            if offset + PAGE < len(items):
                nav.append(button("Next ›", self.screen, self.page + 1, self.video))
            if nav:
                lines.append(f"Page {self.page + 1} of {(len(items) + PAGE - 1) // PAGE}")
                rows.append(nav)
            rows.append([button("Back to batch", "home")])
        return "\n".join(clean_site_tag(line) for line in lines), rows
