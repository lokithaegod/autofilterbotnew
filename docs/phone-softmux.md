# Run a personal subtitle bot on Android

The phone receives the movie and subtitle through Telegram, runs FFmpeg, and sends the finished MKV back in the same chat. Use a separate bot token for this script. Your autofilter bot can continue running with its own token.

## Set up

1. Install [Termux](https://f-droid.org/packages/com.termux/).
2. In Telegram, use [BotFather](https://t.me/BotFather) and its `/newbot` command to create your personal mux bot.
3. Get your Telegram API ID and hash at [my.telegram.org](https://my.telegram.org/apps). Use your own numeric Telegram user ID for access. This may already be listed in the `ADMINS` setting of your autofilter bot.
4. Run the following in Termux.

   ```sh
   pkg update
   pkg install python python-pip ffmpeg curl
   pip install 'telethon==1.45.0'
   curl -fL https://raw.githubusercontent.com/lokithaegod/autofilterbotnew/phone-softmux/scripts/phone_softmux.py -o phone_softmux.py
   termux-wake-lock
   python phone_softmux.py
   ```

5. Enter the credentials in Termux when prompted. Answer `y` at the **Remember this login** prompt to save your details in Termux's private home directory after sign-in succeeds. Next time run `python phone_softmux.py` without entering them again. To replace your saved details, run `python phone_softmux.py --setup` and answer `y` with the new details.
6. In Telegram, open the new bot's private chat. Send or forward an MP4 or MKV movie to it, reply to the movie with `/softmux`, then reply to the bot's prompt with an SRT or ASS document. Test with a short clip first. The output keeps the source filename with an MKV extension. Reply to the movie with `/softmux Old (2021) Malayalam` to receive `Old (2021) Malayalam.mkv` instead.

Keep Termux running during a job. Android can stop long-running background tasks, so switch back to Termux after sending a movie and subtitle. Before downloading, the bot checks that the phone has space for the original movie, the subtitle, a similarly sized output, and a 64 MB buffer. The finished MKV must fit the bot's 2,000 MB upload limit. For MKV input, existing subtitle tracks and attachments are preserved. The new subtitle becomes the default and appears as `Cine-buddy_malayalam Subtitles` in the player’s subtitle menu.

The bot edits its Telegram status message about every five seconds during transfers with the progress bar, transferred size, recent transfer speed, and estimated time remaining. If no bytes arrived since the previous update, it shows 0 KB/s and waits for data. It also shows a status while FFmpeg adds the subtitles. If you already installed the script, finish any active job, stop it with Ctrl+C, then rerun the curl and python commands above to update it.

Send `/cancel` to stop a job or cancel a subtitle request. If the MKV was already created, you can send `/retry` to start the upload again without downloading or muxing the movie again. The bot keeps one finished MKV for retry while the script runs. The bot removes the downloaded movie and subtitle after muxing. Five minutes after a successful upload, it removes the bot's local MKV copy. The Telegram message and file stay in the chat. A failed or cancelled upload can be retried until a new movie job starts or the script exits. Stopping the script also clears its temporary files.

## Set a default upload thumbnail

Send a photo to the bot and reply to it with `/setthumb`. The bot saves a small JPEG on the phone for future MKV uploads, including retries, and keeps it across restarts. Reply to another photo with `/setthumb` to replace it or send `/clearthumb` to remove it. This applies to new Telegram uploads.
