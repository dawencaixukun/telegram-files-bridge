# -*- coding: utf-8 -*-
"""services/multidisk.py — 多盘本地管理（spec-storage-mode §7）

数据盘来源：环境变量 TG_DATA_DIRS（逗号分隔多路径）；未设置时回退单盘
[TG_DATA_DIR]。口径：
- 满盘保护：任何一块盘触高水位只暂停+告警，绝不自动删用户文件。
- 新文件默认落「剩余空间最多」的盘；可手动指定（记住上次选择）。
- 手动迁移：复制 → 校验大小一致 → 删源；失败整笔回滚，不碰源文件。
"""
from __future__ import annotations

import os
import shutil
import time
from typing import Any, Dict, List, Optional

HIGH_WATER = 0.90   # 水位：>=90% 视为快满（暂停+告警）
WARN_WATER = 0.80   # 预警：>=80% 出黄条

_LAST_CHOICE_FILE = ".disk_choice.json"


def _state_path() -> str:
    from core import paths
    return paths.state(_LAST_CHOICE_FILE)


def disk_roots() -> List[str]:
    """配置的数据盘根目录列表（TG_DATA_DIRS 优先，去重保序）。"""
    raw = os.environ.get("TG_DATA_DIRS", "").strip()
    roots = [p.strip() for p in raw.split(",") if p.strip()] if raw else []
    if not roots:
        roots = [os.environ.get("TG_DATA_DIR", "/root/tg-files/app-data")]
    seen, out = set(), []
    for r in roots:
        n = os.path.normpath(r)
        if n not in seen:
            seen.add(n)
            out.append(n)
    return out


def _stat(root: str) -> Dict[str, Any]:
    try:
        if hasattr(os, "statvfs"):
            st = os.statvfs(root)
            total = st.f_frsize * st.f_blocks
            free = st.f_frsize * st.f_bavail
        else:  # Windows 开发/测试机回退
            du = shutil.disk_usage(root)
            total, free = du.total, du.free
        used = max(0, total - free)
        pct = round(used / total, 4) if total else 0.0
        return {"total": total, "used": used, "free": free, "usedPct": pct}
    except OSError:
        return {"total": 0, "used": 0, "free": 0, "usedPct": 0.0}


def disk_list() -> List[Dict[str, Any]]:
    """逐盘容量（每盘各自 100% 口径，验收 12a）。"""
    out = []
    for r in disk_roots():
        s = _stat(r)
        out.append({
            "path": r,
            "exists": os.path.isdir(r),
            **s,
            "state": ("full" if s["usedPct"] >= HIGH_WATER else
                      "warn" if s["usedPct"] >= WARN_WATER else "ok"),
        })
    return out


def disk_summary() -> Dict[str, Any]:
    """合计视图（磁盘条默认显示合计，可展开逐盘）。"""
    disks = disk_list()
    total = sum(d["total"] for d in disks)
    free = sum(d["free"] for d in disks)
    used = max(0, total - free)
    return {
        "disks": disks,
        "total": total,
        "used": used,
        "free": free,
        "usedPct": round(used / total, 4) if total else 0.0,
        "anyFull": any(d["state"] == "full" for d in disks),
        "anyWarn": any(d["state"] in ("warn", "full") for d in disks),
    }


def pick_disk(preferred: Optional[str] = None) -> str:
    """落盘选盘：手动指定（且存在）优先；否则剩余最多的盘。"""
    disks = disk_list()
    if preferred:
        n = os.path.normpath(preferred)
        for d in disks:
            if os.path.normpath(d["path"]) == n and d["exists"]:
                return d["path"]
    cands = [d for d in disks if d["exists"]] or disks
    return max(cands, key=lambda d: d["free"])["path"]


def load_last_choice() -> str:
    try:
        import json
        with open(_state_path(), encoding="utf-8") as f:
            return str(json.load(f).get("disk") or "")
    except Exception:
        return ""


def save_last_choice(path: str) -> None:
    try:
        import json
        p = _state_path()
        os.makedirs(os.path.dirname(p), exist_ok=True)
        tmp = p + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({"disk": os.path.normpath(path), "at": int(time.time())}, f)
        os.replace(tmp, p)
    except Exception:
        pass


def high_water_disks() -> List[Dict[str, Any]]:
    """触高水位的盘（满盘只暂停+告警，绝不删文件）。"""
    return [d for d in disk_list() if d["state"] == "full"]


def migrate_file(src: str, dst_root: str) -> Dict[str, Any]:
    """把 src 搬到 dst_root 下同名文件：复制→校验大小→删源；失败回滚。
    返回 {ok, dst?, error?}；失败时源文件保持原样。"""
    src = os.path.normpath(src)
    dst_root = os.path.normpath(dst_root)
    if not os.path.isfile(src):
        return {"ok": False, "error": "源文件不存在"}
    if not os.path.isdir(dst_root):
        return {"ok": False, "error": "目标盘不存在"}
    dst = os.path.join(dst_root, os.path.basename(src))
    if os.path.exists(dst):
        return {"ok": False, "error": "目标盘已有同名文件"}
    try:
        src_size = os.path.getsize(src)
        tmp = dst + ".migrating"
        shutil.copy2(src, tmp)
        if os.path.getsize(tmp) != src_size:
            raise IOError("大小校验不一致")
        os.replace(tmp, dst)
        os.remove(src)
        return {"ok": True, "dst": dst}
    except Exception as e:  # noqa: BLE001
        for p in (dst, dst + ".migrating"):
            try:
                if os.path.exists(p):
                    os.remove(p)
            except OSError:
                pass
        return {"ok": False, "error": str(e)}
