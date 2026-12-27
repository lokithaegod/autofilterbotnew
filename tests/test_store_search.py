import unittest
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, patch

from helpers.store_search import request, parse, search
from helpers.store_selection import select


def message(name="Dridam.2026.720p.MULTI.mkv", caption="", mid=3):
    return NS(id=mid, from_user=NS(id=9), outgoing=False, has_protected_content=False,
              document=NS(file_name=name, file_unique_id=str(mid), file_size=800000000),
              caption=caption, text="", reply_markup=None)


class Search(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.plan = request(["movie", "ml", "2026", "Dridam"])

    def test_multi_spacing(self):
        row = parse(self.plan, message())
        self.assertEqual(row["audio"], ["multi"])
        self.assertFalse(row["subtitle_filter"])
        self.plan["rows"] = [dict(row, size=row["size"]+i*50000000) for i in range(12)]
        rows = select(self.plan)
        self.assertEqual(len(rows), 4)
        self.assertTrue(all(a["size"]-b["size"] >= 100000000 for a,b in zip(rows, rows[1:])))

    def test_caption(self):
        name = "Dridam.2026.1080p.WEBRip.mkv"
        for lang in ("Tamil", "Malayalam"):
            row = parse(self.plan, message(name, "🔊 Hindi, "+lang+"\n💬 ESUB"))
            self.assertTrue(row["subtitle_filter"])
        for text in ("🔊 Hindi\nESUB", "🔊 Tamil\nSUB", "English subtitles"):
            self.assertIsNone(parse(self.plan, message(name, text)))

    def test_identity(self):
        for name in ("Other.2026.720p.multi.mkv", "Dridam.2025.720p.multi.mkv",
                     "Dridam.2026.720p.multi.zip","Dridam.2026.S01E02.720p.multi.mkv"):
            self.assertIsNone(parse(self.plan, message(name)))
        msg = message()
        msg.has_protected_content = True
        self.assertIsNone(parse(self.plan, msg))

    def test_series(self):
        self.plan["kind"] = "drama"
        item = parse(self.plan, message("Dridam.2026.S01E02.1080p.Multi.mkv"))
        self.assertEqual(item["episode"], "S01E02")

    @patch("helpers.store_search.asyncio.sleep", new_callable=AsyncMock)
    async def test_pages_and_gate(self, sleep):
        reader = AsyncMock()
        reader.get_users.return_value = NS(is_bot=True,id=9)
        reader.get_me.return_value = NS(id=20)
        reader.send_message.return_value = NS(id=1)
        reader.request_callback_answer.return_value = NS(message="Sending file")
        def page(key, more=False):
            m = message(mid=2)
            m.document = m.video = None
            keys = [NS(text="[834 MB] Dridam 2026 720p MULTI", callback_data=key)]
            if more:
                keys.append(NS(text="NEXT [1/2] ➡",callback_data="next"))
            m.reply_markup = NS(inline_keyboard=[keys])
            return m
        pages = iter([page("a",True),page("a"),message(),page("b"),message(),message(mid=4)])
        async def history(*args, **kwargs):
            yield next(pages)
        reader.get_chat_history = history
        await search(reader,self.plan,AsyncMock())
        self.assertEqual([c.args[2] for c in reader.request_callback_answer.await_args_list],
                         ["a","next","b"])
        self.assertEqual(len(self.plan["rows"]),2)
        gate = page("a")
        gate.text = "Join channel"
        pages = iter([gate])
        with self.assertRaisesRegex(ValueError,"Access prompt"):
            await search(reader,self.plan,AsyncMock())
        self.assertEqual(reader.request_callback_answer.await_count,3)
