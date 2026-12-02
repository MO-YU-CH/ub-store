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
        # 这些用例验证的是与 Konami 直连的那条路，绝不能让它们连上中继服务器。
        offline = mock.patch.object(ub_lab, 'remote_chart', return_value=None)
        offline.start()
        self.addCleanup(offline.stop)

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
        page.account = None          # 中继模式：没有本地账号也该能下
        page.runner = mock.Mock()
        page.runner.run.side_effect = lambda work, done, error: done(work())
        page.status = mock.Mock()
        page.open_downloads = mock.Mock()
        page.official_mode = False

        with tempfile.TemporaryDirectory(dir=str(Path(__file__).parent)) as directory:
            page.cache = lambda: directory
            with mock.patch.object(ub_lab, 'fetch', return_value=chart) as fetch:
                page._save()

            raw = Path(directory) / 'lab-src' / ('lab-' + seq_id + '.eve')
            self.assertEqual(eve.encode('utf-8'), raw.read_bytes())
            saved = page.downloaded[seq_id]
            self.assertEqual((entry.artist, entry.chart_title), (saved.artist, saved.chart_title))
            events, _ = ub_mobile.fetch_chart(saved)
            self.assertIn((100, ub_lab.charts.CMD_PLAY, 8), events)

        fetch.assert_called_once_with(None, seq_id)
        page.open_downloads.assert_called_once_with()


class EnrollTest(unittest.TestCase):
    def test_new_account_walks_the_anonymous_flow(self):
        answers = [reply('account.IssueDeviceID', {'device_id': 'new-device'}),
                   reply('account.RegistAdId', [], 803, 'ACC_117'),
                   reply('account.Regist', {'token': 'fresh-token', 'player_id': 'ALAA-000-000-001'}),
                   reply('account.SignIn', {'ssid': 'SSID-1', 'token': 'fresh-token'})]
        with mock.patch.object(ub_lab.Account, '_post', side_effect=answers) as post:
            account = ub_lab.enroll()
        self.assertEqual(('fresh-token', 'new-device'), (account.token, account.device_id))
        self.assertEqual('ALAA-000-000-001', account.player_id)
        self.assertEqual('SSID-1', account.ssid())
        self.assertEqual(4, post.call_count)

    def test_missing_device_id_is_reported(self):
        with mock.patch.object(ub_lab.Account, '_post',
                               return_value=reply('account.IssueDeviceID', {})):
            with self.assertRaises(RuntimeError) as caught:
                ub_lab.enroll()
        self.assertIn('设备标识', str(caught.exception))

    def test_registration_refusal_is_reported(self):
        answers = [reply('account.IssueDeviceID', {'device_id': 'new-device'}),
                   reply('account.RegistAdId', [], 803, 'ACC_117'),
                   reply('account.Regist', [], 500, 'INTERNAL')]
        with mock.patch.object(ub_lab.Account, '_post', side_effect=answers):
            with self.assertRaises(RuntimeError) as caught:
                ub_lab.enroll()
        self.assertIn('INTERNAL', str(caught.exception))

    def test_advertising_failure_does_not_block_registration(self):
        answers = [reply('account.IssueDeviceID', {'device_id': 'new-device'}),
                   reply('account.RegistAdId', [], 803, 'ACC_117'),
                   reply('account.Regist', {'token': 'fresh-token', 'player_id': 'P'}),
                   reply('account.SignIn', {'ssid': 'SSID-1'})]
        with mock.patch.object(ub_lab.Account, '_post', side_effect=answers):
            self.assertEqual('fresh-token', ub_lab.enroll().token)


class AccountFileTest(unittest.TestCase):
    def test_saved_account_is_relocatable(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'lab.json'
            ub_lab.save_account(path, ' t ', ' d ', 'http://127.0.0.1:10808')
            account = ub_lab.load_account(path)
        self.assertEqual(('t', 'd', 'http://127.0.0.1:10808'),
                         (account.token, account.device_id, account.proxy))

    def test_missing_file_returns_none(self):
        import ub_seed
        absent = Path(tempfile.gettempdir()) / 'no-such-lab.json'
        with mock.patch.object(ub_seed, 'default_path', return_value=absent.with_suffix('.dat')):
            with mock.patch.object(ub_seed, 'shared_path',
                                   return_value=absent.with_suffix('.shared')):
                self.assertIsNone(ub_lab.load_account(absent))


class _Reply(object):
    def __init__(self, payload=b'payload'):
        self._payload = payload

    def __enter__(self):
        return self

    def __exit__(self, *exc_info):
        return False

    def read(self):
        return self._payload


class _Opener(object):
    """Stands in for build_opener(); ``error`` is what its open() raises."""

    def __init__(self, error=None, payload=b'payload'):
        self.error = error
        self.payload = payload

    def open(self, request, timeout=None):
        if self.error is not None:
            raise self.error
        return _Reply(self.payload)


class ProxyFallbackTest(unittest.TestCase):
    """A proxy baked into a seed or config file belongs to one machine only."""

    def setUp(self):
        import urllib.error
        self.urlerror = urllib.error

    def test_dead_proxy_falls_back_to_a_direct_request(self):
        account = ub_lab.Account('token', 'device', 'http://127.0.0.1:9')
        dead = _Opener(self.urlerror.URLError('connection refused'))
        with mock.patch.object(ub_lab.urllib.request, 'build_opener', return_value=dead):
            with mock.patch.object(ub_lab.urllib.request, 'urlopen',
                                   return_value=_Reply(b'direct')) as direct:
                self.assertEqual(b'direct', account._post(b'body'))
        self.assertTrue(direct.called, '代理失败后没有退回直连')
        self.assertEqual('', account.proxy, '退回之后不该继续带着坏代理')

    def test_direct_failure_is_not_retried(self):
        account = ub_lab.Account('token', 'device', '')
        with mock.patch.object(ub_lab.urllib.request, 'urlopen',
                               side_effect=self.urlerror.URLError('offline')) as direct:
            with self.assertRaises(self.urlerror.URLError):
                account._post(b'body')
        self.assertEqual(1, direct.call_count)

    def test_http_error_is_not_mistaken_for_a_dead_proxy(self):
        import io
        account = ub_lab.Account('token', 'device', 'http://127.0.0.1:10808')
        failure = self.urlerror.HTTPError(ub_lab.API, 500, 'boom', {}, io.BytesIO(b''))
        with mock.patch.object(ub_lab.urllib.request, 'build_opener',
                               return_value=_Opener(failure)):
            with self.assertRaises(self.urlerror.HTTPError):
                account._post(b'body')
        self.assertEqual('http://127.0.0.1:10808', account.proxy,
                         '服务端错误不该被当成代理失效而重发一次')


class RemoteChartTest(unittest.TestCase):
    """中继服务器是便利层：命中就用，任何失败都必须安静地退回直连。"""

    def setUp(self):
        import urllib.error
        self.urlerror = urllib.error
        self.chart = {'fumen_id': '12600490', 'fumen_data': '0,MEASURE ,0\r\n'}
        self.relay_url = 'https://relay.example.test/lab'
        self.relay_key = 'test-relay-key'
        relay_settings = mock.patch.dict(ub_lab.os.environ, {
            'UB_LAB_RELAY_URL': self.relay_url, 'UB_LAB_RELAY_KEY': self.relay_key,
        })
        relay_settings.start()
        self.addCleanup(relay_settings.stop)

    def _relay(self, payload):
        response = mock.MagicMock()
        response.__enter__.return_value = response
        response.geturl.return_value = self.relay_url
        response.read.return_value = payload
        return mock.patch.object(ub_lab.urllib.request, 'urlopen', return_value=response)

    def test_uses_the_relay_when_it_answers(self):
        payload = json.dumps({'ok': True, 'chart': self.chart}).encode('utf-8')
        with self._relay(payload) as open_url:
            self.assertEqual(self.chart, ub_lab.remote_chart('12600490'))
        request = open_url.call_args[0][0]
        self.assertEqual(self.relay_url + '/chart/12600490', request.full_url)
        self.assertEqual(self.relay_key, request.get_header('X-ub-key'))
        self.assertNotIn('X-ub-key', request.headers)

    def test_public_relay_downloads_without_account_or_key(self):
        payload = json.dumps({'ok': True, 'chart': self.chart}).encode('utf-8')
        with mock.patch.dict(ub_lab.os.environ, {}, clear=True):
            with self._relay(payload) as open_url:
                chart = ub_lab.download(None, '12600490')
        request = open_url.call_args[0][0]
        self.assertEqual('12600490', chart.seq_id)
        self.assertEqual(ub_lab.PUBLIC_RELAY_URL + '/chart/12600490', request.full_url)
        self.assertEqual('application/json', request.get_header('Accept'))
        self.assertIsNone(request.get_header('X-ub-key'))

    def test_private_key_is_never_sent_to_public_relay(self):
        payload = json.dumps({'ok': True, 'chart': self.chart}).encode('utf-8')
        settings = {'UB_LAB_RELAY_URL': 'http://relay.example.test/lab',
                    'UB_LAB_PUBLIC_RELAY_URL': 'https://public.example.test'}
        with mock.patch.dict(ub_lab.os.environ, settings), self._relay(payload) as open_url:
            self.assertEqual(self.chart, ub_lab.remote_chart('12600490'))
        request = open_url.call_args[0][0]
        self.assertEqual(settings['UB_LAB_PUBLIC_RELAY_URL'] + '/chart/12600490', request.full_url)
        self.assertIsNone(request.get_header('X-ub-key'))

    def test_network_failure_falls_back(self):
        with mock.patch.object(ub_lab.urllib.request, 'urlopen',
                               side_effect=self.urlerror.URLError('down')):
            self.assertIsNone(ub_lab.remote_chart('12600490'))

    def test_refusal_and_garbage_fall_back(self):
        with self._relay(json.dumps({'ok': False, 'error': 'bad key'}).encode('utf-8')):
            self.assertIsNone(ub_lab.remote_chart('12600490'))
        with self._relay(b'not json'):
            self.assertIsNone(ub_lab.remote_chart('12600490'))
        with self._relay(json.dumps({'ok': True, 'chart': {'fumen_data': ''}}).encode('utf-8')):
            self.assertIsNone(ub_lab.remote_chart('12600490'))

    def test_account_wins_over_the_relay(self):
        """填了自己的账号就该按自己的走，中继只是没填时的默认路径。"""
        account = ub_lab.Account('token-value', 'device-value')
        account._ssid, account._expires = 'SSID-1', 1e12
        mine = dict(self.chart, music_id=7, event_num=1, bar_note_num=1,
                    fumen_data='0,MEASURE ,0\r\n0,PLAY    ,5\r\n')
        with mock.patch.object(account, '_post',
                               return_value=reply('lab.DownloadSeq', mine)):
            with mock.patch.object(ub_lab, 'remote_chart') as relay:
                chart = ub_lab.download(account, '12600490')
        self.assertFalse(relay.called, '有账号时不该去问中继')
        self.assertEqual(7, chart.music_id)

    def test_unreachable_konami_falls_over_to_the_relay(self):
        import urllib.error
        account = ub_lab.Account('token-value', 'device-value')
        account._ssid, account._expires = 'SSID-1', 1e12
        payload = json.dumps({'ok': True, 'chart': dict(
            self.chart, music_id=9, event_num=1, bar_note_num=1)}).encode('utf-8')
        with mock.patch.object(account, '_post',
                               side_effect=urllib.error.URLError('blocked')):
            with self._relay(payload):
                chart = ub_lab.download(account, '12600490')
        self.assertEqual(9, chart.music_id)

    def test_konami_refusal_is_not_bypassed_by_the_relay(self):
        account = ub_lab.Account('token-value', 'device-value')
        account._ssid, account._expires = 'SSID-1', 1e12
        with mock.patch.object(account, '_post',
                               return_value=reply('lab.DownloadSeq', [], 400, 'LAB-112')):
            with mock.patch.object(ub_lab, 'remote_chart') as relay:
                with self.assertRaises(RuntimeError) as caught:
                    ub_lab.download(account, '12600490')
        self.assertFalse(relay.called)
        self.assertIn('LAB-112', str(caught.exception))

    def test_builtin_token_does_not_displace_the_relay(self):
        """发布包里带着内置令牌，它绝不能把中继顶掉——否则中继形同虚设。"""
        builtin = ub_lab.Account('token-value', 'device-value', builtin=True)
        payload = json.dumps({'ok': True, 'chart': dict(
            self.chart, music_id=11, event_num=1, bar_note_num=1)}).encode('utf-8')
        with mock.patch.object(builtin, 'call') as direct:
            with self._relay(payload):
                chart = ub_lab.download(builtin, '12600490')
        self.assertFalse(direct.called, '内置令牌不该抢在中继前面')
        self.assertEqual(11, chart.music_id)

    def test_builtin_token_is_the_last_resort(self):
        import urllib.error
        builtin = ub_lab.Account('token-value', 'device-value', builtin=True)
        builtin._ssid, builtin._expires = 'SSID-1', 1e12
        mine = dict(self.chart, music_id=13, event_num=1, bar_note_num=1)
        with mock.patch.object(ub_lab, 'remote_chart', return_value=None):
            with mock.patch.object(builtin, '_post',
                                   return_value=reply('lab.DownloadSeq', mine)):
                chart = ub_lab.download(builtin, '12600490')
        self.assertEqual(13, chart.music_id)

    def test_user_account_file_is_marked_not_builtin(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'lab_account.json'
            path.write_text(json.dumps({'token': 't', 'device_id': 'd'}), encoding='utf-8')
            account = ub_lab.load_account(path)
        self.assertFalse(account.builtin)

    def test_no_account_and_no_relay_is_a_clear_error(self):
        with mock.patch.object(ub_lab, 'remote_chart', return_value=None):
            with self.assertRaises(RuntimeError) as caught:
                ub_lab.download(None, '12600490')
        self.assertIn('公开谱面服务暂不可用', str(caught.exception))

    def test_relay_404_is_reported_not_silently_retried(self):
        import io
        detail = json.dumps({'ok': False, 'error': '谱面 12600490 已被作者删除'}).encode('utf-8')
        failure = self.urlerror.HTTPError(self.relay_url + '/chart/12600490', 404,
                                          'Not Found', {}, io.BytesIO(detail))
        with mock.patch.object(ub_lab.urllib.request, 'urlopen', side_effect=failure):
            with self.assertRaises(RuntimeError) as caught:
                ub_lab.remote_chart('12600490')
        self.assertIn('已被作者删除', str(caught.exception))

    def test_relay_500_falls_back(self):
        import io
        failure = self.urlerror.HTTPError(self.relay_url + '/chart/12600490', 502,
                                          'Bad Gateway', {}, io.BytesIO(b''))
        with mock.patch.object(ub_lab.urllib.request, 'urlopen', side_effect=failure):
            self.assertIsNone(ub_lab.remote_chart('12600490'))


if __name__ == '__main__':
    unittest.main()
