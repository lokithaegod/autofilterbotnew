# autofilterbot
[![telegram badge](https://img.shields.io/badge/Telegram-Channel-30302f?style=flat&logo=telegram)](https://telegram.dog/FractalProjects)
[![Go Report Card](https://goreportcard.com/badge/github.com/Jisin0/autofilterbot)](https://goreportcard.com/report/github.com/Jisin0/autofilterbot)
[![Go Tests](https://github.com/Jisin0/autofilterbot/workflows/Tests/badge.svg)](https://github.com/Jisin0/autofilterbot/actions?query=workflow%3ABuild+event%3Apush+branch%3Amain)
[![License: GPL v3](https://img.shields.io/badge/License-GPLv3-blue.svg)](https://www.gnu.org/licenses/gpl-3.0)

**AutoFilterMG** is a Go Telegram bot for indexing channel media, searching a MongoDB catalog, and delivering indexed files in private chats.

## Features

### Search and discovery

- Search by title in private chats or groups. The bot supports title aliases, year matching, season and episode queries, and suggestions.
- Use advanced search, browse by language or media type, view movie cards, see recent additions, or pick a title with **Surprise Me**.
- Browse regular files with audio labels and use **Filters** to narrow results by audio language. **Tamil Dubbed Files** groups detected Tamil dubs for movie results. Search previews **Premium Malayalam Muxed Files** from the private mux channel first. Active premium members can download them through the bot.
- Filter results by quality, audio language, and subtitle files, or return to the original results. Language and subtitle labels come from available metadata.
- Request a private availability alert for an eligible missing title. Check or cancel your alerts from the bot.
- Create and manage group or global keyword filters for custom replies.

### Delivery and access

- Open individual file links or bundle multiple files into a batch link. Search results and delivered messages have configurable auto-delete timers.
- Require membership in one or more Telegram channels before delivery. **Try Again** rechecks membership, and the bot offers diagnostics for configured channels.
- Customize the welcome text, link buttons, and welcome photos. Send admin broadcasts and manage user bans.
- The optional AdsGram integration is disabled by default. Configuration and reward endpoint status are documented in [AdsGram integration](docs/adsgram-integration.md).

### Indexing and catalog maintenance

- Automatically index new files from configured storage channels and import historical posts. Admins can update the index and use multiple MongoDB databases for file storage.
- Review caption and audio labels, refresh stored captions from source posts, and report duplicate files. Edited source captions in configured storage channels can refresh indexed caption metadata.
- Find indexed records by title or original Telegram post link. Hide, restore, or delete selected records.
- Copy a channel post range to another chat without a **Forwarded from** header. Copyable text posts are included.
- Use a deletion queue channel to match a forwarded source post or a post link to an indexed entry. The bot removes the indexed record after Telegram confirms source deletion. Telegram may reject source deletion, in which case the indexed entry is kept.
- Rewrite matching legacy recommendation captions in **Movies Recommendations** oldest first. The command preserves available title and metadata, uses the current download instructions, and carries over **Tamil Dubb: ✅** when the source confirms availability. The status reply shows progress and links to the first and last updates.

### Administration and health

- Manage bot and group settings, open the admin dashboard, view statistics and logs, and check readiness from Telegram or HTTP.
- Check deployment health with `GET /healthz`. The endpoint returns HTTP 200 when the bot process and its database are healthy.

## Commands

Commands depend on the chat and the account's permissions. Run private admin tools in a direct chat with the bot.

| Task | Commands |
| --- | --- |
| Start and help | `/start`, `/about`, `/help`, `/privacy`, `/howtodownload` |
| Search and browse | `/find`, `/browse`, `/movie`, `/thisweek` |
| Availability alerts | `/notify`, `/alerts`, `/unnotify` |
| Optional support | `/donate` |
| Membership diagnostics | `/checkfsub`, admin `/checkfsubdirect` |
| Settings and status | `/settings` (`/configs`, `/configpanel`), `/admin`, `/dashboard`, `/alive`, `/health`, `/stats`, `/logs` |
| File links and delivery | `/batch`, `/genlink`, `/broadcast` |
| Index and copy posts | `/index`, `/updateindex`, `/forwardfiles` |
| Manage the catalog | `/managefiles`, `/deletefile`, `/delete`, `/deleteall` (`/delall`), `/duplicates` |
| Caption tools | `/captionaudit`, `/refreshmalayalamsub`, `/updatecaptions` |
| Title aliases | `/addalias`, `/delalias`, `/aliases` |
| Group keyword filters | `/addfilter`, `/delfilter`, `/filters` |
| Global keyword filters | `/addglobalfilter`, `/delglobalfilter`, `/globalfilters` |
| Welcome customization | `/setwelcome`, `/resetwelcome`, `/setwelcomebutton`, `/resetwelcomebuttons`, `/addwelcomephoto`, `/listwelcomephotos`, `/removewelcomephoto` |
| User moderation | `/banuser`, `/unbanuser` |

### Common workflows

- **Premium renewals** use the existing `/donate` payment and receipt flow. After verifying the payment, an admin selects ₹30 for 3 months, ₹50 for 6 months, ₹100 for 1 year, or 30 days for a smaller donation. New terms start on approval or at the current expiry, whichever comes later. Calendar terms use IST and clamp to the last day of shorter months. Codes retain 30 days.
- **Expiry reminders** run inside the bot at 9 AM and 6 PM IST on the three calendar days before expiry. A restart can catch up before noon or 9 PM respectively. A window missed entirely while the service is offline is skipped. Renewing moves reminders to the new expiry.

- **Review a requested title** in a private admin chat. Open `/requests` and tap **Alias** beside a title. Suggestions come from saved aliases and the cached filename sample. **Google** opens a search for the title and year when tapped. Pick a suggestion or use **Add / Edit** and reply with the indexed title or `alternate name | indexed title`. Review the file count with the request filters. Only **Approve** saves the global mapping. A zero-match warning lets you save for a future upload. Review buttons expire after 15 minutes or on restart. Use **Check availability** on the request to check fulfillment separately.

- **Search by title, year, and audio** with `/find Hunger Games year:2023 lang:tam`.
- **Manage an exact indexed file** with `/deletefile <original-post-link>`. The command opens the indexed record and asks for confirmation before deleting it.
- **Copy a range** with `/forwardfiles <destination> <first-post-link> <last-post-link>`. Use `/forwardfiles <destination> all <latest-post-link>` to copy from the start of the source channel through the linked post.
- **Update recommendation captions** with `/updatecaptions <last-post-id> [first-post-id]`. The first ID defaults to 1. The bot needs **Edit Messages** in the target channel. If a run stops, include the first pending ID when resuming.
- **Refresh an older storage caption** by forwarding the original captioned video to the bot and replying with `/refreshmalayalamsub`, or by supplying one or two original post links from a configured storage channel.

## Variables

Use environment variables or a local `.env` file. See [`.env.sample`](.env.sample).

### Required

| Variable | Purpose |
| --- | --- |
| `BOT_TOKEN` | Telegram bot token from [BotFather](https://t.me/botfather). |
| `ADMINS` | Telegram user IDs for bot admins, separated by whitespace. |
| `MONGODB_URI` | Primary MongoDB connection URI for configuration, user data, and file records. |
| `FILE_CHANNELS` | Telegram storage channel IDs, in `-100…` format and separated by whitespace. |

### Optional

| Variable | Purpose |
| --- | --- |
| `MONGODB_URI1`, `MONGODB_URI2`, … | Additional MongoDB connections for file storage. |
| `AUTH_CHANNEL` | Comma-separated IDs for required channel memberships. Give the bot administrator access and invite-link permission in each required channel. |
| `AUTH_CHANNEL_DIRECT` | One required channel ID to check via the direct Telegram connection. |
| `AUTH_CHANNEL_DIAGNOSTIC` | Channel IDs to include in membership diagnostics without making them required. |
| `DELETE_QUEUE_CHANNEL` | Channel ID for source-post deletion requests. Give the bot permission to delete messages in the source channel. Only trusted operators should be able to post in the queue. |
| `DELETE_QUEUE_AUTO_FROM` | Unix timestamp that enables automatic deletion for eligible media forwarded into the queue at or after that time. Requests made with source links use confirmation. |
| `APP_ID`, `APP_HASH` | Telegram MTProto credentials from [my.telegram.org](https://my.telegram.org). |
| `LOG_LEVEL` | Logging verbosity, such as `debug`, `info`, `warn`, or `error`. |
| `PORT` | HTTP listener port, commonly supplied by the hosting platform. |
| `ADSGRAM_*` | Optional advertising settings. See [AdsGram integration](docs/adsgram-integration.md). |

## Deploy
Build locally with `go build .` and run tests with `go test ./...`. The repository includes a [Render Blueprint](render.yaml) and the platform configurations below.

<details><summary>Deploy To Heroku</summary>
<p>
<br>
<a href="https://heroku.com/deploy?template=https://github.com/Jisin0/autofilterbot/tree/main">
  <img src="https://www.herokucdn.com/deploy/button.svg" alt="Deploy">
</a>
</p>
</details>

<details><summary>Deploy To Scalingo</summary>
<p>
<br>
<a href="https://dashboard.scalingo.com/create/app?source=https://github.com/Jisin0/autofilterbot#main">
   <img src="https://cdn.scalingo.com/deploy/button.svg" alt="Deploy on Scalingo" data-canonical-src="https://cdn.scalingo.com/deploy/button.svg" style="max-width:100%;">
</a>
</p>
</details>


<details><summary>Deploy To Render</summary>
<p>
<br>
<a href="https://dashboard.render.com/select-repo?type=web">
  <img src="https://render.com/images/deploy-to-render-button.svg" alt="deploy-to-render">
</a>
</p>
<p>
Make sure to have the following options set :

<b>Environment</b>
<pre>Go</pre>

<b>Build Command</b>
<pre>go build .</pre>

<b>Start Command</b>
<pre>./autofilterbot</pre>

<b>Advanced >> Health Check Path</b>
<pre>/healthz</pre>
</p>
</details>


<details><summary>Deploy To Koyeb</summary>
<p>
<br>
<a href="https://app.koyeb.com/deploy?type=git&repository=github.com/Jisin0/autofilterbot&branch=main">
  <img src="https://www.koyeb.com/static/images/deploy/button.svg" alt="deploy-to-koyeb">
</a>
</p>
<p>
You must set the Run command to :
<pre>./bin/autofilterbot</pre>
</p>
</details>

<details><summary>Deploy To Okteto</summary>
<p>
<br>
<a href="https://cloud.okteto.com/deploy?repository=https://github.com/Jisin0/autofilterbot">
  <img src="https://okteto.com/develop-okteto.svg" alt="deploy-to-okteto">
</a>
</p>
</details>

<details><summary>Deploy To Railway</summary>
<p>
<br>
<a href="https://railway.app/new/template?template=https%3A%2F%2Fgithub.com%2FJisin0%2Fautofilterbot">
  <img src="https://railway.app/button.svg" alt="deploy-to-railway">
</a>
</p>
</details>

<details><summary>Run Locally/VPS</summary>
<p>
You must have the latest version of <a href="https://go.dev/dl">GO</a> installed first
<pre>
git clone https://github.com/Jisin0/autofilterbot
cd autofilterbot
go build .
./autofilterbot
</pre>
</p>
</details>

## Contributing
All contributions and enhancements are welcome and we'll need all the help we could get. 

Please remember to follow [conventional commits](https://conventionalcommits.org) when contributing. Feel free to contact me [@FractalProjects](https://telegram.dog/FractelDiscussions) for suggestions, reporting issues or for a quick review when contributing.

If reporting an issue, please provide the app logs (can be obtained using /logs) after setting the LOG_LEVEL to debug fro effective investigation.

## Thanks
 - Thanks to Paul for his awesome [Library](https://github.com/PaulSonOfLars/gotgbot)
 - Thanks To [AlbertEinsteinTG](https://github.com/AlbertEinsteinTG) for his awesome [project](https://github.com/AlbertEinsteinTG/Adv-Auto-Filter-Bot-V2) that inspired this.

## Disclaimer
Any data obtained using the bot is not allowed to be used for commercial use. Any content distributed using this project will be the liability of the user only.

[![GNU General Public License 3.0](https://www.gnu.org/graphics/gplv3-127x51.png)](https://www.gnu.org/licenses/gpl-3.0.en.html#header)    
Licensed under [GNU GPL 3.0.](https://github.com/Jisin0/autofilterbot/blob/main/LICENSE).