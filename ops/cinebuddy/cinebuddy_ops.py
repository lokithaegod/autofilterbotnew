"""CineBuddy VPS installer and workers. Only install runs as root."""
from datetime import datetime, timezone
import getpass
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import subprocess as sp
import sys
import tarfile
import tempfile
import time

APP = Path('/srv/cinebuddy/app')
PYTHON = APP / '.venv/bin/python'
HERE = Path('/usr/local/lib/cinebuddy/cinebuddy_ops.py')
KEY = Path('/etc/cinebuddy/backup.key')
OUT = Path('/var/lib/cinebuddy-backups')
UNITS = Path('/etc/systemd/system')
PART = 45_000_000
BOT = 'cinebuddy.service'
JOB = 'cinebuddy-backup.service'
TIMER = 'cinebuddy-backup.timer'
MARK = '# Managed by CineBuddy VPS installer v1\n'
COMMON = f"""[Service]
User=cinebuddy
WorkingDirectory={APP}
UMask=0077
NoNewPrivileges=true
"""
FILES = {
    BOT: MARK + f"""[Unit]
Description=CineBuddy mux bot
Wants=network-online.target
After=network-online.target
StartLimitIntervalSec=0

{COMMON}Environment=TORRENT_SERVICE=1 TORRENT_CONCURRENT=1
Environment=TORRENT_DATA_DIR=/srv/cinebuddy/torrent-data
Environment=TORRENT_TRUSTED_TRACKERS=http://bttracker.debian.org:6969/announce
ExecStart=/usr/bin/python3 -I {HERE} supervise
Restart=always
RestartSec=30s
KillSignal=SIGINT
TimeoutStopSec=90
StandardOutput=null
StandardError=journal

[Install]
WantedBy=multi-user.target
""",
    JOB: MARK + f"""[Unit]
Description=Encrypted CineBuddy application and MergeBot backup
Wants=network-online.target
After=network-online.target
StartLimitIntervalSec=2h
StartLimitBurst=3

{COMMON}Type=oneshot
StateDirectory=cinebuddy-backups
StateDirectoryMode=0700
LoadCredential=passphrase:{KEY}
PrivateTmp=true
ExecStart={PYTHON} -I {HERE} backup
TimeoutStartSec=40min
Restart=on-failure
RestartSec=15min
""",
    TIMER: MARK + """[Unit]
Description=Daily CineBuddy backup at 03:00 India time

[Timer]
OnCalendar=*-*-* 21:30:00 UTC
Persistent=true
AccuracySec=1min

[Install]
WantedBy=timers.target
"""
}


def install():
    if os.geteuid() or not sys.stdin.isatty():
        sys.exit("Run as root in an interactive SSH terminal.")
    if not Path('/run/systemd/system').is_dir():
        sys.exit("systemd unavailable. No changes made.")
    if not shutil.which('gpg') or not shutil.which('systemd-analyze'):
        sys.exit('GnuPG and systemd-analyze are required.')
    for path in [PYTHON, APP/'bot.py', APP/'config.env', APP/'merge-bot.session']:
        if not path.is_file():
            sys.exit(f'Missing {path}')
    for name in FILES:
        path = UNITS/name
        if path.is_symlink() or (path.exists() and not path.read_text().startswith(MARK)):
            sys.exit(f'Refusing to replace {path}')
        if not path.exists():
            found = sp.run(['systemctl', 'cat', name], stdout=sp.DEVNULL, stderr=sp.DEVNULL)
            if found.returncode == 0:
                sys.exit(f'Existing unit {name} needs manual review.')
    # Run virtualenv dependencies only under the app user.
    sp.run(['runuser', '-u', 'cinebuddy', '--', str(PYTHON), '-I', '-c',
            'import dotenv, requests, pymongo, bson, sqlite3'], cwd=APP, check=True)
    KEY.parent.mkdir(mode=0o700, exist_ok=True)
    if not KEY.exists():
        secret = getpass.getpass('New backup passphrase (16+ characters, save separately): ')
        if len(secret) < 16 or secret != getpass.getpass('Repeat backup passphrase: '):
            sys.exit('Too short or different. Run again.')
        with KEY.open('x') as f:
            f.write(secret + '\n')
    elif KEY.is_symlink() or KEY.stat().st_uid != 0 or KEY.stat().st_size < 17:
        sys.exit('Inspect backup key permissions and content locally.')
    KEY.chmod(0o600)
    HERE.parent.mkdir(mode=0o755, parents=True, exist_ok=True)
    HERE.parent.chmod(0o755)
    HERE.write_bytes(Path(__file__).read_bytes())
    HERE.chmod(0o644)
    with tempfile.TemporaryDirectory() as tmp:
        paths = []
        for name, content in FILES.items():
            path = Path(tmp)/name
            path.write_text(content)
            paths.append(str(path))
        sp.run(['systemd-analyze', 'verify', *paths], check=True)
    for name, content in FILES.items():
        path = UNITS/name
        path.write_text(content)
        path.chmod(0o644)
    def ctl(*args):
        sp.run(['systemctl', *args], check=True)
    ctl('daemon-reload')
    ctl('enable', '--now', BOT, TIMER)
    ctl('is-active', BOT, TIMER)
    ctl('list-timers', TIMER, '--no-pager')
    print('Making the first encrypted backup. The running tmux job can continue.', flush=True)
    # The timer is already enabled even if SSH disconnects during the upload.
    if sp.run(['systemctl', 'start', JOB]).returncode:
        sys.exit('Backup unconfirmed. Check journalctl -u cinebuddy-backup -n 15 --no-pager')
    print('Backup job completed. Check the private owner chat for every part.')


def running_bot():
    for path in Path('/proc').glob('[0-9]*'):
        try:
            if path.stat().st_uid != os.getuid() or int(path.name) == os.getpid():
                continue
            args = (path/'cmdline').read_bytes().split(b'\0')
            if not Path(os.fsdecode(args[0])).name.startswith('python'):
                continue
            if any(arg in (b'bot.py', b'./bot.py', bytes(APP/'bot.py')) for arg in args[1:]):
                if (path/'cwd').resolve(strict=True) == APP.resolve():
                    return int(path.name)
        except (FileNotFoundError, ProcessLookupError, PermissionError):
            continue


def supervise():
    # Avoid disrupting an in-flight mux. After tmux exits, systemd owns all future runs.
    pid = running_bot()
    if pid:
        print(f'Watching existing bot {pid}; waiting for handoff', file=sys.stderr)
        while running_bot():
            time.sleep(5)
        return  # Restart=always reschedules with backoff.
    os.execv(PYTHON, [str(PYTHON), '-u', 'bot.py'])


def export_db(db, root):
    """BSON + Extended JSON metadata for mongorestore, without database credentials."""
    from bson import decode_file_iter, json_util
    from bson.codec_options import CodecOptions
    from bson.raw_bson import RawBSONDocument
    root.mkdir(parents=True)
    counts = {}
    for info in db.list_collections():
        name = info['name']
        if name.startswith('system.'):
            continue
        if info['type'] != 'collection' or not re.fullmatch(r'[A-Za-z0-9_.-]+', name):
            raise ValueError('Unsupported collection or view')
        coll = db[name]
        meta = {'collectionName': name, 'options': info.get('options', {}),
                'indexes': list(coll.list_indexes())}
        (root/(name + '.metadata.json')).write_text(json_util.dumps(
            meta, json_options=json_util.CANONICAL_JSON_OPTIONS))
        data = root/(name + '.bson')
        raw = coll.with_options(codec_options=CodecOptions(document_class=RawBSONDocument))
        count = 0
        with data.open('wb') as out, raw.find({}).batch_size(250) as cursor:
            for document in cursor:
                out.write(document.raw)
                count += 1
        with data.open('rb') as src:
            if sum(1 for _ in decode_file_iter(src)) != count:
                raise ValueError('BSON readback failed')
        counts[name] = count
    if not counts or not sum(counts.values()):
        raise ValueError('Empty MergeBot database')
    return counts


def snapshot_session(dest):
    with sqlite3.connect((APP/'merge-bot.session').as_uri()+'?mode=ro', uri=True) as src:
        with sqlite3.connect(dest) as dst:
            src.backup(dst, pages=128)
            if dst.execute('PRAGMA integrity_check').fetchone() != ('ok',):
                raise ValueError('Bad Telegram session')
            if not dst.execute('SELECT 1 FROM sessions WHERE auth_key IS NOT NULL').fetchone():
                raise ValueError('Empty Telegram session')
        dst.close()
    src.close()


def make_archive(tmp, db, stamp):
    session = tmp/'merge-bot.session'
    snapshot_session(session)
    counts = export_db(db, tmp/'dump'/'MergeBot')
    revision = (sp.check_output(['git', 'rev-parse', 'HEAD'], cwd=APP, text=True).strip()
                if (APP/'.git').exists() else None)
    (tmp/'manifest.json').write_text(json.dumps(
        {'timestamp_utc': stamp, 'git': revision, 'MergeBot': counts}, indent=2))
    (tmp/'packages.txt').write_bytes(sp.check_output([sys.executable, '-I', '-m', 'pip', 'freeze']))
    def include(item):
        path = Path(item.name)
        if any(p in {'.venv', 'venv', 'downloads', '__pycache__', '.git', 'torrent-data',
                     '.pytest_cache'} for p in path.parts):
            return None
        if path.name.startswith(('mergebotlog.txt', 'merge-bot.session')):
            return None
        return item if item.isdir() or item.isfile() else None
    archive = tmp/'bundle.tar.gz'
    with tarfile.open(archive, 'w:gz') as tar:
        tar.add(APP, 'app', filter=include)
        tar.add(session, 'app/merge-bot.session')
        for name in ['dump', 'manifest.json', 'packages.txt']:
            tar.add(tmp/name, name)
        tar.add(Path(__file__), 'cinebuddy_ops.py')
    with tarfile.open(archive, 'r:gz') as tar:
        for name in ['app/bot.py', 'app/config.env', 'app/merge-bot.session']:
            if tar.getmember(name).size == 0:
                raise ValueError('Empty application file')
    print('Verified application files, SQLite and', len(counts), 'MongoDB collections', flush=True)
    return archive


def digest(file):
    with file.open('rb') as f:
        return hashlib.file_digest(f, 'sha256').hexdigest()


def encrypt(archive, key, target):
    # Do not use a cached passphrase for the readback test.
    with tempfile.TemporaryDirectory() as home:
        common = ['gpg', '--no-options', '--homedir', home, '--batch', '--no-tty',
                  '--pinentry-mode', 'loopback', '--no-symkey-cache', '--passphrase-file', str(key)]
        sp.run([*common, '--cipher-algo', 'AES256', '--compress-algo', 'none',
                '-o', str(target), '--symmetric', str(archive)], check=True)
        with sp.Popen([*common, '--decrypt', str(target)], stdout=sp.PIPE) as proc:
            check = hashlib.file_digest(proc.stdout, 'sha256').hexdigest()
        if proc.returncode or check != digest(archive):
            raise ValueError('Encrypted backup readback failed')


def send_owner(cfg, file):
    import requests
    owner = str(cfg['OWNER']).strip()
    token = cfg['BOT_TOKEN']
    if not re.fullmatch('[1-9][0-9]*', owner) or not re.fullmatch('[0-9]+:[a-zA-Z0-9_-]+', token):
        raise ValueError('Invalid owner ID or bot token')
    count = (file.stat().st_size + PART - 1)//PART
    if not count:
        raise ValueError('Empty backup')
    checksum = digest(file)
    with requests.Session() as http, file.open('rb') as data:
        http.trust_env = False
        for i in range(1, count+1):
            name = file.name if count == 1 else f'{file.name}.part{i:04d}'
            payload = data.read(PART)
            caption = (f'CineBuddy encrypted backup {i}/{count}\n'
                       f'Application, session and MergeBot\nSHA256 (whole file) {checksum}')
            result = http.post('https://api.telegram.org/bot'+token+'/sendDocument',
                               data={'chat_id': owner, 'caption': caption},
                               files={'document': (name, payload, 'application/octet-stream')},
                               allow_redirects=False, timeout=(15, 180))
            if result.status_code != 200:
                raise RuntimeError(f'Telegram HTTP {result.status_code}')
            reply = result.json()
            message = reply['result']
            chat = message['chat']
            if (not reply['ok'] or chat['type'] != 'private' or str(chat['id']) != owner
                    or message['document']['file_size'] != len(payload)):
                raise ValueError('Telegram delivery check failed')
            if i < count:
                time.sleep(2)
    print(f'Confirmed {count} encrypted part(s) in owner chat', flush=True)


def backup():
    stage = 'configuration'
    try:
        from dotenv import dotenv_values
        from pymongo import MongoClient
        key = Path(os.environ['CREDENTIALS_DIRECTORY'])/'passphrase'
        cfg = dotenv_values(APP/'config.env')
        uri = cfg['DATABASE_URL']
        if not uri:
            raise ValueError('Missing connection')
        stamp = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')
        final = OUT/f'cinebuddy-{stamp}.tar.gz.gpg'
        with tempfile.TemporaryDirectory() as folder, tempfile.TemporaryDirectory(dir=OUT) as staging:
            tmp = Path(folder)
            stage = 'MongoDB connection'
            with MongoClient(uri, serverSelectionTimeoutMS=20000) as client:
                client.admin.command('ping')
                stage = 'SQLite, MergeBot export and archive'
                archive = make_archive(tmp, client['MergeBot'], stamp)
            stage = 'encryption and verification'
            encrypted = Path(staging)/'encrypted.gpg'
            encrypt(archive, key, encrypted)
            encrypted.replace(final)
        stage = 'local retention'
        for old in sorted(OUT.glob('cinebuddy-????????T??????Z.tar.gz.gpg'))[:-7]:
            old.unlink()
        stage = 'owner upload'
        send_owner(cfg, final)
    except Exception as exc:
        # Never log API URLs, message content, or MongoDB URIs.
        reason = str(exc) if type(exc) is RuntimeError and re.fullmatch(
            r'Telegram HTTP [0-9]{3}', str(exc)) else type(exc).__name__
        sys.exit(f'Backup failed during {stage} ({reason})')


if __name__ == '__main__':
    os.umask(0o077)
    if sys.argv[1:] == ['install']:
        install()
    elif sys.argv[1:] == ['supervise']:
        supervise()
    elif sys.argv[1:] == ['backup']:
        backup()
    else:
        sys.exit('Choose install, supervise or backup.')
