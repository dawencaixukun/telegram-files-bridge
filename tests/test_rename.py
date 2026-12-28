# -*- coding: utf-8 -*-
"""乱码命名测试：判定/提示词/解析/防重名/确认改名台账同步（mock）。"""
import asyncio
import os
import pathlib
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
            # TG file_id 式：中文通用前缀 + file_id 前缀随机串 / 裸 file_id
            "文件 AgADHQYAAl8nyEc.mp4": "tg_file_id",
            "AgADHQYAAl8nyEc.mp4": "tg_file_id",
            "视频 BQADBAADxYz123AbC.mp4": "tg_file_id",
            "文件BAADAgADxYz123.mp4": "tg_file_id",
            "AQADBQADxYz123Ab.mp4": "tg_file_id",
            # 无意义通用名 + 可选序号
            "我的视频 (1).mp4": "generic",
            "我的视频.mp4": "generic",
            "未命名.mp4": "generic",
            "未命名2.mp4": "generic",
            "新建视频 (3).mp4": "generic",
            "untitled.mp4": "generic",
            # 纯小写随机串
            "rrzaihanm.mp4": "random",
            "xqzvbnmk.mp4": "random",
            # hashtag 堆叠：>=2 个标签、无实质标题（真实样本）
            "推特 #一口白桃七 #白丝 #骑乘..._2.mp4": "hashtag",
            "#一口白桃七 #白丝 #骑乘.mp4": "hashtag",
            "推特 #白丝 #骑乘.mp4": "hashtag",
            "#白丝#骑乘.mp4": "hashtag",
            "视频 #白丝 #高跟鞋 (1).mp4": "hashtag",
            # 单标签且无实质描述
            "#白丝.mp4": "hashtag",
            "推特 #白丝.mp4": "hashtag",
            "白丝 #白丝.mp4": "hashtag",
            "台北娜娜 #白丝.mp4": "hashtag",
        }
        for name, cat in cases.items():
            self.assertEqual(rs.classify_name(name), cat, name)

    def test_normal_and_remarked_skipped(self):
        for name in ("优优1.mp4", "优优 2.mp4", "台北娜娜2.mp4",
                     "台北娜娜-红色高跟鞋.mp4",
                     "jennypinky-黄色碎花内衣.mp4", "白色蕾丝连体衣-白丝.mp4",
                     # 纯小写正常英文名/作者名不误判随机串
                     "jennypinky.mp4", "christina.mp4", "annabelle.mp4",
                     "katarzyna.mp4", "sophia.mp4",
                     # 带下划线/数字的作者名不进随机串规则
                     "olive_emmm.mp4", "olive_emmm-白色连衣裙.mp4",
                     "jenny123.mp4",
                     # 通用前缀/file_id 后带实质描述不误判
                     "文件-台北娜娜红色高跟鞋.mp4", "我的视频-台北娜娜.mp4",
                     "文件 AgADHQYAAl8nyEc-台北娜娜.mp4",
                     # 作者-描述标题带标签后缀不误判（单/多标签）
                     "台北娜娜-红色高跟鞋 #白丝.mp4",
                     "台北娜娜-红色高跟鞋 #白丝 #高跟鞋.mp4",
                     "台北娜娜-红色高跟鞋#白丝.mp4",
                     "jennypinky-黄色碎花内衣 #碎花.mp4",
                     # 足够长的实质描述带标签后缀不误判
                     "白色蕾丝连体衣展示 #白丝.mp4",
                     # 已备注人名+序号带标签后缀跳过
                     "优优1 #白丝.mp4", "台北娜娜2 #白丝.mp4",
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

    @unittest.skipIf(os.name != "posix", "POSIX 权限位断言，Windows 无")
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

    def test_partial_save_keeps_other_half(self):
        # 设置页只存视觉模型、乱码页只存目录/来源，互不覆盖已存值
        with tempfile.TemporaryDirectory() as td:
            with mock.patch.object(rs.paths, "state",
                                   lambda n="": os.path.join(td, "state", n)), \
                 mock.patch.object(rs.paths, "secrets",
                                   lambda n="": os.path.join(td, "secrets", n)):
                rs.save_config("https://x/v1", "m1", "提示", "/onedrive/yello",
                               "k", source="local", local_root="/dl")
                rs.save_config(root="/onedrive/other", source="cloud")
                cfg = rs.load_config()
                self.assertEqual((cfg["base_url"], cfg["model"],
                                  cfg["custom_prompt"]),
                                 ("https://x/v1", "m1", "提示"))
                self.assertEqual(cfg["local_root"], "/dl")
                rs.save_config(base_url="https://y/v1", model="m2")
                cfg = rs.load_config()
                self.assertEqual((cfg["root"], cfg["source"]),
                                 ("/onedrive/other", "cloud"))
                self.assertTrue(rs.public_config()["has_key"])


class LocalSourceTest(unittest.TestCase):
    def setUp(self):
        self._old_items, self._old_loaded = rs._items, rs._items_loaded
        rs._items, rs._items_loaded = [], True

    def tearDown(self):
        rs._items, rs._items_loaded = self._old_items, self._old_loaded

    def test_source_defaults_cloud_and_old_items_normalized(self):
        with tempfile.TemporaryDirectory() as td:
            with mock.patch.object(rs.paths, "state",
                                   lambda n="": os.path.join(td, n)):
                self.assertEqual(rs.load_config()["source"], "cloud")
                rs.save_config("", "", "", "", source="local")
                self.assertEqual(rs.load_config()["source"], "local")
                rs.save_config("", "", "", "")  # 不传来源保留选择
                self.assertEqual(rs.load_config()["source"], "local")
        rs._items_loaded = False
        with tempfile.TemporaryDirectory() as td:
            import json
            with open(os.path.join(td, ".rename_items.json"), "w") as f:
                json.dump([{"id": "a", "path": "/onedrive/yello/54.mp4",
                            "name": "54.mp4", "status": "pending"}], f)
            with mock.patch.object(rs.paths, "state",
                                   lambda n="": os.path.join(td, n)):
                items = rs.load_items()
            self.assertEqual(items[0]["source"], "cloud")

    def test_scan_local_classifies_and_keeps_cloud_items(self):
        with tempfile.TemporaryDirectory() as td:
            dl = os.path.join(td, "downloads", "tg")
            os.makedirs(os.path.join(dl, "sub"))
            for rel in ("54.mp4", "优优1.mp4", "台北娜娜-红色高跟鞋.mp4",
                        os.path.join("sub", "IMG_1249.MP4"), "notes.txt"):
                with open(os.path.join(dl, rel), "wb") as f:
                    f.write(b"x" * 10)
            rs._items = [{"id": "c1", "source": "cloud",
                          "path": "/onedrive/yello/26.mp4", "name": "26.mp4",
                          "size": 1, "category": "numeric",
                          "status": "suggested", "suggested": "云名.mp4",
                          "error": "", "updated": 0}]
            with mock.patch.object(rs.paths, "state",
                                   lambda n="": os.path.join(td, n)), \
                 mock.patch.object(rs.paths, "downloads", lambda n="": dl):
                out = asyncio.run(rs.scan(source="local", local_dir=dl))
            self.assertTrue(out["ok"])
            self.assertEqual(out["source"], "local")
            self.assertEqual(out["total"], 2)  # 54.mp4 + IMG_1249
            self.assertEqual(out["skipped_normal"], 2)
            by_source = {r["source"] for r in rs._items}
            self.assertEqual(by_source, {"cloud", "local"})
            local = [r for r in rs._items if r["source"] == "local"]
            self.assertTrue(all(r["path"].startswith(dl) for r in local))

    def test_confirm_local_renames_and_syncs_ledger(self):
        with tempfile.TemporaryDirectory() as td:
            old = os.path.join(td, "54.mp4")
            with open(old, "wb") as f:
                f.write(b"video")
            item = {"id": "l1", "source": "local", "path": old,
                    "name": "54.mp4", "size": 5, "category": "numeric",
                    "status": "suggested", "suggested": "新名.mp4",
                    "error": "", "updated": 0}
            rs._items = [item]
            import core.state as core_state
            from services.storage_provider import storage_index
            jobs = {"j1": {"local_path": old, "filename": "54.mp4",
                           "remote_path": "/onedrive/yello/54.mp4"}}
            reg = {"u1": {"local_path": old, "filename": "54.mp4"}}
            rows = {"u1": {"path": "/onedrive/yello/54.mp4",
                           "local_path": old, "name": "54.mp4"}}
            with mock.patch.object(rs.paths, "state",
                                   lambda n="": os.path.join(td, n)), \
                 mock.patch.object(core_state, "_ARCHIVE_JOBS", jobs), \
                 mock.patch.object(core_state, "_DOWNLOADED_REGISTRY", reg), \
                 mock.patch.object(core_state, "_archive_save", lambda: None), \
                 mock.patch.object(core_state, "_downloaded_registry_save",
                                   lambda: None), \
                 mock.patch.object(storage_index, "_rows", rows), \
                 mock.patch.object(storage_index, "load", lambda: None), \
                 mock.patch.object(storage_index, "save", lambda force=False: None):
                out = asyncio.run(rs.confirm_rename("l1", "台北娜娜-红色高跟鞋"))
            new = os.path.join(td, "台北娜娜-红色高跟鞋.mp4")
            self.assertTrue(out["ok"], out)
            self.assertTrue(os.path.isfile(new))
            self.assertFalse(os.path.exists(old))
            self.assertEqual(jobs["j1"]["local_path"], new)
            self.assertEqual(jobs["j1"]["filename"], "台北娜娜-红色高跟鞋.mp4")
            # 云端 remote_path 不动
            self.assertEqual(jobs["j1"]["remote_path"], "/onedrive/yello/54.mp4")
            self.assertEqual(reg["u1"]["local_path"], new)
            self.assertEqual(rows["u1"]["local_path"], new)
            self.assertEqual(item["status"], "done")
            # 冲突不覆盖
            with open(old, "wb") as f:
                f.write(b"again")
            item.update(path=old, name="54.mp4", status="suggested")
            with mock.patch.object(rs.paths, "state",
                                   lambda n="": os.path.join(td, n)):
                out2 = asyncio.run(rs.confirm_rename("l1", "台北娜娜-红色高跟鞋"))
            self.assertFalse(out2["ok"])
            self.assertTrue(os.path.isfile(old))


class FetchModelsTest(unittest.TestCase):
    def _fake_client(self, status, payload, seen):
        class FakeResp:
            status_code = status
            text = ""
            def json(self):
                return payload
        class FakeClient:
            def __init__(self, *a, **kw):
                pass
            async def __aenter__(self):
                return self
            async def __aexit__(self, *a):
                return False
            async def get(self, url, headers=None):
                seen["url"] = url
                seen["headers"] = headers or {}
                return FakeResp()
        return FakeClient

    def test_fetch_models_uses_stored_key_not_echoed(self):
        with tempfile.TemporaryDirectory() as td:
            seen = {}
            payload = {"data": [{"id": "vision-b"}, {"id": "vision-a"},
                                {"id": "vision-a"}]}
            with mock.patch.object(rs.paths, "state",
                                   lambda n="": os.path.join(td, "state", n)), \
                 mock.patch.object(rs.paths, "secrets",
                                   lambda n="": os.path.join(td, "secrets", n)):
                rs.save_config("https://gw.example/v1", "", "", "",
                               "stored-secret")
                with mock.patch.object(rs.httpx, "AsyncClient",
                                       self._fake_client(200, payload, seen)):
                    out = asyncio.run(rs.fetch_models("", ""))
            self.assertTrue(out["ok"])
            self.assertEqual(out["models"], ["vision-a", "vision-b"])
            self.assertEqual(seen["url"], "https://gw.example/v1/models")
            self.assertEqual(seen["headers"]["Authorization"],
                             "Bearer stored-secret")
            self.assertNotIn("stored-secret", str(out))

    def test_fetch_models_error_has_status(self):
        seen = {}
        payload = {"error": {"message": "invalid api key"}}
        with mock.patch.object(rs, "_api_key", return_value=""), \
             mock.patch.object(rs.httpx, "AsyncClient",
                               self._fake_client(401, payload, seen)):
            out = asyncio.run(rs.fetch_models(
                "https://gw.example/v1/chat/completions", "bad-key"))
        self.assertFalse(out["ok"])
        self.assertIn("401", out["message"])
        self.assertIn("invalid api key", out["message"])
        self.assertNotIn("bad-key", str(out))
        self.assertEqual(seen["url"], "https://gw.example/v1/models")

    def test_fetch_models_no_base_url(self):
        with mock.patch.object(rs, "load_config",
                               return_value={"base_url": "", "model": "",
                                             "custom_prompt": "", "root": "",
                                             "source": "cloud"}):
            out = asyncio.run(rs.fetch_models("", ""))
        self.assertFalse(out["ok"])
        self.assertIn("base_url", out["message"])


class ClassifyGapsTest(unittest.TestCase):
    """乱名扫描补漏（gtask_0b7ec9432c）：来源站堆标签 / 录屏分段 / 无扩展名 TG / 重复后缀。"""

    def test_source_site_stacked_tags(self):
        for n in ("TG搜 看更多影片 #白丝 #丝袜 #反差_2.mp4",
                  "TG搜 看更多影片#标签.mp4",
                  "TG搜 看更多影片… #标签 #标签2.mp4"):
            self.assertIsNotNone(rs.classify_name(n), n)

    def test_recording_segment_names(self):
        for n in ("ScreenRecording_20250101-123456.mp4",
                  "Screen Recording 2024-01-01 at 12.30.45.mp4",
                  "屏幕录制 2024-05-01 12.30.45.mp4",
                  "录屏 3.mp4"):
            self.assertEqual(rs.classify_name(n), "recording", n)

    def test_extensionless_tg_file(self):
        self.assertEqual(rs.classify_name("文件 AgADHQYAAl8nyEc"), "tg_file_id")
        self.assertEqual(rs.classify_name("AgADHQYAAl8nyEc"), "tg_file_id")

    def test_dup_suffix_on_messy_base(self):
        self.assertEqual(rs.classify_name("rrzaihanm (1).mp4"), "dup_suffix")
        self.assertEqual(rs.classify_name("rrzaihanm_2.mp4"), "dup_suffix")

    def test_no_false_positive_on_spec_names(self):
        for n in ("台北娜娜-红色高跟鞋 #白丝.mp4", "台北娜娜-红色高跟鞋 (1).mp4",
                  "优优1.mp4", "台北娜娜2.mp4", "屏幕录制 教程第3集.mp4"):
            self.assertIsNone(rs.classify_name(n), n)


class ModelsListShapeTest(unittest.TestCase):
    """各家网关 /models 形状不一：不能因为字段名不对就只回 0/1 个（owner 03:09 反馈）。"""

    def test_standard_data(self):
        self.assertEqual(rs.parse_models({"data": [{"id": "b"}, {"id": "a"}]}), ["a", "b"])

    def test_models_key(self):
        self.assertEqual(rs.parse_models({"models": ["vision-a", "vision-b", "vision-a"]}),
                         ["vision-a", "vision-b"])

    def test_result_and_items_keys(self):
        self.assertEqual(rs.parse_models({"result": [{"name": "m1"}, {"model": "m2"}]}),
                         ["m1", "m2"])
        self.assertEqual(rs.parse_models({"items": [{"id": "x"}]}), ["x"])

    def test_plain_list(self):
        self.assertEqual(rs.parse_models([{"id": "k"}, "j"]), ["j", "k"])

    def test_settings_uses_select_not_datalist(self):
        html = open(os.path.join(os.path.dirname(__file__), "..", "templates", "settings.html"),
                    encoding="utf-8").read()
        # 模型全量下拉：用原生 <select> 列全部已拉取模型（datalist 在输入框有值时会被浏览器按前缀过滤成 1 个）
        self.assertIn('id="vm-model-select"', html)
        self.assertIn("x-for=\"g in modelGroups\"", html)
        self.assertIn("x-for=\"m in g.items\"", html)
        self.assertIn("搜索模型", html)
        self.assertIn("models.length > 8", html)
        self.assertNotIn("<datalist", html)
        self.assertIn("个模型", html)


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
        body = resp.body.decode("utf-8")
        self.assertIn("批量重命名", body)
        # 视觉模型三项已移设置页，批量重命名页只留扫描来源/目录/操作
        for label in ("云端归档目录", "本地下载目录",
                      "云端扫描目录", "本地扫描目录", "视觉模型在设置页配置"):
            self.assertIn(label, body)
        for gone in ('id="rn-base"', 'id="rn-key"', 'id="rn-model"', "拉取模型"):
            self.assertNotIn(gone, body)
        settings = (pathlib.Path(__file__).parent.parent
                    / "templates/settings.html").read_text(encoding="utf-8")
        for label in ("视觉模型", "base_url", "api_key", "model", "拉取模型",
                      "自定义提示词", "secrets (600)"):
            self.assertIn(label, settings)


if __name__ == "__main__":
    unittest.main()


class DirPickerTest(unittest.TestCase):
    def _tree(self, td):
        dl = os.path.join(td, "downloads", "tg")
        os.makedirs(os.path.join(dl, "a", "a1"))
        os.makedirs(os.path.join(dl, "b"))
        with open(os.path.join(dl, "54.mp4"), "wb") as f:
            f.write(b"x")
        with open(os.path.join(dl, "a", "26.mp4"), "wb") as f:
            f.write(b"x")
        return dl

    def test_list_local_dirs_only_dirs_and_confined(self):
        with tempfile.TemporaryDirectory() as td:
            dl = self._tree(td)
            with mock.patch.object(rs.paths, "downloads", lambda n="": dl):
                out = rs.list_local_dirs(dl)
                self.assertTrue(out["ok"])
                self.assertEqual([d["name"] for d in out["dirs"]], ["a", "b"])
                self.assertEqual(out["parent"],
                                 os.path.realpath(os.path.dirname(dl)))
                sub = rs.list_local_dirs(os.path.join(dl, "a"))
                self.assertEqual([d["name"] for d in sub["dirs"]], ["a1"])
                # 穿越到 downloads 之外 / 全盘一律拒绝
                for bad in ("/", "/etc", os.path.join(dl, "..", ".."),
                            os.path.join(dl, "nope")):
                    self.assertFalse(rs.list_local_dirs(bad)["ok"], bad)
                    self.assertFalse(rs.scan_local(bad)["ok"], bad)

    def test_scan_local_only_selected_dir(self):
        with tempfile.TemporaryDirectory() as td:
            dl = self._tree(td)
            rs._items = []
            with mock.patch.object(rs.paths, "state",
                                   lambda n="": os.path.join(td, n)), \
                 mock.patch.object(rs.paths, "downloads", lambda n="": dl):
                out = rs.scan_local(os.path.join(dl, "a"))
            self.assertTrue(out["ok"])
            self.assertEqual(out["total"], 1)  # 只扫 a，不含根下 54.mp4
            self.assertEqual(rs._items[0]["name"], "26.mp4")

    def test_cloud_dir_normalize_and_root_scan_rejected(self):
        self.assertEqual(rs.normalize_cloud_dir("onedrive/yello/"), "/onedrive/yello")
        self.assertEqual(rs.normalize_cloud_dir("/onedrive/../etc"), "/etc")
        self.assertEqual(rs.normalize_cloud_dir(""), "")
        out = asyncio.run(rs.scan_cloud("/"))
        self.assertFalse(out["ok"])

    def test_list_cloud_dirs_only_dirs(self):
        async def fake_list(token, path):
            return 200, [{"name": "yello", "is_dir": True},
                         {"name": "54.mp4", "is_dir": False},
                         {"name": "优优", "is_dir": True}], ""
        import services.openlist_service as ol
        async def fake_token():
            return "tok"
        with mock.patch.object(ol, "_openlist_token", fake_token), \
             mock.patch.object(ol, "_openlist_list_all", fake_list):
            out = asyncio.run(rs.list_cloud_dirs("/onedrive"))
        self.assertTrue(out["ok"])
        self.assertEqual([d["path"] for d in out["dirs"]],
                         ["/onedrive/yello", "/onedrive/优优"])
        self.assertEqual(out["parent"], "/")

    def test_config_roots_separate(self):
        with tempfile.TemporaryDirectory() as td:
            with mock.patch.object(rs.paths, "state",
                                   lambda n="": os.path.join(td, n)):
                rs.save_config("", "", "", "onedrive/yello",
                               local_root="/data/downloads/tg/a")
                cfg = rs.load_config()
                self.assertEqual(cfg["root"], "/onedrive/yello")
                self.assertEqual(cfg["local_root"], "/data/downloads/tg/a")
                rs.save_config("", "", "", "/onedrive/other")  # 不传本地保留
                cfg = rs.load_config()
                self.assertEqual(cfg["root"], "/onedrive/other")
                self.assertEqual(cfg["local_root"], "/data/downloads/tg/a")
