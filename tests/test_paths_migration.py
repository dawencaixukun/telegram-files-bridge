# -*- coding: utf-8 -*-
"""app-data 分类目录迁移测试：搬运+软链、幂等、secrets 权限、死文件清理。"""
import os
import stat
import tempfile
import unittest

from core import paths


class PathsMigrationTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="tgb-paths-")
        self.base = os.path.join(self.tmp, "app-data")
        os.makedirs(os.path.join(self.base, "account", "123"))
        os.makedirs(os.path.join(self.base, "downloads"))
        os.makedirs(os.path.join(self.base, "bt-downloads"))
        for name, content in [
            (".subscriptions.json", "{}"),
            (".bridge_secret", "x"),
            ("logs.jsonl", "{}\n"),
            (".browse_memory.json", "{}"),
            (".browse_pins.json.tmp.999", ""),
            ("data.db", "db"),
        ]:
            with open(os.path.join(self.base, name), "w") as f:
                f.write(content)
        with open(os.path.join(self.base, "downloads", "a.mp4"), "w") as f:
            f.write("v")

    def test_migrate_and_idempotent(self):
        report = paths.migrate(self.base)
        self.assertTrue(report)
        # 新位置有文件，旧位置是软链且可读
        self.assertTrue(os.path.isfile(
            os.path.join(self.base, "state", ".subscriptions.json")))
        self.assertTrue(os.path.islink(
            os.path.join(self.base, ".subscriptions.json")))
        with open(os.path.join(self.base, ".subscriptions.json")) as f:
            self.assertEqual(f.read(), "{}")
        self.assertTrue(os.path.isdir(
            os.path.join(self.base, "backends", "account", "123")))
        self.assertTrue(os.path.islink(os.path.join(self.base, "account")))
        self.assertTrue(os.path.isfile(
            os.path.join(self.base, "downloads", "tg", "a.mp4")))
        self.assertTrue(os.path.isfile(
            os.path.join(self.base, "logs", "logs.jsonl")))
        # 死文件清掉
        self.assertFalse(os.path.exists(
            os.path.join(self.base, ".browse_memory.json")))
        self.assertFalse(os.path.exists(
            os.path.join(self.base, ".browse_pins.json.tmp.999")))
        self.assertFalse(os.path.exists(
            os.path.join(self.base, "bt-downloads")))
        # secrets 权限（仅 POSIX 有权限位；Windows 上其余迁移断言照跑）
        if os.name == "posix":
            mode = stat.S_IMODE(os.stat(
                os.path.join(self.base, "secrets")).st_mode)
            self.assertEqual(mode, 0o700)
            fmode = stat.S_IMODE(os.stat(
                os.path.join(self.base, "secrets", ".bridge_secret")).st_mode)
            self.assertEqual(fmode, 0o600)
        # 幂等：再跑一遍不报错、不重复搬
        report2 = paths.migrate(self.base)
        self.assertFalse(any(r.startswith("搬移") for r in report2))
        self.assertTrue(os.path.isfile(
            os.path.join(self.base, "state", ".subscriptions.json")))


    def test_repair_dangling_symlink(self):
        # 旧版 Windows 迁移留下的断链：软链在、目标经软链打不开，重跑迁移应重建。
        # 注：正斜杠目标只在 Windows 上是断链；POSIX 上它合法能打开，所以那边用
        # 一个确实不存在的旧目标来造断链，两个平台都测到 _rebuild_dangling_link。
        link = os.path.join(self.base, ".subscriptions.json")
        new = os.path.join(self.base, "state", ".subscriptions.json")
        os.remove(link)
        os.makedirs(os.path.dirname(new), exist_ok=True)
        target = "state/.subscriptions.json" if os.name == "nt" else "state/.subscriptions.old.json"
        os.symlink(target, link)
        self.assertFalse(os.path.exists(link))
        with open(new, "w") as f:
            f.write("{}")
        self.assertTrue(os.path.islink(link))
        report = paths.migrate(self.base)
        self.assertTrue(any(r.startswith("重建软链") for r in report), report)
        with open(link) as f:
            self.assertEqual(f.read(), "{}")

if __name__ == "__main__":
    unittest.main()
