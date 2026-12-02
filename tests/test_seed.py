"""Offline checks for the sealed build token (no network, no real credentials)."""

import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tools'))

import ub_lab
import ub_seed

try:
    import winreg
except ImportError:  # pragma: no cover - the suite also runs on POSIX
    winreg = None


class SealTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.path = Path(self.temp.name) / 'ub_seed.dat'
        self.values = {'token': 'token-value', 'device_id': 'device-value',
                       'proxy': 'http://127.0.0.1:10808'}

    def tearDown(self):
        self.temp.cleanup()

    def test_round_trip(self):
        ub_seed.seal(self.values, self.path)
        self.assertEqual(self.values, ub_seed.unseal(self.path))

    def test_blob_does_not_contain_the_token(self):
        ub_seed.seal(self.values, self.path)
        self.assertNotIn(b'token-value', self.path.read_bytes())

    def test_missing_file(self):
        self.assertIsNone(ub_seed.unseal(self.path))

    def test_tampered_blob_is_rejected(self):
        ub_seed.seal(self.values, self.path)
        blob = bytearray(self.path.read_bytes())
        blob[-1] ^= 0xFF
        self.path.write_bytes(bytes(blob))
        self.assertIsNone(ub_seed.unseal(self.path))

    def test_another_machine_cannot_open_it(self):
        ub_seed.seal(self.values, self.path)
        with mock.patch.object(ub_seed, 'fingerprint', return_value=b'other-machine'):
            self.assertIsNone(ub_seed.unseal(self.path))

    def test_short_blob_is_rejected(self):
        self.path.write_bytes(ub_seed.MAGIC + b'\x00' * 4)
        self.assertIsNone(ub_seed.unseal(self.path))


class MachineGuidTest(unittest.TestCase):
    """The GUID lookup has to survive the 32-bit registry redirect.

    A 32-bit process asking for ``SOFTWARE\\Microsoft\\Cryptography`` is sent to
    ``WOW6432Node``, which has no ``MachineGuid``.  The lookup then returns an
    empty string, the fingerprint differs from the one the 64-bit build computed,
    and a sealed token can never be opened -- the built-in credential turns into
    a silent no-op in the 32-bit executable.
    """

    @unittest.skipUnless(winreg is not None, 'Windows registry only')
    def test_asks_for_the_64bit_view(self):
        calls = []

        def spy(key, sub, reserved=0, access=0):
            calls.append(access)
            raise OSError('do not touch the real registry')

        with mock.patch('winreg.OpenKey', side_effect=spy):
            self.assertEqual('', ub_seed._machine_guid())
        self.assertTrue(calls, 'the lookup never even queried the registry')
        self.assertTrue(calls[0] & winreg.KEY_WOW64_64KEY,
                        '没有请求 64 位视图，32 位构建会读进 WOW6432Node')

    @unittest.skipUnless(winreg is not None, 'Windows registry only')
    def test_returns_empty_when_every_view_fails(self):
        with mock.patch('winreg.OpenKey', side_effect=OSError('nope')):
            self.assertEqual('', ub_seed._machine_guid())

    @unittest.skipUnless(sys.platform == 'win32', 'registry only exists on Windows')
    def test_this_machine_actually_yields_a_guid(self):
        guid = ub_seed._machine_guid()
        self.assertTrue(guid, '空 GUID 说明读到了 WOW6432Node，内置令牌会解不开')
        self.assertGreaterEqual(len(guid), 32)


class SharedSealTest(unittest.TestCase):
    """The shared credential has to open on any machine, unlike the build one."""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.path = Path(self.temp.name) / 'ub_shared.dat'
        self.values = {'token': 'shared-token', 'device_id': 'shared-device', 'proxy': ''}

    def tearDown(self):
        self.temp.cleanup()

    def test_round_trip(self):
        ub_seed.seal(self.values, self.path, shared=True)
        self.assertEqual(self.values, ub_seed.unseal(self.path, shared=True))

    def test_opens_on_another_machine(self):
        ub_seed.seal(self.values, self.path, shared=True)
        with mock.patch.object(ub_seed, 'fingerprint', return_value=b'somebody-elses-pc'):
            self.assertEqual(self.values, ub_seed.unseal(self.path, shared=True))

    def test_does_not_leak_the_token(self):
        ub_seed.seal(self.values, self.path, shared=True)
        self.assertNotIn(b'shared-token', self.path.read_bytes())

    def test_the_two_kinds_do_not_open_each_other(self):
        ub_seed.seal(self.values, self.path, shared=True)
        self.assertIsNone(ub_seed.unseal(self.path))
        machine = Path(self.temp.name) / 'ub_seed.dat'
        ub_seed.seal(self.values, machine)
        self.assertIsNone(ub_seed.unseal(machine, shared=True))


class AccountPriorityTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.seed_path = self.root / 'ub_seed.dat'
        self.shared_path = self.root / 'ub_shared.dat'
        self.file_path = self.root / 'lab_account.json'
        ub_seed.seal({'token': 'built-in', 'device_id': 'built-device', 'proxy': ''}, self.seed_path)
        ub_seed.seal({'token': 'shared', 'device_id': 'shared-device', 'proxy': ''},
                     self.shared_path, shared=True)

    def tearDown(self):
        self.temp.cleanup()

    def _load(self):
        with mock.patch.object(ub_seed, 'default_path', return_value=self.seed_path):
            with mock.patch.object(ub_seed, 'shared_path', return_value=self.shared_path):
                return ub_lab.load_account(self.file_path)

    def test_sealed_token_is_used_when_no_file(self):
        account = self._load()
        self.assertEqual(('built-in', 'built-device'), (account.token, account.device_id))

    def test_user_file_wins_over_the_sealed_token(self):
        self.file_path.write_text(json.dumps({'token': 'mine', 'device_id': 'my-device'}),
                                  encoding='utf-8')
        account = self._load()
        self.assertEqual(('mine', 'my-device'), (account.token, account.device_id))

    def test_shared_token_is_the_last_resort(self):
        with mock.patch.object(ub_seed, 'default_path', return_value=self.root / 'absent.dat'):
            with mock.patch.object(ub_seed, 'shared_path', return_value=self.shared_path):
                account = ub_lab.load_account(self.file_path)
        self.assertEqual(('shared', 'shared-device'), (account.token, account.device_id))

    def test_user_file_beats_the_shared_token(self):
        self.file_path.write_text(json.dumps({'token': 'mine', 'device_id': 'my-device'}),
                                  encoding='utf-8')
        with mock.patch.object(ub_seed, 'default_path', return_value=self.root / 'absent.dat'):
            with mock.patch.object(ub_seed, 'shared_path', return_value=self.shared_path):
                account = ub_lab.load_account(self.file_path)
        self.assertEqual(('mine', 'my-device'), (account.token, account.device_id))

    def test_no_seed_and_no_file(self):
        with mock.patch.object(ub_seed, 'default_path', return_value=self.root / 'absent.dat'):
            with mock.patch.object(ub_seed, 'shared_path', return_value=self.root / 'absent2.dat'):
                self.assertIsNone(ub_lab.load_account(self.file_path))


if __name__ == '__main__':
    unittest.main()
