import asyncio
import os
import shutil
import socket
import struct
import time

import pytest

lt = pytest.importorskip("libtorrent")
pytest.importorskip("aiohttp")

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from helpers.torrent_download import TorrentError, TorrentService, normalize_magnet, parse_torrent, write_part


def fixture_torrent(root):
    folder = root / "sample"
    folder.mkdir()
    files = {"first.bin": b"first-file" * 5000, "second.bin": b"second-file" * 5000}
    for name, data in files.items():
        (folder / name).write_bytes(data)
    storage = lt.file_storage()
    lt.add_files(storage, str(folder))
    builder = lt.create_torrent(storage, 16 * 1024, lt.create_torrent.v1_only)
    lt.set_piece_hashes(builder, str(root))
    return lt.bencode(builder.generate()), files


def test_metadata_and_parts(tmp_path):
    metadata, files = fixture_torrent(tmp_path)
    torrent = parse_torrent(metadata)
    assert {path.split("/")[-1]: size for path, size in torrent.files} == {
        path: len(data) for path, data in files.items()
    }
    assert normalize_magnet(f"magnet:?xt=urn:btih:{torrent.digest}&ws=http://127.0.0.1") == f"magnet:?xt=urn:btih:{torrent.digest}"
    with pytest.raises(TorrentError):
        normalize_magnet("magnet:?xt=urn:btmh:1220")
    with pytest.raises(TorrentError):
        parse_torrent(b"invalid")
    first = tmp_path / "sample/first.bin"
    part = tmp_path / "part"
    write_part(first, part, 10, 16)
    assert part.read_bytes() == files["first.bin"][10:26]


@pytest.mark.asyncio
async def test_link_resume_expiry_and_recovery(tmp_path, monkeypatch):
    monkeypatch.setenv("TORRENT_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("TORRENT_PUBLIC_URL", "https://downloads.example.test")
    service = TorrentService()
    torrent = parse_torrent(fixture_torrent(tmp_path)[0])
    folder = service.root / ("data-" + "1" * 24)
    path = folder / "payload" / torrent.files[0][0]
    path.parent.mkdir(parents=True)
    path.write_bytes(b"0123456789")
    entry = service.retain(folder, 123, torrent, {"0": torrent.files[0][0]})
    url = service.link(entry, 0).removeprefix(service.public_url)
    assert url.rsplit("/", 1)[-1] not in (folder / ".manifest.json").read_text()

    service = TorrentService()
    await service.cleanup(recover=True)
    app = web.Application()
    app.router.add_get("/torrent-download/{token}", service.serve)
    async with TestClient(TestServer(app)) as browser:
        result = await browser.get(url)
        assert result.status == 200 and await result.read() == path.read_bytes()
        initial = await browser.get(url, headers={"Range": "bytes=0-3"})
        remainder = await browser.get(url, headers={"Range": "bytes=4-"})
        assert initial.status == remainder.status == 206
        assert remainder.headers["Content-Range"] == "bytes 4-9/10"
        assert await initial.read() + await remainder.read() == b"0123456789"
        assert (await browser.get(url, headers={"Range": "bytes=30-"})).status == 416
        assert (await browser.get(url[:-1] + "!",)).status == 404
        restored = service.entries[folder.name]
        restored["expires"] = time.time() - 1
        assert (await browser.get(url)).status == 404
        await service.cleanup()
        assert not folder.exists()


def free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


@pytest.mark.asyncio
@pytest.mark.skipif(not shutil.which("aria2c") or not os.getenv("TEST_ARIA2"), reason="Enable with TEST_ARIA2=1 and aria2c")
async def test_aria2_magnet_and_selected_file(tmp_path, monkeypatch):
    seed = tmp_path / "seed"
    seed.mkdir()
    metadata, files = fixture_torrent(seed)
    torrent = parse_torrent(metadata)
    peer_port = free_port()
    # No interface-change notifications or router discovery on the local test seed.
    session = lt.session({"enable_ip_notifier": False, "listen_interfaces": f"127.0.0.1:{peer_port}",
                          "enable_dht": False, "enable_lsd": False, "enable_upnp": False, "enable_natpmp": False})
    handle = session.add_torrent({
        "ti": lt.torrent_info(metadata), "save_path": str(seed), "flags": lt.torrent_flags.seed_mode,
    })
    async def tracker(request):
        peer = socket.inet_aton("127.0.0.1") + struct.pack(">H", peer_port)
        return web.Response(body=lt.bencode({b"peers": peer, b"interval": 10, b"complete": 1}))
    app = web.Application()
    app.router.add_get("/announce", tracker)
    async with TestServer(app) as server:
        monkeypatch.setenv("TORRENT_TRUSTED_TRACKERS", str(server.make_url("/announce")))
        monkeypatch.setenv("TORRENT_DATA_DIR", str(tmp_path / "data"))
        monkeypatch.setenv("TORRENT_RPC_PORT", str(free_port()))
        monkeypatch.setenv("TORRENT_PEER_PORT", str(free_port()))
        service = TorrentService()
        try:
            await service.start()
            folder = service.root / "metadata-test"
            folder.mkdir()
            source, _ = await asyncio.wait_for(service.metadata(f"magnet:?xt=urn:btih:{torrent.digest}", folder), 45)
            assert source.digest == torrent.digest
            captured = []
            async def progress(status):
                captured.append(status)
            destination = service.root / "download-test"
            selected = await asyncio.wait_for(service.download(source, [1], destination, progress), 45)
            assert list(selected) == ["1"]
            assert (destination / selected["1"]).read_bytes() == files[destination.joinpath(selected["1"]).name]
            assert captured[-1]["status"] == "complete"
            started = asyncio.Event()
            stalled = asyncio.Event()
            async def pause_progress(status):
                started.set()
                await stalled.wait()
            active = asyncio.create_task(service.download(source, [0], service.root / "cancel-test", pause_progress))
            await asyncio.wait_for(started.wait(), 10)
            active.cancel()
            with pytest.raises(asyncio.CancelledError):
                await active
            assert not await service.rpc("tellActive")
        finally:
            await service.close()
            session.remove_torrent(handle)


def plugin_functions(*names, **dependencies):
    """Exercise the actual handlers without importing production bot configuration."""
    import ast
    from pathlib import Path

    module = ast.parse((Path(__file__).parents[1] / "plugins/torrent_download.py").read_text())
    module.body = [
        node for node in module.body
        if isinstance(node, ast.AsyncFunctionDef) and node.name in names
    ]
    namespace = {"asyncio": asyncio, "time": time, **dependencies}
    exec(compile(module, "plugins/torrent_download.py", "exec"), namespace)
    return [namespace[name] for name in names]


@pytest.mark.asyncio
async def test_telegram_upload_and_split(tmp_path):
    from types import SimpleNamespace

    sent = []
    client = SimpleNamespace(send_video=object(), send_document=object())
    job = SimpleNamespace(user=123)
    async def paced(chat, operation, recipient, path, **options):
        from pathlib import Path
        sent.append((chat, recipient, operation, Path(path).name, Path(path).read_bytes(), options))
    async def compatible(path):
        return True
    upload, = plugin_functions("upload", paced_send=paced, streamable=compatible,
                               PART_SIZE=4, write_part=write_part)
    original = tmp_path / "fixture.mp4"
    original.write_bytes(b"123")
    await upload(client, job, original, tmp_path)
    assert sent[0][0:5] == (123, 123, client.send_video, "fixture.mp4", b"123")
    assert sent[0][5]["supports_streaming"]
    original.write_bytes(b"0123456789")
    sent.clear()
    await upload(client, job, original, tmp_path)
    assert [item[2] for item in sent] == [client.send_document] * 3
    assert b"".join(item[4] for item in sent) == original.read_bytes()
    assert list(tmp_path.iterdir()) == [original]


@pytest.mark.asyncio
async def test_cancellation_checks_owner():
    from types import SimpleNamespace

    replies = []
    task = asyncio.create_task(asyncio.sleep(60))
    job = SimpleNamespace(user=123, task=task)
    client = SimpleNamespace(torrent_requests={"test": job})
    async def answer(text, **options):
        replies.append(text)
    async def edit(*args, **kwargs):
        pass
    handle, = plugin_functions("handle_callback", edit_mux_progress=edit)
    query = SimpleNamespace(data="tor:test:cancel", from_user=SimpleNamespace(id=456),
                            message=None, answer=answer)
    await handle(client, query)
    assert "another user" in replies[-1] and not task.cancelling()
    query.from_user.id = 123
    await handle(client, query)
    with pytest.raises(asyncio.CancelledError):
        await task
    assert replies[-1] == "Task cancelled."


@pytest.mark.asyncio
async def test_restart_cleans_unfinished_data_and_reserves_space(tmp_path, monkeypatch):
    monkeypatch.setenv("TORRENT_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("TORRENT_MAX_BYTES", "100000")
    monkeypatch.setenv("TORRENT_DISK_RESERVE_BYTES", "0")
    service = TorrentService()
    orphan = service.root / ("work-" + "a" * 24)
    orphan.mkdir(parents=True)
    (orphan / "unfinished").write_bytes(b"partial")
    await service.cleanup(recover=True)
    assert not orphan.exists()
    torrent = parse_torrent(fixture_torrent(tmp_path)[0])
    with pytest.raises(TorrentError, match="task size limit"):
        service.allocate(1, torrent, [0, 1], 0)
    assert service.allocate(1, torrent, [0], 0) is None
    with pytest.raises(TorrentError, match="already has an active transfer"):
        service.allocate(2, torrent, [0], 0)
    service.active.clear()
    folder = service.root / ("data-" + "b" * 24)
    payload = folder / "payload" / torrent.files[0][0]
    payload.parent.mkdir(parents=True)
    payload.write_bytes(b"complete")
    cached = service.retain(folder, 1, torrent, {"0": torrent.files[0][0]})
    assert service.allocate(1, torrent, [0], 0) is cached
    service.active.clear()
    assert service.allocate(2, torrent, [0], 0) is None
