# -*- coding: utf-8 -*-
"""ub_commun_patch / ub_patcher / ub_updater 匹配表情全解锁补丁的单元测试。

兼容 Python 3.7（32 位 Win7 机台）与 Python 3.14（64 位）。
"""
import os
import shutil
import struct
import sys
import tempfile
import unittest

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_TOOLS = os.path.join(_ROOT, "tools")
if _TOOLS not in sys.path:
    sys.path.insert(0, _TOOLS)

import ub_commun_patch as CP  # noqa: E402
import ub_patcher as UP       # noqa: E402
import ub_updater as UU       # noqa: E402


def _make_commu_snippet(patched=False, commu_va=0x112755B0, call_rel=0x00000100):
    """构造一段完整的登录解锁循环指令片段（33 字节）。"""
    mid = CP.NEW_BYTES if patched else CP.OLD_BYTES
    return (
        b"\x8d\x04\x49"              # lea eax, [ecx + ecx*2]
        b"\x8b\x8d\xf0\xd4\xff\xff"  # mov ecx, dword ptr [ebp - 0x2b10]
        b"\x03\xc0"                  # add eax, eax
        b"\x83\x7c\xc1\x08\x00"      # cmp dword ptr [ecx + eax*8 + 8], 0
        + mid                        # jne +0x0b / 6x nop
        + b"\x57"                    # push edi
        + b"\xb9" + struct.pack("<I", commu_va)  # mov ecx, commu_va
        + b"\xe8" + struct.pack("<i", call_rel)  # call rel32
    )


def _build_pe32(text_payload, rdata_payload=b"", image_base=0x10000000, size_image=0x02000000):
    """构造最小合法 32 位 PE（.text 可执行节 + .rdata 只读数据节）。"""
    pe_off = 0x80
    sec_align = 0x1000
    file_align = 0x200
    text_raw_ptr = 0x400
    text_raw_size = max(0x200, ((len(text_payload) + file_align - 1) // file_align) * file_align)
    rdata_raw_ptr = text_raw_ptr + text_raw_size
    rdata_raw_size = max(0x200, ((len(rdata_payload) + file_align - 1) // file_align) * file_align)
    text_va = 0x1000
    rdata_va = text_va + ((text_raw_size + sec_align - 1) // sec_align) * sec_align

    buf = bytearray(rdata_raw_ptr + rdata_raw_size)
    buf[0:2] = b"MZ"
    struct.pack_into("<I", buf, 0x3C, pe_off)
    buf[pe_off:pe_off + 4] = b"PE\x00\x00"
    struct.pack_into("<H", buf, pe_off + 0x04, 0x14C)   # Machine: x86
    struct.pack_into("<H", buf, pe_off + 0x06, 2)       # NumberOfSections
    struct.pack_into("<H", buf, pe_off + 0x14, 0xE0)    # SizeOfOptionalHeader
    opt = pe_off + 0x18
    struct.pack_into("<H", buf, opt + 0x00, 0x10B)      # PE32 magic
    struct.pack_into("<I", buf, opt + 0x1C, image_base)
    struct.pack_into("<I", buf, opt + 0x20, sec_align)
    struct.pack_into("<I", buf, opt + 0x24, file_align)
    struct.pack_into("<I", buf, opt + 0x38, size_image)

    sec_tab = opt + 0xE0
    # Section 0: .text (executable)
    struct.pack_into(
        "<8s6I2HI", buf, sec_tab,
        b".text\x00\x00\x00", text_raw_size, text_va, text_raw_size, text_raw_ptr,
        0, 0, 0, 0, 0x60000020,
    )
    # Section 1: .rdata (non-executable)
    struct.pack_into(
        "<8s6I2HI", buf, sec_tab + 40,
        b".rdata\x00\x00", rdata_raw_size, rdata_va, rdata_raw_size, rdata_raw_ptr,
        0, 0, 0, 0, 0x40000040,
    )
    buf[text_raw_ptr:text_raw_ptr + len(text_payload)] = text_payload
    buf[rdata_raw_ptr:rdata_raw_ptr + len(rdata_payload)] = rdata_payload
    return bytes(buf), text_raw_ptr


def _make_anytime_snippet(patched=False, status_va=0x1127FC68, count_va=0x1127FC7C,
                          call1_rel=0x40, call2_rel=0x60):
    """构造完整的匹配状态门禁代码片段（含 +0x64 处 cmp eax,6 和 +0x69 处两条 call）。"""
    mid = CP.ANYTIME_NEW_BYTES if patched else CP.ANYTIME_OLD_BYTES
    head = (
        b"\xa1" + struct.pack("<I", status_va)        # +0: mov eax, [status_va]
        + b"\x83\xf8\x05"                             # +5: cmp eax, 5
        + mid                                         # +8: jne +0x64 / jmp +0x69
        + b"\x83\x3d" + struct.pack("<I", count_va) + b"\x04"  # +10: cmp [count_va], 4
        + b"\x7c\x60"                                 # +17: jl +0x60 (-> +115 = 0x73)
        + b"\x8b\x44\x24\x0c"                         # +19: mov eax, [esp+0xc]
        + b"\x33\xc9"                                 # +23: xor ecx, ecx
        + b"\x89\x88\xc4\x00\x00\x00"                 # +25: mov [eax+0xc4], ecx
    )
    # head len = 31; pad to offset 10 + 0x64 = 110 (0x6e)
    pad = b"\x90" * (10 + 0x64 - len(head))
    tail = (
        b"\x83\xf8\x06"                               # +0x6e: cmp eax, 6
        b"\x75\xa0"                                   # +0x71: jne -0x60
        + b"\xe8" + struct.pack("<i", call1_rel)      # +0x73: call ReadAndSendEmote
        + b"\xe8" + struct.pack("<i", call2_rel)      # +0x78: call RecvOtherEmotes
    )
    return head + pad + tail


def _build_full_6site_pe32(first4_patched=False, commu_patched=False, anytime_patched=False):
    """构造同时包含全部 6 个 ub_patcher 站点的合成 PE32，用于离线测试。"""
    chunks = []
    # Site 1: Skip Tutorial (two parallel jne targeting same address)
    if first4_patched:
        s1 = (b"\x6a\x01\x8b\xc8\xff\x15\xd0\x2b\x24\x10\x84\xc0"
              b"\x90\xe9\x20\x00\x00\x00"
              b"\xff\x15\xa4\x28\x24\x10\x84\xc0"
              b"\x0f\x85\x12\x00\x00\x00")
    else:
        s1 = (b"\x6a\x01\x8b\xc8\xff\x15\xd0\x2b\x24\x10\x84\xc0"
              b"\x0f\x85\x20\x00\x00\x00"
              b"\xff\x15\xa4\x28\x24\x10\x84\xc0"
              b"\x0f\x85\x12\x00\x00\x00")
    chunks.append(s1)
    # Site 2: Select Music Timer Freeze
    b2 = b"\xeb" if first4_patched else b"\x75"
    s2 = (b"\xe8\x10\x00\x00\x00\x84\xc0" + b2 + b"\x10"
          b"\x38\x05\x84\x11\x22\x11\x75\x08\xa1\x7c\x11\x22\x11\x33\xc9")
    chunks.append(s2)
    # Site 3: Skip Category Select
    b3 = b"\x07" if first4_patched else b"\x04"
    s3 = (b"\x84\xc0\x75\x0f\x68\x00" + b3 + b"\x84\x23\x57"
          b"\xff\x15\x7c\x2a\x24\x10\x83\xc4\x08\x6a\x00\x57\xff\x15\x68\x2a\x24\x10")
    chunks.append(s3)
    # Site 4: Result Timer Freeze
    b4 = b"\xeb" if first4_patched else b"\x75"
    s4 = b"\x85\xf6\x0f\x95\xc0\x83\x3d\xbc\xf0\xfe\x10\x00" + b4 + b"\x09\x33\xc9\xe8\x10\x00\x00\x00"
    chunks.append(s4)
    # Site 5: Unlock All Matching Emotes
    chunks.append(_make_commu_snippet(patched=commu_patched, call_rel=0x40))
    # Site 6: Send Matching Emotes Anytime
    chunks.append(_make_anytime_snippet(patched=anytime_patched, call1_rel=0x40, call2_rel=0x60))

    body = bytearray(0x800)
    pos = 0x20
    for c in chunks:
        body[pos:pos + len(c)] = c
        pos += 0x100
    pe, _ = _build_pe32(bytes(body))
    return pe


class TestCommunPatchCore(unittest.TestCase):
    def test_inspect_patch_and_revert_roundtrip(self):
        pe, text_raw = _build_pe32(b"\x90" * 0x40 + _make_commu_snippet(patched=False))
        info = CP.inspect_bytes(pe)
        self.assertEqual(info["state"], "PATCHABLE")
        self.assertEqual(info["offset"], text_raw + 0x40 + CP.SITE_OFF)
        self.assertEqual(info["section"], ".text")
        self.assertEqual(info["commu_list_va"], 0x112755B0)

        patched = CP.patch_bytes(pe)
        self.assertIsNotNone(patched)
        self.assertEqual(len(patched), len(pe))
        diffs = [i for i in range(len(pe)) if pe[i] != patched[i]]
        self.assertEqual(diffs, list(range(info["offset"], info["offset"] + 6)))
        self.assertEqual(CP.inspect_bytes(patched)["state"], "PATCHED")
        # 幂等：已是补丁版时返回 None
        self.assertIsNone(CP.patch_bytes(patched))

        reverted = CP.revert_bytes(patched)
        self.assertEqual(reverted, pe)
        self.assertIsNone(CP.revert_bytes(reverted))

    def test_rejects_invalid_pe(self):
        info = CP.inspect_bytes(b"NOT_A_PE" + _make_commu_snippet())
        self.assertEqual(info["state"], "INVALID_PE")
        with self.assertRaises(ValueError):
            CP.patch_bytes(b"NOT_A_PE" + _make_commu_snippet())

    def test_rejects_non_executable_section(self):
        # 放到 .rdata 而非 .text，必须被语义门拦下
        pe, _ = _build_pe32(b"\x90" * 0x100, rdata_payload=_make_commu_snippet())
        info = CP.inspect_bytes(pe)
        self.assertEqual(info["state"], "SEMANTIC_FAIL")

    def test_rejects_ambiguous_hits(self):
        snip = _make_commu_snippet()
        pe, _ = _build_pe32(snip + b"\x90" * 0x20 + snip)
        info = CP.inspect_bytes(pe)
        self.assertEqual(info["state"], "AMBIGUOUS")

    def test_rejects_out_of_range_addresses(self):
        # commu_list VA 超出映像范围
        pe1, _ = _build_pe32(_make_commu_snippet(commu_va=0x50000000))
        self.assertEqual(CP.inspect_bytes(pe1)["state"], "SEMANTIC_FAIL")
        # call 目标跳出 .text 节区
        pe2, _ = _build_pe32(_make_commu_snippet(call_rel=0x00100000))
        self.assertEqual(CP.inspect_bytes(pe2)["state"], "SEMANTIC_FAIL")

    def test_file_apply_and_revert_with_backup(self):
        tmp = tempfile.mkdtemp(prefix="ub_commu_")
        try:
            pe, _ = _build_pe32(b"\x90" * 0x20 + _make_commu_snippet())
            dll = os.path.join(tmp, "jubeat.dll")
            with open(dll, "wb") as f:
                f.write(pe)

            res = CP.apply_patch(dll)
            self.assertTrue(res["changed"])
            self.assertFalse(res["already"])
            self.assertTrue(os.path.isfile(res["backup"]))
            with open(res["backup"], "rb") as f:
                self.assertEqual(f.read(), pe)
            self.assertEqual(CP.inspect_file(dll)["state"], "PATCHED")

            # 二次应用：不重复备份、不重复写入
            res2 = CP.apply_patch(dll)
            self.assertFalse(res2["changed"])
            self.assertTrue(res2["already"])
            self.assertIsNone(res2["backup"])

            # 还原：写回原字节并留备份
            rev = CP.revert_patch(dll)
            self.assertTrue(rev["changed"])
            self.assertTrue(os.path.isfile(rev["backup"]))
            with open(dll, "rb") as f:
                self.assertEqual(f.read(), pe)
            self.assertEqual(CP.inspect_file(dll)["state"], "PATCHABLE")
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_find_engine_dll_prefers_real_engine_skips_omnimix_hook(self):
        tmp = tempfile.mkdtemp(prefix="ub_find_")
        try:
            real_pe, _ = _build_pe32(b"\x90" * 0x20 + _make_commu_snippet())
            hook_pe, _ = _build_pe32(b"\x90" * 0x100)  # 无匹配表情站点（模拟 571KB omnimix hook）

            # 场景 1：实机 omnimix 布局（jubeat.dll=hook, jb_org.dll=真本体）
            g1 = os.path.join(tmp, "cab")
            os.makedirs(g1)
            with open(os.path.join(g1, "jubeat.dll"), "wb") as f:
                f.write(hook_pe)
            with open(os.path.join(g1, "jb_org.dll"), "wb") as f:
                f.write(real_pe)
            f1 = CP.find_engine_dll(g1)
            self.assertTrue(f1["found"])
            self.assertEqual(f1["rel"], "jb_org.dll")

            # 场景 2：本机布局（jubeat.dll=真本体，无 jb_org.dll）
            g2 = os.path.join(tmp, "local")
            os.makedirs(g2)
            with open(os.path.join(g2, "jubeat.dll"), "wb") as f:
                f.write(real_pe)
            f2 = CP.find_engine_dll(g2)
            self.assertTrue(f2["found"])
            self.assertEqual(f2["rel"], "jubeat.dll")

            # 场景 3：仅有 hook，绝不误认
            g3 = os.path.join(tmp, "hook_only")
            os.makedirs(g3)
            with open(os.path.join(g3, "jubeat.dll"), "wb") as f:
                f.write(hook_pe)
            f3 = CP.find_engine_dll(g3)
            self.assertFalse(f3["found"])
            self.assertEqual(len(f3["checked"]), 1)
            self.assertEqual(f3["checked"][0]["state"], "NOT_FOUND")
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_read_commu_info(self):
        tmp = tempfile.mkdtemp(prefix="ub_xml_")
        try:
            d = os.path.join(tmp, "data", "communication_info")
            os.makedirs(d)
            xml_text = (
                "<?xml version='1.0' encoding='SHIFT_JIS'?>\n"
                "<communication_data><commun_list>\n"
                "<commun id='1' type='0' version='7'>"
                "<name __type='str'>こんにちは</name><press __type='s32'>4370</press></commun>\n"
                "<commun id='2' type='1' version='7'>"
                "<name __type='str'>こんにちは1</name><press __type='s32'>34948</press></commun>\n"
                "</commun_list></communication_data>\n"
            )
            with open(os.path.join(d, "communication_info.xml"), "wb") as f:
                f.write(xml_text.encode("cp932"))
            info = CP.read_commu_info(tmp)
            self.assertTrue(info["exists"])
            self.assertEqual(info["total"], 2)
            self.assertEqual(info["default_count"], 1)
            self.assertEqual(info["locked_count"], 1)
            self.assertEqual(info["entries"][0]["buttons"], [2, 5, 9, 13])
            self.assertEqual(info["entries"][1]["buttons"], [3, 8, 12, 16])
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


class TestMatchingEmoteAnytime(unittest.TestCase):
    def test_anytime_inspect_patch_revert_roundtrip(self):
        pe, text_raw = _build_pe32(b"\x90" * 0x40 + _make_anytime_snippet(patched=False))
        info = CP.inspect_bytes(pe, patch_key=CP.PATCH_ANYTIME_KEY)
        self.assertEqual(info["state"], "PATCHABLE")
        self.assertEqual(info["offset"], text_raw + 0x40 + CP.ANYTIME_SITE_OFF)
        self.assertEqual(info["section"], ".text")

        patched = CP.patch_bytes(pe, patch_key=CP.PATCH_ANYTIME_KEY)
        self.assertIsNotNone(patched)
        diffs = [i for i in range(len(pe)) if pe[i] != patched[i]]
        self.assertEqual(diffs, [info["offset"], info["offset"] + 1])
        self.assertEqual(patched[info["offset"]:info["offset"] + 2], b"\xeb\x69")
        self.assertEqual(CP.inspect_bytes(patched, patch_key=CP.PATCH_ANYTIME_KEY)["state"], "PATCHED")
        self.assertIsNone(CP.patch_bytes(patched, patch_key=CP.PATCH_ANYTIME_KEY))

        reverted = CP.revert_bytes(patched, patch_key=CP.PATCH_ANYTIME_KEY)
        self.assertEqual(reverted, pe)
        self.assertIsNone(CP.revert_bytes(reverted, patch_key=CP.PATCH_ANYTIME_KEY))

    def test_anytime_rejects_bad_section_and_bad_target(self):
        pe_ro, _ = _build_pe32(b"\x90" * 0x100, rdata_payload=_make_anytime_snippet())
        self.assertEqual(CP.inspect_bytes(pe_ro, patch_key=CP.PATCH_ANYTIME_KEY)["state"], "SEMANTIC_FAIL")

        pe_bad_va, _ = _build_pe32(_make_anytime_snippet(status_va=0x50000000))
        self.assertEqual(CP.inspect_bytes(pe_bad_va, patch_key=CP.PATCH_ANYTIME_KEY)["state"], "SEMANTIC_FAIL")

        pe_bad_call, _ = _build_pe32(_make_anytime_snippet(call1_rel=0x00100000))
        self.assertEqual(CP.inspect_bytes(pe_bad_call, patch_key=CP.PATCH_ANYTIME_KEY)["state"], "SEMANTIC_FAIL")

    def test_anytime_file_apply_and_revert(self):
        tmp = tempfile.mkdtemp(prefix="ub_anytime_")
        try:
            pe, _ = _build_pe32(b"\x90" * 0x20 + _make_anytime_snippet())
            dll = os.path.join(tmp, "jb_org.dll")
            with open(dll, "wb") as f:
                f.write(pe)
            res = CP.apply_patch(dll, patch_key=CP.PATCH_ANYTIME_KEY)
            self.assertTrue(res["changed"])
            self.assertTrue(os.path.isfile(res["backup"]))
            self.assertEqual(CP.inspect_file(dll, patch_key=CP.PATCH_ANYTIME_KEY)["state"], "PATCHED")

            rev = CP.revert_patch(dll, patch_key=CP.PATCH_ANYTIME_KEY)
            self.assertTrue(rev["changed"])
            with open(dll, "rb") as f:
                self.assertEqual(f.read(), pe)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


class TestPatcherAndUpdaterIntegration(unittest.TestCase):
    def test_patcher_6_sites_with_and_without_capstone(self):
        pe = _build_full_6site_pe32(False, False, False)
        for disable_md in (False, True):
            saved_md = UP.MD
            try:
                if disable_md:
                    UP.MD = None
                res = UP.locate_sites(pe)
                self.assertEqual(len(res), 6)
                self.assertEqual([r["state"] for r in res], ["PATCHABLE"] * 6)
            finally:
                UP.MD = saved_md

    def test_patcher_incremental_when_first5_already_patched(self):
        """已打过前 5 个补丁的 DLL，ub_patcher 应增量补上第 6 个全程发送补丁（仅改 2 字节）。"""
        tmp = tempfile.mkdtemp(prefix="ub_inc_")
        try:
            pe = _build_full_6site_pe32(first4_patched=True, commu_patched=True, anytime_patched=False)
            src = os.path.join(tmp, "jubeat.dll")
            out = os.path.join(tmp, "jubeat.patched.dll")
            with open(src, "wb") as f:
                f.write(pe)
            rc = UP.cmd_patch(src, out)
            self.assertEqual(rc, 0)
            with open(out, "rb") as f:
                after = f.read()
            states = [r["state"] for r in UP.locate_sites(after)]
            self.assertEqual(states, ["PATCHED"] * 6)
            diffs = [i for i in range(len(pe)) if pe[i] != after[i]]
            self.assertEqual(len(diffs), 2)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_apply_new_dll_patches_all_6_sites(self):
        tmp = tempfile.mkdtemp(prefix="ub_newdll_")
        try:
            game = os.path.join(tmp, "contents")
            os.makedirs(game)
            new_dll = os.path.join(tmp, "jubeat.dll.new")
            with open(new_dll, "wb") as f:
                f.write(_build_full_6site_pe32(False, False, False))
            res = UU.apply_new_dll(new_dll, game, target_rel="jb_org.dll", patch=True)
            self.assertIsNone(res["error"])
            self.assertTrue(res["patched"])
            tgt = os.path.join(game, "jb_org.dll")
            self.assertEqual(CP.inspect_file(tgt, patch_key=CP.PATCH_KEY)["state"], "PATCHED")
            self.assertEqual(CP.inspect_file(tgt, patch_key=CP.PATCH_ANYTIME_KEY)["state"], "PATCHED")
            with open(tgt, "rb") as f:
                tgt_bytes = f.read()
            self.assertEqual([r["state"] for r in UP.locate_sites(tgt_bytes)],
                             ["PATCHED"] * 6)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    @unittest.skipUnless(
        os.path.isfile(r"F:\otogame\jubeat\contents\jubeat.dll.bak_orig"),
        "本地未安装 jubeat.dll.bak_orig，跳过实机二进制校验",
    )
    def test_real_jubeat_dll_in_memory_roundtrip(self):
        with open(r"F:\otogame\jubeat\contents\jubeat.dll.bak_orig", "rb") as f:
            raw = f.read()
        for pkey in CP.PATCH_ORDER:
            info = CP.inspect_bytes(raw, patch_key=pkey)
            self.assertEqual(info["state"], "PATCHABLE")
            patched = CP.patch_bytes(raw, patch_key=pkey)
            self.assertEqual(CP.inspect_bytes(patched, patch_key=pkey)["state"], "PATCHED")
            self.assertEqual(CP.revert_bytes(patched, patch_key=pkey), raw)


if __name__ == "__main__":
    unittest.main(verbosity=2)
