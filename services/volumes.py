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

import logging
import os
import re
import shutil
import stat as _stat
import time
from typing import Any, Dict, List, Optional, Tuple

log = logging.getLogger(__name__)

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
    if not host_path:
        try:
            host_path = _host_dir_maps().get(_norm_path(mount), "")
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


def _mount_rank(mount: str) -> Tuple[int, int]:
    """同文件系统合并取舍：盘根挂载（/vol1、/volume1…）排在前，其次路径越短越优先。"""
    m = str(mount or "")
    return (0 if _NAS_VOL_RE.match(m) else 1, len(m))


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
            # 同一文件系统只算一条（spec §10.3）：整盘挂载（/vol1、/volume1）优先于
            # 子树 bind mount（如 /data = /vol1/docker/tgb），其次保留最短（最外层）的挂载点
            if _mount_rank(mount) < _mount_rank(prev["mount"]):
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
    """展示口径（spec §10.6，owner 17:01/17:04）：容器临时盘（overlay 根盘 / tmpfs 等）彻底出局，
    不靠前端置灰 —— 后端就不返回。一块物理卷都没挂 → volumes 为空，页面提示「还没有挂载物理盘」，
    并回退现状单盘（defaultPick = 旧默认目录）。
    另附 defaultPick：默认卷的默认定位（上次用过的数据目录还在就用它，否则停在盘根；spec §10.4.3）。"""
    if data is None:
        data = probe_volumes()
    vols = data.get("volumes") or []
    real = [v for v in vols if not v.get("ephemeral")]
    if len(real) != len(vols):
        data = dict(data)
        data["volumes"] = real
    vols = data.get("volumes") or []
    data = dict(data)
    if not vols:
        data["defaultMount"] = ""
        data["defaultPick"] = str(data.get("defaultDir") or _LEGACY_DEFAULT_DIR)
        return data
    mounts = {str(v.get("mount") or "") for v in vols}
    dm = str(data.get("defaultMount") or "")
    if dm not in mounts:
        wr = [v for v in vols if v.get("writable")] or vols
        dm = str(wr[0].get("mount") or "")
        data["defaultMount"] = dm
    dv = next((v for v in vols if str(v.get("mount") or "") == dm), vols[0])
    try:
        data["defaultPick"] = display_path(dv, default_dir_for_volume(dv, data))
    except Exception:  # noqa: BLE001
        data["defaultPick"] = str(data.get("defaultDir") or dm)
    return data


# ---------------------------------------------------------------------
# 初始化页 · 数据文件夹选择器（owner 17:01：数据目录自选文件夹，不写死 <卷>/docker/tgb）
# 容器只能看到挂载进来的目录：卷根 = 探测到的 mount；展示路径 = 宿主路径
# （有 hostPath 时把 mount 前缀换成 hostPath，例如 /data → /vol1/docker/tgb）。
# 所有读写都限制在该卷的真实路径（realpath）之内：拒绝 .. 穿越、拒绝软链逃逸、
# 拒绝容器临时盘（display_probe 已隐藏 overlay 根盘）。
# ---------------------------------------------------------------------
_DIR_LIST_LIMIT = 300
_DIR_NAME_MAX = 100


def _norm_path(p: Any) -> str:
    """规范化路径：反斜杠→/、折叠重复/与 .、消解 ..、去尾部/（根除外）；相对路径返回空串。"""
    s = str(p or "").strip().replace(chr(92), "/")
    if not s:
        return ""
    prefix = ""
    mm = re.match(r"^([A-Za-z]:)(.*)$", s)
    if mm:
        prefix, s = mm.group(1), mm.group(2)
    if not s.startswith("/"):
        return ""
    parts: List[str] = []
    for seg in s.split("/"):
        if seg in ("", "."):
            continue
        if seg == "..":
            if parts:
                parts.pop()
            continue
        parts.append(seg)
    if prefix:
        return prefix + "/" + "/".join(parts)
    return "/" + "/".join(parts)


def find_volume(mount: str, data: Optional[Dict[str, Any]] = None) -> Optional[Dict[str, Any]]:
    """按容器挂载点找卷（只认展示口径里存在的卷，临时盘不参与）。"""
    if data is None:
        data = display_probe()
    want = _norm_path(mount)
    for v in data.get("volumes") or []:
        if str(v.get("mount") or "") == str(mount or "") or (_norm_path(v.get("mount")) == want and want):
            return v
    return None


def display_path(vol: Dict[str, Any], cpath: str) -> str:
    """容器路径 → 给用户看的路径（有 hostPath 时替换卷前缀）。"""
    mount = _norm_path(vol.get("mount"))
    host = _norm_path(vol.get("hostPath"))
    c = _norm_path(cpath)
    if not c:
        return ""
    if not host or host == mount:
        return c
    if c == mount:
        return host
    base = mount.rstrip("/") + "/"
    if base == "/":
        return host.rstrip("/") + c
    if c.startswith(base):
        return host.rstrip("/") + "/" + c[len(base):]
    return c


def container_path(vol: Dict[str, Any], p: str) -> str:
    """展示路径/容器路径 → 容器内路径；不在该卷内返回空串。"""
    mount = _norm_path(vol.get("mount"))
    host = _norm_path(vol.get("hostPath"))
    c = _norm_path(p)
    if not c or not mount:
        return ""
    base = mount.rstrip("/") + "/"
    if c == mount or base == "/" or c.startswith(base):
        return c
    if host and host != mount and (c == host or c.startswith(host.rstrip("/") + "/")):
        rest = c[len(host):]
        return mount.rstrip("/") + rest if mount != "/" else (rest or "/")
    return ""


def _real_under(path: str, root_real: str) -> bool:
    """realpath(path) 是否在 root_real（含自身）之内（软链逃逸检查）。"""
    try:
        rp = os.path.realpath(path)
    except OSError:
        return False
    root = (root_real or "").rstrip(os.sep) or os.sep
    if root == os.sep:
        return rp.startswith(os.sep)
    return rp == root or rp.startswith(root + os.sep)


def _parent_within(child: str, root: str) -> str:
    """child 在 root 之内的上一级；到了 root 返回 root（不越过卷根）。"""
    c = child.rstrip("/")
    p = os.path.dirname(c).replace(chr(92), "/").rstrip("/")
    pn = _norm_path(p)
    if not pn or pn == _norm_path(child) or len(pn) < len(root):
        return root
    if pn == root or pn.startswith(root.rstrip("/") + "/") or root == "/":
        return pn
    return root


def _host_dir_maps() -> Dict[str, str]:
    """TGB_HOST_DATA_DIRS="宿主:容器,宿主:容器" → {容器路径: 宿主路径}（spec §10.3）。
    盘挂到容器内别处（如 /disks/vol1:/vol1）时，界面仍显示宿主路径。"""
    out: Dict[str, str] = {}
    raw = str(os.environ.get("TGB_HOST_DATA_DIRS") or "")
    for pair in raw.split(","):
        pair = pair.strip()
        if not pair or ":" not in pair:
            continue
        host, cont = pair.split(":", 1)
        h, c = _norm_path(host), _norm_path(cont)
        if h and c and c not in out:
            out[c] = h
    return out


def _saved_data_dir() -> str:
    """上次在用的数据目录（.ui_config.json 的 nas_data_dir），仅供默认定位，失败返回空串。"""
    try:
        from core.state import nas_data_dir as _d
        return str(_d() or "")
    except Exception:  # noqa: BLE001
        return ""


def _has_tgb_data(path: str) -> bool:
    """目录看起来已经存过 tgb 数据（有 state / downloads / secrets 任一）。"""
    for sub in ("state", "downloads", "secrets"):
        try:
            if os.path.isdir(os.path.join(path, sub)):
                return True
        except OSError:
            pass
    return False


def default_dir_for_volume(vol: Dict[str, Any], data: Optional[Dict[str, Any]] = None) -> str:
    """卷的默认定位（spec §10.4.3）：上次用过的数据目录还在 → 用它；
    盘上旧默认 <卷>/docker/tgb 里已有 tgb 数据 → 用它；都没有 → 停在盘根。返回容器内路径。"""
    mount_n = _norm_path(vol.get("mount")) or "/"
    root_real = os.path.realpath(str(vol.get("mount") or ""))
    saved = _saved_data_dir()
    c = container_path(vol, saved) if saved else ""
    if c and os.path.isdir(c) and _real_under(c, root_real):
        return _norm_path(c) or mount_n
    legacy = (mount_n.rstrip("/") + "/docker/tgb") if mount_n != "/" else "/docker/tgb"
    if os.path.isdir(legacy) and _real_under(legacy, root_real) and _has_tgb_data(legacy):
        return legacy
    return mount_n


def browse_dir(mount: str, path: str = "", data: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """列出某卷内某个文件夹下的子文件夹（目录浏览器数据源）。

    path 省略 → 默认定位（default_dir_for_volume：上次用过的目录 → 有 tgb 数据的 docker/tgb → 盘根）。
    path 不在该卷内 / 不存在 / 真实路径（realpath）逃出卷根 → ok=False（路由层回 400）。
    每个子文件夹带 writable；当前文件夹带 canWrite（不可写时前端禁用「用这个文件夹」「新建文件夹」）。
    """
    if data is None:
        data = display_probe()
    vol = find_volume(mount, data)
    if not vol:
        return {"ok": False, "message": "没有找到这个存储盘，请重新选择"}
    if not vol.get("writable"):
        return {"ok": False, "message": "这个盘是只读的，不能存数据"}
    mount_raw = str(vol.get("mount") or "")
    mount_n = _norm_path(mount_raw)
    if not mount_n:
        return {"ok": False, "message": "存储盘路径无效"}
    root_real = os.path.realpath(mount_raw)

    raw = str(path or "").strip()
    if raw:
        cur = container_path(vol, raw)
        if not cur:
            return {"ok": False, "message": "所选文件夹不在这个盘里"}
        cur = _norm_path(cur)
    else:
        cur = default_dir_for_volume(vol, data)
    if not os.path.isdir(cur) or not _real_under(cur, root_real):
        return {"ok": False, "message": "文件夹不存在或不可访问（可能已被删除，或盘没挂上）"}

    dirs: List[Dict[str, Any]] = []
    truncated = False
    try:
        with os.scandir(cur) as it:
            entries = sorted(it, key=lambda e: (e.name.startswith("."), e.name.lower()))
    except OSError:
        entries = []
    for e in entries:
        try:
            if not e.is_dir(follow_symlinks=True):
                continue
        except OSError:
            continue
        if not _real_under(e.path, root_real):
            continue   # 软链指到盘外，不列
        try:
            w = bool(os.access(e.path, os.W_OK))
        except OSError:
            w = False
        dirs.append({
            "name": e.name,
            "path": _norm_path(e.path),
            "displayPath": display_path(vol, e.path),
            "writable": w,
        })
        if len(dirs) >= _DIR_LIST_LIMIT:
            truncated = True
            break

    is_root = (cur == mount_n)
    parent = "" if is_root else _parent_within(cur, mount_n)
    try:
        can_write = bool(os.access(cur, os.W_OK))
    except OSError:
        can_write = False
    return {
        "ok": True,
        "mount": mount_n,
        "volumeLabel": display_path(vol, mount_n),
        "path": cur,
        "displayPath": display_path(vol, cur),
        "parent": parent,
        "parentDisplay": display_path(vol, parent) if parent else "",
        "isRoot": is_root,
        "dirs": dirs,
        "truncated": truncated,
        "writable": bool(vol.get("writable")),
        "canWrite": can_write,
        "nearFull": bool(vol.get("nearFull")),
        "usedPctText": str(vol.get("usedPctText") or ""),
    }


def validate_dir_name(name: Any) -> Tuple[str, str]:
    """新建文件夹名合法性 → (清理后的名字, 错误文案；空串表示合法)。"""
    s = str(name or "").strip()
    if not s:
        return "", "请输入文件夹名"
    if len(s) > _DIR_NAME_MAX:
        return "", "文件夹名最长 {} 个字符".format(_DIR_NAME_MAX)
    if s in (".", ".."):
        return "", "文件夹名不能是 . 或 .."
    if s.startswith("."):
        return "", "文件夹名不能以 . 开头"
    if "/" in s or chr(92) in s or chr(0) in s:
        return "", "文件夹名不能包含 / 或 " + chr(92)
    if any(ord(ch) < 32 for ch in s):
        return "", "文件夹名不能包含控制字符"
    return s, ""


def create_subdir(mount: str, parent: str, name: Any,
                  data: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """在卷内某文件夹下新建子文件夹（只允许卷内真实路径；同名文件夹已存在则直接选中它）。"""
    if data is None:
        data = display_probe()
    vol = find_volume(mount, data)
    if not vol:
        return {"ok": False, "message": "没有找到这个存储盘，请重新选择"}
    if not vol.get("writable"):
        return {"ok": False, "message": "这个盘是只读的，不能存数据"}
    mount_raw = str(vol.get("mount") or "")
    mount_n = _norm_path(mount_raw)
    root_real = os.path.realpath(mount_raw)
    raw_parent = str(parent or "").strip()
    cparent = container_path(vol, raw_parent) if raw_parent else mount_n
    if not cparent:
        return {"ok": False, "message": "所选文件夹不在这个卷里"}
    cparent = _norm_path(cparent) or mount_n
    if not os.path.isdir(cparent) or not _real_under(cparent, root_real):
        return {"ok": False, "message": "上级文件夹不存在，请刷新后重试"}
    if not os.access(cparent, os.W_OK):
        return {"ok": False, "message": "上级文件夹没有写入权限"}

    clean, err = validate_dir_name(name)
    if err:
        return {"ok": False, "message": err}

    target = (cparent.rstrip("/") + "/" + clean) if cparent != "/" else "/" + clean
    target_n = _norm_path(target)
    base = mount_n.rstrip("/") + "/"
    if not (target_n == mount_n or base == "/" or target_n.startswith(base)):
        return {"ok": False, "message": "文件夹名无效"}

    if os.path.lexists(target):
        if os.path.isdir(target) and _real_under(target, root_real):
            return {"ok": True, "created": False, "mount": mount_n,
                    "path": target_n, "displayPath": display_path(vol, target_n),
                    "message": "同名文件夹已存在，已为你选中"}
        return {"ok": False, "message": "同名文件或链接已存在，换个名字吧"}

    try:
        os.mkdir(target, 0o755)
    except FileExistsError:
        if os.path.isdir(target) and _real_under(target, root_real):
            return {"ok": True, "created": False, "mount": mount_n,
                    "path": target_n, "displayPath": display_path(vol, target_n),
                    "message": "同名文件夹已存在，已为你选中"}
        return {"ok": False, "message": "同名文件或链接已存在，换个名字吧"}
    except PermissionError:
        return {"ok": False, "message": "创建文件夹失败：没有写入权限"}
    except OSError as e:
        return {"ok": False, "message": "创建文件夹失败：" + (e.strerror or str(e))}
    log.info("初始化页新建数据文件夹: %s", target_n)
    return {"ok": True, "created": True, "mount": mount_n,
            "path": target_n, "displayPath": display_path(vol, target_n),
            "message": "已新建并选中"}


def prepare_data_dir(chosen: str) -> str:
    """/init 提交时整理数据目录：
    · 空值 → 探测到的默认目录（<卷>/docker/tgb）；
    · 落在已探测可写卷内 → 规范成展示路径，目录尚不存在时顺手建出来（best effort）；
    · 其余（老部署/外部传入）原样保留，不报错。
    """
    chosen = str(chosen or "").strip().replace(chr(92), "/")
    try:
        data = display_probe()
    except Exception:  # noqa: BLE001
        return chosen
    if not chosen:
        return str(data.get("defaultDir") or _LEGACY_DEFAULT_DIR)
    for v in data.get("volumes") or []:
        if not v.get("writable"):
            continue
        c = container_path(v, chosen)
        if not c:
            continue
        cn = _norm_path(c)
        if not cn:
            continue
        try:
            root_real = os.path.realpath(str(v.get("mount") or ""))
            if os.path.isdir(cn):
                if not _real_under(cn, root_real):
                    return chosen
            elif _real_under(os.path.dirname(cn) or "/", root_real):
                os.makedirs(cn, mode=0o755, exist_ok=True)
        except OSError as e:
            log.warning("创建数据目录失败 %s: %s", cn, e)
        return display_path(v, cn)
    return chosen


# ---------------------------------------------------------------------
# §10.5 界面选盘生效：展示路径 ↔ 容器路径、写入探针
# ---------------------------------------------------------------------
def volume_of_display(p: str, data: Optional[Dict[str, Any]] = None) -> Optional[Dict[str, Any]]:
    """展示路径（宿主路径）→ 命中的卷；不在任何挂载卷内返回 None。"""
    if not str(p or "").strip():
        return None
    if data is None:
        data = display_probe()
    for v in data.get("volumes") or []:
        if container_path(v, str(p)):
            return v
    return None


def container_for_display(p: str, data: Optional[Dict[str, Any]] = None) -> str:
    """展示路径 → 容器内真实路径（用于落盘）；不在已挂载卷内时原样返回该路径。"""
    c = str(p or "").strip().replace(chr(92), "/")
    if not c:
        return ""
    vol = volume_of_display(c, data)
    if vol is not None:
        got = container_path(vol, c)
        if got:
            return _norm_path(got)
    return _norm_path(c)


def check_data_dir(p: str, data: Optional[Dict[str, Any]] = None) -> Tuple[str, str]:
    """界面选的文件夹能不能当数据根（spec §10.5 保存即生效）。

    返回 (容器内落盘路径, 错误文案)；错误文案非空表示拒绝保存，原因要给人看。
    落在外部的老路径（不在任何已挂载卷内）原样放行，保持老部署行为不变。
    """
    raw = str(p or "").strip().replace(chr(92), "/")
    if not raw:
        return "", "请先选择一个文件夹"
    if data is None:
        try:
            data = display_probe()
        except Exception:  # noqa: BLE001
            data = {"volumes": []}
    vol = volume_of_display(raw, data)
    if vol is None:
        return _norm_path(raw), ""
    if not vol.get("writable"):
        return "", "这块盘是只读的，换一块盘或换一个文件夹"
    cn = _norm_path(container_path(vol, raw))
    if not cn:
        return "", "所选文件夹不在已挂载的盘里，请重新选择"
    root_real = os.path.realpath(str(vol.get("mount") or ""))
    try:
        if os.path.isdir(cn):
            if not _real_under(cn, root_real):
                return "", "所选文件夹指向盘外（软链接越界），请换一个文件夹"
        elif _real_under(os.path.dirname(cn) or "/", root_real):
            os.makedirs(cn, mode=0o755, exist_ok=True)
        else:
            return "", "所选文件夹不在已挂载的盘里，请重新选择"
        probe = os.path.join(cn, ".tgb_write_test")
        with open(probe, "w", encoding="utf-8") as f:
            f.write("ok")
        try:
            os.remove(probe)
        except OSError:
            pass
    except OSError as e:
        log.warning("数据目录写入探针失败 %s: %s", cn, e)
        return "", "所选文件夹不可写（没有写入权限），换一个文件夹或新建一个"
    return cn, ""
