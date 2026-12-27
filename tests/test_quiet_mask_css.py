# -*- coding: utf-8 -*-
"""安静模式（pm-001 收敛版）CSS 作用范围测试：只遮浏览下载/云端归档的封面与标题，不再整页模糊。"""
import os
import re
import unittest

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_CSS = os.path.join(_ROOT, "static", "css", "main.css")


class QuietMaskCssTest(unittest.TestCase):
    def setUp(self):
        with open(_CSS, encoding="utf-8") as f:
            self.css = re.sub(r"/\*.*?\*/", "", f.read(), flags=re.S)

    def test_only_browse_and_cloud_cover_and_title(self):
        for sel in ('html.mask-on body[data-page="browse"] .thumb .t-img img',
                    'html.mask-on body[data-page="library-cloud"] .thumb .t-img img',
                    'html.mask-on body[data-page="browse"] .thumb .t-name',
                    'html.mask-on body[data-page="library-cloud"] .thumb .t-name'):
            self.assertIn(sel, self.css)

    def test_no_page_wide_blur_left(self):
        # 旧版整页模糊（#content / 弹层 / 下拉 / toast）已撤掉
        for sel in (".mask-on #content", ".mask-on .toast-stack",
                    ".mask-on .modal", ".mask-on .dropdown",
                    "> .thumb .t-img", "data-page=\"library-local\"] .thumb"):
            self.assertNotIn(sel, self.css)


if __name__ == "__main__":
    unittest.main()
