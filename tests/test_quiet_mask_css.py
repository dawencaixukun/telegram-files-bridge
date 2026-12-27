# -*- coding: utf-8 -*-
"""安静模式（pm-001 收敛版）CSS 作用范围测试。

遮蔽态只对「浏览下载 / 云端归档 / 本地缓存」三页卡片的封面与片名做中性占位块：
原图 visibility:hidden（不模糊）、.t-img::after 斜杠眼睛占位、标题 color:transparent 色块；
其余页面/元素不受影响。
"""
import os
import re
import unittest

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_CSS = os.path.join(_ROOT, "static", "css", "main.css")
_MARKER = "/* ===== 安静模式（pm-001 · 顶栏眼睛开关） ====="
_CARDS = {
    'browse': '.browse-card',
    'library-cloud': '.cloud-card',
    'library-local.grid': '.local-grid > .thumb',
    'library-local.list': '.local-row .t-img.local-mini',
}


class QuietMaskCssTest(unittest.TestCase):
    def setUp(self):
        with open(_CSS, encoding="utf-8") as f:
            full = f.read()
        idx = full.rindex(_MARKER)
        self.css = re.sub(r"/\*.*?\*/", "", full[idx:], flags=re.S)

    def test_cover_images_hidden_not_blurred(self):
        for sel in ('html.mask-on body[data-page="browse"] .browse-card .t-img img',
                    'html.mask-on body[data-page="library-cloud"] .cloud-card .t-img img',
                    'html.mask-on body[data-page="library-local"] .local-grid > .thumb .t-img img',
                    'html.mask-on body[data-page="library-local"] .local-row .t-img.local-mini img'):
            self.assertIn(sel, self.css)
        self.assertIn('visibility: hidden', self.css)
        # 不再用模糊遮罩
        self.assertNotIn('blur(', self.css)

    def test_placeholder_eye_icon(self):
        self.assertIn('::after', self.css)
        self.assertIn('-webkit-mask: url("data:image/svg+xml,', self.css)
        self.assertIn('opacity: .55', self.css)

    def test_title_redaction_block(self):
        for sel in ('body[data-page="browse"] .browse-card .t-name',
                    'body[data-page="library-cloud"] .cloud-card .t-name',
                    'body[data-page="library-local"] .local-grid > .thumb .t-name',
                    'body[data-page="library-local"] .local-row .local-name-cell'):
            self.assertIn(sel, self.css)
        self.assertIn('color: transparent', self.css)
        self.assertIn('background: var(--surface-3)', self.css)

    def test_no_page_wide_blur_left(self):
        for sel in (".mask-on #content", ".mask-on .toast-stack",
                    ".mask-on .modal", ".mask-on .dropdown"):
            self.assertNotIn(sel, self.css)


if __name__ == "__main__":
    unittest.main()
