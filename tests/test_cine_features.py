"""Offline job safety checks with Telegram/MongoDB doubles and local FFmpeg."""
import asyncio
from contextlib import chdir
from pathlib import Path
import os
import subprocess
import sys
import tempfile
import unittest
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, MagicMock, patch

with patch.dict(sys.modules, {k:MagicMock() for k in (
        "pyrogram","pyrogram.types","pyromod.exceptions","pyromod.types","pymongo","PIL",
        "__init__","config","helpers.utils","helpers.database","helpers.display_progress",
        "helpers.telegram_flood","ffmpeg")}):
    sys.modules["pyrogram.errors"] = NS(InternalServerError=RuntimeError, FloodWait=RuntimeError, RPCError=RuntimeError)
    from helpers.repair import repair, SubtitleInputError
    from helpers.highlights import highlights
    from helpers.destination import matches
    from helpers.output_name import suggested_name
    from helpers.mux_integrity import probe_mux_input
    import helpers.mux_integrity as integrity
    import helpers.ffmpeg_helper as muxer
    from helpers.track_manager import TrackPlan
    import helpers.subtitle_preview as preview_module
    from helpers import job_sync as jobs
    from helpers import media_cleanup as cleanup
    from helpers.ffmpeg_helper import MergeAudio, probe_media
    from plugins import channel_mux as channel
    from plugins import batch_subtitles as batch
    from plugins import cine_controls as controls


class Safety(unittest.IsolatedAsyncioTestCase):
    def test_screenshot_pairs_private_and_channel(self):
        dragon = "House_of_the_Dragon_S01E08_720p_10bit_WEBRip_2CH_x265_HEVC_PSA_mkv.mkv"
        women = "S01E03 Little Women 2022.1080p.WEB-DL.mkv.mkv"
        for suffix, subtitle, other in (
            ("plain", "[S01E08]House of the dragon TeamGoat.Malayalam.srt",
             "S01E03 Little Women. 2022 TeamGoat.Malayalam.srt.srt"),
            ("forward", "[S01E08]House of the dragon\u00a0TeamGoat.Malayalam_srt.srt",
             "S01E03_Little_Women_2022_TeamGoat_Malayalam (1).srt"),
            ("compact", "[S01E08]HouseOfTheDragonTeamGoat.Malayalam.srt",
             "S01E03.LittleWomen2022.TeamGoat.Malayalam.srt"),
        ):
            names = [dragon, dragon.replace("720p","1080p"), women,
                     "S01E03 Little Women2022.720p.WEB-DL.mkv",
                     subtitle, other, "S01E10_Little_Women_2022_TeamGoat_Malayalam.srt"]
            items = [(NS(video=NS(file_size=100),id=i), n, i>=4) for i,n in enumerate(names)]
            with self.subTest(suffix=suffix), patch.object(batch,"load_title_aliases",return_value={}):
                pairs, _ = batch.match_private_batch(items)
                review = batch.private_review(NS(files=dict(enumerate(items)),review=None),pairs)
                self.assertEqual(review.selected, {0:4,1:4,2:5,3:5})
            posts = [dict(message_id=i,name=n,subtitle=i>=4,state="pending",
                          key=channel.media_key(n,i>=4,allow_yearless=True)) for i,n in enumerate(names)]
            with self.subTest(channel=suffix), patch.object(channel,"load_title_aliases",return_value={}), \
                    patch.object(channel,"existing_video",return_value=None):
                pairs, skipped = channel.match_range(posts)
                self.assertFalse(skipped)
                self.assertEqual([s["message_id"] for _,s in pairs],[4,4,5,5])

    def test_episode_matching_rejects_conflicts(self):
        msg = NS(id=12, video=NS(file_size=100))
        video = (msg, "S01E03 Little Women2022.720p.mkv", False)
        for name in ("Little Women 2019.S01E03", "Little Women.S02E03", "LittleWomen.S01E04",
                     "Little Women.S01E03-E04", "Little Women.S01E03.Extended", "Other.S01E03"):
            with self.subTest(name=name):
                pairs, _ = batch.match_direct_files([video,(msg,name+".srt",True)],{})
                self.assertFalse(pairs)
        reasons = {}
        sub = (msg,"Little Women.S01E03.Malayalam.srt",True)
        pairs, _ = batch.match_direct_files([video,sub,sub],{},reasons)
        self.assertFalse(pairs)
        self.assertIn("2 possible subtitles",reasons[12])

    def test_episode_first_all_routes(self):
        title = "Through.The.Darkness"
        video = f"S01E04.{title}.2022.720p.x265.WEB-DL.mkv.mkv"
        sub = f"S01E04.{title}.2022.TeamGoat.Malayalam.srt.srt"
        second = f"{title}.2022.1x04.1080p.mkv"
        self.assertEqual(batch.batch_media_key("TeamGoat." + sub, True), "through the darkness:s1e4")
        msg = NS(video=NS(file_size=123))
        items = [(msg, video, False), (msg, second, False), (msg, sub, True)]
        with patch.object(batch, "load_title_aliases", return_value={}):
            for match in (batch.match_private_batch, batch.match_direct_files):
                pairs, issues = match(items)
                self.assertEqual(issues, [])
                self.assertEqual([p[2] for p in pairs], [items[2]] * 2)
        posts = [dict(message_id=i, name=n, subtitle=s, state="pending",
                      key=channel.media_key(n, s, allow_yearless=True))
                 for i, (_, n, s) in enumerate(items)]
        with patch.object(channel, "load_title_aliases", return_value={}), \
             patch.object(channel, "existing_video", return_value=None):
            pairs, skipped = channel.match_range(posts)
            self.assertEqual(skipped, [])
            self.assertEqual(len(pairs), 2)
        for marker in ("S1E4", "Season 1 Episode 4", "[S01E04]", "1x04"):
            name = f"{marker}.{title}.TeamGoat.Malayalam.srt"
            self.assertEqual(batch.batch_media_key(name, True), "through the darkness:s1e4")
            self.assertEqual(batch.assume_season_one(name), name)
        self.assertEqual(batch.batch_media_key(f"{title}.720p.S1E4.mkv"), "through the darkness:s1e4")

    @patch.object(channel, "SUBTITLE_EXTENSIONS", {"srt"})
    @patch.object(channel, "SUBTITLE_VIDEO_EXTENSIONS", {"mkv"})
    def test_episode_only_channel_and_private(self):
        sub = "S01E03.The.King.Of.Pigs.2022.TeamGoat.Malayalam_srt_©_𝐓𝐄𝐀𝐌_𝐆𝐎𝐀𝐓.srt"
        for marker in ("E03", "EP03", "Episode 3", "[E03]", "S01.EP03"):
            name = f"DramaOST.{marker}.The.King.Of.Pigs.2022.720p.WEB-DL.mkv"
            files = [(NS(id=i, video=NS(file_size=100, file_name=n, file_unique_id=str(i)),
                         empty=False, chat=NS(id=1, username=channel.SOURCE)), n, bool(i))
                     for i, n in enumerate([name, sub])]
            with self.subTest(marker=marker), patch.object(batch, "load_title_aliases", return_value={}), \
                    patch.object(channel, "load_title_aliases", return_value={}), \
                    patch.object(channel, "existing_video", return_value=None):
                posts = [channel.channel_media(m) for m, _, _ in files]
                self.assertEqual(posts[0]["key"], "the king of pigs:s1e3")
                self.assertEqual(channel.match_range(posts), ([(posts[0], posts[1])], []))
                self.assertEqual(batch.match_private_batch(files)[0], [("S01E03", *files)])
        for marker in ("E03-04", "EP03-EP04", "E03.E04"):
            self.assertIsNone(batch.batch_media_key(f"Series.{marker}.mkv"))
        self.assertEqual(batch.batch_media_key("Series.S02.EP03.mkv"), "series:s2e3")

    @patch.object(channel, "SUBTITLE_EXTENSIONS", {"srt"})
    @patch.object(channel, "SUBTITLE_VIDEO_EXTENSIONS", {"mkv"})
    def test_caption_pairing_keeps_source_identity(self):
        files = []
        for i, (name, caption) in enumerate([
            ("video_001.mkv", "File Name: Little.Women.2022.S01E03.720p.mkv\nHD"),
            ("subtitle.srt", "S01E03.Little.Women.2022.TeamGoat.Malayalam.srt\n© TEAM GOAT")
        ]):
            msg = NS(id=i, caption=caption, video=NS(file_size=100, file_name=name, file_unique_id=str(i)),
                     empty=False, chat=NS(id=1, username=channel.SOURCE))
            files.append((msg, name, bool(i)))
        with patch.object(batch, "load_title_aliases", return_value={}), \
                patch.object(channel, "load_title_aliases", return_value={}), \
                patch.object(channel, "existing_video", return_value=None):
            posts = [channel.channel_media(f[0]) for f in files]
            self.assertEqual(channel.match_range(posts), ([(posts[0], posts[1])], []))
            self.assertEqual(posts[0]["name"], "video_001.mkv")
            self.assertEqual(batch.match_private_batch(files)[0], [("S01E03", *files)])
        for caption in ("Other.2022.mkv", "Little.Women.2019.mkv", "Little.Women.2022.S02E03.mkv"):
            original = "Little.Women.2022.S01E03.mkv"
            self.assertEqual(batch.matching_name(original, False, caption), original)
        for caption in ("Movie.2021.mkv\nMovie.2022.mkv", "https://site/Movie.2021.mkv", "Video quality 720p"):
            self.assertEqual(batch.matching_name("video.mkv", False, caption), "video.mkv")

    def test_typo_guards_and_diagnostics(self):
        name = "Little.Women.2022.S01E03.mkv"
        video = (NS(id=1, video=NS(file_size=123)), name, False)
        def sub(stem):
            return (NS(id=2, video=NS(file_size=123)), stem + ".srt", True)
        typo = sub("Little.Womne.2022.S01E03")
        self.assertEqual(batch.match_direct_files([video, typo], {})[0][0][2], typo)
        exact = sub("Little.Women.2022.S01E03")
        self.assertEqual(batch.match_direct_files([video, typo, exact], {})[0][0][2], exact)
        for stem, reason in (("Little.Women.2019.S01E03", "year"),
                             ("Little.Women.2022.S02E03", "episode"),
                             ("Little.Women.2022.S01E03.Extended", "edition"),
                             ("Little.Women.2.2022.S01E03", "title")):
            reasons = {}
            self.assertFalse(batch.match_direct_files([video, sub(stem)], {}, reasons)[0])
            self.assertIn(reason, reasons[1].lower())
        self.assertFalse(batch.match_direct_files([video, typo, sub("Littel.Women.S01E03")], {})[0])

    def test_explicit_owner_alias(self):
        video = {"name": "Little.Women.2022.S01E03.mkv"}
        sub = {"name": "Small.Women.2022.S01E03.srt"}
        review = batch.Review(0, 0, 0, {1: video}, {2: sub}, {}, {}, [])
        review = review.move(("check", 0, 1, 2))
        self.assertNotIn("remember", str(review.render()[1]))
        review.alias = batch.alias_for_pair(video, sub)
        self.assertEqual(review.alias, ("series:2022", "small women", "little women"))
        review.render()
        choice = next(a for a in review.actions if a[0] == "remember")
        db = MagicMock()
        with patch.dict(batch.remember_pair.__globals__, Config=NS(OWNER=42), Database=db):
            self.assertFalse(batch.remember_pair(review, choice, 7))
            collection = db.mergebot.channel_mux_settings
            collection.update_one.assert_not_called()
            self.assertTrue(batch.remember_pair(review, choice, 42))
            entry = collection.update_one.call_args.args[1]["$setOnInsert"]
            collection.find.return_value = [entry]
            aliases = batch.load_title_aliases(channel.SOURCE)
            for year, expected in [("2022","little women:s1e4"), ("2019","small women:s1e4")]:
                name = f"Small.Women.{year}.S01E04.srt"
                self.assertEqual(batch.apply_title_alias("small women:s1e4", aliases, name), expected)
        self.assertEqual(review.move(choice).selected, {1:2})
        for bad in ("Other.2019.S01E03", "Other.2022.S01E04", "Other.2022.S01E03.Extended"):
            self.assertIsNone(batch.alias_for_pair(video, {"name":bad+".srt"}))

    def test_styled_batch_2667_2736(self):
        # Reconstructed from screenshots. Each group has one subtitle and one or more releases.
        groups = [
            ("AN_ACTION_HERO_2022", ["An_Action_Hero_2022_720p_10bit_NF_WEBRip_x265_HEVC_Hindi_AAC5_1.mkv",
                                     "An_Action_Hero_2022_HINDI_1080p_10bit_WEBRip_6CH_x265_HEVC_Streamion.mkv"]),
            ("THE_SNIPER_2021", ["The Sniper 2021 720p WEB-DL IQIYI mkv.mkv", "The.Sniper.2021.1080p.WEB-DL.IQIYI.mkv.mkv"]),
            ("EVIL_DEAD_RISE_2023", [f"Evil.Dead.Rise.2023.{q}p.10bit.WEBRip.6CH.x265.HEVC-PSA.mkv" for q in (720,1080)]),
            ("BABYLON_2022", ["Babylon.2022.720p.10bit.WEBRip.2CH.x265.HEVC-HSB.mkv",
                              "Babylon.2022.720p.10bit.BluRay.6CH.x265.HEVC-PSA.mkv",
                              "Babylon.2022.720p.WEBRip.x264.AAC-[YTS.MX].mp4"]),
            *[(f"GIRLS_HOSTEL_EP{i:02}", [f"Girls_Hostel_S01E{i:02}_Hindi_720p_HEVC_WEB_DL.mkv"]) for i in range(1,6)],
            ("THE_SUPER_MARIO_BROS", [f"The.Super.Mario.Bros..Movie.2023.REPACK.{q}.mp4" for q in ("720p.WEBRi","1080p.BluR")]),
            ("JOHN_WICK_:_CHAPTER_4", ["FFH_John_Wick_Chapter_4_2023_480p_Web_Rip.mkv",
                                       "John_Wick_Chapter_4_2023_English_HQ_HDRip_x264_AAC_700MB.mkv",
                                       "John Wick Chapter 4 2023 720p 10bit Web-Rip English HE-A.mkv",
                                       "John_Wick_Chapter_4_2023_720p_10bit_WEBRip_6CH_x265_HEVC_PSA.mkv"]),
            ("NOKAS_2010", ["Nokas.2010.BluRay.720p.x265.HEVC.mkv","Nokas.2010.720p.BluRay.x264.AAC-[YTS.MX].mp4.mp4"]),
            ("BUMBLEBEE_2018", ["Bumblebee.2018.720p.BrRip.x265.mkv","Bumblebee.2018.720p.BluRay.6CH.x265.HEVC-PSA.mkv.mkv"]),
            ("EXTRACTION_2_2023", ["Extraction.2.2023.480p.NF.WEB-DL.x264-Pahe.in.mkv",
                                   "Extraction.2.2023.720p.10bit.WEBRip.6CH.x265.HEVC-PSA.mkv",
                                   "Extraction.2.2023.1080p.10bit.WEBRip.6CH.x265.HEVC-PSA.mkv"]),
            ("MONSTRUM.2018", [f"Monstrum.2018.720p.BluRay.x{codec}.HEVC.mkv" for codec in (264,265)]),
            ("MOON_MAN_2022_മലയാളം", ["独行月球.Moon.Man.2022.1080p.WEB-DL.H264.AAC-NUMTV.mp4"]),
            ("TU_JOOTHI_MAIN_MAKKAR", ["Tu.Jhoothi.Main.Makkaar.2023.480p.NF.WEBRip.Hindi..mkv",
                                      "Tu_Jhoothi_Main_Makkaar_2023_1080p_Hindi_HQ_HDRip_x264_DD5_1_192Kbps_AAC.mkv",
                                      "Tu_Jhoothi_Main_Makkaar_2023_1080p_Hindi_HQ_HDRip_x264_DD5_1.mkv"]),
            *[(f"THE_SINNER_S01EP{i:02}", [f"The Sinner S01E{i:02} Part {part}.mkv"])
              for i, part in enumerate(("I","II","III","IV","V","VI","VII"),1)],
            ("THE_SINNER_S01EP08", ["The.Sinner.S01E08.720p.WEBRip.2CH.x265.HEVC-PSA.mkv"]),
            ("DUNGEONS_AND_DRAGONS_HONOR_AMONG_THIEVES_2023", [
                "Dungeons_and_Dragons_Honor_Among_Thieves_2023_720p_10bit_WEB_HD.mkv",
                "Dungeons.and.Dragons.Honor.Among.Thieves.2023.720p.10bit.mkv",
                "Dungeons.and.Dragons.Honor.Among.Thieves.2023.1080p.10bit.W.mkv"]),
        ]
        alphabet = "ABCDEFGHIJKLMNOPQRSTUVWXYZ"
        small = str.maketrans(alphabet, "ᴀʙᴄᴅᴇꜰɢʜɪᴊᴋʟᴍɴᴏᴘQʀꜱᴛᴜᴠᴡXʏᴢ")
        mono = str.maketrans(alphabet, "".join(chr(0x1D670+i) for i in range(26)))
        mixed = {ord(c): (small if i % 2 else mono)[ord(c)] for i,c in enumerate(alphabet)}
        for style in (small, mono, mixed, {}):
            files, expected = [], {}
            for i, (stem, videos) in enumerate(groups):
                credit = "" if stem.startswith("MONSTRUM") else "_TEAM_GΦAT"
                suffix = "_srt.srt" if i % 3 == 0 else ".srt"
                sub = (stem + credit).translate(style) + "_മലയാളം" + suffix
                files.append((NS(id=100+i, video=NS(file_size=100)), sub, True))
                for video in videos:
                    vid = len(expected)
                    expected[vid] = 100+i
                    files.append((NS(id=vid, video=NS(file_size=100)), video, False))
            self.assertEqual((len(expected), len(groups)), (44, 26))
            posts = [dict(message_id=m.id, name=n, subtitle=s, state="pending",
                          key=channel.batch_media_key(n,s)) for m,n,s in reversed(files)]
            with patch.object(batch,"load_title_aliases",return_value={}), \
                    patch.object(channel,"load_title_aliases",return_value={}), \
                    patch.object(channel,"existing_video",return_value=None):
                pairs, skipped = channel.match_range(posts)
                self.assertEqual({v["message_id"]:s["message_id"] for v,s in pairs}, expected, str(skipped[:3]))
                private, issues = batch.match_private_batch(files)
                self.assertEqual({v[0].id:s[0].id for _,v,s in private}, expected, str(issues[:3]))

    def test_styled_match_safety(self):
        self.assertEqual(suggested_name("FFH_John_Wick_Chapter_4_2023_480p_Web_Rip.mkv"),
                         "@Cine_budd_y.John.Wick.Chapter.4.2023.480p.Web_Rip.mkv")
        for title in ("FFH.2023","FFHero.2023","The.FFH.Show.2023","John.Wick.2023"):
            self.assertEqual(suggested_name(title+".mkv"), "@Cine_budd_y."+title+".mkv")
        for video, sub in [
                ("John.Wick.Chapter.3.2023", "ᴊᴏʜɴ_ᴡɪᴄᴋ_ᴄʜᴀᴘᴛᴇʀ_4"),
                ("Girls.Hostel.S02E03", "ɢɪʀʟꜱ_ʜᴏꜱᴛᴇʟ_ᴇᴘ03"),
                ("The.Sinner.S01E07", "ᴛʜᴇ_ꜱɪɴɴᴇʀ_S01ᴇᴘ08"),
                ("Babylon.2022", "ʙᴀʙʏʟᴏɴ_2019"),
                ("Babylon.2022", "ʙᴀʙʏʟᴏɴ_2022_ᴇxᴛᴇɴᴅᴇᴅ"),
                ("Moon.Man.2022", "其他_MOON_MAN_2022")]:
            m = NS(video=NS(file_size=100))
            self.assertFalse(batch.match_direct_files([(m,video+".mkv",False),
                             (m,sub+"_ᴛᴇᴀᴍ_ɢΦᴀᴛ_മലയാളം.srt",True)],{})[0],sub)

    def test_yearless_style_conflicts(self):
        m = NS(video=NS(file_size=100))
        for stem, short in [("The.Super.Mario.Bros.Movie","The.Super.Mario.Bros"),
                            ("Tu.Jhoothi.Main.Makkaar","Tu.Joothi.Main.Makkar"),
                            ("John.Wick.Chapter.4","John.Wick.Chapter.4")]:
            items = [(m, f"{stem}.{year}.mkv", False) for year in (2023, 1993)]
            items.append((m, short + "_TEAM_GΦAT_മലയാളം.srt", True))
            self.assertFalse(batch.match_direct_files(items, {})[0])
        self.assertEqual(batch.batch_media_key("ＦＦＨ_Ｊｏｈｎ_Ｗｉｃｋ_Chapter_４_２０２３.mkv"),
                         "john wick chapter 4:2023")

    def test_episode_guardrails(self):
        name = "[S03E01] SPARTACUS.War of the Damned.720p.Bluray.HEVC.Mkv.mkv"
        output = suggested_name(name)
        self.assertEqual(output, "@Cine_budd_y.S03E01.SPARTACUS.War.of.the.Damned.720p.Bluray.HEVC.mkv")
        self.assertEqual(batch.display_filename("Show.srt.srt"), "Show.srt")
        self.assertEqual(batch.display_filename(name), name[:-4])
        self.assertEqual(suggested_name(output), output)
        self.assertTrue(matches(name, 1, output, 10000001))
        self.assertFalse(matches(name, 1, output.replace("E01", "E02"), 1))
        self.assertEqual(channel.media_key(name), "spartacus war of the damned:s3e1")
        for bad in ("S01E04-E05.Show", "Show.1x04-05", "S01E04.S01E05.Show",
                    "S01E04.720p", "S01E04.TeamGoat.Malayalam", "Show.S01E04E05"):
            self.assertIsNone(batch.batch_media_key(bad+".mkv"), bad)
        self.assertEqual(channel.media_key("Movie.2022.1920x1080.mkv"), "movie:2022")
        msg = NS(video=NS(file_size=100))
        for sub in ("Other.S01E04", "Show.S02E04", "Show.S01E05", "Show.S01E04.Extended"):
            pairs, _ = batch.match_direct_files([(msg, "S01E04.Show.mkv", False),
                                                 (msg, sub+".srt", True)], {})
            self.assertFalse(pairs)

    async def test_missing_codec(self):
        for kind in ("audio", "subtitle"):
            stream = dict(index=1, codec_type=kind)
            with self.assertRaisesRegex(ValueError, kind):
                TrackPlan.build({"streams":[stream]}, [])
        partial = b'{"streams":[{"index":1,"codec_type":"audio"}]}'
        complete = b'{"streams":[{"index":1,"codec_type":"audio","codec_name":"aac"}]}'
        probe = AsyncMock(side_effect=[partial, complete])
        with patch.dict(probe_media.__globals__, media_command=probe):
            plan = TrackPlan.build(await probe_mux_input("video.mkv"), [])
        self.assertEqual(plan.tracks[0].codec, "aac")
        self.assertIn("-probesize", probe.await_args.args)
        self.assertEqual(probe.await_count, 2)
        self.assertEqual(TrackPlan.build({"streams":[dict(index=2, codec_type="attachment")]}, []).tracks, [])

        with patch.dict(probe_media.__globals__, media_command=AsyncMock(side_effect=[
                partial, b'{"streams":[{"index":0,"codec_type":"video"}]}'])):
            with self.assertRaisesRegex(batch.MuxIntegrityError, "layout"):
                await probe_mux_input("video.mkv")

    async def test_missing_probe_fields(self):
        for raw in (b'{}', b'{"streams":[{"index":0}]}',
                    b'{"streams":[{"index":1,"codec_type":"audio"}]}'):
            with patch.dict(probe_media.__globals__, media_command=AsyncMock(return_value=raw)):
                with self.assertRaises(batch.MuxIntegrityError):
                    await probe_mux_input("missing.mkv")

    def test_identity_and_names(self):
        self.assertFalse(matches("മാല.2020.mkv",100,"മൂല.2020.mkv",100))
        self.assertTrue(matches("മാല.2020.mkv",100,"മാല.2020.mkv",10000100))
        self.assertFalse(matches("മാല.2020.mkv",100,"മാല.2020.mkv",10000101))
        self.assertEqual(suggested_name("@Unknown_The.House.2013.720p.Extended.mkv"),
                         "@Cine_budd_y.The.House.2013.720p.Extended.mkv")

    def test_repairs(self):
        raw = ("7\n00:00:02.000 --> 00:00:03.000\nB\n"
               "8\n-00:00:00,010 --> 00:00:02,030\nമലയാളം\n\n"
               "9\n00:00:02,000 --> 00:00:03,000\nB\n\n"
               "10\n00:00:04,000 --> 00:00:05,000\n\n").encode("utf-16")
        cues, changes = repair(raw)
        self.assertEqual(cues,[(0,2000,"മലയാളം"),(2000,3000,"B")])
        for word in ("duplicates","overlaps","empty","order","negative","separators","UTF-16","renumbered"):
            self.assertIn(word, changes)
        with self.assertRaises(SubtitleInputError):
            repair(b"1\n00:00:03,000 --> 00:00:01,000\nBad")

    async def test_changed_post(self):
        post = dict(_id="1:file:old",name="A.mkv",chat_id=1,message_id=5,file_size=123)
        media = NS(file_name="A.mkv",file_size=123,file_unique_id="new")
        msg = NS(chat=NS(id=1),empty=False,video=media,id=5)
        client = NS(get_messages=AsyncMock(return_value=msg))
        for role in ("video","subtitle"):
            with self.assertRaises(channel.SourceChanged):
                await channel.download_post(client,post,Path("."),role,MagicMock())
        with self.assertRaises(jobs.ReviewRequired):
            await batch.refresh_item(client,1,[5,"A.mkv","old",123],False)

    async def test_review_scoped(self):
        self.assertEqual(await jobs.prepare(None,3,"original",None,"file.srt","movie"),"file.srt")
        q = asyncio.Queue(1)
        with patch.dict(jobs.waiting,{"token":(3,{"original"},q)}):
            for uid,choice in ((4,"original"),(3,"mux")):
                self.assertNotEqual(jobs.decide(uid,"token",choice),"Selected")
            self.assertEqual(jobs.decide(3,"token","original"),"Selected")
            self.assertNotEqual(jobs.decide(3,"token","original"),"Selected")

    def test_season(self):
        files = [(None,"Show.S01E01.720p.mkv",False),(None,"Show.S01E03.1080p.mkv",False),
                 (None,"Show.S02E01.srt",True)]
        text = controls.season_report(files,[("test",files[0],files[2])])
        for phrase in ("Missing 1","Mixed quality","Multiple seasons","Check pair","0 subs"):
            self.assertIn(phrase,text)

    def test_cleanup(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            folder = root/"channel-mux"/"-123_5"
            folder.mkdir(parents=True)
            os.utime(folder,(10,10))
            with patch.object(cleanup,"channel_protected",return_value=True):
                self.assertEqual(cleanup.remove_expired_media(root,100000)[0],0)
            with patch.object(cleanup,"channel_protected",return_value=False):
                self.assertEqual(cleanup.remove_expired_media(root,100000)[0],1)

    async def test_queue_scope(self):
        with patch.object(controls,"Config",NS(OWNER=10)), patch.object(controls,"posts") as posts:
            m = NS(from_user=NS(id=4))
            await controls.queue(None,m,["remove","7"])
            self.assertEqual(posts.update_one.call_args.args[0]["approved_by"],4)
            self.assertEqual(posts.update_one.call_args.args[0]["state"],"pending")
            await controls.queue(None,m,["retry","7"])
            self.assertEqual(posts.update_one.call_count,1)
            m.from_user.id = 10
            await controls.queue(None,m,["retry","7"])
            self.assertEqual(posts.update_one.call_args.args[0]["state"],"failed")

    async def test_batch_codec_retry_real_mux(self):
        import json
        with tempfile.TemporaryDirectory() as tmp:
            video = str(Path(tmp) / "source.mkv")
            sub = str(Path(tmp) / "mal.srt")
            output = str(Path(tmp) / suggested_name("[S03E02] SPARTACUS.720p.Mkv.mkv"))
            subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-f", "lavfi", "-i",
                            "color=size=160x90:rate=10", "-f", "lavfi", "-i", "sine",
                            "-t", "6", "-c:v", "libx264", "-threads", "1", "-c:a", "aac", video], check=True)
            Path(sub).write_text("1\n00:00:01,000 --> 00:00:02,000\nമലയാളം\n")
            command = probe_media.__globals__["media_command"]
            async def incomplete(*args, **kwargs):
                data = await command(*args, **kwargs)
                if args[0] == "ffprobe" and args[-1] == video and "-probesize" not in args:
                    info = json.loads(data)
                    del info["streams"][1]["codec_name"]
                    return json.dumps(info).encode()
                return data
            with patch.dict(sys.modules, {"helpers.subtitle_preview": preview_module}), \
                 patch.dict(probe_media.__globals__, media_command=incomplete):
                await batch.MergeSubNew(video, sub, 7, [video, sub], output_path=output, brand_batch=True)
            streams = (await probe_media(output))["streams"]
            self.assertEqual([s["codec_name"] for s in streams], ["h264", "aac", "subrip"])
            self.assertEqual(streams[-1]["tags"]["language"], "mal")
            self.assertIn("S03E02", output)

    async def test_media(self):
        with tempfile.TemporaryDirectory() as tmp, chdir(tmp):
            Path("downloads/7").mkdir(parents=True)
            subprocess.run(["ffmpeg","-v","error","-f","lavfi","-i","color=size=160x90:rate=10",
                            "-f","lavfi","-i","sine","-t","31","-c:v","libx264","-threads","1",
                            "-c:a","aac","in.mkv"],check=True)
            output = await MergeAudio("in.mkv",["in.mkv","in.mkv"],7)
            audio = [s for s in (await probe_media(output))["streams"] if s["codec_type"]=="audio"]
            self.assertEqual([s["disposition"]["default"] for s in audio],[0,1])
            cues = [(i*1000,i*1000+1000,"മലയാളം") for i in (5,15,25)]
            for burn in (True,False):
                async with highlights("in.mkv",cues,31000,burn=burn) as path:
                    info = await probe_media(path)
                    self.assertAlmostEqual(float(info["format"]["duration"]),30,delta=.3)
                    self.assertEqual(any(s["codec_type"]=="subtitle" for s in info["streams"]),not burn)

    async def test_restore_never_replays_uploads(self):
        stored = {"uid":7,"_id":"batch","jobs":[
            {"state":"sent"},{"state":"sending"},
            {"state":"waiting","label":"bad","video":[9],"sub":[8]},
            {"state":"waiting","label":"good","video":[3],"sub":[4]}]}
        message = NS(id=123,from_user=NS(id=7))
        async def refresh(client,uid,item,subtitle):
            if item[0] == 9:
                raise jobs.ReviewRequired("File changed")
            return (None,str(item[0]),subtitle)
        with patch.dict(batch.batches,{},clear=True), patch.object(batch.ops,"saved") as saved, \
                patch.object(batch,"refresh_item",side_effect=refresh) as get, \
                patch.object(batch,"send_summary",AsyncMock()), patch.object(batch,"batch_approval_prompt",AsyncMock()):
            saved.find_one.return_value = stored
            await batch.restore(None,message)
            self.assertEqual(get.await_count,3)
            self.assertEqual([p[0] for p in batch.batches[7].pairs],["good"])
            self.assertEqual(saved.update_one.call_args.args[1]["$set"],{"jobs.2.state":"changed"})

    async def test_review_decision_and_safe_auto(self):
        video = NS(summary=lambda:"video")
        cues = [(1,3000,"മലയാളം")]
        result = NS(cues=cues,review=[],sections=[(0,0)])
        client = NS(send_message=None)
        async def choose(*a,**kw):
            token = next(iter(jobs.waiting))
            self.assertEqual(jobs.decide(7,token,"original"),"Selected")
        with tempfile.TemporaryDirectory() as tmp, patch.object(jobs,"analyze",AsyncMock()) as analyze, \
                patch.object(jobs,"paced_send",AsyncMock(side_effect=choose)) as send:
            path = str(Path(tmp)/"input.srt")
            analyze.return_value = video,cues,(result,False),"Needs review"
            self.assertEqual(await jobs.prepare(client,7,"review","movie",path,"A"),path)
            self.assertFalse(jobs.waiting)
            analyze.return_value = video,cues,(result,True),"Good"
            corrected = await jobs.prepare(client,7,"review","movie",path,"A")
            self.assertEqual(repair(Path(corrected).read_bytes())[0],cues)
            self.assertEqual(send.await_count,1)
            self.assertEqual(await jobs.prepare(client,7,"manual","movie",path,"A"),path)

    async def test_skip_cannot_interrupt_upload(self):
        job = {"token":"current","_id":"job"}
        task = MagicMock()
        with patch.object(controls,"Config",NS(OWNER=10)), patch.object(controls,"posts") as posts:
            posts.update_one.return_value.modified_count = 0
            await controls.queue(NS(current_channel=(job,task)),NS(from_user=NS(id=10)),["skip"])
            self.assertEqual(posts.update_one.call_args.args[0]["state"],"processing")
            task.cancel.assert_not_called()

    async def test_daily_owner_totals(self):
        with patch.object(batch.ops,"stats") as stats:
            stats.find_one.return_value = dict(sent=8,synced=2,freed=1_500_000_000,duplicates=3)
            text = await batch.ops.report("2026-12-25")
            for phrase in ("Sent 8","synced 2","1.50 GB","duplicates 3"):
                self.assertIn(phrase,text)

    async def test_personal_cancellation_including_owner(self):
        for caller, other in ((10, 20), (20, 10)):
            with patch.object(channel, "Config", NS(OWNER=10)), patch.object(channel, "settings") as db, \
                    patch.object(channel, "posts") as posts, patch.object(batch, "batches", {}):
                client = NS(channel_range_reviews={caller: 1, other: 2})
                event = asyncio.Event()
                manual = {uid: asyncio.create_task(cleanup.run_manual_mux(uid, event.wait()))
                          for uid in (caller, other)}
                for uid in manual:
                    batch.batches[uid] = NS(direct=False, stage="running", task=asyncio.create_task(event.wait()))
                active = asyncio.create_task(event.wait())
                client.current_channel = ({"approved_by": other, "_id": "vid", "token": "lease"}, active)
                await asyncio.sleep(0)
                await asyncio.gather(cleanup.cancel_manual_muxes(caller),
                                     batch.cancel_direct_batch(caller, any_batch=True),
                                     channel.pause_and_stop_channel_mux(client, caller))
                self.assertIsInstance(await manual[caller], asyncio.CancelledError)
                self.assertFalse(manual[other].done())
                self.assertEqual(list(batch.batches), [other])
                self.assertFalse(batch.batches[other].task.done())
                self.assertFalse(active.done())
                self.assertEqual(client.channel_range_reviews, {other: 2})
                posts.update_one.assert_not_called()
                self.assertEqual(db.update_one.call_args.args[1], {"$addToSet": {"paused_users": caller}})
                await channel.pause_and_stop_channel_mux(client, other)
                self.assertTrue(active.cancelled())
                self.assertEqual(posts.update_one.call_args.args[0],
                                 {"_id": "vid", "token": "lease", "state": "processing"})
                await channel.set_channel_enabled(client, caller, True)
                self.assertEqual(db.update_one.call_args.args[1]["$pull"], {"paused_users": caller})
                event.set()
                await asyncio.gather(manual[other], batch.batches[other].task)

    def test_claim_excludes_paused_users_after_restart(self):
        with patch.object(channel, "Config", NS(OWNER=10)), patch.object(channel, "settings") as db, \
                patch.object(channel, "posts") as posts:
            posts.find_one_and_update.return_value = None
            for paused in ([20], [10, 20], []):
                db.find_one.return_value = {"paused_users": paused}
                channel.claim_job()
                query = posts.find_one_and_update.call_args.args[0]["approved_by"]
                self.assertEqual(query["$nin"], paused)
                self.assertEqual(bool(query.get("$exists")), 10 in paused)

    def test_bounded_speed_samples(self):
        from helpers import cine_speed
        with patch.dict(cine_speed.samples, {}, clear=True), patch.object(cine_speed, "monotonic",
                                                                        side_effect=[0, 3, 5]*21):
            for _ in range(21):
                timer = cine_speed.Timer("Channel mux")
                timer.mark("Stage")
                timer.finish()
            self.assertIn("20 samples · 5.0s/job", cine_speed.report())
            self.assertIn("Stage · 3.0s", cine_speed.report())
            self.assertEqual(channel.POST_UPLOAD_PAUSE, 2)

    def test_paused_view_stops_polling_only_when_all_waiting_are_paused(self):
        with patch.object(channel, "Config", NS(OWNER=10)), patch.object(channel, "settings") as db, \
                patch.object(channel, "posts") as posts:
            db.find_one.return_value = {"paused_users": [10], "range_enabled": True}
            posts.find.return_value = [{"state": "pending", "approved_by": 10}]
            text, active = channel.queue_snapshot(10, show_all=True)
            self.assertIn("Your jobs paused", text)
            self.assertFalse(active)
            posts.find.return_value.append({"state": "pending", "approved_by": 20})
            self.assertTrue(channel.queue_snapshot(20, show_all=True)[1])

    async def test_one_batch_request_and_reuse_only_original(self):
        def message(mid, name):
            return NS(id=mid, empty=False, chat=NS(id=17), video=None,
                      document=NS(file_name=name, file_unique_id=str(mid), file_size=3))
        v, s = message(1, "A.mkv"), message(2, "A.srt")
        client = NS(get_messages=AsyncMock(return_value=[s, v]))
        async def retry(key, operation, *args, **kwargs):
            return await operation(*args, **kwargs)
        async def fetch(client, msg, file_name):
            Path(file_name).write_bytes(b"abc")
            return file_name
        with patch.object(batch, "retry_flood_wait", retry), patch.object(
                batch, "verified_download", AsyncMock(side_effect=fetch)) as download, tempfile.TemporaryDirectory() as tmp:
            args = (client, 17, [1, "A.mkv", "1", 3], [2, "A.srt", "2", 3])
            video, sub = await batch.refresh_pair(*args)
            client.get_messages.assert_awaited_once_with(17, [1, 2])
            self.assertIs(video[0], v)
            cache = {}
            path = Path(await batch.batch_subtitle(client, sub, Path(tmp), cache))
            path.write_bytes(b"xyz")
            await batch.batch_subtitle(client, sub, Path(tmp), cache)
            self.assertEqual(path.read_bytes(), b"abc")
            download.assert_awaited_once()
            s.document.file_unique_id = "changed"
            with self.assertRaises(batch.ReviewRequired):
                await batch.refresh_pair(*args)
            await batch.batch_subtitle(client, sub, Path(tmp), cache)
            self.assertEqual(download.await_count, 2)

    async def test_channel_resume_wakes_idle_worker(self):
        client = NS()
        started, processed = asyncio.Event(), asyncio.Event()
        loop = asyncio.get_running_loop()
        def claim():
            if not started.is_set():
                loop.call_soon_threadsafe(started.set)
                return None
            return ({"approved_by": 42}, {})
        async def process(*args):
            processed.set()
            return True
        with patch.object(channel, "settings"), patch.object(channel, "claim_job", claim), \
                patch.object(channel, "process_job", process):
            worker = asyncio.create_task(channel.channel_mux_worker(client))
            try:
                await asyncio.wait_for(started.wait(), 2)
                await channel.set_channel_enabled(client, 42, True)
                await asyncio.wait_for(processed.wait(), 2)
            finally:
                worker.cancel()
                await asyncio.gather(worker, return_exceptions=True)

class SubtitleRepairs(unittest.IsolatedAsyncioTestCase):
    def test_movie_aliases(self):
        for video, sub in [("310.to.Yuma.2007","310.to.Yuma.2007"),("Flu.2013","the-flu-2013"),
                           ("Guardians_Of_The_Galaxy_Vol2_2017","guardians-of-the-galaxy-vol-2-2017"),
                           ("The.Billionaire.AKA.Top.Secret.2011","the-billionaire-2011"),
                           ("Revolten.2014","white-god-2014")]:
            self.assertEqual(channel.batch_media_key(video+".720p.mkv"),
                             channel.batch_media_key(sub+".Malayalam.srt",True))

    async def test_repair_both_encodes_check_digest(self):
        import io, hashlib
        media = NS(file_name="sacred-games.S01E08.Malayalam.srt",file_size=3,file_unique_id="s")
        msg = NS(id=900,chat=NS(id=-100,username=channel.SOURCE),video=None,document=media,
                 empty=False,has_protected_content=False)
        client = AsyncMock()
        client.get_messages.return_value=[msg]
        row = {"_id":"-100:srt:788:"+hashlib.sha256(b"abc").hexdigest(),
               "mid":900,"subtitle_key":"sacred games:s1e8"}
        videos = {}
        for i,n in enumerate(["Sacred.Games.2018.S01E08.720p.mkv","Sacred.Games.S01E08.1080p.mkv"]):
            videos[i] = dict(message_id=i,name=n,subtitle=False,state="pending",key=channel.batch_media_key(n))
        with patch.object(channel,"SUBTITLE_EXTENSIONS",{"srt"}), patch.object(channel,"Database") as db, patch.object(
                channel,"load_title_aliases",return_value={}), patch.object(channel,"existing_video",return_value=None):
            ledger = db.mergebot.msone_imports
            ledger.find.return_value = [row]
            for data, count in [(b"bad",0),(b"abc",2)]:
                client.download_media.return_value = io.BytesIO(data)
                posts = dict(videos)
                await channel.include_repairs(client,-100,posts,{})
                pairs,_ = channel.match_range(posts.values())
                self.assertEqual(len(pairs),count)
            ledger.find.return_value = [row,dict(row,mid=901)]
            posts = dict(videos)
            await channel.include_repairs(client,-100,posts,{})
            self.assertEqual(len(posts),2)


class ReviewFeatures(unittest.IsolatedAsyncioTestCase):
    def test_season_and_alias(self):
        videos = {i:dict(name=f"Sacred.Games.S01E0{i}.720p.mkv") for i in range(1,7)}
        subs = {10+i:dict(name=f"Alternate.S01E0{i}.Malayalam.srt") for i in range(1,7)}
        subs[17] = dict(subs[14])
        subs[15]["name"] = "Alternate.S02E05.srt"
        subs[16]["name"] = "Alternate.S01E06.Extended.srt"
        review = channel.Review(1,17,1,videos,subs,{3:11},{},[],screen="subs",video=1)
        review.prepare(channel.direct_mux, {("series","alternate"):"sacred games"})
        self.assertEqual(review.listing()[1], {11})
        self.assertEqual(review.move(("filter_episode",0,0,0)).listing()[0], [11])
        check = review.move(("check",0,1,11))
        self.assertEqual(check.series_pairs(), {1:11,2:12})
        confirm = check.move(("series_review",0,1,11))
        self.assertEqual(confirm.selected, {3:11})
        self.assertIn("Pair 2", confirm.render()[0])
        result = confirm.move(("apply_series",0,1,11))
        self.assertEqual(result.selected, {1:11,2:12,3:11})
        self.assertEqual(result.manual, {1,2})
        self.assertFalse(review.move(("check",0,1,12)).series_pairs())

    async def test_reply_scoped_to_user_and_prompt(self):
        client = NS()
        msg = NS(chat=NS(id=7),from_user=NS(id=7),reply_to_message_id=42,
                 text="Movie",reply_text=AsyncMock(),stop_propagation=MagicMock())
        review = channel.Review(1,2,1,{1:dict(name="Movie")},{},{},{},[],screen="missing",prompt=(42,"search"))
        reviews = channel.range_reviews(client)
        reviews[7] = review
        send = AsyncMock(return_value=NS(id=56))
        with patch.dict(sys.modules,{"plugins.batch_subtitles":batch}), patch.dict(batch.batches,{},clear=True), \
             patch.object(channel,"can_select_range",return_value=True),patch.object(channel,"paced_send",send):
            msg.from_user.id = 8
            await channel.handle_review_input(client,msg)
            send.assert_not_awaited()
            msg.from_user.id = 7
            await channel.handle_review_input(client,msg)
            self.assertEqual(reviews[7].query,"Movie")
            await channel.handle_review_input(client,msg)
            send.assert_awaited_once()
            review.private = True
            state = NS(stage="pairing",direct=False,review=review,control=40)
            batch.batches[7] = state
            await channel.handle_review_input(client,msg)
            self.assertEqual((state.control,state.stage,state.review.prompt),(56,"pairing",()))


class SubtitleCatalogTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.video = dict(name="Sut.AKA.Milk.2008.TURKISH.720p.WEB-DL.x264.mkv", item="video")
        self.review = channel.Review(0, 0, 0, {12:self.video}, {}, {}, {}, [],
                                     private=True, screen="subs", video=12)
        self.review.prepare(channel.direct_mux, {})
        self.post = dict(name="Milk.2008.DVDRip.Msone.srt", message_id=12, chat_id=-10022,
                         file_unique_id="abc", file_size=23000, state="pending", subtitle=True)
        self.media = NS(file_name=self.post["name"], file_unique_id="abc", file_size=23000)
        self.msg = NS(document=self.media, video=None, empty=False, id=12,
                      chat=NS(id=-10022, username=channel.SOURCE))

    def test_milk_search_and_review(self):
        rev = self.review.expanded([self.post], channel.direct_mux, {}, "indexed")
        for term in ["Milk","milk 2008","2008 MILK","Sut","Mlik","Milk_2008"]:
            with self.subTest(term=term):
                self.assertEqual(rev.answer("global",term).listing(), ([-12],{-12}))
        self.assertIn("Verify timing", rev.render()[0])
        self.assertEqual(rev.move(("filter_title",0,0,0)).listing()[0], [-12])
        self.assertEqual(rev.find_missing().found, {12})
        self.assertFalse(rev.selected)
        self.assertEqual(rev.move(("confirm",0,12,-12)).selected, {12:-12})
        self.assertFalse(self.review.subtitles)
        other = self.review.expanded([{**self.post,"name":"Milk.2019.srt"}],channel.direct_mux,{},"")
        self.assertFalse(other.find_missing().found)
        self.assertFalse(other.answer("global","milk 2008").listing()[0])

    async def test_resolve_and_restore_same_number(self):
        rev = self.review.expanded([self.post],channel.direct_mux,{},"")
        pairs = rev.move(("confirm",0,12,-12)).pairs
        client = NS(get_messages=AsyncMock(return_value=self.msg))
        with patch.object(batch,"retry_flood_wait",AsyncMock(return_value=[self.msg])):
            resolved = await batch.resolve_pairs(client,pairs)
            stored = batch.fingerprint(resolved[0][2])
            self.assertEqual(stored[-1],-10022)
            self.assertEqual((await batch.refresh_item(client,7,stored,True))[0],self.msg)
            self.media.file_unique_id = "edited"
            with self.assertRaises(batch.ReviewRequired):
                await batch.resolve_pairs(client,pairs)

    async def test_attach_link_and_document(self):
        client = NS(get_chat=AsyncMock(return_value=self.msg.chat),get_messages=AsyncMock(return_value=self.msg))
        msg = NS(chat=NS(id=7),from_user=NS(id=7),text="https://t.me/trymoviesgsllery/12",id=80)
        with patch.object(channel,"SUBTITLE_EXTENSIONS",{"srt"}), patch.object(channel,"load_title_aliases",return_value={}):
            review = await channel.attach_subtitle(client,msg,self.review)
            self.assertEqual((review.screen,review.subtitle,review.selected),("check",-12,{}))
            msg.text = "https://t.me/c/333/12"
            with self.assertRaises(ValueError):
                await channel.attach_subtitle(client,msg,self.review)
            msg.document = self.media
            direct = await channel.attach_subtitle(client,msg,self.review)
            self.assertEqual(direct.subtitles[80]["item"][0],msg)
            self.review.private = False
            direct = await channel.attach_subtitle(client,msg,self.review)
            self.assertEqual(direct.subtitles[-80]["chat_id"],7)

    async def test_index_resume_and_incremental(self):
        mod = channel.subtitle_catalog
        offsets = []
        async def history(chat, offset_id, limit):
            offsets.append(offset_id)
            if not offset_id:
                yield self.msg
        reader = NS(get_chat=AsyncMock(return_value=self.msg.chat),get_chat_history=history)
        db = MagicMock()
        db.find_one.return_value = {}
        with patch.object(mod,"checkpoints",db), patch.object(mod,"save") as save, \
                patch.object(mod.asyncio,"sleep",AsyncMock()):
            await mod.scan(reader,channel.SOURCE,lambda m:self.post)
            self.assertEqual(offsets,[0,12])
            self.assertEqual(save.call_args_list[0].args[0],[self.post])
            db.find_one.return_value = db.update_one.call_args.args[1]["$set"]
            self.assertEqual(db.find_one.return_value["latest"],12)
            await mod.scan(reader,channel.SOURCE,lambda m:self.post)
            self.assertEqual(save.call_args.args[0],[])
            db.find_one.return_value = {"offset":12,"high":12}
            await mod.scan(reader,channel.SOURCE,lambda m:self.post)
            self.assertEqual(offsets[-1],12)

    async def test_forward_uses_single_pending_prompt(self):
        import time
        review = self.review
        review.prompt = (90, "attach", time.monotonic()+120)
        msg = NS(id=93, chat=NS(id=7), from_user=NS(id=7), document=self.media, text=None,
                 reply_to_message_id=None, stop_propagation=MagicMock(), reply_text=AsyncMock())
        state = NS(stage="pairing",direct=False,review=review,control=20)
        client = NS()
        with patch.dict(sys.modules,{"plugins.batch_subtitles":batch}), patch.dict(batch.batches,{7:state}), \
             patch.object(channel,"can_select_range",return_value=True), \
             patch.object(channel,"SUBTITLE_EXTENSIONS",{"srt"}), patch.object(channel,"load_title_aliases",return_value={}), \
             patch.object(channel,"paced_send",AsyncMock(return_value=NS(id=100))):
            channel.range_reviews(client)[7] = NS(prompt=review.prompt)
            await channel.handle_review_input(client,msg)
            msg.stop_propagation.assert_not_called()
            channel.range_reviews(client).clear()
            await channel.handle_review_input(client,msg)
            self.assertEqual(state.control,100)
            self.assertEqual((state.review.screen,state.review.subtitle),("check",93))
            self.assertEqual(state.review.selected,{})

    async def test_search_combined_and_missing(self):
        client = NS(get_chat=AsyncMock(return_value=self.msg.chat), cb_index_status="Indexed")
        mod = channel.subtitle_catalog
        with patch.object(mod,"start"), patch.object(mod,"snapshot",return_value=[self.post]), \
             patch.object(channel,"load_title_aliases",return_value={}):
            rev = await channel.review_move(client,self.review,("find",0,0,0))
            self.assertEqual(rev.listing()[0],[12])
            subs = await channel.review_move(client,rev,("subs",0,12,0))
            self.assertEqual(subs.answer("global","Milk").listing()[0],[-12])
            self.assertEqual(subs.move(("filter_best",0,0,0)).listing()[0],[-12])
            self.assertEqual(subs.selected,{})


class DurationRecovery(unittest.IsolatedAsyncioTestCase):
    def test_retry_range_only(self):
        settings, posts = MagicMock(), MagicMock()
        settings.find_one.return_value = dict(start=4400, end=4500, chat_id=-4)
        posts.update_many.return_value.modified_count = 5
        with patch.object(channel, "Config", NS(OWNER=7)), patch.object(channel, "posts", posts), \
             patch.object(channel, "settings", settings):
            self.assertIn("Only", channel.retry_failed_range(9))
            posts.update_many.assert_not_called()
            self.assertIn("Requeued 5", channel.retry_failed_range(7))
            filt, update = posts.update_many.call_args.args
            self.assertEqual((filt["state"], filt["approved_by"], filt["chat_id"]), ("failed",7,-4))
            self.assertEqual(filt["range_video_message_id"], {"$gte":4400,"$lte":4500})
            self.assertEqual(update["$set"], {"state":"pending","attempts":0})
            settings.find_one.return_value = None
            self.assertIn("No selected", channel.retry_failed_range(7))
            posts.update_many.assert_called_once()

    async def test_real_packet_recovery(self):
        with tempfile.TemporaryDirectory() as folder:
            src, dst, sub = [Path(folder)/x for x in ("a.mkv","b.mkv","test.srt")]
            subprocess.run(["ffmpeg","-v","error","-f","lavfi","-i","testsrc2=size=96x64:rate=25",
                            "-f","lavfi","-i","sine=frequency=350","-t","4","-c:v","libx264",
                            "-threads","1","-c:a","aac",str(src)],check=True)
            sub.write_text("1\n00:00:01,000 --> 00:00:09,000\nTest\n")
            original = await integrity.probe_media(src)
            args = list(map(str,[src,sub]))
            with patch.dict(sys.modules, {"helpers.subtitle_preview":preview_module}):
                await muxer.MergeSubNew(*args,7,args,output_path=dst)
                metadata = await integrity.probe_media(dst)
                self.assertGreater(integrity.subtitle_overrun(metadata, 4),4)
                original["streams"][0]["duration"] = "100.0"
                await integrity.validate_mux(src,dst,original,expected_subtitles=["subrip"])
                calls = []
                async def fail_once(*cmd, **options):
                    calls.append(cmd)
                    if len(calls)==1:
                        raise preview_module.MissingPacketTimestamp("Non-monotonic DTS")
                    return await preview_module.media_command(*cmd, **options)
                with patch.object(muxer,"media_command",fail_once):
                    await muxer.MergeSubNew(*args,7,args,output_path=dst)
                self.assertIn("-bsf:v:0", calls[-1])
            subprocess.run(["ffmpeg","-v","error","-y","-i",str(src),"-t","1","-c","copy",str(dst)],check=True)
            with self.assertRaisesRegex(integrity.MuxIntegrityError, "delta"):
                await integrity.validate_mux(src,dst,original,minimum_ratio=0)

    async def test_changed_pts_or_hash_rejected(self):
        with patch.object(integrity, "packet_times", AsyncMock(side_effect=[([0,1,2],3),([0,1.2,2],3)])):
            with self.assertRaisesRegex(integrity.MuxIntegrityError, "timestamps"):
                await integrity.verify_timeline("a","b","delta")
        with patch.object(integrity, "media_command", AsyncMock(side_effect=[b"one",b"two"])):
            with self.assertRaisesRegex(integrity.MuxIntegrityError, "packets changed"):
                await integrity.check_payloads("a","b",None,True)
