# -*- coding: utf-8 -*-
"""state_io 测试：原子写往返、权限、损坏/缺失语义。"""
import os
import stat
import tempfile
import unittest

from core.state_io import load_json, load_json_or, save_json


class StateIoTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="tgb-stateio-")
        self.path = os.path.join(self.tmp, "sub", "state.json")

    @unittest.skipIf(os.name != "posix", "POSIX 权限位断言，Windows 无")
    def test_roundtrip_and_mode(self):
        save_json(self.path, {"中文": [1, 2]}, indent=2)
        self.assertEqual(load_json(self.path), {"中文": [1, 2]})
        self.assertEqual(stat.S_IMODE(os.stat(self.path).st_mode), 0o600)
        self.assertFalse([f for f in os.listdir(os.path.dirname(self.path))
                          if ".tmp." in f])

    def test_missing_and_corrupt(self):
        with self.assertRaises(FileNotFoundError):
            load_json(self.path)
        self.assertEqual(load_json_or(self.path, {}), {})
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        with open(self.path, "w", encoding="utf-8") as f:
            f.write("{broken")
        self.assertEqual(load_json_or(self.path, {"d": 1}), {"d": 1})


if __name__ == "__main__":
    unittest.main()
