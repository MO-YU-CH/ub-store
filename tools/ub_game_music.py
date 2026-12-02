"""Resolve a Lab. song title to the audio packages in the configured game."""

from pathlib import Path
import re
import unicodedata

from ub_newsong import game_paths, group_dir


_KANJI = re.compile(r'([\u3400-\u9fff]+)')


def _name(text):
    text = unicodedata.normalize('NFKC', text).casefold()
    return ''.join(chr(ord(ch) + 0x60) if 'ぁ' <= ch <= 'ゖ' else ch
                   for ch in text if not ch.isspace())


def _read_xml(path):
    try:
        from lxml import etree
    except ImportError:
        return None
    try:
        return etree.parse(str(path), etree.XMLParser(resolve_entities=False, no_network=True))
    except (OSError, etree.XMLSyntaxError):
        return None


def _readings(paths):
    readings = {}
    for path in (paths['music_table_official'], paths['music_table_overlay']):
        table = _read_xml(path)
        if table is None:
            continue
        for row in table.iter('data'):
            mid = row.findtext('music_id', '')
            raw = row.findtext('name_string', '')
            if not re.fullmatch(r'[0-9]+', mid):
                continue
            try:
                reading = bytes.fromhex(raw).decode('cp932')
            except (ValueError, UnicodeError):
                reading = raw
            readings[int(mid)] = _name(reading.strip('\x00'))
    return readings


def _named_songs(game, title, readings):
    matches = set()
    for root in (game / 'data', game / 'data_mods' / 'omnimix'):
        table = _read_xml(root / 'emblem-info' / 'emblem-info.xml')
        if table is None:
            continue
        for row in table.iter():
            mid = row.findtext('music_id', '')
            if not re.fullmatch(r'[0-9]+', mid) or int(mid) not in readings:
                continue
            label = row.findtext('name', '')
            name = re.sub(r'^【[^】]+】\s*(?:モノトーンの|オリジナルの)?', '', label)
            if _name(name) == title:
                matches.add(int(mid))
    return matches


def audio_packages(game, title):
    """Return the overlay and base packages for one unambiguous local song."""
    title = _name(title or '')
    if not game or not title:
        return ()
    paths = game_paths(game)
    readings = _readings(paths)
    matches = _named_songs(Path(game), title, readings)
    if not matches:
        matches = {mid for mid, reading in readings.items() if reading == title}
    if not matches:
        parts = _KANJI.split(title)
        if len(parts) > 1 and len(''.join(parts[::2])) >= 6:
            # Match the visible portion only where the game records a kana reading.
            pattern = re.compile('[ァ-ヺー]+'.join(re.escape(part) for part in parts[::2]))
            matches = {mid for mid, reading in readings.items() if pattern.fullmatch(reading)}
    if len(matches) != 1:
        return ()
    mid, = matches
    return tuple(Path(paths[key]) / group_dir(mid) / ('%d_msc.ifs' % mid)
                 for key in ('ifs_overlay', 'ifs_base'))
