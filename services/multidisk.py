# -*- coding: utf-8 -*-
"""services/multidisk.py — 多盘本地管理（spec-storage-mode §7 v0.2）

口径（以 docs/spec-storage-mode.md §7 为准）：
- 数据盘来源：TG_DATA_DIRS（逗号分隔）；未设置 → 回退 TG_DATA_DIR（单盘）。
- 同一文件系统（st_dev 相同）下的多个目录合并成一块盘，保留最外层路径。
- 阈值只读现有配置：diskLowWatermarkPercent / diskHighWatermarkPercent / diskWatermarkGB。
- 新文件落盘选盘：手动指定 → 上次选择 → 剩余最多；目标盘容量预检（大小 + max(1GB, diskWatermarkGB)）。
- 迁移：同相对路径 → 临时名 .tgb-migrating → 校验大小 → 正式名 → 台账 → 删源；任何失败回滚。
- 满盘保护：某块盘 full 就退出候选；任何情况下不删除用户文件。
"""
from __future__ import annotations

import os
import shutil
import time
from typing import Any, Dict, List, Optional

MIGRATING_SUFFIX = ".tgb-migrating"
_LAST_CHOICE_FILE = ".disk_choice.json"
_MARGIN_MIN = 1024 ** 3  # 1GB 安全余量下限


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
def _raw_roots() -> List[str]:
    raw = os.environ.get("TG_DATA_DIRS", "").strip()
    roots = [os.path.normpath(p.strip()) for p in raw.split(",") if p.strip()] if raw else []
    if not roots:
        roots = [os.path.normpath(os.environ.get("TG_DATA_DIR", "/root/tg-files/app-data"))]
    return roots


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
                mp = parts[4].replace("\040", " ")
                if (path == mp or path.startswith(mp.rstrip("/") + "/")) and len(mp) >= len(best):
                    best = mp
    except OSError:
        pass
    return best


def _disk_name(path: str, mount: str) -> str:
    """短名：挂载点最后一段（/vol1 → vol1）；挂在 / 上回退路径最后一段。"""
    if mount and mount != "/":
        return os.path.basename(mount.rstrip("/")) or mount
    return os.path.basename(path.rstrip("/")) or path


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
    """是否显式配置了多盘（TG_DATA_DIRS 非空）。"""
    return bool(os.environ.get("TG_DATA_DIRS", "").strip())


def disk_summary() -> Dict[str, Any]:
    """合计视图（默认合计，可展开逐盘）。"""
    disks = disk_list()
    live = [d for d in disks if d["exists"]]
    total = sum(d["total"] for d in live)
    free = sum(d["free"] for d in live)
    used = max(0, total - free)
    return {
        "configured": disk_configured(),
        "disks": disks,
        "total": total,
        "used": used,
        "free": free,
        "usedPct": round(used / total, 4) if total else 0.0,
        "anyFull": any(d["state"] == "full" for d in disks),
        "anyWarn": any(d["state"] in ("warn", "full") for d in disks),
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

    def usable(d: Dict[str, Any]) -> bool:
        return d["exists"] and d["state"] != "full" and d["free"] >= need

    def norm(p: str) -> str:
        return os.path.normpath(p) if p else ""

    if preferred:
        np = norm(preferred)
        for d in disks:
            if norm(d["path"]) == np and usable(d):
                return d["path"]
    if use_last_choice:
        last = norm(load_last_choice())
        if last:
            for d in disks:
                if norm(d["path"]) == last and usable(d):
                    return d["path"]
    cands = [d for d in disks if usable(d)]
    if not cands:
        return None
    return max(cands, key=lambda d: d["free"])["path"]


def _choice_file() -> str:
    from core import paths
    return paths.state(_LAST_CHOICE_FILE)


def load_last_choice() -> str:
    try:
        import json
        with open(_choice_file(), encoding="utf-8") as f:
            return str(json.load(f).get("disk") or "")
    except Exception:
        return ""


def save_last_choice(path: str) -> None:
    """落盘「上次选择」。空串 = 选回「自动」→ 清空预选（§7.4.3）。"""
    try:
        import json
        p = _choice_file()
        os.makedirs(os.path.dirname(p), exist_ok=True)
        tmp = p + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({"disk": os.path.normpath(path) if path else "", "at": int(time.time())}, f)
        os.replace(tmp, p)
    except Exception:
        pass



# ---------------------------------------------------------------------------
# 迁移（§7.5）
# ---------------------------------------------------------------------------
def _owner_root(src: str):
    """源文件属于哪个数据盘（返回盘根），取最长前缀。"""
    ns = os.path.normpath(src)
    best = None
    for r in disk_roots():
        nr = os.path.normpath(r)
        if ns == nr or ns.startswith(nr.rstrip("/\\") + os.sep) or ns.startswith(nr.rstrip("/") + "/"):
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
    if owner == dst_root:
        return {"ok": False, "error": "目标盘与源盘相同"}
    rel = os.path.relpath(src, owner)
    dst = os.path.join(dst_root, rel)
    if os.path.exists(dst):
        return {"ok": False, "error": "目标盘已有同名文件"}
    return {"ok": True, "dst": dst, "rel": rel}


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
        want_free = os.path.getsize(src) + _margin_bytes()
        if shutil.disk_usage(os.path.dirname(dst)).free < want_free:
            raise IOError("目标盘空间不足")
        src_size = os.path.getsize(src)
        shutil.copy2(src, tmp)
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

def download_base_for(default_root: str) -> str:
    """下载落盘基准目录（§7.4）：多盘配置时按 pick_disk 选盘，并把 default_root
    相对它所在数据盘的子路径原样拼到目标盘下；单盘/未配置时原样返回 default_root。"""
    if not disk_configured():
        return default_root
    try:
        owner = _owner_root(default_root) or _owner_root(os.path.dirname(default_root))
        rel = os.path.relpath(default_root, owner) if owner else ""
        if rel in (".", ""):
            rel = ""
        picked = pick_disk(0, load_last_choice() or None)
        if not picked:
            return default_root
        return os.path.join(picked, rel) if rel else picked
    except Exception:
        return default_root
