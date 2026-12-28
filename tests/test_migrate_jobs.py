# -*- coding: utf-8 -*-
import os, sys, tempfile, time, unittest
from unittest import mock
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from services import migrate_jobs, multidisk


class _FakeIdx:
    def __init__(self, rows):
        self.rows = rows          # uid -> row dict
        self.updated = []
        self.tasks = []

    def find_file(self, unique_id="", **_kw):
        return self.rows.get(unique_id)

    def set_download_state(self, rid, status, local_path=None, **_kw):
        self.updated.append((rid, local_path))
        for r in self.rows.values():
            if int(r["id"]) == int(rid):
                r["local_path"] = local_path

    def set_download_task(self, rid, local_path=None, **_kw):
        self.tasks.append((rid, local_path))


class _FakeBackend:
    def __init__(self, idx):
        self.index = idx


class MigrateJobsTest(unittest.TestCase):
    def setUp(self):
        self.a = os.path.normpath(tempfile.mkdtemp(prefix="tgb-mig-a-"))
        self.b = os.path.normpath(tempfile.mkdtemp(prefix="tgb-mig-b-"))
        self.sub = os.path.join("downloads", "tg")
        os.makedirs(os.path.join(self.a, self.sub), exist_ok=True)
        os.makedirs(os.path.join(self.b, self.sub), exist_ok=True)
        self.src = os.path.join(self.a, self.sub, "movie.bin")
        with open(self.src, "wb") as f:
            f.write(b"m" * 4096)
        self.idx = _FakeIdx({"uid-1": {"id": 7, "unique_id": "uid-1",
                                       "local_path": self.src, "download_status": "completed"}})
        self.patches = [
            mock.patch.object(multidisk, "disk_roots", return_value=[self.a, self.b]),
            mock.patch.object(multidisk, "_margin_bytes", return_value=0),
            mock.patch("core.backend.BACKEND", _FakeBackend(self.idx)),
        ]
        for p in self.patches:
            p.start()
        multidisk._JOB = None
        multidisk._reset_overrides_cache_for_tests()

    def tearDown(self):
        try:
            multidisk._wait_migration_for_tests(5.0)
            multidisk.clear_path_override("uid-1")
        except Exception:
            pass
        for p in self.patches:
            p.stop()

    def _wait(self):
        for _ in range(400):
            if not migrate_jobs.is_running():
                break
            time.sleep(0.01)

    def test_success_moves_file_and_updates_ledger(self):
        ok, payload, code = migrate_jobs.start(["uid-1"], self.b)
        self.assertTrue(ok, payload)
        self.assertEqual(code, 202)
        self._wait()
        st = migrate_jobs.status()
        self.assertTrue(st["results"][0]["ok"], st)
        dst = os.path.join(self.b, self.sub, "movie.bin")
        self.assertTrue(os.path.exists(dst))
        self.assertFalse(os.path.exists(self.src))
        self.assertEqual(self.idx.rows["uid-1"]["local_path"], dst)
        self.assertEqual(multidisk.effective_local_path("uid-1"), dst)
        left = [f for f in os.listdir(os.path.join(self.b, self.sub)) if f.endswith(".tgb-migrating")]
        self.assertEqual(left, [])

    def test_conflict_keeps_source_and_ledger(self):
        conflict = os.path.join(self.b, self.sub, "movie.bin")
        with open(conflict, "wb") as f:
            f.write(b"other")
        ok, payload, code = migrate_jobs.start(["uid-1"], self.b)
        self.assertEqual(code, 202, payload)
        self._wait()
        self.assertFalse(migrate_jobs.status()["results"][0]["ok"])
        self.assertTrue(os.path.exists(self.src))
        self.assertEqual(self.idx.rows["uid-1"]["local_path"], self.src)
        self.assertEqual(multidisk.path_override("uid-1"), "")

    def test_second_start_rejected_while_running(self):
        with mock.patch.object(multidisk, "migration_active", return_value=True):
            ok, payload, code = migrate_jobs.start(["uid-1"], self.b)
        self.assertFalse(ok)
        self.assertEqual(code, 409)
        self.assertIn("\u5DF2\u6709\u642C\u8FC1\u4EFB\u52A1\u8FDB\u884C\u4E2D", payload.get("message", ""))

    def test_unknown_dst_rejected(self):
        ok, payload, code = migrate_jobs.start(["uid-1"], "/not-a-configured-disk")
        self.assertFalse(ok)
        self.assertEqual(code, 400)


if __name__ == "__main__":
    unittest.main()
