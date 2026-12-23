# -*- coding: utf-8 -*-
"""
services/backup_service.py — 部署备份轮转
==========================================
部署前备份 app-pre-*.tar.gz 只保留最新一份，启动时自动清除旧的。
"""
import os
import time
from typing import Any, Dict, List, Optional, Tuple

from core import paths
from core.logging import log


# ---------------------------------------------------------------------------
# 部署备份轮转：app-pre-*.tar.gz 只留最新一份
# ---------------------------------------------------------------------------
_DEPLOY_BACKUP_KEEP = 1


def deploy_backup_dir() -> str:
    """部署备份目录：TG_BACKUP_DIR 优先，默认数据目录同级 backups/。"""
    env_dir = str(os.environ.get("TG_BACKUP_DIR") or "").strip()
    if env_dir:
        return env_dir
    return os.path.join(os.path.dirname(os.path.abspath(paths.root())), "backups")


def _deploy_backup_files(dest_dir: str) -> List[Tuple[float, int, str]]:
    files = []
    try:
        names = os.listdir(dest_dir)
    except OSError:
        return files
    for f in names:
        if f.startswith("app-pre-") and f.endswith(".tar.gz"):
            full = os.path.join(dest_dir, f)
            if os.path.isfile(full):
                try:
                    files.append((os.path.getmtime(full), os.path.getsize(full), full))
                except OSError:
                    continue
    files.sort(key=lambda x: x[0], reverse=True)
    return files


def rotate_deploy_backups(dest_dir: Optional[str] = None,
                          keep: int = _DEPLOY_BACKUP_KEEP) -> Dict[str, Any]:
    """部署备份只保留最新 keep 份，其余删除。只碰 app-pre-*.tar.gz，
    其他命名（thumbfix-* 目录等）一律不动。目录不存在不报错。"""
    dest = dest_dir or deploy_backup_dir()
    result: Dict[str, Any] = {"dir": dest, "kept": [], "removed": [], "freedBytes": 0}
    if not os.path.isdir(dest):
        return result
    files = _deploy_backup_files(dest)
    result["kept"] = [os.path.basename(p) for _, _, p in files[:keep]]
    for _, sz, path in files[keep:]:
        try:
            os.remove(path)
            result["removed"].append(os.path.basename(path))
            result["freedBytes"] += sz
            log.info("备份轮转：已删除旧部署备份 %s（%.1f MB，只留最新 %d 份）",
                     path, sz / (1 << 20), keep)
        except OSError as e:
            log.warning("备份轮转删除失败 %s: %s", path, e)
    if result["removed"]:
        log.info("备份轮转完成：%s 保留 %s，删除 %d 份释放 %.1f MB",
                 dest, result["kept"], len(result["removed"]),
                 result["freedBytes"] / (1 << 20))
    return result


def backup_rotation_status() -> Dict[str, Any]:
    """供 doctor/设置页展示：备份目录占用与保留策略。"""
    dest = deploy_backup_dir()
    files = _deploy_backup_files(dest) if os.path.isdir(dest) else []
    return {
        "dir": dest,
        "deployBackupCount": len(files),
        "deployBackupBytes": sum(sz for _, sz, _ in files),
        "deployBackupKeep": _DEPLOY_BACKUP_KEEP,
        "policy": f"部署备份只留最新 {_DEPLOY_BACKUP_KEEP} 份，旧的自动清除",
    }
