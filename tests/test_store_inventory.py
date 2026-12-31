import unittest
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, MagicMock, patch

from helpers import store_inventory as inv
from test_store_flow import plugin


def message(mid, name="FFH.Example.2026.720p.mkv"):
    media = NS(file_name=name, file_size=800000000,file_unique_id="abc")
    return NS(id=mid,video=None,document=media,caption=None)


class Inventory(unittest.IsolatedAsyncioTestCase):
    plan = dict(source="prosearchm11bot",title="Example (2026)")
    row = dict(chat=5,uid="xyz",size=899999999,quality=1080,audio=["ta"])

    def test_boundary(self):
        old = [inv.entry(-1001,message(1))]
        self.assertTrue(inv.collision(self.plan,self.row,old))
        self.assertFalse(inv.collision(self.plan,dict(self.row,size=900000000),old))
        self.assertFalse(inv.collision(self.plan,dict(self.row,size=700000000),old))
        self.assertTrue(inv.collision(self.plan,dict(self.row,size=700000001),old))
        self.assertTrue(inv.collision(self.plan,dict(self.row,size=500000000,uid="abc"),old))

    def test_distinct(self):
        for name in ["Example.2025.mkv","Another.Example.2026.mkv","Example.2026.S01E01.mkv"]:
            self.assertFalse(inv.collision(self.plan,self.row,[inv.entry(-1001,message(1,name))]))

    def test_episodes(self):
        old = [inv.entry(-1001,message(1,"Example.S1E1.720p.mkv"))]
        self.assertTrue(inv.collision(self.plan,dict(self.row,episode="S01E01"),old))
        self.assertFalse(inv.collision(self.plan,dict(self.row,episode="S01E02"),old))

    async def test_incremental(self):
        reader = AsyncMock()
        db = MagicMock()
        db.find_one.return_value = {"high":10}
        async def history(*args, **kwargs):
            for mid in [12,11,10,9]:
                yield message(mid)
        reader.get_chat_history = history
        with patch.object(inv,"save") as save:
            await inv.sync(reader,db,-1001,AsyncMock())
        self.assertEqual([r["_id"] for r in save.call_args.args[1]],["-1001:12","-1001:11"])
        self.assertEqual(db.replace_one.call_args.args[1]["high"],12)

    async def test_channels(self):
        reader = AsyncMock()
        reader.get_chat.side_effect = lambda chat:NS(id=chat)
        with patch.object(inv,"sync") as sync:
            await inv.check(reader,MagicMock(),-1001,self.plan,[self.row],AsyncMock())
        self.assertEqual([a.args[2] for a in sync.await_args_list],[-1001,-1001639304104,-1001334003213])

    async def test_blocked(self):
        p = plugin()
        reader = AsyncMock()
        reader.get_users.return_value = NS(id=5,is_bot=True)
        reader.get_chat.side_effect = PermissionError()
        p.destination_chat = AsyncMock(return_value=NS(id=-1001))
        client = AsyncMock()
        p.jobs.find_one.return_value = {"state":"running"}
        with self.assertRaises(PermissionError):
            await p.publish(reader,dict(plan=self.plan,picks=[self.row]),client)
        reader.forward_messages.assert_not_called()
        client.send_message.assert_awaited_once()

    async def test_pre_send_skip(self):
        p = plugin()
        p.destination_chat = AsyncMock(return_value=NS(id=-1001))
        p.channel_records = AsyncMock(return_value=[inv.entry(-1001,message(2))])
        p.jobs.find_one.return_value = dict(state="running")
        reader = AsyncMock()
        reader.get_users.return_value = NS(id=5,is_bot=True)
        await p.publish(reader,dict(plan=self.plan,picks=[self.row]))
        reader.forward_messages.assert_not_called()
        p.ledger.update_one.assert_not_called()

    async def test_index_reuse_and_expiry(self):
        reader = AsyncMock()
        reader.get_chat.side_effect = lambda chat:NS(id=chat)
        db = MagicMock()
        with patch.object(inv,"sync") as sync:
            await inv.check(reader,db,-1001,self.plan,[self.row],AsyncMock())
            await inv.check(reader,db,-1001,self.plan,[self.row],AsyncMock())
            self.assertEqual(sync.await_count,3)
            self.assertEqual(db.find.call_count,2)
            with patch.object(inv,"REFRESH_SECONDS",0):
                await inv.check(reader,db,-1001,self.plan,[self.row],AsyncMock())
            self.assertEqual(sync.await_count,6)
            self.assertEqual(db.create_index.call_count,2)

    def test_immediate_record(self):
        db = MagicMock()
        inv.remember(db,-1001,22,self.plan,self.row)
        data = db.update_one.call_args.args[1]["$set"]
        self.assertEqual((data["title"],data["year"],data["size"]),("example","2026",899999999))
