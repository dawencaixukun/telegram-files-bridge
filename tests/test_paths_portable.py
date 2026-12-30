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


class LauncherSidecarTest(unittest.TestCase):
    """便携启动器：官方组件命令构造（designer/owner 口径：现成包、日志落盘、端口空闲才拉）。"""

    @classmethod
    def setUpClass(cls):
        import importlib.util
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        spec = importlib.util.spec_from_file_location(
            "win_launcher", os.path.join(root, "packaging", "win_launcher.py"))
        cls.launcher = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cls.launcher)

    def test_sidecar_commands_only_when_bundled(self):
        with tempfile.TemporaryDirectory() as td:
            prog = os.path.join(td, "prog")
            data = os.path.join(td, "data")
            self.assertEqual(self.launcher.sidecar_commands(prog, data), [])
            os.makedirs(os.path.join(prog, "bin"))
            for name in ("openlist.exe", "rqbit.exe"):
                with open(os.path.join(prog, "bin", name), "wb") as f:
                    f.write(b"MZ")
            cmds = {c[0]: c for c in self.launcher.sidecar_commands(prog, data)}
            self.assertEqual(set(cmds), {"OpenList", "rqbit"})
            self.assertEqual(cmds["OpenList"][1], 5244)
            self.assertIn("--data", cmds["OpenList"][2])
            self.assertEqual(cmds["rqbit"][1], 3030)
            self.assertIn("127.0.0.1:3030", cmds["rqbit"][2])
            self.assertTrue(cmds["rqbit"][4])  # 待建目录清单非空

    def test_free_port_skips_occupied(self):
        import socket
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        s.bind(("127.0.0.1", 0))
        taken = s.getsockname()[1]
        try:
            got = self.launcher._free_port(taken)
            self.assertNotEqual(got, taken)
        finally:
            s.close()


class M3u8FfmpegResolverTest(unittest.TestCase):
    """m3u8 合并必须走统一 ffmpeg 解析（便携包 bin/ffmpeg.exe），不能写死 /usr/bin/ffmpeg。"""

    def test_m3u8_uses_bundled_resolver(self):
        src = open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                                "services", "m3u8_service.py"), encoding="utf-8").read()
        self.assertNotIn('"/usr/bin/ffmpeg"', src)
        self.assertIn("from services.thumb_common import ffmpeg_bin as _ffmpeg_tool", src)
        self.assertGreaterEqual(src.count("ffmpeg_bin = _ffmpeg_tool()"), 2)
        self.assertIn("未找到 ffmpeg", src)

    def test_package_guide_present(self):
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        guide = os.path.join(root, "packaging", "使用说明.txt")
        txt = open(guide, encoding="utf-8-sig").read()
        for kw in ("ffmpeg.exe", "ffprobe.exe", "抽帧", "重命名", "m3u8", "data"):
            self.assertIn(kw, txt)
        build = open(os.path.join(root, "packaging", "build_win_poc.ps1"),
                     encoding="utf-8-sig").read()
        self.assertIn("使用说明.txt", build)


class LauncherTrayTest(unittest.TestCase):
    """托盘退出入口 + 单实例（gtask_51eef4932f）：无控制台窗口下必须有能退出的路。"""

    @classmethod
    def setUpClass(cls):
        import importlib.util
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        cls.root = root
        spec = importlib.util.spec_from_file_location(
            "win_launcher_t", os.path.join(root, "packaging", "win_launcher.py"))
        cls.launcher = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cls.launcher)
        cls.tray_src = open(os.path.join(root, "packaging", "win_tray.py"), encoding="utf-8").read()
        cls.guide = open(os.path.join(root, "packaging", "使用说明.txt"), encoding="utf-8-sig").read()

    def test_tray_menu_items_present(self):
        self.assertIn("打开页面", self.tray_src)
        self.assertIn("退出", self.tray_src)
        self.assertIn('s.Shell_NotifyIconW(NIM_ADD', self.tray_src)

    def test_launcher_wires_tray_and_graceful_quit(self):
        src = open(os.path.join(self.root, "packaging", "win_launcher.py"), encoding="utf-8").read()
        for marker in ("_start_tray", "should_exit", "stop_sidecars(procs)",
                       "_running_instance_port", "_write_instance", "TGB_AUTOQUIT_SEC"):
            self.assertIn(marker, src)

    def test_single_instance_helper(self):
        with tempfile.TemporaryDirectory() as td:
            self.assertIsNone(self.launcher._running_instance_port(td))
            self.launcher._write_instance(td, 8123)
            with mock.patch.object(self.launcher, "_health_ok", return_value=True):
                self.assertEqual(self.launcher._running_instance_port(td), 8123)
            with mock.patch.object(self.launcher, "_health_ok", return_value=False):
                self.assertIsNone(self.launcher._running_instance_port(td))  # 过期文件不算
            self.launcher._clear_instance(td, 8123)
            with mock.patch.object(self.launcher, "_health_ok", return_value=True):
                self.assertIsNone(self.launcher._running_instance_port(td))

    def test_guide_exit_wording_fixed(self):
        self.assertIn("托盘", self.guide)
        self.assertIn("右键 → 退出", self.guide)
        self.assertNotIn("关掉托盘/命令行窗口即停止", self.guide)
