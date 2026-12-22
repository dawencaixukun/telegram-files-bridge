# -*- coding: utf-8 -*-
"""备份轮转测试：部署备份只留最新、非匹配文件不动、目录不存在不报错。"""
import os
import tempfile
import time
import unittest

from services.backup_service import rotate_deploy_backups, _rotate_local_backups


def _touch(path, mtime, content=b"x"):
    with open(path, "wb") as f:
        f.write(content)
    os.utime(path, (mtime, mtime))


class DeployBackupRotationTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="tgb-bkrot-")
        now = time.time()
        for i, name in enumerate([
            "app-pre-aaa-20261222-010000.tar.gz",
            "app-pre-bbb-20261222-020000.tar.gz",
            "app-pre-ccc-20261222-030000.tar.gz",
        ]):
            _touch(os.path.join(self.tmp, name), now - 300 + i * 100, b"x" * 10)
        # 非匹配文件/目录必须不动
        _touch(os.path.join(self.tmp, "tg-session-20261222-010000.tar.gz.enc"), now - 999)
        _touch(os.path.join(self.tmp, "notes.txt"), now - 999)
        os.makedirs(os.path.join(self.tmp, "thumbfix-20261205-1132"))
        os.makedirs(os.path.join(self.tmp, "app-pre-dir.tar.gz"))

    def test_keeps_only_latest(self):
        res = rotate_deploy_backups(self.tmp)
        self.assertEqual(res["kept"], ["app-pre-ccc-20261222-030000.tar.gz"])
        self.assertEqual(len(res["removed"]), 2)
        self.assertEqual(res["freedBytes"], 20)
        left = sorted(os.listdir(self.tmp))
        self.assertIn("app-pre-ccc-20261222-030000.tar.gz", left)
        self.assertNotIn("app-pre-aaa-20261222-010000.tar.gz", left)
        self.assertNotIn("app-pre-bbb-20261222-020000.tar.gz", left)

    def test_non_matching_untouched(self):
        rotate_deploy_backups(self.tmp)
        left = os.listdir(self.tmp)
        self.assertIn("tg-session-20261222-010000.tar.gz.enc", left)
        self.assertIn("notes.txt", left)
        self.assertIn("thumbfix-20261205-1132", left)
        self.assertIn("app-pre-dir.tar.gz", left)

    def test_missing_dir_ok(self):
        res = rotate_deploy_backups(os.path.join(self.tmp, "nope"))
        self.assertEqual(res["kept"], [])
        self.assertEqual(res["removed"], [])

    def test_session_local_keep_one(self):
        now = time.time()
        for i in range(3):
            _touch(os.path.join(self.tmp, f"tg-session-2026122{i}-010000.tar.gz.enc"),
                   now - 300 + i * 100)
        _rotate_local_backups(self.tmp, keep=1)
        left = [f for f in os.listdir(self.tmp) if f.startswith("tg-session-")]
        self.assertEqual(left, ["tg-session-20261222-010000.tar.gz.enc"])


if __name__ == "__main__":
    unittest.main()
