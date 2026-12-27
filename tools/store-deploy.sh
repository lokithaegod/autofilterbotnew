#!/usr/bin/env bash
# Run from /srv/cinebuddy/app as root after fetching the verified merge commit.
set -euo pipefail
target=${1:?expected merge commit}
[[ $target =~ ^[a-f0-9]{40}$ ]]
cd /srv/cinebuddy/app
owner=$(stat -c %U .git)
repo() { runuser -u "$owner" -- git "$@"; }
[[ $(repo branch --show-current) == merge-bot-preview ]]
[[ $(repo rev-parse FETCH_HEAD) == "$target" ]]
repo diff --quiet
repo diff --cached --quiet
previous=$(repo rev-parse HEAD)
repo merge-base --is-ancestor "$previous" "$target"
systemctl is-active --quiet cinebuddy.service
echo "Previous build $previous"
python=python3
for path in /srv/cinebuddy/venv/bin/python venv/bin/python .venv/bin/python; do
    if [[ -x $path ]]; then python=$path; break; fi
done
repo merge --ff-only "$target"
runuser -u "$owner" -- "$python" -B -m unittest discover -s tests -p 'test_store*.py'
runuser -u "$owner" -- "$python" -B -c 'import ast,pathlib
for f in ["bot.py","plugins/store_import.py"]:
    ast.parse(pathlib.Path(f).read_text())'
systemctl restart cinebuddy.service
sleep 10
systemctl is-active --quiet cinebuddy.service
pid=$(systemctl show -p MainPID --value cinebuddy.service)
[[ $pid -gt 0 ]]
count=$(pgrep -u cinebuddy -fc 'python[^ ]* (.*[/])?bot[.]py( |$)' || true)
[[ $count == 1 ]] || { echo "Unexpected bot count $count"; exit 1; }
echo "CineBuddy $target running, one bot, service PID $pid. Check /storehelp."
