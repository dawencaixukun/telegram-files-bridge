# -*- coding: utf-8 -*-
"""§10.5 保存即生效：界面选的盘根要带动下载落盘根（TG/BT/m3u8 共用）。"""
import os
import tempfile
import unittest
from unittest import mock

from services import multidisk, volumes

_MISSING = object()
_WATER_KEYS = ("diskLowWatermarkPercent", "diskHighWatermarkPercent", "diskWatermarkGB")
_WATER_TEST = {"diskLowWatermarkPercent": 75.0, "diskHighWatermarkPercent": 100.0,
               "diskWatermarkGB": 0.0}


class ActiveDownloadsDirTest(unittest.TestCase):
    def setUp(self):
        from core import state
        self.state = state
        self.orig_cfg = dict(state._UI_CONFIG)
        self.orig_env = {k: os.environ.get(k)
                         for k in ("TG_DATA_DIR", "TG_DATA_DIRS", "TG_DOWNLOAD_DIR")}
        self.root = tempfile.mkdtemp(prefix="tgb-dlroot-")
        # P0 测试隔离（§3.1）：快照后清空界面选盘与数据目录 env——本类用例都
        # 自己显式写 data_dirs/TG_DOWNLOAD_DIR，残留的宿主配置只能造成飘测。
        state._UI_CONFIG["data_dirs"] = []
        os.environ.pop("TG_DATA_DIR", None)
        os.environ.pop("TG_DATA_DIRS", None)
        os.environ.pop("TG_DOWNLOAD_DIR", None)
        # 水位阈值同属宿主真机配置：VPS 的 /tmp 是 tmpfs（余 336M）+ 真机
        # diskWatermarkGB=5.0 → 临时盘被 _state_of 判 full → pick_disk 返回
        # None，active_downloads_dir 退回默认值，本类 3 条断言全错。
        # 测试里把余量阈值归零、高水位抬到 100%，tearDown 还原。
        self.orig_water = {k: state._ARCHIVE_CONFIG.get(k, _MISSING)
                           for k in _WATER_KEYS}
        state._ARCHIVE_CONFIG.update(_WATER_TEST)
        # _margin_bytes() 下限是 1GiB（_MARGIN_MIN）：VPS /tmp 只剩 336M，余量要求
        # 一降到底也不算「可用」。本类要的是「选了盘就落那儿」，余量钉 0。
        self._margin_patch = mock.patch.object(multidisk, "_margin_bytes", return_value=0)
        self._margin_patch.start()

    def tearDown(self):
        self._margin_patch.stop()
        self.state._UI_CONFIG.clear()
        self.state._UI_CONFIG.update(self.orig_cfg)
        for k, v in self.orig_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        for k, v in self.orig_water.items():
            if v is _MISSING:
                self.state._ARCHIVE_CONFIG.pop(k, None)
            else:
                self.state._ARCHIVE_CONFIG[k] = v

    def test_ui_selection_redirects_downloads(self):
        self.state._UI_CONFIG["data_dirs"] = [{"volume": "", "path": self.root}]
        with mock.patch.object(volumes, "display_probe", return_value={"volumes": []}):
            got = multidisk.active_downloads_dir()
        self.assertEqual(os.path.normpath(got),
                         os.path.normpath(os.path.join(self.root, "downloads", "tg")))

    def test_no_selection_keeps_default(self):
        self.state._UI_CONFIG["data_dirs"] = []
        os.environ["TG_DOWNLOAD_DIR"] = "/data/downloads/tg"
        self.assertEqual(multidisk.active_downloads_dir(), "/data/downloads/tg")

    def test_bt_and_m3u8_helpers_follow_selection(self):
        from services import bt_service, m3u8_service
        self.state._UI_CONFIG["data_dirs"] = [{"volume": "", "path": self.root}]
        with mock.patch.object(volumes, "display_probe", return_value={"volumes": []}):
            bt = bt_service._dl_dir()
            m3 = m3u8_service._dl_dir()
        want = os.path.normpath(os.path.join(self.root, "downloads", "tg"))
        self.assertEqual(os.path.normpath(bt), want)
        self.assertEqual(os.path.normpath(m3), want)

    def test_task_scan_covers_old_and_new_dirs(self):
        from services import task_service
        self.state._UI_CONFIG["data_dirs"] = [{"volume": "", "path": self.root}]
        with mock.patch.object(volumes, "display_probe", return_value={"volumes": []}):
            dirs = [os.path.normpath(d) for d in task_service._download_dirs()]
        self.assertIn(os.path.normpath(os.path.join(self.root, "downloads", "tg")), dirs)
        self.assertGreaterEqual(len(dirs), 2)


if __name__ == "__main__":
    unittest.main()
