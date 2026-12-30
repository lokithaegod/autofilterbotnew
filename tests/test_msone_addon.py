import io
import json
import unittest
import zipfile
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, patch

from helpers import msone as m
from helpers import msone_addon as a

PAGE = "https://malayalamsubtitles.org/languages/english/saw-2004/"
ID = "tt0387564"
URL = f"https://malayalamsubtitles.org/?wpdmdl=9282&source=nuvio&imdb_id={ID}&type=movie&sig=sample"
ENTRY = {"id": ID + "-0", "lang": "mal", "url": URL, "label": "Saw.I.2004.720p.BrRip.Msone.srt"}
SRT = "1\n00:00:00,120 --> 00:00:01,400\nമലയാളം\n".encode()


class Addon(unittest.IsolatedAsyncioTestCase):
    async def test_verified_release_direct_and_archive(self):
        archive = io.BytesIO()
        with zipfile.ZipFile(archive, "w") as z:
            z.writestr("folder/a.srt", SRT)
            z.writestr("other.txt", "ignored")
        for payload in (SRT, archive.getvalue()):
            meta = json.dumps({"subtitles": [dict(ENTRY, lang="eng"), ENTRY]}).encode()
            with patch.object(a, "fetch", AsyncMock(side_effect=[meta, payload])) as fetch, patch.object(
                    m, "browser_download", AsyncMock()) as browser:
                self.assertEqual(await m.download(PAGE, 491), SRT)
                self.assertEqual(fetch.await_args_list[0].args[0], a.API + "/subtitles/movie/tt0387564.json")
                self.assertEqual(fetch.await_args.args[0], URL)
                browser.assert_not_awaited()

    async def test_catalog(self):
        page = PAGE.replace("saw-2004", "example-title-2018")
        match = {"name": "Example Title", "releaseInfo": "2018", "id": "tt1234567"}
        with patch.object(a, "rows", AsyncMock(return_value=[match, dict(match, releaseInfo="2019"),
                          dict(match, type="series"), dict(match, name="Example")])) as rows:
            self.assertEqual(await a.resolve(page, 491, ()), "tt1234567")
            rows.assert_awaited_once_with("/catalog/movie/msone-movies/search=example%20title.json", "metas")
            rows.return_value = [match, dict(match, id="tt1234568")]
            with self.assertRaises(a.Unavailable):
                await a.resolve(page, 492, ())

    async def test_verified_reply(self):
        msg = NS(text="Release 492 " + PAGE, document=None, video=None,
                 entities=[NS(url="https://www.imdb.com/title/tt1234567/")])
        page, files = m.parse([msg], 492)
        self.assertEqual(await a.resolve(page, 492, files.imdb_ids), "tt1234567")
        with self.assertRaises(a.Unavailable):
            await a.resolve(page, 491, files.imdb_ids)
        with self.assertRaises(a.Unavailable):
            await a.resolve(page.replace("saw", "saw-s01e02"), 492, files.imdb_ids)

    async def test_reject_wrong_or_ambiguous_subtitles(self):
        for entries in ([], [ENTRY, dict(ENTRY, url=URL.replace("9282", "9283"))], [dict(ENTRY, lang="eng")],
                        [dict(ENTRY, url=URL.replace(ID, "tt1234567"))],
                        [dict(ENTRY, url=URL.replace(".org", ".org.example.com"))],
                        [dict(ENTRY, url=URL.replace("https:", "http:"))]):
            with patch.object(a, "rows", AsyncMock(return_value=entries)), patch.object(
                    a, "fetch", AsyncMock()) as fetch, self.assertRaises(a.Unavailable):
                await a.download(PAGE, 491)
            fetch.assert_not_awaited()

    async def test_curl_status_size_and_secret(self):
        proc = NS(returncode=0, communicate=AsyncMock(return_value=(SRT + b"\n200", None)))
        with patch.object(a.asyncio, "create_subprocess_exec", AsyncMock(return_value=proc)) as launch:
            self.assertEqual(await a.fetch(URL, "SRT"), SRT)
            self.assertNotIn(URL, launch.await_args.args)
            self.assertIn(URL.encode(), proc.communicate.await_args.args[0])
            for body in (b"denied\n403", b"redirect\n302", b"x" * (a.LIMIT + 1) + b"\n200"):
                proc.communicate.return_value = (body, None)
                with self.assertRaises(a.Unavailable):
                    await a.fetch(URL, "SRT")
            with self.assertRaises(a.Unavailable):
                await a.fetch(URL + '\nurl = "invalid"', "SRT")

    async def test_failure_diagnostics(self):
        with patch.object(a, "fetch", AsyncMock(side_effect=a.Unavailable("subtitles HTTP 403"))), patch.object(
                m, "browser_download", AsyncMock(side_effect=m.Problem("Release page HTTP 403"))):
            with self.assertRaisesRegex(m.Problem, "Add-on subtitles HTTP 403 .*Release page HTTP 403"):
                await m.download(PAGE, 491)

    async def test_missed_releases(self):
        for n, slug, ident in [(492, "death-by-hanging-1968", "tt0063198"),
                               (493, "memories-of-underdevelopment-1968", "tt0063291")]:
            page = PAGE.replace("saw-2004", slug)
            entry = dict(ENTRY, id=ident+"-0", url=URL.replace(ID, ident))
            with patch.object(a, "fetch", AsyncMock(side_effect=[
                    json.dumps({"subtitles": [entry]}).encode(), SRT])) as fetch:
                self.assertEqual(await m.download(page, n), SRT)
                self.assertEqual(fetch.await_args_list[0].args[0], a.API + "/subtitles/movie/"+ident+".json")
            with self.assertRaises(a.Unavailable):
                await a.resolve(page, n, {ID})

    async def test_secondary_catalog(self):
        page = PAGE.replace("saw-2004", "death-by-hanging-1968")
        movie = {"id": "tt0063198", "name": "Death by Hanging", "releaseInfo": "1968"}
        for first in ([], a.Unavailable("unavailable"), [dict(movie, releaseInfo="")]):
            with patch.object(a, "rows", AsyncMock(side_effect=[first, [movie]])) as rows:
                self.assertEqual(await a.resolve(page, 999, ()), movie["id"])
                self.assertEqual(rows.await_args.args, ("/catalog/movie/top/search=death%20by%20hanging.json",
                                                        "metas", a.CINEMETA))
        for second in ([dict(movie, releaseInfo="1969")], [dict(movie, type="series")],
                       [movie, dict(movie, id=ID)], [dict(movie, id=ID)]):
            with patch.object(a, "rows", AsyncMock(side_effect=[[dict(movie, releaseInfo="")], second])):
                if len(second) == 2:
                    self.assertEqual(await a.resolve(page, 999, ()), movie["id"])
                else:
                    with self.assertRaises(a.Unavailable):
                        await a.resolve(page, 999, ())

    def test_catalog_variations(self):
        items = [{"title": "Café (2001)", "imdbId": ID}, {"name": "Cafe (2002)", "id": "tt1234567"}]
        self.assertEqual(a.candidates(items, "cafe", "2001"), ({ID}, set()))

    async def test_unicode_and_zipped_subtitles(self):
        for encoding in ("utf-16", "utf-16-le", "utf-16-be", "utf-32", "utf-32-le", "utf-32-be"):
            data = SRT.decode().encode(encoding)
            archive = io.BytesIO()
            with zipfile.ZipFile(archive, "w") as z:
                z.writestr("movie.srt", data)
            for body in (data, archive.getvalue()):
                with patch.object(a, "download", AsyncMock(return_value=body)), patch.object(
                        m, "browser_download", AsyncMock()) as fallback:
                    self.assertEqual(await m.download(PAGE, 491), SRT)
                    fallback.assert_not_awaited()
        bom = b"\xef\xbb\xbf" + SRT
        self.assertEqual(m.subtitle(bom), bom)
        with self.assertRaisesRegex(m.Problem, "invalid utf-8"):
            m.subtitle(SRT + b"\xff")
        with self.assertRaises(m.Problem):
            m.subtitle(SRT.decode().replace("മലയാളം", "English").encode("utf-16"))

    async def test_duplicate_file_id_and_language(self):
        same = dict(ENTRY, id=ID+"-1", lang="ML-IN", url=URL.replace("sample", "other"))
        with patch.object(a, "rows", AsyncMock(return_value=[ENTRY, same])), patch.object(
                a, "fetch", AsyncMock(return_value=SRT)) as fetch:
            self.assertEqual(await a.download(PAGE, 491), SRT)
            fetch.assert_awaited_once_with(URL, "SRT")
        for entries, reason in [([], "0 Malayalam tracks"), ([same, dict(ENTRY,
                url=URL.replace("9282", "1234"))], "2 different Malayalam files")]:
            with patch.object(a, "rows", AsyncMock(return_value=entries)), self.assertRaisesRegex(
                    a.Unavailable, reason):
                await a.download(PAGE, 491)

    async def test_compressed_and_invalid_responses(self):
        import gzip
        proc = NS(returncode=0, communicate=AsyncMock(return_value=(gzip.compress(SRT)+b"\n200", None)))
        with patch.object(a.asyncio, "create_subprocess_exec", AsyncMock(return_value=proc)):
            self.assertEqual(await a.fetch(URL, "SRT"), SRT)
            proc.communicate.return_value = (gzip.compress(b"x" * (a.LIMIT+1))+b"\n200", None)
            with self.assertRaisesRegex(a.Unavailable, "gzip size"):
                await a.fetch(URL, "SRT")
        with patch.object(a, "fetch", AsyncMock(return_value=b"\x80")), self.assertRaisesRegex(
                a.Unavailable, "Invalid subtitles JSON"):
            await a.rows("/test", "subtitles")
