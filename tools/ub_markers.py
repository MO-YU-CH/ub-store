"""Read preview Marker frames from a user's jubeat installation."""

from dataclasses import dataclass
from pathlib import Path
import re
from xml.etree import ElementTree

import tdxt_encode as texture


@dataclass(frozen=True)
class Marker:
    id: int
    label: str
    path: Path


def discover(game):
    if not game:
        return []
    game = Path(game)
    roots = (game / 'data', game / 'data_mods' / 'omnimix')
    paths, names = {}, {}
    for root in roots:
        db = root / 'theme_info' / 'theme_info.xml'
        try:
            text = db.read_bytes().decode('cp932', 'replace')
            for row in ElementTree.fromstring(text).findall('./body/data'):
                number = (row.findtext('theme_id') or '').strip()
                label = (row.findtext('name_j') or '').strip()
                if number.isdecimal() and label:
                    names[int(number)] = label
        except (OSError, ElementTree.ParseError):
            pass
        for path in (root / 'd3' / 'model').glob('tex_l44_tm[0-9][0-9][0-9][0-9].bin'):
            paths[int(path.stem[-4:])] = path
    return [Marker(i, '%s · %04d' % (names.get(i, '游戏 Marker'), i), path)
            for i, path in sorted(paths.items())]


def frames(marker):
    filename = str(marker.path)
    try:
        entries = texture.read_pxet(filename)['items']
        taps = sorted((e for e in entries if re.fullmatch(r'TM\d{4}_MA\d{2}', e['name'], re.I)),
                      key=lambda e: e['name'])
        images = tuple(texture.decode_tdxt(texture.lzss_decompress(item['blob'])) for item in taps)
    except (AssertionError, IndexError, ValueError) as exc:
        raise ValueError('Marker 材质读取失败') from exc
    if not images or any(im is None for im in images):
        raise ValueError('Marker 没有可用的点按动画帧')
    return images
