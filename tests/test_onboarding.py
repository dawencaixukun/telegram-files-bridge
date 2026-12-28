# -*- coding: utf-8 -*-
"""初始化引导（第二段，gtask_aa38a05a56）测试：onboarding_done 状态 + 引导页渲染 + 完成落盘。"""
import asyncio
import json
import os
import tempfile
import unittest

from core import state
from core.templates import templates
from starlette.requests import Request


class OnboardingStateTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="tgb-onboard-")
        self.file = os.path.join(self.tmp, ".ui_config.json")
        self._orig_file = state._UI_CONFIG_FILE
        self._orig_cfg = dict(state._UI_CONFIG)
        state._UI_CONFIG_FILE = self.file
        state._UI_CONFIG.update({"deployment_mode": "vps", "nas_data_dir": "", "onboarding_done": False})

    def tearDown(self):
        state._UI_CONFIG_FILE = self._orig_file
        state._UI_CONFIG.clear()
        state._UI_CONFIG.update(self._orig_cfg)

    def test_default_is_false(self):
        state._UI_CONFIG["onboarding_done"] = True
        state._ui_config_load()  # 文件不存在 → 回到默认 False
        self.assertFalse(state.onboarding_done())

    def test_set_done_persists_roundtrip(self):
        state.set_onboarding_done(True)
        with open(self.file, encoding="utf-8") as f:
            self.assertTrue(json.load(f).get("onboarding_done"))
        state._UI_CONFIG["onboarding_done"] = False
        state._ui_config_load()
        self.assertTrue(state.onboarding_done())
        state.set_onboarding_done(False)
        state._UI_CONFIG["onboarding_done"] = True
        state._ui_config_load()
        self.assertFalse(state.onboarding_done())

    def test_old_config_without_flag_is_false(self):
        with open(self.file, "w", encoding="utf-8") as f:
            json.dump({"quiet_mask": True, "deployment_mode": "nas"}, f)
        state._UI_CONFIG["onboarding_done"] = True
        state._ui_config_load()
        self.assertFalse(state.onboarding_done())
        self.assertEqual(state.deployment_mode(), "nas")


class OnboardingTemplateTest(unittest.TestCase):
    def _render(self, **kw):
        base = dict(request=None, mode="vps", nas_dir="", tg_creds_saved=False,
                    openlist_saved=False, done=False)
        base.update(kw)
        return templates.env.get_template("onboarding.html").render(**base)

    def test_vps_render(self):
        html = self._render(mode="vps")
        self.assertIn("VPS 服务器版", html)
        self.assertIn("初始化引导", html)
        self.assertIn("id=\"obApiId\"", html)
        self.assertIn("id=\"obApiHash\"", html)
        self.assertIn("跳过，之后在设置里配置", html)

    def test_nas_render_shows_mode_and_data_dir(self):
        html = self._render(mode="nas", nas_dir="/vol1/docker/tgb")
        self.assertIn("NAS 本地版", html)
        self.assertIn("/vol1/docker/tgb", html)
        self.assertIn("网盘归档是可选项", html)
        self.assertNotIn("VPS 服务器版", html)

    def test_configured_states(self):
        html = self._render(tg_creds_saved=True, openlist_saved=True)
        self.assertIn("已配置", html)
        html2 = self._render(tg_creds_saved=False, openlist_saved=False)
        self.assertIn("未配置", html2)

    def test_done_banner(self):
        self.assertIn("已经走过一次初始化引导", self._render(done=True))
        self.assertNotIn("已经走过一次初始化引导", self._render(done=False))


def _mk_get(path: str) -> Request:
    return Request({"type": "http", "method": "GET", "path": path,
                    "headers": [], "query_string": b""})


class OnboardingRouteTest(unittest.TestCase):
    def setUp(self):
        from routers import auth as auth_router
        self.mod = auth_router
        self.tmp = tempfile.mkdtemp(prefix="tgb-onboard-route-")
        self.file = os.path.join(self.tmp, ".ui_config.json")
        self._orig_file = state._UI_CONFIG_FILE
        self._orig_cfg = dict(state._UI_CONFIG)
        state._UI_CONFIG_FILE = self.file
        state._UI_CONFIG.update({"deployment_mode": "nas", "nas_data_dir": "/vol1/docker/tgb",
                                 "onboarding_done": False})

    def tearDown(self):
        state._UI_CONFIG_FILE = self._orig_file
        state._UI_CONFIG.clear()
        state._UI_CONFIG.update(self._orig_cfg)

    def test_get_onboarding_renders_page(self):
        resp = asyncio.run(self.mod.onboarding(_mk_get("/onboarding")))
        self.assertEqual(resp.status_code, 200)
        body = resp.body.decode("utf-8")
        self.assertIn("初始化引导", body)
        self.assertIn("NAS 本地版", body)
        self.assertIn("/vol1/docker/tgb", body)

    def test_complete_sets_flag(self):
        r = asyncio.run(self.mod.onboarding_complete())
        self.assertTrue(r.get("ok"))
        self.assertTrue(state.onboarding_done())
        with open(self.file, encoding="utf-8") as f:
            self.assertTrue(json.load(f).get("onboarding_done"))

    def test_onboarding_state_persists_deployment_mode(self):
        self.assertEqual(state.deployment_mode(), "nas")
        self.assertEqual(state.nas_data_dir(), "/vol1/docker/tgb")


if __name__ == "__main__":
    unittest.main()
