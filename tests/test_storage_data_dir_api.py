# -*- coding: utf-8 -*-
"""设置 → 存储 → 更改数据目录（spec §10.4.7 / gtask_a0c92c12d2）：登录后可用的接口与设置页入口。"""
import asyncio
import json
import os
import tempfile
import unittest
from unittest import mock

from starlette.requests import Request

from core import state
from routers import system as sys_router
from services import volumes


def _post(body: dict) -> Request:
    scope = {"type": "http", "method": "POST", "path": "/api/storage/data-dir",
             "headers": [(b"content-type", b"application/json")], "query_string": b""}

    async def receive():
        return {"type": "http.request", "body": json.dumps(body).encode(), "more_body": False}

    return Request(scope, receive)


class StorageDataDirApiTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="tgb-sdd-")
        self.orig_file = state._UI_CONFIG_FILE
        self.orig_cfg = dict(state._UI_CONFIG)
        state._UI_CONFIG_FILE = os.path.join(self.tmp, ".ui_config.json")
        state._UI_CONFIG.update({"deployment_mode": "nas", "nas_data_dir": "",
                                 "data_dirs": [], "onboarding_done": False})

    def tearDown(self):
        state._UI_CONFIG_FILE = self.orig_file
        state._UI_CONFIG.clear()
        state._UI_CONFIG.update(self.orig_cfg)

    def test_save_selected_dir_persists_data_dirs(self):
        with mock.patch.object(volumes, "check_data_dir", return_value=("/vol1/tgbdata", "")), \
             mock.patch.object(volumes, "volume_of_display", return_value={"mount": "/vol1"}):
            resp = asyncio.run(sys_router.api_storage_data_dir(_post({"path": "/vol1/tgbdata"})))
        self.assertEqual(resp.status_code, 200)
        data = json.loads(resp.body)
        self.assertTrue(data["ok"])
        with open(state._UI_CONFIG_FILE, encoding="utf-8") as f:
            saved = json.load(f)
        self.assertEqual(saved.get("data_dirs"), [{"volume": "/vol1", "path": "/vol1/tgbdata"}])

    def test_unwritable_rejected_and_not_saved(self):
        with mock.patch.object(volumes, "check_data_dir",
                               return_value=("", "所选文件夹不可写（没有写入权限），换一个文件夹或新建一个")):
            resp = asyncio.run(sys_router.api_storage_data_dir(_post({"path": "/vol1/ro"})))
        self.assertEqual(resp.status_code, 400)
        self.assertFalse(json.loads(resp.body)["ok"])
        self.assertEqual(state.ui_data_dirs(), [])

    def test_empty_path_clears_ui_selection(self):
        state.set_data_dirs([{"volume": "/vol1", "path": "/vol1/tgbdata"}])
        resp = asyncio.run(sys_router.api_storage_data_dir(_post({"path": ""})))
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(state.ui_data_dirs(), [])

    def test_volumes_reports_current_root(self):
        state.set_data_dirs([{"volume": "/vol1", "path": "/vol1/tgbdata"}])
        probe = {"volumes": [{"mount": "/vol1", "hostPath": ""}], "defaultMount": "/vol1",
                 "defaultDir": "/vol1/docker/tgb", "defaultPick": "/vol1/docker/tgb"}
        with mock.patch.object(volumes, "display_probe", return_value=probe):
            resp = asyncio.run(sys_router.api_storage_volumes())
        data = json.loads(resp.body)
        self.assertTrue(data["ok"])
        self.assertEqual(data["current"], "/vol1/tgbdata")
        self.assertEqual(data["defaultPick"], "/vol1/tgbdata")

    def test_settings_page_has_data_dir_entry(self):
        html = open(os.path.join(os.path.dirname(__file__), "..", "templates", "settings.html"),
                    encoding="utf-8").read()
        self.assertIn('id="dataDirCard"', html)
        self.assertIn('id="dataDirChangeBtn"', html)
        self.assertIn("/api/storage/volumes", html)
        self.assertIn("/api/storage/dirs", html)
        self.assertIn("/api/storage/data-dir", html)
        self.assertIn("X-CSRF-Token", html)
        # designer 规格文案
        self.assertIn("保存并用于新下载", html)
        self.assertIn("新下载将落在这里：", html)
        self.assertIn("旧目录里的文件不会搬动", html)
        self.assertIn("只列出已挂载进容器的盘；新加硬盘需在 compose 的 volumes 里加一行再重建容器", html)


if __name__ == "__main__":
    unittest.main()
