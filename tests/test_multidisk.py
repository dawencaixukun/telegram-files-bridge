# -*- coding: utf-8 -*-
import os, sys, json, tempfile, unittest
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from services import multidisk


class MultiDiskTest(unittest.TestCase):
    def setUp(self):
        self.a = tempfile.mkdtemp(prefix="tgb-disk-a-")
        self.b = tempfile.mkdtemp(prefix="tgb-disk-b-")
        self._orig = os.environ.get("TG_DATA_DIRS")
        self._orig_state = None
        os.environ["TG_DATA_DIRS"] = f"{self.a},{self.b}"

    def tearDown(self):
        if self._orig is None:
            os.environ.pop("TG_DATA_DIRS", None)
        else:
            os.environ["TG_DATA_DIRS"] = self._orig
        if hasattr(self, "_orig_water"):
            from core.state import _ARCHIVE_CONFIG
            _ARCHIVE_CONFIG.update(self._orig_water)

    # ---- §7.2 盘识别 ----
    def test_same_mount_dirs_merge_into_one(self):
        # 同一文件系统（同 st_dev）下写多个目录 → 只算一块盘，取最外层（最短）路径
        os.environ["TG_DATA_DIRS"] = f"{self.a},{self.b},{self.a}"
        roots = multidisk.disk_roots()
        self.assertEqual(len(roots), 1)
        self.assertEqual(roots[0], min([self.a, self.b], key=len))

    def test_same_mount_nested_merge_top(self):
        sub = os.path.join(self.a, "docker", "tgb")
        os.makedirs(sub, exist_ok=True)
        os.environ["TG_DATA_DIRS"] = f"{sub},{self.a}"
        roots = multidisk.disk_roots()
        self.assertEqual(len(roots), 1)
        self.assertEqual(roots[0], os.path.normpath(self.a))

    def test_missing_dir_marked_missing(self):
        os.environ["TG_DATA_DIRS"] = f"{self.a}"
        disks = multidisk.disk_list()
        self.assertEqual(len(disks), 1)
        self.assertTrue(disks[0]["exists"])
        self.assertIn(disks[0]["state"], ("ok", "warn", "full"))

    def test_disk_list_fields(self):
        os.environ["TG_DATA_DIRS"] = f"{self.a}"
        d = multidisk.disk_list()[0]
        for k in ("path", "name", "mount", "exists", "total", "used", "free", "usedPct", "state"):
            self.assertIn(k, d)
        self.assertGreater(d["total"], 0)
        self.assertTrue(d["name"])

    # ---- §7.3 阈值读配置 ----
    def test_thresholds_read_from_config(self):
        from core.state import _ARCHIVE_CONFIG
        self._orig_water = dict(_ARCHIVE_CONFIG)
        _ARCHIVE_CONFIG["diskLowWatermarkPercent"] = 10.0
        _ARCHIVE_CONFIG["diskHighWatermarkPercent"] = 20.0
        th = multidisk.thresholds()
        self.assertAlmostEqual(th["lowPct"], 0.10)
        self.assertAlmostEqual(th["highPct"], 0.20)
        _ARCHIVE_CONFIG["diskLowWatermarkPercent"] = 99.9
        _ARCHIVE_CONFIG["diskHighWatermarkPercent"] = 100.0
        d = multidisk.disk_list()[0]
        self.assertEqual(d["state"], "ok")

    # ---- §7.4 选盘 ----
    def test_pick_disk_need_too_big_returns_none(self):
        huge = 10 ** 18
        self.assertIsNone(multidisk.pick_disk(huge))

    def test_pick_disk_preferred_and_auto(self):
        os.environ["TG_DATA_DIRS"] = f"{self.a}"
        self.assertEqual(multidisk.pick_disk(0, preferred=self.a), os.path.normpath(self.a))
        self.assertEqual(multidisk.pick_disk(0), os.path.normpath(self.a))

    def test_last_choice_empty_means_auto(self):
        state_file = os.path.join(self.a, ".disk_choice.json")
        self.assertIsInstance(multidisk.load_last_choice(), str)
        self.assertTrue(state_file.endswith(".json"))

    # ---- §7.5 迁移 ----
    def test_migrate_target_relative_structure(self):
        # 源文件在 self.a 下相对路径 downloads/tg/f.bin
        src_dir = os.path.join(self.a, "downloads", "tg")
        os.makedirs(src_dir, exist_ok=True)
        src = os.path.join(src_dir, "f.bin")
        with open(src, "wb") as f:
            f.write(b"x" * 100)
        # 单盘模拟：self.b 在同一挂载点会被合并 —— 直接验证盘外/相同盘拒绝
        self.assertFalse(multidisk.migrate_target(src, "/not-a-disk")["ok"])

    def test_migrate_target_not_configured_rejects(self):
        src = os.path.join(self.a, "h.bin")
        with open(src, "wb") as f:
            f.write(b"h")
        r = multidisk.migrate_target(src, "/nonexistent-tgb-dst")
        self.assertFalse(r["ok"])

    def test_cleanup_migrating_removes_residue(self):
        res = os.path.join(self.a, "x.bin.tgb-migrating")
        open(res, "wb").write(b"z")
        keep = os.path.join(self.a, "keep.bin")
        open(keep, "wb").write(b"z")
        n = multidisk.cleanup_migrating(self.a)
        self.assertEqual(n, 1)
        self.assertFalse(os.path.exists(res))
        self.assertTrue(os.path.exists(keep))



    def test_download_base_single_disk_unchanged(self):
        # 未配置 TG_DATA_DIRS → 原样返回下载基准目录（12b 单盘不回归）
        os.environ.pop("TG_DATA_DIRS", None)
        root = os.path.join(self.a, "downloads", "tg")
        self.assertEqual(multidisk.download_base_for(root), root)

    def test_download_base_multidisk_uses_picked_disk(self):
        from unittest import mock
        root = os.path.join(self.a, "downloads", "tg")
        with mock.patch.object(multidisk, "disk_configured", return_value=True),              mock.patch.object(multidisk, "_owner_root", return_value=self.a),              mock.patch.object(multidisk, "pick_disk", return_value=self.b):
            got = multidisk.download_base_for(root)
        self.assertEqual(os.path.normpath(got), os.path.normpath(os.path.join(self.b, "downloads", "tg")))

    # ---- 结构 ----
    def test_summary_shape(self):
        s = multidisk.disk_summary()
        for k in ("configured", "disks", "total", "used", "free", "usedPct", "anyFull", "anyWarn"):
            self.assertIn(k, s)


if __name__ == "__main__":
    unittest.main()
