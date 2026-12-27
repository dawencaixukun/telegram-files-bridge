# -*- coding: utf-8 -*-
"""pm-006 冷路径回归：云端归档页请求路径不得等待后台快照/树索引（先渲染、后台补）。"""
import asyncio
import unittest
from unittest import mock

import services.archive_service as A
import services.openlist_service as OL


class RawFilesMapNonBlockingTest(unittest.TestCase):
    def test_empty_cache_spawns_and_returns_immediately(self):
        with mock.patch.object(A, "_RAW_FILES_CACHE", {}), \
             mock.patch.object(A, "_RAW_FILES_TS", 0.0), \
             mock.patch.object(A, "_raw_files_spawn") as spawn:
            async def _boom():
                raise AssertionError("sync=False 的 _raw_files_map 不应等待 _raw_files_refresh")
            with mock.patch.object(A, "_raw_files_refresh", _boom):
                out = asyncio.run(A._raw_files_map(sync=False))
        self.assertEqual(out, {})
        spawn.assert_called_once()


class MergeOpenlistOnlyNonBlockingTest(unittest.TestCase):
    def test_no_tree_index_spawns_without_blocking(self):
        roots = ["/onedrive/yello"]
        calls = []

        async def fake_tree_index(root, wanted=None, block=False, timeout=None):
            calls.append({"root": root, "block": block})
            return None

        with mock.patch.object(A, "_cloud_scan_roots", return_value=roots), \
             mock.patch.object(A, "_openlist_tree_index", fake_tree_index), \
             mock.patch.object(A, "_openlist_tree_spawn") as spawn:
            out = asyncio.run(A._merge_openlist_only_rows([{"remote_path": "/onedrive/yello/a.mp4"}]))
        self.assertEqual(len(out), 1)
        # 只查过一次（block=False），没有第二次 block=True 干等
        self.assertEqual(calls, [{"root": "/onedrive/yello", "block": False}])
        spawn.assert_called_once_with("/onedrive/yello", None, delay=A._COLD_SPAWN_DELAY)

    def test_sync_mode_still_blocks_for_truth(self):
        roots = ["/onedrive/yello"]
        calls = []

        async def fake_tree_index(root, wanted=None, block=False, timeout=None):
            calls.append(block)
            # 首次（timeout=20）拿不到 → sync_mode 回退到 block=True(timeout=8) 等真相
            if block and timeout == 8.0:
                return {"ok": True, "files": {}, "files_meta": {}}
            return None

        with mock.patch.object(A, "_cloud_scan_roots", return_value=roots), \
             mock.patch.object(A, "_openlist_tree_index", fake_tree_index), \
             mock.patch.object(A, "_openlist_tree_spawn") as spawn:
            asyncio.run(A._merge_openlist_only_rows([], sync_mode=True))
        self.assertEqual(calls, [True, True])
        spawn.assert_not_called()


class TreeIndexNonBlockingTest(unittest.TestCase):
    def test_no_index_spawns_and_returns_none(self):
        with mock.patch.dict(OL._OPENLIST_TREE, {}, clear=True), \
             mock.patch.object(OL, "_OPENLIST_TREE_INFLIGHT", {}), \
             mock.patch.object(OL, "_openlist_tree_spawn") as spawn:
            async def _boom(*a, **k):
                raise AssertionError("block=False 且无索引时不应同步等树爬完")
            with mock.patch.object(OL, "_openlist_tree_refresh", _boom):
                got = asyncio.run(OL._openlist_tree_index("/onedrive/yello", None, block=False))
        self.assertIsNone(got)
        spawn.assert_called_once()


if __name__ == "__main__":
    unittest.main()

class WarmTemplatesTest(unittest.TestCase):
    # 这条用例要真的走到「缓存里已经有别的模板、目标模板还没编译」的路径，
    # 不能靠用例执行顺序碰运气（unittest 按类名排序，pytest 按文件顺序）。
    FILLER = "partials/_cloud_groups.html"

    def test_warm_templates_fills_cache_and_tolerates_missing(self):
        from core.templates import warm_templates, templates
        names = ["library_cloud.html", "partials/_cloud_cards.html", "no_such_template.html"]

        # 先把目标模板从缓存里踢掉——LRUCache 只有 __delitem__/clear，没有 pop
        def _evict(targets):
            for k in [k for k in list(templates.env.cache.keys()) if k[1] in targets]:
                del templates.env.cache[k]

        try:
            # 1) 先塞一个别的模板进缓存，确保后续预热是在「缓存非空」的前提下发生
            #    （warm_templates 的 190ms 冷编译路径正是在这个状态下被测到的）
            templates.env.get_template(self.FILLER)
            _evict(names[:2])
            self.assertTrue(list(templates.env.cache.keys()),
                            "预热前缓存不该是空的，否则覆盖不到「非空再预热」")
            self.assertNotIn(self.FILLER, names[:2])

            # 2) 缓存已有内容、目标又确实不在 → warm_templates 必须真的重新编译并写回
            n = warm_templates(names)
            self.assertEqual(n, 2)   # 前两个成功，缺的那个被容忍
            cached = {k[1] for k in templates.env.cache.keys()}
            self.assertIn("library_cloud.html", cached)
            self.assertIn("partials/_cloud_cards.html", cached)
            self.assertIn(self.FILLER, cached)   # 原有缓存没被清掉
        finally:
            # 别把改过的缓存状态遗留给其它用例（删掉自己塞进去的 filler）
            _evict([self.FILLER])


class OpenlistMountsSingleFlightTest(unittest.TestCase):
    def test_concurrent_calls_share_single_fetch(self):
        import services.openlist_service as OL

        calls = []

        async def fake_dirs(path):
            calls.append(path)
            await asyncio.sleep(0.05)
            return {"ok": True, "dirs": [{"name": "onedrive"}, {"name": "gd"}]}

        saved_cache = dict(OL._OPENLIST_MOUNTS_CACHE)
        OL._OPENLIST_MOUNTS_CACHE["expire"] = 0.0
        OL._OPENLIST_MOUNTS_CACHE["value"] = None
        OL._OPENLIST_MOUNTS_INFLIGHT.clear()
        try:
            # is_unmocked 需要 openlist_dirs 就是 _ORIG_OPENLIST_DIRS（否则走非缓存 mock 通道），
            # 所以两个都指向 fake_dirs 才能测到真实的 single-flight 路径
            with mock.patch.object(OL, "openlist_dirs", fake_dirs),                  mock.patch.object(OL, "_ORIG_OPENLIST_DIRS", fake_dirs):
                async def run():
                    return await asyncio.gather(OL.openlist_mounts(), OL.openlist_mounts(),
                                                OL.openlist_mounts())
                rs = asyncio.run(run())
            self.assertEqual(len(calls), 1)          # 三次并发只打一次 OpenList
            for r in rs:
                self.assertTrue(r["ok"])
                self.assertEqual(r["mounts"], ["onedrive", "gd"])
            self.assertEqual(OL._OPENLIST_MOUNTS_INFLIGHT, {})   # 完成后清掉 inflight
        finally:
            OL._OPENLIST_MOUNTS_CACHE.clear()
            OL._OPENLIST_MOUNTS_CACHE.update(saved_cache)
            OL._OPENLIST_MOUNTS_INFLIGHT.clear()


class OpenlistMountsStaleSnapshotTest(unittest.TestCase):
    def test_stale_cache_returns_immediately_and_refreshes_in_background(self):
        import services.openlist_service as OL

        calls = []

        async def fake_dirs(path):
            calls.append(path)
            await asyncio.sleep(0.05)
            return {"ok": True, "dirs": [{"name": "onedrive"}]}

        saved_cache = dict(OL._OPENLIST_MOUNTS_CACHE)
        OL._OPENLIST_MOUNTS_CACHE["expire"] = 0.0   # 过期
        OL._OPENLIST_MOUNTS_CACHE["value"] = {"ok": True, "mounts": ["onedrive", "gd"], "message": ""}
        OL._OPENLIST_MOUNTS_INFLIGHT.clear()
        try:
            with mock.patch.object(OL, "openlist_dirs", fake_dirs),                  mock.patch.object(OL, "_ORIG_OPENLIST_DIRS", fake_dirs),                  mock.patch.object(OL, "_openlist_mounts_save") as save:
                async def run():
                    # 第一次：有旧值 → 立刻返回旧值（不等 OpenList）
                    r1 = await OL.openlist_mounts()
                    # 后台刷新跑完后：内存缓存换新
                    await asyncio.sleep(0.12)
                    return r1, dict(OL._OPENLIST_MOUNTS_CACHE["value"])
                r1, after = asyncio.run(run())
            self.assertEqual(r1["mounts"], ["onedrive", "gd"])      # 旧值先顶上
            self.assertEqual(after["mounts"], ["onedrive"])          # 刷新后换新
            self.assertEqual(len(calls), 1)                          # 只打一次 OpenList
            save.assert_called_once_with(["onedrive"])               # 新值落盘
        finally:
            OL._OPENLIST_MOUNTS_CACHE.clear()
            OL._OPENLIST_MOUNTS_CACHE.update(saved_cache)
            OL._OPENLIST_MOUNTS_INFLIGHT.clear()


class VerifyingPillTemplateTest(unittest.TestCase):
    def test_cloud_cards_render_verifying_pill_when_pending(self):
        from core.config import BASE_DIR
        import os
        path = os.path.join(BASE_DIR, "templates", "partials", "_cloud_cards.html")
        with open(path, encoding="utf-8") as f:
            tpl = f.read()
        self.assertIn("f.verifyPending", tpl)
        self.assertIn("校验中", tpl)
        self.assertIn("pill verifying", tpl)

class VerifyingPillRenderTest(unittest.TestCase):
    def test_cloud_groups_partial_shows_verifying_pill(self):
        from core.templates import templates
        row = {
            "id": "x1", "filename": "demo.mp4", "remote_path": "/onedrive/yello/demo.mp4",
            "cloud_path": "/onedrive/yello/demo.mp4", "cloud_dir": "/onedrive/yello",
            "remote_dir": "/onedrive/yello", "drive": "onedrive", "status": "archived",
            "verifyPending": True, "size": "10 MB", "size_bytes": 10,
            "archived_time": "2026-12-27", "archivedTimestamp": 0,
            "openlist_url": "http://x", "source": "ledger", "in_ledger": True,
            "ol_thumb": "", "thumb": "", "thumb_uid": "", "thumb_heal": False,
            "telegramId": "", "chatId": "", "messageId": "", "uniqueId": "",
        }
        g = {"key": 0, "drive": "onedrive", "files": [row], "count": 1, "total": 1,
             "rendered": 1, "size_human": "10 MB", "missing_count": 0}
        html = templates.env.get_template("partials/_cloud_groups.html").render(drive_groups=[g])
        self.assertIn("pill verifying", html)
        self.assertIn("校验中", html)

    def test_polling_endpoint_registered_and_used_by_page(self):
        from routers import library as lib_router
        paths = {r.path for r in lib_router.router.routes}
        self.assertIn("/partials/library-cloud-cards", paths)
        import os
        from core.config import BASE_DIR
        with open(os.path.join(BASE_DIR, "templates", "library_cloud.html"), encoding="utf-8") as f:
            tpl = f.read()
        self.assertIn("cloudCardsArea", tpl)
        self.assertIn("/partials/library-cloud-cards", tpl)
