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
        db.count_documents.return_value = 51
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

    @patch("helpers.store_daily.time.sleep")
    def test_failed_refresh_keeps_cursor(self,sleep):
        db = MagicMock()
        db.find_one.side_effect = lambda q: {"enabled":True} if q==d.STATE else None
        db.count_documents.return_value = 1
        err = Exception("do not expose response body")
        err.response = NS(status_code=504,headers={})
        with patch.object(d,"discover",side_effect=[[self.movie],err,err]), patch.object(d,"backup",return_value=0):
            d.refresh(db,self.today,{"archive":2023})
        state = {}
        for call in db.update_one.call_args_list:
            if call.args[0]==d.STATE:
                state.update(call.args[1]["$set"])
        self.assertEqual(state["next_month"],2)
        self.assertIn("HTTP 504",state["refresh_error"])
        self.assertNotIn("date",state)
        self.assertEqual(state["count"],1)
        with patch.object(d,"discover",return_value=[]) as fetch:
            d.refresh(db,self.today,state)
            self.assertEqual(fetch.call_count,11)
            self.assertEqual(fetch.call_args_list[0].args[0],date(2026,2,1))

    def test_backup_releases(self):
        from helpers.store_fallback import Releases
        parser = Releases(2026)
        parser.feed("<table><tr><th>Opening</th><th>Title</th></tr>"
                    "<tr><th>JANUARY</th><td>2</td><td><i>One</i></td><td>A</td><td>B</td></tr>"
                    "<tr><td>Two</td><td>A</td><td>B</td></tr></table>")
        self.assertEqual(parser.rows,[(date(2026,1,2),"One"),(date(2026,1,2),"Two")])

    @patch("helpers.store_daily.time.sleep")
    def test_split_timeout(self,sleep):
        err = Exception()
        err.response = NS(status_code=504)
        with patch.object(d,"discover",side_effect=[err,[1],[2]]) as calls:
            self.assertEqual(d.window(date(2026,1,1),date(2026,2,1)),[1,2])
            self.assertEqual(calls.call_args_list[1].args[1],calls.call_args_list[2].args[0])

    def test_rate_limit(self):
        db = MagicMock()
        db.count_documents.return_value = 0
        err = Exception()
        err.response = NS(status_code=429,headers={"Retry-After":"2400"})
        with patch.object(d,"discover",side_effect=err),patch.object(d,"backup",return_value=0),patch.object(d.time,"time",return_value=10):
            d.refresh(db,self.today,{})
        self.assertEqual(db.update_one.call_args.args[1]["$set"]["refresh_retry"],2410)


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
