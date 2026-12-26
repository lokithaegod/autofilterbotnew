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
        self.assertIn("16s of 180s", report.await_args.args[0])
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
        self.service.remove.assert_awaited_once_with("gid")

    async def test_cancel_during_update(self):
        self.service.rpc = AsyncMock(return_value={"status": "active"})
        with self.assertRaises(asyncio.CancelledError):
            await self.service.metadata(self.uri, self.folder, AsyncMock(side_effect=asyncio.CancelledError))
        self.service.remove.assert_awaited_once_with("gid")

    async def test_rpc_timeout(self):
        self.service.rpc = AsyncMock(side_effect=TimeoutError())
        with self.assertRaisesRegex(engine.TorrentError, "status request"):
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
