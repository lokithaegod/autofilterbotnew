"""Short-lived libtorrent metadata lookup, launched without Telegram credentials."""
import json
import sys
import time


def start(lt, uri, trackers, directory, offline=False):
    session = lt.session({
        "enable_ip_notifier": False,
        "listen_interfaces": "127.0.0.1:0" if offline else "0.0.0.0:0",
        "enable_dht": not offline, "enable_lsd": False, "enable_upnp": False,
        "enable_natpmp": False, "connections_limit": 45,
        "max_metadata_size": 4194304, "ssrf_mitigation": True,
        "upload_rate_limit": 65536,
    })
    params = lt.parse_magnet_uri(uri)
    params.save_path = directory
    params.trackers = list(trackers)
    flags = lt.torrent_flags
    params.flags &= ~(flags.auto_managed | flags.paused)
    params.flags |= flags.upload_mode | flags.default_dont_download | flags.override_trackers
    return session, session.add_torrent(params)


def metadata(handle):
    if handle.status().has_metadata:
        info = handle.torrent_file()
        raw = info.info_section() if hasattr(info, "info_section") else info.metadata()
        return b"d4:info" + bytes(raw) + b"e"


if __name__ == "__main__":
    import libtorrent as lt
    uri, trackers, folder = json.load(sys.stdin)
    session, handle = start(lt, uri, trackers, folder)
    deadline = time.monotonic() + 135
    while time.monotonic() < deadline:
        data = metadata(handle)
        if data:
            sys.stdout.buffer.write(data)
            sys.stdout.buffer.flush()
            break
        time.sleep(.5)
    session.remove_torrent(handle)
