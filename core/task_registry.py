# -*- coding: utf-8 -*-
"""core/task_registry.py — 按任务 ID 统一取消的后台任务登记表

解决的问题：同一个后台任务往往被三处同时盯着（网页轮询、Bot 查询、后台巡检）。
旧写法各处自己 asyncio.create_task 再各自 task.cancel()，于是出现：
  · 三处各捏一个开关，谁也不知道别人那边停没停；
  · add_done_callback 里必须写 _swallow 吞异常，因为裸任务抛错会打
    「Task exception was never retrieved」，而取消又是正常路径（CancelledError
    是 BaseException 子类，except Exception 吞不住）。

本模块给出的语义：
  · **一个 key 只对应一个在飞任务**（single-flight）。重复 spawn 直接复用，
    不会出现「同一目录被并发刷新三次」。
  · **引用计数**：多个持有方各自 acquire/release，最后一个释放才真正摘除，
    中途谁 cancel 都是 cancel 同一个任务。
  · **取消记号持久到下一次 spawn**：任务被取消后 is_cancelled(key) 仍为真，
    工作协程可以在循环里主动检查，比等 CancelledError 抛到某一层更可控。
  · done callback 内部消化异常，取消静默 —— 调用方不再需要 _swallow。
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Any, Awaitable, Callable, Dict, List, Optional

log = logging.getLogger("bridge.task_registry")

__all__ = ["TaskHandle", "TaskRegistry", "registry"]


class TaskHandle:
    """一次 spawn 的句柄。任务结束、被取消、失败都能从这里查。"""

    __slots__ = ("key", "task", "created_at", "label")

    def __init__(self, key: str, task: asyncio.Task, label: str = "") -> None:
        self.key = key
        self.task = task
        self.created_at = time.time()
        self.label = label or key

    @property
    def done(self) -> bool:
        return self.task.done()

    @property
    def cancelled(self) -> bool:
        return self.task.cancelled()

    def exception(self) -> Optional[BaseException]:
        if self.task.cancelled() or not self.task.done():
            return None
        try:
            return self.task.exception()
        except BaseException:  # noqa: BLE001
            return None

    def result(self) -> Any:
        if self.task.done() and not self.task.cancelled():
            return self.task.result()
        return None

    def __repr__(self) -> str:  # pragma: no cover - 调试用
        return "<TaskHandle %s done=%s cancelled=%s>" % (self.key, self.done, self.cancelled)


class _Entry:
    __slots__ = ("handle", "refs")

    def __init__(self, handle: TaskHandle, refs: int = 1) -> None:
        self.handle = handle
        self.refs = refs


class TaskRegistry:
    """key -> 单个在飞任务 + 引用计数。线程内单事件循环使用。"""

    def __init__(self) -> None:
        self._entries: Dict[str, _Entry] = {}
        self._cancelled: Dict[str, float] = {}
        self._stats = {"spawned": 0, "reused": 0, "cancelled": 0, "failed": 0}

    # ---------------- 内部 ----------------

    def _finalize(self, key: str, handle: TaskHandle, fut: "asyncio.Future") -> None:
        entry = self._entries.get(key)
        # 只有当表里记的还是这次 spawn 的句柄时才摘除：期间可能已经 cancel 后
        # 重新 spawn 了一个新任务，不能把新的误删。
        if entry is not None and entry.handle is handle:
            self._entries.pop(key, None)
        if fut.cancelled():
            return
        try:
            exc = fut.exception()
        except BaseException:  # noqa: BLE001 - 取消走的是 BaseException 分支
            return
        if exc is not None:
            self._stats["failed"] += 1
            log.debug("后台任务失败 %s: %s", key, exc)

    # ---------------- 对外 ----------------

    def spawn(
        self,
        key: str,
        coro_factory: Callable[[], Awaitable[Any]],
        *,
        single: bool = True,
        label: str = "",
    ) -> Optional[TaskHandle]:
        """启动一个后台任务。

        single=True（默认）时若 key 已有在飞任务，直接返回**已有句柄**并把引用
        计数 +1，不重复启动；single=False 则总是新建一个。
        """
        key = str(key or "")
        if not key:
            return None
        self._cancelled.pop(key, None)
        entry = self._entries.get(key)
        if single and entry is not None and not entry.handle.done:
            entry.refs += 1
            self._stats["reused"] += 1
            return entry.handle

        task = asyncio.create_task(coro_factory(), name="bridge:" + key)
        handle = TaskHandle(key, task, label)
        self._entries[key] = _Entry(handle)
        self._stats["spawned"] += 1
        task.add_done_callback(lambda fut, k=key, h=handle: self._finalize(k, h, fut))
        return handle

    def acquire(self, key: str) -> Optional[TaskHandle]:
        """只增加引用，不启动任务（搭配 spawn 使用）。"""
        entry = self._entries.get(str(key or ""))
        if entry is None or entry.handle.done:
            return None
        entry.refs += 1
        return entry.handle

    def release(self, key: str) -> None:
        entry = self._entries.get(str(key or ""))
        if entry is None:
            return
        entry.refs -= 1
        if entry.refs <= 0 and entry.handle.done:
            self._entries.pop(str(key), None)

    def get(self, key: str) -> Optional[TaskHandle]:
        entry = self._entries.get(str(key or ""))
        return entry.handle if entry is not None else None

    def cancel(self, key: str, reason: str = "已取消") -> bool:
        """取消 key 对应的任务，并留下取消记号供工作协程自检。"""
        key = str(key or "")
        if not key:
            return False
        self._cancelled[key] = time.time()
        entry = self._entries.get(key)
        if entry is None or entry.handle.done:
            return False
        self._stats["cancelled"] += 1
        entry.handle.task.cancel(reason)
        return True

    def is_cancelled(self, key: str) -> bool:
        return str(key or "") in self._cancelled

    def cancel_all(self) -> int:
        """进程退出时统一取消（替代各模块手写 cancel 循环）。"""
        count = 0
        for key in list(self._entries.keys()):
            if self.cancel(key, "进程退出"):
                count += 1
        return count

    def snapshot(self) -> List[Dict[str, Any]]:
        now = time.time()
        rows: List[Dict[str, Any]] = []
        for key, entry in list(self._entries.items()):
            rows.append({
                "key": key,
                "label": entry.handle.label,
                "refs": entry.refs,
                "done": entry.handle.done,
                "cancelled": entry.handle.cancelled,
                "age": round(now - entry.handle.created_at, 1),
            })
        return rows

    def stats(self) -> Dict[str, Any]:
        return dict(self._stats, inflight=len(self._entries),
                    cancelledKeys=len(self._cancelled))


registry = TaskRegistry()
