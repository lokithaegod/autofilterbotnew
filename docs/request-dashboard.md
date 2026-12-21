# CineBuddy request dashboard

Open /requests in a private chat with the bot as a configured admin. The Requests button under /admin opens the same screen. A new installation starts empty. Existing general search logs cannot establish which searches failed.

## Reading the report

- Select Today, Yesterday, 7 days or 30 days. All windows use calendar days in India, including today except for Yesterday.
- The summary covers the period across all statuses. The list opens on Pending. Most requested includes all statuses and sorts by distinct users, then last activity. Recent sorts by last activity. Status filters show the current state of titles requested in the selected period.
- A user counts once per title for the entire selected window, and once in the overall user total even if they requested several titles. Missed searches exclude repeat attempts within one minute per user and title on the same day.
- Tap a title for its 30-day details. Statistics compares shorter periods. Check availability searches the ordinary and premium indexes. A match closes a pending request. Mark fulfilled, Ignore and Reopen are manual controls. Ignore suppresses new counts. A fresh miss more than 24 hours after fulfilment reopens a title.
- Export CSV includes every page of the current filter and period. It contains title-level totals without user IDs.

## How requests are collected

The bot records eligible direct and group searches when ordinary and premium searches both return no results. A failed lookup does not count. A /find miss is rechecked without size and quality restrictions. Spam checks are heuristic. Case, spacing and configured title aliases are normalized. Different years and audio filters remain separate. Unknown spellings can still appear separately.

The bot checks up to three due titles every 15 seconds. The first check is due in five minutes and subsequent checks in 30 minutes. Busy queues can take longer. Admins can check a title immediately. A background task inside the bot checks 30-day demand and sends private admin alerts at 50, 100, 250 and 500 unique users. When several thresholds are crossed in one batch it sends the highest. Each milestone is claimed before sending to avoid duplicate messages across restarts. Failed deliveries are logged and not automatically retried.

## Storage and testing

RequestDays holds daily counters with pseudonymous requester keys and a 31-day expiry. RequestTitles holds status and alert milestones with a 32-day inactivity expiry. Existing file, user, configuration and notification collections are unchanged. MongoDB TTL cleanup is asynchronous.

Run `go test ./...` for the normal test suite. For integration tests start an isolated local MongoDB on port 27189 and run `REQUEST_TEST_MONGO=1 go test ./internal/database/mongo ./internal/core -run TestRequest -count=1`. Use a disposable database instance. These tests use simulated Telegram responses and synthetic files.
