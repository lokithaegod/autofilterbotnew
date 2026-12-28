import unittest
from unittest.mock import patch, AsyncMock, MagicMock
from helpers import store_imdb as im


class Reports(unittest.IsolatedAsyncioTestCase):
    def test_list(self):
        base = [b'1',b'movie',b'Film',b'',b'0',b'2026',b'',b'',b'Drama']
        items = [base,[b'2',b'tvSeries',b'Show']+base[3:],base[:-1]+[b'Animation'],[b'3']+base[1:5]+[b'2025']+base[6:]]
        with patch.object(im,'rows',side_effect=[items,[[b'2',b'7',b'4']]]):
            doc,count = im.report(2026)
        self.assertEqual(count,2)
        self.assertEqual(doc.getvalue().decode().splitlines(),[im.CREDIT,'','[series] Show (2026)','Film (2026)'])

    async def test_cancel(self):
        db,client = MagicMock(),AsyncMock()
        db.find_one.return_value = None
        with patch.object(im,'report',return_value=(None,2)):
            await im.tick(db,client,42,dict(token='a',year=2026))
        client.send_document.assert_not_called()
