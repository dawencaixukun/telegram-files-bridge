# -*- coding: utf-8 -*-
"""NAS 本地优先（spec-nas-local-first）: 默认值按部署形态分叉 + 一次性收敛 + uploadToCloud 总开关。"""
import asyncio
import json
import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core import state


def _mk_post(body: bytes, path: str = "/x"):
    from starlette.requests import Request
    scope = {"type": "http", "method": "POST", "path": path,
             "headers": [(b"content-type", b"application/json")], "query_string": b""}

    async def receive():
        return {"type": "http.request", "body": body, "more_body": False}
    return Request(scope, receive)


class _Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="tgb-naslf-")
        self.file = os.path.join(self.tmp, ".archive_config.json")
        self._orig_file = state._ARCHIVE_CONFIG_FILE
        self._orig_on_disk = state._ARCHIVE_CONFIG_ON_DISK
        self._orig_mode = state._UI_CONFIG.get("deployment_mode")
        self._orig_cfg = dict(state._ARCHIVE_CONFIG)
        state._ARCHIVE_CONFIG_FILE = self.file
        state._ARCHIVE_CONFIG_ON_DISK = False
        state._ARCHIVE_CONFIG.update({
            "autoArchive": True, "deleteLocal": False, "uploadToCloud": None,
            "defaultDir": "", "nasLocalFirstV1": False, "nasLocalFirstPrompt": False,
        })

    def tearDown(self):
        state._ARCHIVE_CONFIG_FILE = self._orig_file
        state._ARCHIVE_CONFIG_ON_DISK = self._orig_on_disk
        state._ARCHIVE_CONFIG.clear()
        state._ARCHIVE_CONFIG.update(self._orig_cfg)
        state._UI_CONFIG["deployment_mode"] = self._orig_mode

    def _mode(self, m):
        state._UI_CONFIG["deployment_mode"] = m


class UploadToCloudGateTest(_Base):
    def test_vps_default_true(self):
        self._mode("vps")
        self.assertIsNone(state._ARCHIVE_CONFIG.get("uploadToCloud"))
        self.assertTrue(state.upload_to_cloud_enabled())

    def test_nas_default_false(self):
        self._mode("nas")
        self.assertFalse(state.upload_to_cloud_enabled())

    def test_explicit_value_wins(self):
        self._mode("nas")
        state._ARCHIVE_CONFIG["uploadToCloud"] = True
        self.assertTrue(state.upload_to_cloud_enabled())
        self._mode("vps")
        state._ARCHIVE_CONFIG["uploadToCloud"] = False
        self.assertFalse(state.upload_to_cloud_enabled())

    def test_public_config_exposes_fields(self):
        self._mode("nas")
        pub = state._archive_config_public()
        self.assertIs(pub["uploadToCloud"], False)
        self.assertEqual(pub["deploymentMode"], "nas")
        self.assertIs(pub["nasLocalFirstPrompt"], False)
        self._mode("vps")
        pub = state._archive_config_public()
        self.assertIs(pub["uploadToCloud"], True)
        self.assertEqual(pub["deploymentMode"], "vps")


class NasLocalFirstMigrationTest(_Base):
    def _write(self, d):
        with open(self.file, "w", encoding="utf-8") as f:
            json.dump(d, f)

    def test_fresh_nas_turns_everything_off_without_prompt(self):
        self._mode("nas")
        with mock.patch.object(state, "_archive_config_save", wraps=state._archive_config_save) as sp:
            self.assertTrue(state._nas_local_first_migrate())
            self.assertTrue(sp.called)
        self.assertFalse(state._ARCHIVE_CONFIG["autoArchive"])
        self.assertFalse(state._ARCHIVE_CONFIG["deleteLocal"])
        self.assertIs(state._ARCHIVE_CONFIG["uploadToCloud"], False)
        self.assertTrue(state._ARCHIVE_CONFIG["nasLocalFirstV1"])
        self.assertFalse(state._ARCHIVE_CONFIG["nasLocalFirstPrompt"])
        on_disk = json.load(open(self.file, encoding="utf-8"))
        self.assertFalse(on_disk["autoArchive"])
        self.assertTrue(on_disk["nasLocalFirstV1"])

    def test_legacy_nas_on_converges_and_prompts(self):
        self._write({"autoArchive": True, "deleteLocal": True, "defaultDir": "/onedrive/yello"})
        state._archive_config_load()
        self.assertTrue(state._ARCHIVE_CONFIG_ON_DISK)
        self._mode("nas")
        self.assertTrue(state._nas_local_first_migrate())
        self.assertFalse(state._ARCHIVE_CONFIG["autoArchive"])
        self.assertFalse(state._ARCHIVE_CONFIG["deleteLocal"])
        self.assertFalse(state._ARCHIVE_CONFIG["uploadToCloud"])
        self.assertTrue(state._ARCHIVE_CONFIG["nasLocalFirstPrompt"])
        self.assertEqual(state._ARCHIVE_CONFIG["defaultDir"], "/onedrive/yello")

    def test_legacy_nas_already_off_no_prompt(self):
        self._write({"autoArchive": False, "deleteLocal": False})
        state._archive_config_load()
        self._mode("nas")
        self.assertTrue(state._nas_local_first_migrate())
        self.assertFalse(state._ARCHIVE_CONFIG["nasLocalFirstPrompt"])

    def test_runs_only_once_user_value_not_overwritten(self):
        self._write({"autoArchive": True, "deleteLocal": True})
        state._archive_config_load()
        self._mode("nas")
        self.assertTrue(state._nas_local_first_migrate())
        state._ARCHIVE_CONFIG["deleteLocal"] = True
        state._archive_config_save()
        state._ARCHIVE_CONFIG.update({"autoArchive": True, "deleteLocal": False,
                                      "uploadToCloud": None, "nasLocalFirstV1": False,
                                      "nasLocalFirstPrompt": False})
        state._ARCHIVE_CONFIG_ON_DISK = False
        state._archive_config_load()
        self.assertFalse(state._nas_local_first_migrate())
        self.assertTrue(state._ARCHIVE_CONFIG["deleteLocal"])
        self.assertFalse(state._ARCHIVE_CONFIG["autoArchive"])
        self.assertIs(state._ARCHIVE_CONFIG["uploadToCloud"], False)

    def test_vps_never_touched(self):
        self._write({"autoArchive": True, "deleteLocal": True})
        state._archive_config_load()
        self._mode("vps")
        before = open(self.file, encoding="utf-8").read()
        self.assertFalse(state._nas_local_first_migrate())
        self.assertTrue(state._ARCHIVE_CONFIG["autoArchive"])
        self.assertTrue(state._ARCHIVE_CONFIG["deleteLocal"])
        self.assertIsNone(state._ARCHIVE_CONFIG["uploadToCloud"])
        self.assertEqual(open(self.file, encoding="utf-8").read(), before)

    def test_set_deployment_mode_nas_converges_immediately(self):
        """首次 /init 选 NAS（或运行期切到 NAS）立刻收敛，不用等重启。"""
        self._orig_ui_file = state._UI_CONFIG_FILE
        state._UI_CONFIG_FILE = os.path.join(self.tmp, ".ui_config.json")
        try:
            state._UI_CONFIG["deployment_mode"] = "vps"
            self.assertTrue(state._ARCHIVE_CONFIG["autoArchive"])
            state.set_deployment_mode("nas", "/vol1/docker/tgb")
            self.assertFalse(state._ARCHIVE_CONFIG["autoArchive"])
            self.assertFalse(state._ARCHIVE_CONFIG["deleteLocal"])
            self.assertIs(state._ARCHIVE_CONFIG["uploadToCloud"], False)
            self.assertTrue(state._ARCHIVE_CONFIG["nasLocalFirstV1"])
            self.assertFalse(state._ARCHIVE_CONFIG["nasLocalFirstPrompt"])  # 全新装不提示
            # 手动重开后，再切一次模式也不会被覆盖
            state._ARCHIVE_CONFIG["uploadToCloud"] = True
            state.set_deployment_mode("vps", "")
            state.set_deployment_mode("nas", "/vol1/docker/tgb")
            self.assertIs(state._ARCHIVE_CONFIG["uploadToCloud"], True)
        finally:
            state._UI_CONFIG_FILE = self._orig_ui_file

    def test_dismiss_prompt_persists(self):
        state._ARCHIVE_CONFIG["nasLocalFirstPrompt"] = True
        state._archive_config_save()
        state.dismiss_nas_local_first_prompt()
        self.assertFalse(state._ARCHIVE_CONFIG["nasLocalFirstPrompt"])
        self.assertFalse(json.load(open(self.file, encoding="utf-8"))["nasLocalFirstPrompt"])


class SweepGateTest(_Base):
    def _rule(self):
        return {"id": "r1", "enabled": True, "chatId": 1, "telegramId": 1,
                "dirTemplate": "/x", "deleteLocal": False}

    def test_sweep_skipped_when_upload_off(self):
        from services import archive_service as asvc
        self._mode("nas")
        state._ARCHIVE_CONFIG["uploadToCloud"] = False
        with mock.patch.object(asvc, "_SUB_RULES", {"r1": self._rule()}), \
             mock.patch.object(asvc, "_openlist_ready", new=mock.AsyncMock(return_value=True)), \
             mock.patch("services.task_service.tasks_all", new=mock.AsyncMock(return_value=[])) as ta:
            n = asyncio.run(asvc._auto_archive_sweep_impl())
        self.assertEqual(n, 0)
        self.assertFalse(ta.called)

    def test_sweep_runs_when_upload_on(self):
        from services import archive_service as asvc
        self._mode("nas")
        state._ARCHIVE_CONFIG["uploadToCloud"] = True
        with mock.patch.object(asvc, "_SUB_RULES", {"r1": self._rule()}), \
             mock.patch.object(asvc, "_openlist_ready", new=mock.AsyncMock(return_value=True)), \
             mock.patch("services.task_service.tasks_all", new=mock.AsyncMock(return_value=[])) as ta:
            n = asyncio.run(asvc._auto_archive_sweep_impl())
        self.assertEqual(n, 0)
        self.assertTrue(ta.called)


class ArchiveConfigApiTest(_Base):
    def test_post_upload_to_cloud_persists(self):
        from routers import archive as archive_router
        self._mode("nas")
        state._ARCHIVE_CONFIG["uploadToCloud"] = False
        state._ARCHIVE_CONFIG["autoArchive"] = False
        body = json.dumps({"autoArchive": False, "defaultDir": "", "deleteLocal": False,
                           "uploadToCloud": True}).encode()
        with mock.patch.object(archive_router, "_archive_config_save", side_effect=lambda: None):
            resp = asyncio.run(archive_router.archive_config_post(_mk_post(body)))
        self.assertTrue(resp["ok"])
        self.assertTrue(state._ARCHIVE_CONFIG["uploadToCloud"])
        self.assertTrue(resp["config"]["uploadToCloud"])

    def test_post_without_key_keeps_value(self):
        from routers import archive as archive_router
        self._mode("nas")
        state._ARCHIVE_CONFIG["uploadToCloud"] = False
        state._ARCHIVE_CONFIG["autoArchive"] = False
        body = json.dumps({"autoArchive": False, "defaultDir": "", "deleteLocal": False}).encode()
        with mock.patch.object(archive_router, "_archive_config_save", side_effect=lambda: None):
            resp = asyncio.run(archive_router.archive_config_post(_mk_post(body)))
        self.assertTrue(resp["ok"])
        self.assertFalse(state._ARCHIVE_CONFIG["uploadToCloud"])

    def test_dismiss_endpoint(self):
        from routers import archive as archive_router
        state._ARCHIVE_CONFIG["nasLocalFirstPrompt"] = True
        with mock.patch.object(archive_router, "_archive_config_save", side_effect=lambda: None):
            resp = asyncio.run(archive_router.archive_nas_local_first_dismiss())
        self.assertTrue(resp["ok"])
        self.assertFalse(resp["config"]["nasLocalFirstPrompt"])


class SubscriptionDeleteLocalDefaultTest(_Base):
    def _add_rule(self, mode, body_extra=None):
        from routers import subscriptions as subr
        self._mode(mode)
        body = {"telegramId": 1, "chatId": 2, "dirTemplate": "/onedrive/{chat_title}"}
        if body_extra:
            body.update(body_extra)
        req = _mk_post(json.dumps(body).encode())
        hit = {"title": "测试频道", "chatId": 2, "telegramId": 1}

        async def fake_sources():
            return []
        with mock.patch.object(subr, "_sub_validate_chat", return_value=hit), \
             mock.patch.object(subr, "chat_sources", new=fake_sources), \
             mock.patch.object(subr, "_subs_save", side_effect=lambda: None), \
             mock.patch.object(subr, "_render_dir_template", return_value="/onedrive/测试频道"), \
             mock.patch.object(subr.asyncio, "create_task", side_effect=lambda c: c.close()):
            resp = asyncio.run(subr.api_subscriptions_add(req))
        self.assertTrue(resp.get("ok"), resp)
        return resp["rule"]

    def tearDown(self):
        super().tearDown()
        from core.state import _SUB_RULES
        _SUB_RULES.clear()

    def test_nas_new_rule_default_false(self):
        rule = self._add_rule("nas")
        self.assertFalse(rule["deleteLocal"])

    def test_nas_new_rule_explicit_true_honored(self):
        rule = self._add_rule("nas", {"deleteLocal": True})
        self.assertTrue(rule["deleteLocal"])

    def test_vps_new_rule_default_true(self):
        rule = self._add_rule("vps")
        self.assertTrue(rule["deleteLocal"])


class TemplateWiringTest(unittest.TestCase):
    _ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

    def _read(self, rel):
        with open(os.path.join(self._ROOT, rel), encoding="utf-8") as fh:
            return fh.read()

    def test_submit_fold_row_and_title(self):
        t = self._read("templates/submit.html")
        self.assertIn("上传到网盘：关闭 · 下载完留在本地", t)
        self.assertIn('href="/settings#archive"', t)
        self.assertIn("{{ '下载配置' if deployment_mode() == 'nas' else '下载与归档配置' }}", t)
        self.assertIn("archiveCfg.deploymentMode === 'nas' && !archiveCfg.uploadToCloud", t)
        self.assertIn("归档成功后会删掉本地文件，只留网盘副本", t)
        self.assertIn("submitSaveLoc", t)

    def test_settings_upload_switch_and_prompt(self):
        t = self._read("templates/settings.html")
        self.assertIn('id="archive"', t)
        self.assertIn("上传到网盘", t)
        self.assertIn("NAS 默认：只保存到本地", t)
        self.assertIn("已按 NAS 本地优先关闭自动上传和删除本地（之前是开启的）。旧文件没动，需要时可在下面再打开。", t)
        self.assertIn("本地这份会被删掉，只留网盘副本。", t)
        self.assertIn("确认开启", t)

    def test_js_handlers(self):
        t = self._read("static/js/app.js")
        self.assertIn("onDeleteLocalChange", t)
        self.assertIn("/archive/nas-local-first/dismiss", t)

    def test_settings_archive_deeplink_switches_to_downloads_tab(self):
        """提交页折叠条 → /settings#archive：hash 是卡片名，必须先切到 downloads 分类再定位卡片。"""
        t = self._read("templates/settings.html")
        self.assertIn("h !== 'vision-model' && h !== 'archive'", t)
        self.assertIn("activate('downloads', false)", t)
        self.assertIn("revealDeepCard('archive')", t)
        self.assertIn("activate('naming', false)", t)  # 视觉模型深链原样保留
        # #archive 卡片确实在 downloads 面板里，且不是某个分类 key
        panel = t[t.index('data-set-panel="downloads"'):t.index('data-set-panel="naming"')]
        self.assertIn('id="archive"', panel)
        self.assertNotIn('data-set-tab="archive"', t)


class InlineScriptSyntaxTest(unittest.TestCase):
    """页面内联 <script> 的语法必须能被 JS 引擎解析（d132b14 曾把 settings.html 的脚本写坏，
    单测只查字符串没发现，整段脚本被浏览器拒绝执行）。node 不在时跳过。"""
    _ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

    def test_inline_scripts_parse(self):
        import re
        import shutil
        import subprocess
        node = shutil.which("node")
        if not node:
            self.skipTest("node not available")
        for rel in ("templates/settings.html", "templates/submit.html", "templates/rename.html"):
            html = open(os.path.join(self._ROOT, rel), encoding="utf-8").read()
            for i, sc in enumerate(re.findall(r"<script[^>]*>(.*?)</script>", html, re.S)):
                if not sc.strip():
                    continue
                sc2 = re.sub(r"\{\{.*?\}\}", "0", sc, flags=re.S)
                sc2 = re.sub(r"\{%.*?%\}", "", sc2, flags=re.S)
                fd, tmp = tempfile.mkstemp(suffix=".js")
                try:
                    with os.fdopen(fd, "w", encoding="utf-8") as f:
                        f.write(sc2)
                    r = subprocess.run([node, "--check", tmp], capture_output=True, text=True)
                finally:
                    os.unlink(tmp)
                self.assertEqual(r.returncode, 0, "%s script #%d 语法错误: %s" % (rel, i, r.stderr[:300]))


if __name__ == "__main__":
    unittest.main()
