"""Offline tests for the public Lab. chart route."""

import json
from pathlib import Path
import sys
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'server'))
import ublab_public as public


class PublicChartTest(unittest.TestCase):
    seq_id = '12600490'

    def test_visibility_requires_the_exact_id_inside_a_public_card(self):
        parser = public.DetailPage()
        parser.feed('<div class="seq_id">12600490</div>'
                    '<div class="fumen_info"><div class="seq_id">126004901</div></div>'
                    '<div class="fumen_info"><div class="seq_id">(譜面ID：32314060)</div></div>')
        self.assertEqual({'32314060'}, parser.chart_ids)

    def test_unlisted_chart_never_calls_the_private_relay(self):
        charts = public.PublicCharts('local-test-only')
        with mock.patch.object(public, 'is_public', return_value=False):
            with mock.patch.object(public.urllib.request, 'build_opener') as opener:
                self.assertEqual(404, charts.get(self.seq_id)[0])
        opener.assert_not_called()

    def test_public_chart_exposes_only_chart_fields_and_reuses_cache(self):
        charts = public.PublicCharts('local-test-only')
        eve = '0,TEMPO,266667\n100,PLAY,8\n'
        body = {'ok': True, 'chart': {'fumen_data': eve, 'level': 10, 'session': 'private-data'}}
        with mock.patch.object(public, 'is_public', return_value=True) as visible:
            with mock.patch.object(public.urllib.request, 'build_opener') as opener:
                request = opener.return_value.open
                response = request.return_value.__enter__.return_value
                response.read.return_value = json.dumps(body).encode()
                expected = (200, {'ok': True, 'chart': {'fumen_id': self.seq_id,
                                                       'fumen_data': eve, 'level': 10}})
                self.assertEqual(expected, charts.get(self.seq_id))
                self.assertEqual(expected, charts.get(self.seq_id))
        visible.assert_called_once_with(self.seq_id)
        request.assert_called_once()
        forwarded = request.call_args[0][0]
        self.assertEqual(public.PRIVATE_RELAY + '/chart/' + self.seq_id, forwarded.full_url)
        self.assertEqual('local-test-only', forwarded.get_header('X-ub-key'))
        self.assertNotIn('X-ub-key', forwarded.headers)
