# -*- coding: utf-8 -*-
"""pm-005：浏览下载页「从 tgb 移除」+ 撤销。

口径（PM/Planner 定稿）：
1. 只从 tgb 列表移除 —— 不动 TG 原消息、不动 OpenList 云端那份；
2. 稳定键是 `频道:会话:消息 id`（没有 messageId 才退回 uniqueId），
   不是列表行号 —— 排序/搜索后移除也不会误删下一条；
3. 忽略名单落盘（state/.removed_files.json），重启不丢；
4. 失败就整笔不生效：写盘失败时内存也回滚（不留半状态）；
5. 撤销 = 从名单删掉 → 又回到列表、恢复自动归档资格，
   但**不自动重新下载**（本地文件已经删了不会回来）；
6. 前端：菜单项 / 确认框 / toast+撤销 / 「已移除 N 条」pill + popover；
7. 遮蔽态（mask-on）不回归；
8. 日志不带片名、路径、file_id、token、OpenList 链接。
"""
import os
import re
import unittest

from core import removed_files as rf

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _read(*parts):
    with open(os.path.join(_ROOT, *parts), encoding="utf-8") as fh:
        return fh.read()


class RemovedFilesStoreTest(unittest.TestCase):
    """忽略名单本体：稳定键、落盘、撤销、回滚。"""

    def setUp(self):
        self._file = rf._REMOVED_FILE
        self._tmp = os.path.join(_ROOT, "tests", "_rm_tmp.json")
        rf._REMOVED_FILE = self._tmp
        if os.path.exists(self._tmp):
            os.remove(self._tmp)
        rf.reset_cache()

    def tearDown(self):
        rf._REMOVED_FILE = self._file
        if os.path.exists(self._tmp):
            os.remove(self._tmp)
        rf.reset_cache()

    def test_key_is_chat_plus_message_not_row_index(self):
        """稳定键：频道+会话+消息 id（键里不含片名、不受列表顺序影响）。"""
        self.assertEqual(rf.removed_key("123", "-100456", "789", "uidA"),
                         "123:-100456:789")
        # 没有 messageId 才退回 uniqueId
        self.assertEqual(rf.removed_key("123", "-100456", "0", "uidA"), "uid:uidA")
        self.assertEqual(rf.removed_key("", "", "", ""), "")

    def test_add_then_is_removed_and_persisted(self):
        key = rf.add_removed("123", "-100456", "789", "uidA", name="片子.mp4")
        self.assertEqual(key, "123:-100456:789")
        self.assertTrue(rf.is_removed("123", "-100456", "789", "uidA"))
        # 同一 uniqueId 的转发副本也认（退回 uid 键）
        self.assertTrue(rf.is_removed("", "", "", "uidA"))
        # 落盘了：换个 uid 重新读文件也在
        rf.reset_cache()
        self.assertTrue(rf.is_removed("123", "-100456", "789", "uidA"))
        self.assertEqual(rf.removed_count(), 1)

    def test_add_writes_name_for_popover_only(self):
        """name 只留在本机 state/ 里（popover 显示用），不参与键。"""
        rf.add_removed("1", "2", "3", "uidB", name="片名.mp4")
        items = rf.removed_items()
        self.assertEqual(items[0]["name"], "片名.mp4")
        self.assertEqual(items[0]["key"], "1:2:3")

    def test_add_rollback_when_save_fails(self):
        """写盘失败 → 内存也回滚（不留「已进名单但文件还在」的半状态）。"""
        orig = rf._save
        rf._save = lambda: False
        try:
            self.assertIsNone(rf.add_removed("1", "2", "3", "uidC"))
            self.assertFalse(rf.is_removed("1", "2", "3", "uidC"))
            self.assertEqual(rf.removed_count(), 0)
        finally:
            rf._save = orig

    def test_drop_restores_and_rolls_back_on_save_fail(self):
        key = rf.add_removed("1", "2", "3", "uidD")
        self.assertTrue(rf.drop_removed(key))
        self.assertFalse(rf.is_removed("1", "2", "3", "uidD"))
        # 再撤销一次：已经不在名单里了 → False（幂等，不报错）
        self.assertFalse(rf.drop_removed(key))

        key2 = rf.add_removed("1", "2", "4", "uidE")
        orig = rf._save
        rf._save = lambda: False
        try:
            self.assertFalse(rf.drop_removed(key2))
            self.assertTrue(rf.is_removed("1", "2", "4", "uidE"))
        finally:
            rf._save = orig

    def test_no_key_no_entry(self):
        """没有可用标识就不写名单（不能把「什么都不是」的一条塞进去）。"""
        self.assertIsNone(rf.add_removed("", "", "", ""))
        self.assertEqual(rf.removed_count(), 0)

    def test_removed_uid_set_for_archive_scan(self):
        rf.add_removed("1", "2", "3", "uidF")
        self.assertIn("uidF", rf.removed_uid_set())


class RemovedEndpointsWiredTest(unittest.TestCase):
    """路由接线：三个端点都在，名字和返回字段对得上。"""

    def setUp(self):
        import routers.browse as browse
        self.src = _read("routers", "browse.py")
        self.browse = browse

    def test_routes_registered(self):
        paths = {r.path for r in self.browse.router.routes}
        for p in ("/browse/remove", "/browse/removed/restore", "/browse/removed"):
            self.assertIn(p, paths)

    def test_remove_endpoint_reports_all_or_nothing(self):
        """失败就整笔不生效：删本地失败/写名单失败都要回 ok:false。"""
        self.assertIn("已取消这次移除", self.src)
        self.assertIn("忽略名单写不进去", self.src)

    def test_restore_endpoint_is_undo(self):
        """撤销走 /browse/removed/restore，支持单条（key）与全部（all）。"""
        self.assertIn('body.get("all")', self.src)
        self.assertIn("drop_removed(k)", self.src)

    def test_list_endpoint_shape(self):
        """popover 数据源：ok/count/items，每项带 key 与 name。"""
        self.assertIn("_removed_items_view", self.src)
        self.assertIn('"removedAt"', self.src)

    def test_removed_filter_applied_to_browse_list(self):
        """移除过的条目不再出现在浏览列表里。"""
        svc = _read("services", "browse_service.py")
        self.assertIn("_is_removed_file", svc)
        self.assertIn("if _is_removed_file(f):", svc)
        self.assertIn("continue", svc)


class RemovedFrontendTest(unittest.TestCase):
    """前端：菜单项 / 确认框 / toast+撤销 / pill+popover / 遮蔽不回归。"""

    def setUp(self):
        self.files_tpl = _read("templates", "partials", "_browse_files.html")
        self.menu_tpl = _read("templates", "partials", "_browse_remove_menu.html")
        self.browse_tpl = _read("templates", "browse.html")
        self.app_js = _read("static", "js", "app.js")

    def test_menu_item_between_detail_and_cloud_delete(self):
        """「从 tgb 移除」夹在「查看详情」和「删除云端文件」之间。"""
        i_detail = self.files_tpl.index("查看详情")
        i_remove = self.files_tpl.index("从 tgb 移除")
        i_delete = self.files_tpl.index("删除云端文件")
        self.assertLess(i_detail, i_remove)
        self.assertLess(i_remove, i_delete)
        self.assertIn("#ic-eye-off", self.files_tpl)

    def test_unarchived_cards_also_removable(self):
        """没归档的卡片（本地在存/下载中/待下载）也有同一个入口。"""
        self.assertIn('_browse_remove_menu.html', self.files_tpl)
        self.assertIn("从 tgb 移除", self.menu_tpl)
        self.assertIn("data-browse-remove-btn", self.menu_tpl)

    def test_confirm_dialog_is_danger_default_cancel(self):
        """确认框：标题「从 tgb 移除这个视频？」，danger，默认焦点在取消。"""
        self.assertIn("从 tgb 移除这个视频？", self.browse_tpl)
        self.assertIn("danger: true", self.browse_tpl)
        self.assertIn("okText: '移除'", self.browse_tpl)
        # 确认框本身（ui_confirm.js）危险操作默认焦点落取消 —— 这是既有行为
        self.assertIn("opts.danger ? cancelBtn : okBtn", _read("static", "js", "ui_confirm.js"))

    def test_toast_with_undo_action_and_hover_pause(self):
        """toast 带「撤销」按钮，8 秒；悬停暂停计时。"""
        self.assertIn("已从 tgb 移除", self.browse_tpl)
        self.assertIn("点撤销可以恢复", self.browse_tpl)
        self.assertIn("text: '撤销'", self.browse_tpl)
        self.assertIn("8000", self.browse_tpl)
        self.assertIn("mouseenter", self.app_js)
        self.assertIn("mouseleave", self.app_js)
        self.assertIn("action", self.app_js)

    def test_removed_pill_hidden_when_zero(self):
        """「已移除 N 条」pill：0 条整块不渲染 / 恢复后同步计数并收起 popover。"""
        self.assertIn("browseRemovedPill", self.browse_tpl)
        self.assertIn("browseRemovedCount", self.browse_tpl)
        self.assertIn("browseRemovedPop", self.browse_tpl)
        self.assertIn("已移除", self.browse_tpl)
        # 服务端 0 条时给 hidden，模板据此不显示
        self.assertIn("if not browse_removed_count %} hidden", self.browse_tpl)
        self.assertIn("wrap.hidden = n === 0", self.browse_tpl)
        self.assertIn("#ic-undo", self.browse_tpl)

    def test_pill_sits_left_of_hide_archived(self):
        """pill 在「隐藏已归档」左边（同一组工具栏操作）。"""
        i_pill = self.browse_tpl.index("browseRemovedWrap")
        i_hide = self.browse_tpl.index("browseHideArchived")
        self.assertLess(i_pill, i_hide)

    def test_popover_has_per_item_and_restore_all(self):
        self.assertIn("全部恢复", self.browse_tpl)
        self.assertIn("__browseRestoreRemoved", self.browse_tpl)
        self.assertIn("__browseRestoreRemovedAll", self.browse_tpl)
        self.assertIn("本地文件已经删了不会回来", self.browse_tpl)


class RemovedPageRenderTest(unittest.TestCase):
    """整页渲染：/browse 能出来，pill 与 popover 数据都到位（不 500）。"""

    def _render(self, removed_count_value, items):
        import asyncio
        from unittest import mock

        from routers import browse as br

        async def fake_ctx(request, page_id="", active_nav="", **kw):
            return {"request": request, "page_id": page_id,
                    "active_nav": active_nav, "alerts": [], "alert_count": 0,
                    "session_state": "ok", "session_dot_class": "ok",
                    "session_label": "", "session_sub": "", "tg_state": "ok",
                    "tg_dot_class": "ok", "tg_label": "", "tg_sub": "",
                    "tg_accounts": [], "running_count": 0,
                    "local_unarchived": 0, "isolated_count": 0,
                    "done_today": 0, "now_fmt": "00:00", "stats": {},
                    "recent_tasks": [], "tasks": []}

        async def fake_files(*a, **kw):
            return [], 0, "", {"collapsed": 0, "loaded": 0}

        class FakeRequest:
            scope = {"type": "http", "method": "GET", "path": "/browse",
                     "headers": [], "query_string": b"",
                     "server": ("t", 80), "scheme": "http",
                     "client": ("t", 1), "root_path": ""}
            url = "http://t/browse"
            cookies = {}

        async def fake_tree():
            return []

        with mock.patch.object(br, "_ctx", fake_ctx), \
             mock.patch.object(br, "_browse_files", fake_files), \
             mock.patch.object(br, "_browse_tree", fake_tree), \
             mock.patch.object(br, "removed_count", lambda: removed_count_value), \
             mock.patch.object(br, "_removed_items_view", lambda: items):
            resp = asyncio.run(br.browse_page(FakeRequest()))
        self.assertEqual(resp.status_code, 200)
        return resp.body.decode("utf-8")

    def test_page_renders_pill_and_popover_rows(self):
        body = self._render(2, [
            {"key": "1:2:3", "name": "片子一.mp4", "tg": "1", "chat": "2",
             "msg": "3", "uid": "u1", "removedAt": 1.0},
            {"key": "1:2:4", "name": "片子二.mp4", "tg": "1", "chat": "2",
             "msg": "4", "uid": "u2", "removedAt": 2.0},
        ])
        self.assertIn('id="browseRemovedPill"', body)
        self.assertIn("已移除", body)
        # 两条都已渲染（popover 逐条恢复的入口）
        self.assertIn("片子一.mp4", body)
        self.assertIn("片子二.mp4", body)
        self.assertIn("bf-removed-restore", body)
        # 有内容时不能带 hidden（不然 pill 看不见）
        self.assertNotIn('id="browseRemovedWrap" hidden', body)

    def test_page_hides_widget_when_zero(self):
        body = self._render(0, [])
        self.assertIn('id="browseRemovedWrap" hidden', body)


class RemovedLogSafetyTest(unittest.TestCase):
    """日志脱敏：不带片名、路径、file_id、token、OpenList 链接。"""

    def setUp(self):
        self.src = _read("routers", "browse.py")

    def _log_lines(self, src):
        return [ln.strip() for ln in src.splitlines()
                if "log." in ln and ("%s" in ln or "%d" in ln)]

    def test_pm005_log_lines_are_id_only(self):
        """pm-005 那条「已从列表移除」日志只带消息 id 与计数，不带片名/路径。"""
        i = self.src.index("pm-005：「从 tgb 移除」+ 撤销")
        block = self.src[i:]
        lines = self._log_lines(block)
        self.assertTrue(lines, "pm-005 区块里应该有日志")
        for ln in lines:
            self.assertNotIn("filename", ln)
            self.assertNotIn("name", ln.replace("type(e).__name__", ""))
            self.assertNotIn("cloud_path", ln)
            self.assertNotIn("file_id", ln)
            self.assertNotIn("token", ln)
            self.assertNotIn("http", ln)

    def test_no_new_bare_except(self):
        """不新增裸吞异常：except 都带 as e / 明确异常类型。"""
        i = self.src.index("pm-005：「从 tgb 移除」+ 撤销")
        block = self.src[i:]
        self.assertNotRegex(block, r"except\s*:")
        # 每条 except 都点名了异常（带 noqa 说明）
        for m in re.finditer(r"except\s+([^:]+):", block):
            self.assertTrue(m.group(1).strip(), "except 必须点名异常")


class RemovedMaskRegressionTest(unittest.TestCase):
    """遮蔽态（mask-on）不回归：模糊规则照旧命中封面图。"""

    def test_quiet_mask_still_targets_cover(self):
        css = _read("static", "css", "main.css")
        # mask-on 的封面模糊规则仍在（pm-004/pm-008 都靠这个）
        self.assertRegex(css, r"mask-on[^{]*\{|\.quiet-mask|body\.mask-on")
        # 新增的 pill / popover 样式没有改名覆盖封面选择器
        browse_tpl = _read("templates", "browse.html")
        self.assertNotIn("t-fg", browse_tpl.split("/* ---------- pm-005")[1].split("*/")[0])


if __name__ == "__main__":
    unittest.main()
