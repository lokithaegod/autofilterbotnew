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
    movie = dict(id=22, original_language="ml", release_date="2026-04-12", title="Dridam")

    def test_languages_and_backfill(self):
        db = MagicMock()
        db.find_one.return_value = {"enabled":True}
        with patch.object(d, "discover", return_value=[self.movie]) as fetch:
            d.refresh(db, self.today, {})
        self.assertEqual([call.args[2] for call in fetch.call_args_list[:9]],
                         ["ml","ta","te","kn","hi","en","ko","ja",None])
        self.assertEqual({call.args[0] for call in fetch.call_args_list},{2026,2025})
        self.assertEqual(db.update_one.call_count,2)
        fields = db.update_one.call_args.args[1]["$set"]
        self.assertEqual((fields["archive"],fields["count"]),(2024,1))

    def test_exclusions(self):
        rows = [dict(self.movie, **change) for change in [
            {"release_date":"2026-12-30"}, {"original_language":"ja","genre_ids":[16]},
            {"adult":True}, {"title":"/start"}, {"release_date":"2025-05-03"}]]
        self.assertEqual(list(d.candidates(rows,2026,self.today,None)),[])

    def test_failed_refresh_keeps_cursor(self):
        db = MagicMock()
        with patch.object(d, "discover", side_effect=TimeoutError), self.assertRaises(TimeoutError):
            d.refresh(db,self.today,{"archive":2023})
        db.update_one.assert_not_called()


class Delivery(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.p = plugin()
        self.p.FloodWait = type("FloodWait",(Exception,),{})
        self.reader = AsyncMock()
        self.client = NS(history_reader=self.reader, send_message=AsyncMock())
        self.reader.get_me.return_value = NS(id=123)
        self.reader.get_users.return_value = NS(id=9,is_bot=True)
        self.cfg = dict(enabled=True,account=123,destination=-1001,sources=[9])
        self.state = dict(self.cfg,peer=9,date=d.datetime.now(d.IST).date().isoformat())
        self.docs = {"autodelivery":self.cfg,"daily_movies":self.state}
        self.p.jobs.find_one.side_effect = lambda q: self.docs.get(q.get("_id"))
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
