# Torrent downloads

CineBuddy accepts BitTorrent v1 magnets and .torrent files in private chats from the owner and existing approved users. Hybrid torrents with a v1 hash can also be used. Aria2 downloads the selected files, and CineBuddy uses the existing Telegram client and pacing. The owner enables admission with `/torrent on` and pauses new requests with `/torrent off`. Turning admission off also blocks new delivery from in-progress requests. Issued links expire individually.

## VPS requirements

- Aria2 1.36 or newer and Python 3.11 or newer. On Ubuntu the binary is provided by the `aria2` package. Install the optional Python dependencies into the bot virtual environment with `.venv/bin/pip install -r requirements-torrent.txt`.
- Run under a dedicated unprivileged service account with a private writable data directory. Use firewall or process sandbox rules to deny new Aria2 peer/tracker connections to loopback, private, link-local, and cloud metadata destinations. Allow replies to the bot's IPv4 loopback RPC connection. Keep Aria2 RPC and the download app off the public firewall. Torrent-supplied tracker and web-seed URLs are stripped. Public DHT can find peers, or an administrator can configure trusted tracker URLs.
- For browser links, an HTTPS domain pointing to the VPS with an HTTPS reverse proxy. The proxy should forward only `/torrent-download/` to the HTTP listener, preserve Range headers, disable response buffering and avoid logging download URLs. The HTTP listener binds IPv4 loopback.
- Telegram uploads use the bot session. MP4 files identified as H.264 with AAC audio can use Telegram streaming when `ffprobe` is available. Files larger than 1,900,000,000 bytes are sent as numbered raw parts. Concatenate the parts in numerical order to recover the original file. Original media is never re-encoded.

## Optional environment variables

| Name | Default | Meaning |
| --- | --- | --- |
| `TORRENT_SERVICE` | unset | Set to `1` to start the local service. |
| `TORRENT_DATA_DIR` | `torrent-data` | Private directory with mode 0700. Keep outside the bot's normal media cleanup directory. |
| `TORRENT_PUBLIC_URL` | unset | Public HTTPS origin, such as `https://downloads.example.net`. Enables Direct Download Link. |
| `TORRENT_HTTP_PORT` | `8765` | Loopback HTTP port. |
| `TORRENT_RPC_PORT` | `8766` | Loopback Aria2 RPC port. |
| `TORRENT_PEER_PORT` | `6881` | Aria2 peer and DHT port. |
| `TORRENT_CONCURRENT` | `2` | Active transfer slots. |
| `TORRENT_MAX_BYTES` | 30 GiB | Maximum selected bytes per task. |
| `TORRENT_STORAGE_BYTES` | 100 GiB | Storage budget including reservations. |
| `TORRENT_DISK_RESERVE_BYTES` | 10 GiB | Free disk space reserved for the VPS. |
| `TORRENT_TRUSTED_TRACKERS` | unset | Optional comma-separated tracker URLs controlled by the administrator. |

Example Nginx location inside an existing HTTPS server block:

```nginx
location /torrent-download/ {
    access_log off;
    proxy_buffering off;
    proxy_pass http://127.0.0.1:8765;
}
```

Link tokens grant anyone holding the URL download access until expiry. Share them only with authorized recipients. HTTP Range supports conventional browser resume during the 24-hour lifetime. An expired or unknown token returns 404. Completed data is retained for up to 24 hours after its last issued link, or for 24 hours after download if no link was issued. Cleanup runs every 30 seconds and on restart. Interrupted, unretained data is discarded on restart. Only the same Telegram account can reuse its completed downloads. The progress screen reports connected peers, as Aria2 does not provide a complete swarm scrape.

## Tests

Install `pytest` and `pytest-asyncio` alongside the optional dependencies and run:

```bash
TEST_ARIA2=1 python -m pytest -q tests/test_torrent_download.py
```

The Aria2 test uses a local tracker and a generated seed. The HTTP tests use a local server. Telegram upload and callback tests use a mocked client and an isolated test environment.
