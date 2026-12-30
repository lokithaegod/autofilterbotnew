"""Telegram-independent editor screens and per-message action state."""
import os
from dataclasses import dataclass, field

from helpers.track_manager import TrackPlan, clean_text, language_code
from helpers.output_name import output_name


def media_ids(messages):
    result = []
    for m in messages:
        media = m.video or m.document
        if not media:
            raise ValueError("A queued file is unavailable.")
        result.append((m.id, media.file_unique_id, media.file_size))
    return result


@dataclass
class Editor:
    queue: tuple
    identities: list
    filename: str
    plan: TrackPlan
    size: int
    video: str
    store: dict
    screen: str = "home"
    kind: str = "audio"
    page: int = 0
    selected: str = ""
    busy: bool = False
    revision: int = 0
    expires: float = 0
    actions: set = field(default_factory=set)
    note: str = ""
    listen: bool = False
    preview_index: int | None = None
    position: object = "beginning"
    slot: str = ""
    sync_session: object = None

    @classmethod
    def create(cls, queue, identities, filename, catalog, store):
        original = catalog["original"]
        plan = TrackPlan.build(original, catalog["uploads"])
        plan.validate()
        v = next(s for s in original["streams"] if s["codec_type"] == "video")
        video = f"{v.get('height', '?')}p · {v.get('codec_name', '?').upper()}"
        obj = cls(queue, identities, filename, plan, identities[0][-1], video, store)
        auto = store.get("auto")
        if auto in store.get("slots", {}):
            try:
                plan.apply(store["slots"][auto])
                obj.note = f"Applied preset {auto}. Review before muxing."
            except ValueError:
                obj.note = "Saved layout differs. Using Option C with all tracks."
        return obj

    def track(self):
        return next(t for t in self.plan.tracks if t.key == self.selected)

    def label(self, t):
        flag = ("⭐" if t.default else "✅") if t.keep else "❌"
        return f"{flag} {'New · ' if t.source else ''}{t.title}"

    def render(self):
        rows, lines = [], []
        self.actions.clear()
        self.revision += 1

        def row(*items):
            rows.append([(label, f"tm:{self.revision}:{act}") for label, act in items])
            self.actions.update(act for _, act in items)

        if self.note:
            lines.extend([self.note[:240], ""])
        if self.screen == "home":
            lines += ["🎬 CineBuddy • Track editor", f"{self.video} · {self.size/1e6:.1f} MB",
                      clean_text(os.path.basename(self.filename), 240)]
            for kind, heading in (("audio", "🔊 Audio"), ("subtitle", "💬 Subtitles")):
                group = self.plan.group(kind)
                lines += ["", f"{heading} · {sum(t.keep for t in group)}/{len(group)} kept"]
                lines.extend(self.label(t)[:95] for t in group[:5])
                if len(group) > 5:
                    lines.append(f"+ {len(group)-5} more")
            lines += ["", "⭐ Default · ❌ Removed",
                      "Start mux downloads the remaining video data."]
            row(("🔊 Audio", "audio"), ("💬 Subtitles", "subtitle"))
            row(("✏️ File name", "file"), ("🎬 Preview", "video"))
            row(("🧹 Option C", "clean"), ("💾 Presets", "presets"))
            row(("🎯 Subtitle sync", "sync"))
            row(("✅ Start mux", "mux"), ("Cancel", "cancel"))
        elif self.screen == "list":
            group = self.plan.group(self.kind)
            lines.append("🔊 Audio tracks" if self.kind == "audio" else "💬 Subtitle tracks")
            if not group:
                lines.append("No tracks found.")
            start = self.page * 6
            for n, t in enumerate(group[start:start+6], start+1):
                lines.append(f"{n}. {self.label(t)}")
                row((f"{n}. {self.label(t)}"[:48], "pick-" + t.key))
            nav = []
            if start:
                nav.append(("‹ Previous", "prev"))
            if start+6 < len(group):
                nav.append(("Next ›", "next"))
            if nav:
                row(*nav)
            if group:
                row(("Keep all", "keep"), ("Clean names", "reset"))
                row(("Rename all", "pattern"))
                if self.kind == "subtitle":
                    row(("Remove all embedded subtitles", "strip"))
            row(("‹ Back", "home"))
        elif self.screen == "track":
            t = self.track()
            lines += [f"{self.kind.title()} · {t.technical}", self.label(t),
                      f"Original title · {t.original_title or 'Untitled'}",
                      f"Language · {t.language}"]
            if t.bitrate:
                lines.append(f"{t.bitrate/1000:.0f} kb/s")
            if t.kind == "audio":
                if any(x is not t and x.signature == t.signature for x in self.plan.group("audio")):
                    lines.append("Similar audio metadata. Listen before removing a track.")
                row(("🎧 Listen 30s", "listen"), ("🎬 Video with audio", "video"))
            if t.kind == "subtitle" and t.source and t.keep:
                row(("🎯 Sync this subtitle", "sync"))
            row(("Rename", "rename"), ("Language", "language"))
            row(("⭐ Set default", "default"), ("Remove" if t.keep else "Restore", "toggle"))
            row(("↑ Earlier", "up"), ("↓ Later", "down"))
            row(("Option C title", "auto_title"), ("Original title", "original"))
            row(("‹ Tracks", "list"), ("Done", "home"))
        elif self.screen == "positions":
            lines.append("Choose a start time for the 30-second sample.")
            lines.append("Audio samples are stereo AAC. Final mux keeps original quality.")
            row(("Beginning", "beginning"), ("Middle", "middle"), ("Custom", "custom"))
            row(("‹ Back", "track" if self.selected else "home"))
        elif self.screen == "full":
            lines.append(f"Partial preview unavailable. Download the full {self.size/1e6:.1f} MB video for this sample?")
            row(("Download full video", "full"))
            row(("Retry partial", "retry"), ("Cancel preview", "home"))
        elif self.screen == "presets":
            lines += ["💾 Your presets", "Save names, languages, order, removals and defaults for matching files.",
                      "Automatic presets apply to private reviews only. Batches require explicit selection."]
            for slot in "123":
                saved = slot in self.store.get("slots", {})
                star = "⭐ " if saved and self.store.get("auto") == slot else ""
                row((f"{star}Preset {slot} · {'Saved' if saved else 'Empty'}", "slot-"+slot))
            row((f"Clean file tags · {'On' if self.plan.clean else 'Off'}", "tags"))
            row(("‹ Back", "home"))
        elif self.screen == "slot":
            lines.append(f"Preset {self.slot}")
            saved = self.store.get("slots", {}).get(self.slot)
            if saved:
                lines.append(f"{len(saved['tracks'])} tracks · {sum(not t['keep'] for t in saved['tracks'])} removed")
                row(("Apply", "load"), ("Disable auto" if self.store.get("auto") == self.slot else "Use automatically", "auto"))
                row(("Replace with current", "save"), ("Delete", "delete"))
            else:
                row(("Save current settings", "save"))
            row(("‹ Presets", "presets"))
        return "\n".join(lines), rows

    def change(self, action, text=""):
        self.note = ""
        if action in ("audio", "subtitle"):
            self.kind, self.page, self.screen = action, 0, "list"
        elif action in ("prev", "next"):
            self.page += 1 if action == "next" else -1
        elif action.startswith("pick-"):
            self.selected, self.screen = action[5:], "track"
        elif action in ("home", "list", "track", "presets"):
            self.screen = action
            if action in ("home", "list"):
                self.selected = ""
        elif action.startswith("slot-"):
            self.slot, self.screen = action[-1], "slot"
        elif action == "load":
            self.plan.apply(self.store["slots"][self.slot])
            self.screen, self.note = "home", f"Applied preset {self.slot}."
        elif action == "tags":
            self.plan.clean = not self.plan.clean
        elif action == "file":
            self.filename = os.path.join(os.path.dirname(self.filename), output_name(text))
        elif action == "pattern":
            group = self.plan.group(self.kind)
            names = [text.replace("{language}", t.language_name).replace("{format}", t.technical)
                     .replace("{n}", str(n)).strip() for n, t in enumerate(group, 1)]
            if any(not clean_text(name) or len(name) > 100 for name in names):
                raise ValueError("Each title must contain 1–100 characters.")
            for track, name in zip(group, names):
                track.custom = clean_text(name)
        elif action in ("keep", "strip", "reset", "clean"):
            for t in self.plan.tracks if action == "clean" else self.plan.group(self.kind):
                if action in ("reset", "clean"):
                    t.custom = ""
                elif (action == "keep" and not t.keep) or (action == "strip" and not t.source and t.keep):
                    self.plan.toggle(t)
            if action == "clean":
                self.plan.clean = True
                self.note = "Option C titles applied."
        elif action in ("listen", "video"):
            t = self.track() if self.selected else next((t for t in self.plan.group("audio") if t.default), None)
            self.preview_index = t.index if t else None
            self.listen, self.screen = action == "listen", "positions"
        else:
            t = self.track()
            if action == "toggle":
                self.plan.toggle(t)
            elif action == "default":
                self.plan.set_default(t)
            elif action in ("up", "down"):
                self.plan.move(t, -1 if action == "up" else 1)
                self.page = self.plan.group(t.kind).index(t) // 6
            elif action == "language":
                t.language = language_code(text)
            elif action == "rename":
                if not clean_text(text) or len(text) > 100:
                    raise ValueError("Enter 1–100 characters.")
                t.custom = clean_text(text)
            elif action in ("original", "auto_title"):
                t.custom = t.original_title if action == "original" else ""
