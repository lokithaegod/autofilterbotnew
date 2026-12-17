# Add subtitles to movies with /softmux

The command works in a private chat and is restricted to the single Telegram user ID set in `SUBTITLE_OWNER_ID`. Reply to a movie with `/softmux`, then reply to the bot's prompt with an SRT or ASS document within 10 minutes. The bot processes one movie at a time and returns an MKV with switchable subtitles.

FFmpeg copies the audio and video tracks without re-encoding. For MKV input, it also keeps the existing subtitle tracks and attachments. For MP4 input, the output includes only the newly supplied subtitle track. The finished MKV must fit within Telegram's 2,000 MB upload limit.

## Set up the VM

1. On a Linux VM, install FFmpeg and build the Go bot using the version in [go.mod](../go.mod). Install the [Telegram Bot API server](https://github.com/tdlib/telegram-bot-api#installation) on the same VM. Budget disk space for Telegram's downloaded files and the new MKV, and account for the Bot API server's cache when sizing and maintaining its data directory.
2. Stop the existing instance of your bot. Before moving the token from Telegram's hosted Bot API, call its [logOut method](https://core.telegram.org/bots/api#logout) once. It can take up to 10 minutes before the token can log back into Telegram's hosted Bot API.
3. Start `telegram-bot-api` with `--local --http-ip-address=127.0.0.1 --http-port=8081` and supply the server's `TELEGRAM_API_ID` and `TELEGRAM_API_HASH` from [my.telegram.org](https://my.telegram.org). Keep the API port private. Run both services as the same Linux user so that the Go bot can read the server's downloads and the server can read the bot's temporary output. If using containers, both services need the same absolute paths for the Bot API download directory and the bot's temporary output directory, along with compatible filesystem permissions.
4. Copy your current bot settings to the VM and add the following to the Go bot's environment. Keep the existing bot token, MongoDB settings, and file channels.

   ```dotenv
   TELEGRAM_BOT_API_URL=http://127.0.0.1:8081
   SUBTITLE_OWNER_ID=123456789
   ```

5. Start the Go bot on the VM. Its Telegram Bot API calls now go through the local endpoint. Try a small MP4 and SRT before processing a full movie.

See Telegram's [local Bot API documentation](https://core.telegram.org/bots/api#using-a-local-bot-api-server) for the file handling and upload limits.
