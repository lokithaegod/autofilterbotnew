import unittest
from unittest.mock import MagicMock, patch
from helpers import store_phono as ph
from helpers.store_search import request, parse
from helpers.store_selection import select
from test_store_search import message


class Latest(unittest.TestCase):
    def test_cards(self):
        self.assertEqual(ph.card("movie","Film Film Added 7.1 2026")["name"],"Film")
        self.assertEqual(ph.card("asian","Good Partner Season 02 Episode 11 Added 8.4 2024")["name"],"Good Partner")
        self.assertEqual(ph.card("series","Show S01E01-E02 all qualities added 8.1 2026")["name"],"Show")
        for bad in ("Anime Added 2024","No Year","/start Added 2025","https://example.org Added 2026"):
            with self.assertRaises(ValueError):
                ph.card("movie",bad)

    def test_refresh(self):
        db = MagicMock()
        db.find_one.return_value = {}
        with patch.object(ph,"latest",side_effect=[{},{"a":"Show S01E02 added 7.1 2026"},{"b":"Show S01E02 added 7.1 2026"}]):
            data = ph.refresh(db,100)
        self.assertEqual(len(data["pending"]),1)
        db.find_one.return_value = dict(data,pending=[])
        with patch.object(ph,"latest",side_effect=[OSError(),{"a":"Show S01E02 added 7.9 2026"},{"b":"Show S01E03 added 7.1 2026"}]):
            data2 = ph.refresh(db,4000)
        self.assertEqual(len(data2["pending"]),1)
        self.assertNotEqual(data["pending"],data2["pending"])
        self.assertEqual(data2["next_scan"],4600)

    def test_languages(self):
        db = MagicMock()
        db.find_one.return_value = dict(next_scan=10**12,pending=[ph.card("movie","Dridam Added 2026")])
        db.distinct.return_value = []
        self.assertEqual(ph.take(db,{})[0]["original"],"zz")
        db.distinct.return_value = ["ml"]
        self.assertEqual(ph.take(db,{})[0]["original"],"ml")
        p = request(["movie","zz","2026","Dridam"])
        m = message("Dridam.2026.720p.French.ESub.mkv")
        self.assertIsNone(parse(p,m))
        p["all_audio"] = True
        p["rows"] = [parse(p,m)]
        self.assertEqual(len(select(p)),1)
        self.assertIsNone(parse(p,message("Dridam.2026.720p.French.mkv")))
        self.assertIsNone(parse(p,message("Dridam.2025.720p.French.ESub.mkv")))

    def test_denied(self):
        from urllib.error import HTTPError
        db = MagicMock()
        db.find_one.return_value = {}
        with patch.object(ph,"latest",side_effect=[HTTPError("url",403,"Forbidden",{},None) for _ in range(3)]):
            data = ph.refresh(db,100)
        self.assertEqual(data["next_scan"],3700)
        self.assertEqual(data["summary"].count("HTTP 403"),3)
        self.assertIn("/storelist saved",data["summary"])
        db.find_one.return_value = dict(pending=[ph.card("movie","Example Added 2026")])
        with patch.object(ph,"latest",side_effect=[HTTPError("url",403,"Forbidden",{},None),{},{}]):
            data = ph.refresh(db,200)
        self.assertEqual(len(data["pending"]),1)
        self.assertNotIn("/storelist saved",data["summary"])
