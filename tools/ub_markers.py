"""Read preview Marker frames from a user's jubeat installation."""

from dataclasses import dataclass
from pathlib import Path
from struct import error as StructError
from xml.etree import ElementTree

import tdxt_encode as texture

# The game indexes both sequences in 10-tick steps on its 300 Hz chart clock.
FRAME_COUNT = 16
FRAME_SECONDS = 10 / 300
APPROACH_SECONDS = 155 / 300
PERFECT_SECONDS = FRAME_COUNT * FRAME_SECONDS


@dataclass(frozen=True)
class Marker:
    id: int
    label: str
    path: Path


@dataclass(frozen=True)
class Animation:
    approach: tuple
    perfect: tuple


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
            try:
                with path.open('rb') as atlas:
                    if atlas.read(4) == b'PXET':
                        paths[int(path.stem[-4:])] = path
            except OSError:
                continue
    return [Marker(i, '%s · %04d' % (names.get(i, '游戏 Marker'), i), path)
            for i, path in sorted(paths.items())]


def frames(marker):
    """Read the pre-hit frames and perfect judgment from the same local atlas."""
    try:
        entries = texture.read_pxet(str(marker.path))['items']
        blobs = {entry['name'].upper(): entry['blob'] for entry in entries}
        prefix = 'TM%04d_' % marker.id

        def sequence(name):
            images = tuple(texture.decode_tdxt(texture.lzss_decompress(blobs[prefix + name + '%02d' % i]))
                           for i in range(FRAME_COUNT))
            if any(image is None for image in images):
                raise ValueError('无效动画帧')
            return images

        return Animation(sequence('MA'), sequence('H4'))
    except (AssertionError, IndexError, KeyError, StructError, ValueError) as exc:
        raise ValueError('Marker 材质读取失败') from exc
