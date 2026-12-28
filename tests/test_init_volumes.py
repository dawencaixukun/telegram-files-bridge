# -*- coding: utf-8 -*-
"""初始化页存储位置探测（owner 16:21 第 1 条）测试：
services/volumes 探测逻辑 + /init/volumes 路由 + /init 页渲染（卷列表/容量条/默认路径）。
"""
import asyncio
import unittest
from unittest import mock

from services import volumes as V


def _entries():
    return V.parse_mountinfo_lines([
        # id parent maj:min root mountpoint opts optional... - fstype source superopts
        "10 1 8:1 / / rw,relatime - overlay overlay rw",
        "11 10 0:5 / /proc rw,nosuid - proc proc rw",
        "12 10 0:6 / /tmp rw - tmpfs tmpfs rw",
        "13 10 8:2 / /vol1 rw,relatime shared:1 - ext4 /dev/sda2 rw",
        "14 13 8:2 / /vol1/docker rw,relatime shared:1 - ext4 /dev/sda2 rw",
        "15 10 8:3 / /vol2 ro,relatime - ext4 /dev/sdb1 ro",
        "16 10 8:4 / /srv/my" + chr(92) + "040data rw,relatime - xfs /dev/sdc1 rw",
    ])


DEV = {"/": 1, "/vol1": 2, "/vol1/docker": 2, "/vol2": 3, "/srv/my data": 4}
USAGE = {
    "/": (100 * 1024 ** 3, 0, 30 * 1024 ** 3, 0.70),           # total, used, free, usedPct
    "/vol1": (4 * 1024 ** 4, 0, 2 * 1024 ** 4, 0.50),
    "/vol2": (4 * 1024 ** 4, 0, 3 * 1024 ** 4, 0.25),
    "/srv/my data": (8 * 1024 ** 4, 0, 1 * 1024 ** 4, 0.875),  # 87.5% 快满
}
WRITABLE = {"/": True, "/vol1": True, "/vol2": False, "/srv/my data": True}


def _fake_stat(path):
    m = mock.Mock()
    m.st_dev = DEV[path]
    m.st_mode = 0o40755
    return m


class VolumesProbeTest(unittest.TestCase):
    def _probe(self, entries=None, near=0.85):
        with mock.patch.object(V.os.path, "isdir", side_effect=lambda p: p in DEV), \
             mock.patch.object(V.os, "stat", side_effect=_fake_stat), \
             mock.patch.object(V, "_usage", side_effect=lambda p: USAGE[p]), \
             mock.patch.object(V, "_is_writable", side_effect=lambda p, o: WRITABLE.get(p, False)), \
             mock.patch.object(V, "_near_full_pct", return_value=near):
            return V.probe_volumes(_entries() if entries is None else entries)

    def test_mountinfo_parse(self):
        rows = _entries()
        m = {r["mount"]: r for r in rows}
        self.assertIn("/vol1", m)
        self.assertEqual(m["/vol1"]["fsType"], "ext4")
        self.assertIn("ro", m["/vol2"]["opts"].split(","))
        self.assertIn("/srv/my data", m)  # \040 反转义成空格

    def test_lists_volumes_dedupes_by_dev_and_skips_pseudo(self):
        r = self._probe()
        mounts = [v["mount"] for v in r["volumes"]]
        # /proc、/tmp(tmpfs) 不进列表；/vol1/docker 与 /vol1 同 st_dev → 只留 /vol1
        self.assertNotIn("/proc", mounts)
        self.assertNotIn("/tmp", mounts)
        self.assertNotIn("/vol1/docker", mounts)
        self.assertEqual(sorted(mounts), sorted(["/", "/vol1", "/vol2", "/srv/my data"]))

    def test_default_is_vol1_and_suggested_dir(self):
        r = self._probe()
        self.assertEqual(r["defaultMount"], "/vol1")
        self.assertEqual(r["defaultDir"], "/vol1/docker/tgb")
        first = r["volumes"][0]
        self.assertEqual(first["mount"], "/vol1")
        self.assertTrue(first["recommended"])
        self.assertEqual(first["suggestedDir"], "/vol1/docker/tgb")
        self.assertTrue(first["writable"])
        self.assertFalse(first["nearFull"])
        self.assertEqual(first["usedPctText"], "50%")
        self.assertEqual(first["freeText"], "2.0 TB")
        self.assertEqual(first["totalText"], "4.0 TB")

    def test_readonly_and_ephemeral_flags(self):
        vols = {v["mount"]: v for v in self._probe()["volumes"]}
        self.assertFalse(vols["/vol2"]["writable"])
        self.assertTrue(vols["/vol2"]["readOnly"])
        self.assertTrue(vols["/"]["ephemeral"])
        self.assertFalse(vols["/vol1"]["ephemeral"])

    def test_near_full_marked(self):
        vols = {v["mount"]: v for v in self._probe()["volumes"]}
        self.assertTrue(vols["/srv/my data"]["nearFull"])   # 87.5% >= 85%
        self.assertFalse(vols["/vol1"]["nearFull"])
        vols2 = {v["mount"]: v for v in self._probe(near=0.90)["volumes"]}
        self.assertFalse(vols2["/srv/my data"]["nearFull"])

    def test_default_fallback_when_vol1_absent(self):
        rows = V.parse_mountinfo_lines([
            "10 1 8:1 / / rw - overlay overlay rw",
            "11 10 8:3 / /vol2 rw,relatime - ext4 /dev/sdb1 rw",
        ])
        with mock.patch.object(V.os.path, "isdir", side_effect=lambda p: p in DEV), \
             mock.patch.object(V.os, "stat", side_effect=_fake_stat), \
             mock.patch.object(V, "_usage", side_effect=lambda p: USAGE[p]), \
             mock.patch.object(V, "_is_writable", side_effect=lambda p, o: WRITABLE.get(p, False)), \
             mock.patch.object(V, "_near_full_pct", return_value=0.85), \
             mock.patch.dict(WRITABLE, {"/vol2": True}):
            r = V.probe_volumes(rows)
        self.assertEqual(r["defaultMount"], "/vol2")
        self.assertEqual(r["defaultDir"], "/vol2/docker/tgb")

    def test_default_uses_largest_plain_volume_without_nas_vols(self):
        vols = [
            {"mount": "/data", "writable": True, "ephemeral": False, "free": 5 * 1024 ** 3},
            {"mount": "/backup", "writable": True, "ephemeral": False, "free": 9 * 1024 ** 3},
            {"mount": "/", "writable": True, "ephemeral": True, "free": 50 * 1024 ** 3},
        ]
        self.assertEqual(V._default_mount(vols), "/backup")

    def test_default_skips_readonly_vol1(self):
        vols = [
            {"mount": "/vol1", "writable": False, "ephemeral": False, "free": 0},
            {"mount": "/volume1", "writable": True, "ephemeral": False, "free": 2 * 1024 ** 3},
        ]
        self.assertEqual(V._default_mount(vols), "/volume1")
        # /vol1 可写时仍优先 /vol1（即使 /volume1 更大）
        vols[0]["writable"] = True
        self.assertEqual(V._default_mount(vols), "/vol1")

    def test_nothing_writable_falls_back_to_root_or_legacy(self):
        self.assertEqual(V._default_mount([{"mount": "/", "writable": True, "ephemeral": True, "free": 1}]), "/")
        self.assertEqual(V._default_mount([{"mount": "/vol1", "writable": False, "ephemeral": False, "free": 0}]), "")
        with mock.patch.object(V, "_read_mount_entries", return_value=[]), \
             mock.patch.object(V, "_windows_entries", return_value=[]), \
             mock.patch.object(V, "_near_full_pct", return_value=0.85):
            r = V.probe_volumes()
        self.assertEqual(r["volumes"], [])
        self.assertEqual(r["defaultMount"], "")
        self.assertEqual(r["defaultDir"], "/vol1/docker/tgb")

    def test_suggested_dir_and_fmt(self):
        self.assertEqual(V.suggested_dir("/vol1"), "/vol1/docker/tgb")
        self.assertEqual(V.suggested_dir("/"), "/docker/tgb")
        self.assertEqual(V.fmt_bytes(1536), "1.5 KB")
        self.assertEqual(V.fmt_bytes(0), "0 B")
        self.assertEqual(V.fmt_bytes(2 * 1024 ** 4), "2.0 TB")


def _vol(mount, used_pct, writable=True, recommended=False, free_text="2.0 TB", total_text="4.0 TB"):
    total = 4 * 1024 ** 4
    free = int(total * (1 - used_pct))
    return {
        "mount": mount, "name": mount.strip("/"), "fsType": "ext4",
        "total": total, "used": total - free, "free": free, "usedPct": used_pct,
        "freeText": free_text, "totalText": total_text,
        "usedPctText": "{}%".format(round(used_pct * 100)),
        "writable": writable, "readOnly": not writable,
        "nearFull": used_pct >= 0.85, "ephemeral": False, "recommended": recommended,
        "suggestedDir": V.suggested_dir(mount),
    }


FAKE_PROBE = {
    "volumes": [
        _vol("/vol1", 0.5, recommended=True),
        _vol("/vol2", 0.92, free_text="320.0 GB"),
        _vol("/vol3", 0.1, writable=False, free_text="3.6 TB"),
    ],
    "defaultMount": "/vol1",
    "defaultDir": "/vol1/docker/tgb",
    "nearFullPct": 0.85,
    "probedAt": 0,
}


class InitVolumesRouteTest(unittest.TestCase):
    def test_probe_route_returns_volumes(self):
        from routers import auth as auth_router
        async def _open():
            return True
        with mock.patch.object(auth_router, "_init_gate_open", _open), \
             mock.patch.object(V, "probe_volumes", return_value=FAKE_PROBE):
            resp = asyncio.run(auth_router.init_volumes())
        self.assertEqual(resp.status_code, 200)
        import json
        data = json.loads(resp.body.decode("utf-8"))
        self.assertTrue(data["ok"])
        self.assertEqual(data["defaultMount"], "/vol1")
        self.assertEqual(data["defaultDir"], "/vol1/docker/tgb")
        self.assertEqual(len(data["volumes"]), 3)
        v2 = [v for v in data["volumes"] if v["mount"] == "/vol2"][0]
        self.assertTrue(v2["nearFull"])
        v3 = [v for v in data["volumes"] if v["mount"] == "/vol3"][0]
        self.assertFalse(v3["writable"])

    def test_probe_route_closed_after_init(self):
        from routers import auth as auth_router
        async def _closed():
            return False
        with mock.patch.object(auth_router, "_init_gate_open", _closed):
            resp = asyncio.run(auth_router.init_volumes())
        self.assertEqual(resp.status_code, 403)
        import json
        data = json.loads(resp.body.decode("utf-8"))
        self.assertFalse(data["ok"])

    def test_probe_route_probe_error_graceful(self):
        from routers import auth as auth_router
        async def _open():
            return True
        with mock.patch.object(auth_router, "_init_gate_open", _open), \
             mock.patch.object(V, "probe_volumes", side_effect=RuntimeError("boom")):
            resp = asyncio.run(auth_router.init_volumes())
        self.assertEqual(resp.status_code, 200)
        import json
        data = json.loads(resp.body.decode("utf-8"))
        self.assertFalse(data["ok"])
        self.assertEqual(data["defaultDir"], "/vol1/docker/tgb")

    def test_public_paths_include_probe(self):
        from core import config
        self.assertIn("/init/volumes", config.PUBLIC_PATHS)
        self.assertIn("/init", config.PUBLIC_PATHS)


class InitTemplateVolumesTest(unittest.TestCase):
    def _render(self, variant="init", probe=None):
        from core.templates import templates
        orig = templates.env.globals.get("init_storage")
        templates.env.globals["init_storage"] = lambda: (FAKE_PROBE if probe is None else probe)
        try:
            return templates.env.get_template("login.html").render(
                request=None, variant=variant, error="", initialized=False)
        finally:
            templates.env.globals["init_storage"] = orig

    def test_init_page_lists_volumes_with_capacity_bars(self):
        html = self._render()
        self.assertIn('name="nas_data_dir"', html)
        self.assertIn('value="/vol1/docker/tgb"', html)        # 无 defaultPick 时回退旧默认值
        self.assertIn('id="diskCards"', html)
        for m in ("/vol1", "/vol2", "/vol3"):
            self.assertIn('data-mount="{}"'.format(m), html)
        # spec §10.4：选盘 = 卡片列表（不是下拉），每张卡有盘名/容量条/容量文案/标签
        self.assertIn('class="disk-card selected"', html)            # /vol1 默认选中
        self.assertIn('class="disk-card near-full"', html)            # /vol2 快满（琥珀条 + 快满了标签）
        self.assertIn('class="disk-card"', html)
        self.assertIn('class="disk-card near-full"', html)
        self.assertNotIn("volMenu", html)
        self.assertNotIn("vol-picker", html)
        self.assertIn("可用 2.0 TB / 共 4.0 TB", html)
        self.assertIn("可用 320.0 GB / 共 4.0 TB", html)
        # 占比条：已用 50% → 宽度 50.0%；快满的 /vol2 走黄色 warn
        self.assertIn('class="vol-bar"><i style="width:50.0%"></i>', html)
        self.assertIn('class="vol-bar warn"><i style="width:92.0%"></i>', html)
        self.assertIn("快满了", html)
        self.assertIn("只读", html)
        self.assertIn("推荐", html)
        self.assertIn("/init/volumes", html)                    # 前端用探测接口刷新
        # 选文件夹 = 目录浏览器（浏览即选中，gtask_80922054ea）：面包屑 + 子文件夹列表 + 「新建文件夹」
        self.assertIn('id="dirBrowser"', html)
        self.assertIn('id="dirCrumbs"', html)
        self.assertIn('id="dirList"', html)
        self.assertIn('id="dirNewToggle"', html)
        # 二次确认按钮与「已选文件夹」那一行已去掉，只留面包屑一条路径 + 实时提示行
        self.assertNotIn('id="dirUseBtn"', html)
        self.assertNotIn('已选文件夹', html)
        self.assertNotIn('id="nasDirPath"', html)
        self.assertIn('将保存到 ', html)
        self.assertIn('id="dirNewName"', html)
        self.assertIn('value="tgb"', html)                      # 新建文件夹默认建议 tgb（可改）
        self.assertNotIn("nasDirManualToggle", html)            # 不是手动输入：手填只收在折叠的高级入口里
        self.assertIn('<details class="vol-advanced" id="nasDirAdvanced">', html)
        # 样式在 static/css/main.css（不在页面内联）
        import os
        css = open(os.path.join(os.path.dirname(__file__), "..", "static", "css", "main.css"), encoding="utf-8").read()
        for sel in (".disk-card", ".disk-card.selected", ".vol-bar", ".vol-tag", ".dir-browser", ".dir-item", ".dir-actions"):
            self.assertIn(sel, css)

    def test_init_page_empty_probe_still_has_default_dir(self):
        empty = {"volumes": [], "defaultMount": "", "defaultDir": "/vol1/docker/tgb",
                 "nearFullPct": 0.85, "probedAt": 0}
        html = self._render(probe=empty)
        self.assertIn("没有检测到已挂载的数据盘", html)
        self.assertIn('value="/vol1/docker/tgb"', html)
        self.assertIn('name="nas_data_dir"', html)
        self.assertIn('id="dirBrowser"', html)

    def test_host_path_label_for_data_mount(self):
        # fnOS compose: 容器内 /data 映射宿主 /vol1/docker/tgb（TGB_HOST_DATA_DIR）
        v = _vol("/data", 0.07, recommended=True)
        v["hostPath"] = "/vol1/docker/tgb"
        v["suggestedDir"] = "/vol1/docker/tgb"
        probe = {"volumes": [v], "defaultMount": "/data", "defaultDir": "/vol1/docker/tgb",
                 "defaultPick": "/vol1/docker/tgb", "nearFullPct": 0.85, "probedAt": 0}
        html = self._render(probe=probe)
        self.assertIn('value="/vol1/docker/tgb"', html)
        self.assertIn('data-mount="/data"', html)
        self.assertIn('data-label="/vol1/docker/tgb"', html)
        self.assertIn('<span class="disk-card-name">/vol1/docker/tgb</span>', html)
        self.assertIn('id="dirBrowser" data-mount="/data" data-path="/vol1/docker/tgb"', html)

    def test_login_variant_has_no_volume_picker(self):
        html = self._render(variant="login")
        self.assertNotIn("volPicker", html)
        self.assertNotIn('name="nas_data_dir"', html)


class InitSubmitStoresChosenDirTest(unittest.TestCase):
    """选什么存什么：/init 提交选中的卷路径 → .ui_config.json 的 nas_data_dir 就是它。"""

    def test_post_init_persists_selected_nas_dir(self):
        import os
        import tempfile
        from urllib.parse import urlencode
        from starlette.requests import Request
        from routers import auth as auth_router
        from core import state

        tmp = tempfile.mkdtemp(prefix="tgb-init-vol-")
        orig_file = state._UI_CONFIG_FILE
        orig_cfg = dict(state._UI_CONFIG)
        state._UI_CONFIG_FILE = os.path.join(tmp, ".ui_config.json")
        state._UI_CONFIG.update({"quiet_mode": False, "deployment_mode": "vps",
                                 "nas_data_dir": "", "onboarding_done": False})

        body = urlencode({
            "otp": "AAAA-BBBB-CCCC",
            "deployment_mode": "nas",
            "nas_data_dir": "/vol2/docker/tgb",
            "username": "admin",
            "password": "TestPassw0rd-For-Test-Only",
            "password2": "TestPassw0rd-For-Test-Only",
        }).encode()
        scope = {"type": "http", "method": "POST", "path": "/init",
                 "headers": [(b"content-type", b"application/x-www-form-urlencoded")],
                 "query_string": b"", "client": ("127.0.0.1", 51234)}

        async def receive():
            return {"type": "http.request", "body": body, "more_body": False}

        async def _ok():
            return True

        async def _noop(*a, **k):
            return None

        try:
            with mock.patch.object(auth_router, "_init_gate_open", _ok), \
                 mock.patch.object(auth_router, "_login_blocked", lambda ip: False), \
                 mock.patch.object(auth_router, "_save_backend_credentials", lambda *a, **k: None), \
                 mock.patch.object(auth_router, "_mark_initialized", lambda: None), \
                 mock.patch.object(auth_router, "_set_portal_cookie", lambda resp, **k: None), \
                 mock.patch.object(auth_router, "_clear_login_failures", lambda ip: None), \
                 mock.patch.object(auth_router.BACKEND, "auth_bootstrap", _noop):
                resp = asyncio.run(auth_router.init_submit(Request(scope, receive)))
            self.assertEqual(resp.status_code, 303)
            self.assertEqual(state.deployment_mode(), "nas")
            self.assertEqual(state.nas_data_dir(), "/vol2/docker/tgb")
            import json
            with open(state._UI_CONFIG_FILE, encoding="utf-8") as f:
                saved = json.load(f)
            self.assertEqual(saved.get("nas_data_dir"), "/vol2/docker/tgb")
        finally:
            state._UI_CONFIG_FILE = orig_file
            state._UI_CONFIG.clear()
            state._UI_CONFIG.update(orig_cfg)


class VolumeForDirAndOnboardingTest(unittest.TestCase):
    def test_volume_for_dir_longest_prefix(self):
        data = {"volumes": [_vol("/data", 0.07), _vol("/", 0.07)]}
        v = V.volume_for_dir("/data/downloads/tg", data)
        self.assertIsNotNone(v)
        self.assertEqual(v["mount"], "/data")
        self.assertEqual(V.volume_for_dir("/nowhere/x", data)["mount"], "/")
        self.assertIsNone(V.volume_for_dir("", data))

    def test_onboarding_shows_capacity_of_data_volume(self):
        from core.templates import templates
        html = templates.env.get_template("onboarding.html").render(
            request=None, mode="nas", nas_dir="/data", nas_vol=_vol("/data", 0.07),
            tg_creds_saved=False, openlist_saved=False, done=False)
        self.assertIn("/data", html)
        self.assertIn("可用 2.0 TB / 共 4.0 TB", html)
        # 没传 nas_vol 时退回原来的纯路径展示
        html2 = templates.env.get_template("onboarding.html").render(
            request=None, mode="nas", nas_dir="/data",
            tg_creds_saved=False, openlist_saved=False, done=False)
        self.assertIn("/data", html2)
        self.assertNotIn("所在卷", html2)


class DisplayProbeTest(unittest.TestCase):
    """展示口径（spec §10.6）：容器临时盘彻底出局；defaultPick = 默认卷的默认定位。"""

    def test_drops_ephemeral_when_real_exists(self):
        data = {"volumes": [
            {"mount": "/data", "ephemeral": False, "writable": True},
            {"mount": "/", "ephemeral": True, "writable": True},
        ], "defaultMount": "/data", "defaultDir": "/vol1/docker/tgb"}
        with mock.patch.object(V, "default_dir_for_volume", return_value="/data"):
            out = V.display_probe(data)
        self.assertEqual([v["mount"] for v in out["volumes"]], ["/data"])
        self.assertEqual(out["defaultMount"], "/data")
        self.assertEqual(out["defaultPick"], "/data")

    def test_drops_ephemeral_even_when_alone(self):
        data = {"volumes": [{"mount": "/", "ephemeral": True, "writable": True}],
                "defaultMount": "/", "defaultDir": "/docker/tgb"}
        out = V.display_probe(data)
        self.assertEqual(out["volumes"], [])
        self.assertEqual(out["defaultMount"], "")
        self.assertEqual(out["defaultPick"], "/docker/tgb")

    def test_default_mount_falls_back_when_hidden_default(self):
        data = {"volumes": [
            {"mount": "/", "ephemeral": True, "writable": True},
            {"mount": "/vol1", "ephemeral": False, "writable": True},
        ], "defaultMount": "/", "defaultDir": "/docker/tgb"}
        with mock.patch.object(V, "default_dir_for_volume", return_value="/vol1"):
            out = V.display_probe(data)
        self.assertEqual(out["defaultMount"], "/vol1")
        self.assertEqual(out["defaultPick"], "/vol1")


class StaticAssetVersionTest(unittest.TestCase):
    """designer 16:58 ①：/init、/login、/onboarding 的 CSS/JS 要带内容哈希版本号。
    静态资源 Cache-Control: public, max-age=86400 —— URL 不带 ?v= 时浏览器一天内
    不会回源，改了 main.css（如 .vol-picker/.initcode-*）用户仍看到旧样式。
    """

    def test_init_login_onboarding_assets_versioned(self):
        import re
        from core.templates import templates
        htmls = [
            templates.env.get_template("login.html").render(
                request=None, variant="init", error="", initialized=False),
            templates.env.get_template("login.html").render(
                request=None, variant="login", error="", initialized=True),
            templates.env.get_template("onboarding.html").render(request=None),
        ]
        for html in htmls:
            for asset in ("css/tokens.css", "css/main.css", "css/skin.css", "js/app.js"):
                self.assertRegex(html, r'/static/%s\?v=[0-9a-f]{10}' % re.escape(asset))
            self.assertNotRegex(html, r'/static/css/main\.css"')
