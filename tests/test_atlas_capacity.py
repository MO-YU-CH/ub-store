"""Regression tests for updater texture-capacity planning and installation."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import os
import struct
import sys
import tempfile
import unittest
from unittest.mock import patch
import zipfile

TOOLS = Path(os.environ.get("UB_ATLAS_TEST_TOOLS", Path(__file__).resolve().parents[1] / "tools"))
sys.path.insert(0, str(TOOLS))
import ub_atlas_capacity as AC
import ub_updater as UU


def engine_image(limit=8192):
    image = bytearray(0x1300)
    image[:2] = b"MZ"
    struct.pack_into("<I", image, 0x3c, 0x80)
    struct.pack_into("<4sHH", image, 0x80, b"PE\0\0", 0x14c, 2)
    struct.pack_into("<HH", image, 0x94, 0xe0, 0)
    struct.pack_into("<H", image, 0x98, 0x10b)
    struct.pack_into("<I", image, 0xb4, 0x10000000)
    struct.pack_into("<8s4I", image, 0x178, b".text", 0x600, 0x149000, 0x600, 0x200)
    struct.pack_into("<8s4I", image, 0x1a0, b".rdata", 0x600, 0x2b7000, 0x600, 0x800)
    signature = bytes.fromhex("0f2805b0742b10c7053cf39e100000803f")
    image[0x492:0x492 + len(signature)] = signature
    signature = bytes.fromhex("a148f89e10891540112f10891550112f1081c200002000")
    image[0x710:0x710 + len(signature)] = signature
    struct.pack_into("<4I", image, 0xcb0, 240, 256, limit, 16)
    for number in range(1, 9):
        struct.pack_into("20s", image, 0xe00 + (number - 1) * 20,
                         ("L44AV_BNR_J_11_%03d" % number).encode("ascii"))
    return bytes(image)


def group(number, layer="data_mods/omnimix"):
    return "%s/d3/model/tex_l44av_bnr_j_11_%03d.bin" % (layer, number)


def pxet(count):
    blob = bytearray(92 + count * 12)
    blob[:4] = b"PXET"
    struct.pack_into("<I", blob, 20, count)
    struct.pack_into("<I", blob, 52, 64)
    struct.pack_into("<I", blob, 60, 92)
    blob[64:68] = b"PMAN"
    struct.pack_into("<I", blob, 80, count)
    return bytes(blob)


class AtlasCapacityUpdate(unittest.TestCase):
    def setUp(self):
        parent = Path(__file__).resolve().parent
        self.temp = tempfile.TemporaryDirectory(prefix="atlas-capacity-", dir=parent)
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.game = self.root / "contents"
        self.game.mkdir()
        self.dll = self.game / "jb_org.dll"
        self.old = engine_image()
        self.dll.write_bytes(self.old)
        self.work = self.root / "ub_work"
        self.pack = self.root / "update"
        self.pack.mkdir()

    @staticmethod
    def write(root, rel, data):
        file = root / rel
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_bytes(data)
        return file

    def apply(self, dry_run=False, **kwargs):
        return UU.do_apply(str(self.pack), str(self.game), dry_run=dry_run,
                           workdir=str(self.work), **kwargs)

    def test_zip_preflight_expands_and_batch_rolls_back(self):
        rel = group(2)
        self.write(self.game, group(1), pxet(2600))
        original = self.write(self.game, rel, pxet(1800))
        self.pack = self.root / "update.zip"
        with zipfile.ZipFile(self.pack, "w") as z:
            z.writestr("update/" + rel, pxet(2600))
        preview = self.apply(dry_run=True)
        self.assertEqual(preview["atlas_capacity"]["required"], 8400)
        self.assertEqual(preview["atlas_capacity"]["after"], 12288)
        self.assertEqual(self.dll.read_bytes(), self.old)
        self.assertFalse((self.work / "backup").exists())

        plan = self.apply()
        self.assertEqual(AC.capacity(self.dll.read_bytes()), 12288)
        self.assertEqual(AC.texture_count(original), 2600)
        backup = Path(plan["backup_dir"])
        self.assertEqual((backup / self.dll.name).read_bytes(), self.old)
        self.assertEqual(AC.texture_count(backup / rel), 1800)
        again = self.apply(dry_run=True)
        self.assertFalse(again["atlas_capacity"]["expanded"])
        self.assertNotIn("jb_org.dll", [rel for rel, _, _ in again["apply"]])

        with patch.dict(os.environ, {"UB_GAME": str(self.game)}):
            UU.do_rollback(str(self.work), stamp=backup.name)
        self.assertEqual(self.dll.read_bytes(), self.old)
        self.assertEqual(AC.texture_count(original), 1800)

    def test_only_effective_group_files_are_counted(self):
        self.write(self.game, group(1, "data"), pxet(6500))
        self.write(self.game, group(1), pxet(1000))
        self.write(self.pack, group(2), pxet(3992))
        self.write(self.pack, group(99), pxet(5000))  # no slot in engine boot table
        self.write(self.pack, "data/d3/model/tex_l44_bnr_big_id11009999.bin", pxet(1))
        capacity = self.apply()["atlas_capacity"]
        self.assertEqual(capacity["required"], 8192)
        self.assertFalse(capacity["expanded"])
        self.assertEqual(self.dll.read_bytes(), self.old)

    def test_rollback_removes_new_group_before_reducing_capacity(self):
        self.write(self.game, group(1), pxet(2600))
        new_group = group(2)
        self.write(self.pack, new_group, pxet(2600))
        plan = self.apply()
        self.assertEqual(AC.capacity(self.dll.read_bytes()), 12288)
        live = self.game / new_group
        live.write_bytes(pxet(2601))
        stamp = Path(plan['backup_dir']).name
        with patch.dict(os.environ, {'UB_GAME': str(self.game)}):
            with self.assertRaisesRegex(ValueError, '后续更新'):
                UU.do_rollback(str(self.work), stamp=stamp)
            self.assertEqual(AC.capacity(self.dll.read_bytes()), 12288)
            live.write_bytes(pxet(2600))
            UU.do_rollback(str(self.work), stamp=stamp)
        self.assertFalse(live.exists())
        self.assertEqual(self.dll.read_bytes(), self.old)

    def test_projection_uses_package_tables_and_stubs(self):
        rel = group(2)
        self.write(self.game, group(1), pxet(2500))
        self.write(self.game, rel, pxet(2500))
        self.write(self.pack, rel, b"\0")
        rows = [("L44AV_BNR_J_11_%03d" % i, Path(group(i)).name, "")
                for i in (1, 2)]
        table = "data/d3/package/alldata.bin"
        self.write(self.game, table, UU._tlkp_build(rows[:1], (0, 0, 0, 0, 0)))
        self.write(self.pack, table, UU._tlkp_build(rows, (0, 0, 0, 0, 0)))
        self.assertEqual(self.apply(dry_run=True)["atlas_capacity"]["textures"], 5000)
        self.assertEqual(self.apply(dry_run=True, allow_delete=True)["atlas_capacity"]["textures"], 2500)

    def test_replaced_archive_cannot_reuse_an_old_capacity_estimate(self):
        self.write(self.game, group(1), pxet(2600))
        self.pack = self.root / 'update.zip'
        for count in (2300, 2600):
            with zipfile.ZipFile(self.pack, 'w') as archive:
                archive.writestr('update/' + group(2), pxet(count))
            capacity = self.apply(dry_run=True)['atlas_capacity']
            self.assertEqual(capacity['textures'], 2600 + count)
            self.assertEqual(capacity['expanded'], count == 2600)

    def test_unsupported_or_excessive_expansion_never_writes_game(self):
        for image, count, error in ((engine_image()[:-1].replace(b"\x0f\x28\x05", b"\0\0\0"), 5200, "无法核验"),
                                    (engine_image(), 9090, "超过")):
            with self.subTest(error=error):
                self.dll.write_bytes(image)
                self.write(self.pack, group(1), pxet(count))
                with self.assertRaisesRegex(ValueError, error):
                    self.apply()
                self.assertEqual(self.dll.read_bytes(), image)
                self.assertFalse((self.game / group(1)).exists())

    def test_write_error_restores_dll_and_prior_resources(self):
        self.write(self.game, group(1), pxet(2500))
        self.write(self.pack, group(1), pxet(2600))
        self.write(self.pack, group(2), pxet(2600))
        install = UU._atomic_install

        def fail_last(source, destination):
            if Path(destination).name == Path(group(2)).name:
                raise OSError("simulated file lock")
            install(source, destination)

        with patch.object(UU, "_atomic_install", side_effect=fail_last):
            with self.assertRaisesRegex(OSError, "simulated file lock"):
                self.apply()
        self.assertEqual(self.dll.read_bytes(), self.old)
        self.assertEqual(AC.texture_count(self.game / group(1)), 2500)
        self.assertFalse((self.game / group(2)).exists())

    def test_multiple_imports_use_the_latest_installed_group_counts(self):
        self.write(self.game, group(1), pxet(2500))
        packs = [self.root / name for name in ('pack-a', 'pack-b')]
        for number, pack in enumerate(packs, 2):
            self.write(pack, group(number), pxet(1300))

        def install(pack):
            return UU.do_apply(str(pack), str(self.game), workdir=str(self.work))

        with ThreadPoolExecutor(max_workers=2) as pool:
            plans = list(pool.map(install, packs))
        counts = sorted(plan['atlas_capacity']['textures'] for plan in plans)
        self.assertEqual(counts, [3800, 5100])
        self.assertEqual(AC.capacity(self.dll.read_bytes()), 12288)

    def test_replacing_engine_preserves_expansion(self):
        self.dll.write_bytes(engine_image(12288))
        candidate = self.write(self.root, "modules/jubeat.dll", self.old)
        result = UU.apply_new_dll(str(candidate), str(self.game), patch=False)
        self.assertIsNone(result["error"])
        self.assertTrue(result["atlas_capacity"]["expanded"])
        self.assertEqual(AC.capacity(self.dll.read_bytes()), 12288)
        candidate.write_bytes(b"MZ" + b"\0" * 4096)
        result = UU.apply_new_dll(str(candidate), str(self.game), patch=False)
        self.assertIn("校验失败", result["error"])
        self.assertEqual(AC.capacity(self.dll.read_bytes()), 12288)


if __name__ == "__main__":
    unittest.main()
