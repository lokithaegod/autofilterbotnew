import io
import sys
import unittest
import zipfile
from types import SimpleNamespace as NS
from unittest.mock import patch, MagicMock, AsyncMock
import importlib.util

from helpers import msone as m

PAGE = "https://malayalamsubtitles.org/languages/english/saw-2004/"
SRT = "1\n00:00:01,000 --> 00:00:02,000\nമലയാളം\n".encode()


def msg(mid, text="", size=0):
    media = NS(file_name="[CC].Saw.I.2004.480p.mkv", file_size=size,
               file_unique_id=str(mid)) if size else None
    return NS(id=mid, text=text, caption="", document=media, video=None,
              outgoing=False, from_user=NS(id=7), has_protected_content=False)


class Msone(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.header = msg(2, "എംസോൺ റിലീസ് – 491\nSaw (2004)\n" + PAGE)
        self.rows = [self.header, msg(3, size=449999999), msg(4, size=450000000),
                     msg(5, size=2000000000), msg(6, size=2000000001)]
        spec = importlib.util.spec_from_file_location("ms", "plugins/msone_import.py")
        self.p = importlib.util.module_from_spec(spec)
        with patch.dict(sys.modules, {k: MagicMock() for k in
                ("pyrogram", "pyrogram.errors", "helpers.database", "helpers.telegram_flood", "config")}):
            sys.modules["pyrogram"].Client.on_message.return_value = lambda handler: handler
            spec.loader.exec_module(self.p)
        self.p.Config.OWNER = "99"
        self.reader = AsyncMock()
        self.reader.send_message.return_value = msg(1)
        async def history(*args, **kwargs):
            for row in self.rows[::-1] + [msg(1)]:
                yield row
        self.reader.get_chat_history = history

    def test_limits_and_protection(self):
        self.assertEqual(m.parse(self.rows, 491), (PAGE, {"4":4, "5":5}))
        self.rows[2].has_protected_content = True
        self.assertEqual(m.parse(self.rows, 491)[1], {"5":5})
        with self.assertRaises(m.Problem):
            m.parse(self.rows, 490)

    async def test_history(self):
        with patch.object(m.asyncio,"sleep",AsyncMock()):
            self.assertEqual(await m.collect(self.reader,7,491), (PAGE, {"4":4,"5":5}))
            self.reader.send_message.assert_awaited_once_with(7,"/491")
            self.rows[-1].outgoing = True
            with self.assertRaises(m.Problem):
                await m.collect(self.reader,7,491)

    def test_zip(self):
        data = io.BytesIO()
        with zipfile.ZipFile(data,"w") as z:
            z.writestr("../a.srt",SRT)
        self.assertEqual(m.subtitle(data.getvalue()), SRT)
        with zipfile.ZipFile(data,"a") as z:
            z.writestr("b.srt",SRT)
        with self.assertRaises(m.Problem):
            m.subtitle(data.getvalue())
        with self.assertRaises(m.Problem):
            m.subtitle(b"<html>error</html>")

    async def test_download(self):
        tab = AsyncMock(url=PAGE)
        tab.goto.return_value = NS(status=200)
        tab.content.return_value = 'Release - 491 <a href="/download/saw/">SRT</a>'
        with patch.dict(sys.modules, {"helpers.http_input":MagicMock()}), patch.object(
                m,"read",AsyncMock(return_value=(PAGE,SRT))) as read:
            self.assertEqual(await m.release_download(tab,PAGE,491),SRT)
            self.assertEqual(read.await_args.args[1],"https://malayalamsubtitles.org/download/saw/")
        for url in ["https://malayalamsubtitles.org.evil/", "http://localhost", "https://user@malayalamsubtitles.org"]:
            with self.assertRaises(m.Problem):
                await m.read(None,url)

    async def test_import(self):
        p = self.p
        p.paced_send = AsyncMock(return_value=NS(id=101))
        p.ledger.find_one_and_update.side_effect = [None,None,{"state":"sent"},{"state":"sent"}]
        with patch.object(m,"collect",AsyncMock(return_value=(PAGE,{"a":4}))), patch.object(
                m,"download",AsyncMock(return_value=SRT)):
            for _ in range(2):
                await p.one(None,self.reader,7,-100,491,True)
        self.assertEqual(p.paced_send.await_count,2)
        self.assertEqual(p.paced_send.await_args_list[0].args,(-100,self.reader.forward_messages,-100,7,4))
        self.assertEqual(p.paced_send.await_args.args[-1].name,"saw-2004.Malayalam.srt")

    async def test_fallback(self):
        self.p.deliver = AsyncMock(return_value=True)
        with patch.object(m,"collect",AsyncMock(return_value=(PAGE,{"a":4}))), patch.object(
                m,"download",AsyncMock(side_effect=TimeoutError)):
            self.assertIn(PAGE,await self.p.one(None,self.reader,7,-100,491,True))
            self.p.deliver.assert_awaited_once()

    async def test_range(self):
        self.p.one = AsyncMock(return_value="OK")
        self.reader.get_chat.return_value = NS(id=-100,type=self.p.enums.ChatType.CHANNEL)
        self.reader.get_users.return_value = NS(id=7,is_bot=True)
        client = NS(history_reader=self.reader)
        await self.p.run(client,AsyncMock(),["491","511"])
        self.assertEqual(self.p.one.await_count,21)
        self.p.one.reset_mock()
        await self.p.run(client,AsyncMock(),["491","492"])
        self.assertEqual([c.args[-2] for c in self.p.one.await_args_list],[491,492])
        self.assertTrue(self.p.one.await_args.args[-1])
        await self.p.run(client,AsyncMock(),["491","491","manual"])
        self.assertFalse(self.p.one.await_args.args[-1])

    async def test_owner_only(self):
        self.p.run = AsyncMock()
        msg = NS(from_user=NS(id=123),stop_propagation=MagicMock())
        await self.p.msone_command(None,msg)
        self.p.run.assert_not_awaited()

    async def test_pending_send_is_not_replayed(self):
        self.p.ledger.find_one_and_update.return_value = {"state":"pending"}
        sender = AsyncMock()
        with self.assertRaises(m.Problem):
            await self.p.deliver(-100,"abc",sender,7,4)
        sender.assert_not_awaited()

    async def test_latest(self):
        self.rows = [msg(2,"Latest /492 and /493 · 2024 · 1080p · https://t.me/test/9000")]
        with patch.object(m.asyncio,"sleep",AsyncMock()):
            self.assertEqual(await m.latest(self.reader,7),493)
            self.reader.send_message.assert_awaited_once_with(7,"/new")
            self.rows = [msg(3,"No results 2024")]
            with self.assertRaises(m.Problem):
                await m.latest(self.reader,7)
            self.rows[0].outgoing = True
            with self.assertRaises(m.Problem):
                await m.latest(self.reader,7)

    async def test_until_latest_resume(self):
        p = self.p
        self.reader.get_chat.return_value = NS(id=-100,type=p.enums.ChatType.CHANNEL)
        self.reader.get_users.return_value = NS(id=7,is_bot=True)
        client = NS(history_reader=self.reader)
        async def pause(*args):
            p.stop.set()
            return "OK"
        p.one = AsyncMock(side_effect=pause)
        with patch.object(m,"latest",AsyncMock(return_value=493)) as latest:
            await p.run(client,AsyncMock(),["491"])
            self.assertEqual(p.one.await_args.args[-2],491)
            self.assertEqual(p.JOBS.update_one.call_args.args[1]["$set"]["next"],492)
            p.JOBS.find_one.return_value = {"next":492,"end":493,"auto":True}
            p.one = AsyncMock(return_value="OK")
            await p.run(client,AsyncMock(),["resume"])
            self.assertEqual([c.args[-2] for c in p.one.await_args_list],[492,493])
            latest.assert_awaited_once()
            p.one.reset_mock()
            await p.run(client,AsyncMock(),["494"])
            p.one.assert_not_awaited()

    @patch.object(m.addon, "download", AsyncMock(side_effect=m.addon.Unavailable("missing")))
    async def test_button_route(self):
        tab = AsyncMock(url=PAGE)
        tab.goto.return_value = NS(status=200)
        tab.content.return_value = '<a id="review-button" href="#">പരിഭാഷ</a>'
        async def navigate(url, number):
            return await m.release_download(tab,url,number)
        with patch.object(m,"read",AsyncMock(side_effect=m.Problem("No public download"))) as read, patch.object(
                m,"browser_download",AsyncMock(side_effect=navigate)) as browser, patch.object(
                m,"click_subtitle",AsyncMock(return_value=SRT)) as click:
            self.assertEqual(await m.download(PAGE,491),SRT)
            browser.assert_awaited_once_with(PAGE,491)
            click.assert_awaited_once_with(tab,491)
            read.assert_not_awaited()

    async def test_page_errors(self):
        tab = AsyncMock(url=PAGE)
        tab.goto.return_value = NS(status=403)
        with self.assertRaisesRegex(m.Problem,"Release page HTTP 403"):
            await m.release_download(tab,PAGE,491)
        tab.goto.return_value = NS(status=200)
        tab.url = "https://example.org/"
        with self.assertRaisesRegex(m.Problem,"redirected"):
            await m.release_download(tab,PAGE,491)
        with patch.object(m,"browser_download",AsyncMock()) as browser:
            with self.assertRaises(m.Problem):
                await m.download(tab.url,491)
            browser.assert_not_awaited()

    async def test_srt_retry(self):
        p = self.p
        self.reader.get_chat.return_value = NS(id=-100,type=p.enums.ChatType.CHANNEL)
        self.reader.get_users.return_value = NS(id=7,is_bot=True)
        p.deliver = AsyncMock(return_value=True)
        with patch.object(m,"collect",AsyncMock(return_value=(PAGE,{"video":10}))), patch.object(
                m,"download",AsyncMock(return_value=SRT)), patch.object(m,"latest",AsyncMock()) as latest:
            await p.run(NS(history_reader=self.reader),AsyncMock(),["srt","491"])
            latest.assert_not_awaited()
            p.deliver.assert_awaited_once()
            self.assertEqual(p.deliver.await_args.args[2],self.reader.send_document)
            self.assertEqual(p.deliver.await_args.args[-1].getvalue(),SRT)
            p.JOBS.update_one.assert_not_called()

    async def test_click_zip(self):
        import asyncio
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as root:
            path = Path(root)/"download"
            with zipfile.ZipFile(path,"w",zipfile.ZIP_DEFLATED) as archive:
                archive.writestr("subs/file.SRT",SRT)
                archive.writestr("notes.txt","notes")
            tab = MagicMock(url=PAGE)
            heading = AsyncMock()
            heading.inner_text.return_value = "എംസോൺ റിലീസ് – 491"
            button = AsyncMock()
            button.inner_text.return_value = "പരിഭാഷ"
            tab.locator.side_effect = {"#release-number":heading,"#review-button":button}.__getitem__
            event = asyncio.Future()
            event.set_result(NS(url="blob:https://malayalamsubtitles.org/test",path=AsyncMock(return_value=path)))
            tab.expect_download.return_value.__aenter__.return_value = NS(value=event)
            with self.assertRaises(m.Problem):
                await m.click_subtitle(tab,492)
            button.click.assert_not_awaited()
            self.assertEqual(await m.click_subtitle(tab,491),SRT)
            button.click.assert_awaited_once()
