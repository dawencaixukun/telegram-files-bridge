# -*- coding: utf-8 -*-
"""④b 做种上传限速（A 案）：btUploadLimitMBps 配置/读回/backfill/rqbit.env/compose/launcher 守卫测试。"""
import asyncio
import json
import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import core  # noqa: F401
from core import state
_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _read(rel):
    with open(os.path.join(_ROOT, rel), encoding="utf-8") as fh:
        return fh.read()


class BtUploadLimitTest(unittest.TestCase):
    def setUp(self):
        from services import bt_service as bs
        self.bs = bs
        self.tmp = tempfile.mkdtemp(prefix="tgb-btlim-")
        self._orig_file = bs._BT_CONFIG_FILE
        self._orig_cfg = dict(bs._BT_CONFIG)
        self._orig_mode = state._UI_CONFIG.get("deployment_mode")
        bs._BT_CONFIG_FILE = os.path.join(self.tmp, ".bt_config.json")
        bs._BT_CONFIG = {}

    def tearDown(self):
        self.bs._BT_CONFIG_FILE = self._orig_file
        self.bs._BT_CONFIG = self._orig_cfg
        state._UI_CONFIG["deployment_mode"] = self._orig_mode

    def test_clean_accepts_missing_and_numbers(self):
        bs = self.bs
        self.assertIsNone(bs._bt_config_clean({})["btUploadLimitMBps"])
        self.assertEqual(bs._bt_config_clean({"btUploadLimitMBps": "5"})["btUploadLimitMBps"], 5.0)
        self.assertEqual(bs._bt_config_clean({"btUploadLimitMBps": -2})["btUploadLimitMBps"], 0.0)
        self.assertEqual(bs._bt_config_clean({"btUploadLimitMBps": "x"})["btUploadLimitMBps"], 0.0)

    def test_missing_key_backfilled_by_mode_and_persisted(self):
        bs = self.bs
        state._UI_CONFIG["deployment_mode"] = "nas"
        with open(bs._BT_CONFIG_FILE, "w", encoding="utf-8") as f:
            json.dump({"autoArchive": True, "keepHours": 12, "maxActive": 3, "maxQueue": 50, "trackers": []}, f)
        bs._BT_CONFIG = {}
        bs.bt_config_load()
        self.assertEqual(bs._BT_CONFIG["btUploadLimitMBps"], 2.0)
        on_disk = json.load(open(bs._BT_CONFIG_FILE, encoding="utf-8"))
        self.assertEqual(on_disk["btUploadLimitMBps"], 2.0)

        state._UI_CONFIG["deployment_mode"] = "vps"
        with open(bs._BT_CONFIG_FILE, "w", encoding="utf-8") as f:
            json.dump({"autoArchive": True}, f)
        bs._BT_CONFIG = {}
        bs.bt_config_load()
        self.assertEqual(bs._BT_CONFIG["btUploadLimitMBps"], 0.0)

    def test_explicit_zero_not_overwritten(self):
        bs = self.bs
        state._UI_CONFIG["deployment_mode"] = "nas"
        with open(bs._BT_CONFIG_FILE, "w", encoding="utf-8") as f:
            json.dump({"btUploadLimitMBps": 0}, f)
        bs._BT_CONFIG = {}
        bs.bt_config_load()
        self.assertEqual(bs._BT_CONFIG["btUploadLimitMBps"], 0.0)
        self.assertEqual(bs.bt_upload_limit_mbps(), 0.0)

    def test_status_reports_limit_and_effective_null(self):
        bs = self.bs
        state._UI_CONFIG["deployment_mode"] = "nas"
        with mock.patch.object(bs, "rqbit_available", return_value=False):
            st = asyncio.run(bs.bt_engine_status())
        self.assertEqual(st["uploadLimitMBps"], 2.0)
        self.assertIsNone(st["uploadLimitEffective"])
        self.assertEqual(st["config"]["btUploadLimitMBps"], 2.0)

    def test_save_syncs_rqbit_env_bps(self):
        bs = self.bs
        from core import paths
        env_path = paths.secrets("rqbit.env")
        dotenv_path = os.path.join(paths.root(), ".env")
        def _snap(p):
            return open(p, encoding="utf-8").read() if os.path.exists(p) else None
        old_env, old_dotenv = _snap(env_path), _snap(dotenv_path)
        os.makedirs(os.path.dirname(env_path), exist_ok=True)
        with open(env_path, "w", encoding="utf-8") as f:
            f.write("RQBIT_SOCKS_PROXY_URL=socks5://127.0.0.1:1080\n")
        with open(dotenv_path, "w", encoding="utf-8") as f:
            f.write("TGB_PORT=8000\n# 注释保持原样\nOTHER=1\n")
        try:
            bs.bt_config_save({"btUploadLimitMBps": 5})
            bps = str(5 * 1024 * 1024)
            lines = open(env_path, encoding="utf-8").read().splitlines()
            self.assertIn("RQBIT_RATELIMIT_UPLOAD=" + bps, lines)
            self.assertIn("RQBIT_SOCKS_PROXY_URL=socks5://127.0.0.1:1080", lines)
            dot = open(dotenv_path, encoding="utf-8").read().splitlines()
            self.assertIn("RQBIT_RATELIMIT_UPLOAD=" + bps, dot)
            self.assertIn("TGB_PORT=8000", dot)
            self.assertIn("# 注释保持原样", dot)
            self.assertIn("OTHER=1", dot)
            bs.bt_config_save({"btUploadLimitMBps": 0})
            dot = open(dotenv_path, encoding="utf-8").read().splitlines()
            self.assertEqual(sum(1 for x in dot if x.startswith("RQBIT_RATELIMIT_UPLOAD=")), 1)
            self.assertIn("RQBIT_RATELIMIT_UPLOAD=0", dot)
            lines = open(env_path, encoding="utf-8").read().splitlines()
            self.assertIn("RQBIT_RATELIMIT_UPLOAD=0", lines)
        finally:
            for pth, old in ((env_path, old_env), (dotenv_path, old_dotenv)):
                if old is None:
                    try:
                        os.remove(pth)
                    except OSError:
                        pass
                else:
                    with open(pth, "w", encoding="utf-8") as f:
                        f.write(old)



class ArchiveBackfillTest(unittest.TestCase):
    def test_missing_upload_limit_key_backfilled_by_mode(self):
        tmp = tempfile.mkdtemp(prefix="tgb-alim-")
        f = os.path.join(tmp, ".archive_config.json")
        orig_file = state._ARCHIVE_CONFIG_FILE
        orig_cfg = dict(state._ARCHIVE_CONFIG)
        orig_mode = state._UI_CONFIG.get("deployment_mode")
        try:
            state._ARCHIVE_CONFIG_FILE = f
            with open(f, "w", encoding="utf-8") as fh:
                json.dump({"autoArchive": False, "deleteLocal": False, "nasLocalFirstV1": True}, fh)
            state._ARCHIVE_CONFIG.clear()
            state._ARCHIVE_CONFIG.update(dict(orig_cfg))
            state._ARCHIVE_CONFIG["uploadLimitMBps"] = None
            state._ARCHIVE_CONFIG["autoArchive"] = False
            state._UI_CONFIG["deployment_mode"] = "nas"
            self.assertTrue(state._backfill_upload_limit_keys())
            self.assertEqual(state._ARCHIVE_CONFIG["uploadLimitMBps"], 2.0)
            self.assertEqual(json.load(open(f, encoding="utf-8"))["uploadLimitMBps"], 2.0)

            state._ARCHIVE_CONFIG["uploadLimitMBps"] = None
            state._ARCHIVE_CONFIG_FILE = os.path.join(tmp, "vps.json")
            state._UI_CONFIG["deployment_mode"] = "vps"
            self.assertTrue(state._backfill_upload_limit_keys())
            self.assertEqual(state._ARCHIVE_CONFIG["uploadLimitMBps"], 0.0)
            self.assertFalse(state._backfill_upload_limit_keys())
        finally:
            state._ARCHIVE_CONFIG_FILE = orig_file
            state._ARCHIVE_CONFIG.clear()
            state._ARCHIVE_CONFIG.update(orig_cfg)
            state._UI_CONFIG["deployment_mode"] = orig_mode


class BtLimitWiringTest(unittest.TestCase):
    def test_settings_has_bt_row(self):
        t = _read("templates/settings.html")
        self.assertIn("做种上传限速", t)
        self.assertIn("setBtLimit(5)", t)
        self.assertIn("btLimitHint()", t)
        self.assertIn("docker compose up -d rqbit", t)
        self.assertIn("复制命令", t)

    def test_compose_env(self):
        t = _read("docker-compose.yml")
        self.assertIn("RQBIT_RATELIMIT_UPLOAD=", t)

    def test_launcher_passes_ratelimit_when_configured(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location("win_launcher", os.path.join(_ROOT, "packaging", "win_launcher.py"))
        wl = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(wl)
        tmp = tempfile.mkdtemp(prefix="tgb-wl-")
        prog = os.path.join(tmp, "tgb")
        bin_dir = os.path.join(prog, "bin")
        data = os.path.join(prog, "data")
        os.makedirs(bin_dir, exist_ok=True)
        os.makedirs(os.path.join(data, "state"), exist_ok=True)
        open(os.path.join(bin_dir, "rqbit.exe"), "wb").close()
        cmds = wl.sidecar_commands(prog, data)
        args = [c for c in cmds if c[0] == "rqbit"][0][2]
        self.assertNotIn("--ratelimit-upload", args)
        with open(os.path.join(data, "state", ".bt_config.json"), "w", encoding="utf-8") as f:
            json.dump({"btUploadLimitMBps": 2}, f)
        args = [c for c in wl.sidecar_commands(prog, data) if c[0] == "rqbit"][0][2]
        i = args.index("--ratelimit-upload")
        self.assertEqual(args[i + 1], str(2 * 1024 * 1024))


if __name__ == "__main__":
    unittest.main()
