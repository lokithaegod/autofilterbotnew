import unittest
from helpers.store_auto import ready_files


class Ready(unittest.TestCase):
    def setUp(self):
        self.row = dict(name="Test.mkv",size=700000000,quality=720,audio=["en"],subtitle_filter=True)
        self.plan = dict(kind="movie",original="en",rows=[self.row])
        self.media = dict(self.row,chat=1,mid=23,uid="one")

    def test_received(self):
        self.assertEqual(ready_files(self.plan,[self.media],[])[0],[self.media])

    def test_wait(self):
        self.assertIsNone(ready_files(self.plan,[],[])[0])
        self.assertIsNone(ready_files(self.plan,[dict(self.media,size=1)],[])[0])

    def test_ambiguous(self):
        self.assertIsNone(ready_files(self.plan,[self.media,dict(self.media,uid="two")],[])[0])

    def test_unconfirmed(self):
        self.assertIsNone(ready_files(self.plan,[self.media],[dict(self.media,state="pending")])[0])

    def test_sent(self):
        self.assertEqual(ready_files(self.plan,[self.media],[dict(self.media,state="sent")])[0],[])

    def test_range_not_automatic(self):
        self.assertIsNone(ready_files(dict(self.plan,series_pattern="example"),[self.media],[])[0])
