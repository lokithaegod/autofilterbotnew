"""Build a small, separate preview using only generated filenames."""
from pathlib import Path
from tempfile import TemporaryDirectory
from contextlib import asynccontextmanager

from helpers.subtitle_preview import clip_cues, media_command, timestamp
from helpers.sync_check import sample_starts


@asynccontextmanager
async def highlights(video, cues, duration, *, starts=None, burn=False):
    points = starts if starts is not None else sample_starts(cues, duration, 3)
    if not points:
        raise ValueError("No visible cues.")
    with TemporaryDirectory(prefix="cb-scenes-") as tmp:
        folder = Path(tmp)
        clips, timeline = [], []
        offset = 0
        for n, point in enumerate(points):
            start = max(0, min(point, duration-10000)) if duration else max(0, point)
            seconds = min(10, (duration-start)/1000) if duration else 10
            if seconds <= 0:
                raise ValueError("Preview outside video.")
            target = folder / f"{n}.mkv"
            await media_command("ffmpeg", "-nostdin", "-v", "error", "-ss", str(start/1000),
                                "-i", str(video), "-map", "0:v:0", "-map", "0:a:0?",
                                "-t", str(seconds), "-vf", r"scale=-2:min(480\,ih)",
                                "-c:v", "libx264", "-preset", "ultrafast", "-threads", "2",
                                "-c:a", "aac", str(target))
            clips.append(f"file '{target.name}'\nduration {seconds}\n")
            for a, b, body in cues:
                left, right = max(0, a-start), min(round(seconds*1000), b-start)
                if left < right:
                    timeline.append((offset+left, offset+right, body))
            offset += round(seconds*1000)
        manifest = folder / "list.txt"
        manifest.write_text("".join(clips))
        sub = folder / "sample.srt"
        sub.write_text(clip_cues(timeline, 0, 30), encoding="utf-8")
        args = ["-c", "copy"]
        if timeline:
            if burn:
                args = ["-vf", f"subtitles={sub}", "-c:v", "libx264", "-threads", "2",
                        "-preset", "ultrafast", "-c:a", "copy"]
            else:
                args = ["-i", str(sub), "-map", "0:v", "-map", "0:a?", "-map", "1:s",
                        "-c", "copy", "-disposition:s:0", "default", "-metadata:s:s:0", "language=mal"]
        output = folder / "preview.mkv"
        await media_command("ffmpeg", "-nostdin", "-v", "error", "-f", "concat", "-safe", "1",
                            "-i", str(manifest), *args, str(output))
        yield output
