#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""ub-lab relay —— 替客户端向 Konami 取 jubeat Lab. 谱面并缓存。

为什么要有这一层：
  1. 令牌只留在这台机器上，客户端不再内嵌凭据，换号也不用重新打包；
  2. 同一张谱面只向 Konami 取一次，之后走本地缓存；
  3. 出口是日本，客户端在哪都能用；
  4. 请求在这里排队串行，天然避开 Imperva 的密集请求封锁。

只监听 127.0.0.1，由 Caddy 的 :80 反向代理 /lab* 路径对外。
"""

import gzip
import json
import os
import sys
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

BASE = Path(__file__).resolve().parent
CACHE_DIR = BASE / 'cache'
SECRET_PATH = BASE / 'secrets.json'

API = 'https://ayy-web.mo.konami.net/ayy/api/index.php'
OS_VERSION = 'Android OS 9 / API-28 (PQ3B.190801.07131748/G9650ZHU2ARC6)'
USER_AGENT = OS_VERSION + '/REDMI 25060RK16C/2021.3.45f2/Adreno (TM) 750'
CLIENT_VERSION = '4.4.3'
KEY_REQUEST = bytes.fromhex('9f9461954c3d6f5dd31b73c6dce7457259e62df9c8305f4f1ab277894e8ab507')
KEY_RESPONSE = bytes.fromhex('8c1205ca1cb7c546bf49bbf61eac16b4f982f68e15fef183074c23ba9087abc0')

THROTTLE = 0.6          # 两次 Konami 请求之间的最小间隔（秒）
SSID_LIFETIME = 1500.0  # 提前一点过期，避免踩在边界上
SEQ_LIMIT = 1 << 20     # 单张谱面 eve 文本上限

_lock = threading.Lock()   # 让 Konami 请求排成一条队
_last_call = [0.0]


def log(message):
    sys.stderr.write('%s %s\n' % (time.strftime('%Y-%m-%d %H:%M:%S'), message))
    sys.stderr.flush()


# --------------------------------------------------------------------------
# 协议编解码（与客户端 ub_lab.py 完全一致）
# --------------------------------------------------------------------------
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
        raise ValueError('服务端返回空响应')
    return json.loads(gzip.decompress(_unpad(_aes(key, blob[:16], blob[16:], False))))


def _envelope(command, params, ssid):
    stamp = time.strftime('%Y%m%d%H%M%S', time.gmtime(time.time() + 32400)) + '000'
    return {'ssid': ssid, 'command_name': command, 'bundle_version': '',
            'params': params, 'retry_info': 0, 'unique_id': stamp, 'version': CLIENT_VERSION}


# --------------------------------------------------------------------------
# Konami 会话
# --------------------------------------------------------------------------
class Session(object):
    """持有 token，按需刷新 ssid；所有外呼串行并限速。"""

    def __init__(self, token, device_id):
        self.token = token
        self.device_id = device_id
        self._ssid = ''
        self._expires = 0.0

    def _post(self, body):
        request = urllib.request.Request(API, data=body, headers={
            'User-Agent': USER_AGENT, 'Content-Type': 'application/x-gzip'})
        with urllib.request.urlopen(request, timeout=40) as response:
            return response.read()

    def sign_in(self):
        answer = _decode(self._post(_encode(_envelope('account.SignIn', {
            'graphics_memory_size': 1024, 'device_name': 'ub-store-relay',
            'system_memory_size': 3945, 'token': self.token, 'device_id': self.device_id,
            'processor_type': 'x86-64 SSE3 SSE4.1 SSE4.2 AVX',
            'graphics_device_name': 'Adreno (TM) 750'}, ''), KEY_REQUEST)), KEY_RESPONSE)
        if answer.get('resultCode') != 200:
            raise RuntimeError('登录失败：%s' % (answer.get('errorMessage') or answer.get('resultCode')))
        ssid = str((answer.get('result') or {}).get('ssid') or '')
        if not ssid:
            raise RuntimeError('登录没有返回会话标识')
        self._ssid, self._expires = ssid, time.time() + SSID_LIFETIME
        log('sign_in ok')
        return ssid

    def ssid(self, refresh=False):
        if refresh or not self._ssid or time.time() >= self._expires:
            return self.sign_in()
        return self._ssid

    def call(self, command, params):
        """同一个命令最多重试一次（401 时刷新 ssid）。"""
        for attempt in (0, 1):
            gap = time.time() - _last_call[0]
            if gap < THROTTLE:
                time.sleep(THROTTLE - gap)
            _last_call[0] = time.time()
            answer = _decode(self._post(_encode(
                _envelope(command, params, self.ssid(refresh=attempt > 0)), KEY_REQUEST)), KEY_RESPONSE)
            if answer.get('resultCode') == 401 and attempt == 0:
                log('%s 401，刷新会话后重试' % command)
                continue
            return answer
        return answer


_session = [None]


def session():
    if _session[0] is None:
        data = json.loads(SECRET_PATH.read_text(encoding='utf-8'))
        _session[0] = Session(str(data['token']), str(data['device_id']))
    return _session[0]


# --------------------------------------------------------------------------
# 缓存
# --------------------------------------------------------------------------
def cache_path(kind, key):
    safe = ''.join(ch for ch in str(key) if ch.isalnum() or ch in '-_')
    if not safe:
        raise ValueError('无效的标识')
    return CACHE_DIR / ('%s-%s.json' % (kind, safe))


def cache_read(kind, key):
    try:
        return json.loads(cache_path(kind, key).read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return None


def cache_write(kind, key, value):
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    target = cache_path(kind, key)
    temp = target.with_suffix('.tmp')
    temp.write_text(json.dumps(value, ensure_ascii=False), encoding='utf-8')
    temp.replace(target)


# --------------------------------------------------------------------------
# HTTP
# --------------------------------------------------------------------------
API_KEY = ['']


class Handler(BaseHTTPRequestHandler):
    server_version = 'ublab/1'
    protocol_version = 'HTTP/1.1'

    def log_message(self, fmt, *args):
        log('%s %s' % (self.address_string(), fmt % args))

    def _send(self, status, payload):
        body = json.dumps(payload, ensure_ascii=False).encode('utf-8')
        self.send_response(status)
        self.send_header('Content-Type', 'application/json; charset=utf-8')
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        path = self.path.split('?', 1)[0].rstrip('/') or '/'
        parts = [p for p in path.split('/') if p]

        if parts == ['health']:
            return self._send(200, {'ok': True, 'cached': len(list(CACHE_DIR.glob('*.json')))
                                    if CACHE_DIR.is_dir() else 0})

        if API_KEY[0] and self.headers.get('X-Ub-Key', '') != API_KEY[0]:
            return self._send(403, {'ok': False, 'error': 'bad key'})

        try:
            if len(parts) == 2 and parts[0] == 'chart':
                return self._chart(parts[1])
            if len(parts) == 2 and parts[0] == 'ranking':
                return self._ranking(parts[1])
            return self._send(404, {'ok': False, 'error': 'unknown path'})
        except Exception as exc:                       # 不要把栈泄给客户端
            log('ERROR %s: %s' % (path, exc))
            return self._send(502, {'ok': False, 'error': str(exc)})

    def _chart(self, seq_id):
        if not (seq_id.isdigit() and len(seq_id) == 8):
            return self._send(400, {'ok': False, 'error': '谱面 ID 应为 8 位数字'})
        cached = cache_read('chart', seq_id)
        if cached:
            return self._send(200, {'ok': True, 'cached': True, 'chart': cached})
        with _lock:
            answer = session().call('lab.DownloadSeq', {'fumen_id': seq_id})
        if answer.get('resultCode') != 200:
            # 404 而不是 502：中继明确回答了"这张取不到"，客户端据此直接报错，
            # 不该把它当成断网再回落去重打一次 Konami。
            return self._send(404, {'ok': False, 'error': answer.get('errorMessage')
                                    or 'rc=%s' % answer.get('resultCode')})
        chart = answer.get('result') or {}
        if not (chart.get('fumen_data') or '').strip():
            return self._send(404, {'ok': False, 'error': '谱面没有音符数据'})
        if len(chart['fumen_data']) > SEQ_LIMIT:
            return self._send(502, {'ok': False, 'error': '谱面超出支持大小'})
        cache_write('chart', seq_id, chart)
        log('chart %s fetched (%d bytes)' % (seq_id, len(chart['fumen_data'])))
        return self._send(200, {'ok': True, 'cached': False, 'chart': chart})

    def _ranking(self, music_id):
        if not music_id.isdigit():
            return self._send(400, {'ok': False, 'error': 'music_id 应为数字'})
        cached = cache_read('ranking', music_id)
        if cached:
            return self._send(200, {'ok': True, 'cached': True, 'rows': cached})
        with _lock:
            answer = session().call('lab.GetRecommendSeqRanking', {'music_id': int(music_id)})
        if answer.get('resultCode') != 200:
            return self._send(502, {'ok': False, 'error': answer.get('errorMessage')
                                    or 'rc=%s' % answer.get('resultCode')})
        rows = [r for r in (answer.get('result') or {}).get('fumen_list') or []
                if isinstance(r, dict)]
        cache_write('ranking', music_id, rows)
        return self._send(200, {'ok': True, 'cached': False, 'rows': rows})


def main():
    data = json.loads(SECRET_PATH.read_text(encoding='utf-8'))
    API_KEY[0] = str(data.get('api_key') or '')
    port = int(data.get('port') or 8099)
    host = str(data.get('host') or '127.0.0.1')
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    log('listening on %s:%d (auth %s)' % (host, port, 'on' if API_KEY[0] else 'OFF'))
    ThreadingHTTPServer((host, port), Handler).serve_forever()


if __name__ == '__main__':
    main()
