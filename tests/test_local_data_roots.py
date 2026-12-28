# -*- coding: utf-8 -*-
"""spec §10.5 界面选盘生效：local_data_roots 优先级 + 宿主/容器路径映射 + 写入探针。"""
import asyncio
import json
import os
import tempfile
import unittest
from unittest import mock
from urllib.parse import urlencode

from services import volumes


def _vol(mount, host, writable=True):
    return {"mount": mount, "hostPath": host, "writable": writable}


class LocalDataRootsPriorityTest(unittest.TestCase):
    """① 界面选择 → ② TG_DATA_DIRS → ③ 单盘 TG_DATA_DIR。"""

    def setUp(self):
        from core import state
        self.state = state
        self.orig_cfg = dict(state._UI_CONFIG)
        self.orig_dir = os.environ.get("TG_DATA_DIR")
        self.orig_dirs = os.environ.get("TG_DATA_DIRS")

    def tearDown(self):
        self.state._UI_CONFIG.clear()
        self.state._UI_CONFIG.update(self.orig_cfg)
        for k, v in (("TG_DATA_DIR", self.orig_dir), ("TG_DATA_DIRS", self.orig_dirs)):
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v

    def test_ui_selection_wins_over_env(self):
        from services import multidisk
        self.state._UI_CONFIG["data_dirs"] = [{"volume": "/vol1", "path": "/vol1/tgbdata"}]
        os.environ["TG_DATA_DIRS"] = "/vol2/data"
        with mock.patch.object(volumes, "display_probe", return_value={"volumes": []}):
            self.assertEqual(multidisk.local_data_roots(), [os.path.normpath("/vol1/tgbdata")])
            self.assertTrue(multidisk.disk_configured())

    def test_env_used_when_no_ui_selection(self):
        from services import multidisk
        self.state._UI_CONFIG["data_dirs"] = []
        os.environ["TG_DATA_DIRS"] = "/vol2/data, /vol3/data"
        self.assertEqual(multidisk.local_data_roots(),
                         [os.path.normpath("/vol2/data"), os.path.normpath("/vol3/data")])
        self.assertTrue(multidisk.disk_configured())

    def test_single_disk_fallback_unchanged(self):
        from services import multidisk
        self.state._UI_CONFIG["data_dirs"] = []
        os.environ.pop("TG_DATA_DIRS", None)
        os.environ["TG_DATA_DIR"] = "/data"
        self.assertEqual(multidisk.local_data_roots(), [os.path.normpath("/data")])
        self.assertFalse(multidisk.disk_configured())

    def test_ui_path_mapped_to_container_path(self):
        """挂到别处（宿主 /vol1 → 容器 /disks/vol1）时，落盘用容器路径。"""
        from services import multidisk
        self.state._UI_CONFIG["data_dirs"] = [{"volume": "/disks/vol1", "path": "/vol1/tgbdata"}]
        probe = {"volumes": [_vol("/disks/vol1", "/vol1")]}
        with mock.patch.object(volumes, "display_probe", return_value=probe):
            self.assertEqual(multidisk._ui_roots(), [os.path.normpath("/disks/vol1/tgbdata")])


class CheckDataDirTest(unittest.TestCase):
    """check_data_dir：可写放行、只读盘拒绝、不存在则建、越界拒绝、外部路径放行。"""

    def test_writable_dir_ok(self):
        d = tempfile.mkdtemp(prefix="tgb-chk-")
        probe = {"volumes": [_vol(d, d)]}
        with mock.patch.object(volumes, "display_probe", return_value=probe):
            cn, err = volumes.check_data_dir(d, probe)
        self.assertEqual(err, "")
        self.assertIn("tgb-chk", cn)
        self.assertFalse(os.path.exists(os.path.join(d, ".tgb_write_test")))

    def test_missing_subdir_is_created(self):
        d = tempfile.mkdtemp(prefix="tgb-chk-")
        probe = {"volumes": [_vol(d, d)]}
        target = d.replace("\\", "/") + "/newdir"
        with mock.patch.object(volumes, "display_probe", return_value=probe):
            cn, err = volumes.check_data_dir(target, probe)
        self.assertEqual(err, "")
        self.assertTrue(os.path.isdir(os.path.join(d, "newdir")))

    def test_readonly_volume_rejected(self):
        probe = {"volumes": [_vol("/vol1", "/vol1", writable=False)]}
        cn, err = volumes.check_data_dir("/vol1/tgbdata", probe)
        self.assertEqual(cn, "")
        self.assertIn("只读", err)

    def test_outside_volume_passed_through(self):
        probe = {"volumes": [_vol("/vol1", "/vol1")]}
        cn, err = volumes.check_data_dir("/legacy/path", probe)
        self.assertEqual(err, "")
        self.assertEqual(cn, "/legacy/path")

    def test_empty_rejected(self):
        cn, err = volumes.check_data_dir("", {"volumes": []})
        self.assertEqual(cn, "")
        self.assertTrue(err)


class ProbeMergePrefersDiskRootTest(unittest.TestCase):
    """compose 同时挂 /vol1:/vol1 与 /vol1/docker/tgb:/data 时，认整盘 /vol1 而不是 /data。"""

    def test_rank_prefers_nas_root(self):
        self.assertLess(volumes._mount_rank("/vol1"), volumes._mount_rank("/data"))
        self.assertLess(volumes._mount_rank("/volume1"), volumes._mount_rank("/volume1/docker/tgb"))
        self.assertLess(volumes._mount_rank("/a"), volumes._mount_rank("/a/b"))

    def test_same_dev_merge_keeps_disk_root(self):
        tmp = tempfile.mkdtemp(prefix="tgb-probe-")
        sub = os.path.join(tmp, "data")
        os.makedirs(sub, exist_ok=True)
        entries = [
            {"mount": sub, "fsType": "ext4", "opts": "rw"},
            {"mount": tmp, "fsType": "ext4", "opts": "rw"},
        ]
        got = volumes.probe_volumes(entries)
        mounts = [v["mount"] for v in got["volumes"]]
        self.assertEqual(mounts, [tmp])


class InitPersistsDataDirsTest(unittest.TestCase):
    """/init 提交：不可写当场拒绝（不建管理员）；可写则把界面选盘落 .ui_config.json data_dirs。"""

    def _post(self, auth_router, tmp, nas_dir):
        from starlette.requests import Request
        body = urlencode({
            "otp": "AAAA-BBBB-CCCC", "deployment_mode": "nas", "nas_data_dir": nas_dir,
            "username": "admin", "password": "secret6", "password2": "secret6",
        }).encode()
        scope = {"type": "http", "method": "POST", "path": "/init",
                 "headers": [(b"content-type", b"application/x-www-form-urlencoded")],
                 "query_string": b"", "client": ("127.0.0.1", 51234)}

        async def receive():
            return {"type": "http.request", "body": body, "more_body": False}

        async def _ok():
            return True

        called = {"boot": 0}

        async def _boot(*a, **k):
            called["boot"] += 1

        with mock.patch.object(auth_router, "_init_gate_open", _ok),              mock.patch.object(auth_router, "_login_blocked", lambda ip: False),              mock.patch.object(auth_router, "_save_backend_credentials", lambda *a, **k: None),              mock.patch.object(auth_router, "_mark_initialized", lambda: None),              mock.patch.object(auth_router, "_set_portal_cookie", lambda resp, **k: None),              mock.patch.object(auth_router, "_clear_login_failures", lambda ip: None),              mock.patch.object(auth_router.BACKEND, "auth_bootstrap", _boot):
            resp = asyncio.run(auth_router.init_submit(Request(scope, receive)))
        return resp, called

    def setUp(self):
        from core import state
        self.state = state
        self.tmp = tempfile.mkdtemp(prefix="tgb-init-dirs-")
        self.orig_file = state._UI_CONFIG_FILE
        self.orig_cfg = dict(state._UI_CONFIG)
        state._UI_CONFIG_FILE = os.path.join(self.tmp, ".ui_config.json")
        state._UI_CONFIG.update({"deployment_mode": "vps", "nas_data_dir": "",
                                 "data_dirs": [], "onboarding_done": False})

    def tearDown(self):
        self.state._UI_CONFIG_FILE = self.orig_file
        self.state._UI_CONFIG.clear()
        self.state._UI_CONFIG.update(self.orig_cfg)

    def test_success_saves_data_dirs(self):
        from routers import auth as auth_router
        with mock.patch.object(volumes, "check_data_dir", return_value=("/data", "")),              mock.patch.object(volumes, "prepare_data_dir", return_value="/vol1/tgbdata"),              mock.patch.object(volumes, "volume_of_display", return_value=_vol("/vol1", "/vol1")):
            resp, called = self._post(auth_router, self.tmp, "/vol1/tgbdata")
        self.assertEqual(resp.status_code, 303)
        self.assertEqual(called["boot"], 1)
        with open(self.state._UI_CONFIG_FILE, encoding="utf-8") as f:
            saved = json.load(f)
        self.assertEqual(saved.get("data_dirs"), [{"volume": "/vol1", "path": "/vol1/tgbdata"}])
        self.assertEqual(saved.get("nas_data_dir"), "/vol1/tgbdata")

    def test_unwritable_dir_rejected_before_bootstrap(self):
        from routers import auth as auth_router
        with mock.patch.object(volumes, "check_data_dir",
                               return_value=("", "所选文件夹不可写（没有写入权限），换一个文件夹或新建一个")),              mock.patch.object(volumes, "prepare_data_dir", return_value="/vol1/ro"):
            resp, called = self._post(auth_router, self.tmp, "/vol1/ro")
        self.assertEqual(called["boot"], 0, "不可写时不能先建管理员")
        self.assertIn("不可写", resp.body.decode("utf-8"))
        self.assertEqual(self.state._UI_CONFIG.get("data_dirs"), [])


if __name__ == "__main__":
    unittest.main()
