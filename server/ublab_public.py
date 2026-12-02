#!/usr/bin/env python3
"""Public downloads for charts with a visible jubeat Lab. detail page."""

from collections import OrderedDict
from html.parser import HTMLParser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import re
import threading
import time
import urllib.error
import urllib.request


DETAIL_URL = 'https://p.eagate.573.jp/game/jubeat/lab/p/fumen_detail.html?sid='
PRIVATE_RELAY = 'http://127.0.0.1:8099'
PUBLIC_ADDRESS = ('127.0.0.1', 8100)
MAX_CHART = 1 << 20
MAX_RESPONSE = 4 << 20
CACHE_MAX = 48
CHART_FIELDS = ('music_id', 'level', 'music_type', 'event_num', 'bar_note_num',
                'data_hash', 'note_hash', 'fumen_data')


class DetailPage(HTMLParser):
    def __init__(self):
        super().__init__()
        self.depth = 0
        self.card_depth = None
        self.id_depth = None
        self.id_text = []
        self.chart_ids = set()

    def handle_starttag(self, tag, attrs):
        if tag != 'div':
            return
        self.depth += 1
        classes = (dict(attrs).get('class') or '').split()
        if self.card_depth is None and 'fumen_info' in classes:
            self.card_depth = self.depth
        elif self.card_depth is not None and self.id_depth is None and 'seq_id' in classes:
            self.id_depth = self.depth

    def handle_data(self, data):
        if self.id_depth is not None:
            self.id_text.append(data)

    def handle_endtag(self, tag):
        if tag != 'div':
            return
        if self.depth == self.id_depth:
            self.chart_ids.update(re.findall(r'(?<![0-9])[0-9]{8}(?![0-9])', ''.join(self.id_text)))
            self.id_text.clear()
            self.id_depth = None
        if self.depth == self.card_depth:
            self.card_depth = None
        self.depth -= 1


def is_public(seq_id):
    url = DETAIL_URL + seq_id
    request = urllib.request.Request(url, headers={'User-Agent': 'ub-store public Lab catalog'})
    try:
        with urllib.request.urlopen(request, timeout=8) as response:
            if response.geturl() != url:
                return False
            page = response.read(MAX_RESPONSE + 1)
    except urllib.error.HTTPError as exc:
        if exc.code in (404, 410):
            return False
        raise
    if len(page) > MAX_RESPONSE:
        raise ValueError('Lab detail response is too large')
    parser = DetailPage()
    parser.feed(page.decode('utf-8', 'replace'))
    parser.close()
    return seq_id in parser.chart_ids


class PublicCharts:
    def __init__(self, key):
        self.key = key
        self.cache = OrderedDict()
        self.cache_lock = threading.Lock()
        self.fetch_slot = threading.Lock()

    def expire(self):
        now = time.monotonic()
        with self.cache_lock:
            for seq_id, (deadline, _, _) in list(self.cache.items()):
                if deadline <= now:
                    self.cache.pop(seq_id)

    def _fetch(self, seq_id):
        missing = {'ok': False, 'error': '没有找到该 ID 的公开谱面。'}
        if not is_public(seq_id):
            return 404, missing
        request = urllib.request.Request(PRIVATE_RELAY + '/chart/' + seq_id)
        request.add_unredirected_header('X-Ub-Key', self.key)
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        try:
            with opener.open(request, timeout=50) as response:
                raw = response.read(MAX_RESPONSE + 1)
        except urllib.error.HTTPError as exc:
            if exc.code == 404:
                return 404, missing
            raise
        if len(raw) > MAX_RESPONSE:
            raise ValueError('chart response is too large')
        data = json.loads(raw)
        chart = data.get('chart') if isinstance(data, dict) and data.get('ok') else None
        eve = chart.get('fumen_data') if isinstance(chart, dict) else None
        if not isinstance(eve, str) or not eve.strip() or len(eve) > MAX_CHART:
            raise ValueError('invalid chart response')
        public = {name: chart[name] for name in CHART_FIELDS if name in chart}
        public['fumen_id'] = seq_id
        return 200, {'ok': True, 'chart': public}

    def get(self, seq_id):
        with self.cache_lock:
            entry = self.cache.get(seq_id)
            if entry and entry[0] > time.monotonic():
                self.cache.move_to_end(seq_id)
                return entry[1:]
        if not self.fetch_slot.acquire(blocking=False):
            return 429, {'ok': False, 'error': '公开谱面服务繁忙，请稍后重试。'}
        try:
            status, payload = self._fetch(seq_id)
            lifetime = 300 if status == 200 else 60
            with self.cache_lock:
                self.cache[seq_id] = (time.monotonic() + lifetime, status, payload)
                self.cache.move_to_end(seq_id)
                while len(self.cache) > CACHE_MAX:
                    self.cache.popitem(last=False)
            return status, payload
        except (OSError, ValueError):
            return 502, {'ok': False, 'error': '暂时无法读取公开谱面，请稍后重试。'}
        finally:
            self.fetch_slot.release()


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        match = re.fullmatch(r'/chart/([0-9]{8})', self.path)
        if match:
            status, payload = self.server.charts.get(match.group(1))
        elif self.path == '/health':
            status, payload = 200, {'ok': True, 'public_charts': True}
        else:
            status, payload = 404, {'ok': False, 'error': 'unknown path'}
        data = json.dumps(payload, ensure_ascii=False).encode('utf-8')
        self.send_response(status)
        self.send_header('Content-Type', 'application/json; charset=utf-8')
        self.send_header('Content-Length', str(len(data)))
        if status == 429:
            self.send_header('Retry-After', '3')
        self.end_headers()
        self.wfile.write(data)


class PublicServer(ThreadingHTTPServer):
    def __init__(self, address, charts):
        self.charts = charts
        super().__init__(address, Handler)

    def service_actions(self):
        self.charts.expire()


def main():
    config = Path(__file__).resolve().with_name('secrets.json')
    key = str(json.loads(config.read_text(encoding='utf-8-sig')).get('api_key') or '').strip()
    if not key:
        raise SystemExit('The private Lab relay key is missing')
    with PublicServer(PUBLIC_ADDRESS, PublicCharts(key)) as server:
        server.serve_forever()


if __name__ == '__main__':
    main()
