# -*- coding: utf-8 -*-
"""System Doctor 本地存储探针回归：不得因漏导入 paths 而误报 NameError（显示成只读/磁盘满）。"""
import asyncio
import os
import shutil
import tempfile
import unittest

import core.config as cfg
from services import doctor_service as ds


class DoctorLocalStorageTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="tgb-doctor-")
        self._orig_root = cfg.APP_ROOT_DIR
        cfg.APP_ROOT_DIR = self.tmp

    def tearDown(self):
        cfg.APP_ROOT_DIR = self._orig_root
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_probe_is_not_nameerror(self):
        r = asyncio.run(ds._doctor_probe_local_storage())
        msg = str(r.get("message") or "")
        details = r.get("details") or {}
        # 不能是漏导入 paths 造成的 NameError 型 critical（message / details 都不许出现 NameError）
        self.assertNotIn("NameError", msg)
        self.assertNotIn("NameError", str(details))
        self.assertIn("存储读写正常", msg)
        self.assertTrue(details.get("writable"))
        # status 必须按磁盘水位给（而不是探测异常兜底）
        pct = float(details.get("usedPercent") or 0.0)
        expected = "healthy" if pct < 85.0 else ("warning" if pct < 95.0 else "critical")
        self.assertEqual(r.get("status"), expected, details)
        # 探针文件用完即删，不在 cache 里留垃圾
        self.assertFalse(os.path.exists(os.path.join(self.tmp, "cache", ".doctor_probe.tmp")))


if __name__ == "__main__":
    unittest.main()
