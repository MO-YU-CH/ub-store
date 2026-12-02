"""Verify mobile EVE import and the preview timing without a game installation."""

from io import BytesIO
import json
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
from urllib.error import HTTPError, URLError
from zipfile import ZipFile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tools'))
import ub_chart as uc
import ub_game_music as game_music
import ub_markers as markers
import ub_mobile as mobile
import ub_preview as preview


EVE = b'''       0,MEASURE ,       0
       0,TEMPO   ,  500000
      75,PLAY    ,       3
     150,TEMPO   ,  400000
     180,LONG    ,   15441
     300,END     ,       0
'''


class PreviewRenderingTests(unittest.TestCase):
    def setUp(self):
        self.player = preview.Player.__new__(preview.Player)
        self.player.canvas = Mock()
        self.player.canvas.winfo_width.return_value = 412
        self.player.canvas.winfo_height.return_value = 412
        self.player.counter = Mock()
        self.player._draw_density = Mock()
        self.player.marker_frames = self.player.marker_photos = None
        self.player.c = dict(bg='#000000', bg2='#000000', border='#333333', fg_dim='#777777',
                             accent='#8899ff', accent2='#99ee88')

    def select_marker(self):
        self.player.marker_frames = self.player.marker_photos = markers.Animation(
            tuple('MA%02d' % i for i in range(16)), tuple('H4%02d' % i for i in range(16)))
        self.player.marker_size = 92

    def draw(self, position):
        self.player.position = position
        self.player.canvas.reset_mock()
        self.player._draw()
        return self.player.canvas

    def test_tap_replaces_approach_with_the_markers_own_perfect_animation(self):
        self.player.timeline = preview.Timeline('EXT', (preview.Note(1, 0, 1, 0),), 2)
        self.select_marker()
        self.draw(.48).create_image.assert_not_called()
        self.draw(.49).create_image.assert_called_once_with(56, 56, image='MA00')
        self.draw(.999).create_image.assert_called_once_with(56, 56, image='MA15')
        self.draw(1).create_image.assert_called_once_with(56, 56, image='H400')
        canvas = self.draw(1.11)
        canvas.create_image.assert_called_once_with(56, 56, image='H403')
        canvas.create_oval.assert_not_called()
        self.draw(1 + markers.PERFECT_SECONDS).create_image.assert_not_called()
        self.draw(.999).create_image.assert_called_once_with(56, 56, image='MA15')

    def test_fallback_marker_finishes_without_a_synthetic_hit(self):
        self.player.timeline = preview.Timeline('EXT', (preview.Note(1, 0, 1, 0),), 2)
        self.draw(.96).create_oval.assert_called_once()
        canvas = self.draw(1)
        canvas.create_oval.assert_not_called()
        canvas.create_image.assert_not_called()

    def test_hold_triangle_points_from_tail_to_head_and_disappears_at_release(self):
        self.player.timeline = preview.Timeline('EXT', (preview.Note(1, 1, 2, 9),), 3)
        self.select_marker()
        canvas = self.draw(.8)
        canvas.create_polygon.assert_called_once()
        tip_x, tip_y, base_x1, base_y1, base_x2, base_y2 = canvas.create_polygon.call_args[0]
        self.assertEqual(tip_x, (base_x1 + base_x2) / 2)
        self.assertLess(tip_y, (base_y1 + base_y2) / 2)
        self.assertEqual(canvas.create_line.call_args[0], (tip_x, tip_y, 156, 56))

        self.draw(1).create_image.assert_called_once_with(156, 56, image='H400')
        canvas = self.draw(1.6)
        canvas.create_polygon.assert_called_once()
        canvas.create_image.assert_not_called()
        canvas = self.draw(2)
        canvas.create_polygon.assert_not_called()
        canvas.create_image.assert_called_once_with(156, 56, image='H400')

    def test_marker_atlas_uses_local_pre_hit_and_perfect_frames_in_order(self):
        names = ['TM0002_%s%02d' % (group, frame)
                 for group in ('MA', 'H1', 'H4') for frame in reversed(range(24))]
        entries = [{'name': name.lower(), 'blob': name} for name in names]
        entries.append({'name': 'TM0001_H400', 'blob': 'other marker'})
        with patch.object(markers.texture, 'read_pxet', return_value={'items': entries}), \
                patch.object(markers.texture, 'lzss_decompress', side_effect=lambda blob: blob), \
                patch.object(markers.texture, 'decode_tdxt', side_effect=lambda blob: blob):
            animation = markers.frames(markers.Marker(2, 'Flower', Path('atlas.bin')))
        self.assertEqual(animation.approach, tuple('TM0002_MA%02d' % i for i in range(16)))
        self.assertEqual(animation.perfect, tuple('TM0002_H4%02d' % i for i in range(16)))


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
        self.assertGreaterEqual(original.duration, b.end + markers.PERFECT_SECONDS)
        self.assertGreaterEqual(retained.duration, retained.notes[-1].end + markers.PERFECT_SECONDS)
        for before, after in zip(original.notes, retained.notes):
            self.assertAlmostEqual(before.start, after.start)
            self.assertAlmostEqual(before.end, after.end)
            self.assertEqual((before.panel, before.tail), (after.panel, after.tail))
        self.assertEqual(str(location), mobile.save_download(entry, self.root / 'cache'))
        cached = mobile.saved_lab_charts(self.root / 'cache')['44325384']
        self.assertEqual(cached.source, str(location / 'chart.eve'))

    def test_packed_audio_opens_automatically_and_cleans_up(self):
        packed = self.root / 'embedded.mcz'
        mc = {'meta': {'mode': 4, 'song': {'title': 'Test', 'file': 'full.ogg'}},
              'time': [{'beat': [0, 0, 1], 'bpm': 120}],
              'note': [{'beat': [0, 0, 1], 'index': 3}]}
        with ZipFile(packed, 'w') as archive:
            archive.writestr('demo.mc', json.dumps(mc))
            archive.writestr('other.wav', b'RIFFTESTWAVE')
            archive.writestr('song/full.ogg', b'OggS' + b'x' * 80)
        with patch.object(preview.audio_tools, 'decode_to_pcm', return_value=b'\0' * 8) as decode:
            player = preview.prepare_file(packed, self.root / 'preview', 'song/full.ogg')
        sound, label = player.sounds[0]
        self.assertEqual(label, 'full.ogg')
        self.assertTrue(sound.is_file())
        self.assertTrue(decode.call_args[0][0].startswith(b'OggS'))
        player.close()
        self.assertFalse(sound.exists())

    def test_saved_lab_preview_loads_full_game_audio(self):
        base = self.root / 'game'
        music = base / 'data/music_info/music_info.xml'
        music.parent.mkdir(parents=True)
        reading = 'キマグレロマンティック'.encode('cp932').hex()
        music.write_text('<root><data><music_id>11009939</music_id><name_string>' + reading +
                         '</name_string></data></root>', encoding='utf-8')
        folder = mobile.save_download(mobile.Entry(str(self.eve), '気まぐれロマンティック',
                                                  lab_id='32314060'), self.root / 'cache')
        cached = mobile.saved_lab_chart(folder)
        main = preview.audio_tools.build_bmp(b'\1\0' * 32, 32, 1, 48000)
        short = preview.audio_tools.build_bmp(b'\1\0' * 16, 16, 1, 48000)
        bundle = SimpleNamespace(audio_members=lambda: [SimpleNamespace(name='idx.bin', data=short),
                                                        SimpleNamespace(name='bgm.bin', data=main)])
        with patch.object(uc, 'MiscIfs', side_effect=[ValueError('broken overlay'), bundle]) as reader:
            player = preview.prepare_mobile(cached, self.root / 'preview', game=base)
        self.addCleanup(player.close)
        self.assertEqual(reader.call_count, 2)
        self.assertEqual(Path(reader.call_args[1]['path']),
                         base / 'data/ifs_pack/d1100993/11009939_msc.ifs')
        wave, label = player.sounds[0]
        self.assertEqual('游戏音源 · 11009939_msc.ifs', label)
        import wave as wav
        with wav.open(str(wave), 'rb') as stream:
            self.assertEqual(32, stream.getnframes())

    def test_emblem_title_resolves_song_with_an_unrelated_reading(self):
        music = self.root / 'data/music_info/music_info.xml'
        music.parent.mkdir(parents=True)
        music.write_text('<root><data><music_id>10000041</music_id><name_string>Alt reading</name_string>'
                         '</data></root>', encoding='utf-8')
        emblem = self.root / 'data/emblem-info/emblem-info.xml'
        emblem.parent.mkdir()
        emblem.write_text('''<?xml version="1.0" encoding="Shift_JIS"?>
<root><data><music_id>10000041</music_id><name>【メイン】 オリジナルのSnow Goose</name></data></root>''',
                          encoding='cp932')
        self.assertEqual('10000041_msc.ifs', game_music.audio_packages(self.root, 'Snow Goose')[0].name)
        self.assertEqual((), game_music.audio_packages(self.root, 'Snow Goose [2]'))

    def test_downloaded_lab_card_uses_same_preview_preparation(self):
        from ub_store_gui import StoreGUI

        entry = mobile.Entry(str(self.eve), 'Song', lab_id='32314060')
        folder = mobile.save_download(entry, self.root / 'cache')
        gui = SimpleNamespace(preview_file=Mock())
        StoreGUI.preview_downloaded(gui, {'dir': folder})
        gui.preview_file.assert_called_once_with(Path(folder) / 'chart.eve', 'Song',
                                                 lab_entry=mobile.saved_lab_chart(folder))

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
        page = '''<div class="fumen_container">
        <div class="fumen_name"><a href="https://example.test/game/jubeat/lab/p/fumen_detail.html?sid=52001234">Other</a></div></div>
        <div class="fumen_container"><div class="right">
        <div class="fumen_name"><a href="./fumen_detail.html?sid=52001235">EDIT 名</a></div>
        <div class="original_music_info">Chart Song / Composer</div>
        <div class="editor_name">作成者名：<a href="editor_detail.html?eid=ABC">Editor</a></div>
        <img class="level" src="/game/jubeat/lab/p/images/ranking/lv_10.gif"></div></div>'''.encode()
        with patch.object(mobile, '_read', return_value=page) as fetch:
            entries, proxied = mobile.LabClient().catalog()
        fetch.assert_called_once_with(mobile.LAB_RANKING, mobile._CATALOG_LIMIT, timeout=5, opener=None)
        entry, = entries
        self.assertFalse(proxied)
        self.assertEqual((entry.lab_id, entry.title, entry.chart_title, entry.author, entry.difficulty),
                         ('52001235', 'Chart Song', 'EDIT 名', 'Editor', '10'))

    def test_lab_reuses_proxy_after_transport_failure(self):
        detail = '''<div class="fumen_info"><div class="fumen_name">EDIT</div>
        <div class="seq_id">(譜面ID：15462633)</div>
        <div class="original_music_info">Snow Goose / Mutsuhiko Izumi</div>
        <div class="set_level"><img src="/lab/lv_10.gif"></div></div>'''.encode()
        lab = mobile.LabClient()
        with patch.object(mobile, '_read', side_effect=[URLError('unreachable'), detail, detail]) as read:
            entry, proxied = lab.detail('15462633')
            _, proxied_again = lab.detail('https://p.eagate.573.jp/game/jubeat/lab/fumen.html?sid=15462633')
        self.assertTrue(proxied and proxied_again)
        self.assertEqual(entry.title, 'Snow Goose')
        self.assertEqual(lab.preferred_proxy, mobile.LAB_LOCAL_PROXY)
        self.assertIsNone(read.call_args_list[0][1]['opener'])
        self.assertTrue(all(call[1]['opener'] for call in read.call_args_list[1:]))
        with patch.object(mobile, '_read', return_value=detail) as explicit:
            _, used_proxy = lab.detail('15462633', proxy='http://127.0.0.1:12345')
        self.assertTrue(used_proxy)
        explicit.assert_called_once()

    def test_public_catalog_follows_matching_pagination_and_deduplicates(self):
        from lxml import etree

        def card(lab_id):
            return ('<div class="fumen_container"><a href="./fumen_detail.html?sid=%s">Song</a></div>'
                    % lab_id)

        first = (card('12345678') + '<a href="?t=0&amp;k=3&amp;page=2">next</a>'
                 '<a href="https://example.test/game/jubeat/lab/p/ranking.html?t=0&amp;k=3&amp;page=2">offsite</a>')
        second = card('12345678') + card('12345679')
        levels = card('12345679') + card('12345680')
        client = mobile.LabClient()

        def get_page(url, proxy):
            if 'level=10' in url:
                body = levels
            elif 'page=2' in url:
                body = second
            elif url == mobile.LAB_RANKING:
                body = first
            else:
                body = '<p>empty</p>'
            return etree.HTML(body), True

        with patch.object(client, '_page', side_effect=get_page) as fetch, patch.object(mobile, 'sleep'):
            rows, proxied = client.public_catalog()
        self.assertTrue(proxied)
        self.assertEqual([e.lab_id for e in rows], ['12345678', '12345679', '12345680'])
        self.assertEqual(fetch.call_count, 12)
        self.assertTrue(all(c[0][0].startswith('https://p.eagate.573.jp/') for c in fetch.call_args_list))

    def test_lab_does_not_retry_http_refusals_as_transport_failures(self):
        error = HTTPError(mobile.LAB_RANKING, 403, 'Forbidden', {}, None)
        with patch.object(mobile, '_read', side_effect=error) as read:
            with self.assertRaisesRegex(RuntimeError, '403'):
                mobile.LabClient().catalog()
        read.assert_called_once()


if __name__ == '__main__':
    unittest.main()
