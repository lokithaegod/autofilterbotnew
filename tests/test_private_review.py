import unittest

from helpers.channel_review import Review


class PrivateReviewTests(unittest.TestCase):
    def test_private_actions(self):
        review = Review(0, 0, 0, {1: {"name": "Video.mkv"}}, {2: {"name": "Sub.srt"}},
                        {}, {}, [], private=True)
        for action in ("missing", "subs", "check", "confirm"):
            text, rows = review.render()
            self.assertIn("Private batch", text)
            self.assertTrue(all(data.startswith("pbpair:") for row in rows for _, data in row))
            review = review.move(next(a for a in review.actions if a[0] == action))
        self.assertEqual(review.selected, {1: 2})
        _, rows = review.render()
        self.assertIn("Continue to preview", str(rows))
        self.assertIn("Add more files", str(rows))
        self.assertNotIn("Approve matched files", str(rows))

    def test_no_subtitles(self):
        review = Review(0, 0, 0, {1: {"name": "Video.mkv"}}, {}, {}, {}, [], private=True)
        text, _ = review.move(("subs", 0, 1, 0)).render()
        self.assertIn("Add more files", text)
