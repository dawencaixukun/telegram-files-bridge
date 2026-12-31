# -*- coding: utf-8 -*-
"""改密轮换会话密钥回归（阶段B-2 P1-1，bug-hunt 2027-01-01）。

修前：routers/auth.py 改密后只改了自己模块的 `_PORTAL_SECRET` 副本，
core/auth.py 验签仍用旧密钥、core/signed_url.py 还缓存了导入期快照 ——
旧 portal cookie / 旧 /m/ 签名链接在进程重启前继续可用。

修后：core.auth.rotate_portal_secret() 是唯一真源，路由只调它；
signed_url 每次取实时密钥。本文件锁住四件事：
  1) 轮换后旧 portal token 立即失效，新签发的有效；
  2) 轮换后旧 /m/ 签名链接立即失效；
  3) 落盘失败时返回 None 且不改内存密钥（不留半轮换状态）；
  4) 改密路由真的走了轮换（不是只在自己的模块里赋个值）。
"""
import asyncio
import json
import os
import tempfile
import unittest
from unittest import mock

from starlette.requests import Request


def _json_req(path, body):
    raw = json.dumps(body).encode("utf-8")

    async def receive():
        return {"type": "http.request", "body": raw, "more_body": False}

    scope = {
        "type": "http", "method": "POST", "path": path, "raw_path": path.encode(),
        "query_string": b"", "root_path": "", "scheme": "http",
        "server": ("testserver", 8000), "client": ("127.0.0.1", 50001),
        "headers": [
            (b"content-type", b"application/json"),
            (b"content-length", str(len(raw)).encode()),
        ],
    }
    return Request(scope, receive)


class _FakeBackend:
    """只够走完改密路由的桩。"""

    def __init__(self):
        self.username = "owner"
        self.set_calls = []

    async def auth_password(self, old, new):
        return {}

    def set_credentials(self, username="", password=""):
        self.username = username
        self.set_calls.append(username)

    def clear_cookies(self):
        pass

    async def relogin(self):
        return {"ok": True}


class _TempSecretMixin:
    """把 core.auth 的密钥文件指到临时目录，并保存/还原进程内密钥。

    轮换是进程级动作，不还原会污染同进程其他用例（它们签的 token 会突然验不过）。
    """

    def setUp(self):
        super().setUp()
        from core import auth as core_auth
        self.core_auth = core_auth
        self._orig_secret = core_auth._PORTAL_SECRET
        self._orig_file = core_auth._SECRET_FILE
        self.tmpdir = tempfile.mkdtemp(prefix="tgb-rotate-")
        core_auth._SECRET_FILE = os.path.join(self.tmpdir, "secrets", ".bridge_secret")
        os.makedirs(os.path.dirname(core_auth._SECRET_FILE), exist_ok=True)
        with open(core_auth._SECRET_FILE, "wb") as f:
            f.write(core_auth._PORTAL_SECRET)

    def tearDown(self):
        self.core_auth._PORTAL_SECRET = self._orig_secret
        self.core_auth._SECRET_FILE = self._orig_file
        super().tearDown()


class PortalSecretRotationTest(_TempSecretMixin, unittest.TestCase):
    def test_rotation_invalidates_old_portal_token(self):
        token = self.core_auth._make_portal_token()
        self.assertTrue(self.core_auth._verify_portal_token(token))

        new_secret = self.core_auth.rotate_portal_secret()

        self.assertIsInstance(new_secret, bytes)
        self.assertEqual(len(new_secret), 32)
        self.assertNotEqual(new_secret, self._orig_secret)
        # 旧 token 立刻失效（不必等进程重启）
        self.assertFalse(self.core_auth._verify_portal_token(token))
        # 新签发的照常有效
        self.assertTrue(self.core_auth._verify_portal_token(self.core_auth._make_portal_token()))
        # 磁盘上就是新密钥（重启后旧 cookie 依旧无效）
        with open(self.core_auth._SECRET_FILE, "rb") as f:
            self.assertEqual(f.read(), new_secret)

    def test_rotation_invalidates_signed_media_url(self):
        from core import signed_url
        info = signed_url.sign_media_url("thumb", "12345")
        kind, key = info["kind"], info["key"]
        exp = info["expires"]
        sig = info["url"].split("&s=")[-1]
        ok, why = signed_url.verify_media_url(kind, key, exp, sig)
        self.assertTrue(ok, why)

        self.core_auth.rotate_portal_secret()

        ok, why = signed_url.verify_media_url(kind, key, exp, sig)
        self.assertFalse(ok)
        self.assertEqual(why, "签名不匹配")
        # 轮换后新签的链接要能验过（证明 signed_url 取的是实时密钥而不是死缓存）
        info2 = signed_url.sign_media_url("thumb", "12345")
        ok2, why2 = signed_url.verify_media_url(
            info2["kind"], info2["key"], info2["expires"], info2["url"].split("&s=")[-1])
        self.assertTrue(ok2, why2)

    def test_rotation_write_failure_keeps_old_secret(self):
        token = self.core_auth._make_portal_token()
        with mock.patch.object(self.core_auth.os, "open", side_effect=OSError("disk full")):
            out = self.core_auth.rotate_portal_secret()
        self.assertIsNone(out)
        self.assertEqual(self.core_auth._PORTAL_SECRET, self._orig_secret)
        self.assertTrue(self.core_auth._verify_portal_token(token))


class ChangePasswordRouteTest(_TempSecretMixin, unittest.TestCase):
    """走改密路由：必须真的轮换（旧 bug 是只改本模块副本）。"""

    def _run_change(self):
        from routers import auth as auth_router
        fake = _FakeBackend()
        with mock.patch.object(auth_router, "BACKEND", fake), \
             mock.patch.object(auth_router, "_save_backend_credentials"):
            return asyncio.run(auth_router.auth_password(
                _json_req("/auth/change-password",
                          {"currentPassword": "oldpass", "newPassword": "newpass123"})))

    def test_route_rotation_kills_old_cookie(self):
        old_token = self.core_auth._make_portal_token()
        self.assertTrue(self.core_auth._verify_portal_token(old_token))

        out = self._run_change()

        self.assertTrue(out.get("ok"), out)
        self.assertFalse(self.core_auth._verify_portal_token(old_token))
        with open(self.core_auth._SECRET_FILE, "rb") as f:
            self.assertEqual(f.read(), self.core_auth._PORTAL_SECRET)

    def test_route_source_has_no_local_secret_shadow(self):
        # 防回退：路由不得再自己 `global _PORTAL_SECRET` 改副本
        src = open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                                "routers", "auth.py"), encoding="utf-8").read()
        self.assertNotIn("global _PORTAL_SECRET", src)
        self.assertIn("rotate_portal_secret()", src)
