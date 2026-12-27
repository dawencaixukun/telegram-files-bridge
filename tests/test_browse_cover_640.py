# -*- coding: utf-8 -*-
"""pm-008：浏览下载页封面 640px 抽帧。

四条边界（Planner）：
1. 抽帧不触发下载 —— 没有本地文件也没有云端路径时**不入队**；
2. 不让抽帧拖慢列表 —— `/browse` 只入队不等，`browse_frame_bytes` 只读缓存；
3. 回退不能弄坏页面 —— 没有 640 就用 TG 320 原图，路由 404 而不是空 200；
4. 遮蔽联动不回归 —— mask-on 的封面规则仍命中 img.t-fg。
视觉侧（Designer）：`data-orient` 竖图 50% 30% / 横图 50% 50%，只有 640 抽帧
图才 cover 铺满，320 回退是 contain 不放大。
"""
import asyncio
import os
import unittest
from unittest import mock

from services import thumb_frame_service as tf

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _read(*parts):
    with open(os.path.join(_ROOT, *parts), encoding="utf-8") as fh:
        return fh.read()


class BrowseCoverFramesTest(unittest.TestCase):
    def setUp(self):
        tf._browse_frame_inflight.clear()
        tf._browse_frame_failed.clear()

    def test_no_download_triggered_when_no_source(self):
        """边界①：既没有本地文件也没有云端路径 → 不入队（不触发 TG 下载）。"""
        async def run():
            self.assertFalse(tf.schedule_browse_frame("uid-none", "", ""))
            self.assertFalse(tf.schedule_browse_frame("", "/tmp/x.mp4", "/onedrive/a.mp4"))
        asyncio.run(run())

    def test_cloud_path_only_is_enough(self):
        """有云端路径（已归档）就可以抽，不需要本地文件。"""
        async def run():
            with mock.patch.object(tf, "_run_browse_frame",
                                   new=mock.AsyncMock(return_value=None)):
                self.assertTrue(
                    tf.schedule_browse_frame("uid-cloud", "", "/onedrive/a.mp4"))
        asyncio.run(run())

    def test_cache_hit_skips_scheduling(self):
        """已有 640 缓存不再入队。"""
        async def run():
            with mock.patch.object(tf, "cached_frame", return_value=b"jpeg"):
                self.assertFalse(tf.schedule_browse_frame(
                    "uid-hit", "/tmp/x.mp4", "/onedrive/a.mp4"))
        asyncio.run(run())

    def test_frame_bytes_never_waits(self):
        """边界②：封面字节端点只读缓存，未命中返回 None（不等抽帧）。"""
        async def run():
            with mock.patch.object(tf, "cached_frame", return_value=None):
                self.assertIsNone(await tf.browse_frame_bytes("uid-miss"))
            with mock.patch.object(tf, "cached_frame", return_value=b"jpeg-bytes"):
                self.assertEqual(await tf.browse_frame_bytes("uid-hit"), b"jpeg-bytes")
        asyncio.run(run())

    def test_has_cached_browse_frame_uses_same_key(self):
        """640 缓存与 frame_replacement 共用 frame_thumbs（不新增第二套缓存目录）。"""
        with mock.patch.object(tf.paths, "cache", lambda name="": "/tmp/xyz/" + name):
            self.assertEqual(tf.browse_frame_cover_path("uid-k"),
                             tf._cache_path("uid-k"))
            self.assertIn("frame_thumbs", tf.browse_frame_cover_path("uid-k"))


class BrowseCoverTemplateTest(unittest.TestCase):
    def setUp(self):
        self.tpl = _read("templates", "partials", "_browse_files.html")
        self.css = _read("static", "css", "main.css")
        self.page = _read("templates", "browse.html")
        self.svc = _read("services", "browse_service.py")

    def test_template_emits_orient_and_cover_urls(self):
        """模板输出 data-orient 与 640/320 两个地址（缺宽高按横图，不写空值）。"""
        self.assertIn('data-cover-640="{{ f.frame_cover_url }}"', self.tpl)
        self.assertIn('data-cover-320=', self.tpl)
        self.assertIn("data-orient=\"{{ f.thumb_orient or 'l' }}\"", self.tpl)
        self.assertIn("_orient = \"p\" if (_tw and _th and _th > _tw) else \"l\"", self.svc)

    def test_template_keeps_320_fallback_first(self):
        """先渲染 320 原图（缓存未命中时 src 就是 /preview），640 到位后再换。"""
        self.assertIn("f.frame_cached and f.frame_cover_url", self.tpl)

    def test_css_only_640_uses_cover(self):
        """视觉：320 回退 contain 不放大；只有 640 抽帧图 cover 铺满。"""
        self.assertIn(".browse-card:not(.browse-link-card) .t-img img.t-fg "
                      "{ object-fit: contain; object-position: 50% 50%; }", self.css)
        self.assertIn('img.t-fg[data-cover-hi="1"]', self.css)
        self.assertIn('img.t-fg[data-cover-upgraded="1"]', self.css)
        self.assertIn('[data-orient="p"]', self.css)

    def test_inplace_upgrade_script_present(self):
        """前端原地替换：decoding:async + 淡入 + 失败静默保留原图。"""
        self.assertIn("window.__browseCover640Scan", self.page)
        self.assertIn("probe.decoding = 'async'", self.page)
        self.assertIn("150ms ease", self.page)
        # 404 时什么都不做（不裂图、不留空白框）
        self.assertIn("probe.onerror = function () {", self.page)

    def test_mask_rules_still_hit_cover_image(self):
        """边界④：遮蔽选择器仍命中 .browse-card .t-img img。"""
        self.assertIn('html.mask-on body[data-page="browse"] .browse-card .t-img img',
                      self.css)


class BrowseCoverRouteTest(unittest.TestCase):
    def test_route_rejects_bad_uid(self):
        """非法 uid 直接 404（不回显任何东西）。"""
        from routers import browse as br
        self.assertIsNone(br._BROWSE_UID_RE.fullmatch("../etc/passwd"))
        self.assertIsNotNone(br._BROWSE_UID_RE.fullmatch("AbC123_-xyz"))
        with mock.patch.object(br, "browse_frame_bytes",
                               new=mock.AsyncMock()) as m:
            asyncio.run(br.browse_frame_cover("../etc/passwd"))
            self.assertEqual(m.await_count, 0)

    def test_route_404_without_cache(self):
        from routers import browse as br
        with mock.patch.object(br, "browse_frame_bytes",
                               new=mock.AsyncMock(return_value=None)):
            resp = asyncio.run(br.browse_frame_cover("AbC123_-xyz"))
        self.assertEqual(resp.status_code, 404)


if __name__ == "__main__":
    unittest.main()
