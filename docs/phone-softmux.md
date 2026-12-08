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
6. In Telegram, open the new bot's private chat. Send or forward an MP4 or MKV movie to it, reply to the movie with `/softmux`, then send the SRT or ASS document in the same chat. Test with a short clip first. The output keeps the source filename with an MKV extension. Reply to the movie with `/softmux Old (2021) Malayalam` to receive `Old (2021) Malayalam.mkv` instead.

Keep Termux running during a job. Android can stop long-running background tasks, so switch back to Termux after sending a movie and subtitle. Before downloading, the bot checks that the phone has space for the original movie, the subtitle, a similarly sized output, and a 64 MB buffer. The finished MKV must fit the bot's 2,000 MB upload limit. For MKV input, existing subtitle tracks and attachments are preserved. The new subtitle is tagged Malayalam, becomes the default, and appears as `Cine-buddy_malayalam Subtitles` in the player’s subtitle menu.

The bot edits its Telegram status message about every five seconds during transfers with the progress bar, transferred size, recent transfer speed, and estimated time remaining. If no bytes arrived since the previous update, it shows 0 KB/s and waits for data. It also shows a status while FFmpeg adds the subtitles. If you already installed the script, finish any active job, stop it with Ctrl+C, then rerun the curl and python commands above to update it.

Movie downloads request up to four chunks at a time and write them to disk in order. If a batch stalls for 45 seconds, the bot resumes from the last saved byte with one stream. If that stream also stalls, the bot stops the job and offers `/retry`. Large MKVs upload up to two chunks at a time. If your connection is less reliable with concurrent transfers, start with `python phone_softmux.py --single-stream`. Downloads resumed from an unaligned byte offset use one stream.

Send `/cancel` to stop the active job or cancel a subtitle request. After an interruption, start the bot if needed and send `/retry` in its private chat. The bot keeps one job on the phone across restarts. It resumes an incomplete download from the bytes already on disk. Keep the original movie and subtitle messages in the chat until the bot has downloaded both.

If the MKV is already finished, `/retry` uploads it from the beginning and skips both downloading and muxing. The bot removes its input copies after muxing. It deletes the local finished copy five minutes after a successful upload, or when the bot next starts if it was stopped when deletion was due. The file sent to Telegram stays in the chat.

Send `/discard` to remove the saved job from the phone. Starting a new movie job also replaces the previous saved job.

## Set a default upload thumbnail

Send a photo to the bot and reply to it with `/setthumb`. The bot saves a small JPEG on the phone for future MKV uploads, including retries, and keeps it across restarts. Reply to another photo with `/setthumb` to replace it or send `/clearthumb` to remove it. This applies to new Telegram uploads.

## Upload caption

Every finished MKV sent by the bot includes its actual filename, the Malayalam subtitles label, and a **CLICK HERE** link to [What is Muxed Subtitles](https://t.me/Cine_budd_y/722). The same caption is used when you retry an upload.

Send `/commands` in your private chat with the bot to see every supported command and register them in Telegram’s command menu. You can then tap **Menu** or type `/` to select a command.

## Burn subtitles into the picture

Reply to a movie with `/hardmux` or `/hardmux Your movie name`, then send your SRT or ASS document in the same chat. The bot re-encodes the video to H.264 in an MKV and copies the audio. Subtitles are permanently visible. During encoding, Telegram shows the video time processed, percentage, and estimated time left when the source duration is available. Try a short clip with an SRT timed for that clip before hardmuxing a full movie. Download resume and upload retry work as before. If encoding is interrupted, `/retry` reuses the inputs and starts encoding again.

For the slightly bolder Rachana style in hardmux, install Pillow with libraqm support and save [Rachana Regular](https://smc.org.in/downloads/fonts/rachana/Rachana-Regular.ttf) as `~/.config/phone-softmux/Rachana-Regular.ttf`. Check Pillow support with `python -c 'from PIL import features; print(features.check("raqm"))'`. With this font installed, hardmux renders SRT cues with Malayalam shaping before overlaying them on the video. ASS subtitles continue through FFmpeg's subtitle filter. Existing Noto installations remain usable.

To adjust a hardmux job, put options before the output name. For example, `/hardmux --size 28 --bottom 35 --crf 21 My Movie`. `--size` controls subtitle font size (10–60), `--bottom` controls the lower margin (0–100), and `--crf` controls H.264 quality (18–30, default 23). Lower CRF means higher quality and usually a larger file. The default style uses centered regular-weight white text with a thin black outline and subtle shadow. The default font size is 20 and bottom margin is 36, in subtitle renderer units.

## Mux a movie downloaded on your phone

Run `termux-setup-storage` once and allow access. Put your movie in the lowercase `submux` folder inside Android’s Download folder. In Telegram, send `/softmuxlocal` or `/hardmuxlocal` when the folder has one movie. If there are several, add the exact filename after the command, for example `/softmuxlocal My Movie.mkv`. For hardmux, options go before the filename. Send the SRT or ASS as a document in the same chat. The bot reads the movie directly and uploads the output. Keep the source in place until muxing finishes. The bot never removes the source from Download/submux.
