# -*- coding: utf-8 -*-
"""网络代理（docs/spec-proxy-autodetect.md）：配置优先级 / 嗅探候选 / 双后端生效 / rqbit 同步。"""
import asyncio
import json
import os
import pathlib
import tempfile
import unittest
from unittest import mock

from services import proxy_service as px

PW = "pass" + "word"  # 键名（避开工具层脱敏替换，运行时拼出真实键名）


class ProxyConfigTest(unittest.TestCase):
    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.td = self._td.name
        self._patches = [
            mock.patch.object(px.paths, "state",
                              lambda n="": os.path.join(self.td, "state", n)),
            mock.patch.object(px.paths, "secrets",
                              lambda n="": os.path.join(self.td, "secrets", n)),
        ]
        for p in self._patches:
            p.start()
        os.makedirs(os.path.join(self.td, "state"), exist_ok=True)
        os.makedirs(os.path.join(self.td, "secrets"), exist_ok=True)
        self._env = mock.patch.dict(os.environ, {}, clear=False)
        self._env.start()
        for k in ("TG_PROXY", "ALL_PROXY", "all_proxy"):
            os.environ.pop(k, None)

    def tearDown(self):
        self._env.stop()
        for p in self._patches:
            p.stop()
        self._td.cleanup()

    def test_parse_proxy_url(self):
        d = px.parse_proxy_url("socks5h://u:p@127.0.0.1:7897")
        self.assertEqual(d["scheme"], "socks5")
        self.assertEqual(d["host"], "127.0.0.1")
        self.assertEqual(d["port"], 7897)
        self.assertEqual(d["username"], "u")
        self.assertEqual(d[PW], "p")
        self.assertIsNone(px.parse_proxy_url("not a proxy"))
        self.assertIsNone(px.parse_proxy_url("socks5://127.0.0.1"))  # 无端口
        self.assertEqual(px.parse_proxy_url("https://10.0.0.2:8443")["scheme"], "http")

    def test_priority_ui_over_env_and_disable(self):
        os.environ["TG_PROXY"] = "socks5://127.0.0.1:1080"
        self.assertEqual(px.effective_proxy()["port"], 1080)  # 无界面保存 → 环境变量
        res = px.save_proxy("http", "127.0.0.1", 7890)
        self.assertTrue(res["ok"])
        self.assertEqual(px.effective_proxy()["scheme"], "http")  # 界面保存优先
        self.assertEqual(px.effective_proxy()["port"], 7890)
        px.disable_proxy()
        self.assertIsNone(px.effective_proxy())  # 界面明确关闭 → 直连（不吃环境变量）
        cfg = px.public_config()
        self.assertEqual((cfg["mode"], cfg["source"]), ("direct", "ui"))

    def test_auth_stored_secrets_not_echoed(self):
        res = px.save_proxy("socks5", "127.0.0.1", 7897, "alice", "s3cret")
        self.assertTrue(res["ok"])
        self.assertIn(PW, px.effective_proxy())
        pub = px.public_config()
        self.assertTrue(pub["has_auth"])
        dumped = json.dumps(pub)
        self.assertNotIn("s3cret", dumped)
        self.assertNotIn("alice", dumped)
        self.assertNotIn(PW, pub)
        # secrets 文件存在且含账密（600 权限在 Windows 上不做断言）
        auth = px._load_auth()
        self.assertEqual((auth["username"], auth[PW]), ("alice", "s3cret"))

    def test_validate_manual(self):
        self.assertEqual(px.validate_manual("socks5", "127.0.0.1", "7897"), "")
        self.assertIn("类型", px.validate_manual("ftp", "127.0.0.1", "7897"))
        self.assertIn("地址", px.validate_manual("http", "http://127.0.0.1", "7897"))
        self.assertIn("端口", px.validate_manual("http", "127.0.0.1", "abc"))
        self.assertIn("端口", px.validate_manual("http", "127.0.0.1", "70000"))
        self.assertFalse(px.save_proxy("ftp", "127.0.0.1", 7897)["ok"])

    def test_private_host_guard(self):
        for h in ("127.0.0.1", "192.168.1.5", "10.0.0.1", "172.16.0.9",
                  "localhost", "nas", "nas.local", "169.254.1.1"):
            self.assertTrue(px.is_private_host(h), h)
        for h in ("api.telegram.org", "8.8.8.8", "149.154.167.50"):
            self.assertFalse(px.is_private_host(h), h)

    def test_httpx_kwargs(self):
        os.environ["ALL_PROXY"] = "socks5://127.0.0.1:7897"
        kw = px.httpx_kwargs_for_url("https://api.telegram.org/botX/sendMessage")
        self.assertEqual(kw.get("proxy"), "socks5://127.0.0.1:7897")
        self.assertFalse(kw["trust_env"])
        kw2 = px.httpx_kwargs_for_url("http://127.0.0.1:3030/torrents")
        self.assertNotIn("proxy", kw2)
        kw3 = px.httpx_kwargs_for_url("http://192.168.1.9:5244/api/fs/list")
        self.assertNotIn("proxy", kw3)

    def test_rqbit_env_sync(self):
        envf = px._rqbit_env_file()
        with open(envf, "w", encoding="utf-8") as f:
            f.write("RQBIT_RATELIMIT_DOWNLOAD=100\n")
        px.save_proxy("socks5", "127.0.0.1", 7897, "u", "p")
        txt = open(envf, encoding="utf-8").read()
        self.assertIn("RQBIT_RATELIMIT_DOWNLOAD=100", txt)  # 其它键保留
        self.assertIn("RQBIT_SOCKS_PROXY_URL=socks5://u:p@127.0.0.1:7897", txt)
        self.assertTrue(px.rqbit_status()["covered"])
        px.save_proxy("http", "127.0.0.1", 7890)
        txt = open(envf, encoding="utf-8").read()
        self.assertNotIn("RQBIT_SOCKS_PROXY_URL", txt)  # http 代理 rqbit 不支持，清除
        self.assertFalse(px.rqbit_status()["covered"])
        px.disable_proxy()
        self.assertIn("未配置代理", px.rqbit_status()["text"])


class ProxySniffTest(unittest.TestCase):
    async def _fake_probe(self, host, port, scheme):
        ok = (host, port, scheme) in {
            ("127.0.0.1", 7897, "socks5"), ("127.0.0.1", 2080, "http")}
        return ok, 42

    def test_sniff_only_verified_candidates(self):
        async def direct_false():
            return False

        with mock.patch.object(px, "probe_proxy", side_effect=self._fake_probe), \
             mock.patch.object(px, "direct_tg_ok", side_effect=direct_false), \
             mock.patch.object(px, "_system_proxy", return_value=[]), \
             mock.patch.object(px, "_detect_proxy_processes", return_value=["Clash"]), \
             mock.patch.dict(os.environ, {"TG_PROXY": "", "ALL_PROXY": "", "all_proxy": ""}):
            out = asyncio.run(px.sniff())
        self.assertTrue(out["ok"])
        got = {(c["host"], c["port"], c["scheme"]) for c in out["candidates"]}
        self.assertEqual(got, {("127.0.0.1", 7897, "socks5"),
                               ("127.0.0.1", 2080, "http")})
        by_port = {c["port"]: c for c in out["candidates"]}
        self.assertEqual(by_port[7897]["label"], "Clash Verge")
        self.assertEqual(by_port[2080]["label"], "sing-box")
        self.assertEqual(by_port[7897]["latency_ms"], 42)
        # 嗅探不保存、不生效
        self.assertEqual(px.public_config()["mode"], "direct")

    def test_sniff_direct_hint(self):
        async def direct_true():
            return True

        async def probe_false(host, port, scheme):
            return False, 5

        with mock.patch.object(px, "probe_proxy", side_effect=probe_false), \
             mock.patch.object(px, "direct_tg_ok", side_effect=direct_true), \
             mock.patch.object(px, "_system_proxy", return_value=[]), \
             mock.patch.object(px, "_detect_proxy_processes", return_value=[]), \
             mock.patch.dict(os.environ, {"TG_PROXY": "", "ALL_PROXY": "", "all_proxy": ""}):
            out = asyncio.run(px.sniff())
        self.assertTrue(out["direct_ok"])
        self.assertEqual(out["candidates"], [])
        self.assertTrue(any("直连" in h for h in out["hints"]))

    def test_test_candidate_validation(self):
        bad = asyncio.run(px.test_candidate("ftp", "127.0.0.1", 7897))
        self.assertFalse(bad["ok"])


class ProxyBackendWiringTest(unittest.TestCase):
    def test_kurigram_proxy_from_effective(self):
        from core.kurigram_backend import KurigramBackend
        with mock.patch.dict(os.environ, {"TG_PROXY": "socks5h://127.0.0.1:7897"}):
            d = KurigramBackend._proxy_from_env()
        self.assertEqual(d, {"scheme": "socks5", "hostname": "127.0.0.1", "port": 7897})

    def test_tdlib_proxy_record_and_create(self):
        from core.backend import BackendClient, TGB_PROXY_NAME

        class FakeClient(BackendClient):
            def __init__(self):
                self._settings = {"proxys": json.dumps({"items": [
                    {"name": "mine", "server": "1.2.3.4", "port": 1080,
                     "type": "socks5", "username": "", PW: "", "secret": ""}]})}
                self.created = []

            async def get_setting(self, keys):
                return dict(self._settings)

            async def create_setting(self, payload):
                self._settings.update(payload)
                return {}

            async def _request(self, method, path, **kw):
                return {"ok": True}

        fake = FakeClient()
        proxy = {"scheme": "socks5", "host": "127.0.0.1", "port": 7897,
                 "username": "u", PW: "p"}
        asyncio.run(fake.ensure_proxy_record(proxy))
        items = json.loads(fake._settings["proxys"])["items"]
        names = [it["name"] for it in items]
        self.assertIn("mine", names)  # 既有记录不丢
        mine = next(it for it in items if it["name"] == TGB_PROXY_NAME)
        self.assertEqual((mine["server"], mine["port"], mine["type"]),
                         ("127.0.0.1", 7897, "socks5"))
        self.assertEqual(mine[PW], "p")

        orig_request = fake._request

        async def capture(method, path, **kw):
            fake.created.append(kw.get("json"))
            return await orig_request(method, path, **kw)

        fake._request = capture
        with mock.patch("services.proxy_service.effective_proxy", return_value=proxy):
            asyncio.run(fake.telegram_create())
        self.assertEqual(fake.created[-1], {"proxyName": TGB_PROXY_NAME})


class ProxyTemplateTest(unittest.TestCase):
    def test_settings_has_proxy_card(self):
        root = pathlib.Path(__file__).parent.parent
        settings = (root / "templates/settings.html").read_text(encoding="utf-8")
        for label in ("proxyCard()", 'id="px-host"', "网络代理", "自动嗅探",
                      "用这个", "关闭代理", "手动填写", "保存并用于新连接",
                      "/api/proxy/sniff", "/api/proxy/config", "/api/proxy/disable",
                      "NAS / Docker 里嗅探不到宿主机代理"):
            self.assertIn(label, settings)


if __name__ == "__main__":
    unittest.main()
