# -*- coding: utf-8 -*-
"""services/migrate_jobs.py — 跨盘迁移后台任务（spec-storage-mode §7.5）

流程（防丢文件顺序）：
  解析 uid → 源路径（台账，不接受客户端路径）
  → migrate_copy（复制到 <dst>.tgb-migrating → 校验大小 → 改正式名）
  → 改台账 localPath（kurigram index：files.local_path + downloads.local_path）
  → migrate_finish 删源文件
任何一步失败：清目标残留、台账保持旧路径、源文件不动。
全局串行（同一时刻只允许一个迁移任务），状态供 /api/storage/migrate/status 轮询。
启动时调 cleanup_migrating() 清残留临时文件（崩溃自愈）。
"""
from __future__ import annotations

import asyncio
import os
import time
import uuid
from typing import Any, Dict, List, Optional, Tuple

from core.logging import log

_JOB: Dict[str, Any] = {
    "jobId": "", "running": False, "done": 0, "total": 0,
    "current": "", "error": "", "results": [],
}
_TASK: Optional[asyncio.Task] = None


def status() -> Dict[str, Any]:
    return dict(_JOB)


def is_running() -> bool:
    return bool(_JOB.get("running"))


def _ledger_update(uid: str, old_path: str, new_path: str) -> bool:
    """把台账里该 uid 的 localPath 从 old_path 改成 new_path。成功返回 True。"""
    try:
        from core.backend import BACKEND
        idx = getattr(BACKEND, "index", None)
        if idx is None:
            return False
        row = idx.find_file(unique_id=uid)
        if not row:
            return False
        cur = str(row.get("local_path") or "")
        if os.path.normpath(cur) != os.path.normpath(old_path):
            return False
        rid = int(row["id"])
        st = str(row.get("download_status") or "done")
        idx.set_download_state(rid, st, local_path=new_path)
        try:
            idx.set_download_task(rid, local_path=new_path)
        except Exception:
            pass
        return True
    except Exception as e:  # noqa: BLE001
        log.warning("迁移台账更新失败 uid=%s: %s", uid, e)
        return False


def _resolve_uids(uids: List[str]) -> Tuple[List[Tuple[str, str]], List[Dict[str, str]]]:
    """uid → (uid, localPath)，只认 kurigram 台账里的 local_path。"""
    from core.backend import BACKEND
    idx = getattr(BACKEND, "index", None)
    items, errs = [], []
    for uid in uids:
        row = None
        if idx is not None:
            try:
                row = idx.find_file(unique_id=uid)
            except Exception:
                row = None
        lp = str(row.get("local_path") or "") if row else ""
        if not lp or not os.path.isfile(lp):
            errs.append({"uid": uid, "message": "找不到该文件的本地记录"})
            continue
        items.append((uid, lp))
    return items, errs


async def _run(job_id: str, items: List[Tuple[str, str]], dst_root: str) -> None:
    from services import multidisk
    try:
        for uid, src in items:
            _JOB["current"] = os.path.basename(src) or uid
            r = multidisk.migrate_copy(src, dst_root)
            if not r.get("ok"):
                _JOB["results"].append({"uid": uid, "ok": False, "error": r.get("error", "")})
                _JOB["error"] = r.get("error", "")
                _JOB["done"] += 1
                continue
            dst = r["dst"]
            if not _ledger_update(uid, src, dst):
                # 台账改不动 → 撤掉目标盘成品，源文件原样
                try:
                    os.remove(dst)
                except OSError:
                    pass
                _JOB["results"].append({"uid": uid, "ok": False, "error": "台账更新失败，已回滚"})
                _JOB["error"] = "台账更新失败，已回滚"
                _JOB["done"] += 1
                continue
            fin = multidisk.migrate_finish(src, dst)
            if not fin.get("ok"):
                # 删源失败 → 台账改回旧路径、删目标盘成品（源还在，可回滚）
                _ledger_update(uid, dst, src)
                try:
                    os.remove(dst)
                except OSError:
                    pass
                _JOB["results"].append({"uid": uid, "ok": False, "error": "删除源文件失败，已回滚"})
                _JOB["error"] = "删除源文件失败，已回滚"
            else:
                _JOB["results"].append({"uid": uid, "ok": True, "dst": dst})
            _JOB["done"] += 1
    finally:
        _JOB["running"] = False
        _JOB["current"] = ""
        try:
            from services.task_service import _tasks_cache_invalidate
            _tasks_cache_invalidate()
        except Exception:
            pass


def start(uids: List[str], dst_root: str) -> Tuple[bool, Dict[str, Any], int]:
    """启动迁移后台任务。返回 (ok, payload, http_code)。"""
    global _TASK
    if is_running():
        return False, {"ok": False, "message": "已有搬迁任务进行中"}, 409
    from services import multidisk
    norm = os.path.normpath(dst_root)
    if norm not in [os.path.normpath(r) for r in multidisk.disk_roots()]:
        return False, {"ok": False, "message": "目标盘不在已配置的数据盘内"}, 400
    items, errs = _resolve_uids([str(u) for u in uids])
    if not items:
        return False, {"ok": False, "message": errs[0]["message"] if errs else "找不到可迁移的文件"}, 400
    job_id = uuid.uuid4().hex[:12]
    _JOB.update({"jobId": job_id, "running": True, "done": 0, "total": len(items),
                 "current": "", "error": "", "results": []})
    try:
        loop = asyncio.get_running_loop()
        _TASK = loop.create_task(_run(job_id, items, norm))
    except RuntimeError:
        _run_sync_fallback(job_id, items, norm)
    return True, {"ok": True, "jobId": job_id, "total": len(items), "rejected": errs}, 202


def _run_sync_fallback(job_id, items, dst_root):
    try:
        asyncio.run(_run(job_id, items, dst_root))
    except Exception as e:  # noqa: BLE001
        log.warning("同步回退迁移失败: %s", e)
        _JOB["running"] = False
