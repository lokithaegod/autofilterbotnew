"""Owner-requested public file downloads. Never persist URLs or credentials."""
import hashlib
import ipaddress
import re
import socket
import time
from dataclasses import dataclass, field

import aiohttp
from yarl import URL

from helpers.torrent_download import Torrent, TorrentError, progress_text


def public_socket(addr):
    family, kind, proto, _, endpoint = addr
    ip = ipaddress.ip_address(endpoint[0])
    if ip.version != 4 or not ip.is_global or ip.is_multicast or ip.is_reserved or endpoint[1] not in (80, 443):
        raise TorrentError("Only public HTTP(S) file addresses are allowed.")
    return socket.socket(family, kind, proto)


def validate(url):
    if (url.scheme not in ("http", "https") or not url.host or url.user is not None
            or url.password is not None or url.port != (443 if url.scheme == "https" else 80)):
        raise TorrentError("Use a public HTTP(S) file URL on its standard port.")
    return url


def session():
    connector = aiohttp.TCPConnector(family=socket.AF_INET, socket_factory=public_socket)
    return aiohttp.ClientSession(connector=connector, cookie_jar=aiohttp.DummyCookieJar(),
                                 auto_decompress=False, headers={"Accept-Encoding": "identity"},
                                 timeout=aiohttp.ClientTimeout(total=43200, connect=15, sock_read=45))


async def request(client, method, url, headers=None):
    for _ in range(5):
        response = await client.request(method, validate(url), allow_redirects=False, headers=headers)
        if response.status == 200:
            if (response.content_length and response.content_type not in ("text/html", "application/xhtml+xml")
                    and response.headers.get("Content-Encoding", "identity") == "identity"):
                return response
            response.close()
            break
        response.close()
        if response.status not in (301, 302, 303, 307, 308) or not response.headers.get("Location"):
            break
        target = url.join(URL(response.headers["Location"]))
        if url.scheme == "https" and target.scheme != "https":
            break
        url = target
    raise TorrentError("Use a direct file link supporting HEAD and Content-Length.")


@dataclass
class DirectFile(Torrent):
    url: URL = field(repr=False)
    etag: str = field(repr=False)


async def inspect_link(value, limit):
    url = validate(URL(value).with_fragment(None))
    async with session() as client, await request(client, "HEAD", url) as response:
        size = response.content_length
        if size > limit:
            raise TorrentError("File exceeds the configured task size limit.")
        name = re.sub(r"[^\w. -]", "_", response.url.name).strip(". ") or "download.bin"
        name = name.encode()[-190:].decode(errors="ignore").strip(". ") or "download.bin"
        etag = response.headers.get("ETag", "")
        if not re.fullmatch(r'"[^"]+"', etag):
            etag = ""
        key = hashlib.sha256(f"{url}\\n{size}\\n{etag}".encode()).hexdigest()
        return DirectFile(name, key, b"", [(name, size)], url, etag)


async def fetch_file(item, folder, report):
    folder.mkdir(mode=0o700)
    total = item.files[0][1]
    headers = {"If-Match": item.etag} if item.etag else {}
    async with session() as client, await request(client, "GET", item.url, headers) as response:
        if response.content_length != total or (item.etag and item.etag != response.headers.get("ETag")):
            raise TorrentError("Remote file changed. Submit the link again.")
        start = update = time.monotonic()
        done = 0
        with (folder/item.name).open("xb") as target:
            async for chunk in response.content.iter_chunked(256*1024):
                done += len(chunk)
                if done > total:
                    raise TorrentError("File exceeds its advertised size.")
                target.write(chunk)
                now = time.monotonic()
                if now >= update or done == total:
                    update = now + 10
                    await report(progress_text("HTTP download · " + item.name, done, total,
                                               int(done/max(.1, now-start))))
    if done != total:
        raise TorrentError("Incomplete HTTP download.")
    return {"0": item.name}
