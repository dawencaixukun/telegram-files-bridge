# -*- coding: utf-8 -*-
"""UI 双版切换（gtask_0d47846961）：storage mode 决定 VPS / NAS 两套导航与卡片。

验收口径（spec-storage-mode §3.3 / §3.5）：
- 导航走 {% for g in nav_groups() %} 配置化循环，不复制页面模板；
- VPS：资产组「云端归档」在前、「本地缓存」第二，隔离计数 badge danger；
- NAS：资产组「本地文件」在前、「云端归档」降级为「网盘备份」，不亮红点；
  未配置网盘是正常状态，cloud 项不挂任何徽标（owner 验收五条①）；
  侧栏底部 .session-admin 两行 NAS 不渲染、.session-status 保留（五条②）；
- 图标全部复用现有 #ic-*，NAS 不新增图标；
- 侧栏品牌区环境标识 v0.1.0 · VPS / v0.1.0 · NAS；
- tokens/main/skin 三份 CSS 不出现模式分支（观感统一，改一处两边生效）。
"""
import os
import re
import sys
import unittest

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

import core  # noqa: F401
import core.templates as _ct_mod  # noqa: F401
from core import state

_T = sys.modules["core.templates"]
_ENV = _T.templates.env


def _read(rel):
    with open(os.path.join(_ROOT, rel), encoding="utf-8") as fh:
        return fh.read()


class NavConfigTest(unittest.TestCase):
    """core/templates.py 的 nav 配置：两套清单各自长什么样。"""

    def test_vps_nav(self):
        groups = _T._nav_groups_for("vps")
        self.assertEqual([g["label"] for g in groups], ["操作", "资产", "监控", "系统"])
        asset = groups[1]["items"]
        self.assertEqual([i["href"] for i in asset],
                         ["/library/cloud", "/library/local", "/rename"])
        self.assertEqual([i["label"] for i in asset],
                         ["云端归档", "本地缓存", "批量重命名"])
        self.assertEqual(asset[0]["badge_key"], "isolated_count")
        self.assertEqual(asset[0]["badge_class"], "danger")
        self.assertEqual(asset[1]["badge_key"], "local_unarchived")

    def test_nas_nav(self):
        groups = _T._nav_groups_for("nas")
        asset = groups[1]["items"]
        self.assertEqual([i["href"] for i in asset],
                         ["/library/local", "/library/cloud", "/rename"])
        self.assertEqual([i["label"] for i in asset],
                         ["本地文件", "网盘备份", "批量重命名"])
        # 隔离计数只留 VPS：NAS 不亮红点
        self.assertFalse(any(i["badge_class"] == "danger" for i in asset))
        # NAS cloud 项恒无徽标：未配置是正常状态（验收五条①），入口保留可点
        self.assertEqual(asset[1]["badge_key"], "")
        self.assertEqual(asset[1]["href"], "/library/cloud")
        self.assertEqual(asset[1]["label"], "网盘备份")

    def test_group_item_counts_identical(self):
        """两边组内项数一致，侧栏不跳位。"""
        v = _T._nav_groups_for("vps")
        n = _T._nav_groups_for("nas")
        self.assertEqual([len(g["items"]) for g in v], [len(g["items"]) for g in n])

    def test_icons_exist_and_no_new_nas_icon(self):
        base = _read("templates/base.html")
        symbols = set(re.findall(r'<symbol id="(ic-[a-z0-9-]+)"', base))
        v = _T._nav_groups_for("vps")
        n = _T._nav_groups_for("nas")
        vi = {i["icon"] for g in v for i in g["items"]}
        ni = {i["icon"] for g in n for i in g["items"]}
        self.assertEqual(vi, ni)  # NAS 不新增图标
        for icon in vi | ni:
            self.assertIn(icon, symbols)

    def test_no_duplicated_page_templates(self):
        names = os.listdir(os.path.join(_ROOT, "templates"))
        self.assertFalse([x for x in names if re.search(r"_(nas|vps)\.html$", x)])


class BaseNavRenderTest(unittest.TestCase):
    """整页渲染 base.html：两套导航 + 品牌区环境标识。"""

    def setUp(self):
        self._orig_cfg = dict(state._UI_CONFIG)
        self._orig_openlist = dict(state._OPENLIST)

    def tearDown(self):
        state._UI_CONFIG.clear()
        state._UI_CONFIG.update(self._orig_cfg)
        state._OPENLIST.clear()
        state._OPENLIST.update(self._orig_openlist)

    def _render(self, mode, openlist_ok, active_nav="dashboard", active_page=""):
        state._UI_CONFIG["deployment_mode"] = mode
        state._OPENLIST.clear()
        if openlist_ok:
            state._OPENLIST["username"] = "admin"
            state._OPENLIST["baseUrl"] = "http://127.0.0.1:5244"
        tpl = _ENV.get_template("base.html")
        return tpl.render(
            request=None, active_nav=active_nav, active_page=active_page,
            alerts=[], alert_count=0, session_state="ok", session_label="x",
            tg_state="ok", tg_label="ok", tg_sub="", running_count=0,
            local_unarchived=0, isolated_count=0, now_fmt="now",
        )

    @staticmethod
    def _nav_labels(html):
        navs = re.findall(r'<a class="nav-item[^>]*href="([^"]+)"[^>]*>(.*?)</a>', html, re.S)
        out = []
        for href, inner in navs:
            m = re.search(r"<span>(.*?)</span>", inner)
            out.append((href, m.group(1) if m else ""))
        return out

    def test_brand_env_label(self):
        self.assertIn('<div class="ver">v0.1.0 · VPS</div>', self._render("vps", True))
        self.assertIn('<div class="ver">v0.1.0 · NAS</div>', self._render("nas", False))
        self.assertNotIn("Beta", _read("templates/base.html"))

    def test_rendered_topbar_has_no_mode_switch(self):
        """owner 2026-12-28：顶栏不再出现 VPS|NAS 切换，形态只走 设置→存储。"""
        for mode in ("vps", "nas"):
            html = self._render(mode, mode == "vps")
            self.assertNotIn("mode-switch", html, mode)
            self.assertNotIn("界面形态切换", html, mode)
            self.assertNotIn("切换 VPS / NAS 界面", html, mode)

    def test_vps_nav_order_and_wording(self):
        html = self._render("vps", True)
        labels = self._nav_labels(html)
        hrefs = [h for h, _ in labels]
        self.assertLess(hrefs.index("/library/cloud"), hrefs.index("/library/local"))
        self.assertIn(("/library/cloud", "云端归档"), labels)
        self.assertIn(("/library/local", "本地缓存"), labels)

    def test_nas_nav_order_and_wording(self):
        html = self._render("nas", False)
        labels = self._nav_labels(html)
        hrefs = [h for h, _ in labels]
        self.assertLess(hrefs.index("/library/local"), hrefs.index("/library/cloud"))
        self.assertIn(("/library/local", "本地文件"), labels)
        self.assertIn(("/library/cloud", "网盘备份"), labels)
        # 未配网盘：侧栏无任何「未配置」徽标（验收五条①），无 danger 红点
        self.assertNotIn('<span class="badge">未配置</span>', html)
        self.assertNotIn("cloud_unconfigured", html)
        self.assertNotIn("badge danger", html.split("</nav>")[0])

    def test_sidebar_bottom_session_admin_only_vps(self):
        """验收五条②：NAS 不渲染 .session-admin 整块，.session-status 保留；VPS 两者都在。"""
        nas = self._render("nas", False)
        self.assertNotIn("session-admin", nas)
        self.assertIn("session-status", nas)
        vps = self._render("vps", True)
        self.assertIn("session-admin", vps)
        self.assertIn("session-status", vps)
        # 死分支已删：base 模板不再有 cloud_unconfigured 渲染
        self.assertNotIn("cloud_unconfigured", _read("templates/base.html"))

    def test_nas_nav_configured_cloud_has_no_badge(self):
        html = self._render("nas", True)
        self.assertNotIn("未配置</span>", html.split("</nav>")[0])
        self.assertNotIn("badge danger", html.split("</nav>")[0])

    def test_nav_loop_is_config_driven(self):
        base = _read("templates/base.html")
        self.assertIn("{% for g in nav_groups() %}", base)
        self.assertIn("{% for it in g['items'] %}", base)
        # 原硬编码的 nav-item 不再写死在模板里
        self.assertNotIn('href="/submit" aria-label="提交下载"', base)
        self.assertNotIn('href="/library/local" aria-label="本地缓存"', base)

    def test_active_state_matches_page(self):
        html = self._render("nas", False, active_nav="library", active_page="local")
        m = re.search(r'<a class="nav-item active"[^>]*href="([^"]+)"', html)
        self.assertIsNotNone(m)
        self.assertEqual(m.group(1), "/library/local")

    def test_topbar_switch_removed_and_mode_switch_lives_in_settings(self):
        """owner 2026-12-28：去掉顶栏 VPS|NAS 切换，形态只在 设置→存储 里切。"""
        base = _read("templates/base.html")
        self.assertNotIn("modeSwitch", base)
        self.assertNotIn("mode-switch", base)
        self.assertNotIn("/api/deployment-mode", base)
        settings = _read("templates/settings.html")
        self.assertIn("localStorage.setItem('tg-deployment-mode', mode)", settings)
        self.assertIn("'X-CSRF-Token'", settings)
        self.assertIn("/api/deployment-mode", settings)


class SharedCssTest(unittest.TestCase):
    """观感统一：三份 CSS 共用、没有模式分支；新加的开关样式不带十六进制色值。"""

    def test_no_mode_branch_in_css(self):
        for rel in ("static/css/tokens.css", "static/css/main.css", "static/css/skin.css"):
            css = _read(rel)
            self.assertNotIn("deployment_mode", css, rel)
            self.assertNotIn("deployment-mode", css, rel)
            self.assertNotIn("[data-mode", css, rel)

    def test_mode_cards_css_uses_tokens_only_and_topbar_switch_css_removed(self):
        css = _read("static/css/main.css")
        # owner 2026-12-28：顶栏 VPS|NAS 切换已去掉，样式也一并删除
        self.assertNotIn(".mode-switch", css)
        start = css.index("/* ---------- 初始化引导 / 设置页：部署形态两张卡")
        block = css[start:]
        self.assertNotRegex(block[:4000], r"#[0-9a-fA-F]{3,8}\b")
        # 引用的变量都在 tokens.css 里有定义
        tokens = _read("static/css/tokens.css")
        for var in ("--surface-2", "--border", "--text-2", "--text-1", "--brand-grad",
                    "--brand-ink", "--radius-pill", "--brand", "--brand-wash",
                    "--radius-control", "--glass-bg-strong", "--err", "--warn", "--ok"):
            self.assertIn(var + ":", tokens, var)


class ModeCardsTemplateTest(unittest.TestCase):
    """卡片/页面标题按形态换内容，页面本身不复制。"""

    def test_settings_has_storage_mode_card(self):
        s = _read("templates/settings.html")
        self.assertIn('id="storageModeCard"', s)
        self.assertIn('id="settingsModeCards"', s)
        self.assertIn("/api/deployment-mode", s)
        self.assertIn("settings_deployment_mode", s)

    def test_settings_autoclean_wording_by_mode(self):
        s = _read("templates/settings.html")
        self.assertIn("不会自动删除任何用户文件", s)

    def test_library_pages_mode_conditional(self):
        loc = _read("templates/library_local.html")
        self.assertIn("{{ '本地文件' if deployment_mode() == 'nas' else '本地缓存' }}", loc)
        cloud = _read("templates/library_cloud.html")
        self.assertIn("{{ '网盘备份' if deployment_mode() == 'nas' else '云端归档' }}", cloud)

    def test_dashboard_capacity_bar_only_in_nas(self):
        d = _read("templates/dashboard.html")
        self.assertIn("{% if deployment_mode() == 'nas' and nas_storage() %}", d)
        self.assertIn("nasCapBar", d)


if __name__ == "__main__":
    unittest.main()
