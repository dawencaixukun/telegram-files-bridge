# -*- coding: utf-8 -*-
"""core/rolling.py — 滚动窗口批量执行器（谁先完成谁补位）

为什么既不用 asyncio.gather 也不写「分批 + Semaphore」：

· gather(*everything) 会一次性创建 N 个 Task。HLS 播放列表动辄几千个分片，
  几千个 Task 在 1974MB 的机器上是实打实的内存峰值；而且任何一个分片抛错
  都表达不出「失败即停」——其余分片照样跑完，失败方还要连累整批的等待时间。

· 「提交一批、等整批结束、再提交下一批」的写法，单批耗时 = 批内最慢那个。
  一个分片卡在 CDN 上，同批已经下完的几十个协程只能干等，窗口利用率被拖垮。

本模块实现的是**窗口**而不是**批次**：窗口里始终维持 window 个在飞任务，任何
一个完成立刻补一个进来，直到来源枯竭。失败时立刻停止补位，并把在飞任务一起
收尾（取消 + 等待 settle），不留野任务 —— 野任务正是 _swallow 那类吞异常胶水
的成因。
"""

from __future__ import annotations

import asyncio
from typing import Any, Awaitable, Callable, Optional, Sequence, Set, TypeVar

T = TypeVar("T")

__all__ = ["run_rolling_window"]


async def run_rolling_window(
    window: int,
    load: Callable[[int], Awaitable[Sequence[T]]],
    execute: Callable[[T], Awaitable[Any]],
    *,
    is_cancelled: Optional[Callable[[], bool]] = None,
) -> int:
    """在固定大小的窗口里滚动执行任务，返回成功执行的项数。

    参数
    ----
    window : 同时在飞的任务上限（小于 1 按 1 处理）。
    load   : load(n) 返回**最多 n 个**待执行项；返回空序列表示来源枯竭。
             每次补位都会重新调用，所以调用方无需先知道总量。
    execute: 处理单个待执行项。
    is_cancelled: 外部取消探针；返回 True 时停止补位并取消在飞任务。

    异常
    ----
    任一 execute 抛错 → 立刻停止补位，收尾在飞任务后抛出**第一个**错误
    （不是最后一个：先出错的那个才是根因）。
    外部取消 → 收尾后抛 asyncio.CancelledError。
    """

    size = max(1, int(window or 1))
    active: Set[asyncio.Task] = set()
    failure: Optional[BaseException] = None
    exhausted = False
    cancelled = False
    done_count = 0

    def _absorb(task: asyncio.Task) -> None:
        nonlocal failure, done_count
        if task.cancelled():
            return
        exc = task.exception()
        if exc is not None:
            if failure is None:
                failure = exc
            return
        done_count += 1

    try:
        while (not exhausted) or active:
            if failure is not None or cancelled:
                break
            if is_cancelled is not None and is_cancelled():
                cancelled = True
                break

            if (not exhausted) and len(active) < size:
                batch = await load(size - len(active))
                items = list(batch or ())
                if not items:
                    exhausted = True
                else:
                    for item in items:
                        active.add(asyncio.create_task(execute(item)))
                    # 补位后立刻进入下一轮判断：窗口满了就去等完成，没满继续补。
                    continue

            if active:
                finished, _pending = await asyncio.wait(
                    active, return_when=asyncio.FIRST_COMPLETED)
                for task in finished:
                    active.discard(task)
                    _absorb(task)
    finally:
        # 收尾：失败或取消时主动取消在飞任务，然后等它们真正 settle。
        # 不等就会留下「任务还在跑，调用方已经返回」的野任务。
        if (failure is not None or cancelled) and active:
            for task in active:
                task.cancel()
        if active:
            await asyncio.gather(*active, return_exceptions=True)

    if cancelled:
        raise asyncio.CancelledError("滚动窗口被外部取消")
    if failure is not None:
        raise failure
    return done_count
