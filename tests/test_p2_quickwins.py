# -*- coding: utf-8 -*-
"""阶段B-3 P2 快赢批回归（docs/bug-hunt-2027-01-01.md §三/§四）：

- core/state_io.save_json：tmp 名唯一（同进程并发不互踩）、非 UTF-8 文件名
  （孤代理字符）不再 UnicodeEncodeError 且往返保真。
- routers/rename config/confirm：非 dict / 非法 JSON body 返回 400 而非裸 500。
- routers/media sign：ttl 非整数/负数返回 400。
- services/rename_service：纯大小写改名不误杀；dedupe_name 穷举失败抛错不返原名。
- core/state 上传锁：引用归零即淘汰、字典有上限（_archive_upload_lock_ctx）。
- services/multidisk mark_lost/clear_lost：锁内读改写 + 原子写，并发不丢更新。
- 前端静态守卫：spotlight 不再把 URL 拼进 onclick JS 串、归档轮询序号守卫、
  library_cloud 自动刷新响应前复查搜索序号、browse 页 esc 兜底真转义。
"""
import asyncio
import os
import sys
import tempfile
import threading
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _read(rel):
    with open(os.path.join(REPO_ROOT, rel), encoding="utf-8") as fh:
        return fh.read()


class SaveJsonConcurrencyTest(unittest.TestCase):
    def test_concurrent_same_path_writes_do_not_clobber_tmp(self):
        from core.state_io import load_json, save_json
        with tempfile.TemporaryDirectory() as td:
            path = os.path.join(td, "state.json")
            errors = []

            def worker(n):
                try:
                    for _ in range(20):
                        save_json(path, {"n": n, "pad": "x" * 2000})
                except Exception as e:  # noqa: BLE001
                    errors.append(e)

            threads = [threading.Thread(target=worker, args=(i,)) for i in range(6)]
            for t in threads:
                t.start()
            for t in threads:
                t.join()
            self.assertEqual(errors, [])
            data = load_json(path)  # 最终文件必须是完整 JSON（不是被踩烂的 tmp 拼凑）
            self.assertIn(data["n"], range(6))
            leftovers = [f for f in os.listdir(td) if ".tmp." in f]
            self.assertEqual(leftovers, [])

    def test_non_utf8_filename_surrogate_roundtrip(self):
        from core.state_io import load_json, save_json
        # Linux scandir 对非法字节名返回孤代理字符名（\udcff = 字节 0xFF）
        bad_name = "bad\udcff.mp4"
        obj = {"items": [{"name": bad_name}]}
        with tempfile.TemporaryDirectory() as td:
            path = os.path.join(td, "state.json")
            save_json(path, obj)  # 不得 UnicodeEncodeError
            self.assertEqual(load_json(path), obj)  # 往返保真（搜索/渲染能认出原名）


class RenameRouterBadBodyTest(unittest.TestCase):
    def _req(self, body):
        class Req:
            async def json(self):
                if isinstance(body, Exception):
                    raise body
                return body
        return Req()

    def test_config_non_dict_and_bad_json_return_400(self):
        from routers.rename import rename_config_save
        for body in ([], "x", 42, ValueError("bad json")):
            resp = asyncio.run(rename_config_save(self._req(body)))
            self.assertEqual(resp.status_code, 400, repr(body))

    def test_confirm_non_dict_and_bad_json_return_400(self):
        from routers.rename import rename_confirm
        for body in ([], "x", ValueError("bad json")):
            resp = asyncio.run(rename_confirm(self._req(body)))
            self.assertEqual(resp.status_code, 400, repr(body))


class MediaSignTtlTest(unittest.TestCase):
    def _sign(self, body):
        from routers.media import api_media_sign

        class Req:
            async def json(self):
                return body
        return asyncio.run(api_media_sign(Req()))

    def test_bad_ttl_return_400(self):
        for ttl in ("abc", "1.5x", -5, [1]):
            resp = self._sign({"uniqueIds": ["x"], "ttl": ttl})
            self.assertEqual(resp.status_code, 400, repr(ttl))

    def test_good_ttl_still_ok(self):
        resp = self._sign({"uniqueIds": ["x"], "ttl": "60"})
        # 成功走普通 dict 返回（FastAPI 200），不是 JSONResponse
        self.assertEqual(getattr(resp, "status_code", 200), 200)
        self.assertTrue(resp["ok"])


class RenameLocalCaseOnlyTest(unittest.TestCase):
    def _confirm(self, td, files, clean):
        from services import rename_service as rs
        item = {"id": "x", "path": os.path.join(td, files[0]), "name": files[0],
                "status": "suggested", "suggested": clean, "error": "", "updated": 0}
        with mock.patch.object(rs, "sync_ledger", return_value=(0, 0)), \
             mock.patch.object(rs, "_save_items", lambda: None):
            return rs._confirm_local(item, clean)

    def test_case_only_rename_not_killed(self):
        from services import rename_service as rs  # noqa: F401
        with tempfile.TemporaryDirectory() as td:
            with open(os.path.join(td, "A.mp4"), "w") as fh:
                fh.write("data")
            out = self._confirm(td, ["A.mp4"], "a.mp4")
            self.assertTrue(out["ok"], out)
            self.assertTrue(os.path.isfile(os.path.join(td, "a.mp4")))
            # Windows 大小写不敏感卷上 A.mp4/a.mp4 是同一文件，内容完好即改名成功
            with open(os.path.join(td, "a.mp4"), encoding="utf-8") as fh:
                self.assertEqual(fh.read(), "data")

    def test_exact_same_name_blocked(self):
        with tempfile.TemporaryDirectory() as td:
            with open(os.path.join(td, "A.mp4"), "w") as fh:
                fh.write("data")
            out = self._confirm(td, ["A.mp4"], "A.mp4")
            self.assertFalse(out["ok"])
            self.assertIn("相同", out["message"])

    def test_conflict_with_other_file_blocked(self):
        with tempfile.TemporaryDirectory() as td:
            for n in ("A.mp4", "b.mp4"):
                with open(os.path.join(td, n), "w") as fh:
                    fh.write("data")
            out = self._confirm(td, ["A.mp4"], "B.mp4")  # b.mp4 已存在（大小写折叠撞车）
            self.assertFalse(out["ok"])
            self.assertTrue(os.path.isfile(os.path.join(td, "A.mp4")))


class DedupeExhaustedTest(unittest.TestCase):
    def test_exhausted_raises_instead_of_returning_original(self):
        from services.rename_service import dedupe_name
        taken = {"a.mp4"} | {f"a-{i}.mp4" for i in range(2, 1000)}
        with self.assertRaises(ValueError):
            dedupe_name("a.mp4", taken)


class ArchiveUploadLockTest(unittest.TestCase):
    def test_lock_entry_evicted_after_use(self):
        from core.state import _ARCHIVE_UPLOAD_LOCKS, _archive_upload_lock_ctx

        async def main():
            async with _archive_upload_lock_ctx("/dir/File.mp4"):
                self.assertEqual(len(_ARCHIVE_UPLOAD_LOCKS), 1)  # 同路径小写归一同条目
            self.assertEqual(_ARCHIVE_UPLOAD_LOCKS, {})  # 用完即弃，不再只增不减

        asyncio.run(main())

    def test_same_path_serializes_different_paths_parallel(self):
        from core.state import _archive_upload_lock_ctx

        async def main():
            order = []

            async def job(tag, path):
                async with _archive_upload_lock_ctx(path):
                    order.append(tag + "-in")
                    await asyncio.sleep(0.05)
                    order.append(tag + "-out")

            await asyncio.gather(job("a", "/x.mp4"), job("b", "/X.MP4"),
                                 job("c", "/y.mp4"))
            # a/b 同路径（大小写折叠）必须串行，区间不重叠（c 可插在中间）
            self.assertLess(order.index("a-in"), order.index("a-out"))
            self.assertLess(order.index("a-out"), order.index("b-in"))
            self.assertLess(order.index("b-in"), order.index("b-out"))

        asyncio.run(main())

    def test_prune_caps_dict(self):
        from core.state import _ARCHIVE_UPLOAD_LOCKS, _archive_upload_lock_prune
        saved_max = None
        from core import state as st
        saved_max = st._ARCHIVE_UPLOAD_LOCKS_MAX
        st._ARCHIVE_UPLOAD_LOCKS_MAX = 2
        try:
            for i in range(5):
                _ARCHIVE_UPLOAD_LOCKS[f"/f{i}.mp4"] = [asyncio.Lock(), 0]
            _archive_upload_lock_prune()
            self.assertLessEqual(len(_ARCHIVE_UPLOAD_LOCKS), 2)
        finally:
            st._ARCHIVE_UPLOAD_LOCKS_MAX = saved_max
            _ARCHIVE_UPLOAD_LOCKS.clear()


class MultidiskLostLockTest(unittest.TestCase):
    def test_mark_clear_and_concurrent_marks(self):
        from services import multidisk
        with tempfile.TemporaryDirectory() as td:
            lost_path = os.path.join(td, ".migration_lost.json")
            with mock.patch.object(multidisk, "_lost_file", lambda: lost_path):
                errors = []

                def worker(base):
                    try:
                        for i in range(15):
                            multidisk.mark_lost(f"u{base}-{i}", filename=f"f{i}.mp4")
                    except Exception as e:  # noqa: BLE001
                        errors.append(e)

                threads = [threading.Thread(target=worker, args=(b,)) for b in range(4)]
                for t in threads:
                    t.start()
                for t in threads:
                    t.join()
                self.assertEqual(errors, [])
                items = multidisk.lost_files()  # 无锁读改写会丢更新：60 条应全在
                self.assertEqual(len(items), 60)
                multidisk.clear_lost("u0-0")
                self.assertNotIn("u0-0", multidisk.lost_files())
                self.assertEqual(len(multidisk.lost_files()), 59)
                import json
                with open(lost_path, encoding="utf-8") as fh:
                    self.assertIn("items", json.load(fh))


class FrontendGuardTest(unittest.TestCase):
    def test_spotlight_no_dynamic_onclick_js_string(self):
        src = _read("static/js/app.js")
        self.assertNotIn("onclick=\"location.href='\" + tUrl", src)
        self.assertNotIn("onclick=\"location.href='\" + lUrl", src)
        self.assertNotIn("window.open('\" + targetUrl", src)
        self.assertIn("closest('button[data-url]')", src)

    def test_archive_poll_sequence_guard(self):
        src = _read("static/js/app.js")
        self.assertIn("archPollSeq", src)
        self.assertIn("if (seq !== archPollSeq) return null;", src)

    def test_library_cloud_refresh_rechecks_search(self):
        src = _read("templates/library_cloud.html")
        self.assertIn("startSeq", src)
        self.assertIn("响应前复查", src)

    def test_browse_esc_fallback_really_escapes(self):
        src = _read("templates/browse.html")
        self.assertIn("__browseEsc", src)
        self.assertNotIn("function (s) { return String(s); }", src)


if __name__ == "__main__":
    unittest.main()
