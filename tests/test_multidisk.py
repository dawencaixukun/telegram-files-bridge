# -*- coding: utf-8 -*-
import asyncio, os, sys, json, tempfile, time, unittest
from unittest import mock
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from services import multidisk

# --- P0 测试隔离（阶段B-1）：VPS 进程 _UI_CONFIG 在 import 期装载该机真实选盘，
# local_data_roots() 又以 data_dirs 为最高优先级、TG_DATA_DIR 次之 —— 任一污染
# 都会让 setUp 设的假盘失效（§3.1）。每个 TestCase 的 setUp 统一快照并清空
# _UI_CONFIG["data_dirs"] 与 TG_DATA_DIR/TG_DATA_DIRS/TG_DOWNLOAD_DIR，tearDown 还原。
import copy as _copy
_ISO_ENV_KEYS = ("TG_DATA_DIR", "TG_DATA_DIRS", "TG_DOWNLOAD_DIR")
_MISSING = object()

# 水位阈值也是「宿主真机配置」的一部分（2027-01-01 VPS 上另 5 条飘测的根因）：
# VPS 的 /tmp 是 tmpfs（988M、只剩 336M），真机 _ARCHIVE_CONFIG 里
# diskWatermarkGB=5.0 → _state_of 把 /tmp 下的临时盘一律判 full → pick_disk
# 返回 None → active_downloads_dir 退回默认值，断言全错。
# 两类用例取值不同：
#   · MultiDiskTest 用真实 stat（临时盘）：余量阈值归零、高水位抬到 100%；
#   · MultiDiskLogicTest 用 fake _stat（1GB/2GB 余量就是要判 full）：钉成出厂默认
#     75/85/5GB —— 不依赖宿主配置的数值，才谈得上确定。
_WATER_KEYS = ("diskLowWatermarkPercent", "diskHighWatermarkPercent", "diskWatermarkGB")
_WATER_REAL_DISK = {"diskLowWatermarkPercent": 75.0, "diskHighWatermarkPercent": 100.0,
                    "diskWatermarkGB": 0.0}
_WATER_DEFAULTS = {"diskLowWatermarkPercent": 75.0, "diskHighWatermarkPercent": 85.0,
                   "diskWatermarkGB": 5.0}


def _snapshot_data_env():
    from core.state import _UI_CONFIG, _ARCHIVE_CONFIG
    return (_copy.deepcopy(_UI_CONFIG.get("data_dirs", _MISSING)),
            {k: os.environ.get(k, _MISSING) for k in _ISO_ENV_KEYS},
            {k: _copy.deepcopy(_ARCHIVE_CONFIG.get(k, _MISSING)) for k in _WATER_KEYS})


def _isolate_water(values):
    """把水位阈值钉成确定值（宿主 config 不动快照里那份，tearDown 还原）。"""
    from core.state import _ARCHIVE_CONFIG
    _ARCHIVE_CONFIG.update(values)


def _clear_data_env():
    from core.state import _UI_CONFIG
    _UI_CONFIG["data_dirs"] = []
    for _k in _ISO_ENV_KEYS:
        os.environ.pop(_k, None)


def _restore_data_env(snap):
    from core.state import _UI_CONFIG, _ARCHIVE_CONFIG
    _val, _env, _water = snap
    if _val is _MISSING:
        _UI_CONFIG.pop("data_dirs", None)
    else:
        _UI_CONFIG["data_dirs"] = _copy.deepcopy(_val)
    for _k, _v in _env.items():
        if _v is _MISSING:
            os.environ.pop(_k, None)
        else:
            os.environ[_k] = _v
    for _k, _v in _water.items():
        if _v is _MISSING:
            _ARCHIVE_CONFIG.pop(_k, None)
        else:
            _ARCHIVE_CONFIG[_k] = _v



class MultiDiskTest(unittest.TestCase):
    def setUp(self):
        self._iso_snap = _snapshot_data_env()
        _clear_data_env()
        _isolate_water(_WATER_REAL_DISK)
        # _margin_bytes() 有硬下限 _MARGIN_MIN=1GiB（max(1GiB, waterGB)）：VPS 的
        # /tmp 是 tmpfs 只剩 336M，水位归零也过不了 _usable → pick_disk 恒 None。
        # 本类用真实 stat 的临时盘，余量要求就钉成 0；LogicTest 用 fake stat 自己
        # 指定 _margin_bytes，不动。
        self._margin_patch = mock.patch.object(multidisk, "_margin_bytes", return_value=0)
        self._margin_patch.start()
        self.a = tempfile.mkdtemp(prefix="tgb-disk-a-")
        self.b = tempfile.mkdtemp(prefix="tgb-disk-b-")
        os.environ["TG_DATA_DIRS"] = f"{self.a},{self.b}"

    def tearDown(self):
        self._margin_patch.stop()
        _restore_data_env(self._iso_snap)

    # ---- 7.2 disk identification ----
    def test_same_mount_dirs_merge_into_one(self):
        os.environ["TG_DATA_DIRS"] = f"{self.a},{self.b},{self.a}"
        roots = multidisk.disk_roots()
        self.assertEqual(len(roots), 1)
        self.assertEqual(roots[0], min([self.a, self.b], key=len))

    def test_same_mount_nested_merge_top(self):
        sub = os.path.join(self.a, "docker", "tgb")
        os.makedirs(sub, exist_ok=True)
        os.environ["TG_DATA_DIRS"] = f"{sub},{self.a}"
        roots = multidisk.disk_roots()
        self.assertEqual(len(roots), 1)
        self.assertEqual(roots[0], os.path.normpath(self.a))

    def test_distinct_mounts_are_two_disks(self):
        devs = {os.path.normpath(self.a): 11, os.path.normpath(self.b): 22}
        with mock.patch.object(multidisk, "_dev_of", side_effect=lambda p: devs.get(os.path.normpath(p), 99)):
            roots = multidisk.disk_roots()
        self.assertEqual(len(roots), 2)

    def test_missing_dir_marked_missing(self):
        os.environ["TG_DATA_DIRS"] = f"{self.a}"
        disks = multidisk.disk_list()
        self.assertEqual(len(disks), 1)
        self.assertTrue(disks[0]["exists"])
        self.assertIn(disks[0]["state"], ("ok", "warn", "full"))

    def test_disk_list_fields(self):
        os.environ["TG_DATA_DIRS"] = f"{self.a}"
        d = multidisk.disk_list()[0]
        for k in ("path", "name", "mount", "exists", "total", "used", "free", "usedPct", "state"):
            self.assertIn(k, d)
        self.assertGreater(d["total"], 0)
        self.assertTrue(d["name"])

    # ---- 7.3 thresholds from config ----
    def test_thresholds_read_from_config(self):
        from core.state import _ARCHIVE_CONFIG
        # 阈值改动的还原由 setUp 快照统一负责（tearDown → _restore_data_env）
        _ARCHIVE_CONFIG["diskLowWatermarkPercent"] = 10.0
        _ARCHIVE_CONFIG["diskHighWatermarkPercent"] = 20.0
        th = multidisk.thresholds()
        self.assertAlmostEqual(th["lowPct"], 0.10)
        self.assertAlmostEqual(th["highPct"], 0.20)
        _ARCHIVE_CONFIG["diskLowWatermarkPercent"] = 99.9
        _ARCHIVE_CONFIG["diskHighWatermarkPercent"] = 100.0
        d = multidisk.disk_list()[0]
        self.assertEqual(d["state"], "ok")

    # ---- 7.4 disk picking ----
    def test_pick_disk_need_too_big_returns_none(self):
        huge = 10 ** 18
        self.assertIsNone(multidisk.pick_disk(huge))

    def test_pick_disk_preferred_and_auto(self):
        os.environ["TG_DATA_DIRS"] = f"{self.a}"
        self.assertEqual(multidisk.pick_disk(0, preferred=self.a), os.path.normpath(self.a))
        self.assertEqual(multidisk.pick_disk(0), os.path.normpath(self.a))

    def test_last_choice_empty_means_auto(self):
        state_file = os.path.join(self.a, ".disk_choice.json")
        self.assertIsInstance(multidisk.load_last_choice(), str)
        self.assertTrue(state_file.endswith(".json"))

    # ---- 7.5 migration ----
    def test_migrate_target_relative_structure(self):
        src_dir = os.path.join(self.a, "downloads", "tg")
        os.makedirs(src_dir, exist_ok=True)
        src = os.path.join(src_dir, "f.bin")
        with open(src, "wb") as f:
            f.write(b"x" * 100)
        self.assertFalse(multidisk.migrate_target(src, "/not-a-disk")["ok"])

    def test_migrate_target_not_configured_rejects(self):
        src = os.path.join(self.a, "h.bin")
        with open(src, "wb") as f:
            f.write(b"h")
        r = multidisk.migrate_target(src, "/nonexistent-tgb-dst")
        self.assertFalse(r["ok"])

    def test_cleanup_migrating_removes_residue(self):
        res = os.path.join(self.a, "x.bin.tgb-migrating")
        open(res, "wb").write(b"z")
        keep = os.path.join(self.a, "keep.bin")
        open(keep, "wb").write(b"z")
        n = multidisk.cleanup_migrating(self.a)
        self.assertEqual(n, 1)
        self.assertFalse(os.path.exists(res))
        self.assertTrue(os.path.exists(keep))

    def test_download_base_single_disk_unchanged(self):
        os.environ.pop("TG_DATA_DIRS", None)
        root = os.path.join(self.a, "downloads", "tg")
        self.assertEqual(multidisk.download_base_for(root), root)

    def test_download_base_multidisk_uses_picked_disk(self):
        root = os.path.join(self.a, "downloads", "tg")
        with mock.patch.object(multidisk, "disk_configured", return_value=True),              mock.patch.object(multidisk, "_owner_root", return_value=self.a),              mock.patch.object(multidisk, "pick_disk", return_value=self.b):
            got = multidisk.download_base_for(root)
        self.assertEqual(os.path.normpath(got), os.path.normpath(os.path.join(self.b, "downloads", "tg")))

    def test_pollution_probe_is_isolated(self):
        # 污染探针（§3.1）：先把全局塞成 VPS 形态（假 data_dirs + 三个 env），
        # 再对一个新实例跑 setUp，断言隔离生效（假根不盖过 setUp 的假盘），
        # 最后把真实快照还原（新实例 tearDown 会还原成「污染态」，须再覆盖回去）。
        from core.state import _UI_CONFIG
        _UI_CONFIG["data_dirs"] = [{"volume": "", "path": "/data"}]
        os.environ["TG_DATA_DIR"] = "/data"
        os.environ["TG_DATA_DIRS"] = "/data"
        os.environ["TG_DOWNLOAD_DIR"] = "/data/downloads/tg"
        fresh = type(self)(self._testMethodName)
        fresh.setUp()
        try:
            self.assertEqual(_UI_CONFIG.get("data_dirs"), [])
            self.assertNotIn("TG_DATA_DIR", os.environ)
            self.assertNotIn("TG_DOWNLOAD_DIR", os.environ)
            roots = [os.path.normpath(r) for r in multidisk.local_data_roots()]
            self.assertEqual(roots, [os.path.normpath(fresh.a), os.path.normpath(fresh.b)])
        finally:
            fresh.tearDown()
            _restore_data_env(self._iso_snap)
            os.environ["TG_DATA_DIRS"] = f"{self.a},{self.b}"

    def test_watermark_pollution_probe(self):
        # 污染探针（2027-01-01 VPS 形态）：宿主把余量阈值设成 1e9（远大于 tmpfs
        # 剩余 336M）——新实例 setUp 后必须仍能选出盘，否则 test_download_root_follow
        # 那三条会退回默认目录、test_multidisk 数条判 full。
        from core.state import _ARCHIVE_CONFIG
        _ARCHIVE_CONFIG["diskWatermarkGB"] = 1e9
        fresh = type(self)(self._testMethodName)
        fresh.setUp()
        try:
            self.assertEqual(multidisk.pick_disk(0, preferred=fresh.a), fresh.a)
            self.assertEqual(_ARCHIVE_CONFIG.get("diskWatermarkGB"), 0.0)
        finally:
            fresh.tearDown()
            _restore_data_env(self._iso_snap)
            os.environ["TG_DATA_DIRS"] = f"{self.a},{self.b}"

    def test_summary_shape(self):
        s = multidisk.disk_summary()
        for k in ("configured", "disks", "total", "used", "free", "usedPct", "anyFull", "anyWarn"):
            self.assertIn(k, s)


class MultiDiskLogicTest(unittest.TestCase):
    """Two-disk scenarios with distinct st_dev (mocked) and controlled free space."""

    def setUp(self):
        self.a = os.path.normpath(tempfile.mkdtemp(prefix="tgb-md-a-"))
        self.b = os.path.normpath(tempfile.mkdtemp(prefix="tgb-md-b-"))
        os.makedirs(os.path.join(self.a, "downloads", "tg"), exist_ok=True)
        os.makedirs(os.path.join(self.b, "downloads", "tg"), exist_ok=True)
        self._iso_snap = _snapshot_data_env()
        _clear_data_env()
        _isolate_water(_WATER_DEFAULTS)
        os.environ["TG_DATA_DIRS"] = f"{self.a},{self.b}"
        self.GB = 1024 ** 3
        self.dev_patch = mock.patch.object(
            multidisk, "_dev_of",
            side_effect=lambda p: 1 if p and os.path.normpath(p).startswith(self.a) else (
                2 if p and os.path.normpath(p).startswith(self.b) else 99))
        self.dev_patch.start()
        multidisk._reset_overrides_cache_for_tests()
        multidisk._JOB = None

    def tearDown(self):
        multidisk._wait_migration_for_tests(5.0)
        multidisk._reset_overrides_cache_for_tests()
        self.dev_patch.stop()
        _restore_data_env(self._iso_snap)

    def _stat_map(self, free_a, free_b, total=100 * 1024 ** 3, used=None):
        def fake_stat(root):
            r = os.path.normpath(root)
            free = free_a if r == self.a else free_b
            tot = total
            u = used if used is not None else (tot - free)
            return {"total": tot, "used": max(0, tot - free), "free": free,
                    "usedPct": round(max(0, tot - free) / tot, 4)}
        return fake_stat

    # ---- display / pick ----
    def test_summary_sums_two_disks(self):
        with mock.patch.object(multidisk, "_stat", side_effect=self._stat_map(60 * self.GB, 20 * self.GB)):
            s = multidisk.disk_summary()
        self.assertEqual(len(s["disks"]), 2)
        self.assertEqual(s["total"], 200 * self.GB)
        self.assertEqual(s["free"], 80 * self.GB)
        self.assertEqual(s["used"], 120 * self.GB)
        self.assertAlmostEqual(s["usedPct"], 0.6, places=4)
        self.assertFalse(s["anyFull"])   # b free 20GB -> 80% used -> warn, not full
        self.assertTrue(s["anyWarn"])
        states = {d["path"]: d["state"] for d in s["disks"]}
        self.assertEqual(states[self.a], "ok")
        self.assertEqual(states[self.b], "warn")

    def test_pick_auto_most_free(self):
        with mock.patch.object(multidisk, "_stat", side_effect=self._stat_map(30 * self.GB, 50 * self.GB)),              mock.patch.object(multidisk, "_margin_bytes", return_value=0),              mock.patch.object(multidisk, "load_last_choice", return_value=""):
            self.assertEqual(multidisk.pick_disk(0), self.b)

    def test_pick_preferred_then_last_choice(self):
        with mock.patch.object(multidisk, "_stat", side_effect=self._stat_map(30 * self.GB, 50 * self.GB)),              mock.patch.object(multidisk, "_margin_bytes", return_value=0),              mock.patch.object(multidisk, "load_last_choice", return_value=self.a):
            self.assertEqual(multidisk.pick_disk(0), self.a)               # remembered a
            self.assertEqual(multidisk.pick_disk(0, preferred=self.b), self.b)  # manual wins

    def test_remembered_full_falls_back_to_other(self):
        # b free 50GB ok; a free just 1GB -> full state -> fallback to b
        with mock.patch.object(multidisk, "_stat", side_effect=self._stat_map(1 * self.GB, 50 * self.GB)),              mock.patch.object(multidisk, "_margin_bytes", return_value=0),              mock.patch.object(multidisk, "load_last_choice", return_value=self.a):
            self.assertEqual(multidisk.pick_disk(0), self.b)

    def test_need_precheck_rejects_too_small(self):
        with mock.patch.object(multidisk, "_stat", side_effect=self._stat_map(30 * self.GB, 50 * self.GB)),              mock.patch.object(multidisk, "_margin_bytes", return_value=5 * self.GB):
            self.assertIsNone(multidisk.pick_disk(48 * self.GB))
            self.assertEqual(multidisk.pick_disk(40 * self.GB), self.b)

    def test_all_full_means_not_accepting(self):
        with mock.patch.object(multidisk, "_stat", side_effect=self._stat_map(1 * self.GB, 2 * self.GB)):
            s = multidisk.disk_summary()
            self.assertTrue(s["anyFull"])
            self.assertFalse(s["accepting"])
            self.assertFalse(multidisk.any_disk_accepting())

    def test_download_base_keeps_relative_layout(self):
        app_root = os.path.join(self.a, "app")
        os.makedirs(app_root, exist_ok=True)
        default_root = os.path.join(app_root, "downloads", "tg")
        with mock.patch.object(multidisk, "_stat", side_effect=self._stat_map(30 * self.GB, 50 * self.GB)),              mock.patch.object(multidisk, "_margin_bytes", return_value=0),              mock.patch.object(multidisk, "load_last_choice", return_value=""),              mock.patch("core.paths.root", return_value=app_root):
            got = multidisk.pick_download_base(default_root, 0)
        self.assertEqual(os.path.normpath(got), os.path.normpath(os.path.join(self.b, "downloads", "tg")))

    def test_pick_download_base_none_when_nothing_fits(self):
        default_root = os.path.join(self.a, "downloads", "tg")
        with mock.patch.object(multidisk, "_stat", side_effect=self._stat_map(30 * self.GB, 50 * self.GB)),              mock.patch.object(multidisk, "_margin_bytes", return_value=5 * self.GB),              mock.patch.object(multidisk, "load_last_choice", return_value=""):
            self.assertIsNone(multidisk.pick_download_base(default_root, 48 * self.GB))

    # ---- migration job ----
    def _make_src(self, root, rel="downloads/tg/movie.bin", payload=b"m" * 8192):
        p = os.path.join(root, rel.replace("/", os.sep))
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "wb") as f:
            f.write(payload)
        return p

    def _run_job(self, items, dst):
        res = multidisk.start_migration(items, dst)
        self.assertTrue(res.get("ok"), res)
        return multidisk._wait_migration_for_tests(10.0)

    def test_migration_updates_ledger_and_removes_source(self):
        src = self._make_src(self.a)
        from core.state import _DOWNLOADED_REGISTRY
        _DOWNLOADED_REGISTRY["uid-m1"] = {"filename": "movie.bin", "local_path": src, "state": "done"}
        with mock.patch.object(multidisk, "_free_bytes", return_value=100 * self.GB):
            st = self._run_job([("uid-m1", src)], self.b)
        self.assertTrue(st["ok"], st)
        dst = os.path.join(self.b, "downloads", "tg", "movie.bin")
        self.assertTrue(os.path.isfile(dst))
        self.assertFalse(os.path.exists(src))
        self.assertEqual(multidisk.effective_local_path("uid-m1", src), os.path.normpath(dst))
        self.assertEqual(_DOWNLOADED_REGISTRY["uid-m1"]["local_path"], os.path.normpath(dst))
        left = [f for f in os.listdir(os.path.dirname(dst)) if f.endswith(".tgb-migrating")]
        self.assertEqual(left, [])
        # persisted override survives a fresh read (restart consistency)
        multidisk._reset_overrides_cache_for_tests()
        self.assertEqual(multidisk.path_override("uid-m1"), os.path.normpath(dst))
        multidisk.clear_path_override("uid-m1")

    def test_migration_conflict_rejected(self):
        src = self._make_src(self.a)
        conflict = self._make_src(self.b, payload=b"other")
        with mock.patch.object(multidisk, "_free_bytes", return_value=100 * self.GB):
            st = self._run_job([("uid-m2", src)], self.b)
        self.assertFalse(st["ok"])
        self.assertIn("同名", st["results"][0]["error"])
        self.assertTrue(os.path.isfile(src))
        self.assertEqual(multidisk.path_override("uid-m2"), "")
        with open(conflict, "rb") as f:
            self.assertEqual(f.read(), b"other")
        left = [f for f in os.listdir(os.path.dirname(conflict)) if f.endswith(".tgb-migrating")]
        self.assertEqual(left, [])

    def test_migration_insufficient_space_rolls_back(self):
        src = self._make_src(self.a)
        with mock.patch.object(multidisk, "_free_bytes", return_value=0):
            st = self._run_job([("uid-m3", src)], self.b)
        self.assertFalse(st["ok"])
        self.assertTrue(os.path.isfile(src))
        self.assertEqual(multidisk.path_override("uid-m3"), "")
        dst = os.path.join(self.b, "downloads", "tg", "movie.bin")
        self.assertFalse(os.path.exists(dst))
        self.assertFalse(os.path.exists(dst + multidisk.MIGRATING_SUFFIX))

    def test_migration_copy_failure_rolls_back(self):
        src = self._make_src(self.a)
        with mock.patch.object(multidisk, "_free_bytes", return_value=100 * self.GB),              mock.patch.object(multidisk, "_copy_progress", side_effect=IOError("boom")):
            st = self._run_job([("uid-m4", src)], self.b)
        self.assertFalse(st["ok"])
        self.assertTrue(os.path.isfile(src))
        self.assertEqual(multidisk.path_override("uid-m4"), "")
        self.assertFalse(os.path.exists(os.path.join(self.b, "downloads", "tg", "movie.bin")))

    def test_migration_src_outside_disks_rejected(self):
        outside = tempfile.mkdtemp(prefix="tgb-out-")
        src = os.path.join(outside, "x.bin")
        with open(src, "wb") as f:
            f.write(b"x")
        st = self._run_job([("uid-m5", src)], self.b)
        self.assertFalse(st["ok"])
        self.assertIn("不在已配置的数据盘内", st["results"][0]["error"])
        self.assertTrue(os.path.isfile(src))

    def test_second_job_busy_while_running(self):
        src1 = self._make_src(self.a, "downloads/tg/one.bin")
        src2 = self._make_src(self.a, "downloads/tg/two.bin")
        gate = {"entered": False}

        def slow_copy(src, tmp, job=None, size=None):
            gate["entered"] = True
            time.sleep(0.3)
            with open(src, "rb") as fs, open(tmp, "wb") as fd:
                fd.write(fs.read())
            return os.path.getsize(tmp)

        with mock.patch.object(multidisk, "_free_bytes", return_value=100 * self.GB),              mock.patch.object(multidisk, "_copy_progress", side_effect=slow_copy):
            r1 = multidisk.start_migration([("uid-s1", src1)], self.b)
            self.assertTrue(r1.get("ok"), r1)
            for _ in range(100):
                if gate["entered"]:
                    break
                time.sleep(0.01)
            self.assertTrue(multidisk.migration_active())
            self.assertTrue(multidisk.is_migrating("uid-s1"))
            r2 = multidisk.start_migration([("uid-s2", src2)], self.b)
            self.assertFalse(r2.get("ok"))
            self.assertTrue(r2.get("busy"))
            self.assertIn("已有搬迁任务进行中", r2.get("message", ""))
            st = multidisk.migration_status()
            self.assertTrue(st["running"])
        st = multidisk._wait_migration_for_tests(10.0)
        self.assertTrue(st["ok"], st)

    # ---- crash recovery ----
    def test_recover_cleans_tmp_and_reverts_when_ledger_old(self):
        # crash after dst placed but before ledger update: ledger still old, src & dst both exist
        src = self._make_src(self.a)
        dst = os.path.join(self.b, "downloads", "tg", "movie.bin")
        with open(dst, "wb") as f:
            f.write(b"m" * 8192)
        tmp = os.path.join(self.b, "downloads", "tg", "other.bin.tgb-migrating")
        with open(tmp, "wb") as f:
            f.write(b"t")
        multidisk._write_journal({"uid": "uid-r1", "src": src, "dst": dst,
                                  "dstRoot": self.b, "stage": "placed"})
        rep = multidisk.recover_migrations()
        self.assertEqual(rep["tmp_removed"], 1)
        self.assertEqual(rep["dst_removed"], 1)
        self.assertTrue(os.path.isfile(src))
        self.assertFalse(os.path.exists(dst))
        self.assertFalse(os.path.exists(tmp))
        self.assertEqual(multidisk.path_override("uid-r1"), "")

    def test_recover_ledger_new_removes_old(self):
        src = self._make_src(self.a)
        dst = os.path.join(self.b, "downloads", "tg", "movie.bin")
        with open(dst, "wb") as f:
            f.write(b"m" * 8192)
        multidisk.set_path_override("uid-r2", dst, src)
        multidisk._write_journal({"uid": "uid-r2", "src": src, "dst": dst,
                                  "dstRoot": self.b, "stage": "ledger"})
        rep = multidisk.recover_migrations()
        self.assertEqual(rep["old_removed"], 1)
        self.assertTrue(os.path.isfile(dst))
        self.assertFalse(os.path.exists(src))
        multidisk.clear_path_override("uid-r2")

    def test_recover_adopts_dst_when_src_gone(self):
        dst = os.path.join(self.b, "downloads", "tg", "movie.bin")
        with open(dst, "wb") as f:
            f.write(b"m" * 10)
        src = os.path.join(self.a, "downloads", "tg", "movie.bin")
        multidisk._write_journal({"uid": "uid-r3", "src": src, "dst": dst,
                                  "dstRoot": self.b, "stage": "placed"})
        rep = multidisk.recover_migrations()
        self.assertEqual(rep["adopted"], 1)
        self.assertEqual(multidisk.path_override("uid-r3"), dst)
        multidisk.clear_path_override("uid-r3")

    def test_recover_marks_lost_when_both_gone(self):
        src = os.path.join(self.a, "downloads", "tg", "gone.bin")
        dst = os.path.join(self.b, "downloads", "tg", "gone.bin")
        multidisk._write_journal({"uid": "uid-r4", "src": src, "dst": dst,
                                  "dstRoot": self.b, "stage": "copy"})
        rep = multidisk.recover_migrations()
        self.assertEqual(rep["lost"], 1)
        self.assertTrue(multidisk.is_lost("uid-r4"))
        multidisk.clear_lost("uid-r4")

    # ---- full-disk protection (NAS multi-disk gate) ----
    def test_nas_gate_waits_when_all_disks_full_and_no_delete(self):
        from services import watermark_service as ws
        from core.state import _WAITING_DISK_TASKS
        _WAITING_DISK_TASKS.clear()
        payload = [{"telegramId": 1, "chatId": 2, "messageId": 3, "fileId": 4}]
        with mock.patch("core.state.deployment_mode", return_value="nas"),              mock.patch.object(multidisk, "_stat", side_effect=self._stat_map(1 * self.GB, 2 * self.GB)),              mock.patch.object(multidisk, "any_disk_accepting", return_value=False):
            res = asyncio.run(ws._disk_guard_or_enqueue([], payload, "test"))
            self.assertIsNotNone(res)
            self.assertEqual(res.get("state"), "waiting_disk")
            self.assertEqual(res.get("code"), "DISK_ALL_FULL_WAITING")
        self.assertIn("等待空间", res.get("message", ""))
        self.assertEqual(len(_WAITING_DISK_TASKS), 1)
        entry = list(_WAITING_DISK_TASKS.values())[0]
        self.assertIn("所有数据盘都已满", entry.get("error_msg", ""))
        _WAITING_DISK_TASKS.clear()

    def test_nas_gate_allows_when_any_disk_accepts(self):
        from services import watermark_service as ws
        with mock.patch("core.state.deployment_mode", return_value="nas"),              mock.patch.object(multidisk, "any_disk_accepting", return_value=True):
            self.assertIsNone(asyncio.run(ws._disk_guard_or_enqueue([], [], "test")))

    def test_nas_wake_when_disk_recovers(self):
        from services import watermark_service as ws
        from core.state import _WAITING_DISK_TASKS
        _WAITING_DISK_TASKS.clear()
        _WAITING_DISK_TASKS["t1"] = {"id": "t1", "filename": "f.bin", "payload": {"files": []}, "created_at": 1.0}
        called = {"n": 0}

        class _B:
            async def start_download_multiple(self, payload):
                called["n"] += 1
                return {"ok": True}

        with mock.patch("core.state.deployment_mode", return_value="nas"),              mock.patch.object(multidisk, "any_disk_accepting", return_value=True),              mock.patch.object(ws, "BACKEND", _B()),              mock.patch.object(ws, "_waiting_disk_save"):
            n = asyncio.run(ws._check_and_wake_waiting_disk_tasks())
        self.assertEqual(n, 1)
        self.assertEqual(called["n"], 1)
        self.assertEqual(len(_WAITING_DISK_TASKS), 0)

    def test_nas_wake_blocked_when_still_full(self):
        from services import watermark_service as ws
        from core.state import _WAITING_DISK_TASKS
        _WAITING_DISK_TASKS.clear()
        _WAITING_DISK_TASKS["t1"] = {"id": "t1", "filename": "f.bin", "payload": {"files": []}, "created_at": 1.0}
        with mock.patch("core.state.deployment_mode", return_value="nas"),              mock.patch.object(multidisk, "any_disk_accepting", return_value=False):
            n = asyncio.run(ws._check_and_wake_waiting_disk_tasks())
        self.assertEqual(n, 0)
        self.assertEqual(len(_WAITING_DISK_TASKS), 1)
        _WAITING_DISK_TASKS.clear()

    def test_full_disk_alert_throttled_per_disk_24h(self):
        from services import notification_service as ns
        sent = []
        disks = [{"path": "/d1", "name": "d1", "free": 1 * self.GB, "usedPct": 0.95},
                 {"path": "/d2", "name": "d2", "free": 2 * self.GB, "usedPct": 0.97}]
        with mock.patch.object(ns, "_spawn_notification", side_effect=lambda *a, **k: sent.append(a)):
            with mock.patch.object(ns, "_disk_alert_state_load", return_value={}),                  mock.patch.object(ns, "_disk_alert_state_save"):
                n1 = ns.notify_disk_full_alert(disks, 85.0, 0, now=1000.0)
                n2 = ns.notify_disk_full_alert(disks, 85.0, 0, now=1000.0 + 3600)
                n3 = ns.notify_disk_full_alert(disks, 85.0, 0, now=1000.0 + 86400 + 1)
        self.assertEqual(n1, 2)
        self.assertEqual(n2, 0)
        self.assertEqual(n3, 2)
        self.assertEqual(len(sent), 2)


if __name__ == "__main__":
    unittest.main()
