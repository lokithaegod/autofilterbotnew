#!/usr/bin/env bash
# Run as root on loki. Keep browser ownership with the existing service user.
set -euo pipefail
cd /srv/cinebuddy/app
user=$(systemctl show cinebuddy.service -p User --value)
[[ $user == cinebuddy ]]
for python in /srv/cinebuddy/venv/bin/python venv/bin/python .venv/bin/python; do
    [[ -x $python ]] || continue
    if ! "$python" -c 'import playwright.async_api' 2>/dev/null; then
        "$python" -m pip install playwright
    fi
    runuser -u "$user" -- "$python" -m playwright install chromium
    runuser -u "$user" -- "$python" - <<'PY'
from playwright.sync_api import sync_playwright
with sync_playwright() as pw:
    browser = pw.chromium.launch(headless=True,chromium_sandbox=True)
    page = browser.new_page()
    page.set_content("<h1>Catalogue test</h1>")
    assert page.locator("h1").inner_text() == "Catalogue test"
    browser.close()
PY
    echo "Chromium smoke check passed"
    exit 0
done
echo "No CineBuddy virtual environment found" >&2
exit 1
