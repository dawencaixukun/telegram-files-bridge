# -*- coding: utf-8 -*-
"""重命名页三处体验修整 + 归档上传限速（docs/spec-rename-ux-and-upload-limit.md）守卫测试。"""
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
_ENV = sys.modules["core.templates"].templates.env


def _read(rel):
    with open(os.path.join(_ROOT, rel), encoding="utf-8") as fh:
        return fh.read()


class UploadLimitTest(unittest.TestCase):
    def setUp(self):
        self._orig_cfg = dict(state._ARCHIVE_CONFIG)
        self._orig_mode = state._UI_CONFIG.get("deployment_mode")
        self._orig_file = state._ARCHIVE_CONFIG_FILE
        state._ARCHIVE_CONFIG["uploadLimitMBps"] = None

    def tearDown(self):
        state._ARCHIVE_CONFIG.clear()
        state._ARCHIVE_CONFIG.update(self._orig_cfg)
        state._UI_CONFIG["deployment_mode"] = self._orig_mode
        state._ARCHIVE_CONFIG_FILE = self._orig_file
        from services import openlist_service as osvc
        osvc._UPLOAD_THROTTLE_STATE["last"] = 0.0
        osvc._UPLOAD_THROTTLE_STATE["tokens"] = 0.0

    def test_defaults_by_mode(self):
        state._UI_CONFIG["deployment_mode"] = "nas"
        self.assertEqual(state.upload_limit_mbps(), 2.0)
        state._UI_CONFIG["deployment_mode"] = "vps"
        self.assertEqual(state.upload_limit_mbps(), 0.0)

    def test_explicit_value_wins_including_zero(self):
        state._UI_CONFIG["deployment_mode"] = "nas"
        state._ARCHIVE_CONFIG["uploadLimitMBps"] = 0
        self.assertEqual(state.upload_limit_mbps(), 0.0)   # 手动设不限不被改回
        state._ARCHIVE_CONFIG["uploadLimitMBps"] = 5
        self.assertEqual(state.upload_limit_mbps(), 5.0)
        state._ARCHIVE_CONFIG["uploadLimitMBps"] = -3
        self.assertEqual(state.upload_limit_mbps(), 0.0)
        state._ARCHIVE_CONFIG["uploadLimitMBps"] = "abc"
        self.assertEqual(state.upload_limit_mbps(), 0.0)

    def test_public_config_exposes_limit(self):
        state._UI_CONFIG["deployment_mode"] = "nas"
        self.assertEqual(state._archive_config_public()["uploadLimitMBps"], 2.0)
        state._ARCHIVE_CONFIG["uploadLimitMBps"] = 10
        self.assertEqual(state._archive_config_public()["uploadLimitMBps"], 10.0)

    def test_post_parses_and_clamps(self):
        from routers import archive as ar
        state._UI_CONFIG["deployment_mode"] = "nas"
        state._ARCHIVE_CONFIG["autoArchive"] = False
        self._tmp = tempfile.mkdtemp(prefix="tgb-ul-")
        state._ARCHIVE_CONFIG_FILE = os.path.join(self._tmp, ".archive_config.json")

        def _post(body):
            from starlette.requests import Request
            raw = json.dumps(body).encode()
            scope = {"type": "http", "method": "POST", "path": "/archive/config",
                     "headers": [(b"content-type", b"application/json")], "query_string": b""}

            async def receive():
                return {"type": "http.request", "body": raw, "more_body": False}
            return asyncio.run(ar.archive_config_post(Request(scope, receive)))

        r = _post({"autoArchive": False, "defaultDir": "", "deleteLocal": False, "uploadLimitMBps": 5})
        self.assertTrue(r["ok"])
        self.assertEqual(state._ARCHIVE_CONFIG["uploadLimitMBps"], 5.0)
        self.assertEqual(r["config"]["uploadLimitMBps"], 5.0)
        _post({"autoArchive": False, "defaultDir": "", "deleteLocal": False, "uploadLimitMBps": -1})
        self.assertEqual(state._ARCHIVE_CONFIG["uploadLimitMBps"], 0.0)
        _post({"autoArchive": False, "defaultDir": "", "deleteLocal": False, "uploadLimitMBps": "x"})
        self.assertEqual(state._ARCHIVE_CONFIG["uploadLimitMBps"], 0.0)

    def test_throttle_zero_never_sleeps(self):
        from services import openlist_service as osvc
        state._UI_CONFIG["deployment_mode"] = "vps"
        state._ARCHIVE_CONFIG["uploadLimitMBps"] = 0
        slept = []

        async def fake_sleep(sec):
            slept.append(sec)

        with mock.patch.object(osvc.asyncio, "sleep", side_effect=fake_sleep):
            asyncio.run(osvc._upload_throttle(4 << 20))
        self.assertEqual(slept, [])

    def test_throttle_limits_shared_bucket(self):
        from services import openlist_service as osvc
        state._UI_CONFIG["deployment_mode"] = "nas"
        state._ARCHIVE_CONFIG["uploadLimitMBps"] = 1  # 1 MB/s
        slept = []

        async def fake_sleep(sec):
            slept.append(sec)

        async def run():
            await osvc._upload_throttle(4 << 20)   # 第一块：桶里初始 burst=4MB，不睡
            await osvc._upload_throttle(4 << 20)   # 第二块：额度不够，要等 4MB / 1MBps = 4s
            await osvc._upload_throttle(1 << 20)   # 第三块：再等 1s

        with mock.patch.object(osvc.asyncio, "sleep", side_effect=fake_sleep):
            asyncio.run(run())
        self.assertEqual(slept[0] >= 3.9, True, slept)
        self.assertAlmostEqual(sum(slept), 5.0, delta=0.3)


class RenameUxTemplateTest(unittest.TestCase):
    _CTX = dict(request=None, active_nav="rename", active_page="", alerts=[], alert_count=0,
                tg_state="ok", tg_label="ok", tg_sub="", session_state="ok", session_label="x",
                running_count=0, local_unarchived=0, isolated_count=0, now_fmt="now")

    def setUp(self):
        self._orig_mode = state._UI_CONFIG.get("deployment_mode")

    def tearDown(self):
        state._UI_CONFIG["deployment_mode"] = self._orig_mode

    def _render(self, mode):
        state._UI_CONFIG["deployment_mode"] = mode
        return _ENV.get_template("rename.html").render(**self._CTX)

    def test_placeholder_single_line(self):
        # 图二编辑器 §12 后只在设置页（rename 页整块删）；说明行在字段头下、无旧 textarea
        t = _read("templates/settings.html")
        self.assertNotIn('id="vm-name-spec"', t)
        self.assertNotIn("一行一个模板，如：", t)
        self.assertIn("命名规格模板", t)
        self.assertIn("留空 = 使用内置乱码判定规则；一行一个模板，可写多个，符合任意一个就跳过，全不符才判异类交给 AI。", t)
        self.assertIn("支持字符原样匹配（含固定前缀、分隔符）", t)

    def test_chip_inserts_at_cursor(self):
        # 图二：只剩 {作者}/{描述} token chip，插入走 insertToken（光标处替换选区，mousedown 防抢焦点）
        t = _read("templates/settings.html")
        self.assertIn("点击插入占位符：", t)
        self.assertIn("insertToken", t)
        self.assertIn("@mousedown.prevent", t)
        self.assertIn("setSelectionRange(caret, caret)", t)   # 光标处插入，不是整串覆盖
        self.assertIn("ns-insert-bar", t)

    def test_static_process_line(self):
        t = _read("templates/rename.html")
        self.assertIn("处理流程：", t)
        self.assertIn("rn-mode-line", t)
        self.assertIn("乱码编码修复 → 抽 4 帧拼图拟名 → 逐个确认（不删文件）", t)
        # 旧的带 ✓ 假按钮没了
        self.assertNotIn('title="当前处理管线', t)
        self.assertNotIn('aria-pressed="true" title="当前处理管线', t)

    def test_duplicate_buttons_removed(self):
        t = _read("templates/rename.html")
        self.assertNotIn("扫描乱码</button>", t)
        self.assertNotIn("开始拟名（并发1）", t)
        # 顶部主按钮仍在那两个名字
        self.assertIn("重新扫描", t)
        self.assertIn("开始拟名", t)
        self.assertIn("保存目录", t)

    def test_nas_source_row_removed(self):
        nas = self._render("nas")
        vps = self._render("vps")
        self.assertNotIn('class="rn-source-row"', nas)
        self.assertIn('class="rn-source-row"', vps)
        self.assertIn("只扫下载目录（含子目录）", nas)

    def test_upload_limit_row_present(self):
        t = _read("templates/settings.html")
        self.assertIn("上传限速", t)
        self.assertIn("setUploadLimitCustom()", t)
        self.assertIn("uploadLimitHint()", t)
        js = _read("static/js/app.js")
        self.assertIn("uploadLimitHint", js)
        self.assertIn("normalizeUploadLimit", js)


if __name__ == "__main__":
    unittest.main()
