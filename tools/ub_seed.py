"""Seal the mobile token into the build so the store starts without asking.

The whole point is that the sealed blob is useless anywhere else: the key is
derived from this machine (machine GUID, system volume serial, user name), so a
copy of the executable or of ``assets/ub_seed.dat`` cannot be decrypted on
another computer.  That is a real limit, not a formality -- anything the program
can decrypt by itself can also be decrypted by whoever runs the program, so
never treat this as protection against someone who reverse-engineers the build.
"""

import ctypes
import hashlib
import json
import os
from pathlib import Path
import sys

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

MAGIC = b'UBS1'
SALT = b'ub-store/mobile-token/v1'
ITERATIONS = 200000
NONCE = 12

# 供所有用户共用的那一份：钥匙是写死在程序里的常量，不取自机器。
#
# 说明白它的性质：程序自己必须能解开，所以拿到 exe 的人也能解开——这是混淆，
# 不是加密。之所以仍然封一层，一是避免 token 以明文躺在二进制里被 strings 一
# 把捞出，二是让"共用凭据"和"本机封存"在文件头就能区分开。
#
# 想要自己账号的人不受影响：本地的 lab_account.json 永远优先于它。
MAGIC_SHARED = b'UBSC'
SHARED_MATERIAL = b'ub-store/community|lab|v1|2026'


def _machine_guid():
    """Read the 64-bit view on purpose: a 32-bit build must see the same GUID.

    Windows redirects a 32-bit process reading ``SOFTWARE\\Microsoft\\Cryptography``
    into ``WOW6432Node``, which does not hold ``MachineGuid`` at all.  Asking for
    the 64-bit view explicitly keeps the fingerprint identical for the 32-bit and
    64-bit executables, so one sealed blob works in both.
    """
    if sys.platform != 'win32':
        return ''
    try:
        import winreg
    except ImportError:
        return ''
    access = winreg.KEY_READ | getattr(winreg, 'KEY_WOW64_64KEY', 0)
    for view in (access, winreg.KEY_READ):
        try:
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE,
                                r'SOFTWARE\Microsoft\Cryptography', 0, view) as key:
                return str(winreg.QueryValueEx(key, 'MachineGuid')[0])
        except OSError:
            continue
    return ''


def _volume_serial():
    if sys.platform != 'win32':
        return ''
    try:
        serial = ctypes.c_ulong()
        root = os.environ.get('SystemDrive', 'C:') + '\\'
        ok = ctypes.windll.kernel32.GetVolumeInformationW(
            ctypes.c_wchar_p(root), None, 0, ctypes.byref(serial), None, None, None, 0)
        return str(serial.value) if ok else ''
    except (AttributeError, OSError):
        return ''


def fingerprint():
    """Everything that ties the key to this installation; never leaves the machine."""
    parts = [_machine_guid(), _volume_serial(),
             os.environ.get('COMPUTERNAME', ''),
             os.environ.get('USERNAME', '') or os.environ.get('USER', '')]
    return '|'.join(parts).encode('utf-8')


def _key(material=None):
    if material is None:
        material = fingerprint()
    return hashlib.pbkdf2_hmac('sha256', material, SALT, ITERATIONS, 32)


def seal(values, path, shared=False):
    """Encrypt ``{'token': ..., 'device_id': ..., 'proxy': ...}``.

    ``shared=False`` (default) binds the key to this machine.  ``shared=True``
    uses the constant material instead, so any copy of the build can open it.
    """
    magic = MAGIC_SHARED if shared else MAGIC
    raw = json.dumps(values, ensure_ascii=False).encode('utf-8')
    nonce = os.urandom(NONCE)
    blob = magic + nonce + AESGCM(_key(SHARED_MATERIAL if shared else None)).encrypt(
        nonce, raw, magic)
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(blob)
    return target


def unseal(path, shared=False):
    """Return the stored values, or ``None`` when missing, foreign, or tampered with."""
    magic = MAGIC_SHARED if shared else MAGIC
    try:
        blob = Path(path).read_bytes()
    except OSError:
        return None
    if not blob.startswith(magic) or len(blob) <= len(magic) + NONCE:
        return None
    try:
        raw = AESGCM(_key(SHARED_MATERIAL if shared else None)).decrypt(
            blob[len(magic):len(magic) + NONCE], blob[len(magic) + NONCE:], magic)
    except Exception:
        return None
    try:
        values = json.loads(raw.decode('utf-8'))
    except (ValueError, UnicodeError):
        return None
    if not isinstance(values, dict) or not values.get('token') or not values.get('device_id'):
        return None
    return values


def default_path():
    return Path(__file__).resolve().parent / 'assets' / 'ub_seed.dat'


def shared_path():
    return Path(__file__).resolve().parent / 'assets' / 'ub_shared.dat'


def main(argv=None):
    import argparse
    import getpass

    parser = argparse.ArgumentParser(description='把移动端令牌封存进构建（仅本机可解）')
    parser.add_argument('--token', default=os.environ.get('UB_LAB_TOKEN', ''))
    parser.add_argument('--device', default=os.environ.get('UB_LAB_DEVICE', ''))
    # 默认直连：代理只是可选的加速，写进封存值反而会让别的机器连不上。
    parser.add_argument('--proxy', default=os.environ.get('UB_LAB_PROXY', ''))
    parser.add_argument('--out', default='')
    parser.add_argument('--shared', action='store_true',
                        help='封成全体共用的一份（任何副本都能解开）')
    parser.add_argument('--check', action='store_true', help='只验证已有文件能否解开并登录')
    args = parser.parse_args(argv)
    if not args.out:
        args.out = str(shared_path() if args.shared else default_path())

    if args.check:
        values = unseal(args.out, shared=args.shared)
        if values is None:
            print('无法解开（文件缺失、封存方式不符、或已被改动）：%s' % args.out)
            return 1
        print('封存可解，device_id 尾部 %s' % values['device_id'][-6:])
        import ub_lab
        account = ub_lab.Account(values['token'], values['device_id'], values.get('proxy', ''))
        account.ssid()
        print('登录成功')
        return 0

    token = (args.token or getpass.getpass('登录令牌：')).strip()
    device = (args.device or input('设备标识：')).strip()
    if not token or not device:
        parser.error('需要 --token 与 --device。')
    path = seal({'token': token, 'device_id': device, 'proxy': args.proxy},
                args.out, shared=args.shared)
    print('已封存 -> %s（%d 字节，%s）' % (
        path, path.stat().st_size, '全体共用' if args.shared else '仅本机可解'))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
