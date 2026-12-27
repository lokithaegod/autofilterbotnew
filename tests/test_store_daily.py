import os
import unittest
from datetime import date
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, MagicMock, patch

from helpers import store_daily as d
from test_store_flow import plugin
from test_store_search import message


class Daily(unittest.TestCase):
    today = date(2026, 12, 27)
    movie = dict(film="http://www.wikidata.org/entity/Q22", code="ml", released="2026-04-12", title="Dridam",links="2")

    @patch("helpers.store_daily.time.sleep")
    def test_languages_and_backfill(self, sleep):
        db = MagicMock()
        db.find_one.return_value = {"enabled":True}
        movies = [dict(self.movie,film=f"Q{i}") for i in range(1,52)]
        with patch.object(d, "discover", return_value=movies) as fetch:
            d.refresh(db, self.today, {})
            self.assertEqual(fetch.call_count,12)
            self.assertEqual({call.args[0].year for call in fetch.call_args_list},{2026})
            fields = db.update_one.call_args.args[1]["$set"]
            self.assertEqual((fields["archive"],fields["count"]),(2025,51))
            fetch.reset_mock()
            d.refresh(db,self.today,fields)
            self.assertEqual({call.args[0].year for call in fetch.call_args_list},{2025})
            self.assertEqual(db.update_one.call_args.args[1]["$set"]["archive"],2024)

    def test_priority(self):
        rows = [dict(self.movie,code=lang,links="25") for lang in ("fr","ja","ko","en","hi","kn","te","ta","ml")]
        items = sorted(d.candidates(rows,2026,self.today),key=lambda r:r["priority"])
        self.assertEqual([x["original"] for x in items],["ml","ta","te","kn","hi","en","ko","ja","fr"])
        self.assertEqual(d.ORDER[:2],[("year",-1),("priority",1)])

    def test_exclusions(self):
        rows = [dict(self.movie, **change) for change in [
            {"released":"2026-12-30"}, {"code":"fr","links":"3"},
            {"title":"/start"}, {"released":"2025-05-03"}]]
        self.assertEqual(list(d.candidates(rows,2026,self.today)),[])

    def test_reservation_cannot_skip_language(self):
        db = MagicMock()
        db.find_one.return_value = {"_id":"wd_Q22","year":2026,"priority":0}
        db.find_one_and_update.return_value = None
        self.assertIsNone(d.take(db,100))
        self.assertEqual(db.find_one_and_update.call_args.args[0],{"_id":"wd_Q22","due":{"$lte":100}})
        self.assertEqual(db.find_one_and_update.call_args_list[0].args[0]["$or"][1]["priority"],{"$lte":0})

    def test_failed_refresh_keeps_cursor(self):
        db = MagicMock()
        with patch.object(d, "discover", side_effect=TimeoutError), self.assertRaises(TimeoutError):
            d.refresh(db,self.today,{"archive":2023})
        db.update_one.assert_not_called()


class Delivery(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.p = plugin()
        self.p.channel_records = AsyncMock(side_effect=lambda *args: [])
        self.p.FloodWait = type("FloodWait",(Exception,),{})
        self.reader = AsyncMock()
        self.client = NS(history_reader=self.reader, send_message=AsyncMock())
        self.reader.get_me.return_value = NS(id=123)
        self.reader.get_users.return_value = NS(id=9,is_bot=True)
        self.cfg = dict(enabled=True,account=123,destination=-1001,sources=[9])
        self.state = dict(self.cfg,peer=9,date=d.datetime.now(d.IST).date().isoformat())
        self.docs = {"autodelivery":self.cfg,"daily_movies":self.state}
        self.p.jobs.find_one.side_effect = lambda q, **kw: {"_id":"film_22","year":2026,"priority":0} if q.get("film") else self.docs.get(q.get("_id"))
        self.p.jobs.find_one_and_update.return_value = dict(_id="film_22", name="Dridam",year=2026,original="ml")
        def update(q,data,**kwargs):
            self.docs.setdefault(q["_id"],{}).update(data.get("$set",{}))
            return NS(matched_count=1)
        self.p.jobs.update_one.side_effect = update
        self.p.ledger.find.return_value = []

    async def test_disabled(self):
        self.state["enabled"] = False
        await self.p.daily_tick(self.client)
        self.reader.send_message.assert_not_called()

    async def test_access_pauses(self):
        with patch.object(self.p.store_search,"search",side_effect=ValueError("Access prompt")):
            await self.p.daily_tick(self.client)
        self.assertFalse(self.state["enabled"])
        self.client.send_message.assert_awaited_once()
        self.reader.forward_messages.assert_not_called()

    async def test_missing_title_alert(self):
        with patch.object(self.p.store_search,"search",new_callable=AsyncMock):
            await self.p.daily_tick(self.client)
        self.assertIn("No eligible file",self.client.send_message.call_args.args[1])
        self.assertTrue(self.state["enabled"])

    async def test_pinned_query_and_delivery(self):
        msg = message()
        self.reader.send_message.return_value = NS(id=1)
        self.reader.request_callback_answer.return_value = NS(message="Sending file")
        page = message(mid=2)
        page.document = page.video = None
        page.reply_markup = NS(inline_keyboard=[[NS(text="[800 MB] Dridam 2026 720p MULTI",callback_data="file")]])
        responses = iter([page,page,msg])
        async def history(*args,**kwargs):
            yield next(responses)
        self.reader.get_chat_history = history
        self.reader.get_chat.return_value = NS(id=-1001,type=self.p.enums.ChatType.CHANNEL)
        self.reader.get_messages.side_effect = [[msg],msg]
        with patch("asyncio.sleep",new_callable=AsyncMock), patch.dict(os.environ,STORE_CHANNEL_ID="-1001"):
            with patch.object(self.p,"enqueue") as queue:
                await self.p.daily_tick(self.client)
                self.reader.send_message.assert_awaited_once_with(9,"dridam 2026",parse_mode=None)
                plan = queue.call_args.args[1]
            self.docs["active"] = dict(state="planned",plan=plan)
            await self.p.auto_tick(self.client)
        self.reader.forward_messages.assert_awaited_once_with(-1001,9,3)
        self.assertEqual(self.docs["active"]["state"],"done")
