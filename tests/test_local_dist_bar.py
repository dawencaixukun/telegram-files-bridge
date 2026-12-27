# -*- coding: utf-8 -*-
"""pm-003：本地存储进度条按整盘计算（三段上色 + 百分比）。

规格（PM/Designer 定稿）：
- 整条 = 整盘总容量 100%：待归档视频（蓝）→ 应用其他（灰）→ 系统与其它
  （整盘已用 − 应用目录，中性深色）；剩下的是空闲，不铺色。
- 数字旁写「已用 39%」，图例每项带占比（「其他 115 MB · 0.6%」）。
- 某段占比太小保留 2px 最小宽度；悬停 tooltip 显示「115 MB（0.6%）」。
- 待归档为 0 就不画那一段；磁盘接口取不到时保持降级文案，不显示假数据。
- 三段配色：待归档 #0EA5E9→#38BDF8 去光晕、应用其他 #64748B、
  系统与其它 深色 #475569 / 浅色 #94A3B8（不用 #334155）。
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
        """三段样式齐备：blue / gray / sys，第三段用中性深色。"""
        for cls in (".local-dist-seg.blue", ".local-dist-seg.gray",
                    ".local-dist-seg.sys"):
            self.assertIn(cls, self.tpl)
        # Designer 定稿色：深色 #475569，浅色 #94A3B8（不用 #334155）
        self.assertRegex(self.tpl, r"\.local-dist-seg\.sys\s*\{\s*background:\s*#475569")
        self.assertRegex(
            self.tpl,
            r'\[data-theme="light"\]\s+\.local-dist-seg\.sys\s*\{\s*background:\s*#94A3B8')
        # 不用 #334155（它与轨道底对比只有 1.6:1，7.5 GB 那段看着像没占用）；
        # 只查 CSS 声明，注释里说明为什么不用它不算。
        for line in self.tpl.splitlines():
            stripped = line.strip()
            if stripped.startswith("*") or stripped.startswith("/*"):
                continue
            self.assertNotIn("#334155", stripped)
        # 待归档段去掉光晕（去光晕是定稿要求）
        self.assertRegex(
            self.tpl,
            r"\.local-dist-seg\.blue\s*\{\s*background:\s*linear-gradient\(90deg,\s*#0EA5E9,\s*#38BDF8\);\s*\}"
        )
        self.assertRegex(self.tpl, r"\.local-dist-seg\s*\{[^}]*min-width:\s*2px")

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
