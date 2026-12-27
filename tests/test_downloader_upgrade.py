import asyncio
import socket
from unittest.mock import AsyncMock, patch
import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer
from yarl import URL
from helpers import http_input as http
from helpers import torrent_download as engine
from helpers import magnet_resolver


@pytest.mark.asyncio
async def test_direct_file(tmp_path, monkeypatch):
    async def source(request):
        return web.Response(body=b"test bytes",headers={"ETag": '"a1"'})
    app = web.Application()
    app.router.add_get("/demo.bin", source)
    async with TestServer(app) as server:
        url = str(server.make_url("/demo.bin"))
        with pytest.raises(engine.TorrentError):
            await http.inspect_link(url,100)
        monkeypatch.setattr(http, "validate", lambda url:url)
        with pytest.raises(engine.TorrentError):
            await http.inspect_link(url,100)
        monkeypatch.setattr(http, "public_socket", lambda addr:socket.socket(*addr[:3]))
        with pytest.raises(engine.TorrentError):
            await http.inspect_link(url,1)
        item = await http.inspect_link(url,100)
        report = AsyncMock()
        assert await http.fetch_file(item,tmp_path/"data",report) == {"0":"demo.bin"}
        assert (tmp_path/"data/demo.bin").read_bytes() == b"test bytes"
        assert "100.0%" in report.await_args.args[0]
        item.etag = '"changed"'
        with pytest.raises(engine.TorrentError):
            await http.fetch_file(item,tmp_path/"new",report)


def test_public_only():
    for value in ["file:///etc/passwd","https://a:b@example.org","http://example.org:8766"]:
        with pytest.raises(engine.TorrentError):
            http.validate(URL(value))
    for ip in ("127.0.0.1","10.1.2.3","169.254.169.254","224.1.1.1","::1","100.64.0.1"):
        with pytest.raises(engine.TorrentError):
            http.public_socket((2,1,6,"",(ip,80)))


@pytest.mark.asyncio
async def test_resolver_handoff(tmp_path,monkeypatch):
    service = engine.TorrentService()
    service.add = AsyncMock(return_value="only")
    service.remove = AsyncMock()
    service.tell_status = AsyncMock(return_value={"status":"active"})
    item = engine.Torrent("sample","b"*40,b"test",[])
    service.fallback = AsyncMock(return_value=item)
    monkeypatch.setattr(engine, "FALLBACK_DELAY", 0)
    sleep = asyncio.sleep
    with patch.object(asyncio,"sleep",lambda _: sleep(0)):
        uri = "magnet:?xt=urn:btih:"+item.digest
        result, counts = await asyncio.wait_for(service.metadata(uri,tmp_path,owner=8),2)
    assert result is item and counts is None
    service.remove.assert_awaited_once_with("only")
    assert (8,uri) in service.metadata_cache
    with pytest.raises(engine.TorrentError):
        service.remember(uri+"1",item,(8,uri))


@pytest.mark.asyncio
async def test_metadata_only_local_seed(tmp_path):
    lt = pytest.importorskip("libtorrent")
    seed = tmp_path/"seed"
    seed.mkdir()
    source = seed/"test.bin"
    source.write_bytes(b"abc"*12000)
    storage = lt.file_storage()
    lt.add_files(storage,str(source))
    builder = lt.create_torrent(storage,16384,lt.create_torrent.v1_only)
    lt.set_piece_hashes(builder,str(seed))
    data = lt.bencode(builder.generate())
    torrent = engine.parse_torrent(data)
    session = lt.session({"enable_ip_notifier":False,"listen_interfaces":"127.0.0.1:0","enable_dht":False,
                          "enable_lsd":False, "enable_upnp":False,"enable_natpmp":False})
    seeder = session.add_torrent({"ti":lt.torrent_info(data),"save_path":str(seed),
                                  "flags":lt.torrent_flags.seed_mode})
    target = tmp_path/"target"
    target.mkdir()
    client, handle = magnet_resolver.start(lt,"magnet:?xt=urn:btih:"+torrent.digest,[],str(target),True)
    try:
        async with asyncio.timeout(20):
            while not seeder.status().is_seeding or not session.listen_port():
                await asyncio.sleep(.1)
            handle.connect_peer(("127.0.0.1",session.listen_port()))
            while not (result:=magnet_resolver.metadata(handle)):
                await asyncio.sleep(.1)
        assert engine.parse_torrent(result).digest == torrent.digest
        assert handle.status().total_payload_download == 0
        assert not (target/"test.bin").exists()
    finally:
        client.remove_torrent(handle)
        session.remove_torrent(seeder)


@pytest.mark.asyncio
async def test_stalled_payload_keeps_gid(tmp_path):
    service = engine.TorrentService()
    service.add = AsyncMock(return_value="same")
    service.remove = AsyncMock()
    service.rpc = AsyncMock()
    service.tell_status = AsyncMock(side_effect=[{"status":s} for s in ("active","paused","complete")])
    folder = tmp_path/"out"
    async def report(status):
        if status["status"] == "complete":
            (folder/"x").write_bytes(b"z")
    with patch.object(engine,"time") as clock, patch.object(asyncio,"sleep",AsyncMock()):
        clock.monotonic.side_effect = [0,121,124,127]
        await service.download(engine.Torrent("x","d",b"",[("x",1)]),[0],folder,report)
    assert [c.args for c in service.rpc.await_args_list] == [("pause","same"),("unpause","same")]
    service.add.assert_awaited_once()


def test_cache_requires_validator_and_same_owner(tmp_path):
    service = engine.TorrentService()
    service.root = tmp_path
    service.reserve = 0
    item = http.DirectFile("x","digest",b"",[("x",1)],URL("https://example.org/x"),"")
    folder = tmp_path/"stored"
    (folder/"payload").mkdir(parents=True)
    (folder/"payload/x").write_bytes(b"x")
    entry = service.retain(folder,7,item,{"0":"x"})
    assert service.allocate(7,item,[0],0) is None
    service.active.clear()
    item.etag = '"stable"'
    assert service.allocate(8,item,[0],0) is None
    service.active.clear()
    assert service.allocate(7,item,[0],0) is entry
