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

    def test_search_and_back(self):
        listing = click(self.review, "🔧").answer("search", "movie 9")
        self.assertEqual(listing.listing()[0], [9])
        subs = click(listing, "1.")
        self.assertEqual(subs.query, "")
        subs.subtitles[10]["name"] = "മലയാളം.S01E05.srt"
        subs.subtitles[11]["name"] = "മലയാളം.S01E050.srt"
        filtered = subs.answer("search", "മലയാളം s1e5")
        self.assertEqual(filtered.listing()[0], [10])
        self.assertEqual(click(filtered, "‹ Back to videos").query, "movie 9")
        self.assertIn("No results", click(filtered, "Unpaired").render()[0])
        self.assertEqual(len(click(filtered, "Show all").listing()[0]), 10)
        with self.assertRaises(ValueError):
            filtered.answer("search", "  ")

    def test_jump_and_first_last(self):
        self.review.videos.update({i: {"name": f"Movie {i}"} for i in range(10,241)})
        listing = click(self.review, "🔧").answer("search", "movie")
        page = listing.answer("jump", "23")
        self.assertEqual(page.page, 22)
        self.assertNotEqual(page.token, listing.token)
        self.assertEqual(click(page, "Last").page, 39)
        self.assertEqual(click(page, "« First").page, 0)
        for value in ("0","41","-2",""):
            with self.assertRaises(ValueError):
                page.answer("jump", value)

    def test_filters_and_ranked_choices(self):
        from helpers.channel_review import Info
        info = Info("movie", "2012", "2012", source="webdl")
        self.review.info[False, 1] = info
        for i in range(10,17):
            self.review.info[True, i] = Info("movie", "2012", "2012")
        self.review.info[True, 17] = info
        self.review.info[True, 18] = Info("movie", "2013", "2013")
        self.review.info[True, 19] = Info("movie", "s1e5")
        subs = click(click(self.review, "🔧"), "1.")
        ids, stars = subs.listing()
        self.assertEqual(ids[0], 17)
        self.assertEqual(len(stars), 5)
        self.assertEqual(click(subs, "Series").listing()[0], [19])
        self.assertEqual(len(click(subs, "Movies").listing()[0]), 9)
        self.assertEqual(len(click(subs, "Same title").listing()[0]), 10)
        self.assertEqual(len(click(subs, "Same year").listing()[0]), 8)
        self.assertNotIn(10, click(subs, "Unpaired").listing()[0])
        self.assertEqual(click(subs, "Show all").listing()[0], list(range(10,20)))
