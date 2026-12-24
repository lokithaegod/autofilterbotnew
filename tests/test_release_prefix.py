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
