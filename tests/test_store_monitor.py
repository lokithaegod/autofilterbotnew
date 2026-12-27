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
