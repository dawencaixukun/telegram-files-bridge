# -*- coding: utf-8 -*-
"""密码最低长度 12 → 6（owner 2026-12-28 17:06 指示）测试。

覆盖：/init 设管理员密码、/auth/改密 两处后端校验（5 位拒、6 位过、256 过、257 拒、报错文案含 6 到 256），
以及 login.html / settings.html 占位符与提示文案「至少 6 位」。
"""
import asyncio
import json
import os
import tempfile
import unittest
from unittest import mock
from urllib.parse import urlencode

from starlette.requests import Request


def _form_req(path, data):
    body = urlencode(data).encode("utf-8")

    async def receive():
        return {"type": "http.request", "body": body, "more_body": False}

    scope = {
        "type": "http", "method": "POST", "path": path, "raw_path": path.encode(),
        "query_string": b"", "root_path": "", "scheme": "http",
        "server": ("testserver", 8000), "client": ("127.0.0.1", 50001),
        "headers": [
            (b"content-type", b"application/x-www-form-urlencoded"),
            (b"content-length", str(len(body)).encode()),
        ],
    }
    return Request(scope, receive)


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


def _form_data(pwd, pwd2=None):
    return {
        "otp": "ABCD-EFGH-IJKL", "username": "admin",
        "password": pwd, "password2": pwd if pwd2 is None else pwd2,
        "deployment_mode": "vps", "nas_data_dir": "",
    }


def _body(resp):
    b = getattr(resp, "body", b"")
    return b.decode("utf-8") if isinstance(b, bytes) else str(b)


class _FakeBackend:
    def __init__(self):
        self.username = ""
        self.bootstrap_calls = []
        self.change_calls = []

    async def auth_bootstrap(self, otp, username, password):
        self.bootstrap_calls.append((otp, username, password))
        return {}

    async def auth_password(self, old_password, new_password):
        self.change_calls.append((old_password, new_password))
        return {}

    def set_credentials(self, username="", password=""):
        self.username = username

    def invalidate_bootstrap_status(self):
        pass

    def clear_cookies(self):
        pass

    async def relogin(self):
        return {"ok": True}


class InitPasswordMinLengthTest(unittest.TestCase):
    def _run_init(self, pwd, pwd2=None):
        from routers import auth as auth_router

        fake = _FakeBackend()

        async def _open():
            return True

        with mock.patch.object(auth_router, "BACKEND", fake), \
             mock.patch.object(auth_router, "_init_gate_open", _open), \
             mock.patch.object(auth_router, "_login_blocked", return_value=False), \
             mock.patch.object(auth_router, "_record_login_failure"), \
             mock.patch.object(auth_router, "_clear_login_failures"), \
             mock.patch.object(auth_router, "_save_backend_credentials"), \
             mock.patch.object(auth_router, "_mark_initialized"), \
             mock.patch.object(auth_router, "_set_portal_cookie"), \
             mock.patch.object(auth_router, "set_deployment_mode"):
            resp = asyncio.run(auth_router.init_submit(_form_req("/init", _form_data(pwd, pwd2))))
        return resp, fake

    def test_five_chars_rejected_with_new_message(self):
        resp, fake = self._run_init("12345")
        html = _body(resp)
        self.assertEqual(getattr(resp, "status_code", 200), 200)
        self.assertIn("密码长度必须在 6 到 256 位之间", html)
        self.assertNotIn("密码长度必须在 12 到 256 位之间", html)
        self.assertEqual(fake.bootstrap_calls, [])

    def test_six_chars_passes_validation(self):
        resp, fake = self._run_init("abc123")
        self.assertEqual(resp.status_code, 303)
        self.assertEqual(resp.headers.get("location"), "/onboarding")
        self.assertEqual([c[2] for c in fake.bootstrap_calls], ["abc123"])

    def test_257_chars_still_rejected(self):
        resp, fake = self._run_init("a" * 257)
        html = _body(resp)
        self.assertIn("密码长度必须在 6 到 256 位之间", html)
        self.assertEqual(fake.bootstrap_calls, [])

    def test_256_chars_passes_validation(self):
        resp, fake = self._run_init("a" * 256)
        self.assertEqual(resp.status_code, 303)
        self.assertEqual([len(c[2]) for c in fake.bootstrap_calls], [256])


class ChangePasswordMinLengthTest(unittest.TestCase):
    def _run_change(self, new_pwd):
        from core import auth as core_auth
        from routers import auth as auth_router

        fake = _FakeBackend()
        tmpdir = tempfile.mkdtemp(prefix="tgb-pw6-")
        secret_file = os.path.join(tmpdir, "secrets", ".bridge_secret")
        # P1-1 后改密轮换走 core.auth 单一真源（rotate_portal_secret 写
        # core_auth._SECRET_FILE 并改 core_auth._PORTAL_SECRET）：必须 patch 真源
        # 并在用例后还原进程内密钥，否则本测试会轮换真实密钥文件、污染同进程用例。
        with mock.patch.object(auth_router, "BACKEND", fake), \
             mock.patch.object(auth_router, "_save_backend_credentials"), \
             mock.patch.object(auth_router, "_SECRET_FILE", secret_file), \
             mock.patch.object(core_auth, "_SECRET_FILE", secret_file), \
             mock.patch.object(core_auth, "_PORTAL_SECRET", core_auth._PORTAL_SECRET):
            out = asyncio.run(auth_router.auth_password(
                _json_req("/auth/password", {"currentPassword": "oldpass1", "newPassword": new_pwd})))
        return out, fake

    def test_five_chars_rejected(self):
        out, fake = self._run_change("12345")
        self.assertFalse(out["ok"])
        self.assertIn("新密码长度必须在 6 到 256 位之间", out["message"])
        self.assertNotIn("12 到 256", out["message"])
        self.assertEqual(fake.change_calls, [])

    def test_six_chars_accepted(self):
        out, fake = self._run_change("abc123")
        self.assertTrue(out["ok"])
        self.assertEqual(fake.change_calls, [("oldpass1", "abc123")])
        self.assertTrue(out.get("relogin"))

    def test_257_chars_rejected(self):
        out, fake = self._run_change("a" * 257)
        self.assertFalse(out["ok"])
        self.assertEqual(fake.change_calls, [])

    def test_256_chars_accepted(self):
        out, fake = self._run_change("a" * 256)
        self.assertTrue(out["ok"])
        self.assertEqual([len(c[1]) for c in fake.change_calls], [256])


class PasswordHintTemplateTest(unittest.TestCase):
    ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

    def test_login_init_placeholder(self):
        with open(os.path.join(self.ROOT, "templates", "login.html"), encoding="utf-8") as f:
            html = f.read()
        self.assertIn("至少 6 位", html)
        self.assertNotIn("至少 12 位", html)

    def test_settings_hints(self):
        with open(os.path.join(self.ROOT, "templates", "settings.html"), encoding="utf-8") as f:
            html = f.read()
        self.assertIn("至少 6 位，随主设置一起提交", html)
        self.assertIn('placeholder="至少 6 位"', html)
        self.assertNotIn("至少 12 位", html)


if __name__ == "__main__":
    unittest.main()
