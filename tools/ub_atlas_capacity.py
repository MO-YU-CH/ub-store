"""Plan texture-table expansion for the verified jubeat L44 engine layout."""
from pathlib import Path
import re
import struct


# Largest non-group usage observed in the song UI was about 3,040 indices.
# Reserve 3,200 for core UI, fonts and textures loaded while playing a song.
UI_RESERVE = 3200
STOCK_LIMIT = 8192
EXPANDED_LIMIT = 12288
GROUP_NAME = rb"L44[A-Z0-9]{0,2}_BNR_J_[A-Z0-9]+_[0-9]{3}"
GROUP_NAMES = re.compile(GROUP_NAME)
GROUP_FILE = re.compile(r"tex_" + GROUP_NAME.decode("ascii") + r"\.bin", re.I)
GROUP_SLOT = 20
PLACEHOLDER = "L44FO_BNR_J_99_999"
OMNI_GROUPS = ("L44FO_BNR_J_OM_001", "L44FO_BNR_J_OM_002")


def boot_groups(engine, omni_hook):
    """Read the contiguous DLL name table and the two optional omnimix groups."""
    longest = []
    run = []
    for match in GROUP_NAMES.finditer(engine):
        if run and match.start() - run[-1].start() != GROUP_SLOT:
            run = []
        run.append(match)
        if len(run) > len(longest):
            longest = run[:]
    if len(longest) < 8:
        return None
    names = {slot.group().decode("ascii") for slot in longest}
    names.discard(PLACEHOLDER)
    names.update(name for name in OMNI_GROUPS if name.encode("ascii") in omni_hook)
    return names


def texture_count(path):
    """Read only the PXET and PMAN headers, including the physical table bounds."""
    with path.open("rb") as stream:
        header = stream.read(64)
        if len(header) <= 16:
            return 0                       # deletion marker
        if len(header) != 64 or header[:4] != b"PXET":
            raise ValueError("无效的分组图集：%s" % path)
        count, pman, table = (struct.unpack_from("<I", header, offset)[0]
                              for offset in (20, 52, 60))
        if not (64 <= pman <= table - 28 and table + count * 12 <= path.stat().st_size):
            raise ValueError("分组图集索引不完整：%s" % path)
        stream.seek(pman)
        index = stream.read(28)
        if index[:4] != b"PMAN" or struct.unpack_from("<I", index, 16)[0] != count:
            raise ValueError("分组图集的 PXET 与 PMAN 条目数不一致：%s" % path)
        return count


def _section_offset(data, name, rva, length):
    """Return a file-backed offset only inside the expected PE32 section."""
    if data[:2] != b"MZ":
        return None
    try:
        pe, = struct.unpack_from("<I", data, 0x3c)
        signature, machine, count = struct.unpack_from("<4sHH", data, pe)
        optional_size, magic = (struct.unpack_from("<H", data, pe + off)[0]
                                for off in (20, 24))
        image_base, = struct.unpack_from("<I", data, pe + 52)
        if (signature, machine, magic, image_base) != (b"PE\0\0", 0x14c, 0x10b, 0x10000000):
            return None
        section = pe + 24 + optional_size
        for i in range(count):
            start = section + 40 * i
            section_name, _, va, raw_size, raw = struct.unpack_from("<8s4I", data, start)
            if section_name.rstrip(b"\0") == name and va <= rva <= va + raw_size - length:
                off = raw + rva - va
                return off if off + length <= len(data) else None
    except struct.error:
        return None
    return None


def _capacity_field(data):
    # The same config field supplies both descriptor allocation and bounds checks.
    vector_rva = 0x2b74b0
    init = bytes.fromhex("0f2805b0742b10c7053cf39e100000803f")
    allocation = bytes.fromhex("a148f89e10891540112f10891550112f1081c200002000")
    sites = ((b".text", 0x149292, init), (b".text", 0x149510, allocation))
    for section, rva, code in sites:
        off = _section_offset(data, section, rva, len(code))
        if off is None or data[off:off + len(code)] != code:
            return None
    vector = _section_offset(data, b".rdata", vector_rva, 16)
    if vector is None:
        return None
    before, first, upper, flags = struct.unpack_from("<4I", data, vector)
    if (before, first, flags) != (240, 256, 16) or upper not in (STOCK_LIMIT, EXPANDED_LIMIT):
        return None
    return vector + 8, upper


def capacity(data):
    field = _capacity_field(data)
    return field[1] if field else None


def expand(data, required):
    """Return the expanded image, or None when it already has enough slots."""
    field = _capacity_field(data)
    if field is None:
        raise ValueError("无法核验游戏 DLL 的纹理表结构，不能自动扩容。")
    offset, current = field
    if required <= current:
        return None
    if required > EXPANDED_LIMIT:
        raise ValueError("预计需要 %d 个纹理索引，超过已实机验证的 %d 上限。"
                         % (required, EXPANDED_LIMIT))
    return data[:offset] + struct.pack("<I", EXPANDED_LIMIT) + data[offset + 4:]
