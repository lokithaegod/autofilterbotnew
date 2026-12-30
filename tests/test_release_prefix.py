import sys
import unittest
from unittest.mock import MagicMock, patch

from helpers.mux_caption import mux_caption
from helpers.output_name import suggested_name

with patch.dict(sys.modules, {name: MagicMock() for name in (
    "PIL", "pyrogram.errors", "config", "helpers.database", "helpers.mux_integrity",
)}):
    from helpers.destination import matches
    from helpers.direct_mux import media_key, subtitle_candidates


class ReleasePrefixTests(unittest.TestCase):
    def test_one_piece_site_tag(self):
        from helpers.output_name import clean_site_tag, output_name
        from helpers.channel_review import Review
        raw = "001 One Piece [720p] [Dual] [T4TSA.cc].mkv"
        expected = "@Cine_budd_y.001.One.Piece.[720p].[Dual].mkv"
        self.assertEqual(clean_site_tag(raw), "001 One Piece [720p] [Dual].mkv")
        for tag in ("[T4TSA.cc]", "[t4tsa.CC]", "T4TSA.cc", "(@T4TSA.cc)"):
            self.assertEqual(suggested_name(raw.replace("[T4TSA.cc]", tag)), expected)
        self.assertEqual(output_name(expected.replace(".mkv", ".[T4TSA.cc].mkv")), expected)
        self.assertEqual(suggested_name(expected), expected)
        self.assertNotIn("T4TSA", mux_caption(suggested_name(raw)))
        self.assertEqual(clean_site_tag("MyT4TSA.ccX.mkv"), "MyT4TSA.ccX.mkv")
        review = Review(0, 0, 0, {1: {"name": raw}}, {2: {"name": "001.srt"}},
                        {}, {}, [], private=True)
        text, rows = review.move(("missing", 0, 0, 0)).render()
        self.assertNotIn("T4TSA", text + str(rows))
        self.assertEqual(review.videos[1]["name"], raw)

    def test_filename_and_caption(self):
        for prefix in ("TEAM.GOAT.", "TEAM_GOAT_", "Team Goat ", "@team-goat-", "TeamGoat."):
            name = suggested_name("@Cine_budd_y." + prefix + "മലയാളം.Home.Alone.1990.mkv")
            self.assertEqual(name, "@Cine_budd_y.മലയാളം.Home.Alone.1990.mkv")
            self.assertEqual(mux_caption(name), name + "\n\n(Malayalam subtitle ✅)")
            self.assertEqual(suggested_name(name), name)
        self.assertEqual(suggested_name("TEAM_GOAT_മലയാളം_ഷോൺ_ഓഫ്_ദി_ഡെഡ്_2004_720p.mkv"),
                         "@Cine_budd_y.മലയാളം.ഷോൺ.ഓഫ്.ദി.ഡെഡ്.2004.720p.mkv")

    def test_real_titles(self):
        for title in ("GOAT.2026", "Team.Goat.1990", "The.Team.Goat.Story.2004", "Team.Goats.2001"):
            self.assertEqual(suggested_name(title + ".mkv"), "@Cine_budd_y." + title + ".mkv")

    def test_old_uploads_and_new_names(self):
        old = "@Cine_budd_y.TEAM.GOAT.മലയാളം.Home.Alone.1990.mkv"
        new = suggested_name(old)
        self.assertTrue(matches(old, 700000000, new, 710000000))
        self.assertFalse(matches(old, 700000000, new, 710000001))
        self.assertFalse(matches(old, 700000000, new.replace("Home", "Other"), 700000000))
        self.assertFalse(matches(old, 700000000, new.replace("1990", "2001"), 700000000))
        self.assertEqual(media_key("TEAM.GOAT.Series.S01E01.mkv"),
                         media_key("Series.S01E01.srt", subtitle=True))

    def test_channel_filenames_and_old_posts(self):
        for prefix, title in (
            ("@RickyChannel_", "The.House.of.the.End.Times.2013.BluRay.720p"),
            ("@Cinema.Company.", "Marathon.2005.Korean.HDRip"),
            ("@CC_Links_@Movie_Links_", "Wanted.2008.1080p.BrRip.x264"),
            ("ടീം.GOAT.@WMR.Movie.Mirror.", "Pawn.2020.720p"),
            ("@M.@Cinema_Links.@CC.", "Vincenzo.S01E03.720p"),
            ("@Other_Group.", "Home.Alone.1990"),
            ("CC.MovieLinks.Cinema.Company.", "Marathon.2005"),
        ):
            old = "@Cine_budd_y." + prefix + title + ".mkv"
            new = "@Cine_budd_y." + title + ".mkv"
            with self.subTest(old=old):
                self.assertEqual(suggested_name(old), new)
                self.assertEqual(suggested_name(new), new)
                self.assertEqual(mux_caption(new), new + "\n\n(Malayalam subtitle ✅)")
                self.assertEqual(media_key(old), media_key(title + ".srt", subtitle=True))
                self.assertTrue(matches(old, 700000000, new, 710000000))
                self.assertFalse(matches(old, 700000000, new, 710000001))

    def test_embedded_tags_and_title_words(self):
        for source in ("Wanted.@NewChannel.2008", "Wanted.2008.[@CC]", "Wanted.2008.Movie.Mirror"):
            self.assertEqual(suggested_name(source + ".mkv"), "@Cine_budd_y.Wanted.2008.mkv")
        for title in ("Cinema.Paradiso.1988", "M.1931", "Movie.Mirror.2001", "Company.2002"):
            self.assertEqual(suggested_name(title + ".mkv"), "@Cine_budd_y." + title + ".mkv")

    def test_unknown_handle_does_not_swallow_title(self):
        old = "@Cine_budd_y_@OtherChannel_The_Village_2004_720p.mkv"
        self.assertEqual(suggested_name(old), "@Cine_budd_y.The.Village.2004.720p.mkv")
        self.assertEqual(media_key(old), "the village:2004")

    def test_dramaost_episode_names(self):
        for number in range(3, 7):
            episode = f"E{number:02}.The.King.Of.Pigs.2022.720p.WEB-DL.mkv"
            expected = "@Cine_budd_y." + episode
            for prefix in ("@Cine_budd_y.DramaOST.", "dramaost_", "@DramaOST_", "[DramaOST]"):
                name = suggested_name(prefix + episode)
                self.assertEqual(name, expected)
                self.assertEqual(mux_caption(name), expected + "\n\n(Malayalam subtitle ✅)")
        for title in ("DramaOST.2022", "DramaOSTs.E03", "My.DramaOST.Story.2022"):
            self.assertEqual(suggested_name(title + ".mkv"), "@Cine_budd_y." + title + ".mkv")

    def test_forwarded_episode_subtitles(self):
        suffix = "_TeamGoat_Malayalam_srt_©_𝐓𝐄𝐀𝐌_𝐆𝐎𝐀𝐓.srt"
        names = ["S01E09House_of_the_dragon", "S01E11_Little_Women_2022", "S01E12_Little_Women_2022"]
        subs = [(media_key(n + suffix, True), n + suffix, i) for i, n in enumerate(names)]
        for quality in ("720p", "1080p"):
            videos = [f"House_of_the_Dragon_S01E09_{quality}_10bit_WEBRip_2CH_x265_HEVC_PSA.mkv",
                      f"S01E11.Little Women 2022.{quality}.WEB-DL.mkv",
                      f"S01E12.Little Women 2022.{quality}.WEB-DL.mkv"]
            keys = {media_key(v) for v in videos}
            for i, video in enumerate(videos):
                with self.subTest(video=video):
                    self.assertEqual(subtitle_candidates(media_key(video), video, subs, keys), [i])

    def test_credit_cleanup_preserves_conflicts(self):
        video = "Little.Women.2022.S01E11.mkv"
        key = media_key(video)
        for stem in ("S02E11.Little.Women", "S01E12.Little.Women", "S01E11.Little.Women.2019",
                     "S01E11.Other.Show", "S01E11.Little.Women.Extended", "S01E11E12.Little.Women"):
            name = stem + "_Malayalam_srt_©_TEAM_GOAT.srt"
            self.assertEqual(subtitle_candidates(key, video, [(media_key(name, True), name, 1)], {key}), [])
