"""Import decoded jubeat mobile EVE data and browse author-provided catalogs."""

from bisect import bisect_right
from dataclasses import dataclass, replace
from fractions import Fraction
from hashlib import sha256
from html.parser import HTMLParser
import json
from pathlib import Path
import re
import shutil
import tempfile
from urllib.parse import parse_qs, urljoin, urlsplit
from urllib.request import Request, urlopen

import ub_chart as charts


LAB_SEARCH = 'https://p.eagate.573.jp/game/jubeat/lab/p/search.html'
LAB_DETAIL = 'https://p.eagate.573.jp/game/jubeat/lab/p/fumen_detail.html'
LAB_RANKING = 'https://p.eagate.573.jp/game/jubeat/lab/p/ranking.html'
_EVENT = re.compile(rb'\s*[0-9]+\s*,\s*(?:END|MEASURE|HAKU|PLAY|LONG|TEMPO)\s*,\s*-?[0-9]+\s*')
_CHART_LIMIT = 1 << 20
_CATALOG_LIMIT = 4 << 20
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
        if (url.scheme, url.netloc, url.path) != (official.scheme, official.netloc, official.path):
            raise ValueError('请输入 jubeat Lab. 官方分享链接或谱面 ID。')
        value = parse_qs(url.query).get('sid', [''])[0]
    if re.fullmatch(r'[0-9]{8}', value) is None:
        raise ValueError('jubeat Lab. 谱面 ID 应为八位数字。')
    return LAB_DETAIL + '?sid=' + value


def _read(source, limit, timeout=15):
    url = urlsplit(source)
    if url.scheme.lower() in ('http', 'https'):
        if url.scheme != 'https' or not url.hostname or url.username or url.password:
            raise ValueError('远程谱面和目录需要使用 HTTPS 文件地址。')
        request = Request(source, headers={'User-Agent': 'ub-store mobile chart import'})
        with urlopen(request, timeout=timeout) as response:
            if urlsplit(response.geturl()).scheme != 'https':
                raise ValueError('下载地址跳转到了非 HTTPS 页面。')
            data = response.read(limit + 1)
    else:
        with Path(source).open('rb') as stream:
            data = stream.read(limit + 1)
    if len(data) > limit:
        raise ValueError('谱面或目录文件超过支持的大小。')
    return data


class _LabLinks(HTMLParser):
    def __init__(self):
        super().__init__()
        self.links = {}
        self.chart_id = None
        self.text = []

    def handle_starttag(self, tag, attrs):
        if tag != 'a':
            return
        url = urljoin(LAB_RANKING, dict(attrs).get('href') or '')
        self.chart_id = None
        if urlsplit(url).path == urlsplit(LAB_DETAIL).path:
            try:
                self.chart_id = lab_page(url).rsplit('=', 1)[1]
                self.text = []
            except ValueError:
                pass

    def handle_data(self, data):
        text = ' '.join(data.split())
        if self.chart_id and text:
            self.text.append(text)

    def handle_endtag(self, tag):
        if tag == 'a' and self.chart_id:
            if len(self.text) >= len(self.links.get(self.chart_id, ())):
                self.links[self.chart_id] = tuple(self.text)
            self.chart_id = None


def official_catalog():
    """Read public chart links and visible metadata from the official ranking page."""
    data = _read(LAB_RANKING, _CATALOG_LIMIT, timeout=6)
    try:
        html = data.decode('utf-8-sig')
    except UnicodeDecodeError:
        html = data.decode('cp932', errors='replace')
    parser = _LabLinks()
    parser.feed(html)
    parser.close()
    if not parser.links:
        raise ValueError('官方榜单没有返回可识别的谱面链接。')
    snapshot = {entry.lab_id: entry for entry in bundled_lab_entries()}
    rows = []
    for lab_id, words in parser.links.items():
        song = next((word for word in words if ' / ' in word), '')
        if not song and lab_id in snapshot:
            rows.append(snapshot[lab_id])
            continue
        title, _, artist = song.partition(' / ')
        author = next((word.split('：', 1)[1].strip() for word in words
                       if word.startswith('作成者名：')), '')
        label = words[0] if words and words[0] != song else ''
        rows.append(Entry('', title or label or ('Lab. ' + lab_id), artist.strip(),
                          author, '', lab_id, chart_title=label if title else ''))
    return rows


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
        if row.get('audio') and not remote:
            audio = _relative_file(source, str(row['audio']))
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
    audio = local_audio(entry)
    sound_name = 'audio' + audio.suffix.lower() if audio else ''
    converted = _mc_bytes(entry, events, sound_name)
    charts.parse_mc(converted)
    key_data = raw + b'\0' + converted + b'\0' + str(audio or '').encode('utf-8')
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
            shutil.copy2(audio, staged / sound_name)
        try:
            staged.rename(target)
        except OSError:
            if not (target / 'chart.mc').is_file():
                raise
    return str(target)
