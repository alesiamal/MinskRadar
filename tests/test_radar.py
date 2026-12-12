import unittest
from datetime import date
import radar
from unittest.mock import patch, MagicMock

class RadarTests(unittest.TestCase):
    def test_midnight(self):
        d = radar.parse('12.12 22:00 – 05:00 вход 60 BYN',date(2026,12,12))
        self.assertEqual(d['end'],'2026-12-13T05:00')
        self.assertEqual(d['price'],60)

    def test_new_year(self):
        d = radar.parse('01.01 в 9:30',date(2026,12,30))
        self.assertEqual(d['start'],'2027-01-01T09:30')
        self.assertIsNone(d['end'])

    def test_change(self):
        d = radar.parse('Отмена 31.02',date(2026,2,1))
        self.assertTrue(d['change'])
        self.assertIsNone(d['date'])
        self.assertIsNone(d['price'])

    def test_replay(self):
        row = dict(username='echo.minsk',takenAt='2026-12-12T10:00:00Z',kind='story',storyId='4050467666982761018')
        seen = set()
        args = [{'echo.minsk':'ЭХО'},seen,[dict(id='MR-0001',stories=[row['storyId']])]]
        items,errors = radar.process([row,row],*args,lambda r:'12.12 22:00')
        self.assertEqual(len(items),1)
        self.assertFalse(errors)
        self.assertEqual(items[0]['possibleDuplicates'],['MR-0001'])
        self.assertEqual(radar.process([row],*args)[0],[])

    def test_retry(self):
        seen = set()
        row = dict(username='echo.minsk',kind='story',takenAt='bad')
        _,errors = radar.process([row],{'echo.minsk':''},seen,[])
        self.assertTrue(errors)
        self.assertFalse(seen)

    def test_media_restriction(self):
        with self.assertRaises(ValueError):
            radar.media('https://localhost/a',None)

    @patch('radar.time.sleep')
    @patch('radar.build_opener')
    def test_http(self, opener, sleep):
        url='https://p-w.insnoop.com/sample?private=test'
        call=opener.return_value.open
        response=MagicMock()
        response.__enter__.return_value.read.return_value=b'photo'
        call.side_effect=[radar.HTTPError(url,503,'busy',{},None),response]
        target=MagicMock()
        radar.media(url,target)
        target.write_bytes.assert_called_once_with(b'photo')
        sleep.assert_called_once()
        call.side_effect=radar.HTTPError(url,403,'denied',{},None)
        row=dict(username='echo.minsk',kind='story',takenAt='2026-12-12T10:00:00Z',imageUrl=url,mediaType='image')
        _,errors=radar.process([row],{'echo.minsk':''},set(),[])
        self.assertEqual(call.call_count,3)
        self.assertEqual(errors[0][1],'HTTP 403')
        self.assertNotIn('private',str(errors))
