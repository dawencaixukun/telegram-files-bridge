# -*- coding: utf-8 -*-
"""services/volumes.py — 初始化页「存储位置」自动探测（owner 16:21 第 1 条）

只做一件事：列出容器可见的挂载卷，给出容量/是否可写，并选一个默认卷。
- 数据源：Linux 读 /proc/self/mountinfo（退化 /proc/mounts）；Windows 开发机回退到盘符。
- 过滤：跳过 proc/sysfs/tmpfs 等伪文件系统与 /proc /sys /dev /run 下的挂载；只要目录挂载。
- 归一：同一文件系统（st_dev 相同）的多个挂载点合并成一条，保留最短（最外层）挂载点。
- 可写：挂载选项不是 ro + 目录有写权限位 + os.access(W_OK)。
- 默认卷：/vol1 → /volume1 → 其它 /vol*|/volume* → 剩余最大的可写大容量卷 → 根（/）。
- 建议目录：<卷>/docker/tgb（/vol1 → /vol1/docker/tgb）。
"""
from __future__ import annotations

import os
import re
import shutil
import stat as _stat
import time
from typing import Any, Dict, List, Optional, Tuple

_SKIP_FSTYPES = {
    "proc", "sysfs", "cgroup", "cgroup2", "devpts", "devtmpfs", "tmpfs", "ramfs",
    "mqueue", "securityfs", "debugfs", "tracefs", "configfs", "fusectl", "pstore",
    "bpf", "autofs", "hugetlbfs", "rpc_pipefs", "nfsd", "nsfs", "binfmt_misc",
    "efivarfs", "fuse.lxcfs", "fuse.portal", "fuse.gvfsd-fuse", "squashfs",
    "selinuxfs", "balongfs", "shm",
}
_SKIP_PREFIXES = ("/proc", "/sys", "/dev", "/run", "/etc/hosts", "/etc/hostname",
                  "/etc/resolv.conf", "/etc/localtime")
_NAS_VOL_RE = re.compile(r"^/vol(?:ume)?[A-Za-z0-9]*$", re.I)
_DEFAULT_SUBDIR = "docker/tgb"
_LEGACY_DEFAULT_DIR = "/vol1/docker/tgb"
_LARGE_VOLUME_MIN = 1024 ** 3


def fmt_bytes(n: Any) -> str:
    """字节数 → 人类可读（1.2 TB / 238.4 GB）。"""
    try:
        num = float(n or 0)
    except (TypeError, ValueError):
        return "0 B"
    for unit in ("B", "KB", "MB", "GB", "TB", "PB"):
        if num < 1024.0 or unit == "PB":
            if unit == "B":
                return "{} B".format(int(num))
            return "{:.1f} {}".format(num, unit)
        num /= 1024.0
    return "{:.1f} PB".format(num)


def _unescape(s: str) -> str:
    """mountinfo 八进制转义还原（反斜杠040 → 空格 等）。"""
    BS = chr(92)
    return (s.replace(BS + '040', ' ').replace(BS + '011', chr(9))
             .replace(BS + '012', chr(10)).replace(BS + '134', BS))


def parse_mountinfo_lines(lines: List[str]) -> List[Dict[str, str]]:
    """解析 mountinfo 文本行（纯函数，便于单测）。"""
    out: List[Dict[str, str]] = []
    for raw in lines:
        line = raw.strip()
        if not line:
            continue
        parts = line.split()
        try:
            sep = parts.index("-")
        except ValueError:
            continue
        if len(parts) < 6 or len(parts) <= sep + 2:
            continue
        mroot = _unescape(parts[3])
        mount = _unescape(parts[4])
        opts = parts[5]
        fstype = parts[sep + 1]
        source = _unescape(parts[sep + 2])
        super_opts = parts[sep + 3] if len(parts) > sep + 3 else ""
        out.append({"mount": mount, "fsType": fstype, "source": source,
                    "root": mroot, "opts": opts + "," + super_opts})
    return out


def parse_mounts_lines(lines: List[str]) -> List[Dict[str, str]]:
    """解析 /proc/mounts（source mountpoint fstype opts 0 0）。"""
    out: List[Dict[str, str]] = []
    for raw in lines:
        parts = raw.split()
        if len(parts) < 4:
            continue
        out.append({"mount": _unescape(parts[1]), "fsType": parts[2],
                    "source": _unescape(parts[0]), "root": "/", "opts": parts[3]})
    return out


def _read_mount_entries() -> List[Dict[str, str]]:
    """当前进程可见的挂载表（mountinfo 优先，退化 mounts）。"""
    try:
        with open("/proc/self/mountinfo", encoding="utf-8", errors="replace") as f:
            return parse_mountinfo_lines(f.readlines())
    except OSError:
        pass
    try:
        with open("/proc/mounts", encoding="utf-8", errors="replace") as f:
            return parse_mounts_lines(f.readlines())
    except OSError:
        return []


def _windows_entries() -> List[Dict[str, str]]:
    """Windows 开发机：把盘符（C/D/E…）当候选卷（仅便于本地自测）。"""
    out: List[Dict[str, str]] = []
    for ch in "CDEFGHIJKLMNOPQRSTUVWXYZ":
        root = ch + ":\\"
        if os.path.isdir(root):
            out.append({"mount": root, "fsType": "ntfs", "source": root, "root": "/", "opts": "rw"})
    return out


def _is_skipped(mount: str, fstype: str) -> bool:
    mp = mount.replace("\\", "/")
    if fstype.lower() in _SKIP_FSTYPES:
        return True
    for p in _SKIP_PREFIXES:
        if mp == p or mp.startswith(p + "/"):
            return True
    return False


def _usage(path: str) -> Tuple[int, int, int, float]:
    """(total, used, free, usedPct)：真实文件系统容量。"""
    try:
        if hasattr(os, "statvfs"):
            st = os.statvfs(path)
            total = int(st.f_frsize) * int(st.f_blocks)
            free = int(st.f_frsize) * int(st.f_bavail)
        else:
            du = shutil.disk_usage(path)
            total, free = int(du.total), int(du.free)
    except OSError:
        return 0, 0, 0, 0.0
    used = max(0, total - free)
    pct = (used / total) if total > 0 else 0.0
    return total, used, free, pct


def _is_writable(path: str, opts: str) -> bool:
    opts_l = (opts or "").lower().split(",")
    if "ro" in opts_l:
        return False
    try:
        st = os.stat(path)
        if not _stat.S_ISDIR(st.st_mode):
            return False
        if not (st.st_mode & 0o222):
            return False
        return bool(os.access(path, os.W_OK))
    except OSError:
        return False


def _nas_volume_sort_key(mount: str) -> Tuple[int, str]:
    """/vol1 < /vol2 < /vol10 < /volume1 < 其它（数字按数值排）。"""
    m = re.search(r"(\d+)", mount)
    return (int(m.group(1)) if m else 10 ** 9, mount.lower())


def _default_mount(volumes: List[Dict[str, Any]]) -> str:
    """默认卷：/vol1 → /volume1 → 其它 NAS 卷 → 最大可写大容量卷 → 任何可写卷。"""
    by_mount = {v["mount"]: v for v in volumes}
    for want in ("/vol1", "/volume1"):
        v = by_mount.get(want)
        if v and v["writable"]:
            return want
    nas = sorted([v for v in volumes if v["writable"] and not v["ephemeral"]
                  and _NAS_VOL_RE.match(v["mount"])],
                 key=lambda v: _nas_volume_sort_key(v["mount"]))
    if nas:
        big = [v for v in nas if v["free"] >= _LARGE_VOLUME_MIN]
        return (big or nas)[0]["mount"]
    normal = sorted([v for v in volumes if v["writable"] and not v["ephemeral"]
                     and v["free"] >= _LARGE_VOLUME_MIN],
                    key=lambda v: (-int(v["free"]), v["mount"]))
    if normal:
        return normal[0]["mount"]
    any_w = sorted([v for v in volumes if v["writable"]],
                   key=lambda v: (1 if v["ephemeral"] else 0, -int(v["free"]), v["mount"]))
    if any_w:
        return any_w[0]["mount"]
    root = by_mount.get("/")
    if root:
        return "/"
    return ""


def host_data_dir() -> str:
    """宿主侧数据目录（compose 注入 TGB_HOST_DATA_DIR，如 /vol1/docker/tgb）；
    容器内看到的 /data 就是它映射来的，用来把默认目录显示成宿主真实路径。"""
    return str(os.environ.get('TGB_HOST_DATA_DIR') or '').strip().replace(chr(92), '/').rstrip('/')


def suggested_dir(mount: str) -> str:
    """卷 → 建议数据目录：/vol1 → /vol1/docker/tgb；/ → /docker/tgb；
    卷本身就是应用的 TG_DATA_DIR（如容器内 /data）时：有宿主路径就返回宿主路径，
    否则返回它自己。"""
    raw = (mount or '').strip().replace(chr(92), '/')
    if raw == '/':
        return '/' + _DEFAULT_SUBDIR
    m = raw.rstrip('/')
    if not m:
        return _LEGACY_DEFAULT_DIR
    try:
        dd = str(os.environ.get('TG_DATA_DIR') or '').strip().replace(chr(92), '/').rstrip('/')
        if dd and dd == m:
            h = host_data_dir()
            return h or m
    except Exception:
        pass
    return m + '/' + _DEFAULT_SUBDIR


def _near_full_pct() -> float:
    """「快满」阈值：沿用多盘水位配置 diskHighWatermarkPercent（默认 85%）。"""
    try:
        from services import multidisk
        return float(multidisk.thresholds().get("highPct", 0.85))
    except Exception:
        return 0.85


def _build_volume(mount: str, fstype: str, opts: str, near_pct: float) -> Dict[str, Any]:
    total, used, free, used_pct = _usage(mount)
    writable = _is_writable(mount, opts)
    ft = fstype.lower()
    ephemeral = ft == "overlay" or (mount == "/" and ft not in ("ext4", "xfs", "btrfs", "zfs"))
    name = "根目录" if mount == "/" else (os.path.basename(mount.rstrip("/")) or mount)
    host_path = ""
    try:
        dd = str(os.environ.get('TG_DATA_DIR') or '').strip().replace(chr(92), '/').rstrip('/')
        if dd and mount.rstrip('/') == dd and host_data_dir():
            host_path = host_data_dir()
    except Exception:
        host_path = ""
    return {
        "mount": mount,
        "hostPath": host_path,
        "name": name,
        "fsType": fstype,
        "total": total,
        "used": used,
        "free": free,
        "usedPct": round(used_pct, 4),
        "freeText": fmt_bytes(free),
        "totalText": fmt_bytes(total),
        "usedPctText": "{:.0f}%".format(used_pct * 100),
        "writable": writable,
        "readOnly": not writable,
        "nearFull": bool(total > 0 and used_pct >= near_pct),
        "ephemeral": bool(ephemeral),
        "recommended": False,
        "suggestedDir": suggested_dir(mount),
    }


def probe_volumes(entries: Optional[List[Dict[str, str]]] = None) -> Dict[str, Any]:
    """探测容器可见挂载卷并给出默认选择（/init 渲染与 /init/volumes 共用）。"""
    near_pct = _near_full_pct()
    if entries is None:
        entries = _windows_entries() if os.name == "nt" else _read_mount_entries()

    seen_dev: Dict[Any, Dict[str, Any]] = {}
    volumes: List[Dict[str, Any]] = []
    for e in entries:
        mount = str(e.get("mount") or "")
        fstype = str(e.get("fsType") or "")
        if not mount or _is_skipped(mount, fstype) or not os.path.isdir(mount):
            continue
        try:
            dev = os.stat(mount).st_dev
        except OSError:
            continue
        prev = seen_dev.get(dev)
        if prev is not None:
            # 同一文件系统只算一条：保留最短（最外层）的挂载点
            if len(mount) < len(prev["mount"]):
                nv = _build_volume(mount, fstype, e.get("opts", ""), near_pct)
                prev.update(nv)
            continue
        vol = _build_volume(mount, fstype, e.get("opts", ""), near_pct)
        seen_dev[dev] = vol
        volumes.append(vol)

    if not volumes:
        return {
            "volumes": [], "defaultMount": "", "defaultDir": _LEGACY_DEFAULT_DIR,
            "nearFullPct": near_pct, "probedAt": int(time.time()),
        }

    default_mount = _default_mount(volumes)
    default_dir = suggested_dir(default_mount) if default_mount else _LEGACY_DEFAULT_DIR

    def _vol_sort_key(v: Dict[str, Any]) -> Tuple[int, Tuple[int, str]]:
        if v["mount"] == default_mount:
            return (0, (0, ""))
        if _NAS_VOL_RE.match(v["mount"]):
            return (1, _nas_volume_sort_key(v["mount"]))
        if v["ephemeral"]:
            return (3, (0, v["mount"]))
        return (2, (0, v["mount"].lower()))

    volumes.sort(key=_vol_sort_key)
    for v in volumes:
        v["recommended"] = (v["mount"] == default_mount)

    return {
        "volumes": volumes,
        "defaultMount": default_mount,
        "defaultDir": default_dir,
        "nearFullPct": near_pct,
        "probedAt": int(time.time()),
    }


def volume_for_dir(path: str, probed: Optional[Dict[str, Any]] = None) -> Optional[Dict[str, Any]]:
    """把某个目录归到它所在的卷（最长挂载点前缀匹配；找不到返回 None）。

    用于 /onboarding 展示「本地数据目录所在卷的剩余容量」。
    """
    if not path:
        return None
    data = probed if probed is not None else probe_volumes()
    p = str(path).replace(chr(92), "/").rstrip("/") or "/"
    best: Optional[Dict[str, Any]] = None
    best_len = -1
    for v in data.get("volumes") or []:
        m = str(v.get("mount") or "").replace(chr(92), "/").rstrip("/") or "/"
        if m == "/" or p == m or p.startswith(m + "/"):
            if len(m) > best_len:
                best, best_len = v, len(m)
    return best


def display_probe(data: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """展示口径（designer 16:38 / PM 确认）：容器里有真实数据卷时，隐藏容器临时盘
    （overlay 根盘），避免看起来像多了个没用的选项 / 空的卷列表；全是临时盘时原样返回。"""
    if data is None:
        data = probe_volumes()
    vols = data.get("volumes") or []
    real = [v for v in vols if not v.get("ephemeral")]
    if real and len(real) != len(vols):
        data = dict(data)
        data["volumes"] = real
    return data
