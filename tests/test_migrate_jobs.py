# -*- coding: utf-8 -*-
import asyncio, os, sys, tempfile, unittest
from unittest import mock
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from services import migrate_jobs, multidisk


class _FakeIdx:
    def __init__(self, rows):
        self.rows = rows          # uid -> row dict
        self.updated = []
        self.tasks = []

    def find_file(self, unique_id=""):
        return self.rows.get(unique_id)

    def set_download_state(self, rid, status, local_path=None):
        self.updated.append((rid, local_path))
        for r in self.rows.values():
            if int(r["id"]) == int(rid):
                r["local_path"] = local_path

    def set_download_task(self, rid, local_path=None):
        self.tasks.append((rid, local_path))


class _FakeBackend:
    def __init__(self, idx):
        self.index = idx


class MigrateJobsTest(unittest.TestCase):
    def setUp(self):
        import core.backend as cb
        self.a = os.path.normpath(tempfile.mkdtemp(prefix="tgb-mig-a-"))
        self.b = os.path.normpath(tempfile.mkdtemp(prefix="tgb-mig-b-"))
        self.sub = os.path.join("downloads", "tg")
        os.makedirs(os.path.join(self.a, self.sub), exist_ok=True)
        os.makedirs(os.path.join(self.b, self.sub), exist_ok=True)
        self.src = os.path.join(self.a, self.sub, "movie.bin")
        with open(self.src, "wb") as f:
            f.write(b"m" * 4096)
        self.idx = _FakeIdx({"uid-1": {"id": 7, "unique_id": "uid-1",
                                       "local_path": self.src, "download_status": "done"}})
        self.patches = [
            mock.patch.object(multidisk, "disk_roots", return_value=[self.a, self.b]),
            mock.patch("core.backend.BACKEND", _FakeBackend(self.idx)),
        ]
        for p in self.patches:
            p.start()
        migrate_jobs._JOB.update({"running": False, "done": 0, "total": 0, "current": "", "error": ""})

    def tearDown(self):
        for p in self.patches:
            p.stop()

    def _run_sync(self, uids, dst):
        ok, payload, code = migrate_jobs.start(uids, dst)
        self.assertTrue(ok, payload)
        # 让后台 asyncio 任务跑完
        for _ in range(100):
            if not migrate_jobs.is_running():
                break
            try:
                asyncio.get_event_loop().run_until_complete(asyncio.sleep(0.01))
            except Exception:
                break
        return payload

    def test_success_moves_file_and_updates_ledger(self):
        asyncio.run(self._async_success())

    async def _async_success(self):
        ok, payload, code = migrate_jobs.start(["uid-1"], self.b)
        self.assertEqual(code, 202)
        for _ in range(200):
            if not migrate_jobs.is_running():
                break
            await asyncio.sleep(0.01)
        self.assertTrue(migrate_jobs.status()["results"][0]["ok"], migrate_jobs.status())
        dst = os.path.join(self.b, self.sub, "movie.bin")
        self.assertTrue(os.path.exists(dst))
        self.assertFalse(os.path.exists(self.src))
        self.assertEqual(self.idx.rows["uid-1"]["local_path"], dst)
        # 无残留临时文件
        left = [f for f in os.listdir(os.path.join(self.b, self.sub)) if f.endswith(".tgb-migrating")]
        self.assertEqual(left, [])

    def test_conflict_keeps_source_and_ledger(self):
        # 目标盘已有同名文件 → 失败、源文件与台账不动
        conflict = os.path.join(self.b, self.sub, "movie.bin")
        open(conflict, "wb").write(b"other")
        asyncio.run(self._async_conflict())

    async def _async_conflict(self):
        ok, payload, code = migrate_jobs.start(["uid-1"], self.b)
        self.assertEqual(code, 202)
        for _ in range(200):
            if not migrate_jobs.is_running():
                break
            await asyncio.sleep(0.01)
        self.assertFalse(migrate_jobs.status()["results"][0]["ok"])
        self.assertTrue(os.path.exists(self.src))
        self.assertEqual(self.idx.rows["uid-1"]["local_path"], self.src)

    def test_second_start_rejected_while_running(self):
        migrate_jobs._JOB["running"] = True
        ok, payload, code = migrate_jobs.start(["uid-1"], self.b)
        self.assertFalse(ok)
        self.assertEqual(code, 409)

    def test_unknown_dst_rejected(self):
        ok, payload, code = migrate_jobs.start(["uid-1"], "/not-a-configured-disk")
        self.assertFalse(ok)
        self.assertEqual(code, 400)


if __name__ == "__main__":
    unittest.main()
