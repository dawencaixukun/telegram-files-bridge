# -*- coding: utf-8 -*-
"""pm-003：本地存储进度条按整盘计算（三段上色 + 百分比）。

规格（PM/Designer 定稿）：
- 整条 = 整盘总容量 100%：待归档视频（蓝）→ 应用其他（灰）→ 系统与其它
  （整盘已用 − 应用目录，中性深色）；剩下的是空闲，不铺色。
- 数字旁写「已用 39%」，图例每项带占比（「其他 115 MB · 0.6%」）。
- 某段占比太小保留 2px 最小宽度；悬停 tooltip 显示「115 MB（0.6%）」。
- 待归档为 0 就不画那一段；磁盘接口取不到时保持降级文案，不显示假数据。
- 三段配色（2026-12-28 对比度修复）：类别色提亮为三色 —— 待归档（蓝）、
  应用其他（紫）、系统与其它（青），深色/浅色各一套，与卡片底色对比 ≥ 4.5:1；
  图例圆点 10px；百分比用正文色 --text-1；分段最小宽度 4px；
  底条提亮（22%）+ 分段间 3px 缝露出底条当分割线。
"""
import os
import re
import unittest

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_TPL = os.path.join(_ROOT, "templates", "library_local.html")


class LocalDistBarTest(unittest.TestCase):
    def setUp(self):
        with open(_TPL, encoding="utf-8") as fh:
            self.tpl = fh.read()

    def test_three_segments_exist(self):
        """三段样式齐备，类别色已提亮（深色/浅色两套）。"""
        for cls in (".local-dist-seg.blue", ".local-dist-seg.gray",
                    ".local-dist-seg.sys"):
            self.assertIn(cls, self.tpl)
        # 深色主题三色
        self.assertRegex(self.tpl, r"\.local-dist-seg\.blue\s*\{\s*background:\s*linear-gradient\(90deg,\s*#3B82F6,\s*#60A5FA\);\s*\}")
        self.assertRegex(self.tpl, r"\.local-dist-seg\.gray\s*\{\s*background:\s*#A78BFA;\s*\}")
        self.assertRegex(self.tpl, r"\.local-dist-seg\.sys\s*\{\s*background:\s*#22D3EE;\s*\}")
        # 浅色主题三色
        self.assertRegex(self.tpl, r'\[data-theme="light"\]\s+\.local-dist-seg\.blue\s*\{\s*background:\s*linear-gradient\(90deg,\s*#1D4ED8,\s*#2563EB\);\s*\}')
        self.assertRegex(self.tpl, r'\[data-theme="light"\]\s+\.local-dist-seg\.gray\s*\{\s*background:\s*#7C3AED;\s*\}')
        self.assertRegex(self.tpl, r'\[data-theme="light"\]\s+\.local-dist-seg\.sys\s*\{\s*background:\s*#0E7490;\s*\}')
        # 不用 #334155（它与轨道底对比只有 1.6:1）；只查 CSS 声明
        for line in self.tpl.splitlines():
            stripped = line.strip()
            if stripped.startswith("*") or stripped.startswith("/*"):
                continue
            self.assertNotIn("#334155", stripped)
        # 待归档段不再带回旧深蓝/深灰
        self.assertNotIn("#0EA5E9, #38BDF8", self.tpl)
        self.assertIn("min-width: 4px", self.tpl)

    def test_contrast_against_card_background(self):
        """三色与卡片底色（深 #13161C / 浅 #FFFFFF）对比 ≥ 4.5:1（截图复核口径）。"""
        def lum(h):
            h = h.lstrip("#")
            r, g, b = [int(h[i:i + 2], 16) / 255 for i in (0, 2, 4)]
            f = lambda c: c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4
            return 0.2126 * f(r) + 0.7152 * f(g) + 0.0722 * f(b)

        def cr(a, b):
            la, lb = lum(a), lum(b)
            hi, lo = max(la, lb), min(la, lb)
            return (hi + 0.05) / (lo + 0.05)

        dark_colors = ["#3B82F6", "#60A5FA", "#A78BFA", "#22D3EE"]
        light_colors = ["#1D4ED8", "#2563EB", "#7C3AED", "#0E7490"]
        for c in dark_colors:
            self.assertGreaterEqual(cr(c, "#13161C"), 4.5, "dark %s" % c)
        for c in light_colors:
            self.assertGreaterEqual(cr(c, "#FFFFFF"), 4.5, "light %s" % c)
        # 百分比正文色 --text-1 与两种卡片底的对比也 ≥ 4.5
        self.assertGreaterEqual(cr("#F1F5F9", "#13161C"), 4.5)
        self.assertGreaterEqual(cr("#0F172A", "#FFFFFF"), 4.5)

    def test_track_and_separator_visible(self):
        """底条提亮到 22%（旧 6% 几乎看不见）+ 分段间 3px 缝露出底条当分割线。"""
        self.assertRegex(self.tpl, r"\.local-dist-bar \{[^}]*gap:\s*3px")
        self.assertRegex(self.tpl, r"\.local-dist-bar \{[^}]*background:\s*rgba\(255, 255, 255, 0\.22\)")
        self.assertRegex(self.tpl, r'\[data-theme="light"\] \.local-dist-bar \{\s*background:\s*rgba\(15, 23, 42, 0\.22\);\s*\}')
        # 底条与卡片底的对比：深底混色 ≈ #47494E、浅底混色 ≈ #CACCD0，肉眼可分（≥1.5:1）
        def _mix(fg, a, bg):
            return tuple(round(a * f + (1 - a) * b) for f, b in zip(fg, bg))
        def _lum(rgb):
            f = lambda c: (c / 255) / 12.92 if c / 255 <= 0.04045 else (((c / 255) + 0.055) / 1.055) ** 2.4
            r, g, b = [f(v) for v in rgb]
            return 0.2126 * r + 0.7152 * g + 0.0722 * b
        def _cr(a, b):
            la, lb = _lum(a), _lum(b)
            return (max(la, lb) + 0.05) / (min(la, lb) + 0.05)
        dark_card = (0x13, 0x16, 0x1C)
        light_card = (255, 255, 255)
        dark_track = _mix((255, 255, 255), 0.22, dark_card)
        light_track = _mix((15, 23, 42), 0.22, light_card)
        self.assertGreaterEqual(_cr(dark_track, dark_card), 1.5)
        self.assertGreaterEqual(_cr(light_track, light_card), 1.5)

    def test_legend_dot_size_and_pct_body_color(self):
        """图例圆点 10px；百分比用正文色 --text-1（不再是 --text-3 暗灰）。"""
        self.assertRegex(self.tpl, r"\.local-dist-item \.dot \{[^}]*width:\s*10px[^}]*height:\s*10px")
        self.assertRegex(self.tpl, r"\.local-dist-item \.pct \{[^}]*color:\s*var\(--text-1\)")
        self.assertNotRegex(self.tpl, r"\.local-dist-item \.pct \{[^}]*var\(--text-3\)")
        # 三个圆点也换亮色（含浅色主题覆盖）
        for c in ("#60A5FA", "#A78BFA", "#22D3EE"):
            self.assertIn(c, self.tpl)
        for c in ("#2563EB", "#7C3AED", "#0E7490"):
            self.assertIn(c, self.tpl)

    def test_legend_has_three_items_with_pct(self):
        """图例三项（待归档 / 应用其他 / 系统与其它）各带占比位。"""
        for el_id in ("legendPendingVideo", "legendOther", "legendSys",
                      "legendPendingPct", "legendOtherPct", "legendSysPct"):
            self.assertIn('id="%s"' % el_id, self.tpl)
        self.assertIn('class="dot sys"', self.tpl)

    def test_used_percent_next_to_number(self):
        """数字旁写「已用 NN%」。"""
        self.assertIn('id="localStoragePct"', self.tpl)
        self.assertIn("'已用 ' +", self.tpl)

    def test_bar_relative_to_whole_disk(self):
        """进度条分母是整盘总容量，不是本地缓存合计。"""
        self.assertIn("renderLegend(pendingVideo, other, sysBytes, fsTotal)", self.tpl)
        self.assertIn("var total = (base > 0) ? base :", self.tpl)
        # 系统与其它 = 整盘已用 − 应用目录，且不为负
        self.assertIn("sysBytes = Math.max(0, used - (appTotal > 0 ? appTotal : other))",
                      self.tpl)
        # 空闲不铺色（只加 aria，不建段）
        self.assertIn("aria.push('空闲 '", self.tpl)

    def test_zero_pending_draws_no_segment(self):
        """待归档为 0 就不画那一段（循环里 skip）。"""
        self.assertIn("if (!(s.bytes > 0)) return;", self.tpl)

    def test_tooltip_has_bytes_and_percent(self):
        """悬停 tooltip 显示「115 MB（0.6%）」。"""
        self.assertIn("el.title = s.label + ' ' + fmtBytes(s.bytes) + '（'",
                      self.tpl)

    def test_unavailable_keeps_fallback_text(self):
        """磁盘接口取不到时保持降级文案，不显示假数据。"""
        self.assertIn("markUnavailable", self.tpl)
        self.assertIn("磁盘接口暂不可用", self.tpl)
        self.assertIn("if (pctEl) pctEl.textContent = '';", self.tpl)

    def test_bar_not_emptied_by_initial_call(self):
        """首屏先用页面上下文画一版（尚未拿到整盘读数），不出现空白条。"""
        self.assertIn("renderLegend(pendingVideo, otherLocal, 0, 0);", self.tpl)
        self.assertIn("bar.classList.add('is-empty')", self.tpl)


if __name__ == "__main__":
    unittest.main()
