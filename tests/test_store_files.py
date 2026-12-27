from unittest import TestCase, IsolatedAsyncioTestCase
from unittest.mock import MagicMock, AsyncMock
from helpers.store_files import details, read_rows, next_card, restrict, scrape

URL = "https://phonofilm.cc/content/example-12"
TEXT = """Available Downloads
Example.720p.BluRay.mkv
720p
900.21 MB
SUB
EN
1199 kbps
Example.720p.Tamil.mkv
720p 1.23 GB SUB TA
Example.720p.Hindi.mp4
720p 700 MB SUB HI
Example.720p.nosub.mp4
720p 500 MB EN
Download subtitles
Other.720p.mkv
720p 300 MB SUB EN"""


class Listing(TestCase):
    def test_filters(self):
        rows=read_rows(TEXT,"movie","en",720)
        self.assertEqual([r["audio"] for r in rows],[["en"],["ta"]])
        self.assertEqual([r["size"] for r in rows],[900210000,1230000000])
        self.assertEqual(rows[0]["kbps"],1199)
        self.assertFalse(read_rows(TEXT,"movie","en",1080))

    def test_episode(self):
        text="Example.S01E03.mkv\n1080p 810 MB KO"
        self.assertEqual(read_rows(text,"series","ko",1080)[0]["episode"],"S01E03")
        self.assertFalse(read_rows("Season 1 (720p x265)","series","ko",720))

    def test_language(self):
        self.assertEqual(details("Movie 7.8 · 1990\nOriginal language\nEnglish"),("movie",1990,"en"))
        self.assertEqual(details("Movie 7.8 · 1990\nCountry of origin\nUSA")[2],"")
        with self.assertRaises(ValueError):
            details("Anime\nMovie 7.8 · 1990")

    def test_new_before_old(self):
        db=MagicMock()
        db.find_one.return_value={"cards":[[URL,"A 2026"],[URL+"3","B 1990"]],"arrivals":[[URL+"3",123]]}
        fresh,version=next_card(db,10)
        self.assertEqual(fresh,URL+"3")
        db.find.return_value=[dict(url=fresh,version=version,retry=20)]
        self.assertEqual(next_card(db,10)[0],URL)


class Website(IsolatedAsyncioTestCase):
    async def test_ad_request_denied(self):
        route=AsyncMock()
        route.request.url="https://example.org/ads"
        route.request.resource_type="document"
        await restrict(route)
        route.abort.assert_awaited_once()

    async def test_scrape(self):
        page=MagicMock(url=URL)
        page.goto=AsyncMock(return_value=MagicMock(ok=True))
        page.locator.return_value.first.inner_text=AsyncMock(return_value="Example")
        page.locator.return_value.inner_text=AsyncMock(return_value="Movie 8.2 · 2024\nOriginal language English\n"+TEXT)
        page.get_by_role.return_value.click=AsyncMock()
        def locator(label,**kw):
            el=AsyncMock()
            el.count.return_value=int(hasattr(label,"match") and bool(label.match("720p (4)")))
            el.is_visible.return_value=True
            el.or_=MagicMock()
            el.or_.return_value.first.wait_for=AsyncMock()
            return el
        page.get_by_text.side_effect=locator
        plan,year=await scrape(page,URL)
        self.assertEqual(year,2024)
        self.assertEqual(len(plan["rows"]),2)
