# -*- coding: utf-8 -*-
"""⑤⑥⑦⑧ 守卫测试：云端搜索服务端化（种子口径）、NAS 缩略图优先、遮蔽胶囊、init 门禁。"""
import asyncio
import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import core  # noqa: F401
from routers import library as lib
_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _read(rel):
    with open(os.path.join(_ROOT, rel), encoding="utf-8") as fh:
        return fh.read()


_SEEDS = [
    {"filename": "姚老师-xxx.mp4", "drive": "onedrive", "remote_dir": "/onedrive/yello",
     "status": "archived", "cloud_path": "/onedrive/yello/姚老师-xxx.mp4"},
    {"filename": "广告串带字.mp4", "drive": "onedrive", "remote_dir": "/姚老师合集",
     "status": "archived", "cloud_path": "/姚老师合集/广告串带字.mp4"},
    {"filename": "张老师-yao.mp4", "drive": "", "remote_dir": "/x",
     "status": "archived", "cloud_path": "/x/张老师-yao.mp4"},
    {"filename": "普通文件-abc.mp4", "drive": "onedrive", "remote_dir": "/x",
     "status": "missing", "cloud_path": "/x/普通文件-abc.mp4"},
]


def _names(rows):
    return [r["filename"] for r in rows]


class CloudSearchFilterTest(unittest.TestCase):
    def test_seed_matrix(self):
        rows = [dict(r) for r in _SEEDS]
        # q=姚老师：只中 S1（S2 词在路径不在文件名，不命中）
        self.assertEqual(_names(lib._cloud_search_filter(rows, q="姚老师")), ["姚老师-xxx.mp4"])
        # q=姚老：命中 S1
        self.assertEqual(_names(lib._cloud_search_filter(rows, q="姚老")), ["姚老师-xxx.mp4"])
        # q=YAO：大小写不敏感命中 S3
        self.assertEqual(_names(lib._cloud_search_filter(rows, q="YAO")), ["张老师-yao.mp4"])
        # 整串不分词 / 倒序：对 S1 均无命中
        self.assertEqual(lib._cloud_search_filter(rows, q="姚老师 xxx"), [])
        self.assertEqual(lib._cloud_search_filter(rows, q="老师姚"), [])
        # 两端空白先 strip
        self.assertEqual(_names(lib._cloud_search_filter(rows, q="  姚老师  ")), ["姚老师-xxx.mp4"])

    def test_filters_and_combined(self):
        rows = [dict(r) for r in _SEEDS]
        # drive 与 S1 不符（S1 在 onedrive）
        self.assertEqual(lib._cloud_search_filter(rows, q="姚老师", drive="gdrive"), [])
        self.assertEqual(_names(lib._cloud_search_filter(rows, q="姚老师", drive="onedrive")), ["姚老师-xxx.mp4"])
        # 默认网盘兼容：无 drive 的记录在选「默认网盘」时命中
        self.assertEqual(_names(lib._cloud_search_filter(rows, q="YAO", drive="默认网盘")), ["张老师-yao.mp4"])
        # remoteDir / status / fmt
        self.assertEqual(lib._cloud_search_filter(rows, q="姚老师", remote_dir="/x"), [])
        self.assertEqual(lib._cloud_search_filter(rows, q="", status="missing"), [rows[3]])
        self.assertEqual(_names(lib._cloud_search_filter(rows, q="", fmt="video")),
                         ["姚老师-xxx.mp4", "广告串带字.mp4", "张老师-yao.mp4", "普通文件-abc.mp4"])
        self.assertEqual(lib._cloud_search_filter(rows, q="", fmt="image"), [])
        # 无 q 无过滤 = 全量原样
        self.assertEqual(len(lib._cloud_search_filter(rows)), 4)

    def test_highlight(self):
        h = lib._cloud_highlight_html("张老师-yao.mp4", "YAO")
        self.assertIn("<mark>yao</mark>", h)  # 原文小写保留
        h2 = lib._cloud_highlight_html("姚老师-姚老师.mp4", "姚老师")
        self.assertEqual(h2.count("<mark>"), 2)  # 所有不重叠出现处
        h3 = lib._cloud_highlight_html("a<b>&姚老师.mp4", "姚老师")
        self.assertIn("a&lt;b&gt;&amp;<mark>姚老师</mark>", h3)  # 先转义再包 mark
        self.assertEqual(lib._cloud_highlight_html("abc.mp4", ""), "abc.mp4")


class CloudThumbOrderTest(unittest.TestCase):
    def _row(self):
        return {"_frame_cached": False, "_frame_thumb_url": "/frame/x.jpg",
                "ol_thumb": "https://ol.example/t.jpg", "thumb_uid": "u1",
                "telegramId": "123", "chatId": "1", "messageId": "2", "thumb": "xyz"}

    def test_nas_ol_thumb_before_tg_preview(self):
        row = self._row()
        with mock.patch.object(lib, "deployment_mode", return_value="nas"):
            self.assertEqual(lib._cloud_preview_url(row), "https://ol.example/t.jpg")
            self.assertEqual(lib._cloud_thumb_source(row), "网盘缩略图")
        with mock.patch.object(lib, "deployment_mode", return_value="vps"):
            self.assertIn("/preview/123/u1", lib._cloud_preview_url(row))
            self.assertEqual(lib._cloud_thumb_source(row), "TG 缩略图")

    def test_frame_cached_first_both_modes(self):
        row = self._row(); row["_frame_cached"] = True
        with mock.patch.object(lib, "deployment_mode", return_value="nas"):
            self.assertEqual(lib._cloud_preview_url(row), "/frame/x.jpg")

    def test_cards_template_nas_branch_first(self):
        t = _read("templates/partials/_cloud_cards.html")
        nas_i = t.index("deployment_mode() == 'nas' and f.ol_thumb")
        vps_i = t.index("{% elif f.ol_thumb %}")
        self.assertLess(nas_i, vps_i)
        self.assertIn('src="{{ f.ol_thumb }}"', t)

    def test_banner_suppressed_only_nas_configured(self):
        t = _read("templates/library_cloud.html")
        self.assertIn("not backend_ok and not (deployment_mode() == 'nas' and openlist_configured())", t)


class InitGateTest(unittest.TestCase):
    def test_local_initialized_never_opens(self):
        from core import auth as cauth
        tmp = tempfile.mkdtemp(prefix="tgb-init-")
        flag = os.path.join(tmp, ".bridge_initialized")
        orig = cauth._INIT_FLAG_FILE
        cauth._INIT_FLAG_FILE = flag
        try:
            # 未初始化 + 后端 required=True → 开放
            with mock.patch("core.backend.BACKEND.ensure_bootstrap_status",
                            new=mock.AsyncMock(return_value={"required": True})):
                self.assertTrue(asyncio.run(cauth._init_gate_open()))
            # 已初始化：后端仍说 required=True 也恒不开放（⑦）
            open(flag, "wb").write(b"1")
            with mock.patch("core.backend.BACKEND.ensure_bootstrap_status",
                            new=mock.AsyncMock(return_value={"required": True})):
                self.assertFalse(asyncio.run(cauth._init_gate_open()))
            # 后端状态未知（None）：fail-closed 不开放
            os.remove(flag)
            with mock.patch("core.backend.BACKEND.ensure_bootstrap_status",
                            new=mock.AsyncMock(return_value=None)):
                self.assertFalse(asyncio.run(cauth._init_gate_open()))
        finally:
            cauth._INIT_FLAG_FILE = orig

    def test_settings_backend_hint_wiring(self):
        t = _read("templates/settings.html")
        self.assertIn("bootstrapHint", t)
        self.assertIn("当前后端尚未初始化，请先在该后端完成账号建立", t)
        r = _read("routers/system.py")
        self.assertIn("bootstrapHint", r)
        self.assertIn("当前后端尚未初始化，请先在该后端完成账号建立", r)


class MaskHintWiringTest(unittest.TestCase):
    def test_js_and_css(self):
        js = _read("static/js/app.js")
        self.assertIn("window.__maskHint", js)
        self.assertIn("已开启遮蔽 · 名称和封面已隐藏", js)
        self.assertIn("已解除遮蔽", js)
        self.assertIn("window.__maskHint(on)", js)  # 只由 __toggleMask 调用
        css = _read("static/css/main.css")
        self.assertIn(".mask-hint", css)
        self.assertIn("pointer-events:none", css.split(".mask-hint")[1].split("}")[0])
        # 加载同步路径不弹：firstBoot 的 applyMask 不应直接调 __maskHint
        boot = js[js.index("if (firstBoot) {\n    var _html"):]
        self.assertNotIn("__maskHint", boot.split("} catch")[0] if False else boot[:boot.index("applyMask(_serverOn") + 30])


class CloudSearchWiringTest(unittest.TestCase):
    def test_frontend_chain(self):
        t = _read("templates/library_cloud.html")
        self.assertIn("runServerSearch", t)
        self.assertIn("onCompStart", t)
        self.assertIn("_debounceSearch", t)
        self.assertIn("}, 600);", t)
        self.assertNotIn("ensureAllLoaded: async function", t)
        g = _read("templates/partials/_cloud_groups.html")
        self.assertIn("找到", g)
        self.assertIn("@compositionend", g)
        m = _read("templates/partials/_cloud_more.html")
        self.assertIn("&q=", m)

    def test_backend_params(self):
        t = _read("routers/library.py")
        self.assertIn("def _cloud_search_filter", t)
        self.assertIn("q: str = """, t)


if __name__ == "__main__":
    unittest.main()
