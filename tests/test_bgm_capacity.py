"""Regression tests for the updater's audio preflight and rollback."""

import hashlib
from importlib.util import find_spec
import os
from pathlib import Path
import struct
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tools'))
import ub_audio as UA
import ub_bgm_capacity as BC
import ub_chart as UC
import ub_sequence_capacity as SC
import ub_updater as UU


SONG = 'data/ifs_pack/d1234567/12345678_msc.ifs'
CHART = b'chart data that must survive'


def song_bytes(bgm, chart=CHART):
    from lxml import etree

    root = etree.Element('imgfs')
    blob = bytearray()
    for name, content in [('bgm_Ebin', bgm), ('bsc_Eeve', chart)]:
        node = etree.SubElement(root, name, __type='2s32')
        node.text = '%d %d' % (len(blob), len(content))
        blob += content
        blob += b'\0' * (-len(content) % 16)
    kb = UC.KBinXML(root)
    manifest = kb.to_binary(compressed=True)
    manifest += b'\0' * (-(UC.HEADER_SIZE + len(manifest)) % 16)
    header = struct.pack('>IHHIII', UC.SIG, 3, 0xfffc, 0, kb.mem_size,
                         UC.HEADER_SIZE + len(manifest)) + hashlib.md5(manifest).digest()
    return header + manifest + blob


@unittest.skipIf(UC.KBinXML is None, 'kbinxml unavailable')
class AudioUpdate(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(prefix='audio-', dir=Path(__file__).resolve().parent)
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.game = self.root / 'contents'
        self.pack = self.root / 'input'
        self.work = self.root / 'work'
        self.stock = b'verified stock sample'
        self.expanded = b'verified expanded sample'
        self.sound = self.write(self.game, 'sound.dll', self.stock)
        patcher = patch.multiple(BC, STOCK_LIMIT=4096, EXPANDED_LIMIT=8192,
                                 capacity=self.capacity, expand=self.expand)
        patcher.start()
        self.addCleanup(patcher.stop)

    @staticmethod
    def write(root, rel, content):
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
        return path

    def capacity(self, image):
        return {self.stock: BC.STOCK_LIMIT, self.expanded: BC.EXPANDED_LIMIT}.get(image)

    def expand(self, image, required):
        current = self.capacity(image)
        if current is None:
            raise ValueError('无法核验此版本的 sound.dll')
        return self.expanded if required > current else None

    def apply(self, **kwargs):
        return UU.do_apply(str(self.pack), str(self.game), workdir=str(self.work), **kwargs)

    def test_expand_from_actual_member_and_rollback_added_song(self):
        original = song_bytes(UA.build_bmp(b'', 6000, adpcm=b'\x80' * 6000))
        self.write(self.pack, SONG, original)
        module = self.write(self.game, 'modules/sound.dll', self.stock)
        dry = self.apply(dry_run=True)
        self.assertEqual(dry['audio_capacity']['expanded'], list(BC.SOUND_PATHS))
        self.assertEqual(self.sound.read_bytes(), self.stock)
        self.assertFalse((self.game / SONG).exists())

        installed = self.apply()
        self.assertEqual(self.sound.read_bytes(), self.expanded)
        self.assertEqual(module.read_bytes(), self.expanded)
        self.assertEqual((self.game / SONG).read_bytes(), original)
        self.assertEqual(self.apply(dry_run=True)['audio_capacity']['expanded'], [])

        with patch.dict(os.environ, {'UB_GAME': str(self.game)}):
            UU.do_rollback(str(self.work), stamp=Path(installed['backup_dir']).name)
        self.assertEqual(self.sound.read_bytes(), self.stock)
        self.assertEqual(module.read_bytes(), self.stock)
        self.assertFalse((self.game / SONG).exists())

    def test_over_limit_resamples_without_changing_chart_or_package(self):
        try:
            UA.ffmpeg_exe()
        except FileNotFoundError:
            self.skipTest('ffmpeg unavailable')
        frames, rate = 9000, 48000
        bgm = UA.build_bmp(b'', frames, rate=rate, loop_start=500, loop_end=7000,
                           adpcm=b'\x08\x80' * (frames // 2))
        source = self.write(self.pack, SONG, song_bytes(bgm))
        warnings = []
        plan = self.apply(on_audio_compression=lambda *args: warnings.append(args))
        self.assertEqual([(rel.replace('\\', '/'), name, size) for rel, name, size in warnings],
                         [(SONG, 'bgm.bin', len(bgm))])
        installed = UC.MiscIfs(path=self.game / SONG)
        compressed = installed.get_member('bgm.bin').data
        self.assertLessEqual(len(compressed), BC.EXPANDED_LIMIT)
        entry, = plan['audio_capacity']['compressed']
        self.assertEqual(entry['after'], len(compressed))
        fmt = UA.parse_bmp(compressed)
        self.assertEqual(fmt['channels'], 2)
        self.assertLessEqual(abs(fmt['num_samples'] / fmt['sample_rate'] - frames / rate),
                             1 / fmt['sample_rate'])
        self.assertEqual(fmt['loop_end'], round(7000 * fmt['sample_rate'] / rate))
        self.assertEqual(installed.get_member('bsc.eve').data, CHART)
        self.assertEqual(UC.MiscIfs(path=source).get_member('bgm.bin').data, bgm)

    @unittest.skipUnless(find_spec('audioop'), 'native Windows 7 PCM converter unavailable')
    def test_32bit_windows_compresses_when_ffmpeg_cannot_run(self):
        frames = 9000
        bgm = UA.build_bmp(b'', frames, adpcm=b'\x08\x80' * (frames // 2))
        self.write(self.pack, SONG, song_bytes(bgm))
        bad_format = OSError('bad executable format')
        bad_format.winerror = 193
        with patch.object(UA, 'ffmpeg_exe', return_value='ffmpeg.exe'), \
                patch.object(UA.subprocess, 'run', side_effect=bad_format):
            result = self.apply()
        entry, = result['audio_capacity']['compressed']
        self.assertLessEqual(entry['after'], BC.EXPANDED_LIMIT)
        saved = UC.MiscIfs(path=self.game / SONG).get_member('bgm.bin').data
        fmt = UA.parse_bmp(saved)
        expected_frames = (frames * fmt['sample_rate'] + 47999) // 48000
        self.assertEqual(fmt['num_samples'], expected_frames)
        self.assertEqual(fmt['channels'], 2)

    def test_keeps_previous_expansion_when_package_replaces_stock_dll(self):
        self.sound.write_bytes(self.expanded)
        self.write(self.pack, 'sound.dll', self.stock)
        self.apply()
        self.assertEqual(self.sound.read_bytes(), self.expanded)

    def test_unrecognized_audio_leaves_game_untouched(self):
        self.write(self.pack, SONG, song_bytes(b'unaudio' * 2000))
        self.write(self.pack, 'data/ordinary.bin', b'new')
        with self.assertRaisesRegex(ValueError, '超过 20 MiB'):
            self.apply()
        self.assertEqual(self.sound.read_bytes(), self.stock)
        self.assertFalse((self.game / 'data').exists())
        self.assertFalse((self.work / 'backup').exists())

    def test_unrecognized_sound_dll_leaves_game_untouched(self):
        self.sound.write_bytes(b'unrecognized sound')
        self.write(self.pack, SONG, song_bytes(UA.build_bmp(b'', 6000, adpcm=b'\x80' * 6000)))
        with self.assertRaisesRegex(ValueError, '无法核验'):
            self.apply()
        self.assertFalse((self.game / SONG).exists())

    def test_long_chart_expands_its_own_module_and_rolls_back(self):
        seq = self.write(self.game, 'sequence.dll', b'stock sequence')
        chart = b'         0,measure ,        0\n' * 2450
        song = song_bytes(b'preview', chart)
        self.write(self.pack, SONG, song)
        with patch.object(SC, 'expand', return_value=b'expanded sequence') as expand:
            result = self.apply()
        expand.assert_called_once_with(b'stock sequence', len(chart))
        self.assertEqual(result['chart_capacity']['expanded'], ['sequence.dll'])
        self.assertEqual(result['audio_capacity']['expanded'], [])
        self.assertEqual((self.game / SONG).read_bytes(), song)
        self.assertEqual(seq.read_bytes(), b'expanded sequence')
        with patch.dict(os.environ, {'UB_GAME': str(self.game)}):
            UU.do_rollback(str(self.work), stamp=Path(result['backup_dir']).name)
        self.assertEqual(seq.read_bytes(), b'stock sequence')
        self.assertFalse((self.game / SONG).exists())


if __name__ == '__main__':
    unittest.main()
