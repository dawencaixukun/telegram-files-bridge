# -*- coding: utf-8 -*-
"""初始化/登录/引导页响应必须带 Cache-Control: no-store（Planner 验收补充）。

浏览器缓存旧 HTML 会拿着旧的静态资源版本号和旧默认目录渲染页面，
所以 /init、/login、/onboarding（及其子路径，如 /init/volumes）一律不缓存。
"""
import unittest
from unittest import mock

from fastapi import FastAPI
from fastapi.responses import PlainTextResponse
from fastapi.testclient import TestClient

from core.auth import security_headers


def _client():
    app = FastAPI()

    @app.middleware("http")
    async def _mw(request, call_next):
        return await security_headers(request, call_next)

    @app.get("/{path:path}")
    async def _any(path: str):
        return PlainTextResponse("ok")

    return TestClient(app)


class PageNoStoreTest(unittest.TestCase):
    def test_no_store_on_stateful_pages(self):
        c = _client()
        for p in ("/init", "/login", "/onboarding", "/init/volumes",
                  "/init/dirs", "/init/dirs/mkdir", "/onboarding/complete"):
            r = c.get(p)
            self.assertEqual(r.status_code, 200, p)
            self.assertEqual(r.headers.get("cache-control"), "no-store", p)

    def test_other_pages_untouched(self):
        c = _client()
        r = c.get("/")
        self.assertIsNone(r.headers.get("cache-control"))
        # 安全头仍然带上
        self.assertEqual(r.headers.get("x-frame-options"), "DENY")


if __name__ == "__main__":
    unittest.main()
