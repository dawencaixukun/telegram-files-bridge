# -*- coding: utf-8 -*-
"""services/multidisk.py — 多盘本地管理（spec-storage-mode §7 v0.2）

口径（以 docs/spec-storage-mode.md §7 为准）：
- 数据盘来源：TG_DATA_DIRS（逗号分隔）；未设置 → 回退 TG_DATA_DIR（单盘）。
- 同一文件系统（st_dev 相同）下的多个目录合并成一块盘，保留最外层路径。
- 阈值只读现有配置：diskLowWatermarkPercent / diskHighWatermarkPercent / diskWatermarkGB。
- 新文件落盘选盘：手动指定 → 上次选择 → 剩余最多；目标盘容量预检（大小 + max(1GB, diskWatermarkGB)）。
- 迁移：相对数据盘根的同一相对目录 → 临时名 .tgb-migrating → 校验大小 → 正式名
  → 先改台账 localPath → 再删源；任何一步失败都回滚（目标盘无残留、台账不动、源文件原封不动）。
- 迁移在后台线程跑、全局串行，状态经 migration_status() 轮询；崩溃后 recover_migrations() 自愈。
- 满盘保护：某块盘 full 就退出候选；任何情况下不删除用户文件。
"""
from __future__ import annotations

import json
import os
import shutil
import threading
import time
import uuid
from typing import Any, Dict, List, Optional, Tuple

MIGRATING_SUFFIX = ".tgb-migrating"
_LAST_CHOICE_FILE = ".disk_choice.json"
_LOCAL_PATHS_FILE = ".local_paths.json"
_JOURNAL_FILE = ".migration_journal.json"
_LOST_FILE = ".migration_lost.json"
_MARGIN_MIN = 1024 ** 3  # 1GB 安全余量下限
_COPY_CHUNK = 1024 * 1024  # 迁移复制块大小（1MiB，进度按块刷新）

_LOCK = threading.RLock()
_PATH_OVERRIDES: Optional[Dict[str, Dict[str, Any]]] = None
_JOB: Optional[Dict[str, Any]] = None
_JOB_THREAD: Optional[threading.Thread] = None


# ---------------------------------------------------------------------------
# 配置读取
# ---------------------------------------------------------------------------
def thresholds() -> Dict[str, float]:
    """读现有磁盘水位配置（core/state.py 的 _ARCHIVE_CONFIG），不立新常量。"""
    try:
        from core.state import _ARCHIVE_CONFIG
        return {
            "lowPct": float(_ARCHIVE_CONFIG.get("diskLowWatermarkPercent", 75.0)) / 100.0,
            "highPct": float(_ARCHIVE_CONFIG.get("diskHighWatermarkPercent", 85.0)) / 100.0,
            "waterGB": float(_ARCHIVE_CONFIG.get("diskWatermarkGB", 5.0)),
        }
    except Exception:
        return {"lowPct": 0.75, "highPct": 0.85, "waterGB": 5.0}


def _margin_bytes() -> int:
    return max(_MARGIN_MIN, int(thresholds()["waterGB"] * (1024 ** 3)))


# ---------------------------------------------------------------------------
# 盘识别（§7.2）
# ---------------------------------------------------------------------------
def _ui_roots() -> List[str]:
    """界面/初始化选定的数据盘根（spec §10.5 最高优先级）→ 容器内落盘路径。"""
    try:
        from core.state import ui_data_dirs
        items = ui_data_dirs()
    except Exception:  # noqa: BLE001
        return []
    if not items:
        return []
    try:
        from services.volumes import container_for_display
    except Exception:  # noqa: BLE001
        container_for_display = None  # type: ignore
    out: List[str] = []
    for it in items:
        p = str(it.get("path") or "").strip()
        if not p:
            continue
        c = p
        if container_for_display is not None:
            try:
                c = container_for_display(p) or p
            except Exception:  # noqa: BLE001
                c = p
        c = os.path.normpath(c)
        if c not in out:
            out.append(c)
    return out


def local_data_roots() -> List[str]:
    """数据盘根的唯一直读入口（spec §10.5），优先级：
    ① 界面/初始化选的盘根（.ui_config.json data_dirs）→ ② 环境变量 TG_DATA_DIRS
    → ③ 单盘现状 TG_DATA_DIR（/data）。返回容器内落盘路径。"""
    ui = _ui_roots()
    if ui:
        return ui
    raw = os.environ.get("TG_DATA_DIRS", "").strip()
    roots = [os.path.normpath(p.strip()) for p in raw.split(",") if p.strip()] if raw else []
    if roots:
        return roots
    env = os.environ.get("TG_DATA_DIR", "").strip()
    if env:
        return [os.path.normpath(env)]
    from core import paths as _paths
    return [os.path.normpath(_paths.root())]


def _raw_roots() -> List[str]:
    return local_data_roots()


def _dev_of(path: str) -> Optional[int]:
    """路径所在文件系统的 st_dev；目录不存在时沿父目录往上找。"""
    p = path
    while True:
        try:
            return os.stat(p).st_dev
        except OSError:
            parent = os.path.dirname(p)
            if parent == p:
                return None
            p = parent


def _under(path: str, base: str) -> bool:
    """path 是否等于 base 或位于 base 之下（跨平台分隔符容错）。"""
    try:
        np_ = os.path.normpath(path)
        nb = os.path.normpath(base)
        if np_ == nb:
            return True
        if np_.startswith(nb.rstrip("/\\") + os.sep):
            return True
        return np_.replace("\\", "/").startswith(nb.replace("\\", "/").rstrip("/") + "/")
    except Exception:
        return False


def disk_roots() -> List[str]:
    """数据盘根列表：去重 + 同一 st_dev 合并成一块盘（取最外层路径，即最短的那条）。"""
    seen_dev: Dict[int, str] = {}
    out: List[str] = []
    for r in _raw_roots():
        dev = _dev_of(r)
        if dev is None:
            if r not in out:
                out.append(r)
            continue
        if dev in seen_dev:
            # 同一挂载点：保留最外层（路径更短的）那个
            prev = seen_dev[dev]
            if len(r) < len(prev):
                out[out.index(prev)] = r
                seen_dev[dev] = r
            continue
        seen_dev[dev] = r
        out.append(r)
    return out


def _mount_of(path: str) -> str:
    """该路径所在挂载点（解析 /proc/self/mountinfo 最长前缀，失败回退 /）。"""
    best = "/"
    try:
        with open("/proc/self/mountinfo", encoding="utf-8") as f:
            for line in f:
                parts = line.split()
                if len(parts) < 5:
                    continue
                mp = parts[4].replace("\\040", " ")
                if (path == mp or path.startswith(mp.rstrip("/") + "/")) and len(mp) >= len(best):
                    best = mp
    except OSError:
        pass
    return best


def _disk_name(path: str, mount: str) -> str:
    """短名：挂载点最后一段（/vol1 → vol1）；挂在 / 上回退路径最后一段。"""
    if mount and mount != "/":
        return os.path.basename(mount.rstrip("/")) or mount
    return os.path.basename(path.rstrip("/\\")) or path


def _free_bytes(path: str) -> int:
    """路径所在文件系统的可用字节数（目录不存在时沿父目录往上找）。"""
    p = path
    while p:
        try:
            if hasattr(os, "statvfs"):
                st = os.statvfs(p)
                return int(st.f_frsize * st.f_bavail)
            return int(shutil.disk_usage(p).free)
        except OSError:
            parent = os.path.dirname(p)
            if parent == p:
                break
            p = parent
    return 0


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


def _state_of(exists: bool, used_pct: float, free: int, th: Dict[str, float]) -> str:
    if not exists:
        return "missing"
    if used_pct >= th["highPct"] or free < th["waterGB"] * (1024 ** 3):
        return "full"
    if used_pct >= th["lowPct"]:
        return "warn"
    return "ok"


def disk_list() -> List[Dict[str, Any]]:
    """逐盘容量（每盘各自 100% 口径，§7.3）。"""
    th = thresholds()
    out = []
    for r in disk_roots():
        exists = os.path.isdir(r)
        s = _stat(r) if exists else {"total": 0, "used": 0, "free": 0, "usedPct": 0.0}
        mount = _mount_of(r) if exists else ""
        out.append({
            "path": r,
            "name": _disk_name(r, mount),
            "mount": mount,
            "exists": exists,
            **s,
            "state": _state_of(exists, s["usedPct"], s["free"], th),
        })
    return out


def disk_configured() -> bool:
    """是否显式配置了多盘：界面选了数据盘根（spec §10.5）或 TG_DATA_DIRS 非空。"""
    if _ui_roots():
        return True
    return bool(os.environ.get("TG_DATA_DIRS", "").strip())


def _usable(d: Dict[str, Any], need: int) -> bool:
    return bool(d.get("exists")) and d.get("state") != "full" and int(d.get("free") or 0) >= need


def any_disk_accepting(need_bytes: int = 0) -> bool:
    """是否至少有一块盘还能接新文件（未满 且 剩余 >= 文件大小 + 安全余量）。"""
    need = max(0, int(need_bytes)) + _margin_bytes()
    return any(_usable(d, need) for d in disk_list())


def disk_summary() -> Dict[str, Any]:
    """合计视图（默认合计，可展开逐盘）。"""
    disks = disk_list()
    live = [d for d in disks if d["exists"]]
    total = sum(d["total"] for d in live)
    free = sum(d["free"] for d in live)
    used = max(0, total - free)
    th = thresholds()
    need = _margin_bytes()
    accepting = any(_usable(d, need) for d in live)
    return {
        "configured": disk_configured(),
        "disks": disks,
        "total": total,
        "used": used,
        "free": free,
        "usedPct": round(used / total, 4) if total else 0.0,
        "anyFull": any(d["state"] == "full" for d in disks),
        "anyWarn": any(d["state"] in ("warn", "full") for d in disks),
        "accepting": accepting,
        "allFull": bool(live) and not accepting,
        "lowPct": th["lowPct"],
        "highPct": th["highPct"],
        "waterGB": th["waterGB"],
    }


def full_disks() -> List[Dict[str, Any]]:
    return [d for d in disk_list() if d["state"] == "full"]


def high_water_disks() -> List[Dict[str, Any]]:  # 兼容旧名
    return full_disks()


# ---------------------------------------------------------------------------
# 选盘（§7.4）
# ---------------------------------------------------------------------------
def pick_disk(need_bytes: int = 0, preferred: Optional[str] = None,
              use_last_choice: bool = True) -> Optional[str]:
    """选盘：① 手动指定 → ② 记住的上次选择 → ③ 剩余最多；
    排除 missing 与 full；要求 free >= need + max(1GB, diskWatermarkGB)。
    全部不够放 → 返回 None（调用方应暂停任务并提示「盘不够了」）。"""
    disks = disk_list()
    need = max(0, int(need_bytes)) + _margin_bytes()

    def norm(p: str) -> str:
        return os.path.normpath(p) if p else ""

    if preferred:
        np_ = norm(preferred)
        for d in disks:
            if norm(d["path"]) == np_ and _usable(d, need):
                return d["path"]
    if use_last_choice:
        last = norm(load_last_choice())
        if last:
            for d in disks:
                if norm(d["path"]) == last and _usable(d, need):
                    return d["path"]
    cands = [d for d in disks if _usable(d, need)]
    if not cands:
        return None
    return max(cands, key=lambda d: d["free"])["path"]


def _choice_file() -> str:
    from core import paths
    return paths.state(_LAST_CHOICE_FILE)


def load_last_choice() -> str:
    try:
        with open(_choice_file(), encoding="utf-8") as f:
            return str(json.load(f).get("disk") or "")
    except Exception:
        return ""


def save_last_choice(path: str) -> None:
    """落盘「上次选择」。空串 = 选回「自动」→ 清空预选（§7.4.3）。"""
    try:
        p = _choice_file()
        os.makedirs(os.path.dirname(p), exist_ok=True)
        tmp = p + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({"disk": os.path.normpath(path) if path else "", "at": int(time.time())}, f)
        os.replace(tmp, p)
    except Exception:
        pass


# ---------------------------------------------------------------------------
# 落盘基准目录（§7.4）
# ---------------------------------------------------------------------------
def _rel_for(default_root: str) -> str:
    """default_root 相对「数据盘根」或「应用数据根 TG_DATA_DIR」的相对子路径。

    例：TG_DATA_DIR=/data、TG_DOWNLOAD_DIR=/data/downloads/tg → 'downloads/tg'；
    默认目录本身就在某块数据盘里 → 相对该盘的子路径。
    """
    dr = os.path.normpath(default_root)
    bases: List[str] = [os.path.normpath(r) for r in disk_roots()]
    try:
        from core import paths as _paths
        app_root = os.path.normpath(_paths.root())
        if app_root:
            bases.append(app_root)
    except Exception:
        pass
    best = None
    for b in bases:
        if b and _under(dr, b) and (best is None or len(b) > len(best)):
            best = b
    if not best:
        return ""
    rel = os.path.relpath(dr, best)
    return "" if rel in (".", "") else os.path.normpath(rel)


def pick_download_base(default_root: str, need_bytes: int = 0,
                       preferred: Optional[str] = None) -> Optional[str]:
    """多盘下给下载选一块盘的落盘基准目录；单盘/未配置 → 原样返回 default_root。
    所有盘都放不下 → None（调用方暂停并提示「盘不够了」）。"""
    if not disk_configured():
        return default_root
    try:
        picked = pick_disk(need_bytes, preferred)
        if not picked:
            return None
        rel = _rel_for(default_root)
        return os.path.join(picked, rel) if rel else picked
    except Exception:
        return default_root


def active_downloads_dir() -> str:
    """当前生效的下载落盘根（<数据根>/downloads/tg），每次调用现算 —— 界面选盘保存即生效。

    · 界面选了盘根（data_dirs）或配了 TG_DATA_DIRS → 按多盘选盘落到 <盘根>/downloads/tg；
    · 都没配 → 原样返回 TG_DOWNLOAD_DIR / paths.downloads()（单盘现状）。
    注意：程序自身状态（state/secrets/索引）仍在 APP_ROOT_DIR（/data），不跟着搬。
    """
    try:
        from core import paths as _paths
        default = os.environ.get("TG_DOWNLOAD_DIR") or _paths.downloads()
    except Exception:  # noqa: BLE001
        default = os.environ.get("TG_DOWNLOAD_DIR", "")
    if not disk_configured():
        return default
    try:
        got = pick_download_base(default, 0)
        if got:
            return got
    except Exception:  # noqa: BLE001
        pass
    return default


def download_base_for(default_root: str, need_bytes: int = 0,
                      preferred: Optional[str] = None) -> str:
    """兜底版：选不到盘时原样返回 default_root（兼容旧调用方）。"""
    if not disk_configured():
        return default_root
    try:
        if preferred is None:
            preferred = load_last_choice() or None
        got = pick_download_base(default_root, need_bytes, preferred)
        return got if got else default_root
    except Exception:
        return default_root


# ---------------------------------------------------------------------------
# 台账 localPath 覆盖账（迁移后按 uid 指向新路径；跨后端通用、重启不丢）
# ---------------------------------------------------------------------------
def _local_paths_file() -> str:
    from core import paths
    return paths.state(_LOCAL_PATHS_FILE)


def _load_overrides() -> Dict[str, Dict[str, Any]]:
    global _PATH_OVERRIDES
    with _LOCK:
        if _PATH_OVERRIDES is None:
            try:
                with open(_local_paths_file(), encoding="utf-8") as f:
                    d = json.load(f)
                items = d.get("items") if isinstance(d, dict) else {}
                _PATH_OVERRIDES = {str(k): v for k, v in (items or {}).items() if isinstance(v, dict)}
            except Exception:
                _PATH_OVERRIDES = {}
        return _PATH_OVERRIDES


def _save_overrides() -> bool:
    with _LOCK:
        items = _load_overrides()
        try:
            p = _local_paths_file()
            os.makedirs(os.path.dirname(p), exist_ok=True)
            tmp = p + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump({"items": items}, f, ensure_ascii=False)
            os.replace(tmp, p)
            return True
        except Exception:
            return False


def path_override(uid: str) -> str:
    uid = str(uid or "").strip()
    if not uid:
        return ""
    ent = _load_overrides().get(uid) or {}
    return str(ent.get("path") or "")


def effective_local_path(uid: Any, raw: str = "") -> str:
    """台账里迁移过的新路径优先；没有覆盖账就用原值。"""
    got = path_override(str(uid or ""))
    return got or str(raw or "")


def set_path_override(uid: str, new_path: str, old_path: str = "") -> bool:
    uid = str(uid or "").strip()
    if not uid:
        return False
    with _LOCK:
        items = _load_overrides()
        if new_path:
            items[uid] = {"path": os.path.normpath(new_path), "old": str(old_path or ""),
                          "at": int(time.time())}
        else:
            items.pop(uid, None)
        return _save_overrides()


def clear_path_override(uid: str) -> bool:
    return set_path_override(uid, "")


def _reset_overrides_cache_for_tests() -> None:
    global _PATH_OVERRIDES
    with _LOCK:
        _PATH_OVERRIDES = None


# ---------------------------------------------------------------------------
# 文件丢失告警（§7.5.4：两边都没有 → 挂「文件丢失」，不删记录）
# ---------------------------------------------------------------------------
def _lost_file() -> str:
    from core import paths
    return paths.state(_LOST_FILE)


def lost_files() -> Dict[str, Dict[str, Any]]:
    try:
        with open(_lost_file(), encoding="utf-8") as f:
            d = json.load(f)
        items = d.get("items") if isinstance(d, dict) else {}
        return items if isinstance(items, dict) else {}
    except Exception:
        return {}


def is_lost(uid: Any) -> bool:
    return str(uid or "") in lost_files()


def _save_lost(items: Dict[str, Any]) -> None:
    """原子写丢失台账（走 core.state_io.save_json：唯一 tmp + fsync + os.replace）。"""
    from core.state_io import save_json
    save_json(_lost_file(), {"items": items})


def mark_lost(uid: str, filename: str = "", path: str = "") -> None:
    uid = str(uid or "").strip()
    if not uid:
        return
    # 读-改-写整文件须串行：_LOCK 与迁移线程共用同一把已模块级锁（RLock 允许嵌套）。
    with _LOCK:
        items = lost_files()
        items[uid] = {"filename": str(filename or ""), "path": str(path or ""), "at": int(time.time())}
        try:
            _save_lost(items)
        except Exception:
            pass


def clear_lost(uid: str) -> None:
    uid = str(uid or "").strip()
    if not uid:
        return
    with _LOCK:
        items = lost_files()
        if items.pop(uid, None) is not None:
            try:
                _save_lost(items)  # 原子替换：读者永不见半截 JSON
            except Exception:
                pass


# ---------------------------------------------------------------------------
# 迁移（§7.5）
# ---------------------------------------------------------------------------
def _owner_root(src: str):
    """源文件属于哪个数据盘（返回盘根），取最长前缀。"""
    best = None
    for r in disk_roots():
        nr = os.path.normpath(r)
        if _under(src, nr):
            if best is None or len(nr) > len(best):
                best = nr
    return best


def migrate_target(src: str, dst_root: str):
    """计算迁移目标路径（保持相对数据盘根的目录结构）；冲突/不在盘内 -> {ok: False}。"""
    src = os.path.normpath(src)
    dst_root = os.path.normpath(dst_root)
    if dst_root not in [os.path.normpath(r) for r in disk_roots()]:
        return {"ok": False, "error": "目标盘不在已配置的数据盘内"}
    if not os.path.isfile(src):
        return {"ok": False, "error": "源文件不存在"}
    owner = _owner_root(src)
    if not owner:
        return {"ok": False, "error": "该文件不在已配置的数据盘内"}
    if os.path.normpath(owner) == dst_root:
        return {"ok": False, "error": "目标盘与源盘相同"}
    rel = os.path.relpath(src, owner)
    dst = os.path.join(dst_root, rel)
    if os.path.exists(dst):
        return {"ok": False, "error": "目标盘已有同名文件"}
    return {"ok": True, "dst": dst, "rel": rel}


def _copy_progress(src: str, tmp: str, job: Optional[Dict[str, Any]] = None,
                   size: Optional[int] = None) -> int:
    size = int(size if size is not None else os.path.getsize(src))
    done = 0
    with open(src, "rb") as fsrc, open(tmp, "wb") as fdst:
        while True:
            buf = fsrc.read(_COPY_CHUNK)
            if not buf:
                break
            fdst.write(buf)
            done += len(buf)
            if job is not None:
                job["bytesDone"] = int(job.get("_bytesBase") or 0) + done
                job["currentBytes"] = done
                job["currentTotal"] = size
                tot = int(job.get("bytesTotal") or 0)
                if tot > 0:
                    job["percent"] = min(99, int(job["bytesDone"] * 100 / tot))
    try:
        shutil.copystat(src, tmp)
    except OSError:
        pass
    return done


def migrate_copy(src: str, dst_root: str):
    """第 1 步：复制到 <dst>.tgb-migrating 并校验大小，改正式名。
    返回 {ok, dst, src} 或 {ok: False, error}（失败已清残留、源文件不动）。"""
    t = migrate_target(src, dst_root)
    if not t["ok"]:
        return t
    src = os.path.normpath(src)
    dst = t["dst"]
    tmp = dst + MIGRATING_SUFFIX
    try:
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        src_size = os.path.getsize(src)
        if _free_bytes(os.path.dirname(dst)) < src_size + _margin_bytes():
            raise IOError("目标盘空间不足")
        _copy_progress(src, tmp, None, src_size)
        if os.path.getsize(tmp) != src_size:
            raise IOError("大小校验不一致")
        os.replace(tmp, dst)
        return {"ok": True, "src": src, "dst": dst}
    except Exception as e:
        try:
            if os.path.exists(tmp):
                os.remove(tmp)
        except OSError:
            pass
        return {"ok": False, "error": str(e)}


def migrate_finish(src: str, dst: str):
    """第 3 步（台账已改成功后）：删源文件。"""
    try:
        os.remove(src)
        return {"ok": True}
    except OSError as e:
        return {"ok": False, "error": str(e)}


def migrate_file(src: str, dst_root: str):
    """便捷一步式（无台账场景/测试用）：复制校验 -> 删源；失败回滚。"""
    r = migrate_copy(src, dst_root)
    if not r["ok"]:
        return r
    if not migrate_finish(r["src"], r["dst"])["ok"]:
        try:
            os.remove(r["dst"])
        except OSError:
            pass
        return {"ok": False, "error": "删除源文件失败，已回滚"}
    return {"ok": True, "dst": r["dst"]}


def cleanup_migrating(*roots: str) -> int:
    """崩溃自愈：清理残留 *.tgb-migrating（§7.5.4）。"""
    n = 0
    for root in (roots or tuple(disk_roots())):
        if not os.path.isdir(root):
            continue
        for dirpath, _dirs, files in os.walk(root):
            for f in files:
                if f.endswith(MIGRATING_SUFFIX):
                    try:
                        os.remove(os.path.join(dirpath, f))
                        n += 1
                    except OSError:
                        pass
    return n


# ---------------------------------------------------------------------------
# 迁移台账回写（先改台账 → 再删源）
# ---------------------------------------------------------------------------
def _update_ledger_local_path(uid: str, old_path: str, new_path: str) -> None:
    """把台账里该 uid 的 localPath 从 old_path 改为 new_path（失败抛出）。"""
    ok = set_path_override(uid, new_path, old_path)
    if not ok:
        raise IOError("台账写入失败")
    # ① 已下载台账（.downloaded_registry.json）
    try:
        from core.state import _DOWNLOADED_REGISTRY, _downloaded_registry_save
        ent = _DOWNLOADED_REGISTRY.get(uid)
        if isinstance(ent, dict):
            ent["local_path"] = new_path
            _downloaded_registry_save()
        else:
            import sys as _sys
            sm = _sys.modules.get("core.state")
            put = getattr(sm, "_downloaded_registry_put", None) if sm else None
            if callable(put):
                if put(uid, local_path=new_path):
                    _downloaded_registry_save()
    except Exception:
        pass
    # ② 归档任务台账（local_path 跟着改；云端 remote_path 不动）
    try:
        from core.state import _ARCHIVE_JOBS
        old_n = os.path.normpath(old_path)
        dirty = False
        for j in _ARCHIVE_JOBS.values():
            lp = str(j.get("local_path") or "")
            if not lp:
                continue
            if str(j.get("unique_id") or "") == uid or os.path.normpath(lp) == old_n:
                j["local_path"] = new_path
                dirty = True
        if dirty:
            from services.archive_service import _archive_save
            _archive_save()
    except Exception:
        pass
    # ③ m3u8 任务 output_path
    try:
        from services import m3u8_service as _m3u8
        old_n = os.path.normpath(old_path)
        dirty = False
        for t in (getattr(_m3u8, "_M3U8_TASKS", {}) or {}).values():
            op = str(t.get("output_path") or "")
            if op and os.path.normpath(op) == old_n:
                t["output_path"] = new_path
                dirty = True
        save = getattr(_m3u8, "_m3u8_tasks_save", None)
        if dirty and callable(save):
            save()
    except Exception:
        pass
    # ④ 后端索引（kurigram index.db 的 files/downloads.local_path）：有就改；
    #    没有（TDLib）也不影响 —— 覆盖账 + 已下载台账已生效，读取路径一律经覆盖账。
    try:
        from core.backend import BACKEND
        impl = getattr(BACKEND, "_impl", None)
        upd = getattr(impl, "update_local_path", None)
        done = bool(upd(uid, new_path)) if callable(upd) else False
        if not done:
            idx = getattr(BACKEND, "index", None)
            if idx is not None:
                row = idx.find_file(unique_id=uid)
                if row:
                    rid = int(row["id"])
                    idx.set_download_state(
                        rid, str(row.get("download_status") or "completed"),
                        local_path=new_path)
                    try:
                        idx.set_download_task(rid, local_path=new_path)
                    except Exception:
                        pass
    except Exception:
        pass


def _rollback_ledger(uid: str, prev_override: str, old_path: str) -> None:
    """删源失败时把台账退回迁移前（覆盖账 / 已下载台账 / 后端索引）。"""
    try:
        if prev_override:
            set_path_override(uid, prev_override, old_path)
            target = prev_override
        else:
            clear_path_override(uid)
            target = old_path
        try:
            from core.state import _DOWNLOADED_REGISTRY, _downloaded_registry_save
            ent = _DOWNLOADED_REGISTRY.get(uid)
            if isinstance(ent, dict) and ent.get("local_path"):
                ent["local_path"] = target
                _downloaded_registry_save()
        except Exception:
            pass
        try:
            from core.backend import BACKEND
            impl = getattr(BACKEND, "_impl", None)
            upd = getattr(impl, "update_local_path", None)
            if callable(upd):
                upd(uid, target)
        except Exception:
            pass
        try:
            from core.state import _ARCHIVE_JOBS
            old_n = os.path.normpath(old_path)
            for j in _ARCHIVE_JOBS.values():
                lp = str(j.get("local_path") or "")
                if lp and (str(j.get("unique_id") or "") == uid or os.path.normpath(lp) == old_n):
                    j["local_path"] = target
        except Exception:
            pass
    except Exception:
        pass


# ---------------------------------------------------------------------------
# 迁移日志（崩溃自愈用）
# ---------------------------------------------------------------------------
def _journal_file() -> str:
    from core import paths
    return paths.state(_JOURNAL_FILE)


def _write_journal(rec: Dict[str, Any]) -> None:
    try:
        p = _journal_file()
        os.makedirs(os.path.dirname(p), exist_ok=True)
        tmp = p + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(rec, f, ensure_ascii=False)
        os.replace(tmp, p)
    except Exception:
        pass


def _read_journal() -> Optional[Dict[str, Any]]:
    try:
        with open(_journal_file(), encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, dict) and d.get("uid") else None
    except Exception:
        return None


def _clear_journal() -> None:
    try:
        p = _journal_file()
        if os.path.exists(p):
            os.remove(p)
    except OSError:
        pass


# ---------------------------------------------------------------------------
# 后台迁移任务（全局串行 + 进度）
# ---------------------------------------------------------------------------
def migration_active() -> bool:
    with _LOCK:
        return bool(_JOB and _JOB.get("running"))


def migrating_uids() -> set:
    with _LOCK:
        if not _JOB or not _JOB.get("running"):
            return set()
        return set(_JOB.get("_uids") or [])


def is_migrating(uid: Any) -> bool:
    return str(uid or "") in migrating_uids()


def migration_status() -> Dict[str, Any]:
    with _LOCK:
        if not _JOB:
            return {"running": False, "done": 0, "total": 0, "current": "", "error": None,
                    "jobId": "", "percent": 0, "ok": False, "results": [], "finished": True}
        j = _JOB
        return {
            "running": bool(j.get("running")),
            "done": int(j.get("done") or 0),
            "total": int(j.get("total") or 0),
            "current": str(j.get("current") or ""),
            "currentUid": str(j.get("currentUid") or ""),
            "error": str(j.get("error") or "") or None,
            "jobId": str(j.get("jobId") or ""),
            "percent": int(j.get("percent") or 0),
            "bytesDone": int(j.get("bytesDone") or 0),
            "bytesTotal": int(j.get("bytesTotal") or 0),
            "results": list(j.get("results") or []),
            "ok": bool(j.get("ok")),
            "finished": not bool(j.get("running")),
            "dstRoot": str(j.get("dstRoot") or ""),
        }


def _migrate_one(job: Dict[str, Any], uid: str, src: str, dst_root: str) -> Dict[str, Any]:
    src = os.path.normpath(src)
    t = migrate_target(src, dst_root)
    if not t["ok"]:
        return {"uid": uid, "ok": False, "error": t["error"], "src": src}
    dst = t["dst"]
    tmp = dst + MIGRATING_SUFFIX
    prev_override = path_override(uid)
    _write_journal({"uid": uid, "src": src, "dst": dst, "dstRoot": dst_root,
                    "stage": "copy", "at": time.time()})
    placed = False
    try:
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        try:
            if os.path.exists(tmp):
                os.remove(tmp)
        except OSError:
            pass
        size = os.path.getsize(src)
        if _free_bytes(os.path.dirname(dst)) < size + _margin_bytes():
            raise IOError("目标盘空间不足")
        _copy_progress(src, tmp, job, size)
        if os.path.getsize(tmp) != size:
            raise IOError("大小校验不一致")
        os.replace(tmp, dst)
        placed = True
        _write_journal({"uid": uid, "src": src, "dst": dst, "dstRoot": dst_root,
                        "stage": "placed", "at": time.time()})
        _update_ledger_local_path(uid, src, dst)
    except Exception as e:  # noqa: BLE001
        try:
            if os.path.exists(tmp):
                os.remove(tmp)
        except OSError:
            pass
        if placed:
            try:
                if os.path.exists(dst):
                    os.remove(dst)
            except OSError:
                pass
        _clear_journal()
        return {"uid": uid, "ok": False, "error": str(e) or e.__class__.__name__, "src": src}

    # 台账已指向新路径 → 再删源
    try:
        os.remove(src)
    except OSError as e:  # noqa: BLE001
        _rollback_ledger(uid, prev_override, src)
        try:
            if os.path.exists(dst):
                os.remove(dst)
        except OSError:
            pass
        _clear_journal()
        return {"uid": uid, "ok": False, "error": f"删除源文件失败: {e}", "src": src}
    _clear_journal()
    return {"uid": uid, "ok": True, "src": src, "dst": dst}


def _run_job(job: Dict[str, Any]) -> None:
    global _JOB_THREAD
    items: List[Tuple[str, str]] = list(job.get("_items") or [])
    dst_root = str(job.get("_dstRoot") or "")
    results: List[Dict[str, Any]] = []
    try:
        for uid, src in items:
            if job.get("_cancel"):
                break
            with _LOCK:
                job["current"] = os.path.basename(src)
                job["currentUid"] = uid
                job["_bytesBase"] = int(job.get("bytesDone") or 0)
            res = _migrate_one(job, uid, src, dst_root)
            results.append(res)
            if not res.get("ok") and not job.get("error"):
                job["error"] = str(res.get("error") or "迁移失败")
            with _LOCK:
                job["done"] = int(job.get("done") or 0) + 1
                job["results"] = list(results)
            time.sleep(0)  # 让出一下，避免长任务饿死其它线程
        with _LOCK:
            job["ok"] = all(r.get("ok") for r in results) if results else False
            if not results and not job.get("error"):
                job["error"] = "没有可迁移的文件"
            job["percent"] = 100 if job["ok"] else int(job.get("percent") or 0)
    except Exception as e:  # noqa: BLE001
        with _LOCK:
            job["error"] = str(e)
            job["ok"] = False
    finally:
        with _LOCK:
            job["running"] = False
            job["current"] = ""
            job["currentUid"] = ""
            job["finishedAt"] = time.time()
            job.pop("_items", None)
            job["_uids"] = []
        _clear_journal()
        _JOB_THREAD = None


def start_migration(items: List[Any], dst_root: str) -> Dict[str, Any]:
    """启动后台迁移任务（全局串行）。items: [(uid, src_path), ...] 或 [{uid, src}]。
    已有任务在跑 → {ok: False, busy: True, message}。"""
    global _JOB, _JOB_THREAD
    dst_root = os.path.normpath(str(dst_root or ""))
    if dst_root not in [os.path.normpath(r) for r in disk_roots()]:
        return {"ok": False, "message": "目标盘不在已配置的数据盘内"}
    norm_items: List[Tuple[str, str]] = []
    for it in items or []:
        if isinstance(it, (list, tuple)) and len(it) >= 2:
            uid, src = str(it[0] or "").strip(), str(it[1] or "").strip()
        elif isinstance(it, dict):
            uid, src = str(it.get("uid") or "").strip(), str(it.get("src") or "").strip()
        else:
            continue
        if uid and src:
            norm_items.append((uid, src))
    if not norm_items:
        return {"ok": False, "message": "没有可迁移的文件"}
    with _LOCK:
        if _JOB and _JOB.get("running"):
            return {"ok": False, "busy": True, "message": "已有搬迁任务进行中"}
        total_bytes = 0
        for _uid, src in norm_items:
            try:
                total_bytes += os.path.getsize(src)
            except OSError:
                pass
        job: Dict[str, Any] = {
            "jobId": uuid.uuid4().hex[:12],
            "running": True,
            "done": 0,
            "total": len(norm_items),
            "current": os.path.basename(norm_items[0][1]),
            "currentUid": norm_items[0][0],
            "error": "",
            "results": [],
            "ok": False,
            "percent": 0,
            "bytesDone": 0,
            "bytesTotal": total_bytes,
            "currentBytes": 0,
            "currentTotal": 0,
            "startedAt": time.time(),
            "finishedAt": 0.0,
            "dstRoot": dst_root,
            "_items": norm_items,
            "_uids": [u for u, _ in norm_items],
            "_dstRoot": dst_root,
            "_bytesBase": 0,
        }
        _JOB = job
        t = threading.Thread(target=_run_job, args=(job,), name="tgb-migration", daemon=True)
        t.start()
        _JOB_THREAD = t
        return {"ok": True, "jobId": job["jobId"], "total": len(norm_items)}


def _wait_migration_for_tests(timeout: float = 30.0) -> Dict[str, Any]:
    deadline = time.time() + timeout
    while time.time() < deadline:
        if not migration_active():
            break
        time.sleep(0.02)
    return migration_status()


# ---------------------------------------------------------------------------
# 崩溃自愈（启动自检，§7.5.4）
# ---------------------------------------------------------------------------
def recover_migrations() -> Dict[str, int]:
    """启动自愈：
    - 残留 *.tgb-migrating 直接删；
    - 按迁移日志对账：台账已是新路径 → 旧文件还在且大小一致就删旧；
      台账还是旧路径但目标盘已有成品 → 删目标盘那份（旧文件完好）；
      源没了目标在 → 把台账指向目标；两边都没有 → 挂「文件丢失」告警，不删记录。
    """
    report = {"tmp_removed": 0, "old_removed": 0, "dst_removed": 0, "adopted": 0, "lost": 0}
    report["tmp_removed"] = cleanup_migrating()
    j = _read_journal()
    if not j:
        return report
    uid = str(j.get("uid") or "")
    src = os.path.normpath(str(j.get("src") or ""))
    dst = os.path.normpath(str(j.get("dst") or ""))
    src_ok = bool(src) and os.path.isfile(src)
    dst_ok = bool(dst) and os.path.isfile(dst)
    ov = path_override(uid)
    if ov and os.path.normpath(ov) == dst:
        # 台账已是新路径
        if dst_ok and src_ok:
            try:
                if os.path.getsize(dst) == os.path.getsize(src):
                    os.remove(src)
                    report["old_removed"] += 1
            except OSError:
                pass
        elif src_ok and not dst_ok:
            # 新路径丢了但旧文件还在 → 台账退回旧路径
            clear_path_override(uid)
    else:
        # 台账还是旧路径
        if src_ok and dst_ok:
            try:
                os.remove(dst)
                report["dst_removed"] += 1
            except OSError:
                pass
        elif dst_ok and not src_ok:
            set_path_override(uid, dst, src)
            report["adopted"] += 1
        elif not src_ok and not dst_ok:
            mark_lost(uid, path=src)
            report["lost"] += 1
    _clear_journal()
    return report
