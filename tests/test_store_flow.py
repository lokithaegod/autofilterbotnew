"""Exercise the plugin with simulated Telegram and database boundaries."""
import importlib.util
import os
import sys
import unittest
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, MagicMock, patch


def plugin():
    spec = importlib.util.spec_from_file_location("store_plugin", "plugins/store_import.py")
    module = importlib.util.module_from_spec(spec)
    modules = {k:MagicMock() for k in ("pyrogram","pyrogram.errors","config","helpers.database")}
    with patch.dict(sys.modules, modules):
        spec.loader.exec_module(module)
    return module


class StoreFlow(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.p = plugin()
        self.p.channel_records = AsyncMock(side_effect=lambda *args: [])
        self.reader = AsyncMock()
        self.reader.get_users.return_value = NS(id=5,is_bot=True)
        self.row = dict(name="Movie.720p.mkv",size=800000000,quality=720,audio=["en"],subtitle_filter=True)
        self.msg = NS(id=10,document=NS(file_name=self.row["name"],file_size=self.row["size"],
                                        file_unique_id="unique"),has_protected_content=False)
        async def history(*args,**kwargs):
            yield self.msg
        self.reader.get_chat_history = history
        self.reader.get_messages.return_value = self.msg
        self.reader.get_chat.return_value = NS(id=-1001,type=self.p.enums.ChatType.CHANNEL)
        self.reader.forward_messages.return_value = NS(id=20)
        self.plan = dict(title="example",kind="movie",original="en",rows=[self.row])
        self.p.jobs.find_one.return_value = dict(state="running")
        self.p.ledger.find.return_value = []

    async def test_preview_and_publish(self):
        job = dict(plan=self.plan)
        job["picks"] = await self.p.scan(self.reader, job)
        self.assertEqual(len(job["picks"]),1)
        self.reader.forward_messages.assert_not_called()
        with patch.dict(os.environ, STORE_CHANNEL_ID="-1001"):
            await self.p.publish(self.reader,job)
        self.reader.forward_messages.assert_awaited_once_with(-1001,5,10)

    async def test_protected(self):
        self.msg.has_protected_content = True
        self.assertEqual(await self.p.history(self.reader,self.plan),[])

    async def test_wrong_dest(self):
        with patch.dict(os.environ, STORE_CHANNEL_ID="-1002"), self.assertRaises(ValueError):
            await self.p.publish(self.reader,dict(picks=[]))
        self.reader.forward_messages.assert_not_called()

    async def test_paused(self):
        self.p.jobs.find_one.return_value = dict(state="paused")
        with patch.dict(os.environ, STORE_CHANNEL_ID="-1001"):
            await self.p.publish(self.reader,dict(picks=[self.row]))
        self.reader.forward_messages.assert_not_called()

    async def test_replaying_after_restart(self):
        job = dict(plan=self.plan)
        job["picks"] = await self.p.scan(self.reader, job)
        self.p.ledger.update_one.return_value.upserted_id = None
        self.p.ledger.find_one.return_value = {"state":"sent"}
        with patch.dict(os.environ, STORE_CHANNEL_ID="-1001"):
            await self.p.publish(self.reader,job)
        self.reader.forward_messages.assert_not_called()

    async def test_pending_delivery(self):
        job = dict(plan=self.plan)
        job["picks"] = await self.p.scan(self.reader, job)
        self.p.ledger.update_one.return_value.upserted_id = None
        self.p.ledger.find_one.return_value = {"state":"pending"}
        with patch.dict(os.environ, STORE_CHANNEL_ID="-1001"), self.assertRaises(ValueError):
            await self.p.publish(self.reader,job)
        self.reader.forward_messages.assert_not_called()

    async def test_changed_file(self):
        job = dict(plan=self.plan)
        job["picks"] = await self.p.scan(self.reader, job)
        self.msg.document.file_unique_id = "different"
        with patch.dict(os.environ, STORE_CHANNEL_ID="-1001"), self.assertRaises(ValueError):
            await self.p.publish(self.reader,job)
        self.reader.forward_messages.assert_not_called()

    async def test_similar_title_excluded(self):
        p = dict(series_pattern="example",tracks=["en"])
        self.msg.document.file_name="Example_Two_S01E01_720p.mkv"
        self.assertFalse(await self.p.history(self.reader,p))
        self.msg.document.file_name="Example_2025_S01E01_720p.mkv"
        self.assertEqual(len(await self.p.history(self.reader,p)),1)

    async def test_auto_source_mismatch(self):
        with self.assertRaises(ValueError):
            await self.p.history(self.reader,self.plan,[1234])

    async def test_auto_reject_outgoing(self):
        self.msg.outgoing = True
        self.assertFalse(await self.p.history(self.reader,self.plan,[5]))

    async def test_auto_disabled(self):
        self.p.jobs.find_one.return_value = {"enabled":False}
        await self.p.auto_tick(NS(history_reader=self.reader))
        self.reader.get_users.assert_not_called()
        self.reader.forward_messages.assert_not_called()

    async def test_auto_complete(self):
        active = dict(state="planned", plan=self.plan)
        cfg = dict(enabled=True,account=123,destination=-1001,sources=[5])
        self.msg.from_user = NS(id=5)
        self.msg.outgoing = False
        self.reader.get_me.return_value = NS(id=123)
        self.p.jobs.find_one.side_effect = lambda q: cfg if q["_id"]=="autodelivery" else active
        def update(q,data,**kwargs):
            if q["_id"] == "active":
                active.update(data["$set"])
            return NS(matched_count=1)
        self.p.jobs.update_one.side_effect = update
        with patch.dict(os.environ,STORE_CHANNEL_ID="-1001"):
            await self.p.auto_tick(NS(history_reader=self.reader))
        self.reader.forward_messages.assert_awaited_once_with(-1001,5,10)
        self.assertEqual(active["state"],"done")

    async def test_auto_off_before_send(self):
        self.p.jobs.find_one.side_effect = lambda q: ({"enabled":False} if q["_id"]=="autodelivery"
                                                       else {"state":"running"})
        with patch.dict(os.environ,STORE_CHANNEL_ID="-1001"):
            await self.p.publish(self.reader,dict(automatic=True,plan=self.plan,
                                  picks=[dict(self.row,chat=5,mid=10,uid="unique")]))
        self.reader.forward_messages.assert_not_called()

    async def test_missing_notification(self):
        client = AsyncMock()
        missing = dict(self.row, name="Missing.mkv", size=1200000000)
        plan = dict(self.plan,rows=[self.row,missing])
        job = dict(plan=plan,url="https://phonofilm.cc/content/example")
        await self.p.show_plan_to_owner(client, job, [self.row], [])
        data=client.send_document.await_args.args[1].getvalue()
        self.assertIn(b"Missing.mkv",data)
        self.assertNotIn(b"Movie.720p.mkv",data)
