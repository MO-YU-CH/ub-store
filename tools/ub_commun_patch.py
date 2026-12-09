# -*- coding: utf-8 -*-
"""ub_commun_patch.py - jubeat 登录后自动解锁全部匹配表情补丁（纯标准库，32/64 位通用）

逆向依据（已在 20240325 / 20240603 / 20240918 / 20241127 四版官方 jubeat.dll 实测）：
  * 游戏启动时加载 data/communication_info/communication_info.xml，默认仅 id=1
    （こんにちは，按键 2/5/9/13）的 type=0，其余 29 个表情均为 type=1。
  * 玩家刷卡登录 / 续币登录读完 gametop 后，登录初始化函数遍历 id=1..511：
        lea  eax, [ecx + ecx*2]
        mov  ecx, dword ptr [ebp + disp32]
        add  eax, eax
        cmp  dword ptr [ecx + eax*8 + 8], 0    ; 检查 entry.type == 0
        jne  +0x0b                             ; 0F 85 0B 00 00 00  <== 补丁站点
        push edi
        mov  ecx, <commu_list_va>
        call <CommuList::Unlock>
  * 将 jne +0x0b（6 字节）改为 6 个 nop（90 90 90 90 90 90）后，玩家登录后会
    自动解锁 communication_info.xml 中全部有效表情，并在局末 gameend 时写回存档。
  * 该补丁模块零第三方依赖，兼容 Python 3.7（32 位 Win7 机台）与 Python 3.14（64 位）。
"""

import hashlib
import os
import shutil
import struct
import tempfile
import time
import xml.etree.ElementTree as ET


PATCH_KEY = "unlock_all_commu"
PATCH_NAME = "Unlock All Matching Emotes"
PATCH_CN = "登录后自动解锁全部匹配表情"

# 33 字节跨版本特征码：唯一命中真实游戏本体（对 571KB omnimix 挂载模块 0 命中）
PATTERN_ORIG = (
    "8d 04 49 8b 8d ?? ?? ?? ?? 03 c0 83 7c c1 08 00 "
    "0f 85 0b 00 00 00 "
    "57 b9 ?? ?? ?? ?? e8 ?? ?? ?? ??"
)
PATTERN_PATCHED = (
    "8d 04 49 8b 8d ?? ?? ?? ?? 03 c0 83 7c c1 08 00 "
    "90 90 90 90 90 90 "
    "57 b9 ?? ?? ?? ?? e8 ?? ?? ?? ??"
)
SITE_OFF = 16
SITE_LEN = 6
OLD_BYTES = bytes([0x0F, 0x85, 0x0B, 0x00, 0x00, 0x00])
NEW_BYTES = bytes([0x90, 0x90, 0x90, 0x90, 0x90, 0x90])

# 按优先级探测真实游戏本体 DLL（omnimix 实机用 jb_org.dll，本机/常规用 jubeat.dll）
ENGINE_CANDIDATES = ("jb_org.dll", "jubeat.dll", "modules/jubeat.dll")

_IMAGE_SCN_MEM_EXECUTE = 0x20000000


def fmt_hex(raw):
    """Python 3.7 兼容的空格分隔十六进制格式化。"""
    return " ".join("%02x" % b for b in raw)


def _u16(data, off):
    return struct.unpack_from("<H", data, off)[0]


def _u32(data, off):
    return struct.unpack_from("<I", data, off)[0]


def _i32(data, off):
    return struct.unpack_from("<i", data, off)[0]


def parse_pattern(pattern):
    """将 '8d 04 ??' 解析为 [0x8d, 0x04, None]。"""
    return [None if tok == "??" else int(tok, 16) for tok in pattern.split()]


def search_pattern(data, pattern):
    """返回模式在 data 中所有命中起始偏移。"""
    pb = parse_pattern(pattern)
    n = len(pb)
    if n == 0 or pb[0] is None:
        raise ValueError("模式首字节不能为通配")
    first = bytes([pb[0]])
    hits = []
    i = data.find(first)
    while i >= 0 and i + n <= len(data):
        ok = True
        for k in range(1, n):
            if pb[k] is not None and data[i + k] != pb[k]:
                ok = False
                break
        if ok:
            hits.append(i)
        i = data.find(first, i + 1)
    return hits


def parse_pe32(data):
    """解析并校验 PE32 结构，返回 (pe_info_or_None, problems_list)。"""
    n = len(data)
    if n < 0x40:
        return None, ["文件过小（%d B < 0x40），不是有效 PE 文件" % n]
    if data[0:2] != b"MZ":
        return None, ["缺少 MZ 头，不是有效 PE 文件"]
    e_lfanew = _u32(data, 0x3C)
    if e_lfanew < 0x40 or e_lfanew + 0x18 > n:
        return None, ["e_lfanew=0x%X 越界（文件 %d B）" % (e_lfanew, n)]
    if data[e_lfanew:e_lfanew + 4] != b"PE\x00\x00":
        return None, ["e_lfanew=0x%X 处无 PE\\0\\0 签名" % e_lfanew]

    machine = _u16(data, e_lfanew + 0x04)
    num_sections = _u16(data, e_lfanew + 0x06)
    size_opt = _u16(data, e_lfanew + 0x14)
    if machine != 0x14C:
        return None, ["非 32 位 x86 PE（Machine=0x%X）" % machine]
    if num_sections == 0:
        return None, ["NumberOfSections=0，无节区"]
    if e_lfanew + 0x18 + size_opt + num_sections * 40 > n:
        return None, ["节表越界，文件可能已截断/损坏"]
    magic = _u16(data, e_lfanew + 0x18)
    if magic != 0x10B:
        return None, ["非 PE32 可选头（Magic=0x%X）" % magic]

    image_base = _u32(data, e_lfanew + 0x18 + 0x1C)
    sec_align = _u32(data, e_lfanew + 0x18 + 0x20)
    file_align = _u32(data, e_lfanew + 0x18 + 0x24)
    size_image = _u32(data, e_lfanew + 0x18 + 0x38)

    problems = []
    if file_align == 0 or (file_align & (file_align - 1)) != 0:
        problems.append("FileAlignment=0x%X 非 2 的幂" % file_align)
    if sec_align == 0 or (sec_align & (sec_align - 1)) != 0:
        problems.append("SectionAlignment=0x%X 非 2 的幂" % sec_align)
    if 0 < sec_align < 0x1000 and file_align != sec_align:
        problems.append("SectionAlignment<0x1000 时 FileAlignment 必须相等")

    sec_tab = e_lfanew + 0x18 + size_opt
    sections = []
    end_va = 0
    for i in range(num_sections):
        base = sec_tab + i * 40
        name = data[base:base + 8].rstrip(b"\x00").decode("latin-1", "replace") or ("#%d" % i)
        vsize = _u32(data, base + 0x08)
        vaddr = _u32(data, base + 0x0C)
        raw_size = _u32(data, base + 0x10)
        raw_ptr = _u32(data, base + 0x14)
        chars = _u32(data, base + 0x24)
        sections.append({
            "name": name,
            "vaddr": vaddr,
            "vsize": vsize,
            "raw_ptr": raw_ptr,
            "raw_size": raw_size,
            "chars": chars,
        })
        if raw_size > 0 and raw_ptr + raw_size > n:
            problems.append("节 %s 的 raw 区间越界（文件 %d B）" % (name, n))
        if sec_align > 0 and (vaddr or vsize):
            e = (vaddr + vsize + sec_align - 1) // sec_align * sec_align
            if e > end_va:
                end_va = e

    if sec_align > 0 and size_image > 0 and end_va > size_image:
        problems.append("节虚拟末尾 0x%X > SizeOfImage 0x%X" % (end_va, size_image))

    info = {
        "image_base": image_base,
        "size_image": size_image,
        "sections": sections,
    }
    return info, problems


def _off_to_va(pe_info, off):
    for sec in pe_info["sections"]:
        if sec["raw_size"] > 0 and sec["raw_ptr"] <= off < sec["raw_ptr"] + sec["raw_size"]:
            return pe_info["image_base"] + sec["vaddr"] + (off - sec["raw_ptr"]), sec
    return None, None


def _va_in_exec_section(pe_info, va):
    rva = va - pe_info["image_base"]
    if rva < 0:
        return False
    for sec in pe_info["sections"]:
        span = max(sec["vsize"], sec["raw_size"])
        if sec["vaddr"] <= rva < sec["vaddr"] + span:
            return bool(sec["chars"] & _IMAGE_SCN_MEM_EXECUTE)
    return False


def _verify_semantics(data, pe_info, match_start, state):
    """纯 Python 语义核验（无需 capstone）：
      1) 命中区间完整落在可执行代码节内
      2) 站点紧跟在 `cmp dword ptr [ecx + eax*8 + 8], 0` 之后
      3) 原始态为 `jne +0x0b`，跳过恰好 11 字节（push edi + mov ecx,imm32 + call rel32）
      4) 补丁态为 6 字节 `nop`
      5) `mov ecx, imm32` 指向映像虚拟地址空间内，`call rel32` 目标落在可执行节内
    """
    site = match_start + SITE_OFF
    site_va, sec = _off_to_va(pe_info, site)
    if site_va is None or sec is None:
        return False, "补丁偏移不在任何 PE 节区内"
    if not (sec["chars"] & _IMAGE_SCN_MEM_EXECUTE):
        return False, "补丁偏移不在可执行代码节内（节=%s）" % sec["name"]
    if site + SITE_LEN > sec["raw_ptr"] + sec["raw_size"]:
        return False, "补丁站点跨越节区边界"

    # 前驱必须是 cmp dword ptr [ecx + eax*8 + 8], 0
    if data[match_start + 11:match_start + 16] != b"\x83\x7c\xc1\x08\x00":
        return False, "前驱比较指令不匹配"

    site_bytes = data[site:site + SITE_LEN]
    if state == "PATCHABLE":
        if site_bytes != OLD_BYTES:
            return False, "原始站点字节不符"
        rel = _i32(data, site + 2)
        if rel != 0x0B:
            return False, "条件跳转偏移 0x%X != 0x0B" % rel
    elif state == "PATCHED":
        if site_bytes != NEW_BYTES:
            return False, "补丁后站点字节不符"
    else:
        return False, "未知状态"

    # 紧随站点后 11 字节必须是 push edi (1B) + mov ecx, imm32 (5B) + call rel32 (5B)
    after = site + SITE_LEN
    if data[after] != 0x57 or data[after + 1] != 0xB9 or data[after + 6] != 0xE8:
        return False, "后继解锁调用指令序列不匹配"

    commu_va = _u32(data, after + 2)
    img_lo = pe_info["image_base"]
    img_hi = img_lo + pe_info["size_image"]
    if not (img_lo <= commu_va < img_hi):
        return False, "commu_list 地址 0x%08X 超出映像范围" % commu_va

    call_va = site_va + SITE_LEN + 6
    call_rel = _i32(data, after + 7)
    call_target = (call_va + 5 + call_rel) & 0xFFFFFFFF
    if not _va_in_exec_section(pe_info, call_target):
        return False, "解锁函数调用目标 0x%08X 不在可执行节内" % call_target

    return True, {
        "site_va": site_va,
        "commu_list_va": commu_va,
        "unlock_fn_va": call_target,
        "section": sec["name"],
    }


def inspect_bytes(data):
    """只读检测内存中的 DLL 字节，返回完整诊断字典。"""
    pe_info, pe_problems = parse_pe32(data)
    res = {
        "key": PATCH_KEY,
        "name": PATCH_NAME,
        "cn": PATCH_CN,
        "state": "INVALID_PE" if pe_problems else "NOT_FOUND",
        "offset": None,
        "match_start": None,
        "site_va": None,
        "commu_list_va": None,
        "unlock_fn_va": None,
        "section": None,
        "orig_hits": [],
        "patched_hits": [],
        "pe_problems": pe_problems,
        "detail": "",
        "size": len(data),
        "md5": hashlib.md5(data).hexdigest(),
    }
    if pe_problems:
        res["detail"] = "；".join(pe_problems)
        return res

    ho = search_pattern(data, PATTERN_ORIG)
    hn = search_pattern(data, PATTERN_PATCHED)
    res["orig_hits"] = ho
    res["patched_hits"] = hn

    if len(ho) == 1 and len(hn) == 0:
        state = "PATCHABLE"
        mstart = ho[0]
    elif len(ho) == 0 and len(hn) == 1:
        state = "PATCHED"
        mstart = hn[0]
    elif len(ho) == 0 and len(hn) == 0:
        res["state"] = "NOT_FOUND"
        res["detail"] = "未找到登录表情解锁站点（可能是 omnimix 挂载模块或非支持版本）"
        return res
    else:
        res["state"] = "AMBIGUOUS"
        res["detail"] = "站点命中不唯一（原始 %d 处 / 已补丁 %d 处）" % (len(ho), len(hn))
        return res

    ok, sem = _verify_semantics(data, pe_info, mstart, state)
    res["match_start"] = mstart
    res["offset"] = mstart + SITE_OFF
    if not ok:
        res["state"] = "SEMANTIC_FAIL"
        res["detail"] = "语义校验未通过：%s" % sem
        return res

    res["state"] = state
    res["site_va"] = sem["site_va"]
    res["commu_list_va"] = sem["commu_list_va"]
    res["unlock_fn_va"] = sem["unlock_fn_va"]
    res["section"] = sem["section"]
    res["detail"] = (
        "已打补丁（登录后自动解锁全部匹配表情）" if state == "PATCHED"
        else "可打补丁（当前仅默认解锁 type=0 表情）"
    )
    return res


def inspect_file(dll_path):
    """只读检测磁盘上的单个 DLL 文件。"""
    if not dll_path or not os.path.isfile(dll_path):
        return {
            "key": PATCH_KEY,
            "name": PATCH_NAME,
            "cn": PATCH_CN,
            "path": dll_path,
            "state": "MISSING",
            "detail": "文件不存在：%s" % dll_path,
        }
    with open(dll_path, "rb") as f:
        data = f.read()
    info = inspect_bytes(data)
    info["path"] = os.path.abspath(dll_path)
    return info


def patch_bytes(data):
    """对内存字节打补丁。若已是补丁版返回 None；校验不通过抛出 ValueError。"""
    info = inspect_bytes(data)
    if info["state"] == "PATCHED":
        return None
    if info["state"] != "PATCHABLE":
        raise ValueError("无法打补丁（%s）：%s" % (info["state"], info["detail"]))

    off = info["offset"]
    out = bytearray(data)
    out[off:off + SITE_LEN] = NEW_BYTES

    # 零旁改核对
    diffs = [i for i in range(len(data)) if data[i] != out[i]]
    expect = list(range(off, off + SITE_LEN))
    if diffs != expect:
        raise RuntimeError("补丁字节核对异常（变动 %d 处，期望 %d 处）" % (len(diffs), len(expect)))

    result = bytes(out)
    recheck = inspect_bytes(result)
    if recheck["state"] != "PATCHED":
        raise RuntimeError("补丁后自检失败：%s" % recheck["state"])
    return result


def revert_bytes(data):
    """还原已打补丁的内存字节。若本来就是原始态返回 None；校验不通过抛出 ValueError。"""
    info = inspect_bytes(data)
    if info["state"] == "PATCHABLE":
        return None
    if info["state"] != "PATCHED":
        raise ValueError("无法还原补丁（%s）：%s" % (info["state"], info["detail"]))

    off = info["offset"]
    out = bytearray(data)
    out[off:off + SITE_LEN] = OLD_BYTES

    diffs = [i for i in range(len(data)) if data[i] != out[i]]
    expect = list(range(off, off + SITE_LEN))
    if diffs != expect:
        raise RuntimeError("还原字节核对异常（变动 %d 处，期望 %d 处）" % (len(diffs), len(expect)))

    result = bytes(out)
    recheck = inspect_bytes(result)
    if recheck["state"] != "PATCHABLE":
        raise RuntimeError("还原后自检失败：%s" % recheck["state"])
    return result


def _atomic_write_bytes(target_path, payload):
    """同目录临时文件 + os.replace 原子落盘，避免半写损坏游戏 DLL。"""
    target_dir = os.path.dirname(os.path.abspath(target_path))
    fd, tmp_path = tempfile.mkstemp(prefix=".ub_patch_", suffix=".tmp", dir=target_dir)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(payload)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp_path, target_path)
    except Exception:
        try:
            if os.path.exists(tmp_path):
                os.remove(tmp_path)
        except OSError:
            pass
        raise


def _backup_file(dll_path, backup_root=None):
    stamp = time.strftime("%Y%m%d_%H%M%S")
    base_dir = os.path.dirname(os.path.abspath(dll_path))
    root = backup_root or os.path.join(base_dir, "jb_backup")
    os.makedirs(root, exist_ok=True)
    name = os.path.basename(dll_path)
    bak = os.path.join(root, "%s.bak_%s" % (name, stamp))
    idx = 1
    while os.path.exists(bak):
        bak = os.path.join(root, "%s.bak_%s_%d" % (name, stamp, idx))
        idx += 1
    shutil.copy2(dll_path, bak)
    return bak


def apply_patch(dll_path, backup_root=None):
    """给指定游戏本体 DLL 打上「登录后解锁全部匹配表情」补丁（写入前自动备份）。"""
    if not dll_path or not os.path.isfile(dll_path):
        raise FileNotFoundError("找不到游戏 DLL：%s" % dll_path)
    with open(dll_path, "rb") as f:
        orig = f.read()
    before = inspect_bytes(orig)
    if before["state"] == "PATCHED":
        return {
            "path": os.path.abspath(dll_path),
            "changed": False,
            "already": True,
            "backup": None,
            "before": before,
            "after": before,
        }
    patched = patch_bytes(orig)
    backup = _backup_file(dll_path, backup_root=backup_root)
    _atomic_write_bytes(dll_path, patched)
    after = inspect_file(dll_path)
    if after["state"] != "PATCHED":
        raise RuntimeError("写入后复检未通过：%s" % after["state"])
    return {
        "path": os.path.abspath(dll_path),
        "changed": True,
        "already": False,
        "backup": backup,
        "before": before,
        "after": after,
    }


def revert_patch(dll_path, backup_root=None):
    """还原指定游戏本体 DLL 上的「登录后解锁全部匹配表情」补丁（写入前自动备份）。"""
    if not dll_path or not os.path.isfile(dll_path):
        raise FileNotFoundError("找不到游戏 DLL：%s" % dll_path)
    with open(dll_path, "rb") as f:
        orig = f.read()
    before = inspect_bytes(orig)
    if before["state"] == "PATCHABLE":
        return {
            "path": os.path.abspath(dll_path),
            "changed": False,
            "already": True,
            "backup": None,
            "before": before,
            "after": before,
        }
    reverted = revert_bytes(orig)
    backup = _backup_file(dll_path, backup_root=backup_root)
    _atomic_write_bytes(dll_path, reverted)
    after = inspect_file(dll_path)
    if after["state"] != "PATCHABLE":
        raise RuntimeError("还原后复检未通过：%s" % after["state"])
    return {
        "path": os.path.abspath(dll_path),
        "changed": True,
        "already": False,
        "backup": backup,
        "before": before,
        "after": after,
    }


def find_engine_dll(game_dir):
    """在游戏目录内自动识别真实本体 DLL（跳过 571KB omnimix 挂载模块）。

    返回 dict:
      {
        "found": bool,
        "path": str | None,
        "rel": str | None,
        "info": inspect_file() 结果 | None,
        "checked": [{"rel", "path", "state", "size", "detail"}, ...],
      }
    """
    checked = []
    if not game_dir or not os.path.isdir(game_dir):
        return {
            "found": False,
            "path": None,
            "rel": None,
            "info": None,
            "checked": checked,
        }
    for rel in ENGINE_CANDIDATES:
        full = os.path.join(game_dir, rel.replace("/", os.sep))
        if not os.path.isfile(full):
            continue
        info = inspect_file(full)
        checked.append({
            "rel": rel,
            "path": os.path.abspath(full),
            "state": info["state"],
            "size": info.get("size", 0),
            "detail": info.get("detail", ""),
        })
        if info["state"] in ("PATCHABLE", "PATCHED"):
            return {
                "found": True,
                "path": os.path.abspath(full),
                "rel": rel,
                "info": info,
                "checked": checked,
            }
    return {
        "found": False,
        "path": None,
        "rel": None,
        "info": None,
        "checked": checked,
    }


def read_commu_info(game_dir):
    """读取 data/communication_info/communication_info.xml，返回表情清单与统计。"""
    xml_path = os.path.join(
        game_dir, "data", "communication_info", "communication_info.xml"
    )
    if not os.path.isfile(xml_path):
        return {"exists": False, "path": xml_path, "entries": [],
                "total": 0, "default_count": 0, "locked_count": 0}
    with open(xml_path, "rb") as f:
        raw = f.read()
    text = raw.decode("cp932", errors="replace")
    root = ET.fromstring(text)
    entries = []
    for el in root.findall(".//commun"):
        cid = int(el.attrib.get("id", "0"))
        ctype = int(el.attrib.get("type", "1"))
        ver = int(el.attrib.get("version", "0"))
        name_el = el.find("name")
        press_el = el.find("press")
        name = name_el.text if (name_el is not None and name_el.text) else ""
        press = int(press_el.text) if (press_el is not None and press_el.text) else 0
        buttons = [i + 1 for i in range(16) if (press >> i) & 1]
        entries.append({
            "id": cid,
            "type": ctype,
            "version": ver,
            "name": name,
            "press": press,
            "buttons": buttons,
        })
    default_count = sum(1 for e in entries if e["type"] == 0)
    return {
        "exists": True,
        "path": xml_path,
        "entries": entries,
        "total": len(entries),
        "default_count": default_count,
        "locked_count": len(entries) - default_count,
    }
