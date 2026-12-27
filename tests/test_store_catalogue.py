import unittest
from helpers.store_catalogue import Cards, changes, latest


class Catalogue(unittest.TestCase):
    def test_cards(self):
        p = Cards()
        p.feed('<a href="/content/a-1?x=y"><span>Good Partner</span> S02E11</a>'
               '<a href="https://elsewhere.example/content/fake">bad</a>'
               '<a href="/content/b">Anime</a><a href="/ads">ad</a>')
        self.assertEqual(p.rows, {"https://phonofilm.cc/content/a-1":"Good Partner S02E11"})

    def test_episode(self):
        self.assertEqual(changes({"a":"Show S01E01"}, {"a":"Show S01E02"}), {"a":"Show S01E02"})
        self.assertTrue(changes({"a":"Season 02 Episode 11"}, {"a":"Season 02 Episode 12"}))
        self.assertFalse(changes({"a":"film 7.5"}, {"a":"film 7.6"}))

    def test_category(self):
        with self.assertRaises(ValueError):
            latest("anime")
