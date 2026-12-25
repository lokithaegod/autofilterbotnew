"""Offline job safety checks with Telegram/MongoDB doubles and local FFmpeg."""
import asyncio
from contextlib import chdir
from pathlib import Path
import os
import subprocess
import sys
import tempfile
import unittest
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, MagicMock, patch

with patch.dict(sys.modules, {k:MagicMock() for k in (
        "pyrogram","pyrogram.types","pyromod.exceptions","pyromod.types","pymongo","PIL",
        "__init__","config","helpers.utils","helpers.database","helpers.display_progress",
        "helpers.telegram_flood","ffmpeg")}):
    sys.modules["pyrogram.errors"] = NS(InternalServerError=RuntimeError, FloodWait=RuntimeError, RPCError=RuntimeError)
    from helpers.repair import repair, SubtitleInputError
    from helpers.highlights import highlights
    from helpers.destination import matches
    from helpers.output_name import suggested_name
    from helpers import job_sync as jobs
    from helpers import media_cleanup as cleanup
    from helpers.ffmpeg_helper import MergeAudio, probe_media
    from plugins import channel_mux as channel
    from plugins import batch_subtitles as batch
    from plugins import cine_controls as controls


class Safety(unittest.IsolatedAsyncioTestCase):
    def test_identity_and_names(self):
        self.assertFalse(matches("മാല.2020.mkv",100,"മൂല.2020.mkv",100))
        self.assertTrue(matches("മാല.2020.mkv",100,"മാല.2020.mkv",10000100))
        self.assertFalse(matches("മാല.2020.mkv",100,"മാല.2020.mkv",10000101))
        self.assertEqual(suggested_name("@Unknown_The.House.2013.720p.Extended.mkv"),
                         "@Cine_budd_y.The.House.2013.720p.Extended.mkv")

    def test_repairs(self):
        raw = ("7\n00:00:02.000 --> 00:00:03.000\nB\n"
               "8\n-00:00:00,010 --> 00:00:02,030\nമലയാളം\n\n"
               "9\n00:00:02,000 --> 00:00:03,000\nB\n\n"
               "10\n00:00:04,000 --> 00:00:05,000\n\n").encode("utf-16")
        cues, changes = repair(raw)
        self.assertEqual(cues,[(0,2000,"മലയാളം"),(2000,3000,"B")])
        for word in ("duplicates","overlaps","empty","order","negative","separators","UTF-16","renumbered"):
            self.assertIn(word, changes)
        with self.assertRaises(SubtitleInputError):
            repair(b"1\n00:00:03,000 --> 00:00:01,000\nBad")

    async def test_changed_post(self):
        post = dict(_id="1:file:old",name="A.mkv",chat_id=1,message_id=5,file_size=123)
        media = NS(file_name="A.mkv",file_size=123,file_unique_id="new")
        msg = NS(chat=NS(id=1),empty=False,video=media,id=5)
        client = NS(get_messages=AsyncMock(return_value=msg))
        for role in ("video","subtitle"):
            with self.assertRaises(channel.SourceChanged):
                await channel.download_post(client,post,Path("."),role,MagicMock())
        with self.assertRaises(jobs.ReviewRequired):
            await batch.refresh_item(client,1,[5,"A.mkv","old",123],False)

    async def test_review_scoped(self):
        self.assertEqual(await jobs.prepare(None,3,"original",None,"file.srt","movie"),"file.srt")
        q = asyncio.Queue(1)
        with patch.dict(jobs.waiting,{"token":(3,{"original"},q)}):
            for uid,choice in ((4,"original"),(3,"mux")):
                self.assertNotEqual(jobs.decide(uid,"token",choice),"Selected")
            self.assertEqual(jobs.decide(3,"token","original"),"Selected")
            self.assertNotEqual(jobs.decide(3,"token","original"),"Selected")

    def test_season(self):
        files = [(None,"Show.S01E01.720p.mkv",False),(None,"Show.S01E03.1080p.mkv",False),
                 (None,"Show.S02E01.srt",True)]
        text = controls.season_report(files,[("test",files[0],files[2])])
        for phrase in ("Missing 1","Mixed quality","Multiple seasons","Check pair","0 subs"):
            self.assertIn(phrase,text)

    def test_cleanup(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            folder = root/"channel-mux"/"-123_5"
            folder.mkdir(parents=True)
            os.utime(folder,(10,10))
            with patch.object(cleanup,"channel_protected",return_value=True):
                self.assertEqual(cleanup.remove_expired_media(root,100000)[0],0)
            with patch.object(cleanup,"channel_protected",return_value=False):
                self.assertEqual(cleanup.remove_expired_media(root,100000)[0],1)

    async def test_queue_scope(self):
        with patch.object(controls,"Config",NS(OWNER=10)), patch.object(controls,"posts") as posts:
            m = NS(from_user=NS(id=4))
            await controls.queue(None,m,["remove","7"])
            self.assertEqual(posts.update_one.call_args.args[0]["approved_by"],4)
            self.assertEqual(posts.update_one.call_args.args[0]["state"],"pending")
            await controls.queue(None,m,["retry","7"])
            self.assertEqual(posts.update_one.call_count,1)
            m.from_user.id = 10
            await controls.queue(None,m,["retry","7"])
            self.assertEqual(posts.update_one.call_args.args[0]["state"],"failed")

    async def test_media(self):
        with tempfile.TemporaryDirectory() as tmp, chdir(tmp):
            Path("downloads/7").mkdir(parents=True)
            subprocess.run(["ffmpeg","-v","error","-f","lavfi","-i","color=size=160x90:rate=10",
                            "-f","lavfi","-i","sine","-t","31","-c:v","libx264","-threads","1",
                            "-c:a","aac","in.mkv"],check=True)
            output = await MergeAudio("in.mkv",["in.mkv","in.mkv"],7)
            audio = [s for s in (await probe_media(output))["streams"] if s["codec_type"]=="audio"]
            self.assertEqual([s["disposition"]["default"] for s in audio],[0,1])
            cues = [(i*1000,i*1000+1000,"മലയാളം") for i in (5,15,25)]
            for burn in (True,False):
                async with highlights("in.mkv",cues,31000,burn=burn) as path:
                    info = await probe_media(path)
                    self.assertAlmostEqual(float(info["format"]["duration"]),30,delta=.3)
                    self.assertEqual(any(s["codec_type"]=="subtitle" for s in info["streams"]),not burn)

    async def test_restore_never_replays_uploads(self):
        stored = {"uid":7,"_id":"batch","jobs":[
            {"state":"sent"},{"state":"sending"},
            {"state":"waiting","label":"bad","video":[9],"sub":[8]},
            {"state":"waiting","label":"good","video":[3],"sub":[4]}]}
        message = NS(id=123,from_user=NS(id=7))
        async def refresh(client,uid,item,subtitle):
            if item[0] == 9:
                raise jobs.ReviewRequired("File changed")
            return (None,str(item[0]),subtitle)
        with patch.dict(batch.batches,{},clear=True), patch.object(batch.ops,"saved") as saved, \
                patch.object(batch,"refresh_item",side_effect=refresh) as get, \
                patch.object(batch,"send_summary",AsyncMock()), patch.object(batch,"batch_approval_prompt",AsyncMock()):
            saved.find_one.return_value = stored
            await batch.restore(None,message)
            self.assertEqual(get.await_count,3)
            self.assertEqual([p[0] for p in batch.batches[7].pairs],["good"])
            self.assertEqual(saved.update_one.call_args.args[1]["$set"],{"jobs.2.state":"changed"})

    async def test_review_decision_and_safe_auto(self):
        video = NS(summary=lambda:"video")
        cues = [(1,3000,"മലയാളം")]
        result = NS(cues=cues,review=[],sections=[(0,0)])
        client = NS(send_message=None)
        async def choose(*a,**kw):
            token = next(iter(jobs.waiting))
            self.assertEqual(jobs.decide(7,token,"original"),"Selected")
        with tempfile.TemporaryDirectory() as tmp, patch.object(jobs,"analyze",AsyncMock()) as analyze, \
                patch.object(jobs,"paced_send",AsyncMock(side_effect=choose)) as send:
            path = str(Path(tmp)/"input.srt")
            analyze.return_value = video,cues,(result,False),"Needs review"
            self.assertEqual(await jobs.prepare(client,7,"review","movie",path,"A"),path)
            self.assertFalse(jobs.waiting)
            analyze.return_value = video,cues,(result,True),"Good"
            corrected = await jobs.prepare(client,7,"review","movie",path,"A")
            self.assertEqual(repair(Path(corrected).read_bytes())[0],cues)
            self.assertEqual(send.await_count,1)
            self.assertEqual(await jobs.prepare(client,7,"manual","movie",path,"A"),path)

    async def test_skip_cannot_interrupt_upload(self):
        job = {"token":"current","_id":"job"}
        task = MagicMock()
        with patch.object(controls,"Config",NS(OWNER=10)), patch.object(controls,"posts") as posts:
            posts.update_one.return_value.modified_count = 0
            await controls.queue(NS(current_channel=(job,task)),NS(from_user=NS(id=10)),["skip"])
            self.assertEqual(posts.update_one.call_args.args[0]["state"],"processing")
            task.cancel.assert_not_called()

    async def test_daily_owner_totals(self):
        with patch.object(batch.ops,"stats") as stats:
            stats.find_one.return_value = dict(sent=8,synced=2,freed=1_500_000_000,duplicates=3)
            text = await batch.ops.report("2026-12-25")
            for phrase in ("Sent 8","synced 2","1.50 GB","duplicates 3"):
                self.assertIn(phrase,text)
