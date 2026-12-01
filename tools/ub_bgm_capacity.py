"""Expand the verified L44 sound engine and prepare oversized IFS audio."""

import hashlib
import struct

import ub_audio as audio
from ub_chart import MiscIfs


MIB = 1 << 20
STOCK_LIMIT = 0x780000
EXPANDED_LIMIT = 20 * MIB
POOL_SIZE = 76 * MIB
SOUND_PATHS = ('sound.dll', 'modules/sound.dll')
PLAYBACK_MEMBERS = ('bgm.bin', 'idx.bin')
RESAMPLE_RATES = (48000, 44100, 32000, 24000, 22050, 16000, 12000, 11025, 8000)
_STOCK_HASH = '38bb955a472f2d43437c45279279ae3d82190579a92ce1fe4aa834bb6342e994'
_EXPANDED_HASH = '20fbd7676ccacafef8ff63cf1be6ee10fe1948e25d35512c8fd755ccb5f11797'


def capacity(image):
    return {_STOCK_HASH: STOCK_LIMIT, _EXPANDED_HASH: EXPANDED_LIMIT}.get(
        hashlib.sha256(image).hexdigest())


def expand(image, required):
    current = capacity(image)
    if required > EXPANDED_LIMIT:
        raise ValueError('背景音乐超过 20 MiB。')
    if current is None:
        raise ValueError('无法核验此版本的 sound.dll，不能自动扩充音频容量。')
    if required <= current:
        return None

    # The exact stock hash validates these file offsets and the original relocation.
    # Move the shared arena to a zero-filled section, leaving the 50 MiB SE limit intact.
    arena_rva = 0x3d99000
    patched = bytearray(image[:0x13400])                # exclude the stock PE certificate
    struct.pack_into('<H', patched, 0x126, 6)          # section count
    struct.pack_into('<I', patched, 0x144, POOL_SIZE)  # zero-filled data size
    struct.pack_into('<I', patched, 0x170, arena_rva + POOL_SIZE)
    struct.pack_into('<I', patched, 0x178, 0x19a99)    # checksum of this exact image
    struct.pack_into('<II', patched, 0x1b8, 0, 0)      # security directory
    struct.pack_into('<8s6I2HI', patched, 0x2e0, b'.bgmpool', POOL_SIZE, arena_rva,
                     0, 0, 0, 0, 0, 0, 0xc0000080)
    struct.pack_into('<I', patched, 0x58a, EXPANDED_LIMIT)
    struct.pack_into('<I', patched, 0x825, POOL_SIZE)
    struct.pack_into('<I', patched, 0x82a, 0x10000000 + arena_rva)
    result = bytes(patched)
    if capacity(result) != EXPANDED_LIMIT:
        raise RuntimeError('音频扩容后的 DLL 校验失败。')
    return result


def _compression_format(blob):
    fmt = audio.parse_bmp(blob)
    if not fmt or fmt['bits'] != 16 or fmt['pad_tail'] < 0:
        raise ValueError('音频格式无法读取，不能自动压缩。')
    fmt['rate_after'] = fmt['sample_rate']
    frames, channels = fmt['num_samples'], fmt['channels']
    expected = (frames * channels + 1) // 2
    if expected <= EXPANDED_LIMIT - audio.BMP_DATA_OFFSET and not any(fmt['adpcm'][expected:]):
        return fmt

    rate = fmt['sample_rate']
    max_frames = (EXPANDED_LIMIT - audio.BMP_DATA_OFFSET) * 2 // channels
    max_rate = max_frames * rate // frames
    fmt['rate_after'] = next((r for r in RESAMPLE_RATES if r < rate and r <= max_rate), None)
    if fmt['rate_after'] is None:
        raise ValueError('保留歌曲时长时，最低 8 kHz 采样率仍无法将音频压到 20 MiB。')
    if fmt['loop_start'] > frames or fmt['loop_end'] > frames:
        raise ValueError('音频循环点超出时长，不能自动压缩。')
    return fmt


def _compress(blob, fmt):
    before, after = fmt['sample_rate'], fmt['rate_after']
    frames, channels = fmt['num_samples'], fmt['channels']
    if before == after:
        result = blob[:audio.BMP_DATA_OFFSET + (frames * channels + 1) // 2]
    else:
        pcm = audio.decode_oki4s(fmt['adpcm'], channels, frames)
        target_frames = (frames * after + before - 1) // before
        pcm = audio.resample_pcm(pcm, before, after, channels, target_frames)
        result = audio.build_bmp(pcm, target_frames, channels, after,
                                 round(fmt['loop_start'] * after / before),
                                 round(fmt['loop_end'] * after / before))
        # The last eight header bytes aren't consumed by the encoder.
        result = result[:24] + blob[24:audio.BMP_DATA_OFFSET] + result[audio.BMP_DATA_OFFSET:]
    if len(result) > EXPANDED_LIMIT:
        raise RuntimeError('压缩后仍超过 20 MiB。')
    return result


def prepare_song(source, rel, output, on_compression):
    """Inspect large candidates and return required capacity, compression details, and a stage path."""
    if source.stat().st_size <= STOCK_LIMIT:
        return 0, [], None
    try:
        ifs = MiscIfs(path=source)
    except (ValueError, RuntimeError) as exc:
        raise ValueError('无法核对歌曲包 %s 的音频大小。%s' % (rel, exc)) from exc
    report = []
    required = 0
    for name in PLAYBACK_MEMBERS:
        member = ifs.get_member(name)
        if member is None:
            continue
        size = len(member.data)
        if size > EXPANDED_LIMIT:
            if on_compression:
                on_compression(rel, name, size)
            try:
                fmt = _compression_format(member.data)
                if output is not None:
                    member.data = _compress(member.data, fmt)
            except (ValueError, RuntimeError, OSError) as exc:
                raise ValueError('%s 的 %s 为 %.2f MiB，超过 20 MiB。%s'
                                 % (rel, name, size / MIB, exc)) from exc
            report.append({'rel': rel, 'member': name, 'before': size,
                           'after': len(member.data) if output is not None else None,
                           'rate_before': fmt['sample_rate'], 'rate_after': fmt['rate_after']})
        required = max(required, min(len(member.data), EXPANDED_LIMIT))
    if report and output is not None:
        output.parent.mkdir(parents=True, exist_ok=True)
        ifs.save(output)
        return required, report, output
    return required, report, None
