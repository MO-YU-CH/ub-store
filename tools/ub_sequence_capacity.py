"""Expand the verified L44 text-chart read buffer."""

import hashlib
import struct


STOCK_LIMIT = 0xffff
EXPANDED_LIMIT = 0x1ffff
SEQUENCE_PATHS = ('sequence.dll', 'modules/sequence.dll')
_STOCK_HASH = 'eecff84025ef525c1590918c5431d44bdcb83f76abab38fbd249ac0bcc9c0fea'
_EXPANDED_HASH = 'e9e1a3583b5f409ff2154ed1ef5348146056bb39ee11e8014167efc296ea52ac'


def capacity(image):
    return {_STOCK_HASH: STOCK_LIMIT, _EXPANDED_HASH: EXPANDED_LIMIT}.get(
        hashlib.sha256(image).hexdigest())


def expand(image, required):
    if required > EXPANDED_LIMIT:
        raise ValueError('谱面文件超过 %d 字节。' % EXPANDED_LIMIT)
    current = capacity(image)
    if current is None:
        raise ValueError('无法核验此版本的 sequence.dll，不能自动扩充谱面读入缓冲区。')
    if required <= current:
        return None

    # The loader writes a terminator after the last byte. Preserve one extra byte,
    # and move all four relocated references without changing the event structures.
    section_rva = 0x7dd000
    buffer_size = EXPANDED_LIMIT + 1
    patched = bytearray(image[:0x19c00])
    struct.pack_into('<H', patched, 0x11e, 6)
    struct.pack_into('<I', patched, 0x13c, buffer_size)
    struct.pack_into('<I', patched, 0x168, section_rva + buffer_size)
    struct.pack_into('<I', patched, 0x170, 0x208fc)
    struct.pack_into('<II', patched, 0x1b0, 0, 0)
    struct.pack_into('<8s6I2HI', patched, 0x2d8, b'.seqbuf', buffer_size, section_rva,
                     0, 0, 0, 0, 0, 0, 0xc0000080)
    struct.pack_into('<I', patched, 0x1c6c, EXPANDED_LIMIT)
    for offset in (0x1c71, 0x1d74, 0x1d8d, 0x1db9):
        struct.pack_into('<I', patched, offset, 0x10000000 + section_rva)
    result = bytes(patched)
    if capacity(result) != EXPANDED_LIMIT:
        raise RuntimeError('谱面扩容后的 DLL 校验失败。')
    return result
