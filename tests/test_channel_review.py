import unittest

from helpers.channel_review import Review


def click(review, prefix):
    text, rows = review.render()
    for row in rows:
        for label, data in row:
            if label.startswith(prefix):
                return review.move(review.actions[int(data.split(":")[-1])])
    raise AssertionError((prefix, text, rows))


class ReviewTests(unittest.TestCase):
    def setUp(self):
        videos = {i: {"name": f"Movie {i}.mp4", "message_id": i} for i in range(10)}
        subs = {i: {"name": f"Subtitle {i}.srt", "message_id": i} for i in range(10, 20)}
        self.review = Review(1, 100, 1, videos, subs, {0: 10}, {}, ["Already delivered"])

    def test_manual_pair_and_replace(self):
        listing = click(self.review, "🔧")
        choose = click(listing, "1.")
        check = click(click(choose, "Next"), "2.")
        self.assertIn("Subtitle 17.srt", check.render()[0])
        self.assertEqual(check.selected, {0: 10})
        updated = click(check, "✅ Confirm")
        self.assertEqual(updated.selected, {0: 10, 1: 17})
        matched = click(updated, "📋")
        updated = click(click(click(matched, "2."), "3."), "✅ Confirm")
        self.assertEqual(updated.selected, {0: 10, 1: 12})
        self.assertEqual(len(updated.pairs), 2)
        self.assertNotEqual(self.review.token, updated.token)

    def test_empty_and_pagination(self):
        self.review.selected.clear()
        self.assertNotIn("Approve", str(self.review.render()[1]))
        page = click(click(self.review, "🔧"), "Next")
        self.assertIn("Movie 6.mp4", page.render()[0])
        self.assertIn("Movie 0.mp4", click(page, "‹ Previous").render()[0])
        self.review.subtitles.clear()
        self.assertIn("No usable", click(click(self.review, "🔧"), "1.").render()[0])

    def test_callback_size_and_skips(self):
        page = click(self.review, "Skipped")
        self.assertIn("Already delivered", page.render()[0])
        for row in page.render()[1]:
            for _, data in row:
                self.assertLessEqual(len(data.encode()), 64)
