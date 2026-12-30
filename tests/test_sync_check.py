"""Offline sync menus with Telegram doubles and real FFmpeg range reads."""
import asyncio
import os
import random
import shutil
import subprocess
import sys
import tempfile
import unittest
from fractions import Fraction
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, MagicMock, patch

with patch.dict(sys.modules, {
    "pyrogram.errors": NS(FloodWait=type("Flood", (Exception,), {}), RPCError=RuntimeError,
                          InternalServerError=ConnectionError),
    "helpers.display_progress": NS(stage_progress=lambda *args, **kw: AsyncMock(), edit_mux_progress=AsyncMock()),
    **{name: MagicMock() for name in ("pyrogram", "pyrogram.types", "helpers.telegram_flood", "PIL",
                                      "config", "helpers.database")},
}):
    from helpers import sync_session as ui
    from helpers import reference_flow as flow
    from helpers import reference_sync as sync
    from helpers.sync_check import Video, Candidate, RATES, sample_starts
    from helpers.subtitle_preview import CHUNK_SIZE, timestamp, srt_cues, media_command
    from helpers.mux_integrity import probe_media
    from helpers import release_check


class Timing(unittest.TestCase):
    def setUp(self):
        self.video = Video("Movie.2001.720p.mkv", RATES["23.976"], None, 120000, "1280×720")
        self.sub = Candidate("Movie.2001.25fps.srt", [(25000, 26000, "മലയാളം")])

    def test_exact_conversion_and_reset(self):
        self.sub.source = RATES["25"]
        self.assertEqual(self.sub.adjusted(self.video)[0][0], 26068)
        self.sub.delay = -500
        self.assertEqual(self.sub.adjusted(self.video)[0][0], 25568)
        self.assertEqual(self.sub.cues[0][0], 25000)
        self.sub.source = self.video.fps
        self.video.fps = RATES["25"]
        self.sub.delay = 0
        self.assertEqual(self.sub.adjusted(self.video)[0][0], 23976)
        self.sub.delay = -50000
        with self.assertRaises(ValueError):
            self.sub.adjusted(self.video)

    def test_conflicts_and_hints(self):
        self.assertIn("fps in name differs", self.sub.evidence(self.video)[1])
        self.sub.name = "Movie.2002.srt"
        self.assertEqual(self.sub.evidence(self.video)[0], "🔴")
        self.video.name = "Show.S01E01.720p.mkv"
        self.sub.name = "Show.S01E02.srt"
        self.assertIn("episode/year differs", self.sub.evidence(self.video)[1])
        self.sub.name = "Show.S01E01.Extended.srt"
        self.assertIn("edition", self.sub.evidence(self.video)[1])
        self.sub.name = "Show.S01E01.Malayalam.srt"
        self.sub.cues = [(100000, 119000, "OK")]
        self.assertEqual(self.sub.evidence(self.video)[0], "🟢")
        self.sub.cues = [(100000, 135000, "Late")]
        self.assertEqual(self.sub.evidence(self.video)[0], "🔴")

    def test_unknown_and_variable_rate(self):
        stream = {"codec_type": "video", "avg_frame_rate": "0/0", "r_frame_rate": "0/0"}
        self.assertIsNone(Video.read("a", {"streams": [stream]}).fps)
        stream.update(avg_frame_rate="24000/1001", r_frame_rate="30/1")
        v = Video.read("a", {"streams": [stream]})
        self.assertEqual(v.fps, Fraction(24000, 1001))
        self.assertTrue(v.uncertain)

    def test_sparse_sections(self):
        self.assertEqual(sample_starts([(3000, 4000, "x")], 60000, 6), [1000])
        self.assertEqual(sample_starts([(90000, 91000, "x")], 60000, 3), [])


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "requires FFmpeg")
class SyncFlow(unittest.IsolatedAsyncioTestCase):
    async def test_release_progress(self):
        total = 20 * 1024**2
        progress = release_check.ReleaseProgress(self.control, NS(file_name="Boss.mkv", file_size=total), 1, 7)
        with patch.object(release_check, "edit_mux_progress", AsyncMock()) as edit, \
                patch.object(release_check, "monotonic", side_effect=[0, 2, 10, 11, 12]):
            await progress.download(0, total)
            await progress.download(total//4, total)
            self.assertEqual(edit.await_count, 1)
            await progress.download(total//2, 0)
            text = edit.await_args.args[1]
            for value in ("2/7", "1/7 checked", "Boss.mkv", "█████░░░░░ 50.0%",
                          "1.00 MiB/s", "ETA 0m 10s", "/subtitle stop"):
                self.assertIn(value, text)
            await progress.download(total, total)
            self.assertIn("100.0%", edit.await_args.args[1])
            await progress.download(0, total)
            self.assertIn(" 0.0%", edit.await_args.args[1])
            edit.side_effect = TimeoutError
            await progress.show("Checking")
            edit.side_effect = asyncio.CancelledError
            with self.assertRaises(asyncio.CancelledError):
                await progress.show("Checking")

    async def test_release_comparison(self):
        self.srt.write_text("".join(f"{i}\n{timestamp(t)} --> {timestamp(t+1250)}\nLine {i}\n\n"
                                    for i,t in enumerate(range(2000,179000,3000),1)))
        self.sub.document.file_size = self.srt.stat().st_size
        variant = Path("eng.mkv")
        subprocess.run(["ffmpeg","-v","error","-i",str(self.source),"-i",str(self.srt),
                        "-map","0","-map","1","-c","copy","-metadata:s:s:0","language=eng",str(variant)],check=True)
        second = NS(**{**vars(self.movie),"id":102, "video":NS(file_name="Movie.2001.1080p.mkv",
                      file_unique_id="xyz",file_size=variant.stat().st_size)})
        await ui.sync_command(self, self.cmd)
        for item in (self.movie, second, self.sub):
            self.assertTrue(await ui.collect(item))
        self.assertEqual(self.downloads, 0)
        with patch.object(ui, "cached_video", side_effect=[None, str(variant.absolute())]), \
                patch.object(release_check, "edit_mux_progress", AsyncMock()) as edit:
            report = await self.click("releases")
        statuses = [call.args[1] for call in edit.await_args_list]
        self.assertTrue(any("Downloading video" in t and "100.0%" in t for t in statuses))
        self.assertTrue(any("Cached video" in t and "2/2" in t for t in statuses))
        self.assertTrue(any("Reading English" in t for t in statuses))
        self.assertIn("2/2 processed", report)
        self.assertIn("Likely fit", report)
        self.assertIn("Unverified", report)
        self.assertIn("23.976 fps", report)
        self.assertLess(report.index("#2 "),report.index("#1 "))
        self.assertEqual(self.downloads,1)
        self.assertFalse(self.sent)
        await self.click("files")
        self.assertIn("releases", ui.sessions[42].actions)

    async def test_shift_and_year(self):
        rank_release = release_check.rank_release
        video = Video("Boss.2025.720p.mkv", RATES["24"], None, 180000, "1280×720")
        cues = [(i, i+1000, str(i)) for i in range(1000,165000,2500)]
        sub = Candidate("Boss.2025.srt", cues)
        self.assertEqual(rank_release(video, sub, cues)[0],0)
        shifted = [(a+1350,b+1350,t) for a,b,t in cues]
        self.assertEqual(rank_release(video, sub, shifted)[0],3)
        self.assertEqual(rank_release(video, Candidate("Boss.2021.srt", cues), cues)[0],3)

    @classmethod
    def setUpClass(cls):
        temp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(temp.cleanup)
        cls.source = Path(temp.name) / "Movie.2001.mkv"
        subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i",
                        "testsrc2=size=480x270:rate=24000/1001:duration=180",
                        "-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo:d=180",
                        "-c:v", "libx264", "-threads", "2", "-preset", "ultrafast", "-g", "48",
                        "-c:a", "aac", str(cls.source)], check=True)
        cls.mp4 = cls.source.with_suffix(".mp4")
        subprocess.run(["ffmpeg", "-v", "error", "-i", str(cls.source), "-c", "copy", str(cls.mp4)], check=True)

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(folder.name)
        self.addCleanup(lambda: [s.close() for s in list(ui.sessions.values())])
        self.user = NS(id=42)
        self.movie = NS(id=100, video=NS(file_name=self.source.name, file_unique_id="ABC7",
                                          file_size=self.source.stat().st_size), document=None,
                        from_user=self.user, outgoing=False)
        self.control = NS(id=3, chat=NS(id=42), edit=AsyncMock())
        self.cmd = NS(from_user=self.user, command=["subtitle", "check"], reply_to_message=None,
                      reply_text=AsyncMock(return_value=self.control))
        self.srt = Path("Movie.2001.srt")
        self.srt.write_text("".join(f"{i}\n{timestamp(t)} --> {timestamp(t+2000)}\nമലയാളം {i}\n\n"
                                    for i, t in enumerate(range(15000, 180000, 30000), 1)))
        self.sub = NS(id=101, document=NS(file_name=self.srt.name, file_size=self.srt.stat().st_size),
                      video=None, from_user=self.user, outgoing=False)
        self.downloads, self.offsets, self.sent = 0, [], []
        self.send_document = AsyncMock()
        self.enterContext(patch.object(ui, "paced_send", self.send))

    async def send(self, uid, op, chat, path, **kwargs):
        copy = Path(f"sent-{len(self.sent)}" + Path(path).suffix)
        shutil.copy(path, copy)
        self.sent.append(copy)
        return True

    async def get_messages(self, uid, mid):
        return self.movie

    async def stream_media(self, movie, offset, limit):
        with self.source.open("rb") as inp:
            inp.seek(offset * CHUNK_SIZE)
            for i in range(offset, offset + limit):
                self.offsets.append(i)
                yield inp.read(CHUNK_SIZE)

    async def download_media(self, message, file_name, **kwargs):
        if message is self.movie:
            self.downloads += 1
            if kwargs.get("progress"):
                await kwargs["progress"](message.video.file_size, message.video.file_size)
            shutil.copy(self.source, file_name)
        else:
            shutil.copy(self.srt, file_name)
        return file_name

    async def click(self, key, uid=42, token=None):
        session = ui.sessions[42]
        if not token:
            self.assertIn(key, session.actions)
        cb = NS(data=f"sc:{token or session.token}:{key}", message=self.control,
                from_user=NS(id=uid), answer=AsyncMock())
        await ui.sync_callback(self, cb)
        return self.control.edit.await_args.args[0]

    async def start(self):
        await ui.sync_command(self, self.cmd)
        self.assertTrue(await ui.collect(self.sub))
        self.assertTrue(await ui.collect(self.movie))
        await self.click("scan")
        return ui.sessions[42]

    async def test_opt_in_and_conversion(self):
        self.assertFalse(await ui.collect(self.movie))
        self.cmd.command = ["subtitle"]
        await ui.sync_command(self, self.cmd)
        self.assertFalse(await ui.collect(self.movie))
        self.cmd.command.append("check")
        session = await self.start()
        self.assertFalse(await ui.collect(self.movie))
        self.assertEqual(session.video.fps, RATES["23.976"])
        await self.click("pick1")
        await self.click("rates")
        await self.click("rate25")
        await self.click("plus")
        await self.click("send")
        cues = list(srt_cues(self.sent[0].read_text()))
        self.assertEqual(cues[0], (16141, 18226, "മലയാളം 1"))
        await self.click("reset")
        await self.click("send")
        self.assertEqual(self.srt.read_text(), self.sent[1].read_text())
        await self.click("close")
        self.assertFalse(ui.sessions)
        self.assertEqual(self.downloads, 0)
        self.assertLess(len(set(self.offsets)), session.partial.count)

    async def test_reply_fps(self):
        self.cmd.command = ["fps"]
        await ui.sync_command(self, self.cmd)
        self.assertFalse(ui.sessions)
        self.cmd.reply_to_message = self.movie
        await ui.sync_command(self, self.cmd)
        self.assertIn("23.976 fps", self.control.edit.await_args.args[0])
        self.assertFalse(ui.sessions)
        self.assertEqual(self.downloads, 0)

    async def test_button_ack_timeout_and_stale_menu(self):
        await ui.sync_command(self, self.cmd)
        session = ui.sessions[42]
        cb = NS(data=f"sc:{session.token}:reference", message=self.control,
                from_user=self.user, answer=AsyncMock(side_effect=TimeoutError()))
        await ui.sync_callback(self, cb)
        self.assertTrue(session.reference_mode)
        self.assertFalse(session.busy)
        cb.answer = AsyncMock()
        await ui.sync_callback(self, cb)
        self.assertTrue(cb.answer.await_args.kwargs["show_alert"])

    async def test_restore_menu_when_edit_fails(self):
        await ui.sync_command(self, self.cmd)
        session = ui.sessions[42]
        old = session.token
        replacement = NS(id=17, chat=self.control.chat, edit=AsyncMock())
        self.control.reply_text = AsyncMock(return_value=replacement)
        self.control.edit.side_effect = ui.RPCError("edit unavailable")
        await ui.collect(self.sub)
        self.assertIs(session.control, replacement)
        self.assertNotEqual(session.token, old)
        self.assertIn("close", session.actions)
        self.assertEqual(len(session.files), 1)

    async def test_preview_upload_timeout_does_not_request_full_download(self):
        session = await self.start()
        await self.click("pick1")
        with patch.object(ui, "paced_send", AsyncMock(side_effect=TimeoutError())):
            text = await self.click("p3")
        self.assertIn("upload", text)
        self.assertIsNone(session.pending)
        self.assertNotIn("approve", session.actions)
        self.assertIn("p3", session.actions)
        self.assertEqual(self.downloads, 0)

    async def test_previews(self):
        for source, count in ((type(self).source, 3), (self.mp4, 6)):
            self.source = source
            self.movie.video.file_name = source.name
            self.movie.video.file_size = source.stat().st_size
            self.offsets.clear()
            self.sent.clear()
            session = await self.start()
            await self.click("pick1")
            result = await self.click(f"p{count}")
            self.assertEqual(len(self.sent), count, result)
            self.assertLess(len(set(self.offsets)), session.partial.count)
            self.assertEqual(self.downloads, 0)
            for path in self.sent:
                data = await probe_media(path)
                self.assertEqual([s["codec_type"] for s in data["streams"]], ["video", "audio", "subtitle"])
                self.assertAlmostEqual(float(data["format"]["duration"]), 10, delta=0.3)
                sub = await media_command("ffmpeg", "-v", "error", "-i", str(path), "-map", "0:s:0", "-f", "srt", "-")
                self.assertIn("മലയാളം", sub.decode())
            await self.click("close")

    async def test_partial_budget_and_consent(self):
        session = await self.start()
        session.partial.limit = 1
        await self.click("pick1")
        self.assertIn("Download the full", await self.click("p3"))
        token = session.token
        await self.click("approve", uid=99)
        await self.click("back")
        await self.click("approve", token=token)
        self.assertFalse(session.local)
        self.assertEqual(self.downloads, 0)
        self.assertEqual(set(self.offsets), {0})
        await self.click("p3")
        await self.click("approve")
        self.assertEqual(len(self.sent), 3)
        self.assertTrue(Path(session.local).exists())
        await self.click("close")
        self.assertFalse(Path(session.local).exists())

    async def test_small_file_and_expiry(self):
        self.movie.video.file_size = 100
        session = await self.start()
        self.assertIn("approve", session.actions)
        session.expires = 0
        await self.click("approve")
        self.assertFalse(self.offsets)
        self.assertEqual(self.downloads, 0)
        self.cmd.command = ["subtitle", "stop"]
        await ui.sync_command(self, self.cmd)
        self.assertFalse(ui.sessions)

    async def test_multiple_subtitles_rank_and_language(self):
        await ui.sync_command(self, self.cmd)
        wrong = NS(id=104, document=NS(file_name="Movie.2002.srt", file_size=self.srt.stat().st_size),
                   video=None, from_user=self.user, outgoing=False)
        self.assertTrue(await ui.collect(wrong))
        self.assertTrue(await ui.collect(self.movie))
        self.assertTrue(await ui.collect(self.sub))
        result = await self.click("scan")
        self.assertIn("🟢 1. Movie.2001.srt", result)
        self.assertIn("🔴 2. Movie.2002.srt", result)
        await self.click("pick1")
        await self.click("earlier")
        await self.click("send")
        self.assertEqual(list(srt_cues(self.sent[0].read_text()))[0], (14900, 16900, "മലയാളം 1"))
        await self.click("results")
        await self.click("pick2")
        self.assertEqual(ui.sessions[42].selected.delay, 0)

    async def test_switch_mode_restores_normal_intake(self):
        await ui.sync_command(self, self.cmd)
        self.movie.outgoing = True
        self.assertFalse(await ui.collect(self.movie))
        self.movie.outgoing = False
        self.assertTrue(await ui.collect(self.movie))
        ui.stop_collecting(42)
        self.assertFalse(await ui.collect(self.sub))
        self.assertFalse(ui.sessions)

    async def test_bot_routing_preserves_existing_batch(self):
        # Load just the two real handlers, avoiding bot startup and credentials.
        import ast
        code = ast.parse((Path(__file__).resolve().parents[1] / "bot.py").read_text())
        env = dict(UserSettings=lambda *a: NS(allowed=True, banned=False), Config=NS(OWNER=42),
                   Client=object, Message=object)
        for node in code.body:
            if isinstance(node, ast.AsyncFunctionDef) and node.name in ("files_handler", "check_subtitle_sync"):
                node.decorator_list = []
                exec(compile(ast.Module(body=[node], type_ignores=[]), "bot.py", "exec"), env)
        self.user.first_name = "User"
        batch = AsyncMock(return_value=True)
        with patch.dict(sys.modules, {"helpers.sync_session": ui,
                                      "plugins.batch_subtitles": NS(collect_batch_file=batch)}):
            await env["files_handler"](self, self.movie)
            batch.assert_awaited_once()
            await env["check_subtitle_sync"](self, self.cmd)
            await env["files_handler"](self, self.movie)
            batch.assert_awaited_once()
            self.assertIs(ui.sessions[42].movie, self.movie)
            self.cmd.command = ["subtitle", "stop"]
            await env["check_subtitle_sync"](self, self.cmd)
            await env["files_handler"](self, self.movie)
            self.assertEqual(batch.await_count, 2)

    def external_reference(self):
        self.eng = Path("Movie.eng.srt")
        self.eng.write_text("".join(f"{n}\n{timestamp(t)} --> {timestamp(t+2000)}\nLine {n}\n\n"
                                    for n, t in enumerate(range(14000, 180000, 30000), 1)))
        english = NS(id=110, document=NS(file_name=self.eng.name, file_size=self.eng.stat().st_size),
                     video=None, from_user=self.user, outgoing=False)
        original = self.download_media

        async def download(message, file_name, **kwargs):
            if message is english:
                return shutil.copy(self.eng, file_name)
            return await original(message, file_name, **kwargs)

        self.download_media = download
        self.enterContext(patch.object(flow, "paced_send", self.send))
        return english

    async def test_multisection_summary_and_export(self):
        english = self.external_reference()
        self.cmd.command = ["subtitle", "sync"]
        await ui.sync_command(self, self.cmd)
        await ui.collect(english)
        await ui.collect(self.sub)
        await self.click("external")
        session = ui.sessions[42]
        session.english, session.malayalam = section_tracks([2000, 3400, 5600])
        summary = await self.click("advanced")
        self.assertIn("3 timing sections", summary)
        self.assertIn("+3.400s", summary)
        self.assertIn("review", session.actions)
        await self.click("sendref")
        self.assertEqual(sync.parse_srt(self.sent[-1].read_bytes()), session.result.cues)
        await self.click("methods")
        self.assertNotIn("timing sections", await self.click("basic"))
        await self.click("close")

    async def test_linked_editor_sync(self):
        english = self.external_reference()
        applied = []
        async def apply(path):
            applied.append(sync.parse_srt(path.read_bytes()))
            return True
        session = await ui.open_editor_sync(self, 42, self.cmd, self.movie, self.sub, apply)
        self.assertEqual(session.files, [self.sub])
        self.assertTrue(await ui.collect(english))
        self.assertEqual(session.files, [english, self.sub])
        self.assertNotIn("swap", session.actions)
        await self.click("external")
        await self.click("advanced")
        self.assertNotIn("mux", session.actions)
        await self.click("apply", uid=43)
        self.assertFalse(applied)
        await self.click("apply")
        self.assertEqual(applied, [session.result.cues])
        self.assertFalse(session.current())

    async def test_reference_external_methods_and_reset(self):
        english = self.external_reference()
        await ui.sync_command(self, self.cmd)
        await self.click("reference")
        await ui.collect(english)
        await ui.collect(self.sub)
        await self.click("external")
        for mode in ("basic", "advanced", "ai"):
            await self.click(mode)
            self.assertNotIn("mux", ui.sessions[42].actions)
            await self.click("sendref")
            output = sync.parse_srt(self.sent[-1].read_bytes())
            self.assertEqual([c[:2] for c in output], [c[:2] for c in sync.parse_srt(self.eng.read_bytes())])
            self.assertEqual([c[2] for c in output], [c[2] for c in sync.parse_srt(self.srt.read_bytes())])
            if mode == "ai":
                session = ui.sessions[42]
                self.assertTrue(session.result.model)
                self.assertEqual("review" in session.actions, bool(session.result.review))
                if session.result.review:
                    self.assertIn("മലയാളം", await self.click("review"))
                    await self.click("summary")
            await self.click("methods")
        self.assertEqual(self.downloads, 0)
        self.assertFalse(self.offsets)
        await self.click("close")
        self.assertFalse(await ui.collect(self.movie))

    async def test_review_button_follows_dialogue_confidence(self):
        english = self.external_reference()
        self.cmd.command = ["subtitle", "sync"]
        await ui.sync_command(self, self.cmd)
        await ui.collect(english)
        await ui.collect(self.sub)
        await self.click("external")
        session = ui.sessions[42]
        for confident in (True, False):
            def scores(i, js):
                return {j: .97 if confident and i == j else .71 for j in js}

            model = NS(label="Controlled", scores=scores)
            with patch.object(sync, "dialogue_model", return_value=model):
                await self.click("ai")
            if confident:
                self.assertEqual(session.result.review, [])
                self.assertNotIn("review", session.actions)
            else:
                self.assertEqual(session.result.review, list(range(len(session.malayalam))))
                self.assertIn("മലയാളം", await self.click("review"))
                await self.click("summary")
            self.assertIn("sendref", session.actions)
            await self.click("methods")
        await self.click("close")

    async def test_report_which_reference_input_failed(self):
        english = self.external_reference()
        self.cmd.command = ["subtitle", "sync"]
        await ui.sync_command(self, self.cmd)
        await ui.collect(english)
        await ui.collect(self.sub)
        session = ui.sessions[42]
        invalid = Path("invalid.srt")
        invalid.write_text("1\n00:00:02,000 --> 00:00:01,000\nPrivate text")
        session.local = "local.mkv"
        with patch.object(flow, "export", AsyncMock(return_value=invalid)):
            note = await session.load_pair(self, NS(index=2))
        self.assertIn("English track #2: Cue 1, line 2", note)
        self.assertNotIn("Private text", note)
        self.srt.write_bytes(invalid.read_bytes())
        self.sub.document.file_size = self.srt.stat().st_size
        with patch.object(flow, "export", AsyncMock(return_value=self.eng)):
            note = await session.load_pair(self, NS(index=2))
        self.assertIn("Malayalam SRT: Cue 1, line 2", note)
        self.assertIn("Malayalam SRT: Cue 1", await self.click("external"))
        self.assertNotIn("methods", session.actions)

    async def test_editor_embedded_track_reuses_full_download(self):
        self.external_reference()
        self.source = Path("Movie.withsubs.mkv")
        subprocess.run(["ffmpeg", "-v", "error", "-i", str(type(self).source), "-i", str(self.eng),
                        "-map", "0", "-map", "1:s", "-c", "copy", "-metadata:s:s:0", "language=eng",
                        str(self.source)], check=True)
        self.movie.video.file_size = self.source.stat().st_size
        session = await ui.open_editor_sync(self, 42, self.cmd, self.movie, self.sub, AsyncMock(return_value=True))
        await self.click("eng2")
        self.assertFalse(session.local)
        await self.click("approve")
        self.assertEqual(session.screen, "methods")
        await self.click("advanced")
        await self.click("apply")
        self.assertFalse(session.current())
        self.assertEqual(ui.cached_video(42, self.movie), session.local)

    async def test_reference_embedded_approval_and_mux(self):
        import test_manual_preview as manual_tests
        self.enterContext(patch.dict(sys.modules, {
            "helpers.ffmpeg_helper": NS(MergeSubNew=manual_tests.MergeSubNew),
            "helpers.subtitle_preview": manual_tests.preview_module,
        }))
        self.enterContext(patch.object(flow, "paced_send", self.send))
        self.external_reference()
        self.source = Path("Movie.withsubs.mkv")
        subprocess.run(["ffmpeg", "-v", "error", "-i", str(type(self).source), "-i", str(self.eng),
                        "-map", "0", "-map", "1:s", "-c", "copy", "-metadata:s:s:0", "language=eng",
                        str(self.source)], check=True)
        self.movie.video.file_size = self.source.stat().st_size
        self.cmd.command = ["subtitle", "sync"]
        await ui.sync_command(self, self.cmd)
        await ui.collect(self.movie)
        await ui.collect(self.sub)
        await self.click("scanref")
        self.assertIn("Download the full", await self.click("eng2"))
        session = ui.sessions[42]
        token = session.token
        await self.click("approve", uid=123)
        await self.click("back")
        await self.click("approve", token=token)
        self.assertEqual(self.downloads, 0)
        self.assertLess(len(set(self.offsets)), session.partial.count)
        self.assertFalse(session.local)
        await self.click("eng2")
        await self.click("approve")
        self.assertEqual(session.screen, "methods")
        await self.click("advanced")
        self.assertEqual([c[:2] for c in session.selected.cues], [c[:2] for c in session.english])
        await self.click("mux")
        streams = (await probe_media(self.sent[-1]))["streams"]
        self.assertEqual([s["tags"]["language"] for s in streams if s["codec_type"] == "subtitle"],
                         ["mal", "eng"])
        self.assertEqual(streams[0]["codec_name"], "h264")
        await self.click("close")
        self.assertFalse(session.folder.exists())

    async def test_reference_external_optional_video_and_expiry(self):
        english = self.external_reference()
        self.cmd.command = ["subtitle", "sync"]
        await ui.sync_command(self, self.cmd)
        for m in (self.movie, self.sub, english):
            await ui.collect(m)
        self.assertIn("reversed", await self.click("external"))
        await self.click("swap")
        await self.click("external")
        await self.click("advanced")
        await self.click("p3")
        self.assertEqual(len(self.sent), 3)
        self.assertIn("Download the full", await self.click("mux"))
        session = ui.sessions[42]
        session.expires = 0
        await self.click("approve")
        self.assertEqual(self.downloads, 0)
        self.assertFalse(session.local)
        self.assertLess(len(set(self.offsets)), session.partial.count)


def section_tracks(shifts, scale=1, noise=0, seed=8):
    """Irregular dialogue times and silences, independent of any real subtitles."""
    rng = random.Random(seed)
    src, ref = [], []
    t = 0
    for shift in shifts:
        t += 10000
        for _ in range(45):
            t += rng.randint(1800, 6500)
            a = round(t*scale) + shift + rng.randint(-noise, noise)
            src.append((t, t+1300, f"മലയാളം {len(src)}"))
            ref.append((a, a+round(1300*scale), f"English {len(ref)}"))
    return ref, src


class SectionTiming(unittest.TestCase):
    def test_multiple_cuts_in_both_directions(self):
        shifts = [5000, -1000, 7000]
        ref, src = section_tracks(shifts, seed=9)
        for method in ("advanced", "ai"):
            model = NS(label="Controlled", scores=lambda i, js: {j: .95 if i == j else .3 for j in js})
            with patch.object(sync, "dialogue_model", return_value=model):
                result = sync.align(ref, src, method)
            self.assertEqual(result.sections, [(0, 5000), (45, -1000), (90, 7000)])
            self.assertEqual(result.cues, [(a, b, c[2]) for (a, b, _), c in zip(ref, src)])
            self.assertTrue({44, 45, 89, 90}.issubset(result.review))
        basic = sync.align(ref, src, "basic")
        self.assertEqual(len(basic.sections), 1)
        self.assertEqual({a-x for (a, _, _), (x, _, _) in zip(basic.cues, src)}, {basic.shift})

    def test_speed_and_sections_with_timing_noise(self):
        ref, src = section_tracks([2000, 3400, 5600, 3200], 25/24, 70)
        result = sync.align(ref, src, "advanced")
        self.assertAlmostEqual(result.scale, 25/24, places=3)
        self.assertEqual([i for i, _ in result.sections], [0, 45, 90, 135])
        self.assertEqual([c[:2] for c in result.cues], [c[:2] for c in ref])

    def test_distant_dialogue_cannot_override_section(self):
        ref, src = section_tracks([2000, 4000, 1000])
        model = NS(label="Wrong scene", scores=lambda i, js: {j: .99 if j == i+4 else .3 for j in js})
        with patch.object(sync, "dialogue_model", return_value=model):
            result = sync.align(ref, src, "ai")
        self.assertEqual(result.semantic, 0)
        self.assertEqual([c[:2] for c in result.cues], [c[:2] for c in ref])
        self.assertEqual(len(result.review), len(src))

    def test_constant_shift_drift_and_outlier(self):
        for speed in (1, 1.001, 1.003):
            ref, src = section_tracks([2000]*4, speed, 80)
            a, b, text = ref[25]
            ref[25] = a+700, b+700, text
            self.assertEqual(len(sync.align(ref, src, "advanced").sections), 1)

    def test_sparse_and_ambiguous_sections_fall_back(self):
        ref, src = section_tracks([2000, 4000])
        self.assertEqual(len(sync.align(ref[::3], src[::3], "advanced").sections), 1)
        repeated = [(i*3000, i*3000+1500, "Yes") for i in range(150)]
        self.assertEqual(sync.align(repeated, repeated, "advanced").sections, [(0, 0)])

    def test_missing_dialogue_keeps_all_source_lines(self):
        ref, src = section_tracks([1000, 4000, 2000])
        del ref[47:51]
        result = sync.align(ref, src, "advanced")
        self.assertEqual([c[2] for c in result.cues], [c[2] for c in src])
        self.assertEqual(len(result.sections), 3)
        self.assertTrue(all(a < b <= c for (a, b, _), (c, _, _) in zip(result.cues, result.cues[1:])))
        self.assertTrue(set(range(47, 51)).issubset(result.review))


class ReferenceTiming(unittest.TestCase):
    def test_basic_shift_and_advanced_drift(self):
        ref = [(a, a+1800, "English") for a in (10000, 32000, 58000, 94000, 480000, 2510000)]
        src = [(a+9900, b+9900, "സുഖമാണോ?") for a, b, _ in ref]
        basic = sync.align(ref, src, "basic")
        self.assertEqual(basic.shift, -9900)
        self.assertEqual([t[:2] for t in basic.cues], [t[:2] for t in ref])
        drift = [(round(a*24/25)+3200, round(b*24/25)+3200, "അതെ") for a, b, _ in ref]
        advanced = sync.align(ref, drift, "advanced")
        self.assertAlmostEqual(advanced.scale, 25/24, places=4)
        self.assertEqual([t[:2] for t in advanced.cues], [t[:2] for t in ref])

    def test_missing_split_merged_and_overlapping(self):
        ref = [(0, 1500, "Hello"), (5000, 8500, "How are you?"), (15000, 16500, "Wait"),
               (16700, 18000, "Please"), (28000, 29500, "Yes"), (35500, 36200, "End")]
        src = [(0, 1500, "ഹലോ"), (5000, 6500, "എന്താ"), (6600, 8500, "സുഖമാണോ?"),
               (15000, 18000, "കാത്തിരിക്കൂ"), (21000, 22500, "കൂടുതൽ"), (28000, 29500, "അതെ"),
               (35500, 36200, "അവസാനം")]
        out = sync.align(ref, src, "advanced")
        self.assertEqual(out.links[1], out.links[2])
        self.assertEqual(out.links[3], (2, 3))
        self.assertIn(4, out.review)
        self.assertEqual([c[2] for c in out.cues], [c[2] for c in src])
        out = sync.align([(10, 1100, "A"), (1000, 2500, "B")],
                         [(10, 1100, "അ"), (1000, 2500, "ആ")], "advanced")
        self.assertLessEqual(out.cues[0][1], out.cues[1][0])
        self.assertIn(0, out.review)

    def test_local_model_learns_repeated_translations(self):
        english = ["water", "fire", "door"] * 5
        mal = ["വെള്ളം", "തീ", "വാതിൽ"] * 5
        ref = [(i*3000, i*3000+1500, w) for i, w in enumerate(english)]
        src = [(i*3000+1000, i*3000+2500, w) for i, w in enumerate(mal)]
        model = sync.dialogue_model(ref, src, [(i, i) for i in range(12)])
        scores = model.scores(13, [0, 1, 2])
        self.assertEqual(max(scores, key=scores.get), 1)

    def test_srt_spacing_and_decimal_precision(self):
        raw = ("1\r\n00:00:01.2 --> 00:00:02,34\r\n<i>മലയാളം</i>\r\n"
               "2\r\n00:00:02,340 --> 00:00:03,456\r\n123\r\n  \r\n \r\n"
               "3\r\n00:00:04,000 --> 00:00:05,000\r\nഅവസാനം")
        self.assertEqual(sync.parse_srt(raw.encode()), [
            (1200, 2340, "<i>മലയാളം</i>"), (2340, 3456, "123"), (4000, 5000, "അവസാനം")])

    def test_srt_errors_identify_cue_without_exposing_dialogue(self):
        with self.assertRaisesRegex(sync.SubtitleInputError, "Cue 2, line 6"):
            sync.parse_srt(b"1\n00:00:04,000 --> 00:00:05,000\nA\n\n2\n00:00:01,000 --> 00:00:03,000\nB")
        with self.assertRaisesRegex(sync.SubtitleInputError, "Cannot decode byte"):
            sync.parse_srt(b"\xffinvalid")
        with self.assertRaisesRegex(sync.SubtitleInputError, "missing subtitle text"):
            sync.parse_srt(b"1\n00:00:01,000 --> 00:00:02,000\n\n")

    def test_timed_blank_in_english_reference_only(self):
        first = b"373\n00:24:11,116 --> 00:24:12,950\nOne\n\n"
        blank = b"374\n00:24:13,994 --> 00:24:16,537\n\n\n"
        last = b"375\n00:24:16,705 --> 00:24:18,998\nThree"
        self.assertEqual(sync.parse_srt(first+blank+last, reference=True), sync.parse_srt(first+last))
        with self.assertRaises(sync.SubtitleInputError):
            sync.parse_srt(first+blank+last)
        with self.assertRaises(sync.SubtitleInputError):
            sync.parse_srt(blank, reference=True)
        with self.assertRaises(sync.SubtitleInputError):
            sync.parse_srt(first+blank+b"missing timestamp", reference=True)

    def test_ml_srt_text_preserved_and_bad_block_rejected(self):
        raw = "1\r\n00:00:02,000 --> 00:00:04,000\r\n<i>മലയാളം</i>\r\nരണ്ടാം വരി\r\n"
        for codec in ("utf-8-sig", "utf-16"):
            self.assertEqual(sync.parse_srt(raw.encode(codec))[0][2], "<i>മലയാളം</i>\nരണ്ടാം വരി")
        with self.assertRaises(ValueError):
            sync.parse_srt((raw+"\n2\nbad time\nText").encode())

    def test_duplicate_anchor_review_and_model_guided_alignment(self):
        ref = [(1000, 2300, "Go"), (4000, 5500, "Help"), (7000, 8000, "Stay"),
               (10000, 11500, "Water"), (14000, 15000, "Food")]
        src = [(1000, 2300, "പോകൂ"), (4000, 5500, "സഹായിക്കൂ"),
               (7000, 8000, "വെള്ളം"), (14000, 15000, "ഭക്ഷണം")]
        # A controlled embedding score tests the sequence solver separately from model quality.
        model = NS(label="Test", scores=lambda i, js: {j: .97 if j == [0, 1, 3, 4][i] else .71 for j in js})
        with patch.object(sync, "dialogue_model", return_value=model):
            result = sync.align(ref, src, "ai")
        self.assertEqual(result.cues[2][:2], (10000, 11500))
        self.assertEqual(result.semantic, 4)
        self.assertEqual(len(result.cues), len(src))
