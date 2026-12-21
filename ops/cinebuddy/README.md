# CineBuddy on Ubuntu 24.04

Run the reviewed installer with system Python in a root SSH terminal. Fetching just the installer leaves the running checkout unchanged. Keep the separate backup passphrase in a password manager. A root-only file at `/etc/cinebuddy/backup.key` supports unattended encryption. The service receives a systemd credential. Anyone with root access could read that key, so keep an independent copy off the VPS. Never send the key to Telegram. Re-running install reuses it.

The installer expects the existing cinebuddy account, `/srv/cinebuddy/app`, Python 3.12 virtual environment, config.env, authenticated Pyrogram session, working MergeBot database, GnuPG, Git and systemd. The configured OWNER must be the numeric private user who has already started this bot. It sends an encrypted document immediately and every day at 03:00 India time (21:30 UTC). Only the private OWNER receives it. Telegram retains those messages until deleted. Seven recent verified archives stay under /var/lib/cinebuddy-backups. Extra retries can create extra archives. A missed timer runs on the next boot. A failed job retries after 15 minutes, up to three starts per two hours. Verify the first delivery and save a copy outside Telegram too.

## Check service and backup

```sh
systemctl is-enabled cinebuddy.service cinebuddy-backup.timer
systemctl is-active cinebuddy.service cinebuddy-backup.timer
systemctl list-timers cinebuddy-backup.timer --no-pager
systemctl show cinebuddy-backup.service -p Result -p ExecMainStatus
journalctl -u cinebuddy-backup.service -n 15 --no-pager
```

The backup service runs once per invocation and normally becomes inactive after success. To back up on demand, run `systemctl start cinebuddy-backup.service`. A successful API response checks the private chat ID and file length. Confirm receipt yourself. A missing message or part needs investigation. Large archives split into 45,000,000-byte parts.

## Manage the bot

Installation leaves the current tmux bot alone. The systemd process watches that existing Python process every five seconds. After the existing process exits, systemd waits 30 seconds and starts the bot directly as cinebuddy. It also starts the bot after reboot. If connectivity fails and the bot exits, systemd retries every 30 seconds. This does not detect a hung process or recover in-memory jobs.

Do not launch a second bot in tmux. When ready to hand over immediately, wait until all jobs finish, verify the original pane is still the bot and systemd is active, then send Ctrl+C once via `tmux send-keys -t cinebuddy-service C-c`. Wait about a minute and test /start. After handoff, use `systemctl restart cinebuddy.service` for planned restarts. Until then, stopping systemd alone stops the watcher and leaves tmux running. Keep logs private.

To undo automation, run `systemctl disable --now cinebuddy-backup.timer cinebuddy.service` and stop any ongoing backup with `systemctl stop cinebuddy-backup.service`. This stops a systemd-managed bot. Check for remaining processes before reverting to tmux. Preserve all archives and keys.

## Recovery drill

Use a trusted, isolated machine with GnuPG, MongoDB Database Tools and a fresh local MongoDB instance. Use an empty, private directory. Download all parts for one timestamp. For multipart files only, concatenate them in numeric order, e.g. `cat cinebuddy-TIMESTAMP.tar.gz.gpg.part???? > backup.gpg`. For a single file, use its actual name in place of backup.gpg. Check the SHA256 against the caption.

```sh
umask 077
sha256sum backup.gpg
gpg --output restore.tar.gz --decrypt backup.gpg &&
mkdir -m 700 restore &&
tar -xzf restore.tar.gz -C restore --no-same-owner
```

After successful extraction, inspect restore/manifest.json for the revision and document counts. Restore to a new database on the isolated machine only.

```sh
mongorestore --uri=mongodb://127.0.0.1:27017 --stopOnError \
  --nsFrom='MergeBot.*' --nsTo='RecoveredMergeBot.*' restore/dump
```

Compare counts, settings and indexes before planning a production cutover. This is a live collection-by-collection logical export, so concurrent writes can span different points in time. No MongoDB users, server configuration or other databases are exported. Unsupported views or collection types fail the job. The archive contains application files, config.env, a SQLite online backup of merge-bot.session, a dependency list and a copy of this installer. It excludes Git history, virtual environments, application logs, downloads, external torrent data and the encryption key.

On a replacement VPS restore the app to /srv/cinebuddy/app under the cinebuddy account. Recreate .venv using the dependency list and install system requirements including FFmpeg. Confirm the restored database and config point to the intended MergeBot deployment. Keep secrets private. Stop any old instance before starting a restored session. Use a trusted copy of the installer for the new machine. Never run unverified archive code as root.

## Local tests

Run `python -m unittest discover -s ops/cinebuddy` from the repository with the bot dependencies installed. The restore drill needs mongod and mongorestore on PATH. It uses a disposable local database and synthetic credentials. Telegram calls are mocked.
