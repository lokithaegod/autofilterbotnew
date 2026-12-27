# CineBuddy catalogue import

This optional Pyrogram plugin uses the existing owner ID, MongoDB and user session. It processes one owner-selected title or episode range at a time. Use a single running worker. Only import material authorized for publication. No code handles ads, starts third-party bots, downloads videos, probes subtitles or lifts forwarding restrictions.

## Setup

Use the same Telegram user account that receives the source files. Give it posting access in @moviesstorebotmg. After deploying the plugin, send /storechannel privately as owner. Verify the channel and set STORE_CHANNEL_ID to its signed numeric ID in the service environment. Forwarding fails closed without this pin. STORE_SOURCES accepts comma-separated bot usernames without @ and defaults to IrisFileStore122Bot. Keep session strings out of chat and source control.

## Movies

Install tools/catalogue.user.js using a userscript manager. Open Available Downloads, choose New title, enter a consistent title and year, two-letter original audio code and movie category. Exclude anime. For each original and Tamil quality, activate the website Subtitle and audio filters, then Capture. Confirm the displayed language and subtitle filter. Include 480p for fallback. The script reads visible text and SUB labels. It requires a separate filename line and may need adapting if the site changes. Export and send catalogue.json privately as a document with caption /storeplan.

Review selection.txt and request the selected files normally on the same Telegram account, completing any required ads yourself. Use /storewatch for a 30-minute check or /storescan for an immediate preview. It searches the most recent 500 messages per configured source and compares filenames and rounded sizes. A second selection uses actual Telegram byte sizes. If fewer files match, review the partial preview before publishing. Use /storescan again for late arrivals.

## Direct season packs

For received packs use /storeseries en en IrisFileStore122Bot 101 115 Example Show then /storescan. Arguments are original language, active audio, bot, first and last source message IDs inclusive and the filename title prefix. Use a homogeneous range of up to 500 message IDs and repeat for Tamil with the same title. Only names with S01E02-style episode and explicit resolution qualify. Direct packs rely on the owner's audio selection. There is no subtitle check for packs.

## Delivery

Review the entire preview and send /storepublish with its eight-character code. Telegram forwards the original messages, including captions. /storestatus shows state and selection count. /storepause and /storestop take effect between sends. Resume approved interrupted sends with /storeresume or /storeretry. Restart interrupted monitoring with /storewatch. A new plan replaces the current job. Sent records persist. A pending entry in MergeBot.store_ledger means delivery is uncertain. Verify against the channel before marking it sent or deleting it to retry.

Within each episode, quality and language, keep at least 100,000,000 bytes apart. Maximize eligible count up to four originals, then prefer better sources and bitrate. Tamil dubs have no cap. Dual audio counts toward both. No 360p. No 480p when higher eligible quality exists for that language. A later higher-quality release does not delete prior posts.

Run python -m unittest discover -s tests -p test_store_selection.py and node tests/catalogue.test.js. Live catalogue layout, user session, channel permissions and deployment still need validation. This version does not crawl the full site or discover new titles unattended.
