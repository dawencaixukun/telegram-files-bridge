# -*- coding: utf-8 -*-
"""未初始化时首次访问自动跳 /init（gtask_d2baaf3f4c）。

验收：全新/重置（bootstrap status required=True）后，浏览器打开
  GET /       → 302 /init（不再甩到 /login）
  GET /login  → 302 /init
已初始化（required=False）保持现状：GET / → 302 /login，GET /login 正常出页面。
POST 与 /api/ 等接口路径不跟着跳 /init。
"""
import asyncio
import unittest
from unittest import mock

from starlette.requests import Request
from fastapi import FastAPI
from fastapi.responses import PlainTextResponse
from fastapi.testclient import TestClient

from core import auth as auth_mod
from core.auth import portal_auth_gate


def _req(method, path, headers=None):
    scope = {
        "type": "http", "http_version": "1.1", "method": method, "path": path,
        "raw_path": path.encode(), "query_string": b"", "root_path": "",
        "scheme": "http", "server": ("testserver", 8000),
        "client": ("127.0.0.1", 50000),
        "headers": [(k.lower().encode(), v.encode()) for k, v in (headers or {}).items()],
    }
    return Request(scope)


def _gate(method, path, uninitialized, headers=None):
    """直接驱动 portal_auth_gate，返回 (response, next_called)。"""
    called = {"n": 0}

    async def call_next(_request):
        called["n"] += 1
        return PlainTextResponse("next")

    async def _gate_open():
        return uninitialized

    with mock.patch.object(auth_mod, "_init_gate_open", _gate_open):
        resp = asyncio.run(portal_auth_gate(_req(method, path, headers), call_next))
    return resp, called["n"]


class InitRedirectGateTest(unittest.TestCase):
    def test_uninitialized_root_goes_to_init(self):
        resp, nxt = _gate("GET", "/", uninitialized=True)
        self.assertEqual(resp.status_code, 302)
        self.assertEqual(resp.headers["location"], "/init")
        self.assertEqual(nxt, 0)

    def test_uninitialized_login_goes_to_init(self):
        resp, nxt = _gate("GET", "/login", uninitialized=True)
        self.assertEqual(resp.status_code, 302)
        self.assertEqual(resp.headers["location"], "/init")
        self.assertEqual(nxt, 0)

    def test_uninitialized_head_root_goes_to_init(self):
        resp, _ = _gate("HEAD", "/", uninitialized=True)
        self.assertEqual(resp.status_code, 302)
        self.assertEqual(resp.headers["location"], "/init")

    def test_initialized_root_still_goes_to_login(self):
        resp, nxt = _gate("GET", "/", uninitialized=False)
        self.assertEqual(resp.status_code, 302)
        self.assertEqual(resp.headers["location"], "/login")
        self.assertEqual(nxt, 0)

    def test_initialized_login_passes_through(self):
        resp, nxt = _gate("GET", "/login", uninitialized=False)
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(nxt, 1)

    def test_uninitialized_post_login_not_redirected_to_init(self):
        # 公开路径 /login 的 POST 原样交给路由层，不偷换成 /init
        resp, nxt = _gate("POST", "/login", uninitialized=True)
        self.assertEqual(nxt, 1)
        self.assertNotEqual(resp.headers.get("location"), "/init")

    def test_uninitialized_post_root_not_redirected_to_init(self):
        resp, _ = _gate("POST", "/", uninitialized=True)
        self.assertEqual(resp.status_code, 302)
        self.assertEqual(resp.headers["location"], "/login")

    def test_uninitialized_api_keeps_401_json(self):
        resp, nxt = _gate("GET", "/api/something", uninitialized=True)
        self.assertEqual(resp.status_code, 401)
        self.assertEqual(nxt, 0)
        self.assertIn("application/json", resp.headers.get("content-type", ""))


class InitRedirectAppTest(unittest.TestCase):
    """走完整 ASGI 栈（中间件 + 路由），确认浏览器看到的就是 302 /init。"""

    def _client(self, uninitialized):
        app = FastAPI()

        @app.middleware("http")
        async def _mw(request, call_next):
            return await portal_auth_gate(request, call_next)

        @app.get("/")
        async def home():
            return PlainTextResponse("home")

        @app.get("/login")
        async def login():
            return PlainTextResponse("login-page")

        @app.get("/init")
        async def init():
            return PlainTextResponse("init-page")

        @app.post("/login")
        async def login_post():
            return PlainTextResponse("login-posted")

        @app.get("/api/ping")
        async def api_ping():
            return PlainTextResponse("{}")

        async def _gate_open():
            return uninitialized

        patcher = mock.patch.object(auth_mod, "_init_gate_open", _gate_open)
        patcher.start()
        self.addCleanup(patcher.stop)
        return TestClient(app, follow_redirects=False)

    def test_uninitialized_root_redirects_to_init(self):
        c = self._client(True)
        r = c.get("/")
        self.assertIn(r.status_code, (302, 303))
        self.assertEqual(r.headers["location"], "/init")

    def test_uninitialized_login_redirects_to_init(self):
        c = self._client(True)
        r = c.get("/login")
        self.assertIn(r.status_code, (302, 303))
        self.assertEqual(r.headers["location"], "/init")

    def test_initialized_root_redirects_to_login(self):
        c = self._client(False)
        r = c.get("/")
        self.assertIn(r.status_code, (302, 303))
        self.assertEqual(r.headers["location"], "/login")

    def test_initialized_login_renders(self):
        c = self._client(False)
        r = c.get("/login")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.text, "login-page")

    def test_uninitialized_post_login_reaches_route(self):
        c = self._client(True)
        r = c.post("/login")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.text, "login-posted")

    def test_uninitialized_api_gets_401_not_redirect(self):
        c = self._client(True)
        r = c.get("/api/ping")
        self.assertEqual(r.status_code, 401)
        self.assertNotIn("location", r.headers)


class InitGateOpenTest(unittest.TestCase):
    """_init_gate_open 以 bootstrap status.required 为准，后端不可达 fail-closed。"""

    def test_required_true_opens_gate(self):
        async def _st(): return {"required": True}
        with mock.patch("core.backend.BACKEND.ensure_bootstrap_status", _st):
            self.assertTrue(asyncio.run(auth_mod._init_gate_open()))

    def test_required_false_closes_gate(self):
        async def _st(): return {"required": False}
        with mock.patch("core.backend.BACKEND.ensure_bootstrap_status", _st):
            self.assertFalse(asyncio.run(auth_mod._init_gate_open()))

    def test_backend_down_fails_closed(self):
        async def _st(): raise RuntimeError("down")
        with mock.patch("core.backend.BACKEND.ensure_bootstrap_status", _st):
            self.assertFalse(asyncio.run(auth_mod._init_gate_open()))


class BootstrapCacheInvalidateTest(unittest.TestCase):
    def test_invalidate_clears_bootstrap_status_cache(self):
        from core.backend import BackendClient
        c = BackendClient.__new__(BackendClient)
        c._bs_cache = {"required": True}
        c._bs_cache_expire = 9e18
        c.invalidate_bootstrap_status()
        self.assertIsNone(c._bs_cache)
        self.assertEqual(c._bs_cache_expire, 0.0)
        self.assertIsNone(c._bootstrap_status_cache())


if __name__ == "__main__":
    unittest.main()
