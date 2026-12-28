# -*- coding: utf-8 -*-
"""/init 数据盘与文件夹选择器（spec §10.4 / owner 17:01：自定义选文件夹，不写死 docker/tgb，不手填路径）测试。

覆盖：services.volumes 的路径归一/宿主映射、browse_dir（默认定位盘根/上次目录/tgb 旧数据、可写标记、
根外拒绝）、create_subdir（新建文件夹）、prepare_data_dir（提交整理）+ /init/dirs、/init/dirs/mkdir
路由门禁 + /init 模板（盘卡片 + 目录浏览器 + 折叠的「手动填写路径」高级入口）。
"""
import asyncio
import json
import os
import shutil
import tempfile
import unittest
from unittest import mock

from services import volumes as V


def _node(p):
    return os.path.normpath(p).replace(chr(92), "/")


class _TmpVolumeCase(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="tgb-dirpick-")
        self.root_n = _node(self.root)
        self.probe = {
            "volumes": [{
                "mount": self.root, "hostPath": "", "name": "vol",
                "writable": True, "ephemeral": False, "recommended": True,
                "suggestedDir": self.root_n + "/docker/tgb", "nearFull": False,
                "freeText": "2.0 TB", "totalText": "4.0 TB", "usedPctText": "50%",
                "free": 2, "total": 4, "usedPct": 0.5,
            }],
            "defaultMount": self.root,
            "defaultDir": self.root_n + "/docker/tgb",
            "nearFullPct": 0.85,
        }

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)

    def _mkdir(self, *parts):
        d = os.path.join(self.root, *parts)
        os.makedirs(d, exist_ok=True)
        return d

    def _file(self, *parts):
        f = os.path.join(self.root, *parts)
        os.makedirs(os.path.dirname(f), exist_ok=True)
        with open(f, "w", encoding="utf-8") as fh:
            fh.write("x")
        return f

    def _browse(self, path="", saved="", probe=None):
        data = probe or self.probe
        with mock.patch.object(V, "_saved_data_dir", return_value=saved):
            return V.browse_dir(self.root, path, data=data)


class PathHelperTest(unittest.TestCase):
    def test_norm_path(self):
        self.assertEqual(V._norm_path("/vol1/docker/../tgb/"), "/vol1/tgb")
        self.assertEqual(V._norm_path("/a//b/./c"), "/a/b/c")
        self.assertEqual(V._norm_path("/../../etc"), "/etc")
        self.assertEqual(V._norm_path("relative/x"), "")
        self.assertEqual(V._norm_path("C:\\x\\y"), "C:/x/y")

    def test_container_path_maps_host_alias(self):
        v = {"mount": "/vol1", "hostPath": "/vol1"}
        self.assertEqual(V.container_path(v, "/vol1/tgb"), "/vol1/tgb")
        self.assertEqual(V.container_path(v, "/vol2/tgb"), "")
        # 容器内挂的是 /data、宿主是 /vol1/docker/tgb（旧 compose 口径）
        v2 = {"mount": "/data", "hostPath": "/vol1/docker/tgb"}
        self.assertEqual(V.container_path(v2, "/vol1/docker/tgb"), "/data")
        self.assertEqual(V.container_path(v2, "/vol1/docker/tgb/sub"), "/data/sub")
        self.assertEqual(V.container_path(v2, "/data/sub"), "/data/sub")
        self.assertEqual(V.container_path(v2, "/vol1/tgb"), "")  # 没挂进容器，不能选

    def test_display_path(self):
        v = {"mount": "/vol1", "hostPath": ""}
        self.assertEqual(V.display_path(v, "/vol1/docker/tgb"), "/vol1/docker/tgb")
        v2 = {"mount": "/data", "hostPath": "/vol1/docker/tgb"}
        self.assertEqual(V.display_path(v2, "/data"), "/vol1/docker/tgb")
        self.assertEqual(V.display_path(v2, "/data/sub"), "/vol1/docker/tgb/sub")
        # spec §10.3/13i：盘挂到 /disks/vol1，界面仍显示宿主 /vol1
        v3 = {"mount": "/disks/vol1", "hostPath": "/vol1"}
        self.assertEqual(V.display_path(v3, "/disks/vol1/tgb"), "/vol1/tgb")
        self.assertEqual(V.container_path(v3, "/vol1/tgb"), "/disks/vol1/tgb")

    def test_host_data_dirs_env_mapping(self):
        with mock.patch.dict(os.environ, {"TGB_HOST_DATA_DIRS": "/vol1:/disks/vol1, /vol2:/disks/vol2"}):
            self.assertEqual(V._host_dir_maps(), {"/disks/vol1": "/vol1", "/disks/vol2": "/vol2"})
            with mock.patch.object(V, "_usage", return_value=(100, 1, 99, 0.01)), \
                 mock.patch.object(V, "_is_writable", return_value=True):
                vol = V._build_volume("/disks/vol1", "ext4", "rw", 0.85)
        self.assertEqual(vol["hostPath"], "/vol1")

    def test_validate_dir_name(self):
        self.assertEqual(V.validate_dir_name(" tgb "), ("tgb", ""))
        self.assertEqual(V.validate_dir_name("资料 2026"), ("资料 2026", ""))
        for bad in ("", "   ", ".", "..", ".hidden", "a/b", "a" + chr(92) + "b", "x" * 101):
            name, err = V.validate_dir_name(bad)
            self.assertEqual(name, "")
            self.assertTrue(err, bad)


class BrowseDirTest(_TmpVolumeCase):
    def test_default_is_volume_root_when_no_history(self):
        self._mkdir("tgb", "inner")
        self._mkdir("docs")
        r = self._browse("")
        self.assertTrue(r["ok"])
        self.assertEqual(r["path"], self.root_n)
        self.assertEqual(r["displayPath"], self.root_n)
        self.assertTrue(r["isRoot"])
        self.assertEqual(r["parent"], "")
        self.assertEqual(r["volumeLabel"], self.root_n)
        self.assertEqual([d["name"] for d in r["dirs"]], ["docs", "tgb"])
        self.assertTrue(r["canWrite"])

    def test_default_locates_last_used_dir(self):
        self._mkdir("tgbdata", "sub")
        r = self._browse("", saved=self.root_n + "/tgbdata")
        self.assertTrue(r["ok"])
        self.assertEqual(r["path"], self.root_n + "/tgbdata")
        self.assertEqual([d["name"] for d in r["dirs"]], ["sub"])
        self.assertEqual(r["parent"], self.root_n)

    def test_default_uses_legacy_docker_tgb_only_when_it_has_data(self):
        self._mkdir("docker", "tgb")
        r = self._browse("")
        self.assertEqual(r["path"], self.root_n)             # 空 docker/tgb 不算「上次用过」
        self._mkdir("docker", "tgb", "state")
        r2 = self._browse("")
        self.assertEqual(r2["path"], self.root_n + "/docker/tgb")

    def test_lists_only_subfolders(self):
        self._mkdir("tgb", "sub1")
        self._mkdir("tgb", "sub2")
        self._file("tgb", "file.txt")
        r = self._browse(self.root_n + "/tgb")
        self.assertTrue(r["ok"])
        self.assertEqual([d["name"] for d in r["dirs"]], ["sub1", "sub2"])
        self.assertEqual(r["parent"], self.root_n)
        self.assertFalse(r["isRoot"])
        self.assertTrue(r["dirs"][0]["writable"])

    def test_path_outside_volume_rejected(self):
        r = self._browse("/etc")
        self.assertFalse(r["ok"])
        self.assertIn("不在这个盘", r["message"])

    def test_nonexistent_dir_rejected(self):
        r = self._browse(self.root_n + "/does-not-exist")
        self.assertFalse(r["ok"])
        self.assertIn("不存在", r["message"])

    def test_traversal_stays_inside_volume(self):
        # 卷内 .. 正常消解（/docker/../tgb → /tgb）
        self._mkdir("tgb")
        self._mkdir("docker")
        r = self._browse(self.root_n + "/docker/../tgb")
        self.assertTrue(r["ok"])
        self.assertEqual(r["path"], self.root_n + "/tgb")
        # 借 .. 逃出盘根 → 直接拒绝，不列盘外目录
        r2 = self._browse(self.root_n + "/../../..")
        self.assertFalse(r2["ok"])
        self.assertIn("不在这个盘", r2["message"])

    def test_readonly_or_unknown_volume_rejected(self):
        probe = json.loads(json.dumps(self.probe))
        probe["volumes"][0]["writable"] = False
        r = self._browse("", probe=probe)
        self.assertFalse(r["ok"])
        self.assertIn("只读", r["message"])
        r2 = V.browse_dir("/no/such/vol", "", data=self.probe)
        self.assertFalse(r2["ok"])

    def test_symlink_escape_not_listed(self):
        outside = tempfile.mkdtemp(prefix="tgb-outside-")
        try:
            self._mkdir("tgb")
            link = os.path.join(self.root, "tgb", "escape")
            try:
                os.symlink(outside, link)
            except (OSError, NotImplementedError):
                self.skipTest("symlink not available")
            r = self._browse(self.root_n + "/tgb")
            self.assertTrue(r["ok"])
            self.assertNotIn("escape", [d["name"] for d in r["dirs"]])
            # 直接访问指向盘外的软链路径 → 400（ok False）
            r2 = self._browse(link)
            self.assertFalse(r2["ok"])
        finally:
            shutil.rmtree(outside, ignore_errors=True)


class CreateSubdirTest(_TmpVolumeCase):
    def test_create_new_folder(self):
        self._mkdir("tgb")
        r = V.create_subdir(self.root, self.root_n + "/tgb", "2026 资料", data=self.probe)
        self.assertTrue(r["ok"])
        self.assertTrue(r["created"])
        self.assertEqual(r["displayPath"], self.root_n + "/tgb/2026 资料")
        self.assertTrue(os.path.isdir(os.path.join(self.root, "tgb", "2026 资料")))

    def test_create_at_volume_root(self):
        r = V.create_subdir(self.root, "", "tgb", data=self.probe)
        self.assertTrue(r["ok"])
        self.assertTrue(r["created"])
        self.assertEqual(r["displayPath"], self.root_n + "/tgb")

    def test_existing_folder_is_selected_not_recreated(self):
        self._mkdir("tgb")
        r = V.create_subdir(self.root, self.root_n, "tgb", data=self.probe)
        self.assertTrue(r["ok"])
        self.assertFalse(r["created"])
        self.assertEqual(r["displayPath"], self.root_n + "/tgb")

    def test_existing_file_conflict(self):
        self._file("tgb")
        r = V.create_subdir(self.root, self.root_n, "tgb", data=self.probe)
        self.assertFalse(r["ok"])
        self.assertIn("同名", r["message"])

    def test_bad_names_rejected(self):
        for bad in ("", "a/b", "..", ".hidden"):
            r = V.create_subdir(self.root, self.root_n, bad, data=self.probe)
            self.assertFalse(r["ok"], bad)
            self.assertTrue(r["message"])

    def test_parent_outside_volume_rejected(self):
        r = V.create_subdir(self.root, "/tmp", "x", data=self.probe)
        self.assertFalse(r["ok"])

    def test_readonly_volume_rejected(self):
        probe = json.loads(json.dumps(self.probe))
        probe["volumes"][0]["writable"] = False
        r = V.create_subdir(self.root, self.root_n, "x", data=probe)
        self.assertFalse(r["ok"])


class PrepareDataDirTest(_TmpVolumeCase):
    def test_missing_dir_gets_created_on_submit(self):
        with mock.patch.object(V, "display_probe", return_value=self.probe):
            out = V.prepare_data_dir(self.root_n + "/tgbdata")
        self.assertEqual(out, self.root_n + "/tgbdata")
        self.assertTrue(os.path.isdir(os.path.join(self.root, "tgbdata")))

    def test_existing_folder_kept(self):
        self._mkdir("tgb")
        with mock.patch.object(V, "display_probe", return_value=self.probe):
            out = V.prepare_data_dir(self.root_n + "/tgb")
        self.assertEqual(out, self.root_n + "/tgb")

    def test_empty_falls_back_to_default_dir(self):
        with mock.patch.object(V, "display_probe", return_value=self.probe):
            self.assertEqual(V.prepare_data_dir(""), self.root_n + "/docker/tgb")

    def test_outside_path_kept_untouched(self):
        with mock.patch.object(V, "display_probe", return_value=self.probe):
            self.assertEqual(V.prepare_data_dir("/vol2/docker/tgb"), "/vol2/docker/tgb")


class DirPickerRouteTest(_TmpVolumeCase):
    def test_dirs_route_gate_open_and_closed(self):
        from routers import auth as auth_router

        async def _open():
            return True

        async def _closed():
            return False

        self._mkdir("tgb", "inner")
        with mock.patch.object(auth_router, "_init_gate_open", _open), \
             mock.patch.object(V, "display_probe", return_value=self.probe), \
             mock.patch.object(V, "_saved_data_dir", return_value=""):
            resp = asyncio.run(auth_router.init_dirs(mount=self.root, path=""))
            resp2 = asyncio.run(auth_router.init_dirs(mount=self.root, path=self.root_n + "/tgb"))
            resp3 = asyncio.run(auth_router.init_dirs(mount=self.root, path="/etc"))
        self.assertEqual(resp.status_code, 200)
        data = json.loads(resp.body.decode("utf-8"))
        self.assertTrue(data["ok"])
        self.assertEqual(data["path"], self.root_n)
        self.assertEqual([d["name"] for d in data["dirs"]], ["tgb"])
        d2 = json.loads(resp2.body.decode("utf-8"))
        self.assertEqual([d["name"] for d in d2["dirs"]], ["inner"])
        self.assertEqual(resp3.status_code, 400)             # 盘外路径 400（spec §10.6 / 13g）

        with mock.patch.object(auth_router, "_init_gate_open", _closed):
            resp_c = asyncio.run(auth_router.init_dirs(mount=self.root, path=""))
        self.assertEqual(resp_c.status_code, 403)

    def test_mkdir_route(self):
        from starlette.requests import Request
        from routers import auth as auth_router

        async def _open():
            return True

        def _req(body):
            raw = json.dumps(body).encode("utf-8")

            async def receive():
                return {"type": "http.request", "body": raw, "more_body": False}

            scope = {"type": "http", "method": "POST", "path": "/init/dirs/mkdir",
                     "headers": [(b"content-type", b"application/json")],
                     "query_string": b"", "client": ("127.0.0.1", 1)}
            return Request(scope, receive)

        with mock.patch.object(auth_router, "_init_gate_open", _open), \
             mock.patch.object(V, "display_probe", return_value=self.probe):
            resp = asyncio.run(auth_router.init_dirs_mkdir(
                _req({"mount": self.root, "parent": self.root_n, "name": "我的数据"})))
        self.assertEqual(resp.status_code, 200)
        data = json.loads(resp.body.decode("utf-8"))
        self.assertTrue(data["ok"])
        self.assertTrue(data["created"])
        self.assertTrue(os.path.isdir(os.path.join(self.root, "我的数据")))

        with mock.patch.object(auth_router, "_init_gate_open", _open), \
             mock.patch.object(V, "display_probe", return_value=self.probe):
            bad = asyncio.run(auth_router.init_dirs_mkdir(
                _req({"mount": self.root, "parent": self.root_n, "name": "a/b"})))
        self.assertEqual(bad.status_code, 400)
        self.assertFalse(json.loads(bad.body.decode("utf-8"))["ok"])

    def test_public_paths_include_dir_picker(self):
        from core import config
        self.assertIn("/init/dirs", config.PUBLIC_PATHS)
        self.assertIn("/init/dirs/mkdir", config.PUBLIC_PATHS)


FAKE_PROBE = {
    "volumes": [{
        "mount": "/vol1", "hostPath": "", "name": "vol1", "fsType": "ext4",
        "total": 4 * 1024 ** 4, "used": 2 * 1024 ** 4, "free": 2 * 1024 ** 4,
        "usedPct": 0.5, "freeText": "2.0 TB", "totalText": "4.0 TB", "usedPctText": "50%",
        "writable": True, "readOnly": False, "nearFull": False, "ephemeral": False,
        "recommended": True, "suggestedDir": "/vol1/docker/tgb",
    }],
    "defaultMount": "/vol1", "defaultDir": "/vol1/docker/tgb", "defaultPick": "/vol1",
    "nearFullPct": 0.85, "probedAt": 0,
}


class InitTemplateDirPickerTest(unittest.TestCase):
    def _render(self, probe=None, variant="init"):
        from core.templates import templates
        orig = templates.env.globals.get("init_storage")
        templates.env.globals["init_storage"] = lambda: (FAKE_PROBE if probe is None else probe)
        try:
            return templates.env.get_template("login.html").render(
                request=None, variant=variant, error="", initialized=False)
        finally:
            templates.env.globals["init_storage"] = orig

    def test_cards_and_folder_browser_no_visible_manual_input(self):
        html = self._render()
        # 选盘 = 卡片（不是下拉）；单盘也直接一张卡
        self.assertNotIn("volMenu", html)
        self.assertIn('id="diskCards"', html)
        self.assertIn('class="disk-card selected"', html)
        self.assertIn('<span class="disk-card-name">/vol1</span>', html)
        self.assertIn("可用 2.0 TB / 共 4.0 TB · 已用 50%", html)
        # 选文件夹 = 目录浏览器；默认停在盘根（defaultPick），不是写死的 docker/tgb
        self.assertIn('type="hidden" id="nas_data_dir" name="nas_data_dir" value="/vol1"', html)
        self.assertIn('id="dirBrowser" data-mount="/vol1" data-path="/vol1"', html)
        self.assertIn('id="dirCrumbs"', html)
        self.assertIn('id="dirList"', html)
        self.assertIn('id="dirUp"', html)
        # 浏览即选中：无「用这个文件夹」二次确认按钮、无第二行「已选文件夹」，只有面包屑 + 实时提示
        self.assertNotIn('id="dirUseBtn"', html)
        self.assertNotIn('已选文件夹', html)
        self.assertIn('将保存到 ', html)
        self.assertIn('（盘根）· 建议新建一个子文件夹', html)
        self.assertIn('这个文件夹里还没有子文件夹', html)
        self.assertIn('这个文件夹不可写，请换一个或返回上一级', html)
        self.assertIn("sep.textContent = '›'", html)
        self.assertIn('id="dirNewToggle"', html)
        self.assertIn('id="dirNewName" value="tgb"', html)       # 新建默认建议 tgb（可改，不写死）
        self.assertIn("/init/dirs", html)
        self.assertIn("/init/dirs/mkdir", html)
        # 「手动填写路径」只收在末尾折叠的高级入口里（默认不展开）
        self.assertIn('<details class="vol-advanced" id="nasDirAdvanced">', html)
        self.assertNotIn("nasDirManualToggle", html)
        self.assertNotIn("nasDirManualBox", html)
        # 只有隐藏域承载提交值 + 折叠区里的高级输入，没有常驻的路径输入框
        self.assertEqual(html.count('id="nas_data_dir"'), 1)
        self.assertIn('type="hidden" id="nas_data_dir"', html)

    def test_empty_probe_still_submits_default(self):
        empty = {"volumes": [], "defaultMount": "", "defaultDir": "/vol1/docker/tgb",
                 "nearFullPct": 0.85, "probedAt": 0}
        html = self._render(probe=empty)
        self.assertIn("没有检测到已挂载的数据盘", html)
        self.assertIn('name="nas_data_dir" value="/vol1/docker/tgb"', html)

    def test_hover_gated_to_fine_pointer(self):
        """悬停样式只在真鼠标设备生效，触屏不粘住；触屏只留 :active 反馈。"""
        css_path = os.path.join(os.path.dirname(__file__), "..", "static", "css", "main.css")
        css = open(css_path, encoding="utf-8").read()
        self.assertIn("@media (hover: hover) and (pointer: fine)", css)
        self.assertIn(".dir-item:active:not([disabled])", css)
        # 顶层不得再有未包裹的 .dir-item:hover 规则
        self.assertNotIn("\n.dir-item:hover", css)

    def test_tap_highlight_suppressed(self):
        """gtask_e4df239340：点卡片/目录项不出现浏览器原生点击高亮「残影」。"""
        css_path = os.path.join(os.path.dirname(__file__), "..", "static", "css", "main.css")
        css = open(css_path, encoding="utf-8").read()
        self.assertIn("-webkit-tap-highlight-color: transparent", css)
        self.assertIn("touch-action: manipulation", css)

    def test_multi_disk_cards_and_empty_fallback(self):
        """多盘：.disk-cards 加 multi（一行换行 + 选中✓）；无盘：提示语 + 手动填写自动展开。"""
        two = {
            "volumes": [
                {"mount": "/vol1", "hostPath": "/vol1", "writable": True, "recommended": True,
                 "usedPct": 0.5, "free": 1000, "total": 2000, "freeText": "1.0 TB", "totalText": "2.0 TB",
                 "usedPctText": "50%", "nearFull": False, "suggestedDir": "/vol1/docker/tgb"},
                {"mount": "/vol2", "hostPath": "/vol2", "writable": True, "recommended": False,
                 "usedPct": 0.2, "free": 3000, "total": 4000, "freeText": "3.0 TB", "totalText": "4.0 TB",
                 "usedPctText": "20%", "nearFull": False, "suggestedDir": "/vol2/docker/tgb"},
            ],
            "defaultMount": "/vol1", "defaultDir": "/vol1/docker/tgb", "defaultPick": "/vol1",
            "nearFullPct": 0.85, "probedAt": 0,
        }
        html = self._render(probe=two)
        self.assertIn('class="disk-cards multi"', html)
        self.assertEqual(html.count('data-mount="/vol2"'), 1)
        self.assertGreaterEqual(html.count('data-mount="/vol1"'), 2)
        self.assertIn('data-mount="/vol2"', html)
        empty = {"volumes": [], "defaultMount": "", "defaultDir": "/vol1/docker/tgb",
                 "nearFullPct": 0.85, "probedAt": 0}
        html_empty = self._render(probe=empty)
        self.assertIn("没有检测到已挂载的数据盘，请检查 compose 的 volumes", html_empty)
        self.assertIn('id="nasDirAdvanced" open>', html_empty)
        # 单盘时不加 multi，保持宽卡片
        single = self._render()
        self.assertIn('class="disk-cards"', single)
        self.assertNotIn('class="disk-cards multi"', single)
        css_path = os.path.join(os.path.dirname(__file__), "..", "static", "css", "main.css")
        css = open(css_path, encoding="utf-8").read()
        self.assertIn(".disk-cards.multi .disk-card", css)
        self.assertIn(".disk-card-check", css)
        self.assertIn('<span class="disk-card-check" aria-hidden="true">✓</span>', html)

    def test_otp_shown_only_once(self):
        """一次性码只在上面那块显示一次；表单值走隐藏域，不再出现第二个输入框（designer 23:49）。"""
        html = self._render()
        self.assertIn('type="hidden" id="otp" name="otp"', html)
        self.assertNotIn('class="input num" id="otp"', html)

    def test_no_flash_on_dir_switch(self):
        """切目录不先清空列表（保留旧列表到数据回来再原地替换），auth 页卡片不做毛玻璃。"""
        html = self._render()
        self.assertNotIn("正在读取文件夹…</div>';", html)
        self.assertIn("/init/dirs?mount=", html)
        css_path = os.path.join(os.path.dirname(__file__), "..", "static", "css", "main.css")
        css = open(css_path, encoding="utf-8").read()
        self.assertIn('body[data-page="auth"] .card', css)
        self.assertIn("backdrop-filter: none", css)

    def test_browser_css_present(self):
        css_path = os.path.join(os.path.dirname(__file__), "..", "static", "css", "main.css")
        css = open(css_path, encoding="utf-8").read()
        for sel in (".disk-cards", ".disk-card", ".disk-card.selected", ".disk-empty",
                    ".dir-browser", ".dir-nav", ".dir-crumb", ".dir-item", ".dir-item.no-write",
                    ".dir-item-tag", ".dir-actions", ".dir-new-err", ".dir-warn", ".vol-advanced"):
            self.assertIn(sel, css)
        self.assertNotIn(".vol-manual-toggle", css)

    def test_login_variant_has_no_dir_picker(self):
        html = self._render(variant="login")
        self.assertNotIn('id="dirBrowser"', html)
        self.assertNotIn('id="diskCards"', html)
        self.assertNotIn('name="nas_data_dir"', html)


if __name__ == "__main__":
    unittest.main()
