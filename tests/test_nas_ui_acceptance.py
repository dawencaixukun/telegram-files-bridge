# -*- coding: utf-8 -*-
"""NAS 界面验收五条（docs/spec-nas-ui-acceptance-2026-12-31.md）的模板/接口守卫测试。"""
import asyncio
import json
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import core  # noqa: F401
from core import state

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_ENV = sys.modules["core.templates"].templates.env


def _read(rel):
    with open(os.path.join(_ROOT, rel), encoding="utf-8") as fh:
        return fh.read()


_CTX = dict(request=None, active_nav="", active_page="", alerts=[], alert_count=0,
            tg_state="ok", tg_label="ok", tg_sub="", session_state="ok", session_label="x",
            running_count=0, local_unarchived=0, isolated_count=0, now_fmt="now")


class _ModeCase(unittest.TestCase):
    def setUp(self):
        self._orig_mode = state._UI_CONFIG.get("deployment_mode")

    def tearDown(self):
        state._UI_CONFIG["deployment_mode"] = self._orig_mode

    def _render(self, name, mode):
        state._UI_CONFIG["deployment_mode"] = mode
        return _ENV.get_template(name).render(**_CTX)


class DiskPickUnifiedTest(unittest.TestCase):
    """③ 提交页与本地页选盘统一用 .select 标准件，文案一致、无长路径。"""

    def test_submit_uses_select_component(self):
        t = _read("templates/submit.html")
        self.assertIn('class="select disk-pick-select" id="submitDiskPick"', t)
        self.assertIn('class="disk-pick"', t)
        self.assertIn("新文件下载目标：", t)
        self.assertIn("自动（剩余最多的盘）", t)
        self.assertNotIn('class="input sm"', t)
        self.assertIn("data-name=", t)

    def test_library_local_uses_select_and_drops_path(self):
        t = _read("templates/library_local.html")
        self.assertIn('class="select disk-pick-select" id="diskChoiceSelect"', t)
        self.assertIn("自动（剩余最多的盘）", t)
        self.assertNotIn("自动（剩余最多）", t)
        self.assertNotIn("（{{ d.path }}）", t)  # option 不再塞完整路径
        self.assertNotIn(".dc-choice", t)      # 内联样式已移除
        self.assertIn("data-name=", t)

    def test_css_component_exists(self):
        css = _read("static/css/main.css")
        self.assertIn(".disk-pick-select", css)
        self.assertIn(".disk-pick {", css)


class CloudConfigEntryTest(_ModeCase):
    """④ 设置页 OpenList 卡加「启用网盘备份」开关；网盘页未配置给入口；归档卡不重复开关。"""

    def test_settings_openlist_card_has_switch(self):
        t = _read("templates/settings.html")
        self.assertIn('id="openlist-settings"', t)
        self.assertIn("启用网盘备份", t)
        self.assertIn("toggleUploadToCloud($event)", t)
        # 归档卡原来的 checkbox 开关删掉，换成静态提示
        self.assertNotIn('x-model="cfg.uploadToCloud"', t)
        self.assertIn("网盘备份开关在上方", t)

    def test_nas_titles_and_vps_titles(self):
        nas = self._render("settings.html", "nas")
        vps = self._render("settings.html", "vps")
        self.assertIn("网盘备份（OpenList）", nas)
        self.assertIn("可选：把本地文件再备份一份到网盘", nas)
        self.assertIn("OpenList 云端存储", vps)

    def test_library_cloud_nas_empty_state_has_entry(self):
        t = _read("templates/library_cloud.html")
        self.assertIn("网盘备份还没配置", t)
        self.assertIn('href="/settings#openlist-settings"', t)
        self.assertIn("去设置配置网盘", t)

    def test_js_single_source_toggle(self):
        js = _read("static/js/app.js")
        self.assertIn("toggleUploadToCloud", js)
        self.assertIn("loadUploadFlag", js)
        self.assertIn("delete body.uploadToCloud", js)  # 归档卡保存不覆盖开关
        self.assertIn("tgb:upload-to-cloud", js)


class RenameCustomSpecAndNasHideCloudTest(_ModeCase):
    """⑤ 重命名页：自定义命名规则区块（两形态都有）+ NAS 藏全部云端入口。"""

    def test_rename_spec_block_present_both_modes(self):
        # §12 去重（2026-12-31 20:01 owner）：命名规格编辑只在设置页；rename 页两形态都无该块，
        # 设置页两形态都有（无 _nas 分叉）
        for m in ("nas", "vps"):
            h = self._render("rename.html", m)
            self.assertNotIn('id="rn-tpl-list"', h, m)
            self.assertNotIn('id="rn-spec-switch"', h, m)
            self.assertNotIn("命名规格模板", h, m)
            s = self._render("settings.html", m)
            self.assertIn('id="ns-tpl-add"', s, m)
            self.assertIn('id="ns-spec-switch"', s, m)
            self.assertIn('id="ns-test-input"', s, m)
            self.assertIn("保存配置", s, m)

    def test_nas_hides_all_cloud_source_entries(self):
        nas = self._render("rename.html", "nas")
        self.assertIn("var RN_FORCE_LOCAL = true", nas)
        # ③ 后 NAS 连那行静态「扫描来源」也不再渲染（和目录 hint 重复）；vps 的 radio 来源行仍在
        self.assertNotIn("扫描来源：本地下载目录", nas)
        self.assertNotIn('class="rn-source-row"', nas)
        self.assertNotIn('value="cloud"', nas)
        self.assertNotIn('id="rn-root"', nas)
        self.assertNotIn("云端扫描目录", nas)
        self.assertNotIn("云端来源用", nas)

    def test_vps_keeps_cloud_entries(self):
        vps = self._render("rename.html", "vps")
        self.assertIn("var RN_FORCE_LOCAL = false", vps)
        self.assertIn('value="cloud"', vps)
        self.assertIn('id="rn-root"', vps)
        self.assertIn("云端扫描目录", vps)

    def test_js_forced_local_guards(self):
        t = _read("templates/rename.html")
        self.assertIn("if (RN_FORCE_LOCAL) return 'local';", t)
        self.assertIn("if (RN_FORCE_LOCAL) {", t)  # rnModeTag / rnPick 等分支
        self.assertIn("RN_FORCE_LOCAL ? '' : '<span class=\"chip '", t)  # 结果表来源 chip 跳过

    def test_router_forces_local_source_in_nas(self):
        from routers import rename as rr
        with mock.patch.object(rr, "_nas_mode", return_value=True):
            self.assertEqual(rr._effective_source("cloud"), "local")
            self.assertEqual(rr._effective_source("local"), "local")
        with mock.patch.object(rr, "_nas_mode", return_value=False):
            self.assertEqual(rr._effective_source("cloud"), "cloud")


class NoBadgeNoSessionAdminTest(unittest.TestCase):
    """① 侧栏 NAS 无未配置徽标；② NAS 不渲染 .session-admin。"""

    def test_base_has_no_cloud_unconfigured_branch(self):
        b = _read("templates/base.html")
        self.assertNotIn("cloud_unconfigured", b)
        self.assertIn("{% if deployment_mode() != 'nas' %}", b)
        self.assertIn('class="session-admin"', b)

    def test_nav_nas_cloud_no_badge(self):
        _T = sys.modules["core.templates"]
        nas = _T._nav_groups_for("nas")
        cloud = [i for g in nas for i in g["items"] if i["key"] == "cloud"][0]
        self.assertEqual(cloud["badge_key"], "")


if __name__ == "__main__":
    unittest.main()
