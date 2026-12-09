# -*- coding: utf-8 -*-
"""ub_commun_patch.py - jubeat 匹配表情补丁集（纯标准库，32/64 位通用）

包含两项跨版本特征码定位补丁（已在 20240325 / 20240603 / 20240918 / 20241127 四版官方
jubeat.dll 实测，且对 571KB omnimix 挂载模块均为 0 命中）：

1. unlock_all_commu（登录后自动解锁全部匹配表情）
   * 登录初始化函数遍历 id=1..511 检查 entry.type==0，默认仅放行 id=1（こんにちは）。
   * 将 `jne +0x0b`（0F 85 0B 00 00 00）改为 6 个 `nop`（90*6），登录后自动解锁
     communication_info.xml 中全部有效表情，并在局末 gameend 时写回存档。

2. matching_emote_anytime（匹配全程可发送表情）
   * 原版 ONLINE_MATCHIHG 主循环仅在 `vsplay2_status == 5 (且人数 < 4)` 或 `== 6` 时
     才读取按键并发送/播放表情；搜房、重连、局域网等待或 4 人满员瞬间（status=2/3/4
     或 5/4人）会直接清空按键缓冲导致匹配中段发不出表情。
   * 将 `0x100D7DEB` 处的 `jne +0x64`（75 64）改为 `jmp +0x69`（EB 69），无条件进入
     表情收发入口（不触碰任何重定位地址，退场态 0x23867100/0x23868100 仍自动停播，
     且 vsnet_sync_data 未建联时自带安全返回 -1，联机有人时照常同步）。

本模块零第三方依赖，兼容 Python 3.7（32 位 Win7 机台）与 Python 3.14（64 位）。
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

PATCH_ANYTIME_KEY = "matching_emote_anytime"
PATCH_ANYTIME_NAME = "Send Matching Emotes Anytime"
PATCH_ANYTIME_CN = "匹配全程可发送表情"

# 1) 登录后自动解锁全部匹配表情（33 字节跨版本特征码）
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

# 2) 匹配全程可发送表情（31 字节跨版本特征码，站点仅 2 字节且零重定位重叠）
ANYTIME_PATTERN_ORIG = (
    "a1 ?? ?? ?? ?? 83 f8 05 75 64 "
    "83 3d ?? ?? ?? ?? 04 7c 60 "
    "8b 44 24 0c 33 c9 89 88 c4 00 00 00"
)
ANYTIME_PATTERN_PATCHED = (
    "a1 ?? ?? ?? ?? 83 f8 05 eb 69 "
    "83 3d ?? ?? ?? ?? 04 7c 60 "
    "8b 44 24 0c 33 c9 89 88 c4 00 00 00"
)
ANYTIME_SITE_OFF = 8
ANYTIME_SITE_LEN = 2
ANYTIME_OLD_BYTES = bytes([0x75, 0x64])
ANYTIME_NEW_BYTES = bytes([0xEB, 0x69])

PATCH_SPECS = {
    PATCH_KEY: {
        "key": PATCH_KEY,
        "name": PATCH_NAME,
        "cn": PATCH_CN,
        "pattern_orig": PATTERN_ORIG,
        "pattern_patched": PATTERN_PATCHED,
        "site_off": SITE_OFF,
        "site_len": SITE_LEN,
        "old_bytes": OLD_BYTES,
        "new_bytes": NEW_BYTES,
        "patched_desc": "已打补丁（登录后自动解锁全部匹配表情）",
        "patchable_desc": "可打补丁（当前仅默认解锁 type=0 表情）",
        "not_found_desc": "未找到登录表情解锁站点（可能是 omnimix 挂载模块或非支持版本）",
    },
    PATCH_ANYTIME_KEY: {
        "key": PATCH_ANYTIME_KEY,
        "name": PATCH_ANYTIME_NAME,
        "cn": PATCH_ANYTIME_CN,
        "pattern_orig": ANYTIME_PATTERN_ORIG,
        "pattern_patched": ANYTIME_PATTERN_PATCHED,
        "site_off": ANYTIME_SITE_OFF,
        "site_len": ANYTIME_SITE_LEN,
        "old_bytes": ANYTIME_OLD_BYTES,
        "new_bytes": ANYTIME_NEW_BYTES,
        "patched_desc": "已打补丁（匹配界面全程可随时发送表情）",
        "patchable_desc": "可打补丁（当前受联机状态限制，搜房/重连中段无法发表情）",
        "not_found_desc": "未找到匹配表情状态门禁站点（可能是 omnimix 挂载模块或非支持版本）",
    },
}

PATCH_ORDER = (PATCH_KEY, PATCH_ANYTIME_KEY)

# 按优先级探测真实游戏本体 DLL（omnimix 实机用 jb_org.dll，本机/常规用 jubeat.dll）
ENGINE_CANDIDATES = ("jb_org.dll", "jubeat.dll", "modules/jubeat.dll")

_IMAGE_SCN_MEM_EXECUTE = 0x20000000


def _get_spec(patch_key):
    if patch_key not in PATCH_SPECS:
        raise ValueError("未知补丁键：%s" % patch_key)
    return PATCH_SPECS[patch_key]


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


def _verify_unlock_semantics(data, pe_info, match_start, state):
    """纯 Python 语义核验（unlock_all_commu，无需 capstone）。"""
    site = match_start + SITE_OFF
    site_va, sec = _off_to_va(pe_info, site)
    if site_va is None or sec is None:
        return False, "补丁偏移不在任何 PE 节区内"
    if not (sec["chars"] & _IMAGE_SCN_MEM_EXECUTE):
        return False, "补丁偏移不在可执行代码节内（节=%s）" % sec["name"]
    if site + SITE_LEN > sec["raw_ptr"] + sec["raw_size"]:
        return False, "补丁站点跨越节区边界"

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


def _verify_anytime_semantics(data, pe_info, match_start, state):
    """纯 Python 语义核验（matching_emote_anytime，无需 capstone）：
      1) 命中区间与两个跳转目标均完整落在可执行代码节内
      2) 前驱为 `mov eax,[status_va]; cmp eax,5`
      3) 原始态为 `jne +0x64`（跳至 `cmp eax,6; jne -0x60`）；补丁态为 `jmp +0x69`
      4) `site + 2 + 0x69` 处必须紧跟两条 `call rel32`（读按键发表情 + 收表情），
         且两个调用目标均落在可执行代码节内
      5) 两个状态变量地址（`status_va` 与 `valid_count_va`）均落在映像范围内
    """
    site = match_start + ANYTIME_SITE_OFF
    site_va, sec = _off_to_va(pe_info, site)
    if site_va is None or sec is None:
        return False, "补丁偏移不在任何 PE 节区内"
    if not (sec["chars"] & _IMAGE_SCN_MEM_EXECUTE):
        return False, "补丁偏移不在可执行代码节内（节=%s）" % sec["name"]
    t_cmp6 = site + 2 + 0x64
    t_call = site + 2 + 0x69
    sec_end = sec["raw_ptr"] + sec["raw_size"]
    if t_call + 10 > sec_end or t_call + 10 > len(data):
        return False, "跳转目标越出可执行节区边界"

    if data[match_start] != 0xA1 or data[match_start + 5:match_start + 8] != b"\x83\xf8\x05":
        return False, "前驱状态读取与 cmp eax,5 指令不匹配"

    site_bytes = data[site:site + ANYTIME_SITE_LEN]
    if state == "PATCHABLE":
        if site_bytes != ANYTIME_OLD_BYTES:
            return False, "原始站点字节不符"
    elif state == "PATCHED":
        if site_bytes != ANYTIME_NEW_BYTES:
            return False, "补丁后站点字节不符"
    else:
        return False, "未知状态"

    # 校验 cmp eax,6 ; jne -0x60 与两条连续 call
    if data[t_cmp6:t_cmp6 + 5] != b"\x83\xf8\x06\x75\xa0":
        return False, "目标 0x%X 处缺少 cmp eax,6 / jne 分支" % t_cmp6
    if data[t_call] != 0xE8 or data[t_call + 5] != 0xE8:
        return False, "目标 0x%X 处缺少连续两条表情处理 call 指令" % t_call

    img_lo = pe_info["image_base"]
    img_hi = img_lo + pe_info["size_image"]
    status_va = _u32(data, match_start + 1)
    count_va = _u32(data, match_start + 12)
    if not (img_lo <= status_va < img_hi):
        return False, "vsplay2 状态地址 0x%08X 超出映像范围" % status_va
    if not (img_lo <= count_va < img_hi):
        return False, "有效人数地址 0x%08X 超出映像范围" % count_va

    call1_va = site_va + 2 + 0x69
    call1_tgt = (call1_va + 5 + _i32(data, t_call + 1)) & 0xFFFFFFFF
    call2_va = call1_va + 5
    call2_tgt = (call2_va + 5 + _i32(data, t_call + 6)) & 0xFFFFFFFF
    if not _va_in_exec_section(pe_info, call1_tgt):
        return False, "发表情函数调用目标 0x%08X 不在可执行节内" % call1_tgt
    if not _va_in_exec_section(pe_info, call2_tgt):
        return False, "收表情函数调用目标 0x%08X 不在可执行节内" % call2_tgt

    return True, {
        "site_va": site_va,
        "status_va": status_va,
        "count_va": count_va,
        "send_fn_va": call1_tgt,
        "recv_fn_va": call2_tgt,
        "section": sec["name"],
    }


_SEMANTIC_VERIFIERS = {
    PATCH_KEY: _verify_unlock_semantics,
    PATCH_ANYTIME_KEY: _verify_anytime_semantics,
}


def inspect_bytes(data, patch_key=PATCH_KEY):
    """只读检测内存中的 DLL 字节，返回完整诊断字典。"""
    spec = _get_spec(patch_key)
    pe_info, pe_problems = parse_pe32(data)
    res = {
        "key": spec["key"],
        "name": spec["name"],
        "cn": spec["cn"],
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

    ho = search_pattern(data, spec["pattern_orig"])
    hn = search_pattern(data, spec["pattern_patched"])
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
        res["detail"] = spec["not_found_desc"]
        return res
    else:
        res["state"] = "AMBIGUOUS"
        res["detail"] = "站点命中不唯一（原始 %d 处 / 已补丁 %d 处）" % (len(ho), len(hn))
        return res

    ok, sem = _SEMANTIC_VERIFIERS[patch_key](data, pe_info, mstart, state)
    res["match_start"] = mstart
    res["offset"] = mstart + spec["site_off"]
    if not ok:
        res["state"] = "SEMANTIC_FAIL"
        res["detail"] = "语义校验未通过：%s" % sem
        return res

    res["state"] = state
    res.update(sem)
    res["detail"] = spec["patched_desc"] if state == "PATCHED" else spec["patchable_desc"]
    return res


def inspect_file(dll_path, patch_key=PATCH_KEY):
    """只读检测磁盘上的单个 DLL 文件。"""
    spec = _get_spec(patch_key)
    if not dll_path or not os.path.isfile(dll_path):
        return {
            "key": spec["key"],
            "name": spec["name"],
            "cn": spec["cn"],
            "path": dll_path,
            "state": "MISSING",
            "detail": "文件不存在：%s" % dll_path,
        }
    with open(dll_path, "rb") as f:
        data = f.read()
    info = inspect_bytes(data, patch_key=patch_key)
    info["path"] = os.path.abspath(dll_path)
    return info


def inspect_all(dll_path):
    """单次读盘返回本模块全部补丁项的诊断字典 {patch_key: info}。"""
    if not dll_path or not os.path.isfile(dll_path):
        return {k: inspect_file(dll_path, patch_key=k) for k in PATCH_ORDER}
    with open(dll_path, "rb") as f:
        data = f.read()
    ap = os.path.abspath(dll_path)
    out = {}
    for k in PATCH_ORDER:
        info = inspect_bytes(data, patch_key=k)
        info["path"] = ap
        out[k] = info
    return out


def patch_bytes(data, patch_key=PATCH_KEY):
    """对内存字节打指定补丁。若已是补丁版返回 None；校验不通过抛出 ValueError。"""
    spec = _get_spec(patch_key)
    info = inspect_bytes(data, patch_key=patch_key)
    if info["state"] == "PATCHED":
        return None
    if info["state"] != "PATCHABLE":
        raise ValueError("无法打补丁（%s）：%s" % (info["state"], info["detail"]))

    off = info["offset"]
    slen = spec["site_len"]
    out = bytearray(data)
    out[off:off + slen] = spec["new_bytes"]

    # 零旁改核对
    diffs = [i for i in range(len(data)) if data[i] != out[i]]
    expect = list(range(off, off + slen))
    if diffs != expect:
        raise RuntimeError("补丁字节核对异常（变动 %d 处，期望 %d 处）" % (len(diffs), len(expect)))

    result = bytes(out)
    recheck = inspect_bytes(result, patch_key=patch_key)
    if recheck["state"] != "PATCHED":
        raise RuntimeError("补丁后自检失败：%s" % recheck["state"])
    return result


def revert_bytes(data, patch_key=PATCH_KEY):
    """还原已打补丁的内存字节。若本来就是原始态返回 None；校验不通过抛出 ValueError。"""
    spec = _get_spec(patch_key)
    info = inspect_bytes(data, patch_key=patch_key)
    if info["state"] == "PATCHABLE":
        return None
    if info["state"] != "PATCHED":
        raise ValueError("无法还原补丁（%s）：%s" % (info["state"], info["detail"]))

    off = info["offset"]
    slen = spec["site_len"]
    out = bytearray(data)
    out[off:off + slen] = spec["old_bytes"]

    diffs = [i for i in range(len(data)) if data[i] != out[i]]
    expect = list(range(off, off + slen))
    if diffs != expect:
        raise RuntimeError("还原字节核对异常（变动 %d 处，期望 %d 处）" % (len(diffs), len(expect)))

    result = bytes(out)
    recheck = inspect_bytes(result, patch_key=patch_key)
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


def apply_patch(dll_path, backup_root=None, patch_key=PATCH_KEY):
    """给指定游戏本体 DLL 打上指定补丁（写入前自动备份）。"""
    _get_spec(patch_key)
    if not dll_path or not os.path.isfile(dll_path):
        raise FileNotFoundError("找不到游戏 DLL：%s" % dll_path)
    with open(dll_path, "rb") as f:
        orig = f.read()
    before = inspect_bytes(orig, patch_key=patch_key)
    if before["state"] == "PATCHED":
        return {
            "key": patch_key,
            "path": os.path.abspath(dll_path),
            "changed": False,
            "already": True,
            "backup": None,
            "before": before,
            "after": before,
        }
    patched = patch_bytes(orig, patch_key=patch_key)
    backup = _backup_file(dll_path, backup_root=backup_root)
    _atomic_write_bytes(dll_path, patched)
    after = inspect_file(dll_path, patch_key=patch_key)
    if after["state"] != "PATCHED":
        raise RuntimeError("写入后复检未通过：%s" % after["state"])
    return {
        "key": patch_key,
        "path": os.path.abspath(dll_path),
        "changed": True,
        "already": False,
        "backup": backup,
        "before": before,
        "after": after,
    }


def revert_patch(dll_path, backup_root=None, patch_key=PATCH_KEY):
    """还原指定游戏本体 DLL 上的指定补丁（写入前自动备份）。"""
    _get_spec(patch_key)
    if not dll_path or not os.path.isfile(dll_path):
        raise FileNotFoundError("找不到游戏 DLL：%s" % dll_path)
    with open(dll_path, "rb") as f:
        orig = f.read()
    before = inspect_bytes(orig, patch_key=patch_key)
    if before["state"] == "PATCHABLE":
        return {
            "key": patch_key,
            "path": os.path.abspath(dll_path),
            "changed": False,
            "already": True,
            "backup": None,
            "before": before,
            "after": before,
        }
    reverted = revert_bytes(orig, patch_key=patch_key)
    backup = _backup_file(dll_path, backup_root=backup_root)
    _atomic_write_bytes(dll_path, reverted)
    after = inspect_file(dll_path, patch_key=patch_key)
    if after["state"] != "PATCHABLE":
        raise RuntimeError("还原后复检未通过：%s" % after["state"])
    return {
        "key": patch_key,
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
        "info": inspect_file(..., unlock_all_commu) 结果 | None,
        "patches": {patch_key: info, ...} | None,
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
            "patches": None,
            "checked": checked,
        }
    for rel in ENGINE_CANDIDATES:
        full = os.path.join(game_dir, rel.replace("/", os.sep))
        if not os.path.isfile(full):
            continue
        patches = inspect_all(full)
        info = patches[PATCH_KEY]
        any_valid = any(p["state"] in ("PATCHABLE", "PATCHED") for p in patches.values())
        checked.append({
            "rel": rel,
            "path": os.path.abspath(full),
            "state": info["state"],
            "size": info.get("size", 0),
            "detail": info.get("detail", ""),
        })
        if any_valid:
            return {
                "found": True,
                "path": os.path.abspath(full),
                "rel": rel,
                "info": info,
                "patches": patches,
                "checked": checked,
            }
    return {
        "found": False,
        "path": None,
        "rel": None,
        "info": None,
        "patches": None,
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
