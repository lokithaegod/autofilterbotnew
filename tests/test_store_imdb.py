import unittest
from unittest.mock import patch, AsyncMock, MagicMock
from helpers import store_imdb as im


class Reports(unittest.IsolatedAsyncioTestCase):
    def test_list(self):
        base = [b'1',b'movie',b'Film',b'',b'0',b'2026',b'',b'',b'Drama']
        items = [base,[b'2',b'tvSeries',b'Show']+base[3:],[b'4',b'movie',b'Cartoon']+base[3:-1]+[b'Animation'],[b'5',b'movie',b'Adult',b'',b'1']+base[5:],[b'3']+base[1:5]+[b'2025']+base[6:]]
        with patch.object(im,'rows',side_effect=[items,[[b'2',b'7',b'4']]]):
            docs,count = im.report(2026)
        self.assertEqual(count,3)
        self.assertEqual(docs[0].getvalue().decode().splitlines(),[im.CREDIT,'','[series] Show (2026)','Cartoon (2026)','Film (2026)'])

    async def test_cancel(self):
        db,client = MagicMock(),AsyncMock()
        db.find_one.return_value = None
        with patch.object(im,'report',return_value=([object()],2)):
            await im.tick(db,client,42,dict(token='a',year=2026))
        client.send_document.assert_not_called()

    def test_eta(self):
        self.assertIn("45%",im.estimate("basics",50,100,45))
        self.assertIn("55s left",im.estimate("basics",50,100,45))
        self.assertIn("elapsed",im.estimate("ratings",10,0,60))

    def test_split(self):
        items = ([str(i).encode(),b'movie',b'A'*95,b'',b'0',b'2026',b'',b'',b'Animation'] for i in range(11000))
        with patch.object(im,'rows',side_effect=[items,[]]):
            docs,count = im.report(2026)
        self.assertEqual(len(docs),2)
        self.assertTrue(all(len(d.getvalue())<=1000000 for d in docs))
        self.assertEqual(sum(d.getvalue().count(b'(2026)') for d in docs),count)

    async def test_progress(self):
        db,client = MagicMock(),AsyncMock()
        with patch.object(im,'report',return_value=([object()],2)):
            await im.tick(db,client,42,dict(token='a',year=2026))
        self.assertIn("100%",client.send_message.return_value.edit_text.await_args.args[0])

    def test_gzip_streams_with_progress(self):
        import gzip
        import io
        def stream(row):
            data = gzip.compress(b"tconst\tfields\n" + row)
            response = io.BytesIO(data)
            response.headers = {"Content-Length":str(len(data))}
            return response
        events = []
        with patch.object(im, "urlopen", side_effect=[
            stream(b"tt1\tmovie\tExample\tExample\t0\t2026\t-\t90\tAnimation\n"),
            stream(b"tt1\t8.1\t10\n")
        ]):
            docs,count = im.report(2026,events.append)
        self.assertEqual(count,1)
        self.assertIn(b"Example (2026)",docs[0].read())
        self.assertTrue(any("ratings" in text for text in events))

    def test_language_filter(self):
        items = [[key,b'movie',key,b'',b'0',b'2026',b'',b'',b'Animation'] for key in (b'tt1',b'tt2',b'tt3',b'tt4')]
        with patch.object(im,'rows',side_effect=[items,[[b'tt4',b'7',b'100']]]), patch.object(im,'lookup',return_value={b'tt1':{'ml','ta'},b'tt2':{'de'},b'tt4':{'ko'}}):
            docs,count = im.report(2026,codes=im.languages(['ML','ko','ta','ml']))
        self.assertEqual(count,2)
        self.assertEqual(docs[0].getvalue().decode().splitlines()[2:],['tt4 (2026)','tt1 (2026)'])
        self.assertIn('unknown',docs[1].name)
        self.assertIn(b'tt3',docs[1].read())
        with self.assertRaises(ValueError):
            im.languages(['bad'])
