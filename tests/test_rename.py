# -*- coding: utf-8 -*-
"""乱码命名测试：判定/提示词/解析/防重名/确认改名台账同步（mock）。"""
import asyncio
import json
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
            # Windows 上 TemporaryDirectory 会给短路径 8.3 形，统一 normcase/realpath 再比
            base_cmp = os.path.normcase(os.path.realpath(dl))
            self.assertTrue(all(os.path.normcase(os.path.realpath(r["path"])).startswith(base_cmp)
                                for r in local))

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
                  "录屏 3.mp4",
                  # 云端真实样本：录屏软件按时间段切出来的分段名（前缀=作者）
                  "824是小桃呢-00.00.00.000-00.08.18.382-seg1.mp4",
                  "Joioio_犬九.-00.11.19.570-00.22.41.451-seg2.mp4",
                  "跳跳羊-00.16.56.688-00.33.56.833-seg2.MOV"):
            self.assertEqual(rs.classify_name(n), "recording", n)

    def test_extensionless_tg_file(self):
        self.assertEqual(rs.classify_name("文件 AgADHQYAAl8nyEc"), "tg_file_id")
        self.assertEqual(rs.classify_name("AgADHQYAAl8nyEc"), "tg_file_id")

    def test_dup_suffix(self):
        # designer 裁决（2026-12-29）：先剥括号副本尾「 (1)」（剥尾判本体）——
        # 本体干净 → 跳过（好名+(1) 不算异类）；本体仍乱 → 记本体原因，不单独归 dup_suffix
        self.assertIsNone(rs.classify_name("台北娜娜-红色高跟鞋 (1).mp4"))
        self.assertIsNone(rs.classify_name("台北娜娜-红色高跟鞋（1）.mp4"))
        self.assertIsNone(rs.classify_name("粉嫩酮体让人欲罢不能-粉白围裙洛丽塔裙双马尾白丝高跟分屏 (1).mp4"))
        self.assertIsNone(rs.classify_name("素人-小妹妹自慰私拍 表面清纯私下反差 (1).mp4"))
        # 本体仍乱时记本体毛病：rrzaihanm 是随机串、录屏分段还是 recording（不放行）
        self.assertEqual(rs.classify_name("rrzaihanm (1).mp4"), "random")
        self.assertEqual(rs.classify_name("跳跳羊-00.16.56.688-00.33.56.833-seg2 (1).mp4"), "recording")
        # 非括号尾缀（_2）口径不变：本体乱才归 dup_suffix
        self.assertEqual(rs.classify_name("rrzaihanm_2.mp4"), "dup_suffix")
        # 跳过原因：带 (1) 的好名在「全部」视图里注明忽略尾部
        self.assertIn("忽略尾部 (1)", rs.skipped_reason_for("素人-x (1).mp4"))
        self.assertNotIn("忽略尾部", rs.skipped_reason_for("素人-x.mp4"))
        # 「 1」「 2」是集数不是副本后缀，不误判
        self.assertIsNone(rs.classify_name("cuteli-教师紫薇 1.mp4"))
        self.assertIsNone(rs.classify_name("海提-匈奴服装 2.mp4"))

    def test_underscore_stack(self):
        # 真实样本（TG 转发的旧备注名）：下划线堆叠、没有「作者-描述」的连字符
        for n in ("cocopie0218_最新作品_脸逼同框天然巨乳高颜值女神_sosoe_mp4 2.mp4",
                  "占星猫_cuteli_柴郡cos高跟自慰_来自TG.mp4",
                  "珊迪_6_30_订阅新作_碧蓝航线_柴郡_白丝_肉棒中出自慰.mp4"):
            self.assertEqual(rs.classify_name(n), "underscore", n)
        # 作者名里带下划线、或标题里带一两个下划线的规格名不误判
        for n in ("Cherry_bear_10-粉发白水手服黑蝴蝶结电竞椅.mp4",
                  "你的kk-儿子用骚妈的内裤打飞机被抓包_黑丝高跟老师的淫语课外辅导 1.mp4"):
            self.assertIsNone(rs.classify_name(n), n)

    def test_no_false_positive_on_spec_names(self):
        for n in ("台北娜娜-红色高跟鞋 #白丝.mp4",
                  "优优1.mp4", "台北娜娜2.mp4", "屏幕录制 教程第3集.mp4",
                  "你的kk-自慰喷水白浆 最新整合109部合集 8.mp4",
                  "海提-红金异域长裙舞..mp4", "海提-红金异域长裙舞.3.mp4",
                  "【姚漫川-黑丝高跟.mp4",
                  "是小桃呢-黑皮上衣黑丝红底高跟黄沙发水晶棒.mp4.moovfx.mp4"):
            self.assertIsNone(rs.classify_name(n), n)


YELLO_SAMPLE = pathlib.Path(__file__).resolve().parent / "fixtures" / "yello_cloud_names_sample.txt"
# 云端 /onedrive/yello 真实文件名样本（97 条，2026-12-29 取自 vps1 OpenList 树索引）：
# 9 条乱名必须命中（recording 6 / numeric / source / tg_file_id）；好名+(1) 的 4 条副本
# 按 designer 2026-12-29 裁决剥尾判本体后跳过；其余是已按「作者-服装场景」命名的名字。
YELLO_EXPECT_HITS = {
    "50.mp4": "numeric",
    "TG搜 看更多影片_XJ03_899_5_#推特_#Fafeght_#海提_#蘇淺淺_#苏浅浅_#福利姬#自慰.mp4": "source",
    "文件 AQADYA1rG0Rm2ER": "tg_file_id",
    "824是小桃呢-00.00.00.000-00.08.18.382-seg1.mp4": "recording",
    "824是小桃呢-00.08.18.382-00.16.36.763-seg2.mp4": "recording",
    "Joioio_犬九.-00.11.19.570-00.22.41.451-seg2.mp4": "recording",
    "犬九-00.16.52.221-00.33.47.838-seg2.mp4": "recording",
    "跳跳羊-00.00.00.000-00.16.56.688-seg1.MOV": "recording",
    "跳跳羊-00.16.56.688-00.33.56.833-seg2.MOV": "recording",
}


class YelloRealNamesRegressionTest(unittest.TestCase):
    """真实云端文件名回归（gtask_0b7ec9432c）：漏的要补上，规格名不能误伤。"""

    @classmethod
    def setUpClass(cls):
        cls.names = [ln.strip() for ln in YELLO_SAMPLE.read_text(encoding="utf-8").splitlines()
                     if ln.strip()]

    def test_fixture_is_real_names(self):
        self.assertGreaterEqual(len(self.names), 90)
        for n in YELLO_EXPECT_HITS:
            self.assertIn(n, self.names)
        # 规格名占绝大多数：含「作者-描述」连字符
        self.assertGreater(sum("-" in n for n in self.names), 70)

    def test_missed_names_all_hit_with_expected_category(self):
        for name, cat in YELLO_EXPECT_HITS.items():
            self.assertEqual(rs.classify_name(name), cat, name)

    def test_spec_named_names_stay_skipped(self):
        for name in self.names:
            if name in YELLO_EXPECT_HITS:
                continue
            self.assertIsNone(rs.classify_name(name), name)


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
        # 已选中的模型在下拉里高亮（否则拉取后下拉会误显示列表第一项）；
        # 手填/已存但不在列表里的模型单列「当前填写」组；有值时拉取不覆盖。
        self.assertIn(':selected="m === model"', html)
        self.assertIn("当前填写（不在列表里）", html)
        self.assertIn("当前选中", html)
        self.assertIn("if (!self.model && self.models.length) self.model = self.models[0];", html)



class ModelsPaginationTest(unittest.TestCase):
    """兼容 /models 的 has_more 列表分页（OpenAI 风格 last_id/after 游标）。"""

    def _client(self, handler):
        class FakeResp:
            def __init__(self, status, payload):
                self.status_code = status
                self.text = ""
                self._payload = payload

            def json(self):
                return self._payload

        class FakeClient:
            def __init__(self, *a, **kw):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, *a):
                return False

            async def get(self, url, headers=None):
                status, payload = handler(url)
                return FakeResp(status, payload)

        return FakeClient

    def _run(self, handler):
        with mock.patch.object(rs, "_api_key", return_value="k"),              mock.patch.object(rs.httpx, "AsyncClient", self._client(handler)):
            return asyncio.run(rs.fetch_models("https://gw.example/v1", ""))

    def test_has_more_after_cursor_collects_all_pages(self):
        urls = []

        def handler(url):
            urls.append(url)
            if "after=p2%2Fc" in url:
                return 200, {"object": "list", "data": [{"id": "p3/d"}],
                             "has_more": False, "last_id": "p3/d"}
            if "after=p1%2Fb" in url:
                return 200, {"object": "list", "data": [{"id": "p2/c"}],
                             "has_more": True, "last_id": "p2/c"}
            return 200, {"object": "list", "data": [{"id": "p1/a"}, {"id": "p1/b"}],
                         "has_more": True, "first_id": "p1/a", "last_id": "p1/b"}

        out = self._run(handler)
        self.assertTrue(out["ok"])
        self.assertEqual(out["models"], ["p1/a", "p1/b", "p2/c", "p3/d"])
        self.assertEqual(len(urls), 3)
        self.assertEqual(urls[0], "https://gw.example/v1/models")
        self.assertIn("after=p1%2Fb", urls[1])
        self.assertIn("after=p2%2Fc", urls[2])
        self.assertEqual(out["message"], "拉到 4 个模型，下拉选择后保存配置")

    def test_has_more_uses_last_item_id_and_dedupes(self):
        urls = []

        def handler(url):
            urls.append(url)
            if "after=" in url:
                return 200, {"data": [{"id": "m1"}, {"id": "m2"}, {"id": "m3"}],
                             "has_more": False}
            return 200, {"data": [{"id": "m1"}, {"id": "m2"}], "has_more": True}

        out = self._run(handler)
        self.assertEqual(out["models"], ["m1", "m2", "m3"])
        self.assertIn("after=m2", urls[1])

    def test_has_more_follows_next_link(self):
        urls = []

        def handler(url):
            urls.append(url)
            if "cursor=abc" in url:
                return 200, {"data": [{"id": "b"}], "has_more": False}
            return 200, {"data": [{"id": "a"}], "has_more": True,
                         "next": "https://gw.example/v1/models?cursor=abc"}

        out = self._run(handler)
        self.assertEqual(out["models"], ["a", "b"])
        self.assertEqual(urls[1], "https://gw.example/v1/models?cursor=abc")

    def test_page_fallback_when_gateway_ignores_after(self):
        urls = []

        def handler(url):
            urls.append(url)
            if "page=2" in url:
                return 200, {"data": [{"id": "x2"}], "has_more": False}
            return 200, {"data": [{"id": "x1"}], "has_more": True, "last_id": "x1"}

        out = self._run(handler)
        self.assertTrue(out["ok"])
        self.assertEqual(out["models"], ["x1", "x2"])
        self.assertEqual(len(urls), 3)
        self.assertIn("after=x1", urls[1])
        self.assertIn("page=2", urls[2])

    def test_has_more_always_true_does_not_loop_forever(self):
        calls = []

        def handler(url):
            calls.append(url)
            return 200, {"data": [{"id": "loop"}], "has_more": True, "last_id": "loop"}

        out = self._run(handler)
        self.assertTrue(out["ok"])
        self.assertEqual(out["models"], ["loop"])
        self.assertLessEqual(len(calls), 4)

    def test_later_page_error_returns_partial_models(self):
        def handler(url):
            if "after=" in url:
                return 500, {"error": {"message": "boom"}}
            return 200, {"data": [{"id": "m1"}, {"id": "m2"}],
                         "has_more": True, "last_id": "m2"}

        out = self._run(handler)
        self.assertTrue(out["ok"])
        self.assertEqual(out["models"], ["m1", "m2"])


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


class NasRenameAcceptanceTest(unittest.TestCase):
    """验收五条⑤：重命名页命名规则区块 + NAS 藏 cloud 入口 + 接口兜底强制本地。"""

    def test_rename_page_has_spec_block(self):
        # 2026-12-31 20:01 owner 裁决去重：命名规格编辑只留设置页，rename 页整块删除（§12.4）
        root = pathlib.Path(__file__).parent.parent
        rename = (root / "templates/rename.html").read_text(encoding="utf-8")
        for gone in ("rnSpec", "rn-spec-block", "rn-tpl-", "rn-test-", "rn-token",
                     "点击插入占位符", "id=\"rn-spec", 'id="rn-spec'):
            self.assertNotIn(gone, rename)
        # 处理流程行 / 扫描目录 / 保存目录钮 / RN_FORCE_LOCAL 等 rename 自身功能仍在
        for keep in ("RN_FORCE_LOCAL", "rn-mode-line", "保存目录", "rn-root"):
            self.assertIn(keep, rename)
        settings = (root / "templates/settings.html").read_text(encoding="utf-8")
        for label in ('id="ns-tpl-add"', 'id="ns-spec-switch"', 'id="ns-spec-status"',
                      'id="ns-test-input"', 'id="ns-test-result"',
                      "使用内置乱码判定规则", "点击插入占位符", "规则测试",
                      "保存配置", "模板匹配规则与示例", "/api/rename/spec/preview"):
            self.assertIn(label, settings)

    def test_router_forces_local_in_nas(self):
        from routers import rename as r
        with mock.patch.object(r, "_nas_mode", lambda: True):
            self.assertEqual(r._effective_source("cloud"), "local")
            self.assertEqual(r._effective_source(""), "local")
        with mock.patch.object(r, "_nas_mode", lambda: False):
            self.assertEqual(r._effective_source("cloud"), "cloud")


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


class RenameResultPageTest(unittest.TestCase):
    """结果页改造：未识别清单 / 批量执行 / 一次撤销 / 模板要素。"""

    def setUp(self):
        self._old_items = rs._items
        self._old_loaded = rs._items_loaded
        self._old_sk_loaded = rs._skipped_loaded
        self._old_sk_cache = rs._skipped_cache

    def tearDown(self):
        rs._items = self._old_items
        rs._items_loaded = self._old_loaded
        rs._skipped_loaded = self._old_sk_loaded
        rs._skipped_cache = self._old_sk_cache

    def test_scan_local_lists_unrecognized_with_reason(self):
        with tempfile.TemporaryDirectory() as td:
            dl = os.path.join(td, "downloads", "tg")
            os.makedirs(dl)
            for rel in ("54.mp4", "优优1.mp4", "notes.txt"):
                with open(os.path.join(dl, rel), "wb") as f:
                    f.write(b"x" * 10)
            rs._items = []
            rs._items_loaded = True
            rs._skipped_loaded = False
            rs._skipped_cache = {}
            with mock.patch.object(rs.paths, "state",
                                   lambda n="": os.path.join(td, n)),                  mock.patch.object(rs.paths, "downloads", lambda n="": dl):
                out = rs.scan_local(dl)
                sk = rs.list_skipped()
            self.assertTrue(out["ok"])
            self.assertEqual(out["total"], 1)          # 54.mp4 待重命名
            self.assertEqual(out["skipped_normal"], 1)  # 优优1 已按规格命名
            self.assertEqual(out["skipped_listed"], 1)
            self.assertEqual([r["name"] for r in sk["items"]], ["优优1.mp4"])
            self.assertEqual(sk["items"][0]["source"], "local")
            self.assertIn("未命中乱码规则", sk["items"][0]["reason"])
            self.assertEqual(sk["total"]["local"], 1)

    def test_apply_batch_renames_and_undo_restores_once(self):
        with tempfile.TemporaryDirectory() as td:
            a = os.path.join(td, "54.mp4")
            b = os.path.join(td, "26.mp4")
            for f in (a, b):
                with open(f, "wb") as fh:
                    fh.write(b"video")
            items = [
                {"id": "a1", "source": "local", "path": a, "name": "54.mp4",
                 "size": 5, "category": "numeric", "status": "suggested",
                 "suggested": "甲一.mp4", "error": "", "updated": 0},
                {"id": "b1", "source": "local", "path": b, "name": "26.mp4",
                 "size": 5, "category": "numeric", "status": "suggested",
                 "suggested": "乙二.mp4", "error": "", "updated": 0}]
            rs._items = items
            rs._items_loaded = True
            with mock.patch.object(rs.paths, "state",
                                   lambda n="": os.path.join(td, n)),                  mock.patch.object(rs, "sync_ledger", return_value=(0, 0)):
                out = asyncio.run(rs.apply_batch(
                    [{"id": "a1", "newName": "甲一.mp4"},
                     {"id": "b1", "newName": "乙二.mp4"}]))
                self.assertTrue(out["ok"], out)
                self.assertEqual(out["renamed"], 2)
                self.assertEqual(out["failed"], [])
                self.assertTrue(out["undo"]["available"])
                self.assertEqual(out["undo"]["count"], 2)
                self.assertTrue(os.path.isfile(os.path.join(td, "甲一.mp4")))
                self.assertTrue(os.path.isfile(os.path.join(td, "乙二.mp4")))
                self.assertEqual(items[0]["status"], "done")
                # 撤销：名字与条目状态都还原
                un = asyncio.run(rs.undo_last())
                self.assertTrue(un["ok"], un)
                self.assertEqual(un["undone"], 2)
                self.assertTrue(os.path.isfile(a))
                self.assertTrue(os.path.isfile(b))
                self.assertFalse(os.path.exists(os.path.join(td, "甲一.mp4")))
                self.assertEqual(items[0]["status"], "suggested")
                self.assertEqual(items[0]["suggested"], "甲一.mp4")
                self.assertEqual(items[0]["name"], "54.mp4")
                self.assertFalse(un["undo"]["available"])  # 只保留一次撤销
                again = asyncio.run(rs.undo_last())
                self.assertFalse(again["ok"])

    def test_apply_batch_conflict_not_renamed(self):
        with tempfile.TemporaryDirectory() as td:
            a = os.path.join(td, "54.mp4")
            with open(a, "wb") as fh:
                fh.write(b"video")
            with open(os.path.join(td, "占位.mp4"), "wb") as fh:
                fh.write(b"other")
            items = [{"id": "c1", "source": "local", "path": a,
                      "name": "54.mp4", "size": 5, "category": "numeric",
                      "status": "suggested", "suggested": "占位.mp4",
                      "error": "", "updated": 0}]
            rs._items = items
            rs._items_loaded = True
            with mock.patch.object(rs.paths, "state",
                                   lambda n="": os.path.join(td, n)):
                out = asyncio.run(rs.apply_batch(
                    [{"id": "c1", "newName": "占位.mp4"}]))
            self.assertTrue(out["ok"])
            self.assertEqual(out["renamed"], 0)
            self.assertEqual(out["skipped_conflict"], 1)
            self.assertEqual(len(out["failed"]), 1)
            self.assertTrue(os.path.isfile(a))
            self.assertFalse(out["undo"]["available"])

    def test_template_has_result_page_parts(self):
        html = (pathlib.Path(__file__).parent.parent
                / "templates/rename.html").read_text(encoding="utf-8")
        for label in ("待重命名", "仅看已识别", "命中原因", "查看范围",
                      "已选", "项冲突", "执行重命名", "撤销上一次",
                      "已跳过 ·", "不改名", "跳过", "恢复"):
            self.assertIn(label, html)
        for fn in ("rnSetView", "rnComputeConflicts", "rnApply", "rnUndo",
                   "rnSkippedRow", "rnToggleSkip", "/api/rename/apply",
                   "/api/rename/undo", "skipped", "undo"):
            self.assertIn(fn, html)
        # 冲突行标红样式与底部固定条
        self.assertIn("tr.rn-row.conflict", html)
        self.assertIn("position: sticky", html)
        self.assertIn("rn-sel-summary", html)
class QueueStateTest(unittest.TestCase):
    """残留 running 重置 / 旧 error 清空 / 未配置视觉模型时不逐条打错误。"""

    def setUp(self):
        self._old = (rs._items, rs._items_loaded, rs._queue_task,
                     dict(rs._queue_state))
        rs._items, rs._items_loaded = [], True
        rs._queue_task = None
        rs._queue_state.update(running=False, paused_disk=False, current="", error="")
        self._td = tempfile.TemporaryDirectory()
        self.td = self._td.name
        self._patches = [
            mock.patch.object(rs.paths, "state",
                              lambda n="": os.path.join(self.td, "state", n)),
            mock.patch.object(rs.paths, "secrets",
                              lambda n="": os.path.join(self.td, "secrets", n)),
        ]
        for p in self._patches:
            p.start()

    def tearDown(self):
        for p in self._patches:
            p.stop()
        self._td.cleanup()
        rs._items, rs._items_loaded, rs._queue_task, st = self._old
        rs._queue_state.clear()
        rs._queue_state.update(st)

    def _item(self, **kw):
        d = {"id": "i1", "source": "cloud", "path": "/onedrive/yello/50.mp4",
             "name": "50.mp4", "size": 1, "category": "hash",
             "status": "running", "suggested": "", "error": "", "updated": 0}
        d.update(kw)
        return d

    def _write_items(self, items):
        os.makedirs(os.path.join(self.td, "state"), exist_ok=True)
        with open(os.path.join(self.td, "state", ".rename_items.json"),
                  "w", encoding="utf-8") as f:
            json.dump(items, f, ensure_ascii=False)

    def _disk_items(self):
        with open(os.path.join(self.td, "state", ".rename_items.json"),
                  encoding="utf-8") as f:
            return json.load(f)

    def test_load_items_resets_stale_running_and_clears_old_error(self):
        self._write_items([self._item(status="running",
                                      error="未配置视觉模型（base_url/model）")])
        rs._items_loaded = False
        items = rs.load_items()
        self.assertEqual(items[0]["status"], "pending")
        self.assertEqual(items[0]["error"], "")
        disk = self._disk_items()  # 落盘也归位，避免下次启动又变回 running
        self.assertEqual(disk[0]["status"], "pending")
        self.assertEqual(disk[0]["error"], "")

    def test_start_queue_unconfigured_returns_clear_message(self):
        self._write_items([
            self._item(status="pending"),
            self._item(id="i2", path="/onedrive/yello/51.mp4", name="51.mp4",
                       status="failed", error="旧错")])
        rs._items_loaded = False

        async def go():
            return rs.start_queue()
        out = asyncio.run(go())
        self.assertFalse(out["ok"])
        self.assertIn("未配置视觉模型", out["message"])
        self.assertIn("Base URL", out["message"])
        self.assertIn("模型", out["message"])
        self.assertIn("API Key", out["message"])
        self.assertIsNone(rs._queue_task)  # 没起队列
        items = rs.load_items()  # 也没给每条打错误
        self.assertEqual([r["status"] for r in items], ["pending", "failed"])
        self.assertEqual(items[1]["error"], "旧错")

    def test_queue_run_processes_reset_running_and_clears_old_error(self):
        rs.save_config("https://gw.example/v1", "m1", "", "", "k")
        self._write_items([self._item(
            status="running", error="未配置视觉模型（base_url/model）", updated=100)])
        rs._items_loaded = False

        async def fake_extract(path, source):
            return [b"img"]

        async def fake_call(images, old_name):
            return "作者-服装场景"

        async def go():
            with mock.patch.object(rs, "extract_montage", fake_extract), \
                 mock.patch.object(rs, "call_model", fake_call), \
                 mock.patch.object(rs, "_disk_paused", return_value=False), \
                 mock.patch("asyncio.sleep", new=mock.AsyncMock()):
                out = rs.start_queue()
                await rs._queue_task
                return out
        out = asyncio.run(go())
        self.assertTrue(out["ok"])
        it = rs.load_items()[0]
        self.assertEqual(it["status"], "suggested")
        self.assertEqual(it["error"], "")
        self.assertTrue(it["suggested"])

    def test_process_one_clears_old_error_on_success(self):
        rs.save_config("https://gw.example/v1", "m1", "", "", "k")
        it = self._item(status="failed", error="未配置视觉模型（base_url/model）")
        rs._items = [it]

        async def fake_extract(path, source):
            return [b"img"]

        async def fake_call(images, old_name):
            return "作者-服装场景"

        with mock.patch.object(rs, "extract_montage", fake_extract), \
             mock.patch.object(rs, "call_model", fake_call):
            asyncio.run(rs._process_one(it))
        self.assertEqual(it["status"], "suggested")
        self.assertEqual(it["error"], "")

    def test_process_one_clears_old_error_before_new_failure(self):
        rs.save_config("https://gw.example/v1", "m1", "", "", "k")
        it = self._item(status="failed", error="旧配置报错")
        rs._items = [it]

        async def fake_extract(path, source):
            return [b"img"]

        async def fake_call(images, old_name):
            raise RuntimeError("模型返回 500")

        with mock.patch.object(rs, "extract_montage", fake_extract), \
             mock.patch.object(rs, "call_model", fake_call):
            asyncio.run(rs._process_one(it))
        self.assertEqual(it["status"], "failed")
        self.assertEqual(it["error"], "模型返回 500")

    def test_process_one_unconfigured_skips_extract(self):
        it = self._item(status="pending")
        rs._items = [it]
        calls = []

        async def fake_extract(path, source):
            calls.append(path)
            return [b"img"]

        with mock.patch.object(rs, "extract_montage", fake_extract):
            asyncio.run(rs._process_one(it))
        self.assertEqual(calls, [])  # 没配模型不白抽帧
        self.assertEqual(it["status"], "failed")
        self.assertIn("未配置视觉模型", it["error"])
        self.assertIn("Base URL", it["error"])

    def test_queue_run_unconfigured_does_not_mark_items_failed(self):
        self._write_items([self._item(status="pending")])
        rs._items_loaded = False
        asyncio.run(rs._queue_run())
        self.assertEqual(rs.load_items()[0]["status"], "pending")
        qs = rs.queue_status()
        self.assertFalse(qs["running"])
        self.assertIn("未配置视觉模型", qs["error"])

    def test_call_model_unconfigured_lists_missing(self):
        with self.assertRaises(RuntimeError) as cm:
            asyncio.run(rs.call_model([b"x"], "a.mp4"))
        self.assertIn("未配置视觉模型", str(cm.exception))
        self.assertIn("Base URL", str(cm.exception))
        self.assertIn("API Key", str(cm.exception))

    def test_merge_scan_stale_running_becomes_pending(self):
        rs._items = [self._item(status="running", error="旧错")]
        n = rs._merge_scan("cloud", [{"path": "/onedrive/yello/50.mp4",
                                      "name": "50.mp4", "size": 1,
                                      "category": "hash"}], 0)
        self.assertEqual(n, 1)
        self.assertEqual(rs._items[0]["status"], "pending")
        self.assertEqual(rs._items[0]["error"], "")


class NameSpecTest(unittest.TestCase):
    """命名规格自定义模板：校验 / 匹配 / classify_name 带 spec / AI 指令。"""

    def test_spec_error(self):
        self.assertEqual(rs.spec_error(""), "")
        self.assertEqual(rs.spec_error("   "), "")
        self.assertEqual(rs.spec_error("优优-{描述}"), "")
        self.assertEqual(rs.spec_error("{作者}-{描述}"), "")
        # 不成对的单个花括号当字面量，不报错
        self.assertEqual(rs.spec_error("优优-{描述"), "")
        self.assertEqual(rs.spec_error("{作者}-{描述}}"), "")
        err = rs.spec_error("{服装}-{描述}")
        self.assertIn("不认识的占位符", err)
        # 裁决二：只要有错必带有效序行号前缀（单行也带）
        self.assertEqual(err, "第1行：不认识的占位符 {服装}，只支持 {作者} {描述}")
        err2 = rs.spec_error("优优-")
        self.assertIn("至少要包含一个占位符", err2)
        # 多模板：一行一个，逐行校验；多行报错带行号，单模板文案与旧版一致
        self.assertEqual(rs.spec_error("{作者}-{描述}\n优优-{描述}"), "")
        self.assertEqual(rs.spec_error("{作者}-{描述}\n\n优优-{描述}"), "")  # 空行忽略
        err3 = rs.spec_error("{作者}-{描述}\n{服装}-{描述}")
        self.assertEqual(err3, "第2行：不认识的占位符 {服装}，只支持 {作者} {描述}")
        self.assertIn("占位符", rs.spec_error("{作者}-{描述}\n优优-"))

    def test_spec_matches(self):
        self.assertTrue(rs.spec_matches("优优-白丝 cos.mp4", "优优-{描述}"))
        self.assertFalse(rs.spec_matches("优优1.mp4", "优优-{描述}"))
        self.assertTrue(rs.spec_matches("台北娜娜-红色高跟鞋 #白丝.mp4", "{作者}-{描述}"))
        self.assertFalse(rs.spec_matches("50.mp4", "优优-{描述}"))
        # 作者段可含空格（designer 裁决）：Ms Ahri / Delight 778 算符合；
        # 分隔符两侧空格忽略（七崽 - Cos…）；仍不含 -/—/–，且至少一个非空白字符
        self.assertTrue(rs.spec_matches("台北-娜娜-白丝.mp4", "{作者}-{描述}"))
        self.assertTrue(rs.spec_matches("Ms Ahri-红色高跟鞋.mp4", "{作者}-{描述}"))
        self.assertTrue(rs.spec_matches("Delight 778-白丝.mp4", "{作者}-{描述}"))
        self.assertTrue(rs.spec_matches("七崽 - Cos 白丝.mp4", "{作者}-{描述}"))
        self.assertTrue(rs.spec_matches("台北 娜娜.mp4", "{作者}"))
        self.assertFalse(rs.spec_matches("台北—娜娜.mp4", "{作者}"))
        self.assertFalse(rs.spec_matches("台-北.mp4", "{作者}"))
        self.assertFalse(rs.spec_matches(" -白丝.mp4", "{作者}-{描述}"))
        # 大小写敏感；固定前缀按字面匹配
        self.assertFalse(rs.spec_matches("YY-白丝.mp4", "yy-{描述}"))
        self.assertTrue(rs.spec_matches("YY-白丝.mp4", "YY-{描述}"))
        self.assertTrue(rs.spec_matches("白丝.mp4", "{描述}"))
        self.assertFalse(rs.spec_matches("优优-.mp4", "优优-{描述}"))  # 描述至少 1 字符
        self.assertFalse(rs.spec_matches("优优-白丝.mp4", ""))  # 空模板不启用规格
        # 多模板：符合任意一行即命中（老单模板配置天然兼容）
        multi = "优优-{描述}\n{作者}-{描述}"
        self.assertTrue(rs.spec_matches("优优-白丝.mp4", multi))
        self.assertTrue(rs.spec_matches("台北娜娜-白丝.mp4", multi))
        self.assertFalse(rs.spec_matches("台北娜娜-白丝.mp4", "优优-{描述}\n小美-{描述}"))

    def test_classify_with_spec(self):
        spec = "优优-{描述}"
        self.assertIsNone(rs.classify_name("优优-白丝.mp4", spec))
        self.assertEqual(rs.classify_name("优优1.mp4", spec), "spec")
        self.assertEqual(rs.classify_name("50.mp4", spec), "numeric")  # 内置细分原因保留
        self.assertEqual(rs.classify_name("rrzaihanm (1).mp4", spec), "random")  # 剥尾后判本体
        self.assertEqual(rs.classify_name("IMG_1249.MP4", spec), "serial")
        self.assertEqual(rs.classify_name("合ie-白丝.mp4", spec), "spec")
        # 内置明确乱名优先（designer 裁决）：即使符合 {作者}-{描述} 模板也不放行
        self.assertEqual(
            rs.classify_name("跳跳羊-00.11.19.570-00.22.41.451-seg2.mp4",
                             "{作者}-{描述}"), "recording")
        # 好名+括号尾：剥尾后本体合规格 → 跳过，不再因 (1) 判异类
        self.assertIsNone(
            rs.classify_name("台北娜娜-红色高跟鞋 (1).mp4", "{作者}-{描述}"))
        # 多模板：只符合任意一行中任意一个即跳过；全不符才判 spec；内置乱名仍优先
        multi = "优优-{描述}\n{作者}-{描述}"
        self.assertIsNone(rs.classify_name("台北娜娜-白丝.mp4", multi))
        self.assertEqual(rs.classify_name("台北娜娜-白丝.mp4",
                                          "优优-{描述}\n小美-{描述}"), "spec")
        self.assertEqual(
            rs.classify_name("跳跳羊-00.11.19.570-00.22.41.451-seg2.mp4", multi),
            "recording")
        # 空格作者/分隔符两侧空格不误判：内置未命中 + 符合规格 → 跳过
        self.assertIsNone(rs.classify_name("Ms Ahri-红色高跟鞋.mp4", "{作者}-{描述}"))
        self.assertIsNone(rs.classify_name("七崽 - Cos 白丝.mp4", "{作者}-{描述}"))
        # 默认参数 / 空模板 / 非法模板 = 原行为
        self.assertIsNone(rs.classify_name("优优1.mp4"))
        self.assertIsNone(rs.classify_name("优优1.mp4", ""))
        self.assertIsNone(rs.classify_name("优优1.mp4", "{服装}"))

    def test_build_messages_with_spec(self):
        msgs = rs.build_messages("我的提示词", ["QUJD"], "50.mp4", spec="优优-{描述}")
        sys_msg = msgs[0]["content"]
        self.assertIn("我的提示词", sys_msg)
        self.assertIn("优优-{描述}", sys_msg)
        self.assertIn("{作者}", sys_msg)
        self.assertIn("{描述}", sys_msg)
        self.assertIn("原样保留", sys_msg)
        # 多模板指令：两个模板都列出，并说明任选其一
        m = rs.build_messages("我的提示词", ["QUJD"], "50.mp4",
                              spec="{作者}-{描述}\n优优-{描述}")
        self.assertIn("{作者}-{描述}", m[0]["content"])
        self.assertIn("优优-{描述}", m[0]["content"])
        self.assertIn("任意一个", m[0]["content"])
        # 空 / 非法 spec：原提示词保持不动
        for spec in ("", "   ", "{服装}"):
            m = rs.build_messages("我的提示词", ["QUJD"], "50.mp4", spec=spec)
            self.assertEqual(m[0]["content"], "我的提示词")
        self.assertEqual(rs.build_messages("p", [], "a.mp4")[0]["content"], "p")

    def test_config_name_spec_roundtrip(self):
        with tempfile.TemporaryDirectory() as td:
            with mock.patch.object(rs.paths, "state",
                                   lambda n="": os.path.join(td, "state", n)), \
                 mock.patch.object(rs.paths, "secrets",
                                   lambda n="": os.path.join(td, "secrets", n)):
                self.assertEqual(rs.load_config()["name_spec"], "")  # 老配置无 key
                rs.save_config(name_spec="优优-{描述}")
                self.assertEqual(rs.load_config()["name_spec"], "优优-{描述}")
                self.assertEqual(rs.public_config()["name_spec"], "优优-{描述}")
                rs.save_config(model="m2")  # None = 不改已存值
                self.assertEqual(rs.load_config()["name_spec"], "优优-{描述}")
                rs.save_config(name_spec="")  # 显式清空
                self.assertEqual(rs.load_config()["name_spec"], "")


class NameSpecApiTest(unittest.TestCase):
    """接口：/api/rename/spec/preview 与 /api/rename/config 的 name_spec 校验。"""

    def setUp(self):
        self._old = (rs._items, rs._items_loaded, rs._skipped_loaded,
                     dict(rs._skipped_cache))
        self._td = tempfile.TemporaryDirectory()
        self.td = self._td.name
        self._patches = [
            mock.patch.object(rs.paths, "state",
                              lambda n="": os.path.join(self.td, "state", n)),
            mock.patch.object(rs.paths, "secrets",
                              lambda n="": os.path.join(self.td, "secrets", n)),
        ]
        for p in self._patches:
            p.start()
        os.makedirs(os.path.join(self.td, "state"), exist_ok=True)

    def tearDown(self):
        for p in self._patches:
            p.stop()
        self._td.cleanup()
        rs._items, rs._items_loaded, rs._skipped_loaded, cache = self._old
        rs._skipped_cache = cache

    class _Req:
        def __init__(self, body):
            self._body = body

        async def json(self):
            return self._body

    def _preview(self, template):
        from routers import rename as r
        return asyncio.run(r.rename_spec_preview(self._Req({"template": template})))

    def _save(self, body):
        from routers import rename as r
        return asyncio.run(r.rename_config_save(self._Req(body)))

    def test_preview_empty_samples(self):
        rs._items, rs._items_loaded = [], True
        out = self._preview("优优-{描述}")
        self.assertTrue(out["ok"] and out["valid"] and out["active"])
        self.assertEqual(out["error"], "")
        self.assertEqual(out["samples"], [])

    def test_preview_invalid(self):
        out = self._preview("{服装}-{描述}")
        self.assertFalse(out["ok"])
        self.assertFalse(out["valid"])
        self.assertFalse(out["active"])
        self.assertIn("不认识的占位符", out["error"])
        self.assertEqual(out["samples"], [])

    def test_preview_all_same_class_samples(self):
        # P0 提前终止后语义不变：600 条全同类样本仍正确取首 3 条（无异类可替换）
        samples = [f"优优-第{i}期夏日甜点.mp4" for i in range(600)]
        out = rs.spec_preview("{作者}-{描述}", samples=samples)
        self.assertTrue(out["ok"])
        self.assertEqual([s["name"] for s in out["samples"]], samples[:3])
        self.assertTrue(all(s["match"] for s in out["samples"]))
        miss = [f"乱码文件第{i}期.mp4" for i in range(50)]
        out = rs.spec_preview("{作者}-{描述}", samples=miss)
        self.assertEqual([s["name"] for s in out["samples"]], miss[:3])
        self.assertTrue(all(not s["match"] for s in out["samples"]))

    def test_preview_early_stop_semantics(self):
        # 首 3 条已混合 → 立即停（classify 只跑 3 次），结果与全量扫描一致
        samples = ["优优-夏日.mp4", "无分隔乱码.mp4", "作者君-海滩.mp4"] +                   [f"优优-第{i}期.mp4" for i in range(600)]
        with mock.patch.object(rs, "classify_name", wraps=rs.classify_name) as spy:
            out = rs.spec_preview("{作者}-{描述}", samples=samples)
        self.assertEqual([s["name"] for s in out["samples"]], samples[:3])
        self.assertEqual(spy.call_count, 3)
        # 首 3 条全同类、异类在末尾 → 找到第一个异类即停，并替换第 3 条（_pick_samples 语义）
        samples = [f"优优-第{i}期.mp4" for i in range(599)] + ["无分隔乱码.mp4"]
        out = rs.spec_preview("{作者}-{描述}", samples=samples)
        self.assertEqual(out["samples"][0]["name"], samples[0])
        self.assertEqual(out["samples"][1]["name"], samples[1])
        self.assertEqual(out["samples"][2]["name"], "无分隔乱码.mp4")
        self.assertFalse(out["samples"][2]["match"])

    def test_preview_name_test_cases(self):
        # spec §5.2 六例：判定必须走 classify_name（内置优先），不许只看模板匹配
        # 先放一条扫描样本污染全局：samples 非空时 test 仍须用传入的 name（防循环变量遮蔽回归）
        rs._items = [{"id": "p", "name": "别名-样本.mp4", "status": "pending"}]
        rs._items_loaded = True
        tpl = "{作者}-{描述}" + chr(10) + "优优-{描述}"
        def _t(name, template=tpl):
            from routers import rename as r
            return asyncio.run(r.rename_spec_preview(self._Req({"template": template, "name": name})))
        out = _t("优优-夏日海滩.jpg")
        self.assertEqual(out["test"]["result"], "match")
        self.assertEqual(out["test"]["matchedIndex"], 2)
        self.assertEqual(out["test"]["matchedTemplate"], "优优-{描述}")
        self.assertEqual(_t("乱码123xyz")["test"]["result"], "spec_miss")
        out = _t("ScreenRecording_20250101-123456.mp4", "{描述}")
        self.assertEqual(out["test"]["result"], "builtin_hit")
        self.assertEqual(out["test"]["category"], "recording")
        self.assertEqual(_t("优优-夏日海滩.jpg", "")["test"]["result"], "builtin_clean")
        out = _t("IMG_1249.MP4", "")
        self.assertEqual(out["test"]["result"], "builtin_hit")
        self.assertEqual(out["test"]["category"], "serial")
        out = _t("x.mp4", "{名名}")
        self.assertFalse(out["valid"])
        self.assertIsNone(out.get("test"))
        # 不带 name 的老请求：无 test 判定、旧字段不变（设置页回归，合法/非法模板均然）
        out = self._preview(tpl)
        self.assertNotIn("test", out)
        self.assertIn("samples", out)
        out = self._preview("{服装}-{描述}")
        self.assertFalse(out["valid"])
        self.assertNotIn("test", out)
        # 裁决二：不带 name 的响应也多出 errorRow（旧字段不变，设置页不读该字段）；单行也带第1行前缀
        self.assertEqual(set(out), {"ok", "valid", "active", "error", "samples", "errorRow"})
        self.assertEqual(out["errorRow"], 1)
        self.assertTrue(out["error"].startswith("第1行："))
        # 裁决二四例：行号一律有效序（空行不占号）
        out = self._preview("{作者}-{描述}" + chr(10) + chr(10) + "{服装}-{描述}")
        self.assertEqual(out["errorRow"], 2)
        self.assertTrue(out["error"].startswith("第2行：不认识的占位符 {服装}"), out["error"])
        out = self._preview(chr(10) + "{服装}-{描述}" + chr(10) + "优优-{描述}")
        self.assertEqual(out["errorRow"], 1)
        self.assertTrue(out["error"].startswith("第1行："), out["error"])
        out = self._preview(chr(10) + "{服装}-{描述}" + chr(10))
        self.assertEqual(out["errorRow"], 1)
        out = self._preview(tpl)
        self.assertIsNone(out["errorRow"])
        # 裁决一专项：交换顺序仍报最具体那条（优优-{描述}），平手取最早
        out = _t("优优-夏日海滩.jpg", "优优-{描述}" + chr(10) + "{作者}-{描述}")
        self.assertEqual(out["test"]["matchedIndex"], 1)
        out = _t("甲-乙.jpg", "{作者}-{描述}" + chr(10) + "{描述}-{作者}")
        self.assertEqual(out["test"]["matchedIndex"], 1)
        # 带 name 但 trim 后为空：test=null、校验仍正常
        out = _t("   ")
        self.assertTrue(out["valid"])
        self.assertIsNone(out["test"])

    def test_preview_with_real_samples(self):
        rs._items = [
            {"id": "a", "name": "优优-白丝 cos.mp4", "status": "pending"},
            {"id": "b", "name": "优优1.mp4", "status": "pending"},
            {"id": "c", "name": "50.mp4", "status": "pending"},
        ]
        rs._items_loaded = True
        sk = os.path.join(self.td, "state", ".rename_skipped.json")
        with open(sk, "w", encoding="utf-8") as f:
            json.dump({"cloud": [{"name": "台北娜娜-红色高跟鞋.mp4"}],
                       "local": [{"name": "50.mp4"}]}, f, ensure_ascii=False)
        out = self._preview("优优-{描述}")
        self.assertTrue(out["ok"] and out["valid"] and out["active"])
        self.assertEqual(len(out["samples"]), 3)
        by = {s["name"]: s["match"] for s in out["samples"]}
        self.assertEqual(len(by), 3)
        self.assertTrue(by["优优-白丝 cos.mp4"])
        # 按原顺序取 3 条：优优-白丝(命中) + 优优1(不命中) + 50(不命中)
        self.assertEqual([(s["name"], s["match"]) for s in out["samples"]],
                         [("优优-白丝 cos.mp4", True),
                          ("优优1.mp4", False),
                          ("50.mp4", False)])
        # 两种结果都展示
        self.assertIn(True, by.values())
        self.assertIn(False, by.values())
        # 空模板 = 内置规则（优优-白丝 与 优优1 都是正常名，50 是 numeric）
        out0 = self._preview("")
        self.assertTrue(out0["ok"] and out0["valid"])
        self.assertFalse(out0["active"])
        by0 = {s["name"]: s["match"] for s in out0["samples"]}
        self.assertEqual(len(by0), 3)
        self.assertTrue(by0["优优1.mp4"])
        self.assertFalse(by0["50.mp4"])
        # 真实 {作者}-{描述} 模板：前 3 条里两种状态都有，按原顺序
        out2 = self._preview("{作者}-{描述}")
        self.assertEqual([(s["name"], s["match"]) for s in out2["samples"]],
                         [("优优-白丝 cos.mp4", True),
                          ("优优1.mp4", False),
                          ("50.mp4", False)])
        # 全是同一种结果时，用另一种结果的 1 条替换最后一条：
        # 前 3 条全命中（优优-白丝/台北娜娜/优优1），后面还有 50 不命中
        rs._items = [
            {"id": "a", "name": "优优-白丝.mp4"},
            {"id": "b", "name": "台北娜娜-红色高跟鞋.mp4"},
            {"id": "c", "name": "樱桃-白丝.mp4"},
            {"id": "d", "name": "50.mp4"},
            {"id": "e", "name": "26.mp4"},
        ]
        rs._items_loaded = True
        out2b = self._preview("{作者}-{描述}")
        self.assertEqual([(s["name"], s["match"]) for s in out2b["samples"]],
                         [("优优-白丝.mp4", True),
                          ("台北娜娜-红色高跟鞋.mp4", True),
                          ("50.mp4", False)])
        # 空模板走的也是同一条判定（内置规则）：前 3 条都是正常名，第 4 条 50.mp4
        # 是乱码 → 用 50 替换最后一条，两种结果都展示
        out4 = self._preview("")
        self.assertEqual([(s["name"], s["match"]) for s in out4["samples"]],
                         [("优优-白丝.mp4", True),
                          ("台北娜娜-红色高跟鞋.mp4", True),
                          ("50.mp4", False)])
        self.assertFalse(out4["active"])
        # 优优1 不在前 3 条里，但同样按内置规则跳过
        self.assertIsNone(rs.classify_name("优优1.mp4", ""))

    def test_preview_without_skipped_file_tolerated(self):
        rs._items = [{"id": "a", "name": "优优-白丝.mp4"}]
        rs._items_loaded = True
        self.assertFalse(os.path.exists(
            os.path.join(self.td, "state", ".rename_skipped.json")))
        out = self._preview("优优-{描述}")
        self.assertEqual(out["samples"], [{"name": "优优-白丝.mp4", "match": True}])

    def test_config_saves_name_spec_and_rejects_invalid(self):
        rs.save_config("https://gw.example/v1", "m1", "提示")
        out = self._save({"name_spec": "优优-{描述}"})
        self.assertTrue(out["ok"])
        self.assertEqual(rs.load_config()["name_spec"], "优优-{描述}")
        self.assertEqual(rs.load_config()["model"], "m1")
        # 非法：ok=false 且旧值不被覆盖，其它字段也不动
        bad = self._save({"name_spec": "{服装}-{描述}", "model": "hack"})
        self.assertFalse(bad["ok"])
        self.assertIn("不认识的占位符", bad["message"])
        cfg = rs.load_config()
        self.assertEqual(cfg["name_spec"], "优优-{描述}")
        self.assertEqual(cfg["model"], "m1")
        # 缺席 = 不改已存值
        self.assertTrue(self._save({"model": "m2"})["ok"])
        self.assertEqual(rs.load_config()["name_spec"], "优优-{描述}")
        # 清空回内置规则
        self.assertTrue(self._save({"name_spec": ""})["ok"])
        self.assertEqual(rs.load_config()["name_spec"], "")

    def test_scan_uses_configured_name_spec(self):
        with tempfile.TemporaryDirectory() as td:
            dl = os.path.join(td, "downloads", "tg")
            os.makedirs(dl)
            for rel in ("54.mp4", "优优1.mp4", "优优-白丝.mp4"):
                with open(os.path.join(dl, rel), "wb") as f:
                    f.write(b"x" * 10)
            rs._items, rs._items_loaded = [], True
            rs._skipped_loaded, rs._skipped_cache = False, {}
            with mock.patch.object(rs.paths, "state",
                                   lambda n="": os.path.join(td, n)), \
                 mock.patch.object(rs.paths, "downloads", lambda n="": dl), \
                 mock.patch.object(rs.paths, "secrets",
                                   lambda n="": os.path.join(td, "secrets", n)):
                rs.save_config(name_spec="优优-{描述}")
                out = rs.scan_local(dl)
            self.assertTrue(out["ok"])
            cats = {r["name"]: r["category"] for r in rs._items}
            self.assertEqual(cats["54.mp4"], "numeric")
            self.assertEqual(cats["优优1.mp4"], "spec")
            self.assertNotIn("优优-白丝.mp4", cats)  # 符合规格，跳过
            self.assertEqual(out["skipped_normal"], 1)

    def test_settings_has_name_spec_card_and_rename_has_spec_label(self):
        root = pathlib.Path(__file__).parent.parent
        settings = (root / "templates/settings.html").read_text(encoding="utf-8")
        for label in ("nameSpecCard()", 'id="ns-spec-status"', 'id="ns-spec-switch"',
                      'id="ns-tpl-add"', 'id="ns-test-input"', 'id="ns-test-result"',
                      'id="vm-name-spec-err"', 'id="ns-spec-cancel"', 'id="ns-spec-save"',
                      "一行一个模板", "符合任意一个就跳过", "命名规格",
                      "多模板支持", "点击插入占位符", "模板匹配规则与示例",
                      "规则测试", "@mousedown.prevent",
                      "errorRow", "保存配置", "/api/rename/spec/preview",
                      "规格已更新，重新扫描后生效"):
            self.assertIn(label, settings)
        # 图二重做后旧 textarea 与旧保存文案不得残留；§12 去重后样例区也删了
        self.assertNotIn('id="vm-name-spec"', settings)
        self.assertNotIn("保存命名规格", settings)
        self.assertNotIn("ns-samples", settings)
        self.assertNotIn("fillTest", settings)
        self.assertNotIn("先到「乱码重命名」页扫描一次", settings)
        rename = (root / "templates/rename.html").read_text(encoding="utf-8")
        # 异类标签表（designer 03:35 定稿）：细分原因统一挂「异类」badge 下
        for label in ("numeric: '数字名'", "tg_file_id: 'TG 文件无扩展名'",
                      "source: '来源站堆标签',", "recording: '录屏分段'",
                      "underscore: '下划线堆叠',", "dup_suffix: '重复下载后缀'",
                      "spec: '不符合规格'", ">异类</span>"):
            self.assertIn(label, rename)
        self.assertNotIn("纯数字", rename)
        self.assertNotIn("TG 文件 ID", rename)
        self.assertNotIn("不符合自定义规格", rename)
