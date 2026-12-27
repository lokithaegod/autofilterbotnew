import sys
import unittest
from unittest.mock import MagicMock, patch

from helpers.mux_caption import mux_caption
from helpers.output_name import suggested_name

with patch.dict(sys.modules, {name: MagicMock() for name in (
    "PIL", "pyrogram.errors", "config", "helpers.database", "helpers.mux_integrity",
)}):
    from helpers.destination import matches
    from helpers.direct_mux import media_key


class ReleasePrefixTests(unittest.TestCase):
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
