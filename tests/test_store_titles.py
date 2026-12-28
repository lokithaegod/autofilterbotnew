import io
from PIL import Image
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, MagicMock, patch

from helpers import store_titles as titles, store_search as search
from helpers.video_thumb import cover
from test_store_flow import plugin
from test_store_search import message


class Titles(unittest.IsolatedAsyncioTestCase):
    async def test_txt(self):
        m = NS(caption="/storelist ml 2026",document=NS(file_name="a.txt",file_size=55),
               download=AsyncMock(return_value=io.BytesIO(b"Dridam\nDRIDAM\n[series] Example\nOlder (2025)")))
        rows,lang,year = await titles.upload(m)
        self.assertEqual([r["name"] for r in rows],["Dridam","Example","Older"])
        self.assertEqual(rows[2]["year"],2025)
        state = dict(owner_list="xyz",position=1,list_lang=lang,names=rows)
        self.assertEqual(titles.current(state)["kind"],"series")
        self.assertIsNone(titles.current(dict(state,position=3)))

    async def test_reply_txt(self):
        file = NS(document=NS(file_name="Malayalam_OTT_2026.TXT",file_size=1000000),
                  download=AsyncMock(return_value=io.BytesIO("Dridam\n[series] Example".encode("utf-8-sig"))))
        m = NS(caption=None,text="/storelist ml 2026",document=None,reply_to_message=file)
        rows,lang,year = await titles.upload(m)
        self.assertEqual((lang,year),("ml","2026"))
        self.assertEqual([r["kind"] for r in rows],["movie","series"])
        file.download.assert_awaited_once_with(in_memory=True)
        m.text += "\nOther"
        self.assertEqual((await titles.upload(m))[0][0]["name"],"Other")
        self.assertEqual(file.download.await_count,1)

    async def test_invalid_reply(self):
        for doc in (None, NS(file_name="bad.zip",file_size=40), NS(file_name="big.txt",file_size=1000001)):
            file = NS(document=doc,download=AsyncMock())
            m = NS(caption=None,text="/storelist ml 2026",document=None,reply_to_message=file)
            with self.assertRaises(ValueError):
                await titles.upload(m)
            file.download.assert_not_awaited()

    async def test_text(self):
        m = NS(caption=None,text="/storelist ml 2026\nFilm A\nFilm B",document=None)
        self.assertEqual(len((await titles.upload(m))[0]),2)
        with self.assertRaises(ValueError):
            titles.parse("One\n/start","ml","2026")

    async def test_only_owner_list(self):
        p = plugin()
        p.FloodWait = RuntimeError
        state = dict(enabled=True,peer=9,destination=-1,account=7,names=titles.parse("Dridam","ml","2026"),
                     position=0,list_lang="ml",owner_list="xyz")
        docs = {"daily_movies":state,"autodelivery":dict(enabled=True,destination=-1,account=7,sources=[9])}
        p.jobs.find_one.side_effect = lambda q:docs.get(q.get("_id"))
        client = NS(history_reader=AsyncMock(),send_message=AsyncMock())
        with patch.object(p.daily,"refresh") as refresh, patch.object(p.store_search,"search",new_callable=AsyncMock) as run:
            await p.daily_tick(client)
            refresh.assert_not_called()
            self.assertEqual(run.await_args.args[1]["query"],"Dridam")
            self.assertTrue(any("$inc" in c.args[1] for c in p.jobs.update_one.call_args_list))
            state["position"]=1
            await p.daily_tick(client)
            run.assert_awaited_once()

    @patch("helpers.store_search.asyncio.sleep",new_callable=AsyncMock)
    async def test_direct(self,sleep):
        reader = AsyncMock()
        reader.get_users.return_value = NS(is_bot=True,id=9)
        reader.send_message.return_value = NS(id=1)
        msg = message("Dridam.2026.720p.Malayalam.mkv","ESUB")
        async def history(*a,**k):
            yield msg
        reader.get_chat_history = history
        plan = dict(search.request(["movie","ml","2026","Dridam"]),query="Dridam")
        await search.search(reader,plan,AsyncMock())
        self.assertEqual(len(plan["rows"]),1)
        msg.document = msg.video = None
        msg.text = "❗ No Results found."
        with self.assertRaisesRegex(ValueError,"No results"):
            await search.search(reader,plan,AsyncMock())

    def test_episode(self):
        plan = search.request(["series","ml","2026","Example"])
        self.assertEqual(search.parse(plan,message("Example.S01E03.720p.Multi.mkv"))["episode"],"S01E03")
        self.assertIsNone(search.parse(plan,message("Example.2024.S01E03.720p.Multi.mkv")))


class Thumbnail(unittest.IsolatedAsyncioTestCase):
    async def test_mkv(self):
        def send_document(): pass
        with tempfile.TemporaryDirectory() as folder:
            source = Path(folder)/"The.Mentalist.S01E10.mkv"
            source.touch()
            logo = Path(folder)/"123_thumb.jpg"
            Image.new("RGB", (800, 480), "red").save(logo)
            kw = {}
            with patch("helpers.video_thumb.DOWNLOADS", Path(folder)):
                async with cover(send_document,(123,str(source)),kw):
                    file = Path(kw["thumb"])
                    with Image.open(file) as image:
                        self.assertEqual(image.size, (320,192))
                        self.assertGreater(image.getpixel((0,0))[0],240)
                self.assertFalse(file.exists())
                for chat in (456,-123):
                    empty = {}
                    async with cover(send_document,(chat,str(source)),empty):
                        self.assertFalse(empty)
            kw = {"thumb":"owner.jpg"}
            async with cover(send_document,(123,str(source)),kw):
                self.assertEqual(kw["thumb"],"owner.jpg")


class Pace(unittest.IsolatedAsyncioTestCase):
    async def test_flood(self):
        p = plugin()
        p.jobs.find_one.return_value = {}
        with patch.object(p.time,"time",return_value=100):
            await p.defer_store(NS(value=60))
            update = p.jobs.update_one.call_args.args[1]
            self.assertEqual(update["$max"]["cooldown"],162)
            self.assertEqual(update["$set"]["gap"],4)
            self.assertEqual(p.interval({"slow_until":90,"gap":8}),1)
            self.assertEqual(p.interval({"slow_until":150,"gap":8}),8)

    async def test_cooldown(self):
        p = plugin()
        p.jobs.find_one.return_value = dict(enabled=True,cooldown=10**12)
        client = AsyncMock()
        await p.daily_tick(client)
        await p.auto_tick(client)
        client.history_reader.send_message.assert_not_called()
        client.history_reader.forward_messages.assert_not_called()
