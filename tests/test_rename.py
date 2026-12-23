# -*- coding: utf-8 -*-
"""乱码命名测试：判定/提示词/解析/防重名/确认改名台账同步（mock）。"""
import asyncio
import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from services import rename_service as rs


class ClassifyTest(unittest.TestCase):
    def test_garbled(self):
        cases = {
            "42d713220ccba8a9ec7eb8c89fa26ade.mp4": "hash",
            "5_6131707818161478748.mp4": "hash",
            "trim_head_0e1dcea1.mp4": "hash",
            "2gqKUXqFnQk1FB-Q_1920p.mp4": "hash",
            "54.mp4": "numeric",
            "(6).mp4": "numeric",
            "IMG_1249.MP4": "serial",
            "VID_20260316_182412_822.mp4": "serial",
            "TG搜 @fljcangku (48).mp4": "source",
            "[资源来源，萝次元 luolcy.club].mp4": "source",
            "12月8日 (22).mov": "date_only",
        }
        for name, cat in cases.items():
            self.assertEqual(rs.classify_name(name), cat, name)

    def test_normal_and_remarked_skipped(self):
        for name in ("优优1.mp4", "优优 2.mp4", "台北娜娜-红色高跟鞋.mp4",
                     "jennypinky-黄色碎花内衣.mp4", "白色蕾丝连体衣-白丝.mp4",
                     "notes.txt"):
            self.assertIsNone(rs.classify_name(name), name)


class PromptParseTest(unittest.TestCase):
    def test_build_messages_custom_prompt(self):
        msgs = rs.build_messages("我的破甲提示词", ["QUJD"], "54.mp4")
        self.assertEqual(msgs[0]["content"], "我的破甲提示词")
        self.assertIn("data:image/jpeg;base64,QUJD",
                      msgs[1]["content"][1]["image_url"]["url"])

    def test_sanitize(self):
        self.assertEqual(rs.sanitize_suggestion("台北娜娜-红色高跟鞋", ".mp4"),
                         "台北娜娜-红色高跟鞋.mp4")
        self.assertEqual(rs.sanitize_suggestion('"a/b:c.mp4"', ".mp4"), "abc.mp4")
        self.assertEqual(rs.sanitize_suggestion("抱歉，我无法处理这张图片", ".mp4"), "")
        self.assertEqual(rs.sanitize_suggestion("", ".mp4"), "")

    def test_dedupe(self):
        taken = {"a.mp4", "a-2.mp4"}
        self.assertEqual(rs.dedupe_name("a.mp4", taken), "a-3.mp4")
        self.assertEqual(rs.dedupe_name("b.mp4", taken), "b.mp4")


class ConfirmRenameTest(unittest.TestCase):
    def test_confirm_syncs_ledger(self):
        with tempfile.TemporaryDirectory() as td:
            item = {"id": "x1", "path": "/onedrive/yello/54.mp4",
                    "name": "54.mp4", "size": 1, "category": "numeric",
                    "status": "suggested", "suggested": "新名.mp4",
                    "error": "", "updated": 0}
            rs._items = [item]
            rs._items_loaded = True

            class FakeResp:
                status_code = 200

            class FakeClient:
                async def post(self, url, json=None, headers=None):
                    self.called = (url, json)
                    return FakeResp()

            fake_ol = mock.MagicMock()
            fake_ol._openlist_token = mock.AsyncMock(return_value="tok")
            fake_ol._openlist_list_all = mock.AsyncMock(
                return_value=(200, [{"name": "54.mp4"}], ""))
            fake_ol._openlist_client = FakeClient()
            fake_ol._openlist_env = lambda r: (200, {}, "")
            with mock.patch.object(rs.paths, "state",
                                   lambda n="": os.path.join(td, n)), \
                 mock.patch.dict(sys.modules,
                                 {"services.openlist_service": fake_ol}), \
                 mock.patch.object(rs, "sync_ledger",
                                   return_value=(2, 1)) as sync:
                out = asyncio.run(rs.confirm_rename("x1", "台北娜娜-红色高跟鞋"))
            self.assertTrue(out["ok"])
            self.assertEqual(out["newPath"], "/onedrive/yello/台北娜娜-红色高跟鞋.mp4")
            sync.assert_called_once()
            self.assertEqual(item["status"], "done")

    def test_config_key_not_echoed(self):
        with tempfile.TemporaryDirectory() as td:
            with mock.patch.object(rs.paths, "state",
                                   lambda n="": os.path.join(td, "state", n)), \
                 mock.patch.object(rs.paths, "secrets",
                                   lambda n="": os.path.join(td, "secrets", n)):
                rs.save_config("https://x/v1/", "m1", "自定义", "", "secret-key")
                cfg = rs.public_config()
                self.assertTrue(cfg["has_key"])
                self.assertNotIn("secret-key", str(cfg))
                self.assertEqual(cfg["custom_prompt"], "自定义")
                mode = os.stat(os.path.join(td, "secrets", ".rename_api_key")).st_mode
                self.assertEqual(mode & 0o777, 0o600)


class RenamePageRenderTest(unittest.TestCase):
    def test_page_renders_with_common_ctx(self):
        # 回归：/rename 只传 request 时 base.html 的 alerts 未定义整页 500。
        from routers import rename as rename_router

        async def fake_ctx(request, page_id="", active_nav="", **kw):
            return {"request": request, "page_id": page_id,
                    "active_nav": active_nav, "alerts": [], "alert_count": 0,
                    "session_state": "ok", "session_dot_class": "ok",
                    "session_label": "", "session_sub": "", "tg_state": "ok",
                    "tg_dot_class": "ok", "tg_label": "", "tg_sub": "",
                    "tg_accounts": [], "running_count": 0,
                    "local_unarchived": 0, "isolated_count": 0,
                    "done_today": 0, "now_fmt": "00:00", "stats": {},
                    "recent_tasks": [], "tasks": []}

        class FakeRequest:
            scope = {"type": "http", "method": "GET", "path": "/rename",
                     "headers": [], "query_string": b"", "server": ("t", 80),
                     "scheme": "http", "client": ("t", 1), "root_path": ""}
            url = "http://t/rename"

        with mock.patch.object(rename_router, "_ctx", fake_ctx):
            resp = asyncio.run(rename_router.rename_page(FakeRequest()))
        self.assertEqual(resp.status_code, 200)
        self.assertIn("乱码命名", resp.body.decode("utf-8"))


if __name__ == "__main__":
    unittest.main()
