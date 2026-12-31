"""Small process-local timing samples. No message, filename or URL retention."""
from collections import defaultdict, deque
from time import monotonic

samples = defaultdict(lambda: deque(maxlen=20))


class Timer:
    def __init__(self, name):
        self.name = name
        self.start = self.last = monotonic()
        self.parts = {}

    def mark(self, stage):
        now = monotonic()
        self.parts[stage] = now - self.last
        self.last = now

    def finish(self):
        samples[self.name].append((monotonic() - self.start, self.parts.copy()))


def report():
    lines = ["Average processing time since restart · up to 20 samples each"]
    for name in ("Addsubs", "Video join", "Audio mux", "Channel mux", "Batch mux", "Msone"):
        rows = samples.get(name)
        if not rows:
            lines.append(f"{name} · no samples yet")
            continue
        total = sum(duration for duration, _ in rows) / len(rows)
        lines.append(f"{name} · {len(rows)} samples · {total:.1f}s/job")
        keys = dict.fromkeys(k for _, parts in rows for k in parts)
        for key in keys:
            values = [parts[key] for _, parts in rows if key in parts]
            lines.append(f"  {key} · {sum(values)/len(values):.1f}s")
    return "\n".join(lines)
