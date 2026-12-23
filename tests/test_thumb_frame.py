# -*- coding: utf-8 -*-
"""白图/黑图检测与抽帧替换测试（unittest，无 Pillow 依赖，走 ffmpeg）。"""
import asyncio
import os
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


class BlankDetectTest(unittest.TestCase):
    def test_blank_white_black_pure(self):
        self.assertTrue(tf.is_blank_image(_jpeg("white")))
        self.assertTrue(tf.is_blank_image(_jpeg("0xFAFAFA")))
        self.assertTrue(tf.is_blank_image(_jpeg("black")))
        self.assertTrue(tf.is_blank_image(_jpeg("0x050505")))
        self.assertTrue(tf.is_blank_image(_jpeg("0x808080")))   # 纯色
        self.assertTrue(tf.is_blank_image(_jpeg("0xC81E1E")))   # 纯色片头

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


if __name__ == "__main__":
    unittest.main()
