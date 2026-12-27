# -*- coding: utf-8 -*-
"""白图/黑图检测与抽帧替换测试（unittest，无 Pillow 依赖，走 ffmpeg）。"""
import asyncio
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from services import thumb_frame_service as tf


def _jpeg(color=None, noise=False):
    if noise:
        src = "nullsrc=s=64x64,noise=alls=100:allf=t+u,format=yuv420p"
    else:
        src = f"color=c={color}:s=64x64"
    proc = subprocess.run(
        ["ffmpeg", "-hide_banner", "-loglevel", "error", "-f", "lavfi",
         "-i", src, "-frames:v", "1", "-f", "image2pipe",
         "-vcodec", "mjpeg", "-"],
        stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=30)
    assert proc.returncode == 0 and proc.stdout
    return proc.stdout


_HAS_FFMPEG = shutil.which("ffmpeg") is not None


class BlankDetectTest(unittest.TestCase):
    @unittest.skipUnless(_HAS_FFMPEG, "需要 ffmpeg，当前环境未安装")
    def test_blank_white_black_pure(self):
        self.assertTrue(tf.is_blank_image(_jpeg("white")))
        self.assertTrue(tf.is_blank_image(_jpeg("0xFAFAFA")))
        self.assertTrue(tf.is_blank_image(_jpeg("black")))
        self.assertTrue(tf.is_blank_image(_jpeg("0x050505")))
        self.assertTrue(tf.is_blank_image(_jpeg("0x808080")))   # 纯色
        self.assertTrue(tf.is_blank_image(_jpeg("0xC81E1E")))   # 纯色片头

    @unittest.skipUnless(_HAS_FFMPEG, "需要 ffmpeg，当前环境未安装")
    def test_normal_and_dark_scene_not_blank(self):
        self.assertFalse(tf.is_blank_image(_jpeg(noise=True)))
        self.assertFalse(tf.is_blank_stats(18.0, 14.0))    # 暗场低均值高方差
        self.assertFalse(tf.is_blank_stats(240.0, 20.0))   # 雪景带内容
        self.assertFalse(tf.is_blank_stats(128.0, 40.0))

    def test_blank_stats_thresholds(self):
        self.assertTrue(tf.is_blank_stats(255.0, 0.5))
        self.assertTrue(tf.is_blank_stats(0.0, 0.5))
        self.assertTrue(tf.is_blank_stats(100.0, 1.0))
        self.assertFalse(tf.is_blank_stats(100.0, 3.0))

    def test_seek_points(self):
        self.assertEqual(tf.seek_points(100), [10.0, 25.0, 50.0])
        self.assertEqual(tf.seek_points(0), [5.0, 15.0, 30.0])
        self.assertEqual(tf.seek_points(None), [5.0, 15.0, 30.0])

    @unittest.skipUnless(_HAS_FFMPEG, "需要 ffmpeg，当前环境未安装")
    def test_verdict_cached(self):
        with tempfile.TemporaryDirectory() as td:
            with mock.patch.object(tf.paths, "cache",
                                   lambda name="": os.path.join(td, name)):
                tf._verdicts.clear()
                tf._verdicts_loaded = True
                self.assertTrue(tf.thumb_is_blank("uid-white", _jpeg("white")))
                # 缓存命中：同一 uid 传正常图也返回已缓存判定
                self.assertTrue(tf.thumb_is_blank("uid-white", _jpeg(noise=True)))
                tf._verdicts.clear()

    def test_extract_failure_degrades(self):
        res = asyncio.run(tf.extract_best_frame("/nonexistent/x.mp4", 100,
                                                total_timeout=10))
        self.assertIsNone(res)
        res = asyncio.run(tf.frame_replacement("uid-not-exist-xyz"))
        self.assertIsNone(res)

    @unittest.skipUnless(_HAS_FFMPEG, "需要 ffmpeg，当前环境未安装")
    def test_cache_roundtrip(self):
        with tempfile.TemporaryDirectory() as td:
            with mock.patch.object(tf.paths, "cache",
                                   lambda name="": os.path.join(td, name)):
                data = _jpeg(noise=True)
                tf._store_cache("uid-cache-1", data)
                self.assertEqual(tf.cached_frame("uid-cache-1"), data)
                self.assertIsNone(tf.cached_frame("uid-cache-none"))

    def test_is_video_document_mime(self):
        self.assertTrue(tf._is_video("movie.bin", "video/mp4", "document"))
        self.assertTrue(tf._is_video("a.mp4", "", "document"))
        self.assertFalse(tf._is_video("a.zip", "application/zip", "document"))


class CloudFrameThumbTest(unittest.TestCase):
    def setUp(self):
        tf._cloud_inflight.clear()
        tf._cloud_failed.clear()

    def test_non_video_and_empty_not_scheduled(self):
        async def run():
            self.assertFalse(tf.schedule_cloud_frame("/onedrive/a.zip"))
            self.assertFalse(tf.schedule_cloud_frame(""))
            self.assertIsNone(await tf.cloud_frame_thumb("/onedrive/a.txt"))
        asyncio.run(run())

    @unittest.skipUnless(_HAS_FFMPEG, "需要 ffmpeg，当前环境未安装")
    def test_cloud_frame_extracts_and_caches(self):
        data = _jpeg(noise=True)
        with tempfile.TemporaryDirectory() as td:
            with mock.patch.object(tf.paths, "cache",
                                   lambda name="": os.path.join(td, name)), \
                 mock.patch.object(tf, "_cloud_direct_url",
                                   new=mock.AsyncMock(return_value="https://x/v.mp4")), \
                 mock.patch.object(tf, "extract_best_frame",
                                   new=mock.AsyncMock(return_value=(data, 42.0))):
                got = asyncio.run(tf.cloud_frame_thumb("/onedrive/yello/a.mp4"))
                self.assertEqual(got, data)
                # 第二次命中缓存，不再抽帧
                got2 = asyncio.run(tf.cloud_frame_thumb("/onedrive/yello/a.mp4"))
                self.assertEqual(got2, data)
                self.assertEqual(tf.extract_best_frame.await_count, 1)

    @unittest.skipUnless(_HAS_FFMPEG, "需要 ffmpeg，当前环境未安装")
    def test_has_cached_cloud_frame_for_card_priority(self):
        # 补图成功刷新消失回归：卡片靠 has_cached 判优先源，键须与缓存一致
        data = _jpeg(noise=True)
        with tempfile.TemporaryDirectory() as td:
            with mock.patch.object(tf.paths, "cache",
                                   lambda name="": os.path.join(td, name)):
                self.assertFalse(tf.has_cached_cloud_frame("/onedrive/yello/50.mp4"))
                tf._store_cache(tf.cloud_frame_key("/onedrive/yello/50.mp4"), data)
                self.assertTrue(tf.has_cached_cloud_frame("/onedrive/yello/50.mp4"))
                self.assertFalse(tf.has_cached_cloud_frame(""))
        # 模板须把已缓存抽帧图放在网盘/TG 缩略图分支之前
        tpl = open(os.path.join(os.path.dirname(__file__), "..",
                                "templates/partials/_cloud_cards.html"),
                   encoding="utf-8").read()
        self.assertLess(tpl.index("_frame_cached"), tpl.index("f.ol_thumb"))
        # 详细按钮：开详情弹窗，抽帧选封面在详情里
        self.assertIn("data-cloud-detail-btn", tpl)
        self.assertIn(">详细</button>", tpl)
        js = open(os.path.join(os.path.dirname(__file__), "..",
                               "static/js/app.js"), encoding="utf-8").read()
        self.assertIn("window.__frameCloudFile", js)

    def test_cloud_frame_failure_cooldown(self):
        with tempfile.TemporaryDirectory() as td:
            with mock.patch.object(tf.paths, "cache",
                                   lambda name="": os.path.join(td, name)), \
                 mock.patch.object(tf, "_cloud_direct_url",
                                   new=mock.AsyncMock(return_value="")):
                got = asyncio.run(tf.cloud_frame_thumb("/onedrive/yello/b.mp4"))
                self.assertIsNone(got)
                # 冷却期内不重复入队
                async def again():
                    return tf.schedule_cloud_frame("/onedrive/yello/b.mp4")
                self.assertFalse(asyncio.run(again()))


if __name__ == "__main__":
    unittest.main()


class CloudFrameBatchTest(unittest.TestCase):
    def setUp(self):
        tf._cloud_inflight.clear()
        tf._cloud_failed.clear()
        tf._cloud_batches.clear()

    @unittest.skipUnless(_HAS_FFMPEG, "需要 ffmpeg，当前环境未安装")
    def test_batch_progress_and_force_reextract(self):
        data = _jpeg(noise=True)
        with tempfile.TemporaryDirectory() as td:
            with mock.patch.object(tf.paths, "cache",
                                   lambda name="": os.path.join(td, name)), \
                 mock.patch.object(tf, "_cloud_direct_url",
                                   new=mock.AsyncMock(return_value="https://x/v.mp4")), \
                 mock.patch.object(tf, "extract_best_frame",
                                   new=mock.AsyncMock(return_value=(data, 42.0))):
                async def run():
                    st = tf.start_cloud_frame_batch(
                        [{"path": "/onedrive/yello/a.mp4", "filename": "a.mp4"},
                         {"path": "/onedrive/yello/a.mp4", "filename": "a.mp4"},
                         {"path": "/onedrive/yello/b.mp4", "filename": "b.mp4"}])
                    self.assertEqual(st["total"], 2)  # 去重
                    for _ in range(100):
                        cur = tf.cloud_frame_batch_status(st["id"])
                        if cur["finished"]:
                            break
                        await asyncio.sleep(0.02)
                    self.assertTrue(cur["finished"])
                    self.assertEqual((cur["done"], cur["failed"]), (2, 0))
                    # 不强制：命中缓存不再抽
                    st2 = tf.start_cloud_frame_batch(
                        [{"path": "/onedrive/yello/a.mp4", "filename": "a.mp4"}])
                    for _ in range(100):
                        cur2 = tf.cloud_frame_batch_status(st2["id"])
                        if cur2["finished"]:
                            break
                        await asyncio.sleep(0.02)
                    self.assertTrue(cur2["items"][0]["cached"])
                    # 强制：绕缓存重抽
                    st3 = tf.start_cloud_frame_batch(
                        [{"path": "/onedrive/yello/a.mp4", "filename": "a.mp4"}],
                        force=True)
                    for _ in range(100):
                        cur3 = tf.cloud_frame_batch_status(st3["id"])
                        if cur3["finished"]:
                            break
                        await asyncio.sleep(0.02)
                    self.assertEqual(cur3["done"], 1)
                    self.assertFalse(cur3["items"][0]["cached"])
                asyncio.run(run())
                self.assertEqual(tf.extract_best_frame.await_count, 3)


class CloudMergeOpenlistOnlyTest(unittest.TestCase):
    def test_external_files_merged_deduped(self):
        from services import archive_service as arc
        ledger = [{
            "id": "j1", "filename": "a.mp4", "remote_dir": "/onedrive/yello",
            "remote_path": "/onedrive/yello/a.mp4", "cloud_path": "/onedrive/yello/a.mp4",
            "status": "archived", "archivedTimestamp": 100.0, "sizeBytes": 10,
        }, {
            "id": "j2", "filename": "gone.mp4", "remote_dir": "/onedrive/yello",
            "remote_path": "/onedrive/yello/gone.mp4", "cloud_path": "/onedrive/yello/gone.mp4",
            "status": "missing", "archivedTimestamp": 90.0, "sizeBytes": 10,
        }]
        idx = {"ok": True, "complete": True,
               "files": {"/onedrive/yello/a.mp4": 10,
                         "/onedrive/yello/sub/direct.mp4": 2048},
               "files_meta": {"/onedrive/yello/sub/direct.mp4":
                              {"size": 2048, "thumb": "https://x/t.jpg",
                               "modified": "2026-12-25T01:00:00Z"}}}
        with mock.patch.dict(arc._ARCHIVE_CONFIG, {"defaultDir": "/onedrive/yello"}), \
             mock.patch.object(arc, "_openlist_tree_index",
                               new=mock.AsyncMock(return_value=idx)):
            out = asyncio.run(arc._merge_openlist_only_rows(list(ledger)))
        paths = [r["remote_path"] for r in out]
        self.assertEqual(paths.count("/onedrive/yello/a.mp4"), 1)  # 不重复
        self.assertIn("/onedrive/yello/sub/direct.mp4", paths)     # 台账外展示
        self.assertIn("/onedrive/yello/gone.mp4", paths)           # 失效记录保留
        ext = next(r for r in out if r["remote_path"].endswith("direct.mp4"))
        self.assertEqual(ext["source"], "openlist")
        self.assertFalse(ext["in_ledger"])
        self.assertEqual(ext["status"], "archived")
        self.assertTrue(ext["ol_thumb"])
