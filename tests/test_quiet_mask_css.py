# -*- coding: utf-8 -*-
"""安静模式（pm-001 定稿）CSS 作用范围测试。

遮蔽态只对「浏览下载 / 云端归档 / 本地缓存」三页卡片的封面与片名做磨砂玻璃处理：
封面 img 高斯模糊（blur≥24px）+ scale + 容器 overflow:hidden；标题 color:transparent + 柔光
text-shadow；其余页面/元素不受影响；不再整页模糊、不再 visibility:hidden。
"""
import os
import re
import unittest

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_CSS = os.path.join(_ROOT, "static", "css", "main.css")
_MARKER = "/* ===== 安静模式（pm-001 · 顶栏眼睛开关） ====="


class QuietMaskCssTest(unittest.TestCase):
    def setUp(self):
        with open(_CSS, encoding="utf-8") as f:
            full = f.read()
        idx = full.rindex(_MARKER)
        self.css = re.sub(r"/\*.*?\*/", "", full[idx:], flags=re.S)

    def test_cover_blur_scoped_to_three_pages(self):
        for sel in ('html.mask-on body[data-page="browse"] .browse-card .t-img img',
                    'html.mask-on body[data-page="library-cloud"] .cloud-card .t-img img',
                    'html.mask-on body[data-page="library-local"] .local-grid > .thumb .t-img img',
                    'html.mask-on body[data-page="library-local"] .local-row .t-img.local-mini img'):
            self.assertIn(sel, self.css)
        self.assertIn('filter: blur(var(--qm-cover-blur)) saturate(var(--qm-cover-sat)) brightness(var(--qm-cover-bright)) contrast(var(--qm-cover-contrast))', self.css)
        self.assertIn('transform: scale(var(--qm-cover-scale))', self.css)
        m = re.search(r'--qm-cover-blur:\s*(\d+)px', self.css)
        self.assertTrue(m and int(m.group(1)) >= 24, m and m.group(1))
        self.assertIn('overflow: hidden', self.css)
        self.assertIn('contain: paint', self.css)
        # PM/Designer 终稿数值：28px / .45 / .52 / 1.05 / 1.14
        for var, val in (('--qm-cover-sat', '.45'), ('--qm-cover-bright', '.52'),
                         ('--qm-cover-contrast', '1.05'), ('--qm-cover-scale', '1.14')):
            self.assertRegex(self.css, r'%s:\s*%s' % (re.escape(var), re.escape(val)))
        # 不再用 visibility:hidden 藏原图；不再有占位眼睛图标
        self.assertNotIn('visibility: hidden', self.css)
        self.assertNotIn('::after', self.css)

    def test_video_hidden_under_mask(self):
        for sel in ('html.mask-on body[data-page="browse"] .browse-card .t-img video',
                    'html.mask-on body[data-page="library-cloud"] .cloud-card .t-img video',
                    'html.mask-on body[data-page="library-local"] .local-grid > .thumb .t-img video',
                    'html.mask-on body[data-page="library-local"] .local-row .t-img.local-mini video'):
            self.assertIn(sel, self.css)
        self.assertRegex(self.css, r'display:\s*none')

    def test_title_frosted_not_solid_block(self):
        for sel in ('body[data-page="browse"] .browse-card .t-name',
                    'body[data-page="library-cloud"] .cloud-card .t-name',
                    'body[data-page="library-local"] .local-grid > .thumb .t-name',
                    'body[data-page="library-local"] .local-row .local-file-name'):
            self.assertIn(sel, self.css)
        self.assertIn('color: transparent', self.css)
        self.assertIn('text-shadow: 0 0 var(--qm-title-blur) var(--qm-title-glow)', self.css)
        self.assertIn('user-select: none', self.css)
        self.assertRegex(self.css, r'--qm-title-blur:\s*12px')
        self.assertIn('--qm-title-glow: rgba(148, 163, 184, .62)', self.css)
        self.assertIn(':root[data-theme="light"]', self.css)
        self.assertIn('--qm-title-glow: rgba(51, 65, 85, .55)', self.css)
        # 标题不再用实心色块
        self.assertNotIn('background: var(--surface-3)', self.css)

    def test_removed_popover_name_frosted(self):
        """pm-005 复验：遮蔽态下「已移除 N 条」popover 的片名同样虚掉（不能是清晰文字）。"""
        # 与 .t-name 同一组虚字规则（同一份 color/text-shadow/user-select）
        self.assertIn('body[data-page="browse"] .bf-removed-name', self.css)
        m = re.search(r'([^{}]*\.bf-removed-name[^{}]*)\{([^}]*)\}', self.css)
        self.assertTrue(m, ".bf-removed-name 必须有一条 mask-on 规则")
        sel, body = m.group(1), m.group(2)
        self.assertIn('mask-on', sel)
        self.assertRegex(body, r'color:\s*transparent')
        self.assertIn('text-shadow: 0 0 var(--qm-title-blur) var(--qm-title-glow)', body)
        self.assertRegex(body, r'user-select:\s*none')

    def test_removed_popover_title_scrubbed_by_js(self):
        """pm-005 复验：popover 片名的 title 也要脱敏（悬停不能弹完整片名）。"""
        js = open(os.path.join(_ROOT, "static", "js", "app.js"), encoding="utf-8").read()
        m = re.search(r'var MASK_CARD_SEL\s*=\s*(.+?);', js)
        self.assertTrue(m, "app.js 里应有 MASK_CARD_SEL")
        self.assertIn('.bf-removed-name', m.group(1))
        # popover 是打开时现铺 DOM 的，模板里重铺完要补扫一次
        tpl = open(os.path.join(_ROOT, "templates", "browse.html"), encoding="utf-8").read()
        self.assertIn("__maskScrub", tpl)

    def test_no_page_wide_blur_left(self):
        for sel in (".mask-on #content", ".mask-on .toast-stack",
                    ".mask-on .modal", ".mask-on .dropdown"):
            self.assertNotIn(sel, self.css)


if __name__ == "__main__":
    unittest.main()
