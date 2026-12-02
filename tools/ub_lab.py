"""Download jubeat Lab. charts through the official mobile API.

The mobile client talks to one JSON endpoint whose body is
``[16B IV][AES-256-CBC-PKCS7(gzip(payload))]``.  Requests and responses use
two different client-side keys, so forging a request only needs the static
keys below -- no device, no proxy, no game running.

Signing in refreshes ``ssid`` from a stored ``token``/``device_id`` pair, which
is what makes ``lab.DownloadSeq`` usable without touching the phone.
"""

from dataclasses import dataclass
import gzip
import json
import os
from pathlib import Path
import re
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid

import ub_chart as charts

from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

API = 'https://ayy-web.mo.konami.net/ayy/api/index.php'
LAB_URL = 'https://p.eagate.573.jp/game/jubeat/lab/p/fumen_detail.html'

PUBLIC_RELAY_URL = 'https://dlsite.momo-yu.com/ub-lab'
REMOTE_TIMEOUT = 65

OS_VERSION = 'Android OS 9 / API-28 (PQ3B.190801.07131748/G9650ZHU2ARC6)'
USER_AGENT = OS_VERSION + '/REDMI 25060RK16C/2021.3.45f2/Adreno (TM) 750'
CLIENT_VERSION = '4.4.3'
PLATFORM = 2

# Static client keys recovered from the running client; not account credentials.
KEY_REQUEST = bytes.fromhex('9f9461954c3d6f5dd31b73c6dce7457259e62df9c8305f4f1ab277894e8ab507')
KEY_RESPONSE = bytes.fromhex('8c1205ca1cb7c546bf49bbf61eac16b4f982f68e15fef183074c23ba9087abc0')

_SEQ = re.compile(r'[0-9]{8}')
_HOLD = re.compile(r'^\s*-?\d+\s*,\s*LONG\s*,\s*-?\d+\s*$', re.I)
_CHART_LIMIT = 1 << 20
_SSID_LIFETIME = 1800.0
# 批量下载之间的间隔秒数：太快会被 Imperva 判成异常流量。
_THROTTLE = 0.6


@dataclass(frozen=True)
class Chart:
    """One Lab. chart as returned by ``lab.DownloadSeq``."""

    seq_id: str
    music_id: int = 0
    level: int = 0
    music_type: int = 0
    event_num: int = 0
    bar_note_num: int = 0
    data_hash: str = ''
    note_hash: str = ''
    eve: str = ''
    rewritten: int = 0
    dropped: int = 0

    def events(self):
        return charts.parse_eve(self.eve.encode('utf-8'))


def fetch(account, seq_id):
    """Download and verify one Lab. chart; ``account`` may be ``None``.

    ``None`` means "relay only" -- the GUI uses it when the user never supplied
    a token, which is now the normal case because the relay holds the credential.
    """
    chart = download(account, seq_id)
    try:
        charts.parse_eve(chart.eve.encode('utf-8'))
    except Exception as exc:
        raise ValueError('Lab. 谱面 %s 无法解析：%s' % (chart.seq_id, exc)) from exc
    return chart


class Account:
    """Hold the mobile session: sign in once, refresh ``ssid`` when it expires."""

    def __init__(self, token, device_id, proxy='', device_name='ub-store', builtin=False):
        self.token = token.strip()
        self.device_id = device_id.strip()
        self.device_name = device_name
        self.proxy = proxy.strip()
        # 内置凭据与"用户自己填的"走不同路线：内置的只是最后兜底，
        # 让中继成为默认路径。见 download()。
        self.builtin = builtin
        self.player_id = ''
        self._ssid = ''
        self._expires = 0.0

    def _opener(self):
        proxy = self.proxy or ''
        if proxy and not proxy.lower().startswith(('http://', 'https://')):
            proxy = 'http://' + proxy
        return urllib.request.build_opener(urllib.request.ProxyHandler(
            {'http': proxy, 'https': proxy})) if proxy else None

    def _post(self, body):
        request = urllib.request.Request(API, data=body, headers={
            'User-Agent': USER_AGENT, 'Content-Type': 'application/x-gzip'})
        try:
            return self._send(request)
        except urllib.error.HTTPError:
            raise
        except (urllib.error.URLError, OSError):
            # 代理是「本机恰好开着它」才有用的东西：封存或配置文件里留下的端口，
            # 换一台机器就没人监听。与其让下载整个失败，不如退回直连——
            # Konami 的这个接口在国内可以直连，代理只是可选的加速。
            if not self.proxy:
                raise
            self.proxy = ''
            return self._send(request)

    def _send(self, request):
        opener = self._opener()
        open_url = opener.open if opener else urllib.request.urlopen
        with open_url(request, timeout=30) as response:
            return response.read()

    def sign_in(self):
        """Exchange the stored token for a fresh ``ssid``."""
        if not self.token or not self.device_id:
            raise ValueError('需要先填写登录令牌和设备标识。')
        payload = _envelope('account.SignIn', {
            'graphics_memory_size': 1024, 'device_name': self.device_name,
            'system_memory_size': 3945, 'token': self.token, 'device_id': self.device_id,
            'processor_type': 'x86-64 SSE3 SSE4.1 SSE4.2 AVX',
            'graphics_device_name': 'Adreno (TM) 750'}, '')
        answer = _decode(self._post(_encode(payload, KEY_REQUEST)), KEY_RESPONSE)
        if answer.get('resultCode') != 200:
            raise RuntimeError('登录失败：%s' % (answer.get('errorMessage') or answer.get('resultCode')))
        result = answer.get('result') or {}
        ssid = str(result.get('ssid') or '')
        if not ssid:
            raise RuntimeError('登录没有返回会话标识。')
        self._ssid = ssid
        self._expires = time.time() + _SSID_LIFETIME
        return ssid

    def ssid(self, refresh=False):
        if refresh or not self._ssid or time.time() >= self._expires:
            return self.sign_in()
        return self._ssid

    def call(self, command, params=None, retry=True):
        """Send one command; a 401 re-signs in once and repeats it."""
        body = _encode(_envelope(command, params or {}, self.ssid()), KEY_REQUEST)
        answer = _decode(self._post(body), KEY_RESPONSE)
        if answer.get('resultCode') == 401 and retry:
            self.ssid(refresh=True)
            return self.call(command, params, retry=False)
        return answer

    def anonymous(self, command, params=None):
        """Send a command with no session, which is how a new account starts."""
        body = _encode(_envelope(command, params or {}, ''), KEY_REQUEST)
        return _decode(self._post(body), KEY_RESPONSE)

    def chart(self, seq_id):
        """Download one Lab. chart, verified against the decoder used for imports."""
        return fetch(self, seq_id)

    def rankings(self, music_id):
        """Charts other players published for one arcade song id."""
        answer = self.call('lab.GetRecommendSeqRanking', {'music_id': int(music_id)})
        if answer.get('resultCode') != 200:
            raise RuntimeError('榜单读取失败：%s' % (answer.get('errorMessage') or answer.get('resultCode')))
        return [row for row in (answer.get('result') or {}).get('fumen_list') or []
                if isinstance(row, dict) and _SEQ.fullmatch(str(row.get('fumen_id') or ''))]


def _envelope(command, params, ssid):
    stamp = time.strftime('%Y%m%d%H%M%S', time.gmtime(time.time() + 32400)) + '000'
    return {'ssid': ssid, 'command_name': command, 'bundle_version': '',
            'params': params, 'retry_info': 0, 'unique_id': stamp, 'version': CLIENT_VERSION}


def _pad(data):
    return data + bytes([16 - len(data) % 16]) * (16 - len(data) % 16)


def _unpad(data):
    size = data[-1] if data else 0
    return data[:-size] if 1 <= size <= 16 and data[-size:] == bytes([size]) * size else data


def _aes(key, iv, data, encrypt):
    worker = Cipher(algorithms.AES(key), modes.CBC(iv))
    run = worker.encryptor() if encrypt else worker.decryptor()
    return run.update(data) + run.finalize()


def _encode(payload, key):
    raw = json.dumps(payload, separators=(',', ':'), ensure_ascii=False).encode('utf-8')
    iv = os.urandom(16)
    return iv + _aes(key, iv, _pad(gzip.compress(raw, 6)), True)


def _decode(blob, key):
    if len(blob) < 32:
        raise ValueError('服务端返回了空响应。')
    plain = _unpad(_aes(key, blob[:16], blob[16:], False))
    return json.loads(gzip.decompress(plain))


def hold_note(value):
    """Decode a LONG payload into ``(panel, tail, x, y)``; ``None`` when unusable."""
    if value <= 0:
        return None
    panel = value & 15
    length = (value >> 6) & 3
    dx, dy = charts.OUTWARD_VECTOR[(value >> 4) & 3]
    x = panel % 4 + dx * length
    y = panel // 4 + dy * length
    if not (0 <= x < 4 and 0 <= y < 4):
        return None
    return panel, value >> 8, x, y


def playable(eve):
    """Rewrite holds the arcade chart format cannot store.

    A Lab. author can place a hold with no length; the game draws it as a plain
    note.  ``.mc`` needs an end beat, so those lines become PLAY notes, and a
    hold whose panel is unusable is dropped.  Returns ``(text, rewritten, dropped)``.
    """
    lines, rewritten, dropped = [], 0, 0
    for line in eve.splitlines(keepends=True):
        body = line.rstrip('\r\n')
        ending = line[len(body):]
        if not _HOLD.match(body):
            lines.append(line)
            continue
        value = int(body.split(',')[-1])
        note = hold_note(value)
        if note and note[1] > 0:
            lines.append(line)
            continue
        tick, panel = int(body.split(',')[0]), value & 15
        if note or value > 0 and panel <= 15:
            lines.append('%8d,%-8s,%8d%s' % (tick, 'PLAY', panel, ending))
            rewritten += 1
        else:
            dropped += 1
    return ''.join(lines), rewritten, dropped


def seq_page(value):
    """Normalise an eight-digit id or an official share link into the id."""
    text = str(value or '').strip()
    if '://' in text:
        link = urllib.parse.urlsplit(text)
        official = urllib.parse.urlsplit(LAB_URL)
        if (link.scheme, link.netloc) != (official.scheme, official.netloc):
            raise ValueError('请输入 jubeat Lab. 谱面 ID 或官方分享链接。')
        match = re.search(r'[?&]sid=([0-9]{8})', text)
        if not match:
            raise ValueError('请输入 jubeat Lab. 谱面 ID 或官方分享链接。')
        text = match.group(1)
    if not _SEQ.fullmatch(text):
        raise ValueError('jubeat Lab. 谱面 ID 应为八位数字。')
    return text


def enroll(proxy='', device_name='ub-store'):
    """Create a brand-new guest account for this installation; no credentials.

    This is exactly what the mobile client does the first time it starts:
    ``IssueDeviceID`` hands out a device id, ``Regist`` creates the account and
    returns its token, then ``SignIn`` turns that token into a session.
    ``RegistAdId`` only feeds the advertising SDK and fails harmlessly without one.
    """
    account = Account('', '', proxy, device_name)
    issued = account.anonymous('account.IssueDeviceID',
                               {'os_version': OS_VERSION, 'platform': PLATFORM})
    if issued.get('resultCode') != 200:
        raise RuntimeError('设备标识申请失败：%s'
                           % (issued.get('errorMessage') or issued.get('resultCode')))
    device = str((issued.get('result') or {}).get('device_id') or '')
    if not device:
        raise RuntimeError('服务端没有返回设备标识。')

    account.anonymous('account.RegistAdId', {
        'adjust_id': uuid.uuid4().hex, 'is_stress_check': 0,
        'ad_id': str(uuid.uuid4()), 'player_id': '', 'idfv': None})

    created = account.anonymous('account.Regist', {
        'os_version': OS_VERSION, 'lab_user_id': None, 'lab_user_password': None,
        'uuid': None, 'platform': PLATFORM, 'os_id': '0'})
    if created.get('resultCode') != 200:
        raise RuntimeError('账号注册失败：%s'
                           % (created.get('errorMessage') or created.get('resultCode')))
    result = created.get('result') or {}
    token = str(result.get('token') or '')
    if not token:
        raise RuntimeError('注册没有返回登录令牌。')
    account.token, account.device_id = token, device
    account.player_id = str(result.get('player_id') or '')
    account.sign_in()
    return account


def remote_chart(seq_id):
    """Ask the relay for one chart; ``None`` means "fall back to talking to Konami".

    A network failure, a refused key or garbage all fall back, because a user
    with a working token should still get their chart when the server is down or
    moved.  A 404 is different: the relay reached Konami and Konami said no, so
    repeating the same request locally would only fail again with a worse
    message.
    """
    base = os.environ.get('UB_LAB_RELAY_URL', '').strip().rstrip('/')
    key = os.environ.get('UB_LAB_RELAY_KEY', '').strip()
    if not key or not base.startswith('https://'):
        base = os.environ.get('UB_LAB_PUBLIC_RELAY_URL', PUBLIC_RELAY_URL).strip().rstrip('/')
        key = ''
    if not base.startswith('https://'):
        return None
    try:
        request = urllib.request.Request('%s/chart/%s' % (base, seq_id), headers={
            'User-Agent': 'ub-store Lab chart client', 'Accept': 'application/json',
        })
        if key:
            request.add_unredirected_header('X-Ub-Key', key)
        with urllib.request.urlopen(request, timeout=REMOTE_TIMEOUT) as response:
            if urllib.parse.urlsplit(response.geturl()).scheme != 'https':
                return None
            body = response.read(4 * _CHART_LIMIT + 1)
            if len(body) > 4 * _CHART_LIMIT:
                return None
            answer = json.loads(body.decode('utf-8'))
    except urllib.error.HTTPError as exc:
        if exc.code == 429:
            raise RuntimeError('公开谱面服务繁忙，请稍后重试。') from exc
        if exc.code == 404:
            try:
                detail = json.loads(exc.read().decode('utf-8'))
            except (ValueError, OSError):
                detail = {}
            raise RuntimeError('谱面 %s 取不到：%s'
                               % (seq_id, (detail or {}).get('error') or '服务器拒绝')) from exc
        return None
    except (urllib.error.URLError, OSError, ValueError):
        return None
    if not isinstance(answer, dict) or not answer.get('ok'):
        return None
    chart = answer.get('chart')
    return chart if isinstance(chart, dict) and chart.get('fumen_data') else None


def _direct_result(account, seq_id):
    """问 Konami 要一张谱面；连不上返回 ``None``，被明确拒绝则直接抛错。"""
    try:
        answer = account.call('lab.DownloadSeq', {'fumen_id': seq_id})
    except (urllib.error.URLError, OSError):
        return None                     # 网络层不通，交给中继
    if answer.get('resultCode') != 200:
        raise RuntimeError('谱面 %s 下载失败：%s'
                           % (seq_id, answer.get('errorMessage') or answer.get('resultCode')))
    return answer.get('result') or {}


def download(account, seq_id):
    """取一张谱面，按三级顺序：用户自己的账号 → 中继 → 内置凭据。

    优先使用用户保存的账号。没有自填账号或直连网络不可用时使用中继。
    私有构建可附带一个兜底账号，在中继不可用时使用。
    """
    seq_id = seq_page(seq_id)
    own = account is not None and not account.builtin
    result = _direct_result(account, seq_id) if own else None
    if result is None:
        result = remote_chart(seq_id)              # 404 会在这里直接抛出去
    if result is None and account is not None and not own:
        result = _direct_result(account, seq_id)   # 中继不可用，内置令牌兜底
    if result is None:
        raise RuntimeError('公开谱面服务暂不可用，请稍后重试。')
    eve = result.get('fumen_data') or ''
    if not eve.strip():
        raise RuntimeError('谱面 %s 没有返回音符数据。' % seq_id)
    if len(eve) > _CHART_LIMIT:
        raise ValueError('谱面 %s 超过支持的大小。' % seq_id)
    _, rewritten, dropped = playable(eve)
    return Chart(seq_id, int(result.get('music_id') or 0), int(result.get('level') or 0),
                 int(result.get('music_type') or 0), int(result.get('event_num') or 0),
                 int(result.get('bar_note_num') or 0), str(result.get('data_hash') or ''),
                 str(result.get('note_hash') or ''), eve, rewritten, dropped)


def store(chart, directory):
    """Write the EVE text next to the download library so imports can reuse it."""
    target = Path(directory)
    target.mkdir(parents=True, exist_ok=True)
    path = target / ('lab-' + chart.seq_id + '.eve')
    path.write_bytes(chart.eve.encode('utf-8'))
    return path


def entry(chart, directory, title='', author='', difficulty='EXT'):
    """Build the import entry used by :mod:`ub_mobile`.

    The original text stays on disk; a cleaned copy is only written when the
    chart needs it, so imports keep working without hiding what the server sent.
    """
    import ub_mobile as mobile

    source = store(chart, directory)
    if chart.rewritten or chart.dropped:
        text, _, _ = playable(chart.eve)
        source = source.with_name(source.stem + '-playable.eve')
        source.write_bytes(text.encode('utf-8'))
    return mobile.Entry(str(source), title or ('Lab. ' + chart.seq_id),
                        '', author, difficulty, chart.seq_id)


def _sealed():
    """The token sealed into this build; only decodable on the machine that made it."""
    try:
        import ub_seed
    except ImportError:
        return None
    return ub_seed.unseal(ub_seed.default_path())


def _shared():
    """The token every copy of the build shares, so users never fill one in."""
    try:
        import ub_seed
    except ImportError:
        return None
    return ub_seed.unseal(ub_seed.shared_path(), shared=True)


def load_account(path):
    """Read the local token pair, then the machine-bound one, then the shared one.

    A file the user filled in wins over both built-ins, so replacing the bundled
    credential only means writing a normal ``lab_account.json``.  The shared
    token is last on purpose: it is somebody else's account, and anything a user
    supplies should beat it.
    """
    try:
        data = json.loads(Path(path).read_text(encoding='utf-8'))
    except (OSError, ValueError):
        data = {}
    if isinstance(data, dict):
        token, device = str(data.get('token') or ''), str(data.get('device_id') or '')
        if token and device:
            return Account(token, device, str(data.get('proxy') or ''))
    for values in (_sealed(), _shared()):
        if values:
            return Account(str(values['token']), str(values['device_id']),
                           str(values.get('proxy') or ''), builtin=True)
    return None


def save_account(path, token, device_id, proxy=''):
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps({'token': token.strip(), 'device_id': device_id.strip(),
                                  'proxy': proxy.strip()}, ensure_ascii=False), encoding='utf-8')
    return target


def main(argv=None):
    import argparse

    parser = argparse.ArgumentParser(description='下载 jubeat Lab. 谱面')
    parser.add_argument('ids', nargs='+', help='八位谱面 ID 或官方分享链接')
    parser.add_argument('--token', default=os.environ.get('UB_LAB_TOKEN', ''))
    parser.add_argument('--device', default=os.environ.get('UB_LAB_DEVICE', ''))
    parser.add_argument('--proxy', default=os.environ.get('UB_LAB_PROXY', ''))
    parser.add_argument('--out', default='lab_charts', help='EVE 输出目录')
    args = parser.parse_args(argv)
    if not args.token or not args.device:
        parser.error('需要 --token 与 --device（或对应环境变量）。')
    account = Account(args.token, args.device, args.proxy)
    failed = 0
    for index, value in enumerate(args.ids):
        if index:
            # Konami 前面的 Imperva 会在一串密集请求之后整片回 HTTP 400，
            # 连读命令都一起挡；留出间隔比事后重试便宜得多。
            time.sleep(_THROTTLE)
        try:
            chart = account.chart(value)
            path = store(chart, args.out)
            extra = ''
            if chart.rewritten or chart.dropped:
                extra = '  零长度长按：转音符 %d，丢弃 %d' % (chart.rewritten, chart.dropped)
            print('%s  music=%s  events=%s%s  -> %s'
                  % (chart.seq_id, chart.music_id, chart.event_num, extra, path))
        except (ValueError, RuntimeError, urllib.error.URLError) as exc:
            failed += 1
            print('%s  失败：%s' % (value, exc))
    return 1 if failed else 0


if __name__ == '__main__':
    raise SystemExit(main())
