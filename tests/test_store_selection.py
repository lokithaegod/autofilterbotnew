import unittest
from helpers.store_selection import select, MB


def row(size, q=720, audio="en", **kw):
    return dict(name=f"film.{audio}.{q}p.{size}.mkv", size=size*MB, quality=q,
                audio=audio.split(), subtitle_filter=True, **kw)


def plan(*rows):
    return dict(kind="movie", original="en", rows=list(rows))


class Selection(unittest.TestCase):
    def test_gap_and_cap(self):
        result = select(plan(*(row(n) for n in [700,750,800,900,1000,1100])))
        self.assertEqual([r["size"]//MB for r in result], [1100,1000,900,800])

    def test_non_greedy(self):
        self.assertEqual(len(select(plan(row(700),row(750,kbps=9999),row(800)))),2)

    def test_audio(self):
        rows = [row(n, audio=a) for n in range(500,1100,100) for a in ("ta","hi","en")]
        self.assertEqual(len(select(plan(*rows))),10)

    def test_dual(self):
        self.assertEqual(len(select(plan(row(700,audio="en ta"),row(705,audio="ta")))),1)

    def test_fallback(self):
        self.assertEqual(len(select(plan(row(500,480),row(900),row(600,480,"ta"),row(300,360)))),2)

    def test_episodes(self):
        p = plan(row(500, episode="S01E02"),row(500,episode="S01E01"))
        p["kind"]="drama"
        p["rows"][0]["name"]="second.mkv"
        self.assertEqual([r["episode"] for r in select(p)],["S01E01","S01E02"])

    def test_filters(self):
        self.assertFalse(select(plan(dict(row(800),subtitle_filter=False),dict(row(900),name="sub.zip"))))
        with self.assertRaises(ValueError):
            select(dict(plan(row(500)),kind="anime"))

    def test_replay(self):
        self.assertFalse(select(plan(row(700),row(750)), [row(700)]))

    def test_rank(self):
        self.assertEqual(select(plan(row(700,kbps=3000),row(750,kbps=1000))),[row(700,kbps=3000)])

    def test_rounded_labels(self):
        from helpers.store_selection import match
        r = dict(row(900), display="900.21 MB")
        self.assertTrue(match(r,r["name"],900211111))
        self.assertFalse(match(r,r["name"],900231111))
        self.assertFalse(match(r,"other.mkv",900211111))
