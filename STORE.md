# CineBuddy ProSearch delivery

Only @ProSearchM11Bot supplies store files. /msone remains independent and uses @msone_app.
IMDb TXT and Wikidata provide titles only. Reply to each IMDb TXT in order with /storelist all 2026 (replace the year as needed). Wait for one part to finish before importing the next.

Verify /storechannel before delivery. Use /storeids ProSearchM11Bot to view recent messages or /storeseries en en ProSearchM11Bot 101 115 Example Show to plan a season range. Check /storescan before publishing.

The website workers and JSON imports are disabled. On startup, the service stops website discovery and holds plans with site URLs or without a ProSearch source outside the delivery queue. Existing delivery records and saved TXT positions are preserved. /storelist saved selects the saved TXT. Legacy STORE_SOURCES settings are ignored.

## Search

In owner DM use /storesearch movie ml 2026 Dridam or /storesearch drama ko 2025 Example. Supply type (movie, series, drama), original language, year and title. Each command sends one query from the user session to @ProSearchM11Bot. It requests candidate media via inline callbacks, checks returned filenames for exact title and year, then stages selected rows in the existing queue. Use /storestatus during a search. Limits are 20 pages, 100 unique file buttons and 15 minutes. On access prompts or timeout, inspect the user chat and retry manually. No automatic joins. Do not use the same source chat concurrently.

Original or Tamil audio requires an English subtitle marker. MULTI is accepted even without ESUB. Unknown multi tracks stay labeled multi in a separately spaced group capped at four per quality. No extra language or subtitle claims are added. Series require SxxExx. File metadata can be incomplete. No media inspection.

Use /storenext and /storescan for manual preview. For automatic forwarding of authorized selections use /storeauto on to pin its ID. This enables automatic publication of all eligible prepared plans. This command searches a single title. Scheduled searches are a separate opt-in below. Test against the real bot with automatic delivery off first.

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
