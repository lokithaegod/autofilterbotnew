"""Offline magnet polling and Telegram status regression tests."""
import asyncio
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, MagicMock, patch

from helpers import torrent_download as engine

with patch.dict(sys.modules, {name: MagicMock() for name in (
        "pyrogram", "pyrogram.types", "config", "helpers.database",
        "helpers.display_progress", "helpers.telegram_flood", "helpers.utils")}):
    from plugins import torrent_download as plugin


class MetadataTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.folder = Path(directory.name)
        self.service = engine.TorrentService()
        self.service.root = self.folder
        self.service.add = AsyncMock(return_value="gid")
        self.service.remove = AsyncMock()
        self.uri = "magnet:?xt=urn:btih:" + "a"*40

    async def test_progress_and_success(self):
        self.service.rpc = AsyncMock(side_effect=[
            {"status": "waiting"}, {"status": "active"},
            {"status": "active", "connections": "4"}, {"status": "complete"}])
        (self.folder / "input.torrent").write_bytes(b"fixture")
        torrent = NS(digest="a"*40)
        report = AsyncMock(side_effect=[TimeoutError(), None])
        with patch.object(engine, "time") as clock, patch.object(asyncio, "sleep", AsyncMock()), \
                patch.object(engine, "parse_torrent", return_value=torrent):
            clock.monotonic.side_effect = [0, 0, 0, 2, 16]
            result, _ = await self.service.metadata(self.uri + "&tr=http://example.invalid", self.folder, report)
        self.assertIs(result, torrent)
        self.assertEqual(report.await_count, 2)
        self.assertIn("Queued", report.await_args_list[0].args[0])
        self.assertIn("14s of 180s", report.await_args.args[0])
        self.assertIn("connections · 4", report.await_args.args[0])
        self.assertEqual(self.service.add.await_args.args[1], [self.uri])
        self.service.remove.assert_awaited_once_with("gid")

    async def test_timeout_replaces_status(self):
        self.service.rpc = AsyncMock(return_value={"status": "active"})
        original = NS(text=self.uri, document=None, reply_text=MagicMock())
        job = plugin.Request("key", 1, original, None)
        client = NS(torrent_requests={"key":job})
        status = NS(edit=AsyncMock())
        with patch.object(engine, "METADATA_TIMEOUT", 0.05), \
                patch.object(plugin, "paced_send", AsyncMock(return_value=status)) as send, \
                patch.object(plugin, "edit_mux_progress", AsyncMock()) as update:
            await plugin.read_metadata(client, self.service, job)
        self.assertIs(update.await_args.args[0], status)
        self.assertIn(".torrent", status.edit.await_args.args[0])
        self.assertIsNone(status.edit.await_args.kwargs["reply_markup"])
        self.assertEqual(send.await_count, 1)
        self.assertFalse(client.torrent_requests)
        self.assertFalse((self.folder / "work-key").exists())
        self.assertEqual(self.service.remove.await_count, 2)

    async def test_cancel_during_update(self):
        self.service.rpc = AsyncMock(return_value={"status": "active"})
        with self.assertRaises(asyncio.CancelledError):
            await self.service.metadata(self.uri, self.folder, AsyncMock(side_effect=asyncio.CancelledError))
        self.service.remove.assert_awaited_once_with("gid")

    async def test_rpc_timeout(self):
        self.service.rpc = AsyncMock(side_effect=TimeoutError())
        with patch.object(asyncio, "sleep", AsyncMock()), self.assertRaisesRegex(engine.TorrentError, "status request"):
            await self.service.metadata(self.uri, self.folder)
        self.service.remove.assert_awaited_once_with("gid")

    async def test_verified_cache_is_private_and_expires(self):
        self.service.rpc = AsyncMock(return_value={"status":"complete"})
        (self.folder / "input.torrent").write_bytes(b"fixture")
        torrent = NS(digest="a"*40, data=b"clean")
        with patch.object(engine, "parse_torrent", return_value=torrent):
            await self.service.metadata(self.uri, self.folder, owner=1)
            again, counts = await self.service.metadata(self.uri, self.folder, owner=1)
            self.assertIs(again, torrent)
            self.assertIsNone(counts)
            self.assertEqual(self.service.add.await_count, 1)
            await self.service.metadata(self.uri, self.folder, owner=2)
            self.assertEqual(self.service.add.await_count, 2)
            self.service.metadata_cache[1, self.uri] = (0, torrent)
            await self.service.metadata(self.uri, self.folder, owner=1)
            self.assertEqual(self.service.add.await_count, 3)
            for owner in range(3, 15):
                await self.service.metadata(self.uri, self.folder, owner=owner)
            self.assertEqual(len(self.service.metadata_cache), 8)

    async def test_download_status_and_selection(self):
        async def add(*args, options):
            (Path(options["dir"]) / "part.bin").write_bytes(b"abc")
            self.assertEqual(options["select-file"], "2")
            return "gid"
        self.service.add = add
        self.service.rpc = AsyncMock(return_value={"status":"complete"})
        torrent = NS(data=b"clean", files=[("skip.bin", 1), ("part.bin", 3)])
        selected = await self.service.download(torrent, [1], self.folder / "payload", AsyncMock())
        self.assertEqual(selected, {"1":"part.bin"})
        fields = self.service.rpc.await_args.args[2]
        self.assertIn("downloadSpeed", fields)
        self.assertNotIn("files", fields)

    def test_stalled_and_slow_progress(self):
        status = dict(status="active", connections="10", numSeeders="0", downloadSpeed="0",
                      completedLength="0", totalLength=str(1054*1024**2))
        text = engine.download_text("sample.mp4", status, 120, 120, 0)
        for value in ("0.0%", "1054.0 MiB", "Seeders 0", "10 connected", "0 sending",
                      "2m 00s", "No data", "ETA unknown"):
            self.assertIn(value, text)
        status.update(downloadSpeed="1024", completedLength=str(527*1024**2))
        text = engine.download_text("sample.mp4", status, 140, 0, 2)
        self.assertIn("50.0%", text)
        self.assertIn("1.0 KiB/s", text)
        self.assertNotIn("No data", text)
        self.assertNotIn("ETA unknown", text)
        status.update(status="waiting", downloadSpeed="0")
        self.assertIn("Queued", engine.download_text("x", status, 130, 130, None))

    async def test_peer_visibility_and_failures(self):
        self.service.rpc = AsyncMock(return_value=[{"downloadSpeed":"1024","ip":"hidden"},
                                                  {"downloadSpeed":"0"}])
        self.assertEqual(await self.service.sending_peers("gid"), 1)
        self.service.rpc.side_effect = engine.TorrentError("unavailable")
        self.assertIsNone(await self.service.sending_peers("gid"))
        self.service.rpc.side_effect = asyncio.CancelledError()
        with self.assertRaises(asyncio.CancelledError):
            await self.service.sending_peers("gid")

    async def test_stall_recovers_without_restarting_transfer(self):
        folder = self.folder / "payload"
        async def add(*args, **kwargs):
            (folder / "part.bin").write_bytes(b"abc")
            return "gid"
        self.service.add = AsyncMock(side_effect=add)
        initial = dict(status="active", connections="10", numSeeders="0", totalLength="3")
        self.service.rpc = AsyncMock(side_effect=[
            initial, [], initial, initial, [],
            dict(initial, completedLength="1", downloadSpeed="1"), [{"downloadSpeed":"1"}],
            dict(initial, status="complete", completedLength="3")])
        captured = []
        async def progress(status):
            captured.append(engine.download_text("part", status, status["elapsed"], status["idle"], status["sending"]))
        with patch.object(engine, "time") as clock, patch.object(asyncio, "sleep", AsyncMock()):
            clock.monotonic.side_effect = [0, 0, 3, 30, 45, 46]
            await self.service.download(NS(data=b"clean", files=[("part.bin",3)]), [0], folder, progress)
        self.assertEqual(len(captured), 4)
        self.assertIn("No data for 0m 30s", captured[1])
        self.assertIn("1 sending", captured[2])
        self.assertIn("1 B/s", captured[2])
        self.assertNotIn("No data", captured[2])
        self.assertIn("100.0%", captured[3])
        self.service.add.assert_awaited_once()
        self.service.remove.assert_awaited_once_with("gid")

    async def test_queued_time_does_not_consume_lookup(self):
        self.service.rpc = AsyncMock(side_effect=[{"status":"waiting"}, {"status":"active"}, {"status":"complete"}])
        (self.folder / "fixture.torrent").write_bytes(b"ok")
        torrent = NS(digest="a"*40)
        sleep = asyncio.sleep
        async def delay(seconds):
            await sleep(0.12 if self.service.rpc.await_count == 1 else 0)
        with patch.object(engine, "METADATA_TIMEOUT", 0.08), patch.object(asyncio, "sleep", delay), \
                patch.object(engine, "parse_torrent", return_value=torrent):
            result, _ = await self.service.metadata(self.uri, self.folder)
        self.assertIs(result, torrent)
        self.assertEqual(self.service.add.await_count, 1)

    async def test_retry_after_active_timeout(self):
        events = []
        async def add(method, uris, options):
            events.append("add")
            if len(events) == 3:
                (Path(options["dir"]) / "fixture.torrent").write_bytes(b"ok")
            return str(len(events))
        async def remove(gid):
            events.append("remove")
        self.service.add = add
        self.service.remove = remove
        self.service.rpc = AsyncMock(side_effect=[{"status":"active"}, {"status":"complete"}])
        torrent = NS(digest="a"*40)
        with patch.object(engine, "METADATA_TIMEOUT", 0.05), patch.object(engine, "parse_torrent", return_value=torrent):
            result, _ = await self.service.metadata(self.uri, self.folder)
        self.assertIs(result, torrent)
        self.assertEqual(events, ["add","remove","add","remove"])

    async def test_queue_timeout_never_retries(self):
        self.service.rpc = AsyncMock(return_value={"status":"waiting"})
        with patch.object(engine, "METADATA_QUEUE_TIMEOUT", 0.05):
            with self.assertRaisesRegex(engine.TorrentError, "queue"):
                await self.service.metadata(self.uri, self.folder)
        self.service.add.assert_awaited_once()
        self.service.remove.assert_awaited_once_with("gid")

    async def test_transient_rpc_timeout_keeps_gid(self):
        self.service.rpc = AsyncMock(side_effect=[TimeoutError(), {"status":"complete"}])
        (self.folder / "fixture.torrent").write_bytes(b"ok")
        with patch.object(asyncio, "sleep", AsyncMock()), patch.object(engine, "parse_torrent", return_value=NS(digest="a"*40)):
            await self.service.metadata(self.uri, self.folder)
        self.assertEqual(self.service.rpc.await_count, 2)
        self.assertEqual(self.service.add.await_count, 1)

    async def test_tracker_privacy_and_rejected_metadata(self):
        self.service.trackers = "https://example.invalid/private,udp://example.invalid:123/announce"
        self.service.rpc = AsyncMock(side_effect=[{"status":"active"}, {"status":"complete"}])
        (self.folder / "fixture.torrent").write_bytes(b"bad")
        report = AsyncMock()
        with patch.object(asyncio, "sleep", AsyncMock()), patch.object(engine, "parse_torrent", return_value=NS(digest="b"*40)):
            with self.assertRaisesRegex(engine.TorrentError, "hash"):
                await self.service.metadata(self.uri, self.folder, report, owner=42)
        self.assertIn("configured · 2", report.await_args.args[0])
        self.assertNotIn("example.invalid", report.await_args.args[0])
        self.assertFalse(self.service.metadata_cache)
        self.assertEqual(self.service.add.await_count, 1)

    async def test_lost_rpc_connection_during_download(self):
        from aiohttp import ServerDisconnectedError
        folder = self.folder / "payload"
        async def add(*args, options):
            (Path(options["dir"]) / "file.bin").write_bytes(b"data")
            return "gid"
        self.service.add = AsyncMock(side_effect=add)
        self.service.rpc = AsyncMock(side_effect=[ServerDisconnectedError(), {"status":"complete"}])
        with patch.object(asyncio, "sleep", AsyncMock()):
            result = await self.service.download(NS(data=b"clean", files=[("file.bin",4)]), [0], folder, AsyncMock())
        self.assertEqual(result, {"0":"file.bin"})
        self.assertEqual(self.service.add.await_count, 1)
        self.service.remove.assert_awaited_once_with("gid")
