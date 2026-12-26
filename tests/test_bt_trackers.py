# -*- coding: utf-8 -*-
"""种子下载补 Tracker：磁力拼 tr=、.torrent 写 announce-list、配置归一。

背景：rqbit v9.1.0 的 HTTP API 只在入队时读 Tracker，入队后没有追加接口；
不带 tr 的磁力只能靠 DHT，在 VPS 上经常长时间找不到 peer。
"""
import asyncio
import hashlib
import unittest

from core.bencode import (
    BencodeError,
    _decode_at,
    bencode,
    torrent_add_trackers,
    torrent_info_hash,
)
from core.rqbit_client import RqbitError, magnet_add_trackers, magnet_trackers
from services.bt_service import (
    _bt_config_clean,
    _bt_trackers_clean,
    fetch_trackers_from_url,
    parse_trackers_text,
)

TR_A = "udp://tracker.opentrackr.org:1337/announce"
TR_B = "udp://open.stealth.si:80/announce"
TR_C = "udp://exodus.desync.com:6969/announce"


def sample_torrent(extra=None, announce=None, announce_list=None):
    info = {b"name": b"demo.bin", b"piece length": 16384, b"length": 32768,
            b"pieces": b"\x01" * 20}
    d = {b"info": info, b"creation date": 1700000000}
    if announce is not None:
        d[b"announce"] = announce.encode("utf-8")
    if announce_list is not None:
        d[b"announce-list"] = [[u.encode("utf-8") for u in tier] for tier in announce_list]
    if extra:
        d.update(extra)
    return bencode(d)


class MagnetTrackerTest(unittest.TestCase):
    def test_extract_tr(self):
        m = ("magnet:?xt=urn:btih:0123456789abcdef0123456789abcdef01234567"
             "&dn=hello&tr=udp%3A%2F%2Ftracker.opentrackr.org%3A1337%2Fannounce")
        self.assertEqual(magnet_trackers(m), [TR_A])

    def test_append_missing_trackers(self):
        m = "magnet:?xt=urn:btih:0123456789abcdef0123456789abcdef01234567&dn=hello"
        out = magnet_add_trackers(m, [TR_A, TR_B])
        self.assertTrue(out.startswith(m + "&tr="))
        self.assertEqual(magnet_trackers(out), [TR_A, TR_B])
        self.assertIn("xt=urn:btih:0123456789abcdef0123456789abcdef01234567", out)
        self.assertIn("dn=hello", out)

    def test_keep_existing_and_dedupe(self):
        m = ("magnet:?xt=urn:btih:0123456789abcdef0123456789abcdef01234567"
             "&tr=" + TR_A.replace(":", "%3A").replace("/", "%2F"))
        out = magnet_add_trackers(m, [TR_A, TR_B, TR_B, TR_C])
        self.assertEqual(magnet_trackers(out), [TR_A, TR_B, TR_C])
        self.assertEqual(out.count("tr="), 3)

    def test_no_change_when_nothing_to_add(self):
        m = ("magnet:?xt=urn:btih:0123456789abcdef0123456789abcdef01234567"
             "&tr=" + TR_A.replace(":", "%3A").replace("/", "%2F"))
        self.assertEqual(magnet_add_trackers(m, [TR_A]), m)
        self.assertEqual(magnet_add_trackers(m, []), m)


class TorrentTrackerTest(unittest.TestCase):
    def test_adds_announce_and_preserves_info_hash(self):
        data = sample_torrent()
        before = torrent_info_hash(data)
        self.assertEqual(before, hashlib.sha1(
            bencode({b"name": b"demo.bin", b"piece length": 16384, b"length": 32768,
                     b"pieces": b"\x01" * 20})).hexdigest())
        out = torrent_add_trackers(data, [TR_A, TR_B])
        self.assertEqual(torrent_info_hash(out), before)
        top, _ = _decode_at(out, 0)
        self.assertEqual(top[b"announce"], TR_A.encode())
        self.assertEqual(top[b"announce-list"], [[TR_A.encode()], [TR_B.encode()]])
        self.assertEqual(top[b"creation date"], 1700000000)
        self.assertEqual(top[b"info"][b"name"], b"demo.bin")

    def test_keeps_existing_tiers_and_dedupes(self):
        data = sample_torrent(announce=TR_A, announce_list=[[TR_A, TR_B]])
        out = torrent_add_trackers(data, [TR_B, TR_C])
        top, _ = _decode_at(out, 0)
        self.assertEqual(top[b"announce-list"],
                         [[TR_A.encode(), TR_B.encode()], [TR_C.encode()]])
        self.assertEqual(top[b"announce"], TR_A.encode())

    def test_no_duplicate_when_all_present(self):
        data = sample_torrent(announce=TR_A, announce_list=[[TR_A]])
        out = torrent_add_trackers(data, [TR_A])
        self.assertEqual(out, data)

    def test_invalid_torrent_raises(self):
        with self.assertRaises(BencodeError):
            torrent_add_trackers(b"not a torrent", [TR_A])
        with self.assertRaises(BencodeError):
            torrent_add_trackers(b"d4:infod4:name1:ae", [TR_A])  # 尾部缺内容


class TrackerConfigTest(unittest.TestCase):
    def test_default_when_missing(self):
        self.assertTrue(_bt_trackers_clean(None))
        cfg = _bt_config_clean({})
        self.assertIn(TR_A, cfg["trackers"])

    def test_explicit_empty_means_dht_only(self):
        self.assertEqual(_bt_trackers_clean([]), [])
        self.assertEqual(_bt_config_clean({"trackers": []})["trackers"], [])

    def test_filter_invalid_and_dedupe(self):
        got = _bt_trackers_clean([TR_A, " " + TR_A + " ", "wss://tracker.example/ws",
                                  "ftp://x/announce", "http://tracker.dler.com:6969/announce"])
        self.assertEqual(got, [TR_A, "http://tracker.dler.com:6969/announce"])

    def test_string_input(self):
        got = _bt_trackers_clean(TR_A + "\n" + TR_B + ", " + TR_C)
        self.assertEqual(got, [TR_A, TR_B, TR_C])


class TrackerImportTest(unittest.TestCase):
    def test_parse_plain_text_list(self):
        text = "\n".join([
            TR_A,
            "",
            TR_B,
            "wss://tracker.webtorrent.dev/",
            "ftp://bad.example/announce",
            TR_A,
        ])
        self.assertEqual(parse_trackers_text(text), [TR_A, TR_B])

    def test_parse_html_and_markdown_links(self):
        text = ('<p>best trackers</p><a href="udp://tracker.opentrackr.org:1337/announce">x</a>\n'
                '- `udp://open.stealth.si:80/announce`\n'
                'http://tracker.dler.com:6969/announce.')
        self.assertEqual(parse_trackers_text(text),
                         [TR_A, TR_B, "http://tracker.dler.com:6969/announce"])

    def test_parse_empty_or_no_tracker(self):
        self.assertEqual(parse_trackers_text(""), [])
        self.assertEqual(parse_trackers_text("<html>no links here</html>"), [])

    def test_fetch_rejects_non_http_scheme(self):
        for bad in ("", "file:///etc/passwd", "ftp://x/y", "javascript:alert(1)"):
            with self.assertRaises(RqbitError):
                asyncio.run(fetch_trackers_from_url(bad))


if __name__ == "__main__":
    unittest.main()
