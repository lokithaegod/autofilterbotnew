"""Per-job counters. Telegram callbacks never wait for status message edits."""
import math
import time


def bar(percent):
    filled = percent // 10
    return "█" * filled + "░" * (10 - filled)


def clock(seconds):
    minutes, seconds = divmod(math.ceil(max(0, seconds)), 60)
    hours, minutes = divmod(minutes, 60)
    return f"{hours:02}:{minutes:02}:{seconds:02}"


class ChannelProgress:
    def __init__(self, token):
        self.token = token
        self.stage("Checking source")

    def stage(self, label, *, video_time=False):
        self.label = label
        self.video_time = video_time
        self.started = time.monotonic()
        self.current = self.total = 0
        return self.update

    async def update(self, current, total):
        if current < self.current:
            self.started = time.monotonic()
        self.current = max(0, current)
        self.total = total if total and math.isfinite(total) and total > 0 else 0

    def render(self):
        elapsed = max(time.monotonic() - self.started, 0.001)
        if not self.current and not self.total:
            return f"{self.label} · elapsed {clock(elapsed)}"
        speed = self.current / elapsed
        percent = min(100, int(100 * self.current / self.total)) if self.total else 0
        lines = [self.label]
        if self.total:
            lines.append(f"{bar(percent)}  {percent}%")
        if self.video_time:
            amount = clock(self.current)
            if self.total:
                amount += " / " + clock(self.total)
            rate = f"{speed:.2f}×"
        else:
            amount = f"{self.current / 1e6:.1f}"
            if self.total:
                amount += f" / {self.total / 1e6:.1f}"
            amount += " MB"
            rate = f"{speed / 1e6:.2f} MB/s"
        eta = clock((self.total - self.current) / speed) if speed and self.total else "calculating…"
        lines.extend([amount, f"Speed {rate} · ETA {eta}"])
        return "\n".join(lines)
