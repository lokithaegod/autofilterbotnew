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
    media = NS(file_name="[CC].Saw.I.2004.720p.mkv", file_size=size,
               file_unique_id=str(mid)) if size else None
    return NS(id=mid, text=text, caption="", document=media, video=None,
              outgoing=False, from_user=NS(id=7), has_protected_content=False)


class Msone(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.header = msg(2, "എംസോൺ റിലീസ് – 491\nSaw (2004)\n" + PAGE)
        self.rows = [self.header, msg(3, size=49999999), msg(4, size=50000000),
                     msg(5, size=2000000000), msg(6, size=2000000001)]
        spec = importlib.util.spec_from_file_location("ms", "plugins/msone_import.py")
        self.p = importlib.util.module_from_spec(spec)
        with patch.dict(sys.modules, {k: MagicMock() for k in
                ("pymongo.errors", "pyrogram", "pyrogram.errors", "helpers.database", "helpers.telegram_flood", "helpers.direct_mux", "config")}):
            sys.modules["pyrogram"].Client.on_message.return_value = lambda handler: handler
            sys.modules["pymongo.errors"].PyMongoError = type("PyMongoError", (Exception,), {})
            for name in ("FloodWait", "Forbidden", "Unauthorized"):
                setattr(sys.modules["pyrogram.errors"], name, type(name, (Exception,), {}))
            spec.loader.exec_module(self.p)
        self.disabled = object()
        self.enterContext(patch.dict(sys.modules, {"pyrogram.enums": NS(ParseMode=NS(DISABLED=self.disabled))}))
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

    async def test_review_groups_count_failures_only(self):
        p = self.p
        self.reader.get_chat.return_value = NS(id=-100, type=p.enums.ChatType.CHANNEL)
        self.reader.get_users.return_value = NS(id=7, is_bot=True)
        for retry in (False, True):
            results = [f"/{i} · unavailable\n{PAGE}" if i % 2 else "SRT uploaded"
                       for i in range(1, 42)]
            message = AsyncMock()
            p.one = AsyncMock(side_effect=results)
            p.send_subtitle = AsyncMock(side_effect=results)
            with patch.object(m, "collect", AsyncMock(return_value=(PAGE, {}))):
                await p.run(NS(history_reader=self.reader), message, (["srt"] if retry else []) + ["1", "41"])
            texts = [call.args[0] for call in message.reply_text.await_args_list]
            self.assertEqual([text.count(PAGE) for text in texts], [0, 10, 10, 1])
            self.assertIn("/19 ·", texts[1])
            self.assertIn("/41 ·", texts[-1])
            self.assertNotIn("SRT uploaded", "".join(texts))

    async def test_partial_review_on_pause_and_error(self):
        p = self.p
        self.reader.get_chat.return_value = NS(id=-100, type=p.enums.ChatType.CHANNEL)
        self.reader.get_users.return_value = NS(id=7, is_bot=True)
        message = AsyncMock()
        async def pause(*args):
            p.stop.set()
            return "/1 · failed\n" + PAGE
        p.one = AsyncMock(side_effect=pause)
        await p.run(NS(history_reader=self.reader), message, ["1", "20"])
        self.assertIn(PAGE, message.reply_text.await_args_list[1].args[0])
        self.assertIn("Paused at /2", message.reply_text.await_args.args[0])
        p.one = AsyncMock(side_effect=["/1 · failed\n" + PAGE, m.AccessRequired("check source")])
        with self.assertRaises(m.Problem):
            await p.run(NS(history_reader=self.reader), message, ["1", "20"])
        self.assertIn(PAGE, message.reply_text.await_args.args[0])

    async def test_review_large_report(self):
        message = AsyncMock()
        await self.p.report_issues(message, ["x"*500]*10)
        message.reply_document.assert_awaited_once()
        message.reply_text.assert_not_awaited()

    async def test_genre_and_next_pages(self):
        page = "https://malayalamsubtitles.org/genre/drama/game-of-thrones-season-1-2011/"
        pages = {
            "/509": [msg(2, "Release 509\n" + page), msg(3, size=510000000), msg(4,"Next page: /509__page2")],
            "/509__page2": [msg(6, size=410000000), msg(7,"Next page: /509__page3")],
            "/509__page3": [msg(9, size=910000000), msg(10,"Next page: /509__page4")],
            "/509__page4": [msg(12, size=810000000), msg(13,"Season 02 /524")],
        }
        async def send(peer, command, **kwargs):
            rows = pages[command]
            for row in rows:
                if row.document:
                    row.document.file_name = f"Game.of.Thrones.S01E{row.id:02d}.720p.mkv"
            sent = msg(rows[0].id-1)
            self.rows = [sent] + rows
            return sent
        self.reader.send_message.side_effect = send
        with patch.object(m.asyncio, "sleep", AsyncMock()):
            self.assertEqual(await m.collect(self.reader, 7, 509), (page, {"3":3, "6":6, "9":9, "12":12}))
            self.assertEqual([c.args[1] for c in self.reader.send_message.await_args_list],list(pages))
            self.reader.send_message.reset_mock()
            await m.collect(self.reader, 7, 509, subtitles_only=True)
            self.assertEqual([c.args[1] for c in self.reader.send_message.await_args_list],list(pages))
            for call in self.reader.send_message.await_args_list[1:]:
                self.assertIs(call.kwargs["parse_mode"], self.disabled)

    async def test_repair_733_zip_on_last_page(self):
        p = self.p
        page = "https://malayalamsubtitles.org/languages/english/game-of-thrones-season-6-2016/"
        data = io.BytesIO()
        with zipfile.ZipFile(data, "w") as archive:
            for n in range(10, 0, -1):
                archive.writestr(f"subs/S06E{n:02d}.srt", SRT + str(n).encode())
        attachment = msg(10, size=len(data.getvalue()))
        attachment.document.file_name = "S06.zip"
        small, large = msg(3, size=371900000), msg(6, size=815600000)
        small.document.file_name = "Game.of.Thrones.S06E01.720p.mkv"
        large.document.file_name = "Game.of.Thrones.S06E01.1080p.mkv"
        pages = {
            "/733": [msg(2, "Release 733\n"+page), small, msg(4, "Next page: /733__page2")],
            "/733__page2": [large, msg(7, "Next page: /733__page3")],
            "/733__page3": [attachment],
        }
        async def send(peer, command, *, parse_mode=None):
            if command != "/733":
                self.assertIs(parse_mode, self.disabled)
            rows = pages[command]
            self.rows = [msg(rows[0].id-1)] + rows
            return self.rows[0]
        self.reader.send_message.side_effect = send
        self.reader.get_chat.return_value = NS(id=-100, type=p.enums.ChatType.CHANNEL)
        self.reader.get_users.return_value = NS(id=7, is_bot=True)
        for args, videos in [(["retry","733"],1), (["srt","733"],0)]:
            self.reader.download_media.return_value = io.BytesIO(data.getvalue())
            p.deliver = AsyncMock(return_value=True)
            with patch.object(m.asyncio,"sleep",AsyncMock()), patch.object(m,"download",AsyncMock()) as web:
                await p.run(NS(history_reader=self.reader), AsyncMock(), args)
                web.assert_not_awaited()
            calls = p.deliver.await_args_list
            self.assertEqual(len(calls), videos+10)
            if videos:
                self.assertEqual(calls[0].args[-1], small.id)
            self.assertEqual([c.args[-1].name for c in calls[videos:]],
                             [f"game-of-thrones.S06E{n:02d}.Malayalam.srt" for n in range(1,11)])
            p.JOBS.update_one.assert_not_called()

    async def test_series_without_eligible_video_still_extracts(self):
        page = "https://malayalamsubtitles.org/genre/drama/game-of-thrones-season-1-2011/"
        files = m.ReleaseFiles()
        files.issue = "Partial release · page 2"
        self.p.deliver = AsyncMock(return_value=True)
        with patch.object(m,"collect",AsyncMock(return_value=(page,files))), patch.object(
                m,"download",AsyncMock(return_value=m.subtitle(self.season_zip(),page))):
            result = await self.p.one(None,self.reader,7,-100,509,True)
        self.assertIn("4 SRT uploaded", result)
        self.assertIn("Partial release", result)
        self.reader.forward_messages.assert_not_called()

    def test_page_guards(self):
        for cmd in ("/524__page2", "/509__page1", "/509__page3", "/509__page2 /new"):
            with self.assertRaises(m.Problem):
                m.next_command([msg(1,"Next page: " + cmd)], 509, 1)
        with self.assertRaises(m.Problem):
            m.parse([msg(1, "Release 524")], 509, PAGE)
        with self.assertRaises(m.Problem):
            m.parse([msg(1, PAGE.replace("saw", "another"))], 509, PAGE)

    async def test_missing_page_keeps_first_and_continues(self):
        p = self.p
        self.reader.get_chat.return_value = NS(id=-100, type=p.enums.ChatType.CHANNEL)
        self.reader.get_users.return_value = NS(id=7, is_bot=True)
        async def send(peer, command, **kwargs):
            sent = msg(1)
            if command == "/584":
                self.rows = [sent, msg(2,"Release 584\n"+PAGE), msg(3,size=900000000),
                             msg(4,"Next page: /584__page2")]
            elif command == "/584__page2":
                self.rows = [sent, msg(2,"Loading")]
            else:
                self.rows = [sent, msg(2,"Release 585\n"+PAGE), msg(5,size=800000000)]
            return sent
        self.reader.send_message.side_effect = send
        p.deliver = AsyncMock(return_value=True)
        message = AsyncMock()
        with patch.object(m.asyncio, "sleep", AsyncMock()), patch.object(m,"download",AsyncMock(return_value=SRT)):
            await p.run(NS(history_reader=self.reader),message,["584","585"])
        self.assertEqual([c.args[1] for c in self.reader.send_message.await_args_list],
                         ["/584","/584__page2","/585"])
        self.assertEqual([c.args[1] for c in p.deliver.await_args_list if c.args[2]==self.reader.forward_messages],
                         ["3","5"])
        self.assertIn("Partial release · page 2",message.reply_text.await_args.args[0])
        self.assertEqual(p.JOBS.update_one.call_args.args[1]["$set"]["next"],586)

    async def test_delayed_reply_and_access_prompt(self):
        checks = 0
        async def history(*args, **kwargs):
            nonlocal checks
            checks += 1
            if checks > 7:
                yield msg(3, size=500000000)
            yield msg(2,"Release 584\n"+PAGE)
            yield msg(1)
        with patch.object(m.asyncio, "sleep", AsyncMock()):
            self.rows=[msg(1),msg(2,"Please join our channel")]
            with self.assertRaises(m.AccessRequired):
                await m.collect(self.reader,7,584)
            self.reader.get_chat_history=history
            self.assertEqual((await m.collect(self.reader,7,584))[1],{"3":3})

    async def test_failure_groups_and_srt_continuation(self):
        p = self.p
        self.reader.get_chat.return_value = NS(id=-100, type=p.enums.ChatType.CHANNEL)
        self.reader.get_users.return_value = NS(id=7, is_bot=True)
        client = NS(history_reader=self.reader)
        message = AsyncMock()
        p.one = AsyncMock(side_effect=[m.Problem("no release")]*10 + [TimeoutError(), "OK"])
        await p.run(client,message,["580","591"])
        self.assertEqual(p.one.await_count,12)
        self.assertIn("Needs review (10)",message.reply_text.await_args_list[1].args[0])
        self.assertIn("/590 · TimeoutError",message.reply_text.await_args.args[0])
        p.JOBS.update_one.reset_mock()
        p.send_subtitle = AsyncMock(return_value="OK")
        with patch.object(m,"collect",AsyncMock(side_effect=[m.Problem("missing"),(PAGE,{})])):
            await p.run(client,AsyncMock(),["srt","580","581"])
        self.assertEqual(p.send_subtitle.await_args.args[3],581)
        p.JOBS.update_one.assert_not_called()

    async def test_rate_limit_and_database(self):
        p=self.p
        self.reader.get_chat.return_value=NS(id=-100,type=p.enums.ChatType.CHANNEL)
        self.reader.get_users.return_value=NS(id=7,is_bot=True)
        wait=p.FloodWait()
        wait.value=1
        p.one=AsyncMock(side_effect=[wait,"OK","OK"])
        await p.run(NS(history_reader=self.reader),AsyncMock(),["584","585"])
        self.assertEqual([c.args[-2] for c in p.one.await_args_list],[584,584,585])
        p.one=AsyncMock(side_effect=p.PyMongoError())
        with self.assertRaises(p.PyMongoError):
            await p.run(NS(history_reader=self.reader),AsyncMock(),["584","585"])
        self.assertEqual(p.one.await_count,1)

    async def test_year_cutoff_at_collection(self):
        for year in (1987, 1988, 1989, 1990, 1991, 2004):
            page = PAGE.replace("saw-2004", f"title-{year}")
            video = msg(3, size=800000000)
            video.document.file_name = f"Title.{year}.1080p.mkv"
            self.rows = [msg(1), msg(2, f"Release 2020\nTitle ({year})\n{page}"), video]
            with patch.object(m.asyncio, "sleep", AsyncMock()):
                if year <= 1990:
                    with self.assertRaises(m.YearSkipped):
                        await m.collect(self.reader, 7, 2020)
                else:
                    self.assertEqual((await m.collect(self.reader,7,2020))[1], {"3":3})

    def test_year_sources(self):
        plain = PAGE.replace("saw-2004", "salaam-bombay")
        self.assertEqual(m.check_year(plain,[msg(2,"Release 1988\nTitle (1991)\nPlot set in 1987")]),1991)
        self.assertEqual(m.check_year(plain,[msg(3,size=500000000)]),2004)
        with self.assertRaises(m.YearSkipped):
            m.check_year(plain,[msg(2,"Release 2010\nNo year\n1080p")])
        with self.assertRaises(m.YearSkipped):
            m.check_year(PAGE,[msg(2,"Release 584\nSalaam Bombay (1988)")])

    async def test_old_release_skip_normal_and_srt_resume(self):
        p=self.p
        self.reader.get_chat.return_value=NS(id=-100,type=p.enums.ChatType.CHANNEL)
        self.reader.get_users.return_value=NS(id=7,is_bot=True)
        p.JOBS.find_one.return_value={"next":584,"end":585,"auto":True}
        async def send(peer, command, **kwargs):
            old = command == "/584"
            page = PAGE.replace("saw-2004","salaam-bombay-1988") if old else PAGE
            self.rows=[msg(1),msg(2,"Release "+command[1:]+"\n"+page),
                       msg(3,size=700000000),msg(4,"Next page: /584__page2" if old else "")]
            return self.rows[0]
        self.reader.send_message.side_effect=send
        p.deliver=AsyncMock(return_value=True)
        for args in (["resume"],["srt","584","585"]):
            message=AsyncMock()
            self.reader.send_message.reset_mock()
            with patch.object(m.asyncio,"sleep",AsyncMock()), patch.object(m,"download",AsyncMock(return_value=SRT)) as download:
                await p.run(NS(history_reader=self.reader), message,args)
                self.assertEqual([c.args[1] for c in self.reader.send_message.await_args_list],["/584","/585"])
                download.assert_awaited_once()
                self.assertEqual(download.await_args.args[1],585)
                self.assertIn("Year skipped 1 · Needs review 0",message.reply_text.return_value.edit_text.await_args.args[0])
        self.assertEqual(p.deliver.await_count,3)

    async def test_different_year_video_is_excluded(self):
        stale = msg(7,size=800000000)
        stale.document.file_name = "Salaam.Bombay.1988.720p.mkv"
        self.rows.append(stale)
        with patch.object(m.asyncio,"sleep",AsyncMock()):
            self.assertEqual((await m.collect(self.reader,7,491))[1],{"4":4,"5":5})

    def season_zip(self):
        stream = io.BytesIO()
        with zipfile.ZipFile(stream, "w", zipfile.ZIP_DEFLATED) as z:
            for n in (10, 2, 1):
                z.writestr(f"subs/Series.S01E{n:02d}.srt", SRT + str(n).encode())
            z.writestr("duplicate/S01E01.srt", SRT + b"1")
            z.writestr("S01E03.srt", (SRT.decode()+"3").encode("utf-16"))
            z.writestr("S02E04.srt", SRT+b"4")
            z.writestr("English.srt", b"Not Malayalam")
            z.writestr("notes.txt", b"not a subtitle")
        return stream.getvalue()

    async def test_season_delivery_and_repeat(self):
        page = "https://malayalamsubtitles.org/genre/drama/game-of-thrones-season-1-2011/"
        p = self.p
        data = m.subtitle(self.season_zip(),page)
        self.assertEqual(data.rejected,2)
        p.paced_send = AsyncMock(return_value=NS(id=101))
        p.ledger.find_one_and_update.side_effect = [None]*4 + [{"state":"sent"}]*4
        with patch.object(m,"download",AsyncMock(return_value=data)):
            first = await p.send_subtitle(None,self.reader,-100,509,True,page,"/509",{})
            again = await p.send_subtitle(None,self.reader,-100,509,True,page,"/509",{})
        self.assertIn("4 SRT uploaded", first)
        self.assertIn("4 already sent", again)
        sent = [call.args[-1] for call in p.paced_send.await_args_list]
        self.assertEqual([item.name for item in sent],
                         [f"game-of-thrones.S01E{n:02d}.Malayalam.srt" for n in (1,2,3,10)])
        self.assertEqual([item.getvalue() for item in sent],[SRT+str(n).encode() for n in (1,2,3,10)])

    async def test_owner_zip_reply(self):
        p = self.p
        self.reader.get_chat.return_value=NS(id=-100,type=p.enums.ChatType.CHANNEL)
        self.reader.get_users.return_value=NS(id=7,is_bot=True)
        page = "https://malayalamsubtitles.org/genre/drama/game-of-thrones-season-1-2011/"
        body = self.season_zip()
        reply = NS(document=NS(file_name="Season.zip",file_size=len(body)),has_protected_content=False)
        message = AsyncMock()
        message.reply_to_message = reply
        client = NS(history_reader=self.reader,download_media=AsyncMock(return_value=io.BytesIO(body)))
        p.deliver=AsyncMock(return_value=True)
        with patch.object(m,"collect",AsyncMock(return_value=(page,{}))) as collect:
            await p.run(client,message,["zip","509"])
            collect.assert_awaited_once_with(self.reader,7,509,subtitles_only=True,supplied_zip=True)
        self.assertEqual(p.deliver.await_count,4)
        self.reader.forward_messages.assert_not_called()
        p.JOBS.update_one.assert_not_called()
        reply.has_protected_content=True
        with self.assertRaises(m.Problem):
            await p.read_zip(client,reply,page)

    async def test_source_archive(self):
        page = "https://malayalamsubtitles.org/genre/drama/game-of-thrones-season-1-2011/"
        body=self.season_zip()
        attachment=msg(4,size=len(body))
        attachment.document.file_name="season.zip"
        _,files=m.parse([msg(2,"Release 509\n"+page),attachment],509)
        self.reader.download_media=AsyncMock(return_value=io.BytesIO(body))
        self.p.deliver=AsyncMock(return_value=True)
        with patch.object(m,"download",AsyncMock()) as web:
            await self.p.send_subtitle(None,self.reader,-100,509,True,page,"/509",files)
            web.assert_not_awaited()
        self.assertEqual(self.p.deliver.await_count,4)

    def test_pack_limits_and_variants(self):
        page = "https://malayalamsubtitles.org/genre/drama/example-season-1-2011/"
        stream = io.BytesIO()
        with zipfile.ZipFile(stream,"w") as z:
            z.writestr("../../01.srt", SRT)
            z.writestr("Episode 01.SRT", SRT+b"alt")
        pack=m.subtitle(stream.getvalue(),page)
        self.assertEqual([item[0] for item in pack.files],
                         ["example.S01E01.Malayalam.srt","example.S01E01.v2.Malayalam.srt"])
        with patch.object(m.msone_pack,"MAX_EXPANDED",1), self.assertRaises(m.Problem):
            m.subtitle(stream.getvalue(),page)

    async def test_series_addon_zip_and_single_episode_fallback(self):
        page = "https://malayalamsubtitles.org/genre/drama/example-season-1-2011/"
        ident = "tt1234567"
        catalog = [{"type":"series","id":ident,"name":"Example","releaseInfo":"2011–2019"}]
        url = f"https://malayalamsubtitles.org/?wpdmdl=33&type=series&imdb_id={ident}&sig=sample&season=1"
        entries = [{"lang":"mal","id":ident+"-0","url":url}]
        with patch.object(m.addon,"rows",AsyncMock(side_effect=[catalog,entries])) as rows, patch.object(
                m.addon,"fetch",AsyncMock(return_value=self.season_zip())), patch.object(
                m,"browser_download",AsyncMock()) as browser:
            pack = await m.download(page,509)
            self.assertEqual(len(pack.files),4)
            rows.assert_awaited_with("/subtitles/series/tt1234567:1:1.json","subtitles")
            browser.assert_not_awaited()
        with patch.object(m.addon,"rows",AsyncMock(return_value=entries)), patch.object(
                m.addon,"fetch",AsyncMock(return_value=SRT)), patch.object(
                m,"browser_download",AsyncMock(return_value=b"fallback")):
            self.assertEqual(await m.download(page,509,{ident}),b"fallback")

    async def test_prefetch_overlaps_forward_and_cleans_up(self):
        import asyncio
        for fail in (True, False):
            started, finish, closed = asyncio.Event(), asyncio.Event(), asyncio.Event()
            order = []
            async def download(*args):
                try:
                    started.set()
                    await finish.wait()
                    return SRT
                finally:
                    closed.set()
            async def send(dest, key, *args):
                await asyncio.wait_for(started.wait(), 1)
                order.append(key.split(":")[0])
                if fail:
                    raise ConnectionError()
                finish.set()
                return True
            self.p.deliver = send
            with patch.object(m, "collect", AsyncMock(return_value=(PAGE, {"video": 4}))), \
                    patch.object(m, "download", download):
                if fail:
                    with self.assertRaises(ConnectionError):
                        await self.p.one(None, self.reader, 7, -100, 491, True)
                    self.assertEqual(order, ["video"])
                else:
                    await self.p.one(None, self.reader, 7, -100, 491, True)
                    self.assertEqual(order, ["video", "srt"])
                self.assertTrue(closed.is_set())

    async def test_stable_movie_page_without_video_in_srt_mode(self):
        self.rows = [self.header]
        with patch.object(m.asyncio, "sleep", AsyncMock()) as sleep:
            page, _ = await m.collect(self.reader, 7, 491, subtitles_only=True)
            self.assertEqual(page, PAGE)
            self.assertEqual([c.args[0] for c in sleep.await_args_list], [2, 3])

    async def test_sherlock_season_year_and_individual_srts(self):
        page = PAGE.replace("saw-2004", "sherlock-season-3-2014")
        self.rows = [msg(2,"Release 802\n"+page), msg(3,size=500000000),msg(4,size=500000000)]
        self.rows[1].document.file_name = "Sherlock.2010.S03E01.720p.mkv"
        self.rows[2].document.file_name = "Sherlock.2010.S02E01.720p.mkv"
        with patch.object(m.asyncio, "sleep", AsyncMock()):
            _, files = await m.collect(self.reader,7,802)
        self.assertEqual(files, {"3":3})
        self.assertEqual(files.episodes, {1})
        async def rows(path, key):
            ep = int(path.split(":")[-1].split(".")[0])
            self.assertEqual(path, f"/subtitles/series/tt1475582:3:{ep}.json")
            return [{"id":f"tt1475582:3:{ep}-0","lang":"mal",
                     "url":f"https://malayalamsubtitles.org/?wpdmdl=1&imdb_id=tt1475582&type=series&sig=x&season=3&episode={ep}"}]
        with patch.object(m.addon,"rows",rows), patch.object(m.addon,"fetch",AsyncMock(
                side_effect=[SRT+str(i).encode() for i in range(1,4)])):
            pack = await m.download(page,802)
        self.assertEqual([n for n,_ in pack.files], [f"sherlock.S03E0{i}.Malayalam.srt" for i in range(1,4)])
        with self.assertRaises(m.addon.Unavailable):
            await m.addon.series_id(page,802,{"tt1234567"},3)

    async def test_westworld_missing_and_repeated(self):
        page = PAGE.replace("saw-2004", "westworld-season-1-2016")
        files = m.ReleaseFiles()
        self.p.deliver = AsyncMock(return_value=True)
        with patch.object(m.addon,"episode_file",AsyncMock(side_effect=[
                SRT,SRT,m.addon.Unavailable("missing")]+[SRT+bytes([i+48]) for i in range(7)])) as fetch:
            report = await self.p.send_subtitle(None,self.reader,-100,789,True,page,"/789",files)
        fetch.assert_awaited_with("tt0475784",1,10)
        self.assertIn("8 SRT uploaded",report)
        self.assertIn("Missing SRT E02, E03",report)

    async def test_later_season_confirm_year(self):
        page = PAGE.replace("saw-2004","example-season-2-2016")
        rows = [{"id":"tt1234567","type":"series","name":"Example","year":2014}]
        meta = b'{"meta":{"id":"tt1234567","name":"Example","videos":[{"season":2,"released":"2016-01-02"}]}}'
        with patch.object(m.addon,"rows",AsyncMock(return_value=rows)),patch.object(
                m.addon,"fetch",AsyncMock(return_value=meta)):
            self.assertEqual(await m.addon.series_id(page,780,(),2),"tt1234567")
            with self.assertRaises(m.addon.Unavailable):
                await m.addon.series_id(page.replace("2016","2017"),780,(),2)

    async def test_series_report_read_only(self):
        self.reader.get_chat.return_value = NS(id=-100)
        self.p.ledger.count_documents.side_effect = [0,8,0,0]
        message = AsyncMock()
        await self.p.run(NS(history_reader=self.reader), message, ["series"])
        self.assertIn("Sacred Games S1 · 8 SRT",message.reply_text.await_args.args[0])
        self.p.JOBS.update_one.assert_not_called()

    async def test_episode_quality_across_pages(self):
        page = PAGE.replace("saw-2004", "westworld-season-1-2016")
        def video(mid, ep, tag, size=1):
            row = msg(mid, size=size)
            row.document.file_name = f"Westworld.S01E{ep:02d}.{tag}.mkv"
            return row
        pages = {
            "/789": [msg(2,"Release 789\n"+page), video(3,1,"1080p"), video(4,2,"1080P"),
                     video(5,3,"480p",800000000), msg(6,"Next page: /789__page2")],
            "/789__page2": [video(8,1,"720p"),video(9,1,"720p",900000000),
                             video(10,2,"720p",2000000001), video(11,4,"1280x720"),
                             video(12,5,"2160p"), video(13,2,"720p")],
        }
        pages["/789__page2"][-1].has_protected_content = True
        async def send(peer, command, **kwargs):
            rows = pages[command]
            self.rows = [msg(rows[0].id-1)] + rows
            return self.rows[0]
        self.reader.send_message.side_effect = send
        with patch.object(m.asyncio,"sleep",AsyncMock()):
            _, files = await m.collect(self.reader,7,789)
        self.assertEqual(list(files.values()), [8,4,11])
        self.assertIn("E03, E05",files.issue)

    def test_movie_minimum_and_480p(self):
        self.rows[3].document.file_name = "Saw.2004.480P.mkv"
        self.assertEqual(m.parse(self.rows,491)[1],{"4":4})
        self.rows[2].document.file_name = "Saw.2004.mkv"
        self.rows[2].document.height = 480
        self.assertEqual(m.parse(self.rows,491)[1],{})

    async def test_direct_series_srt_and_index(self):
        page = PAGE.replace("english/saw-2004","hindi/sacred-games-season-1-2018")
        docs = [msg(i,size=len(SRT)+1) for i in [2,1,3]]
        for d in docs:
            d.document.file_name = f"S01E{d.id:02d}.srt"
        docs[-1].has_protected_content = True
        _, files = m.parse([msg(10,"Release 788\n"+page),*docs],788)
        self.reader.download_media.side_effect = lambda d, **kw: io.BytesIO(SRT+str(d.id).encode())
        p = self.p
        p.batch_media_key.return_value = "sacred games:s1e1"
        p.deliver = AsyncMock(return_value=True)
        with patch.object(m,"download",AsyncMock()) as web:
            result = await p.send_subtitle(None,self.reader,-100,788,True,page,"/788",files)
            web.assert_not_awaited()
        self.assertIn("Missing SRT E03",result)
        self.assertEqual([c.args[-1].name for c in p.deliver.await_args_list],
            ["sacred-games.S01E01.Malayalam.srt","sacred-games.S01E02.Malayalam.srt"])
        self.assertEqual(p.ledger.update_one.call_count,2)

    async def test_movie_zip_and_direct(self):
        data = io.BytesIO()
        with zipfile.ZipFile(data,"w") as archive:
            archive.writestr("Subs/movie.srt",SRT)
        for ext, body in [("zip",data.getvalue()),("srt",SRT)]:
            doc = msg(3,size=len(body))
            doc.document.file_name = f"movie.{ext}"
            _, files = m.parse([self.header,doc],491)
            self.reader.download_media.return_value = io.BytesIO(body)
            self.p.deliver = AsyncMock(return_value=True)
            with patch.object(m,"download",AsyncMock()) as web:
                await self.p.send_subtitle(None,self.reader,-100,491,True,PAGE,"/491",files)
                web.assert_not_awaited()
            self.assertEqual(self.p.deliver.await_args.args[-1].getvalue(),SRT)

    async def test_repair_list_skips_gaps_preserves_job(self):
        p = self.p
        self.reader.get_chat.return_value = NS(id=-100,type=p.enums.ChatType.CHANNEL)
        self.reader.get_users.return_value = NS(id=7,is_bot=True)
        p.process_release = AsyncMock(return_value="ok")
        with patch.object(m.asyncio,"sleep",AsyncMock()):
            await p.run(NS(history_reader=self.reader),AsyncMock(),["repair","728","788","728"])
        self.assertEqual([c.args[-3:] for c in p.process_release.await_args_list],
                         [(728,True,True),(788,True,True)])
        p.JOBS.update_one.assert_not_called()
