# -*- coding: utf-8 -*-
"""归档任务选取规则：done 不被后续 cancelled/failed 重复任务推翻。

回归：文件先归档成功，之后重复提交的归档任务被取消，任务列表按
created_at 最新一条算状态，永远显示「待处理」，而文件早已在云端。
"""
import unittest

from core.state import _ArchiveIndex, _archive_job_pick_key


def job(state, created_at, uid="u1"):
    return {"unique_id": uid, "state": state, "created_at": created_at,
            "filename": "a.mp4", "remote_path": "/onedrive/yello/a.mp4"}


class ArchiveJobPickTest(unittest.TestCase):
    def pick(self, jobs):
        idx = _ArchiveIndex({str(i): j for i, j in enumerate(jobs)})
        return idx.latest_of("u1")

    def test_done_not_overridden_by_later_cancelled(self):
        picked = self.pick([job("done", 100), job("cancelled", 200)])
        self.assertEqual(picked["state"], "done")

    def test_done_not_overridden_by_later_failed(self):
        picked = self.pick([job("done", 100), job("failed", 200)])
        self.assertEqual(picked["state"], "done")

    def test_active_wins_over_done(self):
        picked = self.pick([job("done", 100), job("uploading", 200)])
        self.assertEqual(picked["state"], "uploading")

    def test_latest_done_wins_among_done(self):
        picked = self.pick([job("done", 100), job("done", 200)])
        self.assertEqual(picked["created_at"], 200)

    def test_cancelled_only_still_picked(self):
        picked = self.pick([job("cancelled", 100)])
        self.assertEqual(picked["state"], "cancelled")

    def test_pick_key_ordering(self):
        self.assertGreater(_archive_job_pick_key(job("done", 1)),
                           _archive_job_pick_key(job("cancelled", 999)))
        self.assertGreater(_archive_job_pick_key(job("queued", 1)),
                           _archive_job_pick_key(job("done", 999)))


if __name__ == "__main__":
    unittest.main()
