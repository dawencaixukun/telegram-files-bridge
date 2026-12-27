# -*- coding: utf-8 -*-
"""pm-009：提交页两处「归档目录」改为可点选目录 + 默认目录预填，dirty 语义不变。"""
import os
import unittest

from core.config import BASE_DIR


class SubmitDirPickerTemplateTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tpl = open(os.path.join(BASE_DIR, "templates", "submit.html"), encoding="utf-8").read()
        cls.css = open(os.path.join(BASE_DIR, "static", "css", "main.css"), encoding="utf-8").read()

    def test_both_fields_use_dir_picker_markup(self):
        for inp_id, which, model, dirty in (
            ("m3u8RemoteDir", "m3u8", "m3u8Dir", "m3u8DirDirty"),
            ("btRemoteDir", "bt", "btDir", "btDirDirty"),
        ):
            self.assertIn('id="%s"' % inp_id, self.tpl)
            self.assertIn('x-model="%s"' % model, self.tpl)
            self.assertIn('@input="%s = true"' % dirty, self.tpl)
            self.assertIn("openDirFor('%s')" % which, self.tpl)
            self.assertIn("clearDir('%s')" % which, self.tpl)
        self.assertIn('class="arch-dir-field sub-dir-field"', self.tpl)
        self.assertEqual(self.tpl.count('class="arch-dropdown"'), 2)

    def test_default_tag_and_clear_button_follow_dirty_not_value(self):
        # 显隐绑定 dirty 标记，而不是比较输入框的值
        self.assertIn('x-show="!m3u8DirDirty"', self.tpl)
        self.assertIn('x-show="m3u8DirDirty"', self.tpl)
        self.assertIn('x-show="!btDirDirty"', self.tpl)
        self.assertIn('x-show="btDirDirty"', self.tpl)
        self.assertIn('title="清空 = 跟随默认目录（磁力仍按关键词分流）"', self.tpl)
        self.assertIn("跟随默认 · ", self.tpl)

    def test_default_dir_prefilled_without_dirty(self):
        self.assertIn("if (!self.m3u8DirDirty) self.m3u8Dir = dflt;", self.tpl)
        self.assertIn("if (!self.btDirDirty) self.btDir = dflt;", self.tpl)
        self.assertIn("self.defaultDir = dflt;", self.tpl)

    def test_clean_submit_sends_empty_dir_and_dirty_sends_value(self):
        # 未改动/清空 → 传空串（未指定）；选过/改过 → 传输入框里的值
        self.assertIn("var dir = this.m3u8DirDirty ? String(this.m3u8Dir || '').trim() : '';", self.tpl)
        self.assertIn("var dir = this.btDirDirty ? String(this.btDir || '').trim() : '';", self.tpl)
        self.assertIn("var dir = self.btDirDirty ? String(self.btDir || '').trim() : '';", self.tpl)
        # 不再直接读 DOM 输入框的值提交（那样会把预填的默认目录误当成用户指定）
        self.assertNotIn("$refs.m3u8Dir && this.$refs.m3u8Dir.value", self.tpl)
        self.assertNotIn("$refs.btDir && this.$refs.btDir.value", self.tpl)

    def test_picker_uses_openlist_dirs_and_guards_root(self):
        self.assertIn("/openlist/dirs?path=", self.tpl)
        self.assertIn('@keydown.escape="closeDir()"', self.tpl)
        self.assertIn('@keydown.enter.prevent=', self.tpl)
        self.assertIn(":disabled=\"loadingDirs || !dirOk || browsePath === " + "'/'", self.tpl)
        self.assertIn("if (p === '/') return;", self.tpl)
        # picker 选中 / 清空 对 dirty 的影响
        self.assertIn("this.m3u8Dir = p; this.m3u8DirDirty = true;", self.tpl)
        self.assertIn("this.btDir = p; this.btDirDirty = true;", self.tpl)
        self.assertIn("this.m3u8Dir = ''; this.m3u8DirDirty = false;", self.tpl)
        self.assertIn("this.btDir = ''; this.btDirDirty = false;", self.tpl)

    def test_picker_css_present(self):
        self.assertIn(".arch-dir-field.sub-dir-field .input", self.css)
        self.assertIn(".sub-dir-actions", self.css)
        self.assertIn(".sub-dir-clear", self.css)
        self.assertIn(".sub-dir-default-tag", self.css)


if __name__ == "__main__":
    unittest.main()
