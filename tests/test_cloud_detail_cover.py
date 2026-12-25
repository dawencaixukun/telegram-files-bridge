# -*- coding: utf-8 -*-
"""云端视频详情弹窗 + 多帧选封面测试。"""
import asyncio
import os
import pathlib
import tempfile
import unittest
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parents[1]

from services import thumb_frame_service as tf  # noqa: E402


class CandidateSeekTest(unittest.TestCase):
    def test_six_uniform_points(self):
        pts = tf.candidate_seek_points(600)
        self.assertEqual(len(pts), 6)
        self.assertEqual(pts, sorted(pts))
        self.assertTrue(all(0 < p < 600 for p in pts))
        gaps = [round(b - a, 1) for a, b in zip(pts, pts[1:])]
        self.assertTrue(all(abs(g - gaps[0]) < 1 for g in gaps))

    def test_next_batch_shifts_frames(self):
        a = tf.candidate_seek_points(600, batch=0)
        b = tf.candidate_seek_points(600, batch=1)
        self.assertEqual(len(b), 6)
        self.assertTrue(set(a).isdisjoint(b))
        self.assertTrue(all(0 < p < 600 for p in b))

    def test_unknown_duration_fallback(self):
        self.assertEqual(len(tf.candidate_seek_points(0)), 6)
        self.assertNotEqual(tf.candidate_seek_points(0, 0),
                            tf.candidate_seek_points(0, 1))


class CoverCandidateFlowTest(unittest.TestCase):
    def setUp(self):
        tf._cover_sessions.clear()
        tf._cloud_failed.clear()

    def test_candidates_then_select_writes_cover_cache(self):
        frames = [{"seek": float(i * 10 + 5), "data": b"jpeg-%d" % i,
                   "blank": i == 0} for i in range(6)]
        with tempfile.TemporaryDirectory() as td:
            with mock.patch.object(tf.paths, "cache",
                                   lambda name="": os.path.join(td, name)), \
                 mock.patch.object(tf, "_cloud_direct_url",
                                   new=mock.AsyncMock(return_value="https://x/v.mp4")), \
                 mock.patch.object(tf, "probe_duration",
                                   new=mock.AsyncMock(return_value=600.0)), \
                 mock.patch.object(tf, "extract_candidate_frames",
                                   new=mock.AsyncMock(return_value=frames)):
                res = asyncio.run(tf.cloud_cover_candidates(
                    "/onedrive/yello/50.mp4", "50.mp4"))
                self.assertEqual(len(res["items"]), 6)
                self.assertEqual(res["duration"], 600.0)
                self.assertTrue(res["items"][0]["blank"])
                token = res["token"]
                self.assertEqual(tf.cover_candidate_frame(token, 3), b"jpeg-3")
                self.assertIsNone(tf.cover_candidate_frame(token, 99))
                # token 属于别的路径时不许套用
                self.assertFalse(tf.select_cloud_cover(
                    "/onedrive/yello/other.mp4", token, 3))
                self.assertFalse(tf.has_cached_cloud_frame("/onedrive/yello/50.mp4"))
                self.assertTrue(tf.select_cloud_cover(
                    "/onedrive/yello/50.mp4", token, 3))
                # 写入 frame_thumbs 缓存：卡片刷新优先显示这张
                self.assertTrue(tf.has_cached_cloud_frame("/onedrive/yello/50.mp4"))
                self.assertEqual(tf.cached_cloud_frame("/onedrive/yello/50.mp4"),
                                 b"jpeg-3")

    def test_non_video_and_extract_failure(self):
        res = asyncio.run(tf.cloud_cover_candidates("/onedrive/a.zip", "a.zip"))
        self.assertEqual(res["items"], [])
        with mock.patch.object(tf, "_cloud_direct_url",
                               new=mock.AsyncMock(return_value="")):
            res = asyncio.run(tf.cloud_cover_candidates(
                "/onedrive/yello/b.mp4", "b.mp4"))
        self.assertEqual(res["items"], [])
        self.assertFalse(tf.select_cloud_cover("/onedrive/yello/b.mp4", "nope", 0))


class DetailUiWiringTest(unittest.TestCase):
    def test_card_click_opens_detail(self):
        tpl = (ROOT / "templates/partials/_cloud_cards.html").read_text(encoding="utf-8")
        self.assertEqual(tpl.count("__openCloudDetail"), 2)  # 缩略图 + 文件名
        self.assertIn("data-cloud-frame-btn", tpl)           # 单卡补图保留

    def test_detail_modal_and_candidates_ui(self):
        page = (ROOT / "templates/library_cloud.html").read_text(encoding="utf-8")
        for marker in ("cloudDetailModal", "cdCandidates", "cdCoverBtn",
                       "抽多帧选封面", "frameSelectMode"):
            self.assertIn(marker, page)
        js = (ROOT / "static/js/app.js").read_text(encoding="utf-8")
        for marker in ("__openCloudDetail", "__closeCloudDetail",
                       "__cloudDetailCover", "__cloudDetailPickCover",
                       "/library/cloud/detail", "/library/cloud/cover/candidates",
                       "/library/cloud/cover/select", "scrollY"):
            self.assertIn(marker, js)

    def test_detail_routes_registered(self):
        src = (ROOT / "routers/library.py").read_text(encoding="utf-8")
        for route in ('"/library/cloud/detail"',
                      '"/library/cloud/cover/candidates"',
                      '"/library/cloud/cover/candidate"',
                      '"/library/cloud/cover/select"'):
            self.assertIn(route, src)


if __name__ == "__main__":
    unittest.main()
