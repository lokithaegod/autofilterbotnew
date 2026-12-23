"""Offline Telegram doubles, real HTTP range reader, FFprobe, FFmpeg and mux validation."""
import asyncio
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch


class TelegramError(Exception):
    pass


# Don't start the bot or connect to MongoDB during test discovery.
with patch.dict(sys.modules, {
    "pyrogram.errors": SimpleNamespace(RPCError=TelegramError, InternalServerError=TelegramError,
                                        FloodWait=type("FloodWait", (TelegramError,), {})),
    "helpers.display_progress": SimpleNamespace(edit_mux_progress=AsyncMock(), stage_progress=lambda *a, **k: AsyncMock()),
    **{name: MagicMock() for name in ("pyrogram.types", "config", "__init__", "helpers.utils", "ffmpeg")},
}):
    from helpers import manual_preview as manual
    from helpers.ffmpeg_helper import MergeSubNew
    from helpers.mux_integrity import MuxIntegrityError, probe_media
    from helpers.subtitle_preview import PreviewStreamError
    from helpers import subtitle_preview as preview_module


@unittest.skipUnless(shutil.which("ffprobe") and shutil.which("ffmpeg"), "needs FFmpeg and FFprobe")
class ManualPreviewTests(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        directory = tempfile.TemporaryDirectory()
        cls.addClassCleanup(directory.cleanup)
        cls.source = Path(directory.name) / "movie.mkv"
        cls.sub = cls.source.with_suffix(".srt")
        cls.sub.write_text("1\n00:00:01,000 --> 00:00:03,000\nTest\n", encoding="utf-8")
        subprocess.run([
            "ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc2=size=96x64:rate=5:duration=32",
            "-f", "lavfi", "-i", "sine=duration=32", "-i", str(cls.sub),
            "-c:v", "libx264", "-threads", "1", "-c:a", "aac", "-c:s", "srt",
            "-metadata:s:s:0", "language=eng", str(cls.source),
        ], check=True)

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(directory.name)
        self.movie = SimpleNamespace(id=7, document=None, video=SimpleNamespace(
            file_size=self.source.stat().st_size, file_unique_id="source_A-1"))
        self.downloads = self.streams = 0
        self.failures = 2
        self.active = True

    async def stream_media(self, movie, **kwargs):
        self.streams += 1
        if self.streams > self.failures:
            yield self.source.read_bytes()

    async def download_media(self, message, file_name, **kwargs):
        if message is self.movie:
            self.downloads += 1
            shutil.copyfile(self.source, file_name)
        else:
            shutil.copyfile(self.sub, file_name)
        return file_name

    def preview(self, position="skip"):
        return manual.manual_preview(self, self.movie, 42, object(), [self.sub], position, lambda: self.active)

    async def test_retry_recovers_without_full_download(self):
        self.failures = 1
        async with self.preview() as (_, _, tracks):
            self.assertEqual(tracks[0]["index"], 2)
        self.assertEqual((self.streams, self.downloads), (2, 0))

    async def test_skip_download_reuse_and_mux(self):
        async with self.preview() as (sample, _, tracks):
            self.assertIsNone(sample)
            self.assertEqual(tracks[0]["tags"]["language"], "eng")
        cached = manual.cached_video(42, self.movie)
        self.assertTrue(cached)
        self.assertIsNone(manual.cached_video(43, self.movie))
        async with self.preview() as (_, _, again):
            self.assertEqual(again, tracks)
        self.assertEqual((self.streams, self.downloads), (2, 1))
        with patch.dict(sys.modules, {"helpers.subtitle_preview": preview_module}):
            output = await MergeSubNew(cached, str(self.sub), 42, [cached, str(self.sub)], output_path="out.mkv")
        streams = (await probe_media(output))["streams"]
        self.assertEqual([s["tags"]["language"] for s in streams if s["codec_type"] == "subtitle"], ["mal", "eng"])
        for selector in ("v", "a"):
            def payload(path):
                return subprocess.check_output(["ffmpeg", "-v", "error", "-i", str(path), "-map",
                                                "0:" + selector, "-c", "copy", "-f", "data", "-"])
            self.assertEqual(payload(self.source), payload(output))
        self.movie.video.file_unique_id = "replaced"
        self.assertIsNone(manual.cached_video(42, self.movie))
        self.movie.video.file_unique_id = "source_A-1"
        Path(cached).write_bytes(b"short")
        self.assertIsNone(manual.cached_video(42, self.movie))

    async def test_sample_from_local_copy(self):
        async with self.preview("beginning") as (sample, _, tracks):
            self.assertEqual(tracks[0]["index"], 2)
            self.assertAlmostEqual(float((await probe_media(sample))["format"]["duration"]), 30, delta=0.5)
        self.assertFalse(sample.exists())
        self.assertEqual(self.downloads, 1)

    async def test_invalid_time_does_not_download(self):
        self.failures = 0
        with self.assertRaisesRegex(ValueError, "past the end"):
            async with self.preview(90000):
                self.fail("invalid position")
        self.assertEqual(self.downloads, 0)

    async def test_queue_cancelled_before_retry(self):
        async def cancel(*args, **kwargs):
            self.active = False
            raise PreviewStreamError("interrupted")
        with patch.object(manual, "preview_subtitle_tracks", cancel), self.assertRaisesRegex(ValueError, "Queue changed"):
            async with self.preview():
                self.fail("cancelled")
        self.assertEqual(self.downloads, 0)

    async def test_incomplete_download_never_cached(self):
        async def truncated(message, file_name, **kwargs):
            Path(file_name).write_bytes(b"short")
            return file_name
        with patch.object(self, "download_media", truncated), patch.object(asyncio, "sleep", AsyncMock()):
            with self.assertRaisesRegex(MuxIntegrityError, "3 attempts"):
                async with self.preview():
                    self.fail("accepted truncated video")
        self.assertIsNone(manual.cached_video(42, self.movie))

    async def test_cancel_during_fallback(self):
        async def interrupted(message, file_name, progress):
            self.active = False
            await progress(1, 100)
            self.fail("continued after cancellation")
        with patch.object(self, "download_media", interrupted), patch.object(asyncio, "sleep", AsyncMock()):
            with self.assertRaisesRegex(ValueError, "cancelled"):
                async with self.preview():
                    self.fail("cancelled download reached track picker")
        self.assertIsNone(manual.cached_video(42, self.movie))

    async def test_upload_failure_does_not_repeat_preview(self):
        self.failures = 0
        with self.assertRaisesRegex(PreviewStreamError, "upload failed"):
            async with self.preview():
                raise PreviewStreamError("upload failed")
        self.assertEqual((self.streams, self.downloads), (1, 0))
