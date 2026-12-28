# -*- coding: utf-8 -*-
"""安静模式（pm-001）服务端状态测试：.ui_config.json 读写容错 + 模板服务端渲染 + 接口校验。"""
import asyncio
import json
import os
import re
import tempfile
import unittest

from core import state
from core.templates import templates
from starlette.requests import Request


def _mk_post(body: bytes) -> Request:
    scope = {
        "type": "http",
        "method": "POST",
        "path": "/api/ui/quiet-mask",
        "headers": [(b"content-type", b"application/json")],
        "query_string": b"",
    }

    async def receive():
        return {"type": "http.request", "body": body, "more_body": False}

    return Request(scope, receive)


class UiConfigStateTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="tgb-uiconf-")
        self.file = os.path.join(self.tmp, ".ui_config.json")
        self._orig_file = state._UI_CONFIG_FILE
        self._orig_val = state._UI_CONFIG.get("quiet_mask", False)
        state._UI_CONFIG_FILE = self.file
        state._UI_CONFIG["quiet_mask"] = False

    def tearDown(self):
        state._UI_CONFIG_FILE = self._orig_file
        state._UI_CONFIG["quiet_mask"] = self._orig_val

    def test_missing_defaults_false(self):
        state._UI_CONFIG["quiet_mask"] = True
        state._ui_config_load()
        self.assertFalse(state.quiet_mask_enabled())

    def test_save_and_load_roundtrip(self):
        state._UI_CONFIG["quiet_mask"] = True
        state._ui_config_save()
        with open(self.file, encoding="utf-8") as f:
            self.assertEqual(json.load(f), {
                "quiet_mask": True, "deployment_mode": "vps", "nas_data_dir": "",
                "data_dirs": [], "onboarding_done": False})
        # 无残留 tmp
        self.assertFalse([n for n in os.listdir(self.tmp) if ".tmp." in n])
        state._UI_CONFIG["quiet_mask"] = False
        state._ui_config_load()
        self.assertTrue(state.quiet_mask_enabled())

    def test_corrupt_file_treated_as_false(self):
        os.makedirs(self.tmp, exist_ok=True)
        with open(self.file, "w", encoding="utf-8") as f:
            f.write("{broken")
        state._UI_CONFIG["quiet_mask"] = True
        state._ui_config_load()
        self.assertFalse(state.quiet_mask_enabled())

    def test_wrong_types_treated_as_false(self):
        for payload in ({"quiet_mask": "yes"}, {"quiet_mask": 1}, {}, [], "x"):
            with open(self.file, "w", encoding="utf-8") as f:
                json.dump(payload, f)
            state._UI_CONFIG["quiet_mask"] = True
            state._ui_config_load()
            self.assertFalse(state.quiet_mask_enabled(), payload)


class UiConfigTemplateTest(unittest.TestCase):
    def setUp(self):
        self._orig_val = state._UI_CONFIG.get("quiet_mask", False)

    def tearDown(self):
        state._UI_CONFIG["quiet_mask"] = self._orig_val

    def _render(self, masked: bool) -> str:
        state._UI_CONFIG["quiet_mask"] = masked
        tpl = templates.env.get_template("tasks.html")
        return tpl.render(request=None, alerts=[], alert_count=0,
                          session_state="ok", tasks=[])

    def test_server_renders_mask_on_and_title(self):
        html = self._render(True)
        tag = re.search(r"<html[^>]*>", html).group(0)
        self.assertIn('class="mask-on"', tag)
        self.assertIn('data-quiet-mask="1"', tag)
        self.assertIn("<title>tgb</title>", html)
        self.assertIn('id="ic-eye-off"', html)

    def test_server_renders_unmasked(self):
        html = self._render(False)
        tag = re.search(r"<html[^>]*>", html).group(0)
        self.assertNotIn("mask-on", tag)
        self.assertIn('data-quiet-mask="0"', tag)
        self.assertIn("<title>任务队列 · TG 归档台</title>", html)


class UiConfigEndpointTest(unittest.TestCase):
    def setUp(self):
        from routers import system as sys_router
        self._mod = sys_router
        self.tmp = tempfile.mkdtemp(prefix="tgb-uiapi-")
        self.file = os.path.join(self.tmp, ".ui_config.json")
        self._orig_file = state._UI_CONFIG_FILE
        self._orig_val = state._UI_CONFIG.get("quiet_mask", False)
        state._UI_CONFIG_FILE = self.file

    def tearDown(self):
        state._UI_CONFIG_FILE = self._orig_file
        state._UI_CONFIG["quiet_mask"] = self._orig_val

    def test_post_persists(self):
        resp = asyncio.run(self._mod.api_ui_quiet_mask_set(
            _mk_post(json.dumps({"quiet_mask": True}).encode())))
        self.assertEqual(resp["quiet_mask"], True)
        with open(self.file, encoding="utf-8") as f:
            self.assertEqual(json.load(f), {
                "quiet_mask": True, "deployment_mode": "vps", "nas_data_dir": "",
                "data_dirs": [], "onboarding_done": False})
        resp = asyncio.run(self._mod.api_ui_quiet_mask_set(
            _mk_post(json.dumps({"quiet_mask": False}).encode())))
        self.assertEqual(resp["quiet_mask"], False)

    def test_post_rejects_non_bool(self):
        for body in (b"{broken", json.dumps({"quiet_mask": "true"}).encode(),
                     json.dumps({}).encode()):
            resp = asyncio.run(self._mod.api_ui_quiet_mask_set(_mk_post(body)))
            self.assertEqual(resp.status_code, 400)
            self.assertFalse(os.path.exists(self.file))


if __name__ == "__main__":
    unittest.main()


class DeploymentModeTest(unittest.TestCase):
    """部署形态（vps/nas）持久化与校验 — gtask_0d47846961 底座。"""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="tgb-depmode-")
        self.file = os.path.join(self.tmp, ".ui_config.json")
        self._orig_file = state._UI_CONFIG_FILE
        self._orig_cfg = dict(state._UI_CONFIG)
        state._UI_CONFIG_FILE = self.file
        state._UI_CONFIG.update({"deployment_mode": "vps", "nas_data_dir": ""})

    def tearDown(self):
        state._UI_CONFIG_FILE = self._orig_file
        state._UI_CONFIG.clear()
        state._UI_CONFIG.update(self._orig_cfg)

    def test_default_is_vps(self):
        state._UI_CONFIG["deployment_mode"] = "garbage"
        self.assertEqual(state.deployment_mode(), "vps")

    def test_set_nas_persists_roundtrip(self):
        state.set_deployment_mode("nas", "/vol1/docker/tgb")
        self.assertEqual(state.deployment_mode(), "nas")
        self.assertEqual(state.nas_data_dir(), "/vol1/docker/tgb")
        state._UI_CONFIG.update({"deployment_mode": "vps", "nas_data_dir": ""})
        state._ui_config_load()
        self.assertEqual(state.deployment_mode(), "nas")
        self.assertEqual(state.nas_data_dir(), "/vol1/docker/tgb")

    def test_invalid_mode_rejected(self):
        with self.assertRaises(ValueError):
            state.set_deployment_mode("mac")

    def test_old_config_without_mode_defaults_vps(self):
        with open(self.file, "w", encoding="utf-8") as f:
            json.dump({"quiet_mask": True}, f)
        state._UI_CONFIG["deployment_mode"] = "nas"
        state._ui_config_load()
        self.assertEqual(state.deployment_mode(), "vps")


class DeploymentModeKeepDirTest(unittest.TestCase):
    """顶栏切换只带 mode 时不能把 nas_data_dir 清空（evaluator 2026-12-28 复验发现）。"""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="tgb-depkeep-")
        self._orig_file = state._UI_CONFIG_FILE
        self._orig_cfg = dict(state._UI_CONFIG)
        state._UI_CONFIG_FILE = os.path.join(self.tmp, ".ui_config.json")
        state._UI_CONFIG.update({"deployment_mode": "nas", "nas_data_dir": "/vol1/docker/tgb"})

    def tearDown(self):
        state._UI_CONFIG_FILE = self._orig_file
        state._UI_CONFIG.clear()
        state._UI_CONFIG.update(self._orig_cfg)

    def test_mode_switch_without_datadir_keeps_nas_dir(self):
        state.set_deployment_mode("vps")
        self.assertEqual(state.deployment_mode(), "vps")
        self.assertEqual(state.nas_data_dir(), "/vol1/docker/tgb")
        state.set_deployment_mode("nas")
        self.assertEqual(state.nas_data_dir(), "/vol1/docker/tgb")

    def test_explicit_empty_clears(self):
        state.set_deployment_mode("nas", "")
        self.assertEqual(state.nas_data_dir(), "")
