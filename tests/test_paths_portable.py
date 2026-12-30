# -*- coding: utf-8 -*-
"""便携模式数据目录（docs/spec-windows-portable.md）：TG_DATA_DIR > 程序旁 data/ > 现网默认。"""
import os
import sys
import tempfile
import unittest
from unittest import mock

from core import paths


def _fake_exe() -> str:
    return os.path.join(tempfile.gettempdir(), "tgb-poc", "tgb.exe")


class DefaultRootTest(unittest.TestCase):
    def test_env_wins_over_everything(self):
        with mock.patch.dict(os.environ, {"TG_DATA_DIR": "/somewhere/custom"}):
            self.assertEqual(paths.default_root(), "/somewhere/custom")
        with mock.patch.dict(os.environ, {"TG_DATA_DIR": "/somewhere/custom"}), \
             mock.patch.object(sys, "frozen", True, create=True), \
             mock.patch.object(sys, "executable", _fake_exe()):
            self.assertEqual(paths.default_root(), "/somewhere/custom")

    def test_frozen_defaults_beside_exe(self):
        exe = _fake_exe()
        with mock.patch.dict(os.environ, {"TG_DATA_DIR": ""}), \
             mock.patch.object(sys, "frozen", True, create=True), \
             mock.patch.object(sys, "executable", exe):
            self.assertTrue(paths.is_portable_mode())
            self.assertEqual(paths.default_root(),
                             os.path.join(os.path.dirname(exe), "data"))

    def test_portable_env_defaults_beside_program(self):
        with mock.patch.dict(os.environ, {"TG_DATA_DIR": "", "TGB_PORTABLE": "1"}):
            self.assertFalse(getattr(sys, "frozen", False))
            got = paths.default_root()
            self.assertTrue(got.endswith("data"))
            self.assertEqual(os.path.dirname(got), paths.program_dir())

    def test_source_default_unchanged(self):
        env = {k: v for k, v in os.environ.items()
               if k not in ("TG_DATA_DIR", "TGB_PORTABLE")}
        with mock.patch.dict(os.environ, env, clear=True), \
             mock.patch.object(sys, "frozen", False, create=True):
            self.assertFalse(paths.is_portable_mode())
            self.assertEqual(paths.default_root(), "/root/tg-files/app-data")

    def test_program_dir_source_is_repo_root(self):
        expected = os.path.dirname(os.path.dirname(os.path.abspath(paths.__file__)))
        self.assertEqual(paths.program_dir(), expected)


class BundledBinTest(unittest.TestCase):
    """便携包 bin/ 捆绑工具解析：FFMPEG_BIN/FFPROBE_BIN > 捆绑 bin/ > PATH。"""

    def test_bundled_ffprobe_found_and_env_wins(self):
        from services import thumb_common as tc
        with tempfile.TemporaryDirectory() as td:
            bindir = os.path.join(td, "bin")
            os.makedirs(bindir)
            fake = os.path.join(bindir, "ffprobe.exe" if os.name == "nt" else "ffprobe")
            with open(fake, "wb") as f:
                f.write(b"MZ")
            fake_mod = os.path.join(td, "services", "thumb_common.py")
            os.makedirs(os.path.dirname(fake_mod))
            with mock.patch.object(tc, "__file__", fake_mod), \
                 mock.patch.object(tc.shutil, "which", return_value=""), \
                 mock.patch.dict(os.environ, {}, clear=True):
                self.assertEqual(tc.ffprobe_bin(), fake)
                env_bin = os.path.join(td, "myffprobe.exe")
                with open(env_bin, "wb") as f:
                    f.write(b"MZ")
                with mock.patch.dict(os.environ, {"FFPROBE_BIN": env_bin}):
                    self.assertEqual(tc.ffprobe_bin(), env_bin)


if __name__ == "__main__":
    unittest.main()
