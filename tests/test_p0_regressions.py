# -*- coding: utf-8 -*-
"""P0 回归（阶段B-1，见 docs/quality-audit-2027-01-01.md §3.2/§3.8）：

- 数据目录不可写时 core.config 在导入期应打印明确中文日志并以退出码 1 退出，
  而不是 NameError traceback（顶部缺 import sys 的真 bug）。
- services/rename_service.py 不得再触发 SyntaxWarning（非法转义序列）。
"""
import os
import subprocess
import sys
import tempfile
import unittest
import warnings

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class ConfigDataDirTest(unittest.TestCase):
    def test_unwritable_data_dir_exits_friendly_not_nameerror(self):
        # 跨平台必失败的路径：把 TG_DATA_DIR 指到「普通文件之下」——
        # 创建必抛 OSError（Linux NotADirectory / Windows 找不到路径），
        # root 用户下也成立（不用 /proc 之类平台专属路径）。
        with tempfile.TemporaryDirectory(prefix="tgb-cfg-") as td:
            blocker = os.path.join(td, "a-file")
            with open(blocker, "w", encoding="utf-8") as fh:
                fh.write("x")
            bad_dir = os.path.join(blocker, "sub")
            env = dict(os.environ)
            env["TG_DATA_DIR"] = bad_dir
            env.pop("PYTEST_CURRENT_TEST", None)  # 子进程不能走「测试进程不拦」分支
            proc = subprocess.run(
                [sys.executable, "-c", "import core.config"],
                cwd=REPO_ROOT, env=env, capture_output=True, text=True, timeout=120)
        self.assertEqual(proc.returncode, 1, proc.stderr)
        self.assertIn("启动失败", proc.stderr)
        self.assertNotIn("NameError", proc.stderr + proc.stdout)
        self.assertNotIn("Traceback", proc.stderr)


class RenameServiceSyntaxWarningTest(unittest.TestCase):
    def test_no_syntax_warning(self):
        path = os.path.join(REPO_ROOT, "services", "rename_service.py")
        with open(path, encoding="utf-8") as fh:
            src = fh.read()
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            compile(src, path, "exec")
        bad = [w for w in caught if issubclass(w.category, SyntaxWarning)]
        self.assertEqual(bad, [], [str(w.message) for w in bad])


if __name__ == "__main__":
    unittest.main()
