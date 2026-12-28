# -*- coding: utf-8 -*-
"""SSRF 护栏：代理 fake-IP（198.18.0.0/15）场景用公共 DoH 复核真实 IP。"""
import io, os, sys, time, unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from services import m3u8_service as ms


def _addrinfo(*ips):
    return [(2, 1, 6, "", (ip, 0)) for ip in ips]


class SsrfFakeIpTest(unittest.TestCase):
    def test_public_ipv4_literal_allowed(self):
        ok, reason = ms.is_ssrf_safe_url("https://104.21.4.37/a.m3u8")
        self.assertTrue(ok, reason)

    def test_loopback_and_private_literal_blocked(self):
        for url in ("http://127.0.0.1/x.m3u8", "http://192.168.1.10/x.m3u8",
                    "http://10.0.0.5/x.m3u8", "http://[::1]/x.m3u8"):
            ok, reason = ms.is_ssrf_safe_url(url)
            self.assertFalse(ok, url)
            self.assertIn("SSRF 护栏拦截", reason)

    def test_public_hostname_allowed_without_doh(self):
        with mock.patch.object(ms.socket, "getaddrinfo", return_value=_addrinfo("104.21.4.37")), \
             mock.patch.object(ms, "_doh_resolve", side_effect=AssertionError("DoH must not be called")):
            ok, reason = ms.is_ssrf_safe_url("https://image.example.com/a.m3u8")
        self.assertTrue(ok, reason)

    def test_private_hostname_blocked_with_ip_in_reason(self):
        with mock.patch.object(ms.socket, "getaddrinfo", return_value=_addrinfo("192.168.108.128")):
            ok, reason = ms.is_ssrf_safe_url("http://nas.example.com/a.m3u8")
        self.assertFalse(ok)
        self.assertIn("SSRF 护栏拦截", reason)
        self.assertIn("192.168.108.128", reason)

    def test_fake_ip_with_public_doh_answer_allowed(self):
        with mock.patch.object(ms.socket, "getaddrinfo", return_value=_addrinfo("198.18.2.8")), \
             mock.patch.object(ms, "_doh_resolve", return_value=(["104.21.4.37", "172.67.131.158"], [])) as m:
            ok, reason = ms.is_ssrf_safe_url("https://image.gamebus02.com/x.m3u8")
        self.assertTrue(ok, reason)
        self.assertEqual(m.call_count, 1)

    def test_fake_ip_with_private_doh_answer_blocked(self):
        with mock.patch.object(ms.socket, "getaddrinfo", return_value=_addrinfo("198.18.2.8")), \
             mock.patch.object(ms, "_doh_resolve", return_value=(["192.168.1.50"], [])):
            ok, reason = ms.is_ssrf_safe_url("https://evil.example.com/x.m3u8")
        self.assertFalse(ok)
        self.assertIn("SSRF 护栏拦截", reason)
        self.assertIn("192.168.1.50", reason)

    def test_fake_ip_with_mixed_doh_answer_blocked(self):
        with mock.patch.object(ms.socket, "getaddrinfo", return_value=_addrinfo("198.18.2.8")), \
             mock.patch.object(ms, "_doh_resolve", return_value=(["104.21.4.37", "127.0.0.1"], [])):
            ok, reason = ms.is_ssrf_safe_url("https://mixed.example.com/x.m3u8")
        self.assertFalse(ok)
        self.assertIn("127.0.0.1", reason)

    def test_fake_ip_doh_failure_fails_closed_with_diagnostic(self):
        with mock.patch.object(ms.socket, "getaddrinfo", return_value=_addrinfo("198.18.2.8")), \
             mock.patch.object(ms, "_doh_resolve", return_value=([], ["223.5.5.5 A: timed out"])):
            ok, reason = ms.is_ssrf_safe_url("https://image.gamebus02.com/x.m3u8")
        self.assertFalse(ok)
        self.assertIn("198.18.2.8", reason)
        self.assertIn("223.5.5.5", reason)
        self.assertIn("SSRF", reason)

    def test_mixed_fake_and_private_system_resolution_blocked(self):
        # 系统解析同时给出 fake-IP 与真实私网地址：不能因为 DoH 说公网就放行
        with mock.patch.object(ms.socket, "getaddrinfo",
                               return_value=_addrinfo("198.18.2.8", "192.168.1.5")), \
             mock.patch.object(ms, "_doh_resolve", return_value=(["104.21.4.37"], [])) as m:
            ok, reason = ms.is_ssrf_safe_url("https://rebind.example.com/x.m3u8")
        self.assertFalse(ok)
        self.assertIn("192.168.1.5", reason)
        self.assertEqual(m.call_count, 0)

    def test_fake_ip_literal_blocked_without_doh(self):
        with mock.patch.object(ms, "_doh_resolve", side_effect=AssertionError("DoH must not be called")):
            ok, reason = ms.is_ssrf_safe_url("http://198.18.2.8/x.m3u8")
        self.assertFalse(ok)
        self.assertIn("SSRF 护栏拦截", reason)

    def test_allow_local_env_bypasses_guard(self):
        with mock.patch.dict(os.environ, {"EXT_M3U8_ALLOW_LOCAL": "1"}):
            ok, _ = ms.is_ssrf_safe_url("http://127.0.0.1/x.m3u8")
        self.assertTrue(ok)

    def test_non_http_scheme_rejected(self):
        ok, reason = ms.is_ssrf_safe_url("file:///etc/passwd")
        self.assertFalse(ok)
        self.assertIn("http", reason)


class DohResolveTest(unittest.TestCase):
    def _resp(self, payload: str):
        cm = mock.MagicMock()
        cm.__enter__.return_value = io.BytesIO(payload.encode("utf-8"))
        return cm

    def test_parses_a_and_ignores_cname(self):
        payload = '{"Status":0,"Answer":[{"name":"x.","type":5,"data":"a.cdn.net."},{"name":"x.","type":1,"data":"104.21.4.37"}]}'
        calls = []

        def fake_urlopen(req, timeout=None):
            calls.append(req.full_url)
            if "type=AAAA" in req.full_url:
                return self._resp('{"Status":0,"Answer":[]}')
            return self._resp(payload)

        with mock.patch.object(ms.urllib.request, "urlopen", side_effect=fake_urlopen):
            ips, errors = ms._doh_resolve("x.example.com")
        self.assertEqual(ips, ["104.21.4.37"])
        self.assertTrue(calls[0].startswith("https://223.5.5.5/resolve?name=x.example.com&type=A"))

    def test_first_endpoint_error_second_succeeds(self):
        def fake_urlopen(req, timeout=None):
            if "223.5.5.5" in req.full_url:
                raise OSError("blocked")
            if "type=AAAA" in req.full_url:
                return self._resp('{"Status":0,"Answer":[]}')
            return self._resp('{"Status":0,"Answer":[{"type":1,"data":"104.21.4.37"}]}')

        with mock.patch.object(ms.urllib.request, "urlopen", side_effect=fake_urlopen):
            ips, errors = ms._doh_resolve("x.example.com")
        self.assertEqual(ips, ["104.21.4.37"])
        self.assertTrue(any("223.5.5.5" in e for e in errors))

    def test_all_endpoints_fail_returns_errors(self):
        def fake_urlopen(req, timeout=None):
            raise OSError("no route")

        with mock.patch.object(ms.urllib.request, "urlopen", side_effect=fake_urlopen):
            ips, errors = ms._doh_resolve("x.example.com")
        self.assertEqual(ips, [])
        self.assertEqual(len(errors), len(ms._DOH_ENDPOINTS) * 2)

    def test_total_budget_stops_endless_timeouts(self):
        """所有端点都慢时按总预算提前收尾，避免提交接口被拖住。"""
        calls = []

        def slow_urlopen(req, timeout=None):
            calls.append(timeout)
            time.sleep(0.03)
            cm = mock.MagicMock()
            cm.__enter__.return_value = io.BytesIO(b'{"Status":0,"Answer":[]}')
            return cm

        with mock.patch.object(ms, "_DOH_TOTAL_BUDGET", 0.05), \
             mock.patch.object(ms.urllib.request, "urlopen", side_effect=slow_urlopen):
            ips, errors = ms._doh_resolve("x.example.com")
        self.assertEqual(ips, [])
        self.assertTrue(any("总耗时" in e for e in errors), errors)
        # 每次请求的超时不超过剩余预算（≤ 4s 单次上限）
        self.assertTrue(all(t is not None and t <= ms._DOH_TIMEOUT for t in calls), calls)


if __name__ == "__main__":
    unittest.main()
