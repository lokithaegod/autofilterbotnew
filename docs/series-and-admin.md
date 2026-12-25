# Series, membership and admin controls

## Private search

Search for a show, then choose a season. A single recognized show with multiple seasons opens the season list first. Other episode results have a Seasons button. Counts use distinct season and episode numbers across regular and premium releases. The original file pages and filters remain accessible. An info button beside each premium release shows its label, quality and detected audio. Unknown tags are shown as unknown. Delivery still uses the existing supporter check.

Use **Follow series** or `/follow The Mentalist` in private chat. The current episode list becomes the baseline. A new quality of an already seen episode does not create another alert. Matching uses the indexed show name and recognized S01E01 or 1x01 codes. Searches scan up to 500 results per section, so very large catalogs or inconsistent filenames can lead to missed episodes. Alerts are opt-in and contain no file links.

Use `/myprofile` or `/mylist` for membership, expiry in IST, one-time alert count, followed shows and controls. Up to 20 series are supported per profile. Mute keeps the subscription and Resume includes unseen episodes. Unfollow removes it. The existing `/notify` and `/alerts` remain separate.

## Private admin commands

| Command | Purpose |
|---|---|
| `/missingepisodes The Mentalist S01` | Check gaps from episode 1 through the highest indexed number. |
| `/missingepisodes The Mentalist S01 \| 23` | Supply a known total to include trailing gaps and show coverage. |
| `/testalias Aot` | Compare indexed counts for the saved target and literal name without changing either. |
| `/aliassuggestions` | Review candidate abbreviations and spelling matches for pending searches. Approve verifies current availability. Edit prepares a command to modify and send. Reject suppresses that pair. |
| `/analytics` | Choose today, seven or thirty IST days. User-days count one active account per day. Language demand counts explicit audio filters. |
| `/forwardstatus` | View the active history transfer, wait deadline, confirmed copies, skipped and failed IDs, and estimated time remaining. |
| `/forwardpause`, `/forwardresume`, `/forwardstop` | Control the active transfer. Pausing takes effect between requests. The current Telegram operation can still finish. |

Transfer controls apply to history batches, not ongoing auto-forward routes. A pause does not cancel a Telegram wait. After restart, rerun the same account command to resume its saved checkpoint. Bot-only copies retain their existing manual restart behavior. Estimates use recent run progress and can change with duplicates and rate limits.

## Operations

The bot checks up to ten due subscriptions per minute during its existing alert hours, with another check due after ten minutes. Actual timing depends on load and uptime. The bot records newly seen episode numbers before sending and retries reported delivery failures. If the process stops between those steps a notification can be missed.

New MongoDB collections are SeriesFollows, DailyBotMetrics and RejectedAliasSuggestions. Daily metrics expire after 35 days. Activity uses a bounded in-memory queue and may be undercounted during overload or restart. User-day markers are stored separately from aggregate titles and filenames. Growth compares active supporters with the first available daily snapshot in the chosen period. Alias reviews use recent requests and the existing bounded suggestion catalog. Review buttons expire after 15 minutes or a restart.

Run `go test ./...` for the normal suite. To include the opt-in database test, start a disposable MongoDB 7 server on loopback port 27891 and run `CB_TEST_LOCAL_MONGO=1 go test ./internal/database/mongo -run TestLocalSeriesTools -count=1`. It creates and drops only a randomly named test database.
