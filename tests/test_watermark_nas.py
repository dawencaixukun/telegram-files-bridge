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


if __name__ == "__main__":
    unittest.main()
