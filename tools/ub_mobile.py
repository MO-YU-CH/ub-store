"""Import decoded jubeat mobile EVE data and browse author-provided catalogs."""

from bisect import bisect_right
from dataclasses import dataclass, replace
from fractions import Fraction
from hashlib import sha256
import json
from pathlib import Path
import re
import tempfile
from time import sleep
from urllib.parse import parse_qs, urlencode, urljoin, urlsplit
from urllib.error import HTTPError, URLError
from urllib.request import ProxyHandler, Request, build_opener, urlopen

import ub_chart as charts


LAB_SEARCH = 'https://p.eagate.573.jp/game/jubeat/lab/p/search.html'
LAB_DETAIL = 'https://p.eagate.573.jp/game/jubeat/lab/p/fumen_detail.html'
LAB_RANKING = 'https://p.eagate.573.jp/game/jubeat/lab/p/ranking.html'
LAB_LOCAL_PROXY = 'http://127.0.0.1:10808'
_LAB_SHARE_PATH = '/game/jubeat/lab/fumen.html'
_EVENT = re.compile(rb'\s*[0-9]+\s*,\s*(?:END|MEASURE|HAKU|PLAY|LONG|TEMPO)\s*,\s*-?[0-9]+\s*')
_CHART_LIMIT = 1 << 20
_CATALOG_LIMIT = 4 << 20
_AUDIO_LIMIT = 80 << 20
_AUDIO_SUFFIXES = {'.wav', '.ogg', '.mp3', '.flac', '.m4a', '.aac', '.opus'}


@dataclass(frozen=True)
class Entry:
    source: str
    title: str
    artist: str = ''
    author: str = ''
    difficulty: str = 'EXT'
    lab_id: str = ''
    audio: str = ''
    chart_title: str = ''


def bundled_lab_entries():
    """A small directory of public detail pages available before the first refresh."""
    rows = (
        ('32314060', '気まぐれロマンティック', '', '土井千瑳', '新しい譜面'),
        ('15462633', 'Snow Goose', 'Mutsuhiko Izumi', '土井千瑳', '新しい譜面'),
        ('10918407', 'STELLAR WIND', 'L.E.D.', 'NA2ME543', 'たいむらぷす'),
        ('10513867', 'StaRgAZER', 'BEMANI Sound Team "TAG"', 'えら', '終わり　その2'),
        ('63757861', 'とってもとっても、ありがとう。', '日向美ビタースイーツ♪', 'えら', '終わり　その1'),
        ('41187357', 'ビューティフル レシート', 'Lucky Vacuum', '土井千瑳', '新しい譜面'),
        ('44325384', "I'm so Happy", 'Ryu☆', 'a', '低速'),
        ('93287825', "Everybody's Rich", 'REMO-CON', 'JUN', '新しい譜面'),
        ('12355277', 'Pacify', 'BEMANI Sound Team "SYUNN"', 'がるしあ', '新しい譜面'),
        ('41919607', '夏祭り', '', 'M.A.Y*', '新しい譜面'),
    )
    return [Entry('', title, artist, author, '', lab_id, chart_title=label)
            for lab_id, title, artist, author, label in rows]


def lab_page(value):
    value = value.strip()
    if not value:
        return LAB_SEARCH
    if '://' in value:
        url = urlsplit(value)
        official = urlsplit(LAB_DETAIL)
        if ((url.scheme, url.netloc) != (official.scheme, official.netloc)
                or url.path not in (official.path, _LAB_SHARE_PATH)):
            raise ValueError('请输入 jubeat Lab. 官方分享链接或谱面 ID。')
        value = parse_qs(url.query).get('sid', [''])[0]
    if re.fullmatch(r'[0-9]{8}', value) is None:
        raise ValueError('jubeat Lab. 谱面 ID 应为八位数字。')
    return LAB_DETAIL + '?sid=' + value


def _read(source, limit, timeout=15, opener=None):
    url = urlsplit(source)
    if url.scheme.lower() in ('http', 'https'):
        if url.scheme != 'https' or not url.hostname or url.username or url.password:
            raise ValueError('远程谱面和目录需要使用 HTTPS 文件地址。')
        request = Request(source, headers={'User-Agent': 'ub-store mobile chart import'})
        open_url = opener.open if opener else urlopen
        with open_url(request, timeout=timeout) as response:
            if urlsplit(response.geturl()).scheme != 'https':
                raise ValueError('下载地址跳转到了非 HTTPS 页面。')
            data = response.read(limit + 1)
    else:
        with Path(source).open('rb') as stream:
            data = stream.read(limit + 1)
    if len(data) > limit:
        raise ValueError('谱面或目录文件超过支持的大小。')
    return data


def _lab_nodes(node, name):
    return node.xpath('.//*[contains(concat(" ", normalize-space(@class), " "), $name)]',
                      name=' ' + name + ' ')


def _lab_text(node, name):
    matches = _lab_nodes(node, name)
    return ' '.join(''.join(matches[0].itertext()).split()) if matches else ''


def _lab_entry(node, lab_id):
    title, _, artist = _lab_text(node, 'original_music_info').partition(' / ')
    author = _lab_text(node, 'editor_name').partition('：')[2].strip()
    label = _lab_text(node, 'fumen_name')
    levels = _lab_nodes(node, 'level') or _lab_nodes(node, 'set_level')
    images = [src for item in levels for src in item.xpath('self::img/@src | .//img/@src')]
    level = re.search(r'/lv_(\d+(?:_\d+)?)\.gif$', images[0]) if images else None
    return Entry('', title or label or ('Lab. ' + lab_id), artist.strip(' -'), author,
                 level.group(1).replace('_', '.') if level else '', lab_id, chart_title=label)


def _lab_entries(page, base):
    rows = {}
    for card in _lab_nodes(page, 'fumen_container'):
        for link in card.xpath('.//a/@href'):
            url = urljoin(base, link)
            if urlsplit(url).path != urlsplit(LAB_DETAIL).path:
                continue
            try:
                lab_id = lab_page(url).rsplit('=', 1)[1]
            except ValueError:
                continue
            rows.setdefault(lab_id, _lab_entry(card, lab_id))
            break
    return list(rows.values())


def _next_public_page(page, url):
    current = urlsplit(url)
    criteria = parse_qs(current.query)
    index = int(criteria.pop('page', ['1'])[0])
    candidates = []
    for href in page.xpath('//a[@href]/@href'):
        target = urljoin(url, href)
        parsed = urlsplit(target)
        if (parsed.scheme, parsed.netloc, parsed.path) != (current.scheme, current.netloc, current.path):
            continue
        params = parse_qs(parsed.query)
        number = params.pop('page', [''])[0]
        # 榜单首页隐含默认排序，实际翻页链接会把这些参数写出来。
        expected = criteria or ({'t': ['0'], 'k': ['3']} if url == LAB_RANKING else {})
        if params == expected and number.isascii() and number.isdigit() and int(number) > index:
            candidates.append((int(number), target))
    return min(candidates)[1] if candidates else ''


class LabClient:
    """Read public Konami pages over the app proxy or the available default network."""

    def __init__(self):
        self.preferred_proxy = ''

    def _page(self, url, proxy):
        from lxml import etree

        proxy = (proxy or '').strip()
        if proxy and urlsplit(proxy).scheme not in ('http', 'https'):
            raise ValueError('Lab. 使用 HTTP/HTTPS 代理地址。')
        routes = (proxy,) if proxy else tuple(dict.fromkeys((self.preferred_proxy, '', LAB_LOCAL_PROXY)))
        for route in routes:
            opener = build_opener(ProxyHandler({'https': route})) if route else None
            try:
                data = _read(url, _CATALOG_LIMIT, timeout=10 if route else 5, opener=opener)
            except HTTPError as exc:
                raise RuntimeError('Konami 返回 HTTP %d。' % exc.code) from exc
            except (URLError, TimeoutError, ConnectionError) as exc:
                failure = exc
                continue
            if not proxy:
                self.preferred_proxy = route
            page = etree.HTML(data, parser=etree.HTMLParser(encoding='UTF-8', no_network=True))
            if page is None:
                raise ValueError('Konami 返回的页面为空。')
            return page, bool(route)
        raise ConnectionError('无法连接 Konami。请检查网络或更新器的 HTTP/HTTPS 代理设置。') from failure

    def catalog(self, proxy=''):
        page, proxied = self._page(LAB_RANKING, proxy)
        rows = _lab_entries(page, LAB_RANKING)
        if not rows:
            raise ValueError('Konami 榜单没有返回可识别的谱面。')
        return rows, proxied

    def _collect(self, urls, proxy, on_page=None, cancelled=None):
        rows = {}
        visited = set()
        proxied = False
        for url in urls:
            while url and url not in visited:
                if cancelled and cancelled():
                    return list(rows.values()), proxied
                if visited:
                    sleep(.35)
                visited.add(url)
                page, used_proxy = self._page(url, proxy)
                proxied = proxied or used_proxy
                found = _lab_entries(page, url)
                new = [e for e in found if e.lab_id not in rows]
                rows.update((e.lab_id, e) for e in new)
                if on_page:
                    on_page(new, len(visited), len(rows))
                url = _next_public_page(page, url) if found else ''
        return list(rows.values()), proxied

    def public_catalog(self, proxy='', on_page=None, cancelled=None):
        """Enumerate public result pages exposed by the recent ranking and level search."""
        urls = [LAB_RANKING] + [LAB_SEARCH + '?' + urlencode({'s': 2, 'level': n})
                               for n in range(1, 11)]
        rows, proxied = self._collect(urls, proxy, on_page, cancelled)
        if not rows and not (cancelled and cancelled()):
            raise ValueError('Konami 没有返回可识别的公开谱面。')
        return rows, proxied

    def search_song(self, title, proxy='', on_page=None, cancelled=None):
        page, proxied = self._page(LAB_SEARCH + '?' + urlencode({'s': 0, 'mname': title}), proxy)
        urls = {}
        for href in page.xpath('//a[@href]/@href'):
            parsed = urlsplit(urljoin(LAB_SEARCH, href))
            values = parse_qs(parsed.query)
            key = values.get('omid', [''])[0]
            if (parsed.scheme, parsed.netloc, parsed.path) == ('https', urlsplit(LAB_SEARCH).netloc,
                                                               urlsplit(LAB_SEARCH).path):
                if values.get('s') == ['1'] and re.fullmatch(r'[0-9a-f]{40}', key):
                    urls[key] = LAB_SEARCH + '?' + urlencode({'s': 1, 'omid': key})
        rows, used_proxy = self._collect(urls.values(), proxy, on_page, cancelled)
        return rows, proxied or used_proxy

    def detail(self, value, proxy=''):
        url = lab_page(value)
        if url == LAB_SEARCH:
            raise ValueError('请输入谱面 ID 或官方分享链接。')
        lab_id = url.rsplit('=', 1)[1]
        page, proxied = self._page(url, proxy)
        cards = _lab_nodes(page, 'fumen_info')
        if not cards or lab_id not in re.findall(r'[0-9]{8}', _lab_text(cards[0], 'seq_id')):
            raise ValueError('Konami 没有返回该 ID 的公开谱面详情。')
        return _lab_entry(cards[0], lab_id), proxied


def _relative_file(base, name):
    url = urlsplit(base)
    if url.scheme == 'https':
        dest = urljoin(base, name)
        target = urlsplit(dest)
        if (target.scheme, target.netloc) != (url.scheme, url.netloc):
            raise ValueError('目录中的谱面必须与目录文件位于同一 HTTPS 站点。')
        return dest
    root = Path(base).resolve().parent
    dest = (root / name).resolve()
    if root not in dest.parents:
        raise ValueError('目录中的文件应位于该目录或其子目录中。')
    return str(dest)


def catalog(source):
    """Read a decoded file, a folder, or a versioned local/HTTPS JSON catalog."""
    source = source.strip()
    if not source:
        raise ValueError('请选择移动端谱面文件、目录，或输入 HTTPS 下载地址。')
    remote = urlsplit(source).scheme.lower() in ('http', 'https')
    path = Path(source)
    if not remote and path.is_dir():
        return [Entry(str(p.resolve()), p.stem) for p in sorted(path.iterdir())
                if p.is_file() and p.suffix.lower() in ('.eve', '.txt')]
    name = Path(urlsplit(source).path).name if remote else path.name
    suffix = Path(name).suffix.lower()
    if suffix != '.json':
        if suffix not in ('.eve', '.txt'):
            raise ValueError('请选择解码后的 .eve/.txt，或可直接下载的目录 JSON。')
        if not remote and not path.is_file():
            raise ValueError('找不到移动端谱面文件。')
        return [Entry(source if remote else str(path.resolve()), Path(name).stem)]

    root = json.loads(_read(source, _CATALOG_LIMIT).decode('utf-8-sig'))
    if not isinstance(root, dict) or root.get('version') != 1 or not isinstance(root.get('charts'), list):
        raise ValueError('应使用 version 为 1 且包含 charts 列表的谱面目录。')
    entries = []
    for row in root['charts']:
        if not isinstance(row, dict) or not isinstance(row.get('file'), str) or not row['file'].strip():
            raise ValueError('目录条目缺少 file 字段。')
        file = _relative_file(source, row['file'])
        if Path(urlsplit(file).path).suffix.lower() not in ('.eve', '.txt'):
            raise ValueError('目录只接受 .eve 或 .txt 谱面。')
        lab_id = str(row.get('lab_id') or '')
        if lab_id:
            lab_page(lab_id)
        audio = ''
        if row.get('audio'):
            audio = _relative_file(source, str(row['audio']))
            if Path(urlsplit(audio).path).suffix.lower() not in _AUDIO_SUFFIXES:
                raise ValueError('目录条目指定了无法识别的音频格式。')
        entries.append(Entry(file, str(row.get('title') or Path(file).stem),
                             str(row.get('artist') or ''), str(row.get('author') or ''),
                             str(row.get('difficulty') or 'EXT'), lab_id, audio))
    return entries


def eve_events(data):
    if data.startswith(b'\xef\xbb\xbf'):
        data = data[3:]
    lines = [line for line in data.splitlines() if line.strip()]
    if not lines or any(not _EVENT.fullmatch(line) for line in lines):
        raise ValueError('文件不是已解码的移动端 EVE 谱面。')
    events = sorted(charts.parse_eve(data), key=lambda row: row[0])
    if not any(cmd == charts.CMD_TEMPO and value > 0 for _, cmd, value in events):
        raise ValueError('谱面缺少有效的 BPM。')
    if not any(cmd in (charts.CMD_PLAY, charts.CMD_LONG) for _, cmd, _ in events):
        raise ValueError('谱面没有可预览的音符。')
    return events


def eve_note(tick, command, value):
    """Return head and optional hold tail in native ticks and 4×4 indices."""
    if command == charts.CMD_PLAY:
        if not 0 <= value < 16:
            raise ValueError('谱面中的面板编号超出 0–15。')
        return tick, value, tick, value
    panel = value & 15
    length = (value >> 6) & 3
    dx, dy = charts.OUTWARD_VECTOR[(value >> 4) & 3]
    x = panel % 4 + dx * length
    y = panel // 4 + dy * length
    if value <= 0 or not 0 <= x < 4 or not 0 <= y < 4 or value >> 8 == 0:
        raise ValueError('谱面中的长按事件无效。')
    return tick, panel, tick + (value >> 8), y * 4 + x


def fetch_chart(entry):
    data = _read(entry.source, _CHART_LIMIT)
    return eve_events(data), data


def local_audio(entry):
    path = Path(entry.audio) if entry.audio else Path(entry.source)
    if entry.audio:
        if path.is_file() and path.suffix.lower() in _AUDIO_SUFFIXES:
            return path
        raise ValueError('没有找到目录条目指定的本地音频。')
    if urlsplit(entry.source).scheme == 'https':
        return None
    for candidate in sorted(path.parent.glob(path.stem + '.*')):
        if candidate.is_file() and candidate.suffix.lower() in _AUDIO_SUFFIXES:
            return candidate
    return None


def read_audio(entry):
    """Read an associated audio file, including one advertised by a HTTPS catalog."""
    if entry.audio and urlsplit(entry.audio).scheme == 'https':
        return Path(urlsplit(entry.audio).path).name, _read(entry.audio, _AUDIO_LIMIT)
    path = local_audio(entry)
    if path:
        return path.name, _read(str(path), _AUDIO_LIMIT)
    return None


def _mc_bytes(entry, events, audio_name=''):
    tempo = {}
    for tick, cmd, value in events:
        if cmd == charts.CMD_TEMPO:
            if value <= 0:
                raise ValueError('BPM 事件无效。')
            tempo[tick] = value
    tempo.setdefault(0, next(iter(tempo.values())))
    ticks = sorted(tempo)
    beats = [Fraction(0)]
    for a, b in zip(ticks, ticks[1:]):
        beats.append(beats[-1] + Fraction((b - a) * 1000000, 300 * tempo[a]))

    def triplet(tick):
        i = bisect_right(ticks, tick) - 1
        beat = beats[i] + Fraction((tick - ticks[i]) * 1000000, 300 * tempo[ticks[i]])
        whole, numerator = divmod(beat.numerator, beat.denominator)
        return [whole, numerator, beat.denominator]

    notes = []
    for tick, cmd, value in events:
        if cmd not in (charts.CMD_PLAY, charts.CMD_LONG):
            continue
        start, panel, end, tail = eve_note(tick, cmd, value)
        note = {'beat': triplet(start), 'index': panel}
        if end > start:
            note.update(endbeat=triplet(end), endindex=tail)
        notes.append(note)
    meta = {'mode': 4, 'version': entry.difficulty, 'creator': entry.author,
            'song': {'title': entry.title, 'artist': entry.artist}}
    if audio_name:
        meta['song']['file'] = audio_name
    doc = {'meta': meta, 'time': [{'beat': triplet(t), 'bpm': 60000000 / tempo[t]} for t in ticks],
           'note': notes}
    return json.dumps(doc, ensure_ascii=False, indent=2).encode('utf-8')


def save_download(entry, cache, audio_path=''):
    """Add to the existing download library without modifying the selected source file."""
    if audio_path:
        entry = replace(entry, audio=audio_path)
    events, raw = fetch_chart(entry)
    audio = read_audio(entry)
    sound_name = 'audio' + Path(audio[0]).suffix.lower() if audio else ''
    converted = _mc_bytes(entry, events, sound_name)
    charts.parse_mc(converted)
    key_data = raw + b'\0' + converted + b'\0' + entry.lab_id.encode('ascii')
    if audio:
        key_data += sha256(audio[1]).digest()
    target = Path(cache) / ('mobile-' + sha256(key_data).hexdigest()[:20])
    if (target / 'chart.mc').is_file():
        return str(target)
    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='mobile-', dir=str(target.parent)) as temp:
        staged = Path(temp) / 'complete'
        staged.mkdir()
        (staged / 'chart.eve').write_bytes(raw)
        (staged / 'chart.mc').write_bytes(converted)
        if audio:
            (staged / sound_name).write_bytes(audio[1])
        if entry.lab_id:
            metadata = {'lab_id': entry.lab_id, 'title': entry.title, 'artist': entry.artist,
                        'author': entry.author, 'difficulty': entry.difficulty, 'chart_title': entry.chart_title,
                        'audio': sound_name}
            (staged / 'lab.json').write_text(json.dumps(metadata, ensure_ascii=False), encoding='utf-8')
        try:
            staged.rename(target)
        except OSError:
            if not (target / 'chart.mc').is_file():
                raise
    return str(target)


def saved_lab_chart(folder):
    folder = Path(folder)
    try:
        data = json.loads((folder / 'lab.json').read_text(encoding='utf-8'))
        lab_id = data['lab_id']
        file = folder / 'chart.eve'
        if not isinstance(lab_id, str) or re.fullmatch(r'[0-9]{8}', lab_id) is None or not file.is_file():
            return None
        audio_name = str(data.get('audio') or '')
        audio = (folder / audio_name) if audio_name and Path(audio_name).name == audio_name else None
        return Entry(str(file), str(data['title']), str(data['artist']), str(data['author']),
                     str(data['difficulty']), lab_id, str(audio) if audio and audio.is_file() else '',
                     str(data.get('chart_title') or ''))
    except (OSError, KeyError, AttributeError, TypeError, ValueError):
        return None


def saved_lab_charts(cache):
    rows = {}
    for meta in sorted(Path(cache).glob('mobile-*/lab.json')):
        entry = saved_lab_chart(meta.parent)
        if entry:
            rows[entry.lab_id] = entry
    return rows
