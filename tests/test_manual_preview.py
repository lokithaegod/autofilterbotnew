"""Offline Telegram doubles, real local range staging, FFprobe, FFmpeg and mux validation."""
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
    "pyrogram.errors": SimpleNamespace(MessageNotModified=TelegramError, RPCError=TelegramError, InternalServerError=TelegramError,
                                        FloodWait=type("FloodWait", (TelegramError,), {})),
    "helpers.display_progress": SimpleNamespace(edit_mux_progress=AsyncMock(), stage_progress=lambda *a, **k: AsyncMock()),
    **{name: MagicMock() for name in ("pyrogram.types", "config", "__init__", "helpers.utils", "ffmpeg")},
}):
    from helpers import manual_preview as manual
    from helpers.partial_video import NeedsApproval, PartialVideo
    from helpers.subtitle_preview import CHUNK_SIZE
    sys.modules.update({name: MagicMock() for name in (
        "pyrogram", "pyromod.exceptions", "pyromod.types", "pyromod.listen", "helpers.database",
        "bot", "plugins.mergeVideo", "plugins.mergeVideoAudio",
        "plugins.streams_extractor", "plugins.usettings",
    )})
    sys.modules["pyromod.listen"].Client.on_callback_query.return_value = lambda handler: handler
    sys.modules.update({name: MagicMock() for name in (
        "hachoir.metadata", "hachoir.parser", "helpers.rclone_upload", "helpers.uploader", "PIL",
        "pyrogram.errors.exceptions.flood_420", "pyrogram.errors.rpc_error",
    )})
    sys.modules["helpers.display_progress"].Progress = MagicMock()
    from plugins import mergeVideoSub as merger
    from plugins import cb_handler as callbacks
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
        cls.sub.write_text("1\n00:00:01,000 --> 00:00:03,000\nTest\n\n2\n00:00:49,000 --> 00:00:51,000\nMiddle\n", encoding="utf-8")
        subprocess.run([
            "ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc2=size=640x360:rate=24:duration=96",
            "-f", "lavfi", "-i", "sine=duration=96", "-i", str(cls.sub),
            "-c:v", "libx264", "-preset", "ultrafast", "-threads", "1", "-c:a", "aac", "-c:s", "srt",
            "-metadata:s:s:0", "language=eng", str(cls.source),
        ], check=True)

        cls.mp4 = cls.source.with_suffix(".mp4")
        subprocess.run(["ffmpeg", "-v", "error", "-i", str(cls.source), "-map", "0", "-c", "copy",
                        "-c:s", "mov_text", str(cls.mp4)], check=True)

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(directory.name)
        self.movie = SimpleNamespace(id=7, document=None, video=SimpleNamespace(
            file_name="Movie.mkv", file_size=self.source.stat().st_size, file_unique_id="source_A-1"))
        self.downloads = self.streams = 0
        self.failures = 0
        self.offsets = []
        self.active = True

    async def stream_media(self, movie, **kwargs):
        self.streams += 1
        if self.streams > self.failures:
            with self.source.open("rb") as data:
                data.seek(kwargs["offset"] * CHUNK_SIZE)
                for _ in range(kwargs["limit"]):
                    self.offsets.append(data.tell() // CHUNK_SIZE)
                    yield data.read(CHUNK_SIZE)

    async def download_media(self, message, file_name, **kwargs):
        if message is self.movie:
            self.downloads += 1
            shutil.copyfile(self.source, file_name)
        else:
            shutil.copyfile(self.sub, file_name)
        return file_name

    def preview(self, position="skip", approved=False):
        return manual.manual_preview(self, self.movie, 42, object(), [self.sub], position, lambda: self.active, approved=approved)

    async def test_retry_recovers_without_full_download(self):
        self.failures = 1
        async with self.preview() as (_, _, tracks):
            self.assertEqual(tracks[0]["index"], 2)
        self.assertEqual((self.streams, self.downloads), (2, 0))

    async def test_skip_download_reuse_and_mux(self):
        async with self.preview() as (sample, _, tracks):
            self.assertIsNone(sample)
            self.assertEqual(tracks[0]["tags"]["language"], "eng")
        self.assertEqual(self.offsets, [0])
        self.assertEqual(self.downloads, 0)
        async with self.preview(approved=True):
            pass
        self.assertEqual(self.offsets, list(range((self.movie.video.file_size + CHUNK_SIZE - 1) // CHUNK_SIZE)))
        cached = manual.cached_video(42, self.movie)
        self.assertEqual(Path(cached).read_bytes(), self.source.read_bytes())
        self.assertTrue(cached)
        self.assertIsNone(manual.cached_video(43, self.movie))
        async with self.preview() as (_, _, again):
            self.assertEqual(again, tracks)
        self.assertEqual((self.streams, self.downloads), (2, 0))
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
        async with self.preview("beginning", approved=True) as (sample, _, tracks):
            self.assertEqual(tracks[0]["index"], 2)
            self.assertAlmostEqual(float((await probe_media(sample))["format"]["duration"]), 30, delta=0.5)
        self.assertFalse(sample.exists())
        self.assertEqual(self.downloads, 1)

    async def test_invalid_time_does_not_download(self):
        self.failures = 0
        with self.assertRaisesRegex(ValueError, "past the end"):
            async with self.preview(120000):
                self.fail("invalid position")
        self.assertEqual(self.downloads, 0)

    async def test_queue_cancelled_before_retry(self):
        async def cancel(*args, **kwargs):
            self.active = False
            return {"streams": []}
        with patch.object(PartialVideo, "inspect", cancel), self.assertRaisesRegex(ValueError, "Queue changed"):
            async with self.preview():
                self.fail("cancelled")
        self.assertEqual(self.downloads, 0)

    async def test_incomplete_download_never_cached(self):
        async def truncated(message, file_name, **kwargs):
            Path(file_name).write_bytes(b"short")
            return file_name
        with patch.object(self, "download_media", truncated), patch.object(asyncio, "sleep", AsyncMock()):
            with self.assertRaisesRegex(MuxIntegrityError, "3 attempts"):
                async with self.preview(approved=True):
                    self.fail("accepted truncated video")
        self.assertIsNone(manual.cached_video(42, self.movie))

    async def test_cancel_during_fallback(self):
        async def interrupted(message, file_name, progress, **kwargs):
            self.active = False
            await progress(1, 100)
            self.fail("continued after cancellation")
        with patch.object(self, "download_media", interrupted), patch.object(asyncio, "sleep", AsyncMock()):
            with self.assertRaisesRegex(ValueError, "cancelled"):
                async with self.preview(approved=True):
                    self.fail("cancelled download reached track picker")
        self.assertIsNone(manual.cached_video(42, self.movie))

    async def test_upload_failure_does_not_repeat_preview(self):
        self.failures = 0
        with self.assertRaisesRegex(PreviewStreamError, "upload failed"):
            async with self.preview():
                raise PreviewStreamError("upload failed")
        self.assertEqual((self.streams, self.downloads), (1, 0))

    async def test_tail_mp4_and_cache(self):
        self.source = self.mp4
        self.movie.video.file_size = self.source.stat().st_size
        for _ in range(2):
            async with self.preview() as (_, _, tracks):
                self.assertEqual(tracks[0]["index"], 2)
                self.assertEqual(tracks[0]["tags"]["language"], "eng")
        self.assertEqual(self.offsets, [0, (self.movie.video.file_size - 1) // CHUNK_SIZE])
        self.assertFalse(self.downloads)

    async def test_partial_sample_positions(self):
        for position in ("beginning", "middle", 45000):
            with self.subTest(position=position):
                self.movie.id += 1
                self.offsets.clear()
                async with self.preview(position) as (sample, start, tracks):
                    self.assertEqual(tracks[0]["index"], 2)
                    self.assertEqual(start, {"beginning": "00:00:00,000", "middle": "00:00:47,000", 45000: "00:00:45,000"}[position])
                    self.assertAlmostEqual(float((await probe_media(sample))["format"]["duration"]), 30, delta=.5)
                self.assertLess(len(self.offsets) * CHUNK_SIZE, self.movie.video.file_size)
                self.assertEqual(len(set(self.offsets)), len(self.offsets))
                self.assertEqual(self.downloads, 0)

    async def test_one_chunk_requires_permission(self):
        self.movie.video.file_size = CHUNK_SIZE
        with self.assertRaises(NeedsApproval):
            async with self.preview():
                self.fail("small video silently downloaded")
        self.assertEqual((self.streams, self.downloads), (0, 0))

    async def test_never_fetch_final_missing_chunk(self):
        self.movie.video.file_size = 2 * CHUNK_SIZE
        def reader():
            return PartialVideo(self, self.movie, manual.fallback_path(42, self.movie), lambda: True)
        await reader().chunk(0)
        with self.assertRaises(NeedsApproval):
            await reader().chunk(1)
        self.assertEqual(self.offsets, [0])

    async def get_messages(self, chat_id, ids):
        return [self.sub] if isinstance(ids, list) else self.movie

    async def click(self, action, mid, uid=42):
        chat = SimpleNamespace(id=42)
        msg = SimpleNamespace(id=mid, chat=chat, edit=AsyncMock(),
                              reply_text=AsyncMock(return_value=SimpleNamespace(id=mid+1, chat=chat)))
        cb = SimpleNamespace(data=action, message=msg, from_user=SimpleNamespace(id=uid), answer=AsyncMock())
        await callbacks.callback_handler(self, cb)
        return cb

    async def prompt(self):
        callbacks.queueDB = {42: {"videos": [7], "subtitles": [8]}}
        callbacks.pending_subtitle_previews.clear()
        callbacks.full_download_choices.clear()
        callbacks.subtitle_preview_choices[(42, 10, 42)] = callbacks.subtitle_queue(42)
        self.failures = 100
        with patch.object(asyncio, "sleep", AsyncMock()):
            cb = await self.click("preview_skip", 10)
        self.assertIn("Download the full video", cb.message.reply_text.await_args.args[0])
        self.assertEqual(self.downloads, 0)

    async def test_approval_is_single_use_and_scoped(self):
        await self.prompt()
        await self.click("partial_full", 11, uid=43)
        await self.click("partial_full", 12)
        self.assertEqual(self.downloads, 0)
        await self.click("partial_full", 11)
        await self.click("partial_full", 11)
        self.assertEqual(self.downloads, 1)
        self.assertIn((42, 12, 42), callbacks.pending_subtitle_previews)

    async def test_retry_cancel_and_expired_choices(self):
        await self.prompt()
        with patch.object(asyncio, "sleep", AsyncMock()):
            await self.click("partial_retry", 11)
        await self.click("partial_cancel", 12)
        await self.click("partial_full", 12)
        await self.prompt()
        callbacks.queueDB[42]["subtitles"].append(9)
        await self.click("partial_full", 11)
        await self.prompt()
        callbacks.full_download_choices[42] = (*callbacks.full_download_choices[42][:4], 0)
        await self.click("partial_full", 11)
        await self.prompt()
        self.movie.video.file_unique_id = "changed"
        await self.click("partial_full", 11)
        self.assertEqual(self.downloads, 0)

    async def test_mp4_seek_and_complete_after_review(self):
        self.source = self.mp4
        self.movie.video.file_size = self.source.stat().st_size
        async with self.preview(45000) as (sample, _, existing):
            self.assertTrue(sample.exists())
            self.assertEqual(existing[0]["index"], 2)
        self.assertLess(len(self.offsets)*CHUNK_SIZE, self.movie.video.file_size)
        async with self.preview(approved=True):
            pass
        self.assertEqual(len(set(self.offsets)), len(self.offsets))
        self.assertEqual(Path(manual.cached_video(42, self.movie)).read_bytes(), self.source.read_bytes())

    async def test_no_tracks_is_a_valid_result(self):
        path = Path("silent.mkv")
        subprocess.run(["ffmpeg", "-v", "error", "-i", str(self.source), "-map", "0:v",
                        "-c", "copy", str(path)], check=True)
        self.source = path
        self.movie.video.file_size = path.stat().st_size
        async with self.preview() as (_, _, tracks):
            self.assertEqual(tracks, [])
        self.assertEqual(self.offsets, [0])

    async def test_final_mux_uses_cached_prefix(self):
        async with self.preview():
            pass
        subtitle = SimpleNamespace(id=8, video=None, document=SimpleNamespace(
            file_name="test.srt", file_size=self.sub.stat().st_size))
        cb = SimpleNamespace(from_user=SimpleNamespace(id=42), message=SimpleNamespace(
            id=9, chat=SimpleNamespace(id=42), reply_to_message=None))
        prog = SimpleNamespace(is_cancelled=False, progress_for_pyrogram=AsyncMock())
        # Stop at the upload boundary after verifying the actual muxed file.
        class Finished(Exception):
            pass
        async def mux(**kwargs):
            output = await MergeSubNew(**kwargs, output_path="result.mkv")
            result = (await probe_media(output))["streams"]
            self.assertEqual([s["tags"]["language"] for s in result if s["codec_type"] == "subtitle"],
                             ["mal", "eng"])
            raise Finished
        with patch.multiple(merger, queueDB={42: {"videos": [7], "subtitles": [8]}}, gDict={42: []},
                            SUBTITLE_VIDEO_EXTENSIONS={"mkv"}, SUBTITLE_EXTENSIONS={"srt"},
                            Progress=lambda *a: prog, MergeSubNew=mux), \
             patch.object(self, "get_messages", AsyncMock(return_value=[self.movie, subtitle])), \
             patch.dict(sys.modules, {"helpers.subtitle_preview": preview_module}), \
             patch.object(asyncio, "sleep", AsyncMock()), self.assertRaises(Finished):
            await merger.mergeSub(self, cb, "out.mkv")
        self.assertEqual(self.offsets, list(range((self.movie.video.file_size + CHUNK_SIZE - 1) // CHUNK_SIZE)))
        self.assertEqual(self.downloads, 0)

    async def test_metadata_and_preview_limits(self):
        self.movie.video.file_size = 100 * CHUNK_SIZE
        partial = PartialVideo(self, self.movie, manual.fallback_path(42, self.movie), lambda: True)
        self.assertEqual(partial.limit, 64)
        with patch.object(PartialVideo, "_probe", AsyncMock(side_effect=NeedsApproval)):
            with self.assertRaises(NeedsApproval):
                await partial.inspect()
        self.assertEqual(self.offsets, list(range(8)))
        partial.limit = 8
        with self.assertRaises(NeedsApproval):
            await partial.chunk(8)
        self.assertFalse(self.downloads)

    async def test_local_seek_matches_reference_and_skips_gap(self):
        # Remux the generated fixture into a longer one, larger than the 64 MiB budget.
        original = self.source
        self.source = Path("long.mkv")
        subprocess.run(["ffmpeg", "-v", "error", "-stream_loop", "3", "-i", str(original),
                        "-map", "0", "-c", "copy", str(self.source)], check=True)
        self.movie.video.file_size = self.source.stat().st_size
        self.assertGreater(self.movie.video.file_size, 64 * CHUNK_SIZE)
        self.sub = Path("long.srt")
        self.sub.write_text("1\n00:04:02,000 --> 00:04:06,000\nമലയാളം\n", encoding="utf-8")

        async def payload(path, stream):
            return await preview_module.media_command(
                "ffmpeg", "-v", "error", "-i", str(path), "-map", stream, "-c", "copy", "-f", "data", "-"
            )

        with patch.object(preview_module, "preview_video_source", side_effect=AssertionError("HTTP used")):
            async with self.preview(240000) as (sample, stamp, _):
                self.assertEqual(stamp, "00:04:00,000")
                folder = sample.parent
                self.assertTrue((folder / "input.video").is_file())
                async with preview_module.subtitle_preview(
                    self, self.movie, [self.sub], position=240000, local=str(self.source),
                ) as (reference, _, _):
                    for selector in ("0:v:0", "0:a:0", "0:s:0"):
                        expected = await payload(reference, selector)
                        self.assertTrue(expected)
                        self.assertTrue(await payload(sample, selector) == expected, selector)
                srt = await preview_module.media_command(
                    "ffmpeg", "-v", "error", "-i", str(sample), "-map", "0:s:0", "-f", "srt", "-"
                )
                cue = next(preview_module.srt_cues(srt.decode()))
                self.assertAlmostEqual(cue[0], 2000, delta=100)
                self.assertEqual(cue[2], "മലയാളം")
        self.assertFalse(folder.exists())
        self.assertNotIn(5, self.offsets)
        self.assertLess(len(self.offsets), 20)
        self.assertEqual(self.downloads, 0)

    async def test_exhausted_preview_budget_asks_before_download(self):
        callbacks.queueDB = {42: {"videos": [7], "subtitles": [8]}}
        callbacks.pending_subtitle_previews.clear()
        callbacks.full_download_choices.clear()
        callbacks.subtitle_preview_choices[(42, 10, 42)] = callbacks.subtitle_queue(42)
        original = PartialVideo.inspect

        async def inspect(video):
            info = await original(video)
            video.limit = 2
            return info

        with patch.object(PartialVideo, "inspect", inspect):
            cb = await self.click("preview_beginning", 10)
        self.assertIn("Download the full video", cb.message.reply_text.await_args.args[0])
        self.assertEqual(self.offsets, [0, 1])
        self.assertEqual(self.downloads, 0)
        await self.click("partial_cancel", 11)
        await self.click("partial_full", 11)
        self.assertEqual(self.downloads, 0)

    async def test_subtitle_duration_does_not_mask_missing_video(self):
        # The second subtitle ends at 51s while the mapped video ends at 2s.
        sample = Path("truncated.mkv")
        subprocess.run(["ffmpeg", "-v", "error", "-t", "2", "-i", str(self.source),
                        "-i", str(self.sub), "-map", "0:v:0", "-map", "1:s:0",
                        "-c", "copy", str(sample)], check=True)
        self.assertGreater(await preview_module.media_duration(sample), 30)
        with self.assertRaisesRegex(PreviewStreamError, "incomplete video"):
            await preview_module.verify_preview_video(sample, 30)

    async def test_cancel_while_staging_no_fallback(self):
        original = self.stream_media

        async def cancel(movie, **kwargs):
            async for data in original(movie, **kwargs):
                if kwargs["offset"] > 0:
                    self.active = False
                yield data

        with patch.object(self, "stream_media", cancel), self.assertRaisesRegex(ValueError, "Queue changed"):
            async with self.preview("beginning"):
                self.fail("Cancelled preview was sent")
        self.assertEqual(self.downloads, 0)
        self.assertEqual(self.offsets, [0, 1])
