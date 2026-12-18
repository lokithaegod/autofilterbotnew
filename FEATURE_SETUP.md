# Feature additions for AutoFilterMG

This branch preserves existing file indexing, /index, /settings and search. No new secrets are required.

## Welcome text (admin only)
- `/setwelcome Welcome to my file library!` — sets plain-text welcome body (up to 3000 characters). You can include `{mention}` as a template placeholder.
- `/resetwelcome` — restore the default welcome.
- `/setwelcomebutton Help | https://t.me/YourSupportChannel` — append a URL button to the welcome message. First addition retains existing default buttons.
- `/resetwelcomebuttons` — restore default buttons.

## Existing admin features
- `/settings` → **File AutoDelete**: configure deletion of sent files in minutes.
- `/settings` → **Auto Delete**: deletion of search results in minutes.
- Existing admin commands include `/index`, `/logs`, `/broadcast`, `/delete`, `/deleteall`.

## New quality/language filtering
- Perform a normal file search in a group.
- Tap **🎬 Quality / Language**.
- Choose **All / 480p / 720p / 1080p / 4K** and **All / Malayalam / Tamil / Hindi / English**.
- Filtered results are paginated and can be restored using **Original results**.

Only filenames already included in the initial search results are inspected (up to the configured result limit); old database records are not modified. A filename such as `Movie.1080p.Malayalam.mkv` will be detected. Unknown or unlabeled versions will not be assigned a language. This does not inspect internal media tracks, translate, or change the video itself. If the database has no indexed matching files, the filter shows no matches.

## Deployment
GitHub branch: `feature/search-filters-welcome-controls`. Test builds with `go test ./...` and `go build ./...`. Review and merge the pull request only after tests pass. The Render service has auto deploy disabled, so merging does not automatically update your currently running bot. In Render, manually deploy after reviewing, then test /start, /settings, indexing and search.

## Security
Use Render environment variables for secrets. Your MongoDB Atlas access list currently includes a temporary broad network rule from previous debugging: replace it with restricted ingress when possible and rotate the database password.

## Caption-aware search and availability alerts

- Type `Hunger Games 2023 Tamil` or use `/find Hunger Games year:2023 lang:tam`. Browse includes six audio languages and a separate subtitle-file category. The result filters distinguish audio from subtitle documents.
- In a private admin chat, run `/captionaudit` or `/captionaudit Hunger Games 2023`. It summarizes stored captions and audio labels and shows examples to review with `/refreshmalayalamsub`. Legacy documents whose media type cannot be identified are counted separately.
- In a private chat, tap **Notify me when available** on eligible empty results or use `/notify Hunger Games 2023 Tamil`. Year and audio are optional. Use `/alerts` to list requests and `/unnotify` with the same query to cancel.
- Alerts check the indexed catalog periodically while the bot runs and send one private message per request. Delivery follows the 7 AM to 1 AM IST window. Telegram delivery timeouts may leave an alert marked as unconfirmed. Cancel and recreate that alert if you want another attempt.

## Channel auto-forwarding

Use these commands from a bot-admin account in the bot's private chat. Add the
bot to the source channel and grant it permission to post in the destination.
Public channel usernames and private channel `-100…` IDs are supported.

- `/autoforward add @source @destination` starts copying new channel posts.
- `/autoforward list` lists saved routes and their most recently copied post IDs.
- `/autoforward pause @source @destination` pauses a route. Use `resume` to
  copy future posts again or `remove` to delete the rule.
- `/autoforward set @source @destination types video,document` allows those types.
  Other types include text, animation, photo, audio, voice, video_note, sticker,
  poll and other.
- `/autoforward set @source @destination extensions mkv,mp4` allows those
  filename extensions. `skipwords` skips matches in the text, caption or filename.
- Set `minbytes` and `maxbytes` to filter on the media size.
- Set `caption` to replace the caption on live media copies.
- Set `button` to a value like `Open bot | https://t.me/YourBot` to add a URL button.
- Use `-` as the value to clear an option.

For an existing range, use `/forwardfiles @destination <first-link> <last-link>`.
Use `/forwardstatus` for confirmed progress and `/forwardstop` to stop the copy.
The stop message gives the next source post ID for a manual restart. Run the
history copy first if you want old posts before enabling a live route.

### Forward using your Telegram account

Set `APP_ID`, `APP_HASH`, and `FORWARD_ACCOUNT_SESSION` in your bot host's
secret environment. The last value is a gogram string session for your
Telegram user account. Only the bot admin with that same Telegram user ID
can run the command. Keep the session out of chat and source control.

In the bot's private chat, use
`/forwardaccount @destination <first-post-link> [last-post-link]`.
Use `/forwardaccount @destination all <last-post-link>` to scan from post ID 1 through the linked post. The account must be able to open the
source and post to the destination. It does not need to add the bot to the
source. This runs a one-time native Telegram forward and honors Telegram's
forwarding restrictions.

Account history jobs inspect the destination before sending. They skip known
source post IDs, the same Telegram document or photo ID, and identical text.
Reuploads with different Telegram media IDs can still be distinct. Use
`/forwardstatus` and `/forwardstop` for the current job. If interrupted or
rate-limited, rerun the same command to rescan the destination and skip
already forwarded posts. Telegram can decline forwarding protected content.

Account forwarding waits 10 seconds between confirmed forwards by default.
Append `delay=20` to an account-forward command to use 20 seconds for that run.
Telegram's full FloodWait is separate from this delay and is saved in MongoDB
so stopping or restarting does not clear it. `/forwardstatus` shows the remaining
wait while a job is active, and `/forwardstop` cancels the timer immediately.
If the process restarts or you stop the job, run the same command to resume
from its MongoDB checkpoint. Telegram retries for a post reuse its request ID.
