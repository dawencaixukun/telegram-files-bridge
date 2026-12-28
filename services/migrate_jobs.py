# -*- coding: utf-8 -*-
"""services/migrate_jobs.py — 跨盘迁移后台任务（spec-storage-mode §7.5）

薄适配层：真正的迁移在 services/multidisk.py 里的后台线程任务（全局串行、
进度可轮询、先改台账 localPath 再删源、失败回滚、崩溃日志自愈）。
这里保留稳定的迁移入口：
  - start(uids, dst_root) -> (ok, payload, http_code)
  - status() / is_running()

流程（防丢文件顺序）：
  解析 uid → 源路径（台账：覆盖账 / 已下载台账 / 后端索引，绝不收客户端路径）
  → 复制到 <dst>.tgb-migrating → 校验大小 → 改正式名
  → 改台账 localPath → 删源文件
任何一步失败：清目标残留、台账保持旧路径、源文件不动。
"""
from __future__ import annotations

import os
from typing import Any, Dict, List, Optional, Tuple

from core.logging import log


def status() -> Dict[str, Any]:
    from services import multidisk
    return multidisk.migration_status()


def is_running() -> bool:
    from services import multidisk
    return multidisk.migration_active()


def _resolve_uids(uids: List[str]) -> Tuple[List[Tuple[str, str]], List[Dict[str, str]]]:
    """uid → (uid, localPath)：只认服务端台账（迁移覆盖账 / 已下载台账 / 后端索引）。"""
    from services import multidisk
    from core.state import _DOWNLOADED_REGISTRY
    idx = None
    try:
        from core.backend import BACKEND
        idx = getattr(BACKEND, "index", None)
    except Exception:  # noqa: BLE001
        idx = None
    items: List[Tuple[str, str]] = []
    errs: List[Dict[str, str]] = []
    for uid in uids:
        uid = str(uid or "").strip()
        if not uid:
            continue
        lp = ""
        try:
            lp = multidisk.path_override(uid)
        except Exception:  # noqa: BLE001
            lp = ""
        if not lp:
            ent = _DOWNLOADED_REGISTRY.get(uid) or {}
            lp = str(ent.get("local_path") or "")
        if not lp and idx is not None:
            try:
                row = idx.find_file(unique_id=uid) or {}
                lp = str(row.get("local_path") or "")
            except Exception:  # noqa: BLE001
                lp = ""
        if not lp:
            errs.append({"uid": uid, "message": "找不到该文件的本地记录"})
            continue
        if not os.path.isfile(lp):
            errs.append({"uid": uid, "message": "源文件不存在"})
            continue
        items.append((uid, lp))
    return items, errs


def start(uids: List[str], dst_root: str) -> Tuple[bool, Dict[str, Any], int]:
    """启动迁移后台任务（全局串行，后台线程跑，不占请求线程）。
    返回 (ok, payload, http_code)：202 已启动；409 已有搬迁任务进行中；400 参数/目标盘不合法。"""
    from services import multidisk
    if is_running():
        return False, {"ok": False, "message": "已有搬迁任务进行中"}, 409
    norm = os.path.normpath(str(dst_root or ""))
    if norm not in [os.path.normpath(r) for r in multidisk.disk_roots()]:
        return False, {"ok": False, "message": "目标盘不在已配置的数据盘内"}, 400
    items, errs = _resolve_uids([str(u) for u in (uids or [])])
    if not items:
        return False, {"ok": False,
                       "message": errs[0]["message"] if errs else "找不到可迁移的文件"}, 400
    res = multidisk.start_migration(items, norm)
    if not res.get("ok"):
        code = 409 if res.get("busy") else 400
        return False, {"ok": False, "message": res.get("message") or "迁移启动失败"}, code
    log.info("跨盘迁移任务已启动 job=%s 文件数=%d 目标盘=%s", res.get("jobId"), len(items), norm)
    return True, {"ok": True, "jobId": res.get("jobId"), "total": len(items),
                  "rejected": errs}, 202
