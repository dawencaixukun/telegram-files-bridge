# -*- coding: utf-8 -*-
"""
services/bt_service.py — 种子（BitTorrent）下载任务编排
=======================================================
职责边界：
  core/rqbit_client.py  只管和 rqbit 说话（HTTP）
  services/bt_service.py 管任务表、轮询进度、完成后自动归档、保留期与磁盘清理

三个设计事实（改动前先读）：
1. 任务主键是 info_hash。rqbit 的 id 是进程内自增，重启后重排，所以每轮
   轮询都用 GET /torrents 重建 info_hash → id 映射，id 不落盘。
2. rqbit v9.1.0 没有可用的删文件接口（DELETE 405 / POST delete 500），
   删盘一律由本模块 os.remove + 清空目录，且顺序是「先 forget 再删盘」。
3. 落盘目录与 TG / m3u8 一致：APP_ROOT_DIR/downloads（用户 m07038 第 1 条）。
"""
import asyncio
import logging
import os
import posixpath
import re
import secrets
import time
from typing import Any, Dict, List, Optional, Tuple

import httpx

from core import paths
from core.bencode import BencodeError, torrent_add_trackers
from services.proxy_service import httpx_kwargs_for_url as _proxy_kw
from core.rqbit_client import (
    RqbitError,
    magnet_add_trackers,
    magnet_info_hash,
    magnet_valid,
    rqbit_action,
    rqbit_add,
    rqbit_available,
    rqbit_list,
    rqbit_ping,
    rqbit_stat,
)
from core.state_io import load_json, save_json

log = logging.getLogger("bt_service")

DOWNLOADS_DIR = paths.downloads()


def _dl_dir() -> str:
    """当前下载落盘根：界面选盘（spec §10.5）保存即生效，每次现算。"""
    try:
        from services import multidisk
        got = multidisk.active_downloads_dir()
        if got:
            return got
    except Exception:  # noqa: BLE001
        pass
    return DOWNLOADS_DIR
_BT_TASKS_FILE = paths.state(".bt_tasks.json")
_BT_CONFIG_FILE = paths.state(".bt_config.json")

_BT_POLL_INTERVAL = 3.0
_BT_MAX_QUEUE = 50
_BT_DISK_FREE_FLOOR_GB = 2.0

_BT_TASKS: Dict[str, Dict[str, Any]] = {}
_BT_LOADED = False
_BT_CONFIG: Dict[str, Any] = {}

# 公共 Tracker（取自 ngosang/trackerslist 的 trackers_best，2026-12 实测列表）。
# 磁力不带 tr= 时 rqbit 只能靠 DHT 找 peer，在 VPS 上经常很慢甚至找不到；
# 入队前由本模块把这里的 Tracker 合并进磁力 / .torrent。可在设置页增删，清空则只用 DHT。
_BT_DEFAULT_TRACKERS = [
    "udp://tracker.opentrackr.org:1337/announce",
    "udp://open.stealth.si:80/announce",
    "udp://open.demonii.com:1337/announce",
    "udp://open.tracker.cl:1337/announce",
    "udp://exodus.desync.com:6969/announce",
    "udp://tracker.qu.ax:6969/announce",
    "udp://tracker.torrent.eu.org:451/announce",
    "udp://tracker.theoks.net:6969/announce",
    "udp://tracker-udp.gbitt.info:80/announce",
    "udp://tracker.corpscorp.online:80/announce",
    "udp://tracker.startwork.cv:1337/announce",
    "udp://tracker.bittor.pw:1337/announce",
    "udp://tracker2.dler.org:80/announce",
    "udp://tracker.dler.org:6969/announce",
    "udp://explodie.org:6969/announce",
    "http://tracker.dler.com:6969/announce",
    "udp://retracker01-msk-virt.corbina.net:80/announce",
    "udp://tracker.t-rb.org:6969/announce",
    "udp://tracker.ixuexi.click:6969/announce",
    "udp://tracker.edkj.club:6969/announce",
]
_BT_TRACKER_MAX = 50
_BT_TRACKER_RE = re.compile(r"^(udp|https?)://[^\s/]+", re.I)

_BT_DEFAULT_CONFIG: Dict[str, Any] = {
    "autoArchive": True,
    "keepHours": 12,
    "maxActive": 3,
    "maxQueue": 50,
    "trackers": list(_BT_DEFAULT_TRACKERS),
    # 做种上传限速（spec ④b）：MB/s，0=不限；None=未设过 → NAS 缺省 2 / VPS 0
    "btUploadLimitMBps": None,
}

_STATE_ACTIVE = ("queued", "downloading", "paused")


# ---------------------------------------------------------------------
# 1. 配置
# ---------------------------------------------------------------------
def _bt_int(val: Any, default: int, lo: int, hi: int) -> int:
    try:
        n = int(val)
    except (TypeError, ValueError):
        return default
    return max(lo, min(hi, n))


def _bt_trackers_clean(raw: Any) -> List[str]:
    """Tracker 列表归一：缺省用内置公共列表；显式 [] 表示只用 DHT。

    支持数组或换行/逗号/空格分隔的字符串；只接受 udp/http/https，
    去重、限量，避免把 wss 之类 rqbit 不支持的地址塞进去。
    """
    if raw is None:
        return list(_BT_DEFAULT_TRACKERS)
    if isinstance(raw, str):
        items = re.split(r"[\s,]+", raw)
    elif isinstance(raw, (list, tuple)):
        items = list(raw)
    else:
        return list(_BT_DEFAULT_TRACKERS)
    out: List[str] = []
    seen = set()
    for it in items:
        u = str(it or "").strip()
        if not u or not _BT_TRACKER_RE.match(u):
            continue
        key = u.lower()
        if key in seen:
            continue
        seen.add(key)
        out.append(u)
        if len(out) >= _BT_TRACKER_MAX:
            break
    return out


def parse_trackers_text(text: Any) -> List[str]:
    """从文本 / HTML / Markdown 里抽出 Tracker 链接（udp/http/https），去重限量。

    兼容 ngosang/trackerslist 这类每行一条的纯文本，也兼容网页里散落的链接；
    其余内容一律忽略，不会把页面文字当成 Tracker。
    """
    raw = str(text or "")
    found = [m.rstrip(".,;") for m in
             re.findall(r"(?:udp|https?)://[^\s<>\"'`,)\]]+", raw, re.I)]
    return _bt_trackers_clean(found)


async def fetch_trackers_from_url(url: str) -> List[str]:
    """服务端拉取 Tracker 列表链接（避免浏览器 CORS），返回可用的 Tracker。"""
    u = str(url or "").strip()
    if not re.match(r"^https?://[^\s/]+", u, re.I):
        raise RqbitError("链接必须以 http:// 或 https:// 开头")
    try:
        async with httpx.AsyncClient(timeout=15.0, follow_redirects=True, **_proxy_kw(u)) as c:
            r = await c.get(u, headers={"User-Agent": "tg-files-bridge/tracker-import"})
    except httpx.HTTPError as e:
        raise RqbitError(f"拉取 Tracker 列表失败：{e}") from e
    if r.status_code != 200:
        raise RqbitError(f"拉取 Tracker 列表失败（HTTP {r.status_code}）")
    return parse_trackers_text(r.text[:200000])


def _bt_limit_norm(v: Any) -> float:
    """做种上传限速归一：<=0/非法按 0（不限），上限 1000 MB/s。"""
    if v is None or v == "":
        return 0.0
    try:
        f = float(v)
    except (TypeError, ValueError):
        return 0.0
    if f != f or f <= 0:
        return 0.0
    return min(f, 1000.0)


def bt_upload_limit_mbps() -> float:
    """做种上传限速 MB/s（0=不限）：NAS 缺省 2，VPS 缺省 0；用户显式设 0 不被改回。"""
    v = bt_config_load().get("btUploadLimitMBps")
    if v is None:
        try:
            from core.state import deployment_mode
            return 2.0 if deployment_mode() == "nas" else 0.0
        except Exception:  # noqa: BLE001
            return 0.0
    return _bt_limit_norm(v)


def _set_dotenv_line(path: str, key: str, value: str) -> bool:
    """只改/追加一行 KEY=VALUE，其余行原样保留；没有该键就追加、文件不存在就新建。"""
    lines: List[str] = []
    try:
        if os.path.exists(path):
            with open(path, encoding="utf-8", errors="replace") as f:
                lines = f.read().splitlines()
    except OSError as e:
        log.warning("读 %s 失败: %s", path, e)
        return False
    pref = key + "="
    out: List[str] = []
    hit = False
    for ln in lines:
        st = ln.strip()
        if st.startswith(pref) or st.startswith("export " + pref):
            if not hit:
                out.append(pref + value)
                hit = True
            continue
        out.append(ln)
    if not hit:
        out.append(pref + value)
    try:
        NL = chr(10)
        with open(path, "w", encoding="utf-8", newline=NL) as f:
            f.write(NL.join(out) + NL)
        return True
    except OSError as e:
        log.warning("写 %s 失败: %s", path, e)
        return False


def _sync_rqbit_ratelimit_env() -> None:
    """把做种上传限速（RQBIT_RATELIMIT_UPLOAD，字节/秒）写进 compose 同目录 .env 和 secrets/rqbit.env。

    rqbit 9.1.0 只有启动参数/环境变量，没有运行期接口 → 写了文件也要重建 rqbit 才生效；
    写不进去只记日志，不影响配置保存。容器里数据目录就是宿主 compose 目录（/data ↔ /vol1/docker/tgb），
    所以 .env 写在这里 docker compose 能读到（compose 那行 ${RQBIT_RATELIMIT_UPLOAD:-0}）。
    """
    try:
        bps_now = int(round(bt_upload_limit_mbps() * 1024 * 1024))
        _set_dotenv_line(os.path.join(paths.root(), ".env"), "RQBIT_RATELIMIT_UPLOAD", str(bps_now))
    except Exception as e:  # noqa: BLE001
        log.warning("写 compose .env（上传限速）失败: %s", e)
    try:
        path = paths.secrets("rqbit.env")
        if not os.path.exists(path):
            return
        with open(path, encoding="utf-8", errors="replace") as f:
            lines = f.read().splitlines()
        lines = [ln for ln in lines if not ln.startswith("RQBIT_RATELIMIT_UPLOAD=")]
        bps = int(round(bt_upload_limit_mbps() * 1024 * 1024))
        lines.append("RQBIT_RATELIMIT_UPLOAD=" + str(bps))
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        try:
            os.write(fd, (chr(10).join(lines) + chr(10)).encode())
        finally:
            os.close(fd)
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass
    except OSError as e:
        log.warning("写 rqbit.env（上传限速）失败: %s", e)


def _bt_config_clean(raw: Any) -> Dict[str, Any]:
    src = raw if isinstance(raw, dict) else {}
    lim = src.get("btUploadLimitMBps")
    return {
        "autoArchive": bool(src.get("autoArchive", True)),
        "keepHours": _bt_int(src.get("keepHours", 12), 12, 1, 720),
        "maxActive": _bt_int(src.get("maxActive", 3), 3, 1, 10),
        "maxQueue": _bt_int(src.get("maxQueue", 50), 50, 1, 200),
        "trackers": _bt_trackers_clean(src.get("trackers")),
        "btUploadLimitMBps": None if lim is None else _bt_limit_norm(lim),
    }


def bt_config_load() -> Dict[str, Any]:
    global _BT_CONFIG
    if _BT_CONFIG:
        return _BT_CONFIG
    data: Any = {}
    try:
        data = load_json(_BT_CONFIG_FILE)
    except (OSError, ValueError):
        data = {}
    _BT_CONFIG = _bt_config_clean(data)
    # 旧配置缺 btUploadLimitMBps：按当前形态补缺省并落盘（独立于任何一次性迁移标记）
    if _BT_CONFIG.get("btUploadLimitMBps") is None:
        try:
            from core.state import deployment_mode
            _BT_CONFIG["btUploadLimitMBps"] = 2.0 if deployment_mode() == "nas" else 0.0
        except Exception:  # noqa: BLE001
            _BT_CONFIG["btUploadLimitMBps"] = 0.0
        try:
            save_json(_BT_CONFIG_FILE, _BT_CONFIG, indent=2)
        except OSError as e:
            log.warning("BT 配置落盘失败: %s", e)
    return _BT_CONFIG


def bt_config_save(patch: Any) -> Dict[str, Any]:
    global _BT_CONFIG
    merged = dict(bt_config_load())
    if isinstance(patch, dict):
        merged.update(patch)
    _BT_CONFIG = _bt_config_clean(merged)
    try:
        save_json(_BT_CONFIG_FILE, _BT_CONFIG, indent=2)
    except OSError as e:
        log.warning("BT 配置落盘失败: %s", e)
    _sync_rqbit_ratelimit_env()  # 尽力同步 rqbit.env；实际生效需重启 rqbit（设置页有提示）
    return dict(_BT_CONFIG)


def bt_config_public() -> Dict[str, Any]:
    out = dict(bt_config_load())
    out["btUploadLimitMBps"] = bt_upload_limit_mbps()  # 缺省按形态展开后的生效配置值
    return out


# ---------------------------------------------------------------------
# 2. 任务持久化
# ---------------------------------------------------------------------
def _bt_tasks_load() -> None:
    global _BT_LOADED
    if _BT_LOADED:
        return
    _BT_LOADED = True
    try:
        data = load_json(_BT_TASKS_FILE)
    except (OSError, ValueError):
        return
    items = data.get("tasks") if isinstance(data, dict) else None
    if not isinstance(items, list):
        return
    for t in items:
        if not isinstance(t, dict):
            continue
        ih = str(t.get("info_hash") or "").lower()
        if ih:
            _BT_TASKS[ih] = t


def _bt_tasks_save() -> None:
    payload = {"tasks": list(_BT_TASKS.values()), "saved_at": time.time()}
    try:
        save_json(_BT_TASKS_FILE, payload)
    except OSError as e:
        log.warning("BT 任务落盘失败: %s", e)


def get_bt_tasks(limit: int = 100) -> Dict[str, Any]:
    _bt_tasks_load()
    try:
        limit = min(500, max(1, int(limit or 100)))
    except (TypeError, ValueError):
        limit = 100
    items = sorted(_BT_TASKS.values(), key=lambda t: float(t.get("created_at") or 0), reverse=True)
    return {
        "ok": True,
        "engine": rqbit_available(),
        "config": bt_config_public(),
        "tasks": items[:limit],
        "total": len(items),
        "active": sum(1 for t in items if t.get("state") in _STATE_ACTIVE),
    }


# ---------------------------------------------------------------------
# 3. 提交 / 取消 / 重试 / 删除
# ---------------------------------------------------------------------
def _bt_new_task(info_hash: str, name: str, total_bytes: int, files: List[Dict[str, Any]],
                 output_folder: str, source: str, remote_dir: str) -> Dict[str, Any]:
    now = time.time()
    return {
        "info_hash": info_hash,
        "name": name,
        "state": "downloading",
        "progress_bytes": 0,
        "total_bytes": int(total_bytes or 0),
        "download_speed": "",
        "file_count": len(files),
        "files": files,
        "output_folder": output_folder,
        "source": source,
        "remote_dir": remote_dir,
        "error": "",
        "created_at": now,
        "updated_at": now,
        "finished_at": 0.0,
        "archived": False,
        "archive_jobs": [],
        "local_deleted": False,
    }


def _bt_files_from_details(details: Dict[str, Any], output_folder: str) -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    raw_files = details.get("files") if isinstance(details, dict) else None
    if not isinstance(raw_files, list):
        return out
    for f in raw_files:
        if not isinstance(f, dict):
            continue
        if f.get("included") is False:
            continue
        comps = f.get("components")
        if isinstance(comps, list) and comps:
            rel = "/".join(str(c) for c in comps)
        else:
            rel = str(f.get("name") or "").replace("\\", "/")
        if not rel:
            continue
        local_path = os.path.join(output_folder, *rel.split("/"))
        out.append({
            "rel_path": rel,
            "local_path": local_path,
            "size": int(f.get("length") or 0),
        })
    return out


async def submit_bt(payload: Any, remote_dir: str = "") -> Tuple[Dict[str, Any], bool]:
    """提交磁力或 .torrent。返回 (task, duplicate)。"""
    _bt_tasks_load()
    cfg = bt_config_load()
    if not rqbit_available():
        raise RqbitError("BT 引擎未配置（缺少 rqbit 凭据）")

    trackers = list(cfg.get("trackers") or [])
    if isinstance(payload, str):
        if not magnet_valid(payload):
            raise RqbitError("磁力链接不合法：必须含 xt=urn:btih: 与 40/32 位 info_hash")
        ih = magnet_info_hash(payload)
        source = "magnet"
        # rqbit 只在入队时读 magnet 的 tr=，入队后无法追加：先补 Tracker 再交出去
        send_payload: Any = magnet_add_trackers(payload, trackers)
    elif isinstance(payload, (bytes, bytearray)):
        ih = ""
        source = "torrent"
        # 同理，.torrent 要在入队前写进 announce / announce-list（info 原样保留）
        try:
            send_payload = torrent_add_trackers(bytes(payload), trackers)
        except BencodeError as e:
            raise RqbitError(f".torrent 解析失败：{e}") from e
    else:
        raise RqbitError("不支持的种子入参")

    if ih and ih in _BT_TASKS and _BT_TASKS[ih].get("state") in _STATE_ACTIVE:
        return _BT_TASKS[ih], True

    active = sum(1 for t in _BT_TASKS.values() if t.get("state") in _STATE_ACTIVE)
    if active >= int(cfg.get("maxQueue") or _BT_MAX_QUEUE):
        raise RqbitError("BT 队列已满，请先清理任务")

    dl_dir = _dl_dir()
    os.makedirs(dl_dir, exist_ok=True)
    res = await rqbit_add(send_payload, list_only=False, output_folder=dl_dir)
    details = res.get("details") if isinstance(res, dict) else None
    details = details if isinstance(details, dict) else {}
    info_hash = str(details.get("info_hash") or ih or "").lower()
    if not info_hash:
        raise RqbitError("rqbit 未返回 info_hash，任务无法追踪")

    if info_hash in _BT_TASKS and _BT_TASKS[info_hash].get("state") in _STATE_ACTIVE:
        # 已有同种子在跑：rqbit 侧会返回同一个 torrent，直接复用本地记录
        return _BT_TASKS[info_hash], True

    name = str(details.get("name") or info_hash[:16])
    out_folder = str(details.get("output_folder") or dl_dir)
    files = _bt_files_from_details(details, out_folder)
    total = sum(int(f.get("size") or 0) for f in files)
    task = _bt_new_task(info_hash, name, total, files, out_folder, source, str(remote_dir or ""))
    task["trackers"] = list(trackers)
    try:
        task["rid"] = int(res.get("id"))
    except (TypeError, ValueError):
        task["rid"] = None
    # 并发上限：超了就先暂停，等前面的种子腾出槽位由轮询唤醒（state=queued）
    running = sum(1 for t in _BT_TASKS.values() if t.get("state") == "downloading")
    if running >= int(cfg.get("maxActive") or 1) and task["rid"] is not None:
        try:
            await rqbit_action(int(task["rid"]), "pause")
            task["state"] = "queued"
        except (RqbitError, TypeError, ValueError):
            pass
    _BT_TASKS[info_hash] = task
    _bt_tasks_save()
    log.info("BT 任务已入队 %s（%s，%d 个文件）", name, info_hash[:12], len(files))
    return task, False


async def cancel_bt_task(info_hash: str) -> bool:
    _bt_tasks_load()
    task = _BT_TASKS.get(str(info_hash or "").lower())
    if not task:
        return False
    rid = task.get("rid")
    if rid is not None:
        try:
            await rqbit_action(int(rid), "pause")
        except (RqbitError, TypeError, ValueError):
            pass
    task["state"] = "paused"
    task["download_speed"] = ""
    task["updated_at"] = time.time()
    _bt_tasks_save()
    return True


async def retry_bt_task(info_hash: str) -> bool:
    _bt_tasks_load()
    task = _BT_TASKS.get(str(info_hash or "").lower())
    if not task:
        return False
    rid = task.get("rid")
    if rid is None:
        return False
    try:
        ok = await rqbit_action(int(rid), "start")
    except (RqbitError, TypeError, ValueError):
        return False
    if ok:
        task["state"] = "downloading"
        task["error"] = ""
        task["updated_at"] = time.time()
        _bt_tasks_save()
    return ok


def _bt_prune_empty_dirs(path: str) -> None:
    """删掉 downloads 根之下的空目录（不越过根）。"""
    root = os.path.abspath(_dl_dir())
    cur = os.path.abspath(os.path.dirname(path))
    while cur.startswith(root) and cur != root:
        try:
            os.rmdir(cur)
        except OSError:
            break
        cur = os.path.dirname(cur)


def _bt_delete_task_files(task: Dict[str, Any]) -> int:
    """删掉任务记录里的每个本地文件，返回删除个数。rqbit 没有删盘接口。"""
    freed = 0
    for f in task.get("files") or []:
        lp = str(f.get("local_path") or "")
        if not lp or not os.path.isfile(lp):
            continue
        try:
            os.remove(lp)
            freed += 1
            _bt_prune_empty_dirs(lp)
        except OSError as e:
            log.warning("删除 BT 本地文件失败 %s: %s", lp, e)
    return freed


async def delete_bt_task(info_hash: str) -> Tuple[bool, str, int]:
    _bt_tasks_load()
    ih = str(info_hash or "").lower()
    task = _BT_TASKS.get(ih)
    if not task:
        return False, "任务不存在", 0
    rid = task.get("rid")
    if rid is not None:
        try:
            await rqbit_action(int(rid), "forget")
        except (RqbitError, TypeError, ValueError) as e:
            log.warning("rqbit forget 失败 %s: %s", ih[:12], e)
    freed = _bt_delete_task_files(task)
    _BT_TASKS.pop(ih, None)
    _bt_tasks_save()
    return True, f"已删除任务与 {freed} 个本地文件", freed


# ---------------------------------------------------------------------
# 4. 完成后自动归档（复用既有归档管线）
# ---------------------------------------------------------------------
def _archive_task_files(task: Dict[str, Any]) -> List[str]:
    """把已完成任务的文件逐条登记进归档队列，返回 job id 列表。"""
    try:
        from services.archive_service import _ARCHIVE_JOBS, _ARCHIVE_CONFIG, _archive_enqueue
        from core.config import (_archive_norm_dir, _archive_join, _archive_unique_name,
                                 _keyword_dir_match)
        from core.state import _archive_path_owners
    except Exception as e:  # noqa: BLE001
        log.warning("BT 归档依赖导入失败: %s", e)
        return []

    from core.state import upload_to_cloud_enabled
    if not upload_to_cloud_enabled():
        log.info("上传到网盘已关闭，跳过 BT 任务 %s", task.get("info_hash", "")[:12])
        return []
    if not bool(_ARCHIVE_CONFIG.get("autoArchive", True)):
        log.info("自动归档开关已关闭，跳过 BT 任务 %s", task.get("info_hash", "")[:12])
        return []
    if not bool(bt_config_load().get("autoArchive", True)):
        log.info("BT 自动归档开关已关闭，跳过 %s", task.get("info_hash", "")[:12])
        return []

    # 显式 remote_dir 是用户意图，不参与关键词改投（与 m3u8 / 自动扫描同一规则）
    explicit_dir = _archive_norm_dir(str(task.get("remote_dir") or ""))
    base_dir = explicit_dir or _archive_norm_dir(str(_ARCHIVE_CONFIG.get("defaultDir") or ""))
    if not base_dir or base_dir == "/":
        base_dir = "/bt"

    ih = str(task.get("info_hash") or "")
    uid = "bt-" + ih[:16]
    policy = "skip" if str(_ARCHIVE_CONFIG.get("policy") or "").lower() == "skip" else "overwrite"
    job_ids: List[str] = []

    for f in task.get("files") or []:
        lp = str(f.get("local_path") or "")
        rel = str(f.get("rel_path") or "")
        if not lp or not os.path.isfile(lp):
            continue
        name = os.path.basename(rel or lp)
        sub = posixpath.dirname(rel)
        remote_dir = base_dir
        if sub:
            cand = _archive_norm_dir(base_dir + "/" + sub)
            if cand:
                remote_dir = cand
        if not explicit_dir:
            kw_dir = _keyword_dir_match(name, base_dir=remote_dir)
            if kw_dir:
                remote_dir = kw_dir
        clean_name = _archive_unique_name(
            remote_dir, name, owner_of=_archive_path_owners(), uid=uid)
        job = {
            "id": secrets.token_hex(6),
            "unique_id": uid,
            "filename": clean_name,
            "raw_filename": name,
            "size_bytes": os.path.getsize(lp),
            "local_path": lp,
            "remote_dir": remote_dir,
            "remote_path": _archive_join(remote_dir, clean_name),
            "policy": policy,
            # 用户 m07038 第 3 条：本地要留 12h 做种，归档成功也不能删本地。
            "delete_local": False,
            "state": "queued",
            "progress": 0,
            "error": "",
            "created_at": time.time(),
            "updated_at": time.time(),
            "archived_at": 0.0,
            "auto": True,
            "auto_attempts": 1,
            "rule_id": "bt",
        }
        _ARCHIVE_JOBS[job["id"]] = job
        try:
            _archive_enqueue(job)
            job_ids.append(job["id"])
        except Exception as e:  # noqa: BLE001
            log.warning("BT 归档入队失败 %s: %s", name, e)
    if job_ids:
        log.info("BT 任务 %s 已入队归档 %d 个文件", ih[:12], len(job_ids))
    else:
        log.warning("BT 任务 %s 没有可归档的文件", ih[:12])
    return job_ids


# ---------------------------------------------------------------------
# 5. 轮询一轮（进度 / 完成 / 保留期 / 磁盘告急）
# ---------------------------------------------------------------------
def _bt_progress_update(task: Dict[str, Any], st: Dict[str, Any]) -> bool:
    changed = False
    total = int(st.get("total_bytes") or 0)
    prog = int(st.get("progress_bytes") or 0)
    if total and total != int(task.get("total_bytes") or 0):
        task["total_bytes"] = total
        changed = True
    if prog != int(task.get("progress_bytes") or 0):
        task["progress_bytes"] = prog
        changed = True
    live = st.get("live") if isinstance(st.get("live"), dict) else {}
    spd = live.get("download_speed") if isinstance(live, dict) else None
    human = str((spd or {}).get("human_readable") or "") if isinstance(spd, dict) else ""
    if human != str(task.get("download_speed") or ""):
        task["download_speed"] = human
        changed = True
    err = str(st.get("error") or "")
    if err and err != str(task.get("error") or ""):
        task["error"] = err
        changed = True
    return changed


def _bt_is_finished(st: Dict[str, Any]) -> bool:
    if bool(st.get("finished")):
        return True
    total = int(st.get("total_bytes") or 0)
    prog = int(st.get("progress_bytes") or 0)
    return bool(total) and prog >= total


async def _bt_expire_task(task: Dict[str, Any], reason: str) -> None:
    rid = task.get("rid")
    if rid is not None:
        try:
            await rqbit_action(int(rid), "forget")
        except (RqbitError, TypeError, ValueError):
            pass
    freed = _bt_delete_task_files(task)
    task["local_deleted"] = True
    task["state"] = "expired"
    task["download_speed"] = ""
    task["updated_at"] = time.time()
    log.info("BT 任务 %s 本地文件已清理（%s，%d 个文件）",
             str(task.get("info_hash") or "")[:12], reason, freed)


async def bt_sweep_once() -> None:
    """轮询一轮：刷进度、判完成并归档、处理保留期与磁盘告急。"""
    _bt_tasks_load()
    cfg = bt_config_load()
    if not rqbit_available():
        return
    try:
        items = await rqbit_list()
    except RqbitError as e:
        log.debug("BT 轮询跳过（rqbit 不可达）: %s", e)
        return

    id_map: Dict[str, int] = {}
    for it in items:
        if not isinstance(it, dict):
            continue
        ih = str(it.get("info_hash") or "").lower()
        try:
            rid = int(it.get("id"))
        except (TypeError, ValueError):
            continue
        if ih:
            id_map[ih] = rid

    changed = False

    # 并发上限：有槽位就把最早排队的种子放出来
    max_active = int(cfg.get("maxActive") or 1)
    running = sum(1 for t in _BT_TASKS.values() if t.get("state") == "downloading")
    waiting = [t for t in _BT_TASKS.values() if t.get("state") == "queued"]
    waiting.sort(key=lambda x: float(x.get("created_at") or 0))
    for task in waiting:
        if running >= max_active:
            break
        wid = task.get("rid")
        if wid is None:
            continue
        try:
            if await rqbit_action(int(wid), "start"):
                task["state"] = "downloading"
                task["updated_at"] = time.time()
                running += 1
                changed = True
        except (RqbitError, TypeError, ValueError):
            continue

    for ih, task in list(_BT_TASKS.items()):
        state = str(task.get("state") or "")
        if state not in _STATE_ACTIVE:
            continue
        rid = id_map.get(ih)
        if rid is None:
            # rqbit 重启后清单还在则能补回；彻底不在清单里说明被 forget 了
            if state == "downloading" and not task.get("rid"):
                task["state"] = "error"
                task["error"] = "种子不在 rqbit 清单中（引擎可能重启过）"
                changed = True
            continue
        if task.get("rid") != rid:
            task["rid"] = rid
            changed = True
        try:
            st = await rqbit_stat(rid)
        except RqbitError:
            continue
        if _bt_progress_update(task, st):
            changed = True
        task["updated_at"] = time.time()
        if _bt_is_finished(st):
            task["state"] = "done"
            task["progress_bytes"] = int(st.get("progress_bytes") or task.get("progress_bytes") or 0)
            task["finished_at"] = time.time()
            task["download_speed"] = ""
            changed = True
            if not task.get("archived"):
                jobs = _archive_task_files(task)
                task["archived"] = bool(jobs)
                task["archive_jobs"] = jobs
            log.info("BT 任务完成 %s", str(task.get("name") or ih[:12]))
    if changed:
        _bt_tasks_save()

    # 保留期：完成超过 keepHours 的，删本地文件（云端已归档，做种结束）
    try:
        keep = float(cfg.get("keepHours") or 12) * 3600.0
    except (TypeError, ValueError):
        keep = 12 * 3600.0
    now = time.time()
    for task in list(_BT_TASKS.values()):
        if task.get("state") != "done" or task.get("local_deleted"):
            continue
        fin = float(task.get("finished_at") or 0)
        if fin and now - fin >= keep:
            await _bt_expire_task(task, "保留期到期")
            changed = True

    # 磁盘告急：先删「较早完成」的种子，腾到水位线以上就停
    try:
        from services.watermark_service import _get_disk_free_gb
        free_gb = _get_disk_free_gb()
    except Exception:  # noqa: BLE001
        free_gb = 0.0
    if free_gb and free_gb < _BT_DISK_FREE_FLOOR_GB:
        done = [t for t in _BT_TASKS.values()
                if t.get("state") == "done" and not t.get("local_deleted")]
        done.sort(key=lambda x: float(x.get("finished_at") or x.get("created_at") or 0))
        for task in done:
            await _bt_expire_task(task, "磁盘告急，优先清理较早完成的种子")
            changed = True
            try:
                from services.watermark_service import _get_disk_free_gb as _f
                if _f() >= _BT_DISK_FREE_FLOOR_GB:
                    break
            except Exception:  # noqa: BLE001
                break
    if changed:
        _bt_tasks_save()


async def bt_loop() -> None:
    """后台常驻：每 3 秒一轮。异常吞掉记日志，绝不让循环退出。"""
    log.info("BT 轮询循环启动（间隔 %.0fs）", _BT_POLL_INTERVAL)
    while True:
        try:
            await bt_sweep_once()
        except Exception as e:  # noqa: BLE001
            log.warning("BT 轮询异常: %s", e)
        await asyncio.sleep(_BT_POLL_INTERVAL)


async def bt_engine_status() -> Dict[str, Any]:
    return {
        "configured": rqbit_available(),
        "alive": await rqbit_ping() if rqbit_available() else False,
        "config": bt_config_public(),
        # 做种上传限速读回：uploadLimitMBps=设置值；是否已在 rqbit 进程生效无法探测 → null（不瞎报）
        "uploadLimitMBps": bt_upload_limit_mbps(),
        "uploadLimitEffective": None,
    }
