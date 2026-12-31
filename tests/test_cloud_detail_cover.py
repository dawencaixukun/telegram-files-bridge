# -*- coding: utf-8 -*-
"""云端视频详情弹窗 + 多帧选封面测试。"""
import asyncio
import os
import pathlib
import tempfile
import time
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
        tf._cover_tasks.clear()
        tf._cloud_failed.clear()

    def test_background_job_persists_and_select_writes_cover(self):
        frames = [{"seek": float(i * 10 + 5), "data": b"jpeg-%d" % i,
                   "blank": i == 0} for i in range(6)]
        async def run():
            with tempfile.TemporaryDirectory() as td:
                with mock.patch.object(tf.paths, "cache",
                                       lambda name="": os.path.join(td, name)), \
                     mock.patch.object(tf, "_cloud_direct_url",
                                       new=mock.AsyncMock(return_value="https://x/v.mp4")), \
                     mock.patch.object(tf, "probe_duration",
                                       new=mock.AsyncMock(return_value=600.0)), \
                     mock.patch.object(tf, "extract_candidate_frames",
                                       new=mock.AsyncMock(return_value=frames)):
                    path = "/onedrive/yello/50.mp4"
                    self.assertEqual(tf.cover_job_status(path)["state"], "none")
                    st = tf.start_cloud_cover_job(path, "50.mp4")
                    self.assertEqual(st["state"], "running")
                    # 进行中不重复抽
                    st2 = tf.start_cloud_cover_job(path, "50.mp4")
                    self.assertEqual(st2["state"], "running")
                    self.assertEqual(len(tf._cover_tasks), 1)
                    await tf._cover_tasks[path]
                    st = tf.cover_job_status(path)
                    self.assertEqual(st["state"], "done")
                    self.assertEqual(len(st["items"]), 6)
                    self.assertEqual(st["duration"], 600.0)
                    token = st["token"]
                    # 候选落盘：清内存任务后仍在（模拟重启）
                    tf._cover_tasks.clear()
                    self.assertEqual(tf.cover_job_status(path)["state"], "done")
                    self.assertEqual(tf.cover_candidate_frame(token, 3), b"jpeg-3")
                    self.assertIsNone(tf.cover_candidate_frame(token, 99))
                    self.assertFalse(tf.select_cloud_cover(
                        "/onedrive/yello/other.mp4", token, 3))
                    self.assertTrue(tf.select_cloud_cover(path, token, 3))
                    self.assertTrue(tf.has_cached_cloud_frame(path))
                    self.assertEqual(tf.cached_cloud_frame(path), b"jpeg-3")
                    # 非 force 不重抽已有候选
                    self.assertEqual(
                        tf.start_cloud_cover_job(path, "50.mp4")["state"], "done")
        asyncio.run(run())

    def test_failed_job_and_interrupted_running(self):
        async def run():
            with tempfile.TemporaryDirectory() as td:
                with mock.patch.object(tf.paths, "cache",
                                       lambda name="": os.path.join(td, name)), \
                     mock.patch.object(tf, "_cloud_direct_url",
                                       new=mock.AsyncMock(return_value="")):
                    path = "/onedrive/yello/b.mp4"
                    tf.start_cloud_cover_job(path, "b.mp4")
                    await tf._cover_tasks[path]
                    st = tf.cover_job_status(path)
                    self.assertEqual(st["state"], "failed")
                    self.assertTrue(st["error"])
                    # 重启中断：meta running 但无内存任务 -> failed
                    tf._save_cover_meta(path, {"path": path, "state": "running",
                                               "batch": 0, "items": []})
                    self.assertEqual(tf.cover_job_status(path)["state"], "failed")
        asyncio.run(run())
        res = tf.start_cloud_cover_job("/onedrive/a.zip", "a.zip")
        self.assertEqual(res["state"], "failed")

    def test_expired_unpicked_deleted_picked_kept(self):
        async def run():
            with tempfile.TemporaryDirectory() as td:
                with mock.patch.object(tf.paths, "cache",
                                       lambda name="": os.path.join(td, name)):
                    for name, picked in (("old.mp4", False), ("keep.mp4", True)):
                        path = "/onedrive/yello/" + name
                        d = tf._cover_dir(path)
                        os.makedirs(d)
                        with open(os.path.join(d, "frame-0.jpg"), "wb") as fh:
                            fh.write(b"x")
                        tf._save_cover_meta(path, {
                            "path": path, "state": "done", "batch": 0,
                            "duration": 60.0, "picked": picked,
                            "items": [{"index": 0, "seek": 5.0,
                                       "blank": False, "file": "frame-0.jpg"}],
                            "created": time.time() - 3700})
                    self.assertEqual(
                        tf.cover_job_status("/onedrive/yello/old.mp4")["state"],
                        "expired")
                    self.assertFalse(os.path.exists(
                        tf._cover_dir("/onedrive/yello/old.mp4")))
                    st = tf.cover_job_status("/onedrive/yello/keep.mp4")
                    self.assertEqual(st["state"], "done")
                    self.assertEqual(st["expires_at"], 0.0)
        asyncio.run(run())

    def test_direct_fail_falls_back_to_download_temp(self):
        frames = [{"seek": 5.0, "data": b"jpeg-x", "blank": False}]
        async def run():
            with tempfile.TemporaryDirectory() as td:
                tmp = os.path.join(td, "dl.mp4")
                with open(tmp, "wb") as fh:
                    fh.write(b"video")
                extract = mock.AsyncMock(side_effect=[[], frames])
                with mock.patch.object(tf.paths, "cache",
                                       lambda name="": os.path.join(td, name)), \
                     mock.patch.object(tf, "_cloud_direct_url",
                                       new=mock.AsyncMock(return_value="https://x/v.mp4")), \
                     mock.patch.object(tf, "probe_duration",
                                       new=mock.AsyncMock(side_effect=[0.0, 120.0])), \
                     mock.patch.object(tf, "extract_candidate_frames", new=extract), \
                     mock.patch.object(tf, "_download_temp",
                                       new=mock.AsyncMock(return_value=tmp)):
                    path = "/onedrive/yello/frag.mp4"
                    tf.start_cloud_cover_job(path, "frag.mp4")
                    await tf._cover_tasks[path]
                    st = tf.cover_job_status(path)
                    self.assertEqual(st["state"], "done")
                    self.assertEqual(st["duration"], 120.0)
                    self.assertGreater(st["expires_at"], time.time())
                    self.assertFalse(os.path.exists(tmp))  # 临时文件已删
        asyncio.run(run())


class DetailUiWiringTest(unittest.TestCase):
    def test_card_click_opens_detail(self):
        tpl = (ROOT / "templates/partials/_cloud_cards.html").read_text(encoding="utf-8")
        self.assertEqual(tpl.count("__openCloudDetail"), 3)  # 缩略图 + 文件名 + 详细按钮
        self.assertIn("data-cloud-detail-btn", tpl)

    def test_detail_modal_and_candidates_ui(self):
        page = (ROOT / "templates/library_cloud.html").read_text(encoding="utf-8")
        for marker in ("cloudDetailModal", "cdCandidates", "cdCoverBtn",
                       "抽多帧选封面", "frameSelectMode"):
            self.assertIn(marker, page)
        js = (ROOT / "static/js/app.js").read_text(encoding="utf-8")
        for marker in ("__openCloudDetail", "__closeCloudDetail",
                       "__cloudDetailCover", "__cloudDetailPickCover",
                       "/library/cloud/detail", "/library/cloud/cover/candidates", "/library/cloud/cover/status",
                       "/library/cloud/cover/select", "scrollY"):
            self.assertIn(marker, js)

    def test_pick_cover_preview_cache_bust_keeps_query_intact(self):
        # 回归（gtask_b94ad518b4）：select 返回的 frame_url 已带 ?path=，
        # 主预览拼缓存戳若用裸 '?v=' 会把 ?v= 吃进 path 参数 → frame-thumb 404
        # → 选完封面主预览仍显示「暂无封面图」。必须按是否已有 ? 选择 &/?。
        js = (ROOT / "static/js/app.js").read_text(encoding="utf-8")
        self.assertNotIn("d.frame_url + '?v='", js)
        self.assertIn("d.frame_url.indexOf('?')", js)
        self.assertIn("cdSetPreview(bust", js)

    def test_detail_routes_registered(self):
        src = (ROOT / "routers/library.py").read_text(encoding="utf-8")
        for route in ('"/library/cloud/detail"',
                      '"/library/cloud/cover/candidates"',
                      '"/library/cloud/cover/status"',
                      '"/library/cloud/cover/candidate"',
                      '"/library/cloud/cover/select"'):
            self.assertIn(route, src)


if __name__ == "__main__":
    unittest.main()


class SeamlessLoadingWiringTest(unittest.TestCase):
    """无感加载回归（gtask_3e0308ebfc）：搜索打字自动拉完分页、不再靠手点「加载更多」；
    滚动哨兵自动续载；任务列表空闲时慢轮询兜底（新提交任务自动出现）。"""

    @classmethod
    def setUpClass(cls):
        cls.page = (ROOT / "templates/library_cloud.html").read_text(encoding="utf-8")
        cls.js = (ROOT / "static/js/app.js").read_text(encoding="utf-8")
        cls.tasks_table = (ROOT / "templates/partials/_tasks_table.html").read_text(encoding="utf-8")
        cls.router = (ROOT / "routers/library.py").read_text(encoding="utf-8")

    def test_search_watch_and_load_all_wiring(self):
        # ⑧（2026-12-31）：搜索改服务端化后旧口径失效——ensureAllLoaded 全量分页删除、
        # 防抖 300ms 改 600ms + composition 门禁；哨兵/watch/清空语义保留。
        for marker in ("onFilterChange", "armSentinel",
                       "IntersectionObserver",
                       "$watch", 'x-init="init()"', "clearSearch", "scrollListTop",
                       "runServerSearch", "onCompStart", "onCompEnd", "_debounceSearch",
                       "searchQ", "_searchSeq"):
            self.assertIn(marker, self.page)
        self.assertNotIn("ensureAllLoaded: async function", self.page)
        self.assertNotIn("正在自动加载全部分页", self.page)
        # 防抖按 ⑧ 口径 600ms
        self.assertIn("}, 600);", self.page)

    def test_sentinel_rearmed_after_swap(self):
        self.assertIn("armSentinel()", self.page)
        self.assertIn("_sentinelBusy = false", self.page)

    def test_tasks_idle_slow_poll(self):
        # 空闲不再停表：10s 慢轮询兜底，新提交任务无感出现
        self.assertIn("schedule(10000)", self.tasks_table)
        # 网页下载面板空闲同样慢轮询（4s 快 / 10s 慢二段式）
        self.assertIn("self.active > 0 ? 4000 : 10000", self.js)

    def test_count_recomputed_after_load_all(self):
        # evaluator 真机打回（080bb2d）：搜「奶」全量拉完后顶部计数仍卡在中途算出的 0。
        # 根因：visibleCount() 读 DOM 卡数，Alpine 不追踪 DOM 读取，加载完成不重算。
        # 修法：_countEpoch 响应式计数在加载结束/追加卡片后 bump，visibleCount 触它。
        self.assertIn("_countEpoch: 0", self.page)
        self.assertIn("var _epoch = this._countEpoch;", self.page)
        self.assertIn("._countEpoch++;", self.page)  # ⑧ 后 bump 点在 runServerSearch/_reloadCardsArea
        self.assertIn("d._countEpoch++;", self.page)  # afterSwap（手动加载更多）同步

    def test_search_clear_button_resets_immediately(self):
        groups = (ROOT / "templates/partials/_cloud_groups.html").read_text(encoding="utf-8")
        self.assertIn('@click="clearSearch()"', groups)
        self.assertNotIn("@click=\"q=''\"", groups)

    def test_partial_passes_cloud_files_for_count(self):
        # 「共 0 个归档文件」假数字根因：局部刷新片段没传 cloud_files，兜底文案 |length=0
        self.assertIn('"cloud_files": cloud_files', self.router)

class ExternalPlayerStreamTest(unittest.TestCase):
    """点 PotPlayer/VLC 只唤起外部播放器，不再让网页内嵌流双拉（gtask_6c92d56bb6）。"""

    @classmethod
    def setUpClass(cls):
        cls.js = (ROOT / "static/js/app.js").read_text(encoding="utf-8")

    def test_external_player_toasts_and_stops_page_stream(self):
        # 成功 toast 带播放器名；失败文案固定且不关弹窗（保留复制链接手动打开的路）
        self.assertIn("'已调起 ' + label + ' 播放'", self.js)
        self.assertIn("调起失败，可复制链接手动打开", self.js)
        launch = self.js[self.js.index("function __externalPlayerLabel"):
                         self.js.index("/* ---------------- Telegram FloodWait")]
        self.assertIn("potplayer://", launch)
        self.assertIn("vlc://", launch)
        self.assertIn("window.__closeCloudVideo();", launch)
        # 地址未回时只记意图不内嵌播，fetch 回来直接调起外部（不给 <video> 设 src）
        self.assertIn("cloudVideoExternalIntent = app;", self.js)
        self.assertIn("if (cloudVideoExternalIntent) {", self.js)
        self.assertIn("window.__launchExternalPlayer(intentApp);", self.js)

    def test_web_play_path_unchanged(self):
        play_start = self.js.index("window.__playCloudVideo = function")
        play_seg = self.js[play_start:self.js.index("window.__closeCloudVideo = function", play_start)]
        self.assertIn("video.src = proxyUrl;", play_seg)
        self.assertIn(".play()", play_seg)
        # 复制链接不走停播逻辑
        copy_seg = self.js[self.js.index("window.__copyStreamUrl"):self.js.index("function __externalPlayerLabel")]
        self.assertNotIn("__closeCloudVideo", copy_seg)


class VisionModelDeepLinkTest(unittest.TestCase):
    """乱码页「视觉模型在设置页配置」真跳转（gtask_428abcf5a3）：
    只跳 /settings 会停在默认分类、视觉模型卡藏在命名面板里看起来像没反应。"""

    @classmethod
    def setUpClass(cls):
        cls.rename = (ROOT / "templates/rename.html").read_text(encoding="utf-8")
        cls.settings = (ROOT / "templates/settings.html").read_text(encoding="utf-8")

    def test_chip_deep_links_to_vision_model_card(self):
        self.assertIn('href="/settings#vision-model"', self.rename)
        self.assertIn("rn-vision-link:hover", self.rename)
        self.assertIn("cursor: pointer", self.rename)
        self.assertIn('id="set-vision-model"', self.settings)

    def test_settings_activates_naming_panel_and_highlights(self):
        for marker in ("applyDeepLink", "activate('naming', false)",
                       "scrollIntoView", "set-deep-highlight", "}, 1600);",
                       "h !== 'vision-model'"):
            self.assertIn(marker, self.settings)
