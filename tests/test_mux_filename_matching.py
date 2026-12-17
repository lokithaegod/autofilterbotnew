"""Test the actual pure filename functions without Telegram or database setup."""
import ast
import re
import unicodedata
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

def load():
    namespace = {"re": re, "unicodedata": unicodedata, "Path": Path}
    for file, names in [
        ("helpers/output_name.py", {"MEDIA_SUFFIXES", "RELEASE_DETAILS"}),
        ("helpers/direct_mux.py", {"EPISODE", "YEAR", "MOVIE_TITLE_ALIASES",
            "KNOWN_SUBTITLE_YEARS", "EXTRA_RELEASE_DETAILS", "normalize_title", "media_key"}),
    ]:
        tree = ast.parse((ROOT / file).read_text())
        nodes = [node for node in tree.body if
            (isinstance(node, ast.FunctionDef) and node.name in names) or
            (isinstance(node, ast.Assign) and any(isinstance(t, ast.Name)
                and t.id in names for t in node.targets))]
        exec(compile(ast.Module(body=nodes, type_ignores=[]), file, "exec"), namespace)
    return namespace["media_key"]

key = load()

class FilenameTests(unittest.TestCase):
    def test_matching(self):
        examples = [
            ("The.Body.2012.Spanish.720p.BluRay.mkv", "El.Cuerpo.AKA.The.Body.2012.Msone.srt"),
            ("Auf.der.anderen.Seite.2007.DVDRip.avi", "The.Edge.of.Heaven.Msone (1).srt"),
            ("Pan's.Labyrinth.2006.480p.BluRay.mkv", "Pans.Labyrinth.2006.Msone.srt"),
            ("The.Color.of.Paradise.1999.480p.DVDRemux.mkv", "The.Color.Of.Paradise.Msone.srt"),
            ("How.Much.Further.2006.Spanish.mkv", "Qué.Tan.Lejos.2006.srt"),
            ("@Cine_budd_y.@CC.Run.Lola.Run.1998.720p.mkv", "Lola.Rennt.1998.srt"),
            ("Timecrimes.2007.1080p.mp4", "Los.Cronocrímenes.2007.srt"),
            ("Three.Monkeys.2008.mkv", "Üç.Maymun.2008.srt"),
        ]
        for video, subtitle in examples:
            with self.subTest(video=video):
                self.assertIsNotNone(key(video))
                self.assertEqual(key(video), key(subtitle, True))

    def test_reject_different_years(self):
        self.assertNotEqual(key("The.Body.2012.mkv"), key("The.Body.2019.srt", True))

    def test_episode_protection(self):
        self.assertNotEqual(key("Show.S01E01.mkv"), key("Show.S01E02.srt", True))
        self.assertIsNone(key("Show.S01E01E02.mkv"))

    def test_unknown_missing_year(self):
        self.assertIsNone(key("Unknown.Movie.Msone.srt", True))

if __name__ == "__main__":
    unittest.main()
