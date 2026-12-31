# -*- coding: utf-8 -*-
"""M3U8 播放列表内 URL 的 SSRF 复核（阶段B-2 P1-2，bug-hunt 2027-01-01）。

修前：只有入口 URL 过 is_ssrf_safe_url，播放列表里的变体/分片/密钥/init URL
以及任何一跳 302 都不复核，且 follow_redirects=True —— 分片指向内网地址，
或公网地址 302 跳内网，服务端都会去拉。修后统一走 _ssrf_guarded_get：
每次请求前验一次、每一跳重定向再验一次，被拦就抛 RuntimeError。
"""
import asyncio
import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from services import m3u8_service as ms


class _Resp:
    def __init__(self, status_code, location="", text=""):
        self.status_code = status_code
        self.headers = {"location": location} if location else {}
        self.text = text
        self.content = text.encode("utf-8")


class _FakeClient:
    """按 URL 返回预设响应，并记录被真正请求过的 URL 列表。"""

    def __init__(self, responses, seen, *a, **kw):
        self._responses = responses
        self._seen = seen
        self._kw = kw

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    async def get(self, url, headers=None):
        self._seen.append(url)
        out = self._responses.get(url)
        if out is None:
            out = self._responses.get("*", _Resp(404))
        return out


def _patch_httpx(responses, seen):
    def factory(*a, **kw):
        return _FakeClient(responses, seen, *a, **kw)
    return mock.patch.object(ms.httpx, "AsyncClient", side_effect=factory)


class GuardedGetTest(unittest.TestCase):
    def _run(self, url, responses, safe=None):
        seen = []
        safe = safe or (lambda u: (True, ""))
        with mock.patch.object(ms, "is_ssrf_safe_url", side_effect=safe), \
             _patch_httpx(responses, seen):
            try:
                out = asyncio.run(ms._ssrf_guarded_get(
                    url, headers={}, timeout=5.0, what="分片 7"))
                err = None
            except Exception as e:  # noqa: BLE001
                out, err = None, e
        return out, err, seen

    def test_internal_url_is_blocked_before_any_request(self):
        def safe(u):
            return (False, "目标地址被 SSRF 护栏拦截（禁止访问私网/环回/保留地址：127.0.0.1）")

        out, err, seen = self._run("http://127.0.0.1:8123/seg.ts", {}, safe=safe)
        self.assertIsInstance(err, RuntimeError)
        self.assertIn("分片 7", str(err))
        self.assertIn("SSRF", str(err))
        self.assertEqual(seen, [])  # 一次网络请求都没发

    def test_plain_200_passes_and_returns_response(self):
        out, err, seen = self._run(
            "https://cdn.example.com/seg.ts",
            {"https://cdn.example.com/seg.ts": _Resp(200, text="TS")})
        self.assertIsNone(err)
        resp, final_url = out
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(final_url, "https://cdn.example.com/seg.ts")
        self.assertEqual(seen, ["https://cdn.example.com/seg.ts"])

    def test_redirect_to_internal_is_blocked_on_that_hop(self):
        # 公网 URL 302 跳内网：第一跳放行，第二跳必须被拦下且不发请求
        def safe(u):
            if "127.0.0.1" in u:
                return (False, "目标地址被 SSRF 护栏拦截（禁止访问私网/环回/保留地址：127.0.0.1）")
            return (True, "")

        out, err, seen = self._run(
            "https://cdn.example.com/seg.ts",
            {"https://cdn.example.com/seg.ts": _Resp(302, location="http://127.0.0.1:8123/secret.ts")},
            safe=safe)
        self.assertIsInstance(err, RuntimeError)
        self.assertIn("SSRF", str(err))
        self.assertEqual(seen, ["https://cdn.example.com/seg.ts"])

    def test_relative_redirect_is_resolved_and_followed_when_allowed(self):
        out, err, seen = self._run(
            "https://cdn.example.com/a/seg.ts",
            {"https://cdn.example.com/a/seg.ts": _Resp(302, location="/b/seg.ts"),
             "https://cdn.example.com/b/seg.ts": _Resp(200, text="OK")})
        self.assertIsNone(err)
        resp, final_url = out
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(final_url, "https://cdn.example.com/b/seg.ts")
        self.assertEqual(seen, ["https://cdn.example.com/a/seg.ts",
                                "https://cdn.example.com/b/seg.ts"])

    def test_redirect_loop_is_capped(self):
        # 永远 302 指向自己：跳数封顶后报错，而不是无限跟随
        responses = {}
        url = "https://cdn.example.com/loop.ts"
        responses["*"] = _Resp(302, location=url)
        out, err, seen = self._run(url, responses)
        self.assertIsInstance(err, RuntimeError)
        self.assertIn("重定向次数过多", str(err))
        self.assertEqual(len(seen), ms._M3U8_MAX_REDIRECTS + 1)


class NoUnguardedFetchTest(unittest.TestCase):
    """防回退：m3u8 服务里不许再出现 follow_redirects=True 的裸拉取。"""

    def test_no_follow_redirects_in_m3u8_service(self):
        src = open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                                "services", "m3u8_service.py"), encoding="utf-8").read()
        # 唯一的例外是 DoH 复核用的同步客户端（系统代理路径），与分片拉取无关
        risky = []
        for ln in src.splitlines():
            if "follow_redirects=True" not in ln:
                continue
            code = ln.strip()
            if code.startswith("#") or code.startswith('"') or code.startswith("'"):
                continue  # 注释/文档串里提到不算
            if "httpx.Client(" in code:  # DoH 复核用的同步客户端，与分片拉取无关
                continue
            risky.append(ln)
        self.assertEqual(risky, [])
        self.assertEqual(src.count("_ssrf_guarded_get("), 1 + 6)  # 定义 + 6 处调用


# ---------------------------------------------------------------------
# worker 级：用真实 is_ssrf_safe_url（不 mock 护栏本身），字面量 IP 不走 DNS。
# 公网入口用字面量公网 IP，避免测试环境 DNS 差异；内网目标一旦被真正请求，
# _FakeClient 会在 seen 里留痕——断言失败时 seen 必须不含内网 URL。
# ---------------------------------------------------------------------
_PUBLIC = "https://104.21.4.37"
_LOOPBACK = "http://127.0.0.1:8123"
_METADATA = "http://169.254.169.254"


def _env_without_local_bypass():
    env = {k: v for k, v in os.environ.items() if k != "EXT_M3U8_ALLOW_LOCAL"}
    return env


class WorkerSsrfTest(unittest.TestCase):
    def _run_worker(self, task_url, responses):
        seen = []
        task_id = "ssrfworker1"
        task = {
            "id": task_id, "url": task_url, "title": "", "filename": "x.mp4",
            "state": "queued", "headers": {}, "phase": "queued", "updated_at": 0,
        }
        orig_sem = ms._M3U8_SEMAPHORE
        with tempfile.TemporaryDirectory(prefix="tgb-m3u8ssrf-") as td, \
             mock.patch.dict(os.environ, _env_without_local_bypass(), clear=True), \
             mock.patch.object(ms, "_M3U8_TASKS", {task_id: task}), \
             mock.patch.object(ms, "_m3u8_tasks_save", lambda: None), \
             mock.patch.object(ms, "_dl_dir", lambda: td), \
             _patch_httpx(responses, seen):
            ms._M3U8_SEMAPHORE = None
            try:
                asyncio.run(ms._download_worker(task_id))
            finally:
                ms._M3U8_SEMAPHORE = orig_sem
        return task, seen

    def _assert_blocked(self, task, seen, fetched):
        self.assertEqual(task.get("state"), "failed", task)
        self.assertIn("SSRF", task.get("error") or "")
        self.assertEqual(seen, fetched)
        for url in seen:
            self.assertNotIn("127.0.0.1", url)
            self.assertNotIn("169.254.169.254", url)

    def test_variant_playlist_pointing_to_loopback_is_blocked(self):
        master_url = f"{_PUBLIC}/master.m3u8"
        master = ("#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=1000\n"
                  f"{_LOOPBACK}/variant.m3u8\n")
        task, seen = self._run_worker(
            master_url, {master_url: _Resp(200, text=master)})
        self._assert_blocked(task, seen, [master_url])

    def test_segment_pointing_to_cloud_metadata_is_blocked(self):
        playlist_url = f"{_PUBLIC}/media.m3u8"
        media = (f"#EXTM3U\n#EXTINF:1.0,\n"
                 f"{_METADATA}/latest/meta-data/seg.ts\n")
        task, seen = self._run_worker(
            playlist_url, {playlist_url: _Resp(200, text=media)})
        self._assert_blocked(task, seen, [playlist_url])

    def test_key_pointing_to_loopback_is_blocked(self):
        playlist_url = f"{_PUBLIC}/media.m3u8"
        media = ("#EXTM3U\n"
                 f'#EXT-X-KEY:METHOD=AES-128,URI="{_LOOPBACK}/key.bin"\n'
                 "#EXTINF:1.0,\nseg.ts\n")
        task, seen = self._run_worker(
            playlist_url, {playlist_url: _Resp(200, text=media)})
        self._assert_blocked(task, seen, [playlist_url])

    def test_init_segment_pointing_to_metadata_is_blocked(self):
        playlist_url = f"{_PUBLIC}/media.m3u8"
        media = ("#EXTM3U\n"
                 f'#EXT-X-MAP:URI="{_METADATA}/init.mp4"\n'
                 "#EXTINF:1.0,\nseg.ts\n")
        task, seen = self._run_worker(
            playlist_url, {playlist_url: _Resp(200, text=media)})
        self._assert_blocked(task, seen, [playlist_url])

    def test_playlist_redirect_to_loopback_is_blocked_without_fetching_it(self):
        playlist_url = f"{_PUBLIC}/media.m3u8"
        task, seen = self._run_worker(
            playlist_url,
            {playlist_url: _Resp(302, location=f"{_LOOPBACK}/media.m3u8")})
        self._assert_blocked(task, seen, [playlist_url])

    def test_segment_redirect_to_loopback_is_blocked_without_fetching_it(self):
        playlist_url = f"{_PUBLIC}/media.m3u8"
        seg_url = f"{_PUBLIC}/seg.ts"
        media = "#EXTM3U\n#EXTINF:1.0,\nseg.ts\n"
        task, seen = self._run_worker(
            playlist_url,
            {playlist_url: _Resp(200, text=media),
             seg_url: _Resp(302, location=f"{_LOOPBACK}/secret.ts")})
        self._assert_blocked(task, seen, [playlist_url, seg_url])


class ResolveSsrfTest(unittest.TestCase):
    """resolve 入口：内网入口直接 400 不发请求；公网播放列表（含一跳重定向）仍可解析。"""

    def _run_resolve(self, url, responses):
        seen = []
        with mock.patch.dict(os.environ, _env_without_local_bypass(), clear=True), \
             _patch_httpx(responses, seen):
            out = asyncio.run(ms.resolve_m3u8(url))
        return out, seen

    def test_loopback_entry_rejected_without_any_fetch(self):
        (ok, status, data), seen = self._run_resolve(f"{_LOOPBACK}/x.m3u8", {})
        self.assertFalse(ok)
        self.assertEqual(status, 400)
        self.assertIn("SSRF", data.get("message") or "")
        self.assertEqual(seen, [])

    def test_metadata_entry_rejected_without_any_fetch(self):
        (ok, status, data), seen = self._run_resolve(f"{_METADATA}/x.m3u8", {})
        self.assertFalse(ok)
        self.assertEqual(status, 400)
        self.assertEqual(seen, [])

    def test_public_playlist_after_public_redirect_still_resolves(self):
        first = f"{_PUBLIC}/a.m3u8"
        second = f"{_PUBLIC}/b.m3u8"
        media = "#EXTM3U\n#EXTINF:1.0,\nseg.ts\n"
        (ok, status, data), seen = self._run_resolve(
            first,
            {first: _Resp(302, location=second),
             second: _Resp(200, text=media)})
        self.assertTrue(ok, data)
        self.assertEqual(status, 200)
        self.assertEqual(data.get("kind"), "media")
        self.assertEqual(seen, [first, second])
