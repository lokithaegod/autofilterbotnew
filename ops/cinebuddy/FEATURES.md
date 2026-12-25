# CineBuddy testing guide

Use a private chat with the bot. New MongoDB collections in MergeBot are cine_preferences, cine_batches and cine_daily. No new configuration variables are required. The running service must load this version before these commands become available.

## Subtitle workflow

- `/subtitle check` compares filenames, releases and timeline bounds. Green only means the metadata fits. Pick an SRT and use **Measure English timing** to estimate offsets against a labelled English reference. Timing agreement alone cannot verify dialogue.
- `/subtitle sync` accepts video plus Malayalam SRT, or English SRT followed by Malayalam SRT. Verify the proposed English track. Review the repair report and save a repaired Malayalam working copy if needed. Advanced and AI can detect multiple offset sections. AI uses the local E5 model when available. The displayed percentage measures unflagged cues. It is not a probability of correctness.
- Repair supports UTF-8 and BOM-marked UTF-16. It handles numbering, separators, negative starts crossing zero, decimal precision, out-of-order entries, timed blanks and exact duplicates. Small overlaps up to 250 ms are trimmed if at least 300 ms remain. Longer overlaps stay flagged. Invalid ranges require manual correction. Original Telegram files remain intact.
- Combined previews use up to three separate 10-second scenes with dialogue. Burn-in applies only to the preview and needs FFmpeg libass plus Malayalam fonts. Choose a scene with `/subtitle at 00:12:34`. Compare original timing, navigate earlier or later, and cycle through detected timing changes. Full downloads require approval in the private checker. Audio and video are stream-copied for the final subtitle mux.

## Batch and channel modes

Set your preference before approval. Channel jobs keep the choice made at approval. Private recovery requires approval again and uses your current preference.

| Command | Effect |
|---|---|
| `/syncmode original` | Default. Keep the submitted subtitle unchanged. |
| `/syncmode manual` | Review every proposed correction. |
| `/syncmode auto` | Report and use confident corrections, ask on uncertainty. |
| `/syncmode review` | Skip routine success messages, ask on uncertainty. |

Automatic approval requires a single labelled English text track, Malayalam script, at least 30 cues, no repairs, at least 95% E5 anchor coverage of the larger track and at most 3% flagged Malayalam cues. Video timing and cue durations must also pass checks. A missing track, image-only track or fallback model requires a decision. Use the buttons to adjust timing, preview, download, approve, use the original or hold. The queue waits up to ten minutes per decision. A held job does not upload.

## Queue and library checks

- `/batchsubs` collects private files. Run `/season` to inspect episode gaps through the highest episode present, multiple copies, missing counterparts and quality differences. Review selected pairs before approval.
- `/queue restore` restores waiting private jobs from an approved batch. Changed or missing files are excluded. Confirmed and unconfirmed uploads are excluded. Check delivery manually before resubmitting an unconfirmed upload. Collection drafts are in memory.
- `/queue` shows up to 20 channel jobs. Approved users can pause after the current job or resume with `/queue pause` and `/queue resume`. Use `/queue skip` before upload. Waiting jobs accept `/queue first ID` and `/queue remove ID`. ID is the source video post number. Re-review removed, skipped or changed files before processing. Legacy jobs lacking file identity need fresh review.
- `/queue original ID` explicitly releases a held job using its original subtitle. Approved members can modify their own jobs. Only the owner can retry a failed job using `/queue retry ID`. Never retry an interrupted upload until you check the destination. Global cancellation remains owner-only.
- Reply to a video with `/versions` or use `/queue versions ID`. The destination index lists matching titles and size differences. Likely duplicates are rechecked against Telegram. Skip when normalized titles match, years or episode identifiers are compatible and the absolute difference is at most 10,000,000 bytes. Resolution alone does not override this rule.

## Operations and release checks

Owner commands are `/health` and `/report`. The monitor checks every five minutes. It sends yesterday's totals after midnight India time and throttles repeated alerts. Counts cover batch and channel activity. Failures count attempts. Cleared GB estimates successful job directory cleanup. Backup status reflects the systemd unit's last recorded run. Validate backup restoration separately.

Run `python -B -m unittest discover -s tests` in the application environment. Before live release verify Telegram callbacks with a private test pair, confirm the E5 model, inspect Malayalam glyphs and timing around each change, then check the resulting MKV with a player. Use a controlled destination for channel testing. Do not start a second instance against the production Telegram session.
