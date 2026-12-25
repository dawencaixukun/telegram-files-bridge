# -*- coding: utf-8 -*-
"""归档告警对账：已归档成功的旧失败记录自动收敛，不再误报。

回归（2026-12-25 线上）：m3u8 任务归档失败后，文件以 local:<sha1> 新
unique_id 重新归档、目标名唯一化成「原名 (1).mp4」并成功；旧 failed
记录因 uid 不同没被收敛，告警中心一直显示 2 条转存失败。
"""
import unittest
from unittest import mock

import services.archive_service as arch


def job(jid, uid, state, filename, size=1000, remote_dir="/onedrive/yello"):
    return {"id": jid, "unique_id": uid, "state": state, "filename": filename,
            "size_bytes": size, "remote_dir": remote_dir,
            "remote_path": remote_dir + "/" + filename, "error": "500"}


class SupersedeStaleFailuresTest(unittest.TestCase):
    def run_supersede(self, jobs):
        with mock.patch.object(arch, "_ARCHIVE_JOBS", jobs), \
                mock.patch.object(arch, "_archive_save", lambda: None):
            return arch._archive_supersede_stale_failures()

    def test_cross_uid_unique_name_suffix_superseded(self):
        jobs = {
            "f1": job("f1", "m3u8-aaa", "failed", "素人-示例.mp4", 136537836),
            "d1": job("d1", "local:bbb", "done", "素人-示例 (1).mp4", 136537836),
        }
        self.assertEqual(self.run_supersede(jobs), 1)
        self.assertEqual(jobs["f1"]["state"], "cancelled")
        self.assertTrue(jobs["f1"]["superseded_by_done"])

    def test_same_uid_still_superseded(self):
        jobs = {
            "f1": job("f1", "u1", "failed", "a.mp4"),
            "d1": job("d1", "u1", "done", "a.mp4"),
        }
        self.assertEqual(self.run_supersede(jobs), 1)

    def test_different_size_not_superseded(self):
        jobs = {
            "f1": job("f1", "m3u8-aaa", "failed", "素人-示例.mp4", 1000),
            "d1": job("d1", "local:bbb", "done", "素人-示例 (1).mp4", 2000),
        }
        self.assertEqual(self.run_supersede(jobs), 0)
        self.assertEqual(jobs["f1"]["state"], "failed")

    def test_different_dir_not_superseded(self):
        jobs = {
            "f1": job("f1", "m3u8-aaa", "failed", "素人-示例.mp4", 1000),
            "d1": job("d1", "local:bbb", "done", "素人-示例 (1).mp4", 1000,
                      remote_dir="/onedrive/other"),
        }
        self.assertEqual(self.run_supersede(jobs), 0)

    def test_no_done_keeps_failed(self):
        jobs = {"f1": job("f1", "m3u8-aaa", "failed", "素人-示例.mp4", 1000)}
        self.assertEqual(self.run_supersede(jobs), 0)
        self.assertEqual(jobs["f1"]["state"], "failed")


if __name__ == "__main__":
    unittest.main()
