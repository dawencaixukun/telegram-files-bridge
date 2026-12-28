# -*- coding: utf-8 -*-
import asyncio, os, sys, unittest
from unittest import mock
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


class WatermarkNasModeTest(unittest.TestCase):
    def test_nas_mode_never_cleans(self):
        from services import watermark_service as ws
        from services import multidisk
        called = {"cleaned": False}

        async def fake_clean(job):
            called["cleaned"] = True
            return True, ""

        with mock.patch("core.state.deployment_mode", return_value="nas"), \
             mock.patch.object(multidisk, "full_disks", return_value=[]), \
             mock.patch.object(ws, "_delete_local_file_by_job", side_effect=fake_clean):
            n = asyncio.run(ws._disk_guard_check())
        self.assertEqual(n, 0)
        self.assertFalse(called["cleaned"])


    def test_all_disks_full_pauses_only_when_all_full(self):
        from services import watermark_service as ws
        pool_one_full = {"disks": [
            {"exists": True, "state": "full", "usedPct": 0.95},
            {"exists": True, "state": "ok", "usedPct": 0.30}]}
        pool_all_full = {"disks": [
            {"exists": True, "state": "full", "usedPct": 0.95},
            {"exists": True, "state": "full", "usedPct": 0.90}]}
        with mock.patch.object(ws, "_nas_disk_pool_summary", return_value=pool_one_full):
            over, _, _ = ws._is_disk_high_watermark_exceeded()
        self.assertFalse(over)  # 一块满一块好 → 不整体暂停
        with mock.patch.object(ws, "_nas_disk_pool_summary", return_value=pool_all_full):
            over, _, _ = ws._is_disk_high_watermark_exceeded()
        self.assertTrue(over)   # 全部盘满 → 整体暂停

    def test_low_watermark_wakes_when_any_disk_recovers(self):
        from services import watermark_service as ws
        pool = {"disks": [
            {"exists": True, "state": "full", "usedPct": 0.95},
            {"exists": True, "state": "ok", "usedPct": 0.30}]}
        with mock.patch.object(ws, "_nas_disk_pool_summary", return_value=pool):
            low, _, _ = ws._is_disk_low_watermark_reached()
        self.assertTrue(low)


if __name__ == "__main__":
    unittest.main()
