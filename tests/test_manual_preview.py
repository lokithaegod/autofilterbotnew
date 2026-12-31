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
    for name in ("ListenerStopped", "ListenerTimeout"):
        setattr(sys.modules["pyromod.exceptions"], name, type(name, (Exception,), {}))
    from plugins import cb_handler as callbacks
    from helpers import track_presets as storage
    sys.modules.update({name: MagicMock() for name in (
        "helpers.destination", "helpers.direct_mux", "helpers.mux_caption", "helpers.telegram_flood",
    )})
    from plugins import batch_subtitles as batch_module
    from plugins import sample as sample_plugin
    from helpers import extract_session as extractor
    from helpers import subtitle_export as exports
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
        sub = SimpleNamespace(id=8, video=None, document=SimpleNamespace(
            file_name="new.srt", file_unique_id="new_srt", file_size=self.sub.stat().st_size))
        return [sub] if isinstance(ids, list) else self.movie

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

    async def test_stream_recovery_without_whole_video(self):
        for source in (self.mp4, self.source):
            with self.subTest(ext=source.suffix):
                self.movie.id += 1
                self.source = source
                self.movie.video.file_size = source.stat().st_size
                self.offsets.clear()
                with patch.object(PartialVideo, "stage_preview", AsyncMock(side_effect=PreviewStreamError("bad index"))):
                    async with self.preview(45000) as (path, start, _):
                        self.assertEqual(start, "00:00:45,000")
                        await preview_module.verify_preview_video(path, 30)
                        tracks = (await probe_media(path))["streams"]
                        self.assertEqual(tracks[-1]["tags"]["language"], "mal")
                self.assertLess(len(self.offsets) * CHUNK_SIZE, self.movie.video.file_size)
                self.assertEqual(len(self.offsets), len(set(self.offsets)))
                self.assertEqual(self.downloads, 0)

    async def test_mp4_metadata_stream_recovery(self):
        self.source = self.mp4
        self.movie.video.file_size = self.source.stat().st_size
        with patch.object(PartialVideo, "_mp4_header", AsyncMock(side_effect=NeedsApproval("layout"))):
            async with self.preview(45000) as (path, _, tracks):
                await preview_module.verify_preview_video(path, 30)
                self.assertEqual(tracks[0]["index"], 2)
        self.assertEqual(self.downloads, 0)
        self.assertLess(len(set(self.offsets)), (self.movie.video.file_size+CHUNK_SIZE-1)//CHUNK_SIZE)

    async def test_recovery_never_overrides_partial_limit(self):
        p = PartialVideo(self, self.movie, manual.fallback_path(42, self.movie), lambda: True)
        p.limit = 1
        info = await p.inspect()
        with self.assertRaises(NeedsApproval), patch.object(
            preview_module, "preview_video_source", side_effect=AssertionError("retry after limit")
        ):
            async with preview_module.subtitle_preview(self, self.movie, [self.sub], partial=p, info=info):
                self.fail("sent incomplete sample")
        self.assertEqual(self.offsets, [0])
        self.assertEqual(self.downloads, 0)

    async def test_sample_command_end(self):
        uid = 42
        self.movie.chat = SimpleNamespace(id=uid)
        message = SimpleNamespace(chat=self.movie.chat, from_user=SimpleNamespace(id=uid, first_name="T"),
                                  reply_to_message=self.movie, command=["sample", "end"],
                                  reply_text=AsyncMock(), reply_document=AsyncMock())
        async def send(chat, operation, path, **kwargs):
            self.assertEqual(uid, chat)
            await preview_module.verify_preview_video(path, 30)
            self.assertTrue(kwargs["caption"].startswith("Sample from 00:01:06"))
            await operation(path)
        with patch.multiple(sample_plugin, Config=SimpleNamespace(OWNER=42), paced_send=send,
                            UserSettings=lambda *a: SimpleNamespace(banned=False, allowed=True)):
            await sample_plugin.handle_sample(self, message)
        message.reply_document.assert_awaited_once()
        self.assertEqual(self.downloads, 0)
        self.assertLess(len(set(self.offsets)), (self.movie.video.file_size+CHUNK_SIZE-1)//CHUNK_SIZE)
        self.assertNotIn(uid, sample_plugin.active)

    async def test_sample_command_access(self):
        uid = 50
        msg = SimpleNamespace(chat=SimpleNamespace(id=uid), from_user=SimpleNamespace(id=uid, first_name="T"),
                              reply_text=AsyncMock())
        with patch.multiple(sample_plugin, Config=SimpleNamespace(OWNER=42),
                            UserSettings=lambda *a: SimpleNamespace(banned=False, allowed=False)):
            await sample_plugin.handle_sample(self, msg)
        msg.reply_text.assert_awaited_once_with("Preview access is restricted.")
        self.assertEqual(self.streams, 0)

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
             patch.object(asyncio, "sleep", AsyncMock()) as waits, self.assertRaises(Finished):
            await merger.mergeSub(self, cb, "out.mkv")
        self.assertFalse(any(call.args[0] in (3, 5) for call in waits.await_args_list))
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

    async def dual_audio(self, mp4=False):
        dual = Path("dual.mp4" if mp4 else "dual.mkv")
        subprocess.run([
            "ffmpeg", "-v", "error", "-i", str(self.source), "-map", "0:v", "-map", "0:a",
            "-map", "0:a", "-map", "0:s", "-c", "copy", "-c:a:1", "aac", "-filter:a:1", "volume=0",
            "-ac:a:1", "2", "-metadata:s:a:0", "language=eng", "-metadata:s:a:0", "title=Join @channel",
            "-metadata:s:a:1", "language=tam", "-disposition:a:0", "default", "-disposition:a:1", "0",
            "-c:s", "mov_text" if mp4 else "copy", str(dual),
        ], check=True)
        self.source = dual
        self.movie.video.file_name = dual.name
        self.movie.video.file_size = dual.stat().st_size
        catalog = {}
        async with manual.manual_preview(self, self.movie, 42, object(), [self.sub], "skip",
                                         lambda: True, catalog=catalog):
            pass
        self.assertEqual(self.downloads, 0)
        return callbacks.Editor.create(((7,), (8,)), [(7, "source_A-1", dual.stat().st_size)],
                                       "downloads/42/dual.mkv", catalog, {})

    async def edited_mux(self, editor):
        with patch.dict(sys.modules, {"helpers.subtitle_preview": preview_module}):
            return await MergeSubNew(str(self.source), str(self.sub), 42, [str(self.source), str(self.sub)],
                                     output_path="edited.mkv", track_preset=editor.plan.preset())

    async def test_editor_reorder_titles_language_and_default(self):
        editor = await self.dual_audio()
        self.assertEqual(editor.plan.group("audio")[1].title, "Tamil AAC 2.0 | @Cine_budd_y")
        for action in ("audio", "pick-0:2", "up", "default"):
            editor.change(action)
        editor.change("rename", "My Tamil track")
        editor.change("language", "mal")
        editor.change("home")
        editor.change("subtitle")
        editor.change("strip")
        output = await self.edited_mux(editor)
        info = await probe_media(output)
        audio = [s for s in info["streams"] if s["codec_type"] == "audio"]
        self.assertEqual([s["tags"]["language"] for s in audio], ["mal", "eng"])
        self.assertEqual([s["disposition"]["default"] for s in audio], [1, 0])
        self.assertEqual(audio[0]["tags"]["title"], "My Tamil track")
        self.assertNotIn("Join @channel", str(info))
        self.assertEqual(info["streams"][-1]["tags"]["title"], "Malayalam SRT | @Cine_budd_y")
        for before, after in ((0, 0), (1, 2), (2, 1)):
            async def packets(path, index):
                return await preview_module.media_command("ffmpeg", "-v", "error", "-i", str(path),
                    "-map", f"0:{index}", "-c", "copy", "-f", "data", "-")
            self.assertTrue(await packets(self.source, before) == await packets(output, after))

    async def test_remove_audio_preset_and_layout_guard(self):
        editor = await self.dual_audio()
        plan = editor.plan
        plan.toggle(plan.group("audio")[0])
        with self.assertRaisesRegex(ValueError, "Keep at least"):
            plan.toggle(plan.group("audio")[1])
        saved = plan.preset()
        output = await self.edited_mux(editor)
        info = await probe_media(output)
        self.assertEqual([s["tags"]["language"] for s in info["streams"] if s["codec_type"] == "audio"], ["tam"])
        saved["tracks"][0]["match"][3] = "fra"
        with self.assertRaisesRegex(ValueError, "layout changed"):
            plan.apply(saved)

    async def test_individual_audio_and_selected_video_mp4(self):
        editor = await self.dual_audio(mp4=True)
        for listen in (True, False):
            async with manual.manual_preview(self, self.movie, 42, object(), [self.sub], 45000,
                                             lambda: True, audio_index=2, audio_only=listen) as (path, _, _):
                info = await probe_media(path)
                self.assertAlmostEqual(float(info["format"]["duration"]), 30, delta=0.5)
                self.assertEqual(any(s["codec_type"] == "video" for s in info["streams"]), not listen)
                # The second fixture track is silent. Selecting the first would produce nonzero samples.
                pcm = await preview_module.media_command("ffmpeg", "-v", "error", "-i", str(path),
                                                          "-map", "0:a:0", "-f", "s16le", "-")
                self.assertGreater(len(pcm), 100000)
                self.assertFalse(any(pcm))
        self.assertEqual(self.downloads, 0)
        self.assertEqual(len(self.offsets), len(set(self.offsets)))
        result = await self.edited_mux(editor)
        self.assertEqual((await probe_media(result))["streams"][-1]["codec_name"], "subrip")

    async def test_linked_editor_apply(self):
        callbacks.queueDB = {42: {"videos": [7], "subtitles": [8]}}
        callbacks.pending_subtitle_previews.clear()
        callbacks.subtitle_preview_choices[(42, 10, 42)] = callbacks.subtitle_queue(42)
        await self.click("preview_skip", 10)
        editor = callbacks.pending_subtitle_previews[(42, 11, 42)]
        preset = editor.plan.preset()
        start = AsyncMock(return_value=MagicMock())
        sent = SimpleNamespace(id=55, video=None, document=SimpleNamespace(
            file_name="adjusted.srt", file_unique_id="adjusted", file_size=125))
        send = AsyncMock(return_value=sent)
        with patch.dict(sys.modules, {"helpers.sync_session": SimpleNamespace(open_editor_sync=start),
                                     "helpers.telegram_flood": SimpleNamespace(paced_send=send)}), \
                patch.object(self, "send_document", AsyncMock(), create=True):
            await self.click("tm:1:sync", 11)
            apply = start.await_args.args[-1]
            self.assertTrue(await apply("adjusted.srt"))
            self.assertEqual(editor.queue, ((7,), (55,)))
            self.assertEqual(editor.identities[1], (55, "adjusted", 125))
            self.assertEqual(editor.plan.preset(), preset)
            self.assertFalse(await apply("adjusted.srt"))
            send.assert_awaited_once()

    async def test_editor_clicks_stale_and_cross_user(self):
        callbacks.queueDB = {42: {"videos": [7], "subtitles": [8]}}
        callbacks.pending_subtitle_previews.clear()
        callbacks.subtitle_preview_choices[(42, 10, 42)] = callbacks.subtitle_queue(42)
        await self.click("preview_skip", 10)
        editor = callbacks.pending_subtitle_previews[(42, 11, 42)]
        await self.click("tm:1:audio", 11, uid=43)
        self.assertEqual(editor.screen, "home")
        await self.click("tm:1:audio", 11)
        self.assertEqual(editor.screen, "list")
        await self.click("tm:1:mux", 11)
        self.assertEqual(editor.revision, 2)
        await self.click("tm:2:pick-0:1", 11)
        self.assertEqual(editor.screen, "track")
        with patch.object(self, "listen", AsyncMock(return_value=SimpleNamespace(text="Updated")), create=True):
            await self.click("tm:3:rename", 11)
        self.assertEqual(editor.track().title, "Updated")
        self.assertEqual(self.downloads, 0)

    async def test_audio_budget_and_expired_consent(self):
        callbacks.queueDB = {42: {"videos": [7], "subtitles": [8]}}
        callbacks.pending_subtitle_previews.clear()
        callbacks.subtitle_preview_choices[(42, 10, 42)] = callbacks.subtitle_queue(42)
        await self.click("preview_skip", 10)
        editor = callbacks.pending_subtitle_previews[(42, 11, 42)]
        for revision, action in enumerate(("audio", "pick-0:1", "listen"), 1):
            await self.click(f"tm:{revision}:{action}", 11)
        original = PartialVideo.inspect

        async def limited(video):
            info = await original(video)
            video.limit = 2
            return info

        with patch.object(PartialVideo, "inspect", limited):
            await self.click("tm:4:beginning", 11)
        self.assertEqual(editor.screen, "full")
        self.assertIn("full", editor.actions)
        editor.expires = 0
        await self.click("tm:5:full", 11)
        self.assertIn("expired", editor.note)
        self.assertEqual(self.downloads, 0)

    async def test_presets_private_and_delete_auto(self):
        docs = {}
        collection = MagicMock()

        def update(key, changes, **kwargs):
            doc = docs.setdefault(key["_id"], {"slots": {}})
            if "auto" in key and doc.get("auto") != key["auto"]:
                return
            for op, values in changes.items():
                for path, value in values.items():
                    target = doc["slots"] if path.startswith("slots.") else doc
                    field = path.split(".")[-1]
                    if op == "$set":
                        target[field] = value
                    else:
                        target.pop(field, None)

        collection.update_one.side_effect = update
        collection.find_one.side_effect = lambda key: docs.get(key["_id"])
        db = SimpleNamespace(mergebot=SimpleNamespace(track_presets=collection))
        editor = await self.dual_audio()
        editor.plan.tracks[0].custom = "Series audio"
        saved = editor.plan.preset()
        with patch.object(storage, "Database", db):
            await storage.presets(42, "save", "1", saved)
            await storage.presets(42, "auto", "1", True)
            self.assertEqual(await storage.presets(43), {})
            store = await storage.presets(42)
            editor.plan.tracks[0].custom = ""
            editor.plan.apply(store["slots"][store["auto"]])
            self.assertEqual(editor.plan.tracks[0].title, "Series audio")
            self.assertEqual(await storage.presets(42, "delete", "1"), {"slots": {}})

    async def test_batch_setting_preserves_pairs(self):
        saved = (await self.dual_audio()).plan.preset()
        for direct in (True, False):
            batch = batch_module.Batch(control=21, stage="approve", direct=direct, pairs=[1, 2, 3])
            cb = SimpleNamespace(data="batch:use:1", from_user=SimpleNamespace(id=42), answer=AsyncMock(),
                                 message=SimpleNamespace(id=21, chat=SimpleNamespace(id=42)))
            with patch.dict(batch_module.batches, {42: batch}), patch.object(
                batch_module, "presets", AsyncMock(return_value={"slots": {"1": saved}})
            ), patch.object(batch_module, "send_batch_reply", AsyncMock(return_value=SimpleNamespace(id=22))):
                await batch_module.batch_callback(self, cb, None)
            self.assertEqual(batch.track_preset, saved)
            self.assertEqual(batch.pairs, [1, 2, 3])
            self.assertEqual((batch.control, batch.stage), (22, "approve"))

    async def test_batch_channel_titles_and_embedded_malayalam(self):
        editor = await self.dual_audio()
        editor.plan.tracks[0].custom = "Ignore saved title"
        with patch.dict(sys.modules, {"helpers.subtitle_preview": preview_module}):
            output = await MergeSubNew(str(self.source), str(self.sub), 42, [str(self.source), str(self.sub)],
                                       output_path="batch.mkv", brand_batch=True, track_preset=editor.plan.preset())
            info = await probe_media(output)
            self.assertEqual([s["tags"]["title"] for s in info["streams"][1:]],
                             ["CineBuddy Audio · English", "CineBuddy Audio · Tamil",
                              "CineBuddy Malayalam Subtitle", "CineBuddy Sub · English"])
            subprocess.run(["ffmpeg", "-v", "error", "-i", str(self.source), "-map", "0", "-map", "0:s",
                            "-c", "copy", "-metadata:s:a:0", "language=und", "-metadata:s:s:0", "language=mal",
                            "-metadata:s:s:1", "language=und", "channel.mkv"], check=True)
            output = await MergeSubNew("channel.mkv", str(self.sub), 42, ["channel.mkv", str(self.sub)],
                                       output_path="result.mkv", brand_batch=True)
            info = await probe_media(output)
            self.assertEqual([s["tags"]["title"] for s in info["streams"][1:]],
                             ["CineBuddy Audio · Track 1", "CineBuddy Audio · Tamil",
                              "CineBuddy Malayalam Subtitle", "CineBuddy Sub · Malayalam", "CineBuddy Sub · Track 2"])
            self.assertEqual([s.get("tags", {}).get("language", "und") for s in info["streams"][1:]],
                             ["und", "tam", "mal", "mal", "und"])

    async def test_export_srt_and_original_codecs(self):
        text = "".join(f"{n}\n00:00:0{n},250 --> 00:00:0{n},750\nമലയാളം {n}\n\n" for n in range(1, 7))
        Path("in.srt").write_text(text)
        for codec, ext in (("subrip", "srt"), ("ass", "ass"), ("webvtt", "vtt"), ("mov_text", "mp4")):
            with self.subTest(codec=codec):
                source = codec + (".mp4" if codec == "mov_text" else ".mkv")
                subprocess.run(["ffmpeg", "-v", "error", "-i", "in.srt", "-c:s", codec,
                                "-metadata:s:s", "language=mal", source], check=True)
                info = await probe_media(source)
                track, = exports.catalog(info["streams"], "Film.2026.1080p.WEB-DL.mkv")
                path = await exports.export(source, ".", track)
                self.assertEqual(path.name, "Film.2026.Malayalam.srt")
                self.assertEqual(path.read_text(), text)
                self.assertEqual(exports.first_lines(path).splitlines(), [f"മലയാളം {n}" for n in range(1, 6)])
                original = await exports.export(source, ".", track, original=True)
                self.assertEqual(original.suffix, "." + ext)
                self.assertEqual((await probe_media(original))["streams"][0]["codec_name"], codec)

    async def test_export_names_and_image_handling(self):
        rows = [{"index": i, "codec_type": "subtitle", "codec_name": "subrip",
                 "tags": {"language": "eng", "title": "Join @channel"}} for i in range(1, 3)]
        rows.append({"index": 3, "codec_type": "subtitle", "codec_name": "hdmv_pgs_subtitle"})
        tracks = exports.catalog(rows, "The.Mentalist.S01E01.720p.mkv")
        self.assertEqual(tracks[0].filename(), "The.Mentalist.S01E01.English.srt")
        self.assertNotEqual(tracks[0].filename(), tracks[1].filename())
        with self.assertRaises(ValueError):
            exports.rename(tracks, tracks[0], tracks[1].filename())
        exports.rename(tracks, tracks[0], "../../മലയാളം.srt")
        self.assertEqual(tracks[0].filename(), "മലയാളം.srt")
        self.assertEqual(tracks[2].filename(True).split(".")[-1], "sup")
        with self.assertRaisesRegex(ValueError, "OCR"):
            await exports.export(self.source, ".", tracks[2])

    async def extractor_menu(self):
        self.control = SimpleNamespace(chat=SimpleNamespace(id=42), id=30, edit=AsyncMock())
        self.sent = []

        async def send(uid, op, chat, path, **kwargs):
            self.sent.append((Path(path).name, Path(path).read_text()))
            return True

        self.enterContext(patch.object(extractor, "paced_send", send))
        self.send_document = AsyncMock()
        self.listen = AsyncMock(return_value=SimpleNamespace(text="My File.srt"))
        self.enterContext(patch.dict(sys.modules, {"helpers.extract_session": extractor}))
        user = SimpleNamespace(allowed=True, banned=False)
        self.enterContext(patch.object(callbacks, "UserSettings", return_value=user))
        await self.extract_click("extract_subtitle_7")
        session = extractor.sessions[42]
        self.addCleanup(session.close)
        return session

    async def extract_click(self, action, uid=42):
        if not action.startswith(("extract_", "sx:")):
            action = f"sx:{extractor.sessions[42].token}:{action}"
        cb = SimpleNamespace(data=action, message=self.control, answer=AsyncMock(),
                             from_user=SimpleNamespace(id=uid, first_name="User"))
        await callbacks.callback_handler(self, cb)
        return self.control.edit.await_args.args[0]

    async def test_extractor_partial_preview_rename_approval_and_expiry(self):
        session = await self.extractor_menu()
        self.assertFalse(session.original)
        await self.extract_click("pick2")
        self.assertIn("Test", await self.extract_click("preview"))
        self.assertIn("My File.srt", await self.extract_click("rename"))
        self.assertIn("Download and verify", await self.extract_click("one"))
        self.assertNotIn(session.partial.count - 1, self.offsets)
        self.assertFalse(self.sent)
        self.assertEqual(self.downloads, 0)
        stale = f"sx:{session.token}:approve"
        await self.extract_click(stale, uid=43)
        await self.extract_click("back")
        await self.extract_click(stale)
        self.assertFalse(self.sent)
        self.assertFalse(session.local)
        await self.extract_click("one")
        await self.extract_click("approve")
        self.assertEqual(self.sent[0][0], "My File.srt")
        self.assertIn("Middle", self.sent[0][1])
        await self.extract_click("list")
        await self.extract_click("all")
        self.assertEqual(len(self.sent), 2)
        await self.extract_click("cancel")
        self.assertFalse(session.target.exists())
        self.assertNotIn(42, extractor.sessions)

    async def test_extractor_small_file_and_changed_source(self):
        self.movie.video.file_size = 100
        session = await self.extractor_menu()
        self.assertEqual(session.pending, "scan tracks")
        self.assertEqual(self.offsets, [])
        changed = SimpleNamespace(video=SimpleNamespace(file_unique_id="NEW", file_size=100))
        with patch.object(self, "get_messages", AsyncMock(return_value=changed)):
            await self.extract_click("approve")
        self.assertNotIn(42, extractor.sessions)
        self.assertEqual(self.downloads, 0)

    async def test_extract_all_multiple_languages_and_same_language(self):
        self.source = Path("multi.mkv")
        subprocess.run(["ffmpeg", "-v", "error", "-i", str(type(self).source),
                        "-map", "0", "-map", "0:s", "-map", "0:s", "-c", "copy",
                        "-metadata:s:s:1", "language=mal", "-metadata:s:s:2", "language=eng",
                        str(self.source)], check=True)
        self.movie.video.file_size = self.source.stat().st_size
        session = await self.extractor_menu()
        await self.extract_click("pick3")
        await self.extract_click("rename")
        await self.extract_click("list")
        await self.extract_click("all")
        self.assertFalse(self.sent)
        self.assertIn("Sent 3 of 3", await self.extract_click("approve"))
        self.assertEqual([name for name, data in self.sent],
                         ["Movie.English.srt", "My File.srt", "Movie.English.4.srt"])
        self.assertTrue(all("Middle" in data for name, data in self.sent))
        self.assertTrue(session.local)

    async def test_expired_extractor_approval_and_empty_video(self):
        session = await self.extractor_menu()
        await self.extract_click("all")
        session.expires = 0
        await self.extract_click("approve")
        self.assertNotIn(42, extractor.sessions)
        self.assertFalse(self.sent)
        self.assertEqual(self.downloads, 0)
        self.assertNotIn(session.partial.count - 1, self.offsets)
        self.source = Path("no-subtitles.mkv")
        subprocess.run(["ffmpeg", "-v", "error", "-i", str(type(self).source), "-sn",
                        "-c", "copy", str(self.source)], check=True)
        self.movie.video.file_size = self.source.stat().st_size
        session = await self.extractor_menu()
        self.assertEqual(session.pending, "check for subtitles")
        self.assertIn("No embedded subtitles", await self.extract_click("approve"))
        self.assertNotIn(42, extractor.sessions)
        self.assertFalse(self.sent)

    async def test_mp4_extractor_preview_from_partial_data(self):
        self.source = self.mp4
        self.movie.video.file_size = self.source.stat().st_size
        session = await self.extractor_menu()
        await self.extract_click("pick2")
        self.assertIn("Test", await self.extract_click("preview"))
        self.assertFalse(session.local)
        self.assertEqual(self.downloads, 0)
        self.assertLess(len(set(self.offsets)), session.partial.count)


class DocumentDeliveryTests(unittest.IsolatedAsyncioTestCase):
    async def test_merge_skips_upload_questions_for_every_mode(self):
        for mode in (1, 2, 3):
            for action in ("merge", "to_telegram", "to_drive", "video", "document"):
                cb = SimpleNamespace(data=action, message=AsyncMock(),
                                     from_user=SimpleNamespace(id=mode, first_name="Test"))
                with patch.object(callbacks, "UserSettings", return_value=SimpleNamespace(merge_mode=mode)), \
                        patch.object(callbacks, "request_subtitle_approval", AsyncMock()) as review, \
                        patch.object(callbacks, "show_output_name", AsyncMock()) as name:
                    await callbacks.callback_handler(self, cb)
                    cb.message.edit.assert_not_awaited()
                    (review if mode == 3 else name).assert_awaited_once_with(self, cb)
                    (name if mode == 3 else review).assert_not_awaited()

    async def test_standard_and_premium_document_delivery(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location("delivery", "helpers/uploader.py")
        delivery = importlib.util.module_from_spec(spec)
        with patch.dict(sys.modules, {k: MagicMock() for k in (
                "__init__", "bot", "config", "pyrogram", "pyrogram.types",
                "helpers.display_progress", "helpers.mux_caption", "helpers.telegram_flood")}):
            spec.loader.exec_module(delivery)
        delivery.LOGCHANNEL = -100
        delivery.Config.LOGCHANNEL = None
        delivery.userBot = AsyncMock()
        delivery.paced_send = AsyncMock()
        cb = SimpleNamespace(from_user=SimpleNamespace(id=42, first_name="A"), message=AsyncMock())
        cb.message.chat.id = 42
        client = AsyncMock()
        delivery.Config.IS_PREMIUM = False
        await delivery.uploadVideo(client, cb, "out.mkv", "cover.jpg")
        call = delivery.paced_send.await_args
        self.assertEqual(call.args, (42, client.send_document))
        self.assertEqual(call.kwargs["document"], "out.mkv")
        self.assertEqual(call.kwargs["thumb"], "cover.jpg")
        delivery.Config.IS_PREMIUM = True
        await delivery.uploadVideo(client, cb, "second.mkv", "cover.jpg")
        self.assertEqual(delivery.userBot.send_document.await_args.kwargs["document"], "second.mkv")
        self.assertEqual(delivery.paced_send.await_args.args, (42, client.copy_message))
        self.assertEqual(delivery.paced_send.await_args.kwargs["chat_id"], 42)
        delivery.userBot.send_video.assert_not_awaited()
        client.send_video.assert_not_awaited()
        delivery.paced_send.side_effect = TimeoutError
        for premium in (False, True):
            delivery.Config.IS_PREMIUM = premium
            self.assertFalse(await delivery.uploadVideo(client, cb, "failed.mkv", "cover.jpg"))
