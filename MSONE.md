# Msone imports

Use the CineBuddy owner's private chat. The existing Telegram user session needs access to @msone_app and posting rights in @trymoviesgsllery (CB Files). Open the source bot once if it needs Start. Only import files you have permission to share.

- `/msone 491` asks @msone_app for /new and runs from 491 through the highest recognizable release in that fresh reply. It forwards eligible videos to CB Files. Use /msone 491 491 for a single release. It tries to upload the verified Malayalam SRT there too.
- `/msone 491 500` runs an inclusive range, without the old 20-release cap. Avoid other searches in the source chat during collection.
- `/msone 491 491 manual` sends the SRT privately for manual posting. Videos still go to CB Files.
- `/msone stop` finishes the current release and stops the range.

Movies must be at least 50,000,000 bytes. Exclude 480p. For verified seasons, choose one video per identified episode across all pages, preferring 720p and otherwise 1080p. The earliest source post wins ties. Episodes have no minimum size, but require a positive file size. Both modes retain the inclusive 2,000,000,000 byte maximum. Protected media are excluded. The collector requires the requested release label and one Msone language or genre page in the fresh reply. It waits for a quiet sample within a 60-second polling schedule per page. Late files may require repeating the command.

For the browser fallback the public page must confirm the release number and offer one recognizable same-site download. One UTF-8, UTF-16 or UTF-32 Malayalam SRT, direct or inside a ZIP, is accepted. Otherwise follow the private page link and upload manually. Timing and edition are not verified. This command does not start a mux or change existing channel automation.

MongoDB tracks this importer's sends by destination and Telegram file identity, or by release and SRT digest. It does not scan older manual posts. A send with unknown outcome stays pending to prevent accidental duplicates. Compare CB Files with the source before resolving a pending record in msone_imports. Use /msone status and /msone resume after a restart or interruption. Starting another range replaces the last checkpoint. The end is fixed at launch. If /new is unreadable, supply both numbers. Missing or mismatched releases go to review and the range continues. When a later page is missing the importer retains earlier verified files and reports the incomplete release. A Telegram FloodWait during release processing delays the same release before retrying.

Use `/msone srt 491` or `/msone srt 491 493` to request subtitles only. This queries the source again without forwarding videos or replacing the normal checkpoint. It cannot detect manually posted SRTs. Use /msone resume for the normal range.

For a release with a translation button, CineBuddy uses the existing Playwright Chromium setup (tools/store-browser-setup.sh). It checks the displayed release number before clicking. Downloads are temporary. Only the validated SRT bytes go to Telegram. Season ZIP files are handled per episode as described below.

When the add-on cannot deliver a verified SRT, Chromium opens the release page directly. Only a verified direct file link uses the separate HTTP reader. A non-success response now identifies the stage and HTTP status.

## Movie add-on

Both normal imports and subtitle retries first try the Msone add-on with curl on PATH. A fresh verified reply may supply an IMDb title link. Verified release and page pairs for 491 through 493 have IMDb mappings. Otherwise the final page slug must contain the title and year and the movie lookup must yield one matching IMDb ID. If Msone has no dated match, the public movie title alone is also queried on Cinemeta. Undated Msone candidates must agree with that lookup. Season pages can use a verified source ZIP, add-on ZIP or the existing browser path. Catalogue coverage is not guaranteed.

The importer requests a fresh signed URL for a single Malayalam entry, checks the host and movie ID and accepts no redirects from curl. The same 3 MB limit and Malayalam cue validation apply to both routes. If neither route succeeds the private message includes both failure stages. Test with /msone srt 491 before resuming a large range.

Wide-character SRT files are converted to UTF-8 before delivery. Existing UTF-8 bytes are preserved for deduplication. Gzip responses are limited after decompression. Repeated links to the same verified download ID count once. Distinct files still require review. Failures identify invalid JSON, invalid SRT encoding, or missing and multiple Malayalam tracks separately.

## Private review lists
Multi-release runs, including SRT retries, group failed subtitle downloads and releases without eligible videos in tens. Successful releases do not count towards ten. The owner receives one private message per group with release numbers, reasons and page links (a text attachment for long reports). Remaining entries are sent at completion, a requested stop or an ordinary exception. The pending list is in memory, so stop before restarting. Recognized join or verification prompts, loss of authorization and storage failures still pause the range. Page links are included when available. Single-release results remain immediate.

The video collector accepts Msone genre and language pages. It follows only consecutive Next page commands for the same verified release. Season links are not pagination. Size and protected-content checks apply on every page. For series, SRT-only retries follow consecutive pages until a ZIP appears, without forwarding videos. Season subtitles are attempted even when no video meets the size limits. Use `/msone retry 733` to recheck one complete release without replacing the saved range. This uses automatic delivery to CB Files with the existing send ledger. 

## Release year
All Msone imports, including resume and subtitle-only runs, skip releases from 1990 or earlier, missing years and conflicting years. The release page slug and title years take priority, with a unique video filename year as fallback. Dated video files that conflict with the verified release year are excluded. Skipped releases advance the checkpoint in normal runs and are counted separately from errors. Existing posts are untouched.

## Series ZIPs
A verified season can use one unprotected ZIP in the source reply. Otherwise the importer checks the series add-on for a season ZIP or individually identified Malayalam episode files. A direct SRT must identify the season and episode through its label, ID or query parameters. When no verified files are found the importer tries the release page. For later seasons the premiere year can differ from the season year. An exact release number and URL mapping or matching episode metadata can resolve the series. Missing episode numbers are reported against the mapped season or observed source episodes. Coverage depends on the source.

Use `/msone series` for recorded SRT counts for releases 733, 788, 789 and 802. These counts are per content digest and do not verify live channel contents. Use `/msone retry 789` or `/msone retry 802` separately to check videos and subtitles without changing the range checkpoint.

The owner can also reply to their own matching season ZIP with `/msone zip 509` in private. This verifies the source release and year, then posts the supplied subtitles to CB Files without forwarding videos or changing the range checkpoint. The owner selects the correct archive. Use `/msone srt 509` for automatic retrieval.

Only validated Malayalam SRTs are sent, in episode order where identifiable. Unnumbered entries retain a sanitized filename. Other seasons, invalid subtitles and duplicate contents are skipped. Delivery records are per release and content, including on retry. ZIPs stay in memory (12 MB archive, 150 SRTs, 32 MB expanded total, 3 MB per entry). No recursive extraction.

Movie subtitle downloads start while videos are being forwarded. Telegram sends remain
sequential, with subtitles last. A source ZIP is read after forwarding. The owner can
use /speed to see recent in-memory stage averages since restart. Msone samples cover
normal imports with eligible video, including subtitle fallback results, excluding SRT-only retries.

Mux controls are personal even for the owner. /cancel and /cancelall stop your manual
and batch muxes, discard your range review and pause your channel jobs. /channelmux
cancel interrupts only your channel jobs. /channelmux off or /queue pause lets the
current job finish. Personal pauses survive restarts and new approvals. Resume your
jobs with /channelmux on or /queue resume. Verify interrupted sends before retrying.
Msone uses its own /msone stop and /msone resume commands.


## Repairing a previous channel range

Send `/msone repair 728 760 777 782 788 803 805` in the owner's private chat. This requests only the named releases, up to ten at a time, without forwarding videos or moving the range checkpoint. The importer checks source ZIPs and direct Malayalam SRTs before using the existing add-on and browser paths. To supply a matching attachment yourself, reply to it with `/msone file 788`. A series SRT must identify its episode.

Select the original CB Files range again. For a missing exact title and year or season and episode, the review can include a single confirmed SRT previously indexed by this importer in the same channel. It rechecks the live post and its content digest. Multiple records, missing posts, different cuts and changed bytes are left for review. Up to 32 MB of supplemental subtitle content is checked per review. Previously sent subtitles are indexed again on a successful subtitle retry. Existing approved jobs are unchanged. Check the review and approve before muxing.

### Pairing review in /channelmux and /batchsubs

Open Fix unmatched files or View matched files. Search video and Search subtitle
take a reply to the latest prompt in your private chat. Enter part of a filename,
a title, year or episode such as S01E05. Search applies within the current filter.
Show all clears it and restores normal file order. Jump to page uses the current
result list. Back to videos restores the previous video search and page.

Stars highlight up to five suggestions, including saved title aliases. Confirm pair
still selects a single subtitle manually. The owner can use Confirm & remember
when an eligible title alias is available. Pair entire season previews unique
matches with explicit season and episode numbers, leaving existing pairs alone.
Review the results in View matched files before approving the batch.

### Search CB Files beyond a batch

Opening a review starts a background scan of CB Files with the configured
history reader. The first scan can take time. While indexing, use Search
channel again for newer results. MongoDB stores subtitle metadata in
`cb_subtitle_catalog` and the scan cursor in `cb_subtitle_index`. A missing
history reader limits results to local and previously indexed subtitles.

- Search subtitle keeps the current filter. Search channel clears it and
  refreshes the combined batch and channel list. Try Milk, Sut, or 2008 Milk
  for Sut.AKA.Milk.2008. Exact words rank ahead of approximate spelling.
- Best matches shows up to five suggestions. Find all missing lists unmatched
  videos with suggestions. Neither button approves a pair. Check alternate
  movie names, years, and timing, especially across WEB-DL and DVDRip.
- Add SRT / link accepts a reply with a CB Files post URL or a subtitle file.
  With a single pending attachment prompt you can also forward an SRT within
  two minutes. Check the file and confirm manually. Keep the source message
  available until processing finishes. Changed or deleted posts may appear
  in the index, but files are checked again before use.

### Channel mux recovery

Check the range shown by /channelmux before using /channelmux retryall.
Only the owner can retry their own failed jobs in the last selected range.
This preserves pause settings and excludes unconfirmed uploads, oversized
files, other accounts and completed jobs. Use /channelmux retry POST_ID
for individual failures. Do not retry an uncertain upload before checking delivery.

Duration discrepancies and DTS repairs require matching video packet counts,
presentation timestamps and retained stream hashes in addition to the usual
checks. These cases take extra time. Subtitle tracks ending after the video are
logged without clipping the original translation. Ambiguous or damaged media
can still fail verification.
