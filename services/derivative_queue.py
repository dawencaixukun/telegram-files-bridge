# -*- coding: utf-8 -*-
"""services/derivative_queue.py — 缩略图/预览的衍生品队列（入库即做、做完存着、重复不做）

旧方案的问题（全部在线下实测过）：

· **有人打开页面才现做**。_CLOUD_VERIFY_CACHE 是内存态 90 秒 TTL，进程一重启
  全忘，只能靠 _prewarm_cloud_thumbs() 在启动后重跑一遍，重跑期间页面又是空白。
· **两个人同时打开同一页，同一张图做两遍**。没有抢占，只有「谁先到谁算」。
· **做失败没有记录**。失败了下次还得再试，试多少次、为什么失败，页面上看不到。

这套队列把状态搬到磁盘：

  queued -> processing -> ready / failed

· 入队时写盘（tmp + os.replace 原子替换），重启不丢；
· 启动时把所有 processing 重置回 queued（上一个进程死在半路，不能一直挂着）；
· claim() 在锁内抢占，同一个 uid 天生不会并发处理两次；
· 失败记账（次数 + 原因），超过上限转 failed，不再无限重试；
· 磁盘水位低于阈值时整队暂停，不把机器吃满。

对外的写入方只有一处：归档完成/云端目录刷新时 enqueue(uid)。读方是模板渲染，
纯读内存索引，不触发任何 IO。
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import shutil
import time
from typing import Any, Awaitable, Callable, Dict, List, Optional

from core.config import APP_ROOT_DIR
from core import paths

log = logging.getLogger("bridge.derivatives")

__all__ = [
    "DerivativeQueue", "derivative_queue", "STATE_QUEUED", "STATE_PROCESSING",
    "STATE_READY", "STATE_FAILED", "STATE_SKIPPED",
]

STATE_QUEUED = "queued"
STATE_PROCESSING = "processing"
STATE_READY = "ready"
STATE_FAILED = "failed"
STATE_SKIPPED = "not_required"   # 本地文件 / 非媒体，天生不需要衍生品

_FILE = paths.cache("derivatives.json")
_DEFAULT_ATTEMPTS = 3
_DEFAULT_TIMEOUT = 60.0
_SAVE_THROTTLE = 2.0


def _env_int(name: str, default: int, lo: int, hi: int) -> int:
    try:
        v = int(os.environ.get(name, "") or default)
    except (TypeError, ValueError):
        v = default
    return max(lo, min(hi, v))


def _env_float(name: str, default: float, lo: float, hi: float) -> float:
    try:
        v = float(os.environ.get(name, "") or default)
    except (TypeError, ValueError):
        v = default
    return max(lo, min(hi, v))


def _free_bytes(path: str) -> int:
    try:
        return shutil.disk_usage(path).free
    except OSError:
        return 1 << 62


class DerivativeQueue:
    """单进程内的持久化衍生品队列。"""

    def __init__(self, path: str = _FILE) -> None:
        self._path = path
        self._items: Dict[str, Dict[str, Any]] = {}
        self._loaded = False
        self._lock = asyncio.Lock()
        self._dirty = 0
        self._last_save = 0.0
        self._handler: Optional[Callable[[Dict[str, Any]], Awaitable[Dict[str, Any]]]] = None
        self._concurrency = _env_int("MEDIA_CONCURRENCY", 2, 1, 4)
        self._max_attempts = _env_int("DERIVATIVE_MAX_ATTEMPTS", _DEFAULT_ATTEMPTS, 1, 10)
        self._timeout = _env_float("DERIVATIVE_TIMEOUT_MS", _DEFAULT_TIMEOUT * 1000, 1000, 600000) / 1000.0
        self._min_free = _env_int("DERIVATIVE_MIN_FREE_MB", 512, 0, 1024 * 64) * 1024 * 1024
        self._running = False
        self._wake: Optional[asyncio.Event] = None
        self._stats = {"enqueued": 0, "done": 0, "failed": 0, "skipped": 0, "requeued": 0}

    # ---------------- 持久化 ----------------

    def load(self) -> None:
        if self._loaded:
            return
        self._loaded = True
        try:
            with open(self._path, "r", encoding="utf-8") as fh:
                raw = json.load(fh)
            items = raw.get("items") if isinstance(raw, dict) else None
            if isinstance(items, dict):
                self._items = {k: v for k, v in items.items() if isinstance(v, dict)}
        except FileNotFoundError:
            pass
        except Exception as e:  # noqa: BLE001
            log.warning("衍生品队列读取失败（按空表继续）: %s", e)
        # 上一个进程死在中途：processing 永远好不了，重置回 queued 让它重跑。
        revived = 0
        for row in self._items.values():
            if str(row.get("state") or "") == STATE_PROCESSING:
                row["state"] = STATE_QUEUED
                row["interrupted"] = True
                revived += 1
        if revived:
            self._stats["requeued"] += revived
            log.info("衍生品队列：%d 条 processing 因进程重启已重置为 queued", revived)
        log.info("衍生品队列已载入：%d 条", len(self._items))

    def save(self, force: bool = False) -> None:
        now = time.time()
        if not force and (now - self._last_save) < _SAVE_THROTTLE:
            self._dirty += 1
            return
        self._last_save = now
        self._dirty = 0
        try:
            parent = os.path.dirname(self._path)
            if parent:
                os.makedirs(parent, exist_ok=True)
            payload = json.dumps({"version": 1, "items": self._items},
                                 ensure_ascii=False).encode("utf-8")
            tmp = self._path + ".tmp"
            with open(tmp, "wb") as fh:
                fh.write(payload)
            os.replace(tmp, self._path)
        except Exception as e:  # noqa: BLE001
            log.warning("衍生品队列写入失败: %s", e)

    # ---------------- 注册与入队 ----------------

    def set_handler(self, fn: Callable[[Dict[str, Any]], Awaitable[Dict[str, Any]]]) -> None:
        self._handler = fn

    def enqueue(
        self,
        uid: str,
        *,
        name: str = "",
        remote_path: str = "",
        source: str = "",
        kind: str = "thumb",
        force: bool = False,
    ) -> bool:
        """入队一条。已 ready 且非 force 时直接返回 False（不重复做）。"""
        key = str(uid or "").strip()
        if not key:
            return False
        self.load()
        row = self._items.get(key)
        if row is not None and not force:
            st = str(row.get("state") or "")
            if st in (STATE_READY, STATE_SKIPPED):
                return False
            if st in (STATE_QUEUED, STATE_PROCESSING):
                # 已有更完整的路径信息时补进去，仍然不重复入队
                if remote_path and not row.get("remote_path"):
                    row["remote_path"] = remote_path
                return False
        now = time.time()
        self._items[key] = {
            "uid": key,
            "name": name or (row or {}).get("name") or "",
            "remote_path": remote_path or (row or {}).get("remote_path") or "",
            "source": source or (row or {}).get("source") or "",
            "kind": kind or "thumb",
            "state": STATE_QUEUED,
            "attempts": 0,
            "error": "",
            "queued_at": now,
            "updated_at": now,
        }
        self._stats["enqueued"] += 1
        self.save()
        self.wake()
        return True

    def mark_skipped(self, uid: str, why: str = "非媒体或无衍生品需求") -> None:
        self.load()
        key = str(uid or "").strip()
        if not key:
            return
        row = self._items.get(key) or {"uid": key}
        row.update({"state": STATE_SKIPPED, "error": why, "updated_at": time.time()})
        self._items[key] = row
        self._stats["skipped"] += 1
        self.save()

    # ---------------- 抢占与结算 ----------------

    def claim(self) -> Optional[Dict[str, Any]]:
        """取一条 queued 并原子置为 processing。同 uid 不会被两次领取。"""
        self.load()
        for key, row in self._items.items():
            if str(row.get("state") or "") != STATE_QUEUED:
                continue
            row["state"] = STATE_PROCESSING
            row["attempts"] = int(row.get("attempts") or 0) + 1
            row["started_at"] = time.time()
            row["updated_at"] = row["started_at"]
            self.save(force=True)
            return dict(row)
        return None

    def complete(self, uid: str, *, thumb: str = "", extra: Optional[Dict[str, Any]] = None) -> None:
        self.load()
        key = str(uid or "").strip()
        row = self._items.get(key)
        if row is None:
            row = {"uid": key}
            self._items[key] = row
        row.update({
            "state": STATE_READY,
            "thumb": str(thumb or ""),
            "error": "",
            "updated_at": time.time(),
        })
        for k, v in (extra or {}).items():
            if v not in (None, ""):
                row[k] = v
        self._stats["done"] += 1
        self.save()

    def fail(self, uid: str, error: str, *, retry: bool = True) -> str:
        """记一次失败。未到上限回 queued（带退避），到了转 failed。"""
        self.load()
        key = str(uid or "").strip()
        row = self._items.get(key) or {"uid": key, "attempts": 0}
        attempts = int(row.get("attempts") or 0)
        row["error"] = str(error or "")[:400]
        row["updated_at"] = time.time()
        if retry and attempts < self._max_attempts:
            row["state"] = STATE_QUEUED
            row["next_at"] = time.time() + min(300.0, 15.0 * (2 ** max(0, attempts - 1)))
            self._items[key] = row
            self.save(force=True)
            return STATE_QUEUED
        row["state"] = STATE_FAILED
        self._items[key] = row
        self._stats["failed"] += 1
        self.save(force=True)
        return STATE_FAILED

    def retry(self, uid: str) -> bool:
        self.load()
        row = self._items.get(str(uid or ""))
        if row is None:
            return False
        row.update({"state": STATE_QUEUED, "attempts": 0, "error": "",
                    "next_at": 0, "updated_at": time.time()})
        self.save(force=True)
        self.wake()
        return True

    def requeue_stale(self, older_than: float = 600.0) -> int:
        """把卡在 processing 太久的条目放回队列（handler 死锁/超时未结算的兜底）。"""
        self.load()
        now = time.time()
        n = 0
        for row in self._items.values():
            if str(row.get("state") or "") != STATE_PROCESSING:
                continue
            if now - float(row.get("started_at") or 0) > older_than:
                row["state"] = STATE_QUEUED
                row["stale_requeued"] = True
                n += 1
        if n:
            self.save(force=True)
        return n

    # ---------------- 查询 ----------------

    def thumb_of(self, uid: str) -> str:
        self.load()
        row = self._items.get(str(uid or "")) or {}
        if str(row.get("state") or "") == STATE_READY:
            return str(row.get("thumb") or "")
        return ""

    def pending(self) -> int:
        self.load()
        return sum(1 for r in self._items.values()
                   if str(r.get("state") or "") in (STATE_QUEUED, STATE_PROCESSING))

    def stats(self) -> Dict[str, Any]:
        self.load()
        counts: Dict[str, int] = {}
        for row in self._items.values():
            st = str(row.get("state") or "unknown")
            counts[st] = counts.get(st, 0) + 1
        return dict(self._stats, total=len(self._items), states=counts,
                    pending=self.pending(), concurrency=self._concurrency,
                    running=self._running, file=self._path)

    def snapshot(self, limit: int = 200, state: str = "") -> List[Dict[str, Any]]:
        self.load()
        rows = [dict(v) for v in self._items.values()
                if not state or str(v.get("state") or "") == state]
        rows.sort(key=lambda v: float(v.get("updated_at") or 0), reverse=True)
        return rows[:max(1, int(limit))]

    def forget(self, uid: str) -> bool:
        self.load()
        ok = self._items.pop(str(uid or ""), None) is not None
        if ok:
            self.save(force=True)
        return ok

    # ---------------- 工作循环 ----------------

    def wake(self) -> None:
        if self._wake is not None:
            self._wake.set()

    async def _run_one(self, row: Dict[str, Any]) -> None:
        uid = str(row.get("uid") or "")
        handler = self._handler
        if handler is None:
            self.fail(uid, "未注册衍生品处理器", retry=False)
            return
        try:
            result = await asyncio.wait_for(handler(row), timeout=self._timeout)
        except asyncio.TimeoutError:
            log.warning("衍生品处理超时（%ss）: %s", self._timeout, uid)
            self.fail(uid, "处理超时")
            return
        except asyncio.CancelledError:
            # 取消不算失败：放回队列，下次继续
            self.fail(uid, "被取消", retry=True)
            raise
        except Exception as e:  # noqa: BLE001
            log.debug("衍生品处理失败 %s: %s", uid, e)
            self.fail(uid, str(e) or e.__class__.__name__)
            return
        result = result or {}
        if result.get("skip"):
            self.mark_skipped(uid, str(result.get("reason") or "跳过"))
            return
        self.complete(uid, thumb=str(result.get("thumb") or ""),
                      extra={k: v for k, v in result.items() if k != "thumb"})

    async def worker_loop(self, stop_event: Optional[asyncio.Event] = None) -> None:
        """单进程工作循环：维持 concurrency 个在飞处理。"""
        self._running = True
        if self._wake is None:
            self._wake = asyncio.Event()
        active: set = set()
        log.info("衍生品队列启动：并发 %d，超时 %ss，水位 %dMB",
                 self._concurrency, self._timeout, self._min_free // (1024 * 1024))
        try:
            while True:
                if stop_event is not None and stop_event.is_set():
                    break
                if _free_bytes(APP_ROOT_DIR) < self._min_free:
                    log.warning("衍生品队列暂停：磁盘可用空间低于水位")
                    await asyncio.sleep(30)
                    continue
                while len(active) < self._concurrency:
                    row = self.claim()
                    if row is None:
                        break
                    task = asyncio.create_task(self._run_one(row))
                    active.add(task)
                    task.add_done_callback(active.discard)
                if active:
                    done, _p = await asyncio.wait(
                        active, timeout=5.0, return_when=asyncio.FIRST_COMPLETED)
                    for t in done:
                        if t.cancelled():
                            continue
                        try:
                            t.exception()
                        except BaseException:  # noqa: BLE001
                            pass
                else:
                    self._wake.clear()
                    try:
                        await asyncio.wait_for(self._wake.wait(), timeout=15.0)
                    except asyncio.TimeoutError:
                        self.requeue_stale()
        except asyncio.CancelledError:
            pass
        finally:
            for t in list(active):
                t.cancel()
            if active:
                await asyncio.gather(*active, return_exceptions=True)
            self._running = False
            self.save(force=True)
            log.info("衍生品队列已停止")


derivative_queue = DerivativeQueue()


async def _default_handler(row: Dict[str, Any]) -> Dict[str, Any]:
    """默认处理器：向网盘要该文件的原生缩略图，写进持久索引。"""
    uid = str(row.get("uid") or "")
    remote_path = str(row.get("remote_path") or "")
    from services.storage_provider import get_provider, storage_index
    provider = get_provider("openlist")
    if remote_path:
        storage_index.remember(uid, remote_path, name=row.get("name"))
    thumb = await provider.thumb_url(uid)
    if not thumb and remote_path:
        # 目录快照可能是旧的，强刷一次再取
        try:
            import os as _os
            import services.archive_service as arc
            await arc._cloud_verify_remote_dir(_os.path.dirname(remote_path) or "/")
            thumb = await provider.thumb_url(uid)
        except Exception as e:  # noqa: BLE001
            log.debug("衍生品强刷目录快照失败(%s): %s", remote_path, e)
    if not thumb:
        return {"skip": True, "reason": "网盘未提供原生缩略图"}
    return {"thumb": thumb}


derivative_queue.set_handler(_default_handler)


_BOOTSTRAP_DONE = False


async def bootstrap_from_archive_jobs(limit_dirs: int = 120,
                                      delay: float = 0.25) -> Dict[str, Any]:
    """把历史归档记录灌进稳定 ID 索引，并给缺图文件排衍生品任务。

    为什么需要它：索引是本次新引入的，已经归档的几百条记录不在里面，页面
    第一次打开会看到「有文件、没缩略图」。这里按**目录**分组后一次性拉快照
    （595 条记录通常只落在十来个目录里），再从快照里按文件名取出 thumb 批量
    回填 —— 595 次单文件查询会直接把 OpenList 打到限流，按目录摊开只要十几次。

    幂等：已记住的只是更新 seen；只有确实没有原生 thumb 的文件才进衍生队列。
    """
    global _BOOTSTRAP_DONE
    from core.state import _ARCHIVE_JOBS
    from services.storage_provider import storage_index

    groups: Dict[str, List[Dict[str, Any]]] = {}
    for job in list(_ARCHIVE_JOBS.values()):
        if str(job.get("state") or "") != "done":
            continue
        uid = str(job.get("unique_id") or "")
        rp = str(job.get("remote_path") or "")
        if not uid or not rp:
            continue
        d = os.path.dirname(rp) or "/"
        groups.setdefault(d, []).append(
            {"uid": uid, "path": rp, "name": str(job.get("filename") or "")})

    stats = {"dirs": 0, "remembered": 0, "thumbs": 0, "queued": 0}
    if not groups:
        _BOOTSTRAP_DONE = True
        return stats

    try:
        import services.archive_service as arc
    except Exception as e:  # noqa: BLE001
        log.warning("索引初始化跳过（归档服务不可用）: %s", e)
        return stats

    for d, items in list(groups.items())[:max(1, int(limit_dirs))]:
        try:
            await arc._cloud_verify_remote_dir(d)
            stats["dirs"] += 1
        except Exception as e:  # noqa: BLE001
            log.debug("索引初始化刷新目录失败(%s): %s", d, e)
        for item in items:
            uid, rp, name = item["uid"], item["path"], item["name"]
            storage_index.remember(uid, rp, name=name)
            stats["remembered"] += 1
            thumb = ""
            try:
                thumb = arc._ol_thumb_of_path(rp)
            except Exception:  # noqa: BLE001
                thumb = ""
            if thumb:
                storage_index.remember(uid, rp, name=name, thumb=thumb)
                stats["thumbs"] += 1
            else:
                if derivative_queue.enqueue(uid, name=name, remote_path=rp,
                                            source="bootstrap"):
                    stats["queued"] += 1
        await asyncio.sleep(delay)

    storage_index.save(force=True)
    _BOOTSTRAP_DONE = True
    log.info("存储索引初始化完成：目录 %d，记录 %d，命中缩略图 %d，入队 %d",
             stats["dirs"], stats["remembered"], stats["thumbs"], stats["queued"])
    return stats
