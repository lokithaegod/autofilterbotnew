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

Run python -m unittest discover -s tests -p test_store_selection.py and node tests/catalogue.test.js. Live catalogue layout, user session, channel permissions and deployment still need validation. Full archive crawling is not included. See release discovery below.

## Live status and release discovery

Use /storehelp in owner DM. /storechannel now displays a one-time command to pin the verified numeric channel ID in MongoDB when STORE_CHANNEL_ID is unset. Environment settings override the pin. /storeids IrisFileStore122Bot shows recent IDs.

Use /storelatest all for the current public Movie, Series and Asian listing cards. /storelatest reports new titles and changed episode markers since the previous scan. /storemonitor on enables hourly checks while the service is running. /storemonitor off disables scheduled checks. Reports go only to the owner. /storestatus includes the last scan, transfer progress and age. No catalogue command sends media or approves publication.

The public latest pages are bounded and can include overlapping titles. Listings without category metadata may require manual removal of anime. Private content, earlier catalogue pages, paid access and advertisement checks are outside this scanner. If a category fails to load, its previous snapshot is retained. A static listing without server-rendered cards reports unavailable. Complete normal access on the website for each selected title.

Run python -m unittest discover -s tests -p 'test_store*.py' before deploying. For the existing loki host, tools/store-deploy.sh requires a clean tracked checkout, a fast-forward from the existing production branch to the expected fetched SHA, and the running cinebuddy.service. It runs offline tests before restarting. A test failure leaves the previous process running with the updated checkout on disk. Check the service manually on any failure.

## Priority and archive order

Send a catalogue JSON document with caption /storequeue to stage it. Repeat for multiple titles, then use /storequeue without an attachment for the top ten and /storenext to activate the first. /storeplan still starts immediately when idle and queues otherwise. A completed publication prepares the next selection automatically. Access checks, preview and publication approval remain per batch. /storestop abandons the current batch and /storenext continues. A paused batch retains its slot.

The initial public feed snapshot is the baseline. Later additions or episode updates are prioritized by detection time using the content URL included by the updated capture script. Caption /storequeue new marks a priority entry manually for older exports or first-run releases. An active transfer finishes before the next priority decision. MongoDB retains waiting plans and the active batch through restarts.

Archive plans use descending year, then original audio (en, ko, ja, zh, es, fr, ml, ta, hi, others), then case-insensitive title with numeric sorting. Include the year at the end of the title or set a numeric year in the plan. Missing years sort last. The raw listing report lacks language when the site omits it. The full language order applies to prepared plans. This queue does not fetch the entire historic catalogue and does not automate ads.

## Automatic delivery of prepared batches

Disabled by default. In owner DM verify /storechannel, then use /storeauto on only for content you may redistribute. This pins the configured source bot IDs, receiving account ID and destination ID and enables hourly listing reports. It authorizes forwarding existing and future prepared catalogue plans to @moviesstorebotmg without individual publish codes. Use one worker. /storeauto off stops further automatic sends after any in-flight send. Listing reports have a separate /storemonitor off switch.

The worker checks on enqueue and every ten seconds for an active or waiting plan. It uses the most recent 500 messages per source. All expected rows must have unambiguous matches. The worker verifies sender, file identity, name, size and forwarding restrictions before delivery. The existing selection rules run again on actual byte sizes. Sent records are skipped. A pending delivery, changed account or ambiguous match requires owner review. /storestatus reports progress. Use /storepause and /storeresume for the active automatic transfer, or /storestop to abandon a blocked batch. /storeauto off does not stop an independently approved manual transfer.

This does not generate catalogue plans from website listings, initiate bot conversations, automate ad views or grant access to protected files. Complete the site's normal access steps and supply a catalogue using /storequeue or /storeplan. Explicit named episode rows can use auto delivery. Direct /storeseries ranges and existing manual previews retain manual publication. Do not enable if a queued plan is meant to remain private.

## Optional public website file scanner

Run bash tools/store-browser-setup.sh as root on loki after updating the checkout. It adds Playwright to the bot virtual environment, installs Chromium for cinebuddy and tests its sandbox locally. If Chromium reports missing host libraries, have the server administrator install the required distribution dependencies. Keep the browser sandbox enabled. Optional STORE_CHROMIUM points to a compatible system executable.

Enable /storefiles on in the owner's private chat. This enables hourly catalogue monitoring. Every 90 seconds one public title from the saved latest pages is checked, preferring newly detected titles. Successful pages are revisited after seven days and errors after six hours unless the episode marker changes. /storestatus shows progress. /storefiles off stops future scans. It does not stop existing deliveries or hourly reports. /storeauto off and /storemonitor off control those independently.

When an explicit original language is missing, the optional STORE_TMDB_TOKEN environment variable allows a TMDB title/year lookup. Only the title and year are sent to TMDB. An ambiguous result or unavailable language skips that title. The reader relies on recognizable headings, visible quality buttons and file rows with explicit audio codes and movie SUB labels. It does not parse season-only links or cover the entire archive. Cross-origin and non-listing resources are restricted. Site layout and browser compatibility need live validation before enabling delivery.

The scanner stages eligible plans directly in the existing queue. With /storeauto on, these plans can publish to the pinned channel without individual approval. Enable only for content authorized for redistribution. If files are missing, the owner gets one private reminder with the content URL and missing names. Complete normal access with the source provider. The worker detects receipt and resumes. It never simulates advertisement views, submits ad confirmations, or opens file download links.

## ProSearch (optional)

In owner DM use /storesearch movie ml 2026 Dridam or /storesearch drama ko 2025 Example. Supply type (movie, series, drama), original language, year and title. Each command sends one query from the user session to @ProSearchM11Bot. It requests candidate media via inline callbacks, checks returned filenames for exact title and year, then stages selected rows in the existing queue. Use /storestatus during a search. Limits are 20 pages, 100 unique file buttons and 15 minutes. On access prompts or timeout, inspect the user chat and retry manually. No automatic joins. Do not use the same source chat concurrently.

Original or Tamil audio requires an English subtitle marker. MULTI is accepted even without ESUB. Unknown multi tracks stay labeled multi in a separately spaced group capped at four per quality. No extra language or subtitle claims are added. Series require SxxExx. File metadata can be incomplete. No media inspection.

Use /storenext and /storescan for manual preview. For automatic forwarding of authorized selections include ProSearchM11Bot alongside existing STORE_SOURCES entries, restart and renew /storeauto on to pin its ID. This enables automatic publication of all eligible prepared plans. This command searches a single title. Scheduled searches are a separate opt-in below. Test against the real bot with automatic delivery off first.

## Daily movie search

Disabled by default. This runs in the same single-worker service, without a cron job. Daily discovery uses Wikidata without a TMDB token. No browser setup is needed for this mode. Restart the service. In owner DM verify /storechannel and test /storesearch with automatic delivery off first. Enable /storeauto on and then /storedaily on. The latter pins ProSearchM11Bot in the auto source list. If you renew /storeauto on, renew /storedaily on as well. Use only for titles authorized for publication.

On the first idle check each Indian calendar day the worker fetches monthly Wikidata date windows for the current year. It processes the initial search pass in this order — Malayalam, Tamil, Telugu, Kannada, Hindi, English, Korean, Japanese, then other languages with at least ten Wikimedia sitelinks as a visibility proxy. There is no title count cap. Once all discovered titles have had a first attempt, the next idle check loads the preceding year, down to 1900. Due retries can revisit earlier languages. Names are deduplicated by Wikidata ID. Coverage depends on available film classification, original language, release date and English labels. Known Japanese animated films are excluded. This is not an exhaustive or ratings-based list.

Search failures and missing files are reported privately. Empty selections are due again after seven days, successful selections after thirty. List fetch errors retry after an hour. Access prompts pause the worker until manual verification and /storedaily on. No channels are joined automatically.

The active search worker checks again after the configured gap. It waits for existing delivery jobs. Check /storestatus for the latest list date, count and search progress. A source access prompt disables daily searches and alerts the owner. Resolve it in Telegram before /storedaily on. /storedaily off stops new searches. /storeauto off also stops automatic delivery of staged jobs after any in-flight send. /storestop abandons a blocked active batch. Turning off daily searches does not remove already queued plans or revoke the source pin.

## Size checks against existing channel posts

The user session needs read access to the pinned destination and reference channels -1001639304104 and -1001334003213. Only the destination receives posts. The first delivery check reads accessible history and stores normalized titles, release years, episode identifiers, Telegram file identifiers, message IDs and byte sizes in MergeBot.store_inventory. No video content is downloaded. /storestatus shows scan progress. An interrupted scan resumes from its last 500-message checkpoint. Later scans read newer posts. The inventory records previously seen items, so deletions and edits may leave stale entries.

An identical Telegram file identifier is always skipped. For the same normalized movie title (and year when known) or episode, an absolute difference below 100,000,000 bytes blocks delivery across audio and quality variants, including within a batch. Exactly 100,000,000 bytes is allowed. Missing years can conflate remakes. Unrecognized filenames and missing captions can prevent matches. Read errors stop delivery and trigger a private owner alert. Resolve channel access before retrying. No automatic channel joins.

## Owner movie and series list

Send /storedaily off to stop discovery. In owner DM send /storelist ml 2026 as a reply to a UTF-8 .txt or as its caption (1 MB maximum), or as the first line of a message. Put one title on each subsequent line, for example Dridam (2026) and [series] Kasaragod Embassy (2026). The header supplies language and default year. Parentheses override the film year for older OTT arrivals. Replacing a list resets its cursor and pauses search. It leaves previously queued deliveries untouched. Check /storequeue. Enable /storeauto on if needed, then /storedaily on. Only the names in the new list go to ProSearch, in order, without years. File matching still checks the year. Episodes can omit the year when the exact title is immediately followed by SxxExx. Explicit no-results replies advance the list. /storestatus shows the position. Completion stops daily searches. /storelist catalogue followed by /storedaily on restores discovery.

The list worker waits one second between active attempts. Delivery wakes on enqueue. Network calls, history scans, access prompts and missing replies add time. A reported FloodWait defers store automation for the requested delay plus two seconds and increases spacing for 30 minutes. Multiple waits raise spacing to at most 30 seconds. This cannot guarantee no rate limits. The initial channel sync must finish before publication. MongoDB is checked for every selection, with incremental sync on demand after 30 seconds and immediate indexing of confirmed posts. External changes during this window may be missed. Private local video uploads via paced_send reuse saved artwork when the caller omits the thumbnail. No video frame is extracted. Existing messages and forwards are unchanged.

### Latest titles via ProSearch

Stop daily search with /storedaily off and let any active search finish. Select /storelist phono, then /storedaily on with delivery enabled. Keep /storefiles off for titles only. Existing deliveries stay queued. /storelist saved restores the prior TXT cursor and /storedaily on resumes it.

The first scan reads currently visible movie, series and Asian Latest cards, excluding anime. Subsequent scans prioritize new titles and episode changes hourly, retrying unavailable feeds after ten minutes. The rolling memory covers 30,000 listing revisions. This is not an archive crawl. Check /storestatus for pending and skipped counts. The query uses the name only. Release year and media type are checked on results. A matching saved TXT entry or unique local film catalogue language keeps normal audio rules. Otherwise all languages are eligible in a shared pool (zz), with existing Tamil, multi, quality, subtitle and duplicate rules. No-result titles advance without automatic retries until a new revision.
