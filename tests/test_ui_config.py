# -*- coding: utf-8 -*-
"""界面偏好（安静模式 quiet_mask）状态测试：落盘往返、损坏文件按未遮蔽处理。"""
import os
import tempfile
import unittest

import core.state as st


class UiConfigTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="tgb-uicfg-")
        self.old_file = st._UI_CONFIG_FILE
        self.old_val = st._UI_CONFIG.get("quiet_mask")
        st._UI_CONFIG_FILE = os.path.join(self.tmp, ".ui_config.json")

    def tearDown(self):
        st._UI_CONFIG_FILE = self.old_file
        st._UI_CONFIG["quiet_mask"] = self.old_val

    def test_default_missing_is_unmasked(self):
        st._UI_CONFIG["quiet_mask"] = True
        st._ui_config_load()
        self.assertFalse(st.quiet_mask_enabled())

    def test_save_then_load_roundtrip(self):
        st._UI_CONFIG["quiet_mask"] = True
        st._ui_config_save()
        st._UI_CONFIG["quiet_mask"] = False
        st._ui_config_load()
        self.assertTrue(st.quiet_mask_enabled())

    def test_corrupt_file_falls_back_to_unmasked(self):
        with open(st._UI_CONFIG_FILE, "w") as f:
            f.write("{")
        st._UI_CONFIG["quiet_mask"] = True
        st._ui_config_load()
        self.assertFalse(st.quiet_mask_enabled())

    def test_wrong_type_falls_back_to_unmasked(self):
        with open(st._UI_CONFIG_FILE, "w") as f:
            f.write('{"quiet_mask": "yes"}')
        st._UI_CONFIG["quiet_mask"] = True
        st._ui_config_load()
        self.assertFalse(st.quiet_mask_enabled())


if __name__ == "__main__":
    unittest.main()
