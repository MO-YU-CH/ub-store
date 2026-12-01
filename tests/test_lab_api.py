"""Offline checks for the Lab. API client (no network, no device)."""

import gzip
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tools'))

import ub_lab
import ub_mobile
from ub_mobile_gui import MobilePage


def reply(command, result, code=200, message=''):
    return ub_lab._encode({'commandName': command, 'resultCode': code, 'result': result,
                           'errorCode': '', 'errorMessage': message}, ub_lab.KEY_RESPONSE)


class EnvelopeTest(unittest.TestCase):
    def test_round_trip_survives_unicode(self):
        payload = {'ssid': '', 'command_name': 'lab.DownloadSeq',
                   'params': {'fumen_id': '12600490', 'name': '譜面・テスト'}}
        body = ub_lab._encode(payload, ub_lab.KEY_REQUEST)
        self.assertEqual(payload, ub_lab._decode(body, ub_lab.KEY_REQUEST))

    def test_padding_is_not_padding_on_plain_short_body(self):
        body = ub_lab._encode({'a': 1}, ub_lab.KEY_REQUEST)
        self.assertGreater(len(body), 32)
        self.assertEqual(0, (len(body) - 16) % 16)

    def test_short_body_is_rejected(self):
        with self.assertRaises(ValueError):
            ub_lab._decode(b'\x00' * 8, ub_lab.KEY_RESPONSE)


class SeqPageTest(unittest.TestCase):
    def test_accepts_id_and_share_link(self):
        self.assertEqual('12600490', ub_lab.seq_page('12600490'))
        self.assertEqual('12600490', ub_lab.seq_page(
            'https://p.eagate.573.jp/game/jubeat/lab/p/fumen_detail.html?sid=12600490'))

    def test_rejects_other_input(self):
        for value in ('', '1260049', '123456789', 'abc', 'https://example.com/?sid=12600490'):
            with self.assertRaises(ValueError):
                ub_lab.seq_page(value)


class AccountTest(unittest.TestCase):
    def setUp(self):
        self.account = ub_lab.Account('token-value', 'device-value')

    def test_sign_in_reads_ssid(self):
        with mock.patch.object(self.account, '_post',
                               return_value=reply('account.SignIn', {'ssid': 'SSID-1'})):
            self.assertEqual('SSID-1', self.account.sign_in())
        self.assertEqual('SSID-1', self.account.ssid())

    def test_sign_in_without_credentials(self):
        with self.assertRaises(ValueError):
            ub_lab.Account('', 'device-value').sign_in()

    def test_sign_in_failure_is_reported(self):
        with mock.patch.object(self.account, '_post',
                               return_value=reply('account.SignIn', [], 401, 'ACC-112')):
            with self.assertRaises(RuntimeError) as caught:
                self.account.sign_in()
        self.assertIn('ACC-112', str(caught.exception))

    def test_expired_session_signs_in_again_once(self):
        self.account._ssid = 'SSID-OLD'
        self.account._expires = 0
        with mock.patch.object(self.account, '_post',
                               return_value=reply('account.SignIn', {'ssid': 'SSID-NEW'})):
            self.assertEqual('SSID-NEW', self.account.ssid())

    def test_call_retries_after_unauthorised(self):
        self.account._ssid = 'SSID-OLD'
        self.account._expires = 1e12
        answers = [reply('lab.GetMyList', [], 401, 'ACC-112'),
                   reply('account.SignIn', {'ssid': 'SSID-NEW'}),
                   reply('lab.GetMyList', {'mylist': []})]
        with mock.patch.object(self.account, '_post', side_effect=answers) as post:
            self.assertEqual(200, self.account.call('lab.GetMyList')['resultCode'])
        self.assertEqual(3, post.call_count)
        self.assertEqual('SSID-NEW', self.account.ssid())


class PlayableTest(unittest.TestCase):
    def test_zero_length_hold_becomes_a_tap(self):
        text = '     100,LONG    ,     248\r\n     200,PLAY    ,       3\r\n'
        cleaned, rewritten, dropped = ub_lab.playable(text)
        self.assertEqual((1, 0), (rewritten, dropped))
        self.assertIn('100,PLAY    ,       8', cleaned)
        self.assertEqual(2, len(ub_lab.charts.parse_eve(cleaned.encode('utf-8'))))

    def test_real_hold_is_kept(self):
        text = '     100,LONG    ,   81871\r\n'
        self.assertEqual((text, 0, 0), ub_lab.playable(text))

    def test_hold_with_unusable_panel_is_dropped(self):
        cleaned, rewritten, dropped = ub_lab.playable('     100,LONG    ,       0\r\n')
        self.assertEqual((0, 1), (rewritten, dropped))
        self.assertNotIn('LONG', cleaned)


class DownloadTest(unittest.TestCase):
    chart = {'fumen_id': '12600490', 'music_id': 100060240, 'level': 100, 'music_type': 103,
             'event_num': 3, 'bar_note_num': 2, 'data_hash': 'aa', 'note_hash': 'bb',
             'fumen_data': '0,MEASURE ,0\r\n0,TEMPO   ,266667\r\n639,PLAY    ,5\r\n'}

    def setUp(self):
        self.account = ub_lab.Account('token-value', 'device-value')
        self.account._ssid = 'SSID-1'
        self.account._expires = 1e12

    def test_download_returns_chart_fields(self):
        with mock.patch.object(self.account, '_post',
                               return_value=reply('lab.DownloadSeq', dict(self.chart))):
            chart = self.account.chart('12600490')
        self.assertEqual(('12600490', 100060240, 3), (chart.seq_id, chart.music_id, chart.event_num))
        self.assertEqual(3, len(chart.events()))

    def test_missing_notes_is_an_error(self):
        empty = dict(self.chart, fumen_data='')
        with mock.patch.object(self.account, '_post',
                               return_value=reply('lab.DownloadSeq', empty)):
            with self.assertRaises(RuntimeError):
                self.account.chart('12600490')

    def test_server_error_is_an_error(self):
        with mock.patch.object(self.account, '_post',
                               return_value=reply('lab.DownloadSeq', [], 400, 'BAD')):
            with self.assertRaises(RuntimeError) as caught:
                self.account.chart('12600490')
        self.assertIn('BAD', str(caught.exception))

    def test_store_and_entry(self):
        chart = ub_lab.Chart(seq_id=self.chart['fumen_id'], music_id=self.chart['music_id'],
                             level=self.chart['level'], music_type=self.chart['music_type'],
                             event_num=3, bar_note_num=2, data_hash='aa', note_hash='bb',
                             eve=self.chart['fumen_data'])
        with tempfile.TemporaryDirectory() as directory:
            path = ub_lab.store(chart, directory)
            self.assertTrue(path.is_file())
            self.assertEqual(chart.eve.encode('utf-8'), path.read_bytes())
            item = ub_lab.entry(chart, directory, '曲名', '作者', 'ADV')
        self.assertEqual('12600490', item.lab_id)
        self.assertEqual(('曲名', '作者', 'ADV'), (item.title, item.author, item.difficulty))

    def test_store_download_uses_playable_lab_chart(self):
        seq_id = self.chart['fumen_id']
        eve = '0,TEMPO,266667\r\n100,LONG,248\r\n'
        chart = ub_lab.Chart(seq_id, eve=eve, rewritten=1)
        entry = ub_mobile.Entry('', '曲名', '艺人', '作者', '10', seq_id,
                                chart_title='谱面名')
        page = MobilePage.__new__(MobilePage)
        page._selected = mock.Mock(return_value=entry)
        page.account = mock.Mock()
        page.account.chart.return_value = chart
        page.runner = mock.Mock()
        page.runner.run.side_effect = lambda work, done, error: done(work())
        page.status = mock.Mock()
        page.open_downloads = mock.Mock()
        page.official_mode = False

        with tempfile.TemporaryDirectory(dir=str(Path(__file__).parent)) as directory:
            page.cache = lambda: directory
            page._save()

            raw = Path(directory) / 'lab-src' / ('lab-' + seq_id + '.eve')
            self.assertEqual(eve.encode('utf-8'), raw.read_bytes())
            saved = page.downloaded[seq_id]
            self.assertEqual((entry.artist, entry.chart_title), (saved.artist, saved.chart_title))
            events, _ = ub_mobile.fetch_chart(saved)
            self.assertIn((100, ub_lab.charts.CMD_PLAY, 8), events)

        page.account.chart.assert_called_once_with(seq_id)
        page.open_downloads.assert_called_once_with()


class AccountFileTest(unittest.TestCase):
    def test_saved_account_is_relocatable(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'lab.json'
            ub_lab.save_account(path, ' t ', ' d ', 'http://127.0.0.1:10808')
            account = ub_lab.load_account(path)
        self.assertEqual(('t', 'd', 'http://127.0.0.1:10808'),
                         (account.token, account.device_id, account.proxy))

    def test_missing_file_returns_none(self):
        self.assertIsNone(ub_lab.load_account(Path(tempfile.gettempdir()) / 'no-such-lab.json'))


if __name__ == '__main__':
    unittest.main()
