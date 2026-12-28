import io
import unittest
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, patch
from test_store_flow import plugin
from test_store_search import message
from helpers.store_imdb import CREDIT


class Mixed(unittest.IsolatedAsyncioTestCase):
    async def test_reply(self):
        p = plugin()
        raw = (CREDIT+"\nFilm (2026)\n[series] Show (2026)\n/start\nFilm (2026)").encode()
        file = NS(document=NS(file_name="IMDb-2026.txt",file_size=len(raw)),
                  download=AsyncMock(return_value=io.BytesIO(raw)))
        m = NS(command=["storelist","all","2026"],document=None,caption=None,
               text="/storelist all 2026",reply_to_message=file,reply_text=AsyncMock())
        client=AsyncMock()
        client.history_reader.get_users.return_value=NS(id=9,is_bot=True)
        client.history_reader.get_me.return_value=NS(id=7)
        p.destination_chat=AsyncMock(return_value=NS(id=-1))
        docs={}
        p.jobs.find_one.side_effect=lambda q,*args:docs.get(q.get("_id"))
        def update(q,data,**kw):
            if "_id" in q:
                docs.setdefault(q["_id"],{}).update(data.get("$set",{}))
        p.jobs.update_one.side_effect=update
        await p.run(client,m)
        state=docs["daily_movies"]
        self.assertTrue(state["enabled"] and docs["autodelivery"]["enabled"])
        self.assertEqual([t["kind"] for t in state["names"]],["movie","series"])
        with patch.object(p.store_search,"search",new_callable=AsyncMock) as search:
            await p.daily_tick(client)
            plan=search.await_args.args[1]
            self.assertEqual(plan["query"],"Film")
            self.assertTrue(p.store_search.parse(plan,message("Film.2026.720p.French.ESub.mkv")))
            self.assertIsNone(p.store_search.parse(plan,message("Film.2025.720p.French.ESub.mkv")))
        await p.start_mixed(client,m,[],"2026")
        self.assertIn("Unfinished",m.reply_text.await_args.args[0])
