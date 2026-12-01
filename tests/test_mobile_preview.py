"""Verify mobile EVE import and the preview timing without a game installation."""

from io import BytesIO
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tools'))
import ub_chart as uc
import ub_mobile as mobile
import ub_preview as preview


EVE = b'''       0,MEASURE ,       0
       0,TEMPO   ,  500000
      75,PLAY    ,       3
     150,TEMPO   ,  400000
     180,LONG    ,   15441
     300,END     ,       0
'''


class MobilePreviewTests(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory(prefix='mobile-preview-', dir=Path(__file__).parent)
        self.addCleanup(work.cleanup)
        self.root = Path(work.name)
        self.eve = self.root / 'test.eve'
        self.eve.write_bytes(EVE)

    def test_local_save_retains_original_and_maps_tap_tempo_and_hold(self):
        entry = mobile.Entry(str(self.eve), 'Test', 'Composer', 'Editor', 'EXT', '44325384')
        location = Path(mobile.save_download(entry, self.root / 'cache'))
        self.assertEqual((location / 'chart.eve').read_bytes(), EVE)
        original, = preview.load_file(location / 'chart.eve')
        retained, = preview.load_file(location / 'chart.mc')
        self.assertEqual(len(original.notes), 2)
        a, b = original.notes
        self.assertEqual((a.start, a.panel), (.25, 3))
        self.assertEqual((b.start, b.panel, b.end, b.tail), (.6, 1, .8, 5))
        for before, after in zip(original.notes, retained.notes):
            self.assertAlmostEqual(before.start, after.start)
            self.assertAlmostEqual(before.end, after.end)
            self.assertEqual((before.panel, before.tail), (after.panel, after.tail))
        self.assertEqual(str(location), mobile.save_download(entry, self.root / 'cache'))

    def test_https_catalog_resolves_chart_and_reads_no_session_credentials(self):
        listing = json.dumps({'version': 1, 'charts': [
            {'title': 'Demo', 'file': 'demo.eve', 'lab_id': '44325384'}]}).encode()

        class Response(BytesIO):
            def __init__(self, url, data):
                super().__init__(data)
                self.url = url

            def geturl(self):
                return self.url

        calls = []

        def request(req, timeout):
            calls.append(req.full_url)
            self.assertIsNone(req.get_header('Authorization'))
            return Response(req.full_url, listing if req.full_url.endswith('.json') else EVE)

        with patch.object(mobile, 'urlopen', request):
            entry, = mobile.catalog('https://example.test/charts/catalog.json')
            events, _ = mobile.fetch_chart(entry)
        self.assertEqual(calls, ['https://example.test/charts/catalog.json',
                                 'https://example.test/charts/demo.eve'])
        self.assertEqual(preview.from_eve(events, entry.difficulty).notes[-1].tail, 5)

    def test_invalid_payload_and_official_links_are_distinct(self):
        bad = self.root / 'not-a-chart.txt'
        bad.write_text('<html>metadata only</html>', encoding='utf-8')
        with self.assertRaisesRegex(ValueError, 'EVE'):
            mobile.fetch_chart(mobile.catalog(str(bad))[0])
        url = mobile.lab_page('44325384')
        self.assertEqual(mobile.lab_page(url), url)
        with self.assertRaises(ValueError):
            mobile.lab_page('https://example.test/fumen_detail.html?sid=44325384')

    def test_builtin_lab_metadata_is_browsable_without_a_custom_source(self):
        entries = mobile.bundled_lab_entries()
        known = {entry.lab_id: entry for entry in entries}
        self.assertEqual(len(known), len(entries))
        self.assertEqual(known['15462633'].title, 'Snow Goose')
        self.assertTrue(all(mobile.lab_page(e.lab_id).startswith(mobile.LAB_DETAIL) for e in entries))
        self.assertTrue(all(not e.source for e in entries))

    def test_ranking_reads_only_official_detail_links(self):
        page = '''<a href="https://example.test/game/jubeat/lab/p/fumen_detail.html?sid=52001234">Other</a>
        <a href="./fumen_detail.html?sid=52001235"><b>EDIT 名</b>
        <p>Chart Song / Composer</p><p>作成者名：Editor</p></a>
        <a href="fumen_detail.html?sid=52001235"><img alt=""></a>
        <a href="fumen_detail.html?sid=15462633"><img alt=""></a>'''.encode()
        with patch.object(mobile, '_read', return_value=page) as fetch:
            entries = mobile.official_catalog()
        fetch.assert_called_once_with(mobile.LAB_RANKING, mobile._CATALOG_LIMIT, timeout=6)
        self.assertEqual([e.lab_id for e in entries], ['52001235', '15462633'])
        self.assertEqual((entries[0].title, entries[0].chart_title, entries[0].author),
                         ('Chart Song', 'EDIT 名', 'Editor'))
        self.assertEqual(entries[1].title, 'Snow Goose')


if __name__ == '__main__':
    unittest.main()
