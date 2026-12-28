# -*- coding: utf-8 -*-
import os, sys, tempfile, unittest
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from services import multidisk


class MultiDiskTest(unittest.TestCase):
    def setUp(self):
        self.a = tempfile.mkdtemp(prefix="tgb-disk-a-")
        self.b = tempfile.mkdtemp(prefix="tgb-disk-b-")
        self._orig = os.environ.get("TG_DATA_DIRS")
        os.environ["TG_DATA_DIRS"] = f"{self.a},{self.b}"

    def tearDown(self):
        if self._orig is None:
            os.environ.pop("TG_DATA_DIRS", None)
        else:
            os.environ["TG_DATA_DIRS"] = self._orig

    def test_roots_parsed_dedup(self):
        os.environ["TG_DATA_DIRS"] = f"{self.a}, {self.b} ,{self.a}"
        roots = multidisk.disk_roots()
        self.assertEqual(len(roots), 2)

    def test_disk_list_per_disk_pct(self):
        disks = multidisk.disk_list()
        self.assertEqual(len(disks), 2)
        for d in disks:
            self.assertGreater(d["total"], 0)
            self.assertGreaterEqual(d["usedPct"], 0.0)
            self.assertLessEqual(d["usedPct"], 1.0)

    def test_pick_disk_prefers_preferred(self):
        self.assertEqual(multidisk.pick_disk(self.b), os.path.normpath(self.b))

    def test_pick_disk_default_max_free(self):
        # 两块盘都在同一 fs，剩余相同 → 返回其中之一；删掉 a 时回退 b
        os.environ["TG_DATA_DIRS"] = f"/nonexistent-tgb-x,{self.b}"
        self.assertEqual(multidisk.pick_disk(None), os.path.normpath(self.b))

    def test_migrate_ok(self):
        src = os.path.join(self.a, "f.bin")
        with open(src, "wb") as f:
            f.write(b"x" * 1024)
        r = multidisk.migrate_file(src, self.b)
        self.assertTrue(r["ok"])
        self.assertFalse(os.path.exists(src))
        self.assertEqual(os.path.getsize(os.path.join(self.b, "f.bin")), 1024)

    def test_migrate_fail_keeps_source(self):
        src = os.path.join(self.a, "g.bin")
        with open(src, "wb") as f:
            f.write(b"y" * 10)
        r = multidisk.migrate_file(src, "/nonexistent-tgb-dst")
        self.assertFalse(r["ok"])
        self.assertTrue(os.path.exists(src))

    def test_high_water_shape(self):
        # 正常盘不会报 high water（真实盘远未满）
        self.assertIsInstance(multidisk.high_water_disks(), list)


if __name__ == "__main__":
    unittest.main()
