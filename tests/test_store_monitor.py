import unittest
from unittest.mock import AsyncMock, MagicMock, patch
from helpers.store_monitor import check


class Monitor(unittest.IsolatedAsyncioTestCase):
    async def test_first_and_second_scan(self):
        db = MagicMock()
        client = AsyncMock()
        cards = {"https://phonofilm.cc/content/example":"Example S01E01"}
        db.find_one.return_value = None
        with patch("helpers.store_monitor.latest", return_value=cards):
            await check(db, client, 12)
            client.send_document.assert_awaited_once()
            self.assertEqual(client.send_document.await_args.args[0], 12)
            db.find_one.return_value = {"cards":list(cards.items())}
            await check(db, client, 12)
            client.send_document.assert_awaited_once()

    async def test_unavailable(self):
        db = MagicMock()
        client = AsyncMock()
        with patch("helpers.store_monitor.latest", side_effect=TimeoutError):
            result = await check(db, client, 12)
            self.assertIn("unavailable", result)
            db.replace_one.assert_not_called()
            client.send_document.assert_not_called()

    async def test_recent_movie_promoted_even_on_full_report(self):
        db = MagicMock()
        client = AsyncMock()
        old = "https://phonofilm.cc/content/old"
        new = "https://phonofilm.cc/content/new"
        db.find_one.return_value = {"cards":[[old,"Old 2025"]]}
        with patch("helpers.store_monitor.latest",return_value={old:"Old 2025",new:"New 1990"}):
            await check(db,client,12,True)
        doc = client.send_document.await_args.args[1].getvalue().decode()
        self.assertLess(doc.index("New 1990"),doc.index("Old 2025"))
        self.assertEqual(db.update_many.call_args.args[0]["url"]["$in"],[new])
