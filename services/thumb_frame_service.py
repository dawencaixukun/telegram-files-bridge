# -*- coding: utf-8 -*-
"""
services/thumb_frame_service.py — 白图/黑图缩略图检测与抽帧替换
================================================================
有些视频上传者没设封面，TG 自动截第一帧当缩略图，恰好是白屏/黑屏/
纯色片头，卡片上就是一张废图，视频本身有内容。本模块：

1. 检测：缩略图字节算灰度均值/标准差，近全白、近全黑、近纯色低方差
   判定为废图（阈值保守，正常暗场图方差远高于阈值，不误杀）。
   判定按 uid 缓存（内存 + cache/frame_thumbs/verdicts.json），不重复算。
2. 替换链：抽帧缓存（cache/frame_thumbs/<sha1(uid)>.jpg）
   → 本地文件 ffmpeg 抽帧 → 已归档云端文件现取 OpenList 直链、
     ffmpeg -ss 在 -i 前 HTTP Range 分段抽帧（不整文件下载）
   → 都失败返回 None，调用方退回原图/占位，不报错。
3. 选帧：按时长 10%/25%/50%（未知 5s/15s/30s）多点抽，挑方差最高帧；
   抽出的帧本身也是废图（全白/全黑）则不采用。
4. 并发：信号量 4 + 同 uid 去重；整体超时 30s；直链签名不入日志。
5. 缓存上限 1000 条 / 200MB，超限删最旧。
"""
import asyncio
import hashlib
import io
import math
import os
import re
import shutil
import sqlite3
import time
import uuid
from typing import Any, Dict, List, Optional, Tuple

from core import paths
from services.thumb_common import VIDEO_EXTS, ffmpeg_bin, grab_frame
from core.logging import log
from core.state_io import load_json, load_json_or, save_json

# ---- 判定阈值（保守）----
# 灰度 0..255。纯白帧 mean≈255 std≈0；纯黑 mean≈0 std≈0；纯色片头
# std≈0。正常暗场/夜景图 mean 可以很低，但 std 通常 >10；带字幕/Logo
# 的片头 std 也 >5。故：std<=2.5 且 mean 近极值 → 白/黑废图；
# std<=1.2（几乎严格纯色）→ 纯色废图。两者都远离正常图分布。
_BLANK_STD_EXTREME = 2.5
_BLANK_MEAN_WHITE = 242.0
_BLANK_MEAN_BLACK = 12.0
_BLANK_STD_PURE = 1.2

_CACHE_MAX_FILES = 1000
_CACHE_MAX_BYTES = 200 * 1024 * 1024
_EXTRACT_TOTAL_TIMEOUT = 30.0
_EXTRACT_POINT_TIMEOUT = 12.0
_SEM = asyncio.Semaphore(4)
_inflight: Dict[str, asyncio.Task] = {}
_verdicts: Dict[str, bool] = {}
_verdicts_loaded = False
_VIDEO_EXTS = VIDEO_EXTS


def _cache_dir() -> str:
    return paths.cache("frame_thumbs")


def _cache_path(uid: str) -> str:
    key = hashlib.sha1(str(uid).encode("utf-8", "replace")).hexdigest()
    return os.path.join(_cache_dir(), key + ".jpg")


def _ffmpeg_bin() -> str:
    return ffmpeg_bin()


# ---------------- 图像统计与废图判定 ----------------

def image_stats(data: bytes) -> Optional[Tuple[float, float]]:
    """图片字节 → (灰度均值, 标准差)；解不了返回 None。

    优先 Pillow（装了就用），否则 ffmpeg 解码成 64x64 灰度 raw。
    同步函数，调用方在事件循环里直接用时数据量只是缩略图级。
    """
    if not data:
        return None
    try:
        from PIL import Image  # type: ignore
        img = Image.open(io.BytesIO(data)).convert("L").resize((64, 64))
        px = list(img.getdata())
    except Exception:
        px = _stats_via_ffmpeg(data)
        if px is None:
            return None
    if not px:
        return None
    mean = sum(px) / len(px)
    var = sum((p - mean) ** 2 for p in px) / len(px)
    return mean, math.sqrt(var)


def _stats_via_ffmpeg(data: bytes) -> Optional[List[int]]:
    bin_path = _ffmpeg_bin()
    if not bin_path:
        return None
    import subprocess
    try:
        proc = subprocess.run(
            [bin_path, "-hide_banner", "-loglevel", "error",
             "-i", "pipe:0", "-vf", "scale=64:64,format=gray",
             "-frames:v", "1", "-f", "rawvideo", "pipe:1"],
            input=data, stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL, timeout=10)
    except Exception:
        return None
    if proc.returncode != 0 or len(proc.stdout) < 100:
        return None
    return list(proc.stdout)


def is_blank_stats(mean: float, std: float) -> bool:
    """近全白 / 近全黑 / 近纯色 → 废图。阈值见模块头，保守防误杀暗场。"""
    if std <= _BLANK_STD_PURE:
        return True
    if std <= _BLANK_STD_EXTREME and (mean >= _BLANK_MEAN_WHITE
                                      or mean <= _BLANK_MEAN_BLACK):
        return True
    return False


def is_blank_image(data: bytes) -> bool:
    st = image_stats(data)
    if st is None:
        return False  # 解不了不当废图，退回原图
    return is_blank_stats(st[0], st[1])


def _verdicts_file() -> str:
    return os.path.join(_cache_dir(), "verdicts.json")


def _load_verdicts() -> None:
    global _verdicts_loaded
    if _verdicts_loaded:
        return
    _verdicts_loaded = True
    try:
        raw = load_json(_verdicts_file())
        if isinstance(raw, dict):
            _verdicts.update({str(k): bool(v) for k, v in raw.items()})
    except Exception:
        pass


def _save_verdicts() -> None:
    try:
        save_json(_verdicts_file(), _verdicts)
    except Exception:
        pass


def thumb_is_blank(uid: str, data: bytes) -> bool:
    """带 uid 缓存的废图判定：同一缩略图只算一次。"""
    _load_verdicts()
    key = str(uid or "")
    if key and key in _verdicts:
        return _verdicts[key]
    blank = is_blank_image(data)
    if key:
        if len(_verdicts) >= 5000:
            _verdicts.pop(next(iter(_verdicts)), None)
        _verdicts[key] = blank
        _save_verdicts()
    return blank


# ---------------- 抽帧 ----------------

def seek_points(duration: Any) -> List[float]:
    try:
        d = float(duration or 0)
    except (TypeError, ValueError):
        d = 0.0
    if d > 20:
        return [round(d * f, 2) for f in (0.10, 0.25, 0.50)]
    if d > 3:
        return [round(d * f, 2) for f in (0.25, 0.50, 0.75)]
    return [5.0, 15.0, 30.0]


async def _grab_one(bin_path: str, src: str, seek: float,
                    dst: str, timeout: float) -> bool:
    """-ss 在 -i 前：本地快速定位；HTTP 直链走 Range 分段，不整下。"""
    return await grab_frame(bin_path, src, dst, seek, timeout)


async def extract_best_frame(src: str, duration: Any = 0,
                             total_timeout: float = _EXTRACT_TOTAL_TIMEOUT
                             ) -> Optional[Tuple[bytes, float]]:
    """多点抽帧挑方差最高且非废图的一帧 → (jpeg 字节, std)；失败 None。"""
    bin_path = _ffmpeg_bin()
    if not bin_path or not src:
        return None
    deadline = time.monotonic() + total_timeout
    best: Optional[Tuple[bytes, float]] = None
    tmpdir = _cache_dir()
    try:
        os.makedirs(tmpdir, exist_ok=True)
    except OSError:
        return None
    for i, seek in enumerate(seek_points(duration)):
        remain = deadline - time.monotonic()
        if remain <= 1:
            break
        dst = os.path.join(tmpdir, f".grab-{os.getpid()}-{i}-{int(time.time()*1000)}.jpg")
        try:
            ok = await _grab_one(bin_path, src, seek, dst,
                                 min(_EXTRACT_POINT_TIMEOUT, remain))
            if not ok:
                continue
            with open(dst, "rb") as fh:
                data = fh.read()
            st = image_stats(data)
            if st is None or is_blank_stats(st[0], st[1]):
                continue
            if best is None or st[1] > best[1]:
                best = (data, st[1])
        except (OSError, ValueError, asyncio.TimeoutError) as exc:
            log.debug("browse frame cover: 单点抽帧失败（%s）", type(exc).__name__)
            continue
        finally:
            try:
                os.remove(dst)
            except OSError:
                pass
    return best


def _prune_cache() -> None:
    try:
        names = [n for n in os.listdir(_cache_dir()) if n.endswith(".jpg")]
    except OSError:
        return
    rows = []
    total = 0
    for n in names:
        p = os.path.join(_cache_dir(), n)
        try:
            st = os.stat(p)
        except OSError:
            continue
        rows.append((st.st_mtime, st.st_size, p))
        total += st.st_size
    rows.sort()
    while rows and (len(rows) > _CACHE_MAX_FILES or total > _CACHE_MAX_BYTES):
        _mt, size, p = rows.pop(0)
        try:
            os.remove(p)
            total -= size
        except OSError:
            pass


def _store_cache(uid: str, data: bytes) -> None:
    if not uid or not data:
        return
    try:
        os.makedirs(_cache_dir(), exist_ok=True)
        dst = _cache_path(uid)
        tmp = dst + ".tmp"
        with open(tmp, "wb") as fh:
            fh.write(data)
        os.replace(tmp, dst)
        _prune_cache()
    except OSError:
        pass


def cached_frame(uid: str) -> Optional[bytes]:
    if not uid:
        return None
    try:
        with open(_cache_path(uid), "rb") as fh:
            data = fh.read()
        return data or None
    except OSError:
        return None


# ---------------- 来源定位 ----------------

def _is_video(name: str, mime: str = "", type_: str = "") -> bool:
    if str(mime or "").lower().startswith("video/"):
        return True
    if str(type_ or "").lower() in ("video", "animation"):
        return True
    return os.path.splitext(str(name or ""))[1].lower() in _VIDEO_EXTS


def _lookup_source(uid: str, chat: Any = None, msg: Any = None) -> Dict[str, Any]:
    """uid（可能是缩略图 uid 或主文件 uid）→ {main_uid, local_path,
    remote_path, duration, name, mime, type}。查不到返回 {}。"""
    uid = str(uid or "").strip()
    if not uid:
        return {}
    out: Dict[str, Any] = {"main_uid": uid, "local_path": "",
                           "remote_path": "", "duration": 0,
                           "name": "", "mime": "", "type": ""}
    # 1) Kurigram 索引：thumb_unique_id / unique_id / chat+msg 三路
    db = paths.backends(os.path.join("backend-kurigram", "index.db"))
    if os.path.isfile(db):
        try:
            conn = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=3)
            conn.row_factory = sqlite3.Row
            row = conn.execute(
                "SELECT * FROM files WHERE thumb_unique_id=? OR unique_id=? "
                "LIMIT 1", (uid, uid)).fetchone()
            if row is None and chat not in (None, "") and msg not in (None, ""):
                row = conn.execute(
                    "SELECT * FROM files WHERE chat_id=? AND message_id=? "
                    "LIMIT 1", (int(chat), int(msg))).fetchone()
            conn.close()
            if row is not None:
                r = dict(row)
                out.update({
                    "main_uid": str(r.get("unique_id") or uid),
                    "local_path": str(r.get("local_path") or ""),
                    "duration": r.get("duration") or 0,
                    "name": str(r.get("file_name") or ""),
                    "mime": str(r.get("mime_type") or ""),
                    "type": str(r.get("type") or ""),
                })
        except Exception:
            pass
    # 2) 归档台账 / 已下载台账（主 uid 查；云端路径在这里）
    try:
        from core.state import _archive_registry_lookup, _downloaded_registry_get
        main_uid = out["main_uid"]
        job = _archive_registry_lookup(main_uid) or _archive_registry_lookup(uid)
        if isinstance(job, dict):
            out["remote_path"] = str(job.get("remote_path") or "")
            out["name"] = out["name"] or str(job.get("filename") or "")
            if not out["local_path"]:
                out["local_path"] = str(job.get("local_path") or "")
        hist = _downloaded_registry_get(main_uid) or _downloaded_registry_get(uid)
        if isinstance(hist, dict):
            out["remote_path"] = out["remote_path"] or str(hist.get("cloud_path") or "")
            out["name"] = out["name"] or str(hist.get("filename") or "")
            if not out["local_path"]:
                out["local_path"] = str(hist.get("local_path") or "")
    except Exception:
        pass
    # 本地路径容器前缀换算（/app/data → app-data 根）
    lp = out["local_path"]
    if lp and not os.path.isfile(lp):
        for pref in ("/app/data/", "/data/"):
            if lp.startswith(pref):
                cand = os.path.join(paths.root(), lp[len(pref):])
                if os.path.isfile(cand):
                    out["local_path"] = cand
                break
    return out


async def _cloud_direct_url(remote_path: str) -> str:
    """现取 OpenList 直链（签名会过期，不缓存、不入日志）。"""
    try:
        from services.openlist_service import openlist_stream_url
        res = await openlist_stream_url(remote_path)
        if isinstance(res, dict):
            url = str(res.get("url") or "")
            # directUrl 是 Web 界面定位页，不是媒体流；url 退化成它时不用
            if url and url != str(res.get("directUrl") or ""):
                return url
    except Exception:
        pass
    return ""


async def _resolve_frame(uid: str, chat: Any, msg: Any) -> Optional[bytes]:
    src_info = _lookup_source(uid, chat, msg)
    main_uid = str(src_info.get("main_uid") or uid)
    for key in (uid, main_uid):
        hit = cached_frame(key)
        if hit:
            return hit
    if not _is_video(src_info.get("name", ""), src_info.get("mime", ""),
                     src_info.get("type", "")):
        # 来源未知时（查不到记录）不抽：不知道是不是视频、文件在哪
        if not src_info.get("local_path") and not src_info.get("remote_path"):
            return None
    duration = src_info.get("duration") or 0
    frame: Optional[Tuple[bytes, float]] = None
    local = str(src_info.get("local_path") or "")
    if local and os.path.isfile(local):
        frame = await extract_best_frame(local, duration)
    if frame is None and src_info.get("remote_path"):
        url = await _cloud_direct_url(str(src_info["remote_path"]))
        if url:
            frame = await extract_best_frame(url, duration)
    if frame is None:
        return None
    _store_cache(main_uid, frame[0])
    if uid != main_uid:
        _store_cache(uid, frame[0])
    log.info("thumb frame: 抽帧替换 %s（std=%.1f, %d 字节）",
             str(uid)[:24], frame[1], len(frame[0]))
    return frame[0]


async def frame_replacement(uid: str, chat: Any = None,
                            msg: Any = None) -> Optional[bytes]:
    """白图/无图的抽帧替换字节；做不到返回 None（调用方退回原图）。

    同 uid 去重 + 信号量 4，防一页白图同时抽帧风暴。
    """
    key = str(uid or "")
    if not key:
        return None
    hit = cached_frame(key)
    if hit:
        return hit
    task = _inflight.get(key)
    if task is None:
        async def _run() -> Optional[bytes]:
            async with _SEM:
                return await _resolve_frame(key, chat, msg)
        task = asyncio.create_task(_run())
        _inflight[key] = task
        task.add_done_callback(lambda _t: _inflight.pop(key, None))
    try:
        return await asyncio.wait_for(asyncio.shield(task),
                                      timeout=_EXTRACT_TOTAL_TIMEOUT + 15)
    except Exception:
        return None


# ---------------- 云端归档无图补帧 ----------------
# 云端卡片三路缩略图（TG /preview、网盘原生 thumb、minithumbnail）全缺时
# 落扩展名占位。这里按云端路径补：直链 Range 分段抽帧（不整下、不依赖
# 任何视觉 API 配置），结果进同一 frame_thumbs 缓存（1000 条/200MB 上限）。
# 后台队列并发 2 + 同路径去重 + 队列上限，页面渲染只入队不等；
# 抽帧失败记冷却 1 小时，避免每次打开页面都重试打 OpenList/ffmpeg。
_CLOUD_SEM = asyncio.Semaphore(2)
_CLOUD_QUEUE_MAX = 120
_CLOUD_FAIL_COOLDOWN = 3600.0
_cloud_inflight: Dict[str, asyncio.Task] = {}
_cloud_failed: Dict[str, float] = {}


def cloud_frame_key(remote_path: str) -> str:
    return "cloudpath:" + str(remote_path or "").strip()


def cached_cloud_frame(remote_path: str) -> Optional[bytes]:
    if not str(remote_path or "").strip():
        return None
    return cached_frame(cloud_frame_key(remote_path))


def has_cached_cloud_frame(remote_path: str) -> bool:
    """云端补帧缓存是否存在（只 stat 不读字节，供卡片渲染判优先源）。"""
    rp = str(remote_path or "").strip()
    if not rp:
        return False
    try:
        p = _cache_path(cloud_frame_key(rp))
        return os.path.isfile(p) and os.path.getsize(p) > 0
    except Exception:
        return False


async def _run_cloud_frame(remote_path: str, local_path: str = "",
                           force: bool = False) -> Optional[bytes]:
    key = cloud_frame_key(remote_path)
    try:
        async with _CLOUD_SEM:
            hit = cached_frame(key)
            if hit and not force:
                return hit
            frame: Optional[Tuple[bytes, float]] = None
            if local_path and os.path.isfile(local_path):
                frame = await extract_best_frame(local_path, 0)
            if frame is None:
                url = await _cloud_direct_url(remote_path)
                if url:
                    frame = await extract_best_frame(url, 0)
            if frame is None:
                _cloud_failed[key] = time.monotonic()
                return None
            _store_cache(key, frame[0])
            _cloud_failed.pop(key, None)
            log.info("thumb frame: 云端无图补帧 %s（std=%.1f, %d 字节）",
                     remote_path[-48:], frame[1], len(frame[0]))
            return frame[0]
    except Exception:
        _cloud_failed[key] = time.monotonic()
        return None


def schedule_cloud_frame(remote_path: str, filename: str = "",
                         local_path: str = "", force: bool = False) -> bool:
    """无图云端视频入队后台抽帧；已缓存/冷却中/队列满返回 False。

    同步函数（页面渲染路径调用）：只入队，不等结果、不阻塞页面。
    须在事件循环内调用。
    """
    rp = str(remote_path or "").strip()
    if not rp or not _is_video(filename or rp):
        return False
    if cached_cloud_frame(rp) and not force:
        return False
    key = cloud_frame_key(rp)
    if key in _cloud_inflight:
        return True
    failed_at = _cloud_failed.get(key)
    if not force and failed_at is not None and (time.monotonic() - failed_at) < _CLOUD_FAIL_COOLDOWN:
        return False
    if len(_cloud_inflight) >= _CLOUD_QUEUE_MAX:
        return False
    try:
        task = asyncio.get_running_loop().create_task(
            _run_cloud_frame(rp, local_path, force))
    except RuntimeError:
        return False
    _cloud_inflight[key] = task
    task.add_done_callback(lambda _t, k=key: _cloud_inflight.pop(k, None))
    return True


async def cloud_frame_thumb(remote_path: str, filename: str = "",
                            local_path: str = "",
                            wait_timeout: float = 25.0,
                            force: bool = False) -> Optional[bytes]:
    """云端补帧图字节：缓存命中直出；未命中入队并等一小会儿
    （只等这张 <img> 请求，不阻塞页面），超时返回 None 退占位，
    后台继续抽，下次打开命中缓存。"""
    rp = str(remote_path or "").strip()
    if not rp or not _is_video(filename or rp):
        return None
    hit = cached_cloud_frame(rp)
    if hit and not force:
        return hit
    if not schedule_cloud_frame(rp, filename, local_path, force=force):
        return cached_cloud_frame(rp)
    task = _cloud_inflight.get(cloud_frame_key(rp))
    if task is None:
        return cached_cloud_frame(rp)
    try:
        return await asyncio.wait_for(asyncio.shield(task),
                                      timeout=max(0.1, wait_timeout))
    except Exception:
        return cached_cloud_frame(rp)



# ---------------- 云端批量抽帧补图（页面选择模式） ----------------
_cloud_batches: Dict[str, Dict[str, Any]] = {}
_CLOUD_BATCH_MAX_ITEMS = 300


def start_cloud_frame_batch(items: List[Dict[str, str]],
                            force: bool = False) -> Dict[str, Any]:
    """启动批量补图：items=[{path,filename,local_path}]，路径已由路由层
    按归档台账校验。2 个 worker 并行（与 _CLOUD_SEM 一致），逐项记状态
    供前端轮询进度；已缓存且不强制的直接记 done(cached)。"""
    seen = set()
    rows = []
    for it in items[:_CLOUD_BATCH_MAX_ITEMS]:
        rp = str(it.get("path") or "").strip()
        if not rp or rp in seen:
            continue
        seen.add(rp)
        rows.append({"path": rp, "filename": str(it.get("filename") or ""),
                     "local_path": str(it.get("local_path") or ""),
                     "state": "pending", "cached": False})
    batch_id = uuid.uuid4().hex[:12]
    batch = {"id": batch_id, "force": bool(force), "items": rows,
             "created": time.time(), "finished": False}
    _cloud_batches[batch_id] = batch
    # 只保留最近 20 个批次状态，防内存无限涨
    while len(_cloud_batches) > 20:
        _cloud_batches.pop(next(iter(_cloud_batches)), None)

    async def _worker(queue: "asyncio.Queue[Dict[str, Any]]") -> None:
        while True:
            try:
                row = queue.get_nowait()
            except asyncio.QueueEmpty:
                return
            row["state"] = "running"
            try:
                if not force and cached_cloud_frame(row["path"]):
                    row["state"] = "done"
                    row["cached"] = True
                    continue
                data = await cloud_frame_thumb(
                    row["path"], row["filename"], row["local_path"],
                    wait_timeout=90.0, force=force)
                row["state"] = "done" if data else "failed"
            except Exception:
                row["state"] = "failed"
            finally:
                queue.task_done()

    async def _run_batch() -> None:
        queue: "asyncio.Queue[Dict[str, Any]]" = asyncio.Queue()
        for row in rows:
            queue.put_nowait(row)
        await asyncio.gather(_worker(queue), _worker(queue))
        batch["finished"] = True

    if rows:
        asyncio.get_running_loop().create_task(_run_batch())
    else:
        batch["finished"] = True
    return cloud_frame_batch_status(batch_id) or {"id": batch_id, "total": 0}


def cloud_frame_batch_status(batch_id: str) -> Optional[Dict[str, Any]]:
    batch = _cloud_batches.get(str(batch_id or ""))
    if batch is None:
        return None
    items = batch["items"]
    done = sum(1 for r in items if r["state"] == "done")
    failed = sum(1 for r in items if r["state"] == "failed")
    running = sum(1 for r in items if r["state"] == "running")
    return {"id": batch["id"], "force": batch["force"],
            "total": len(items), "done": done, "failed": failed,
            "running": running, "pending": len(items) - done - failed - running,
            "finished": bool(batch["finished"]),
            "items": [{"path": r["path"], "state": r["state"],
                       "cached": r["cached"]} for r in items]}


async def preextract_for_archive(uid: str, local_path: str,
                                 filename: str = "", mime: str = "") -> bool:
    """归档完成、删本地前预抽帧存缓存；非视频/已缓存直接跳过。"""
    if not uid or not local_path or not os.path.isfile(local_path):
        return False
    if not _is_video(filename or local_path, mime):
        return False
    if cached_frame(uid):
        return True
    try:
        async with _SEM:
            frame = await extract_best_frame(local_path, 0)
    except Exception:
        return False
    if frame is None:
        return False
    _store_cache(uid, frame[0])
    log.info("thumb frame: 归档预抽帧 %s（std=%.1f）", str(uid)[:24], frame[1])
    return True


# ---------------- 云端详情：多帧候选选封面 ----------------
# 详情弹窗里一次抽 6 帧均匀候选，用户点哪张哪张就是封面：写入同一
# frame_thumbs 缓存（cloudpath 键），卡片刷新优先显示抽帧图的既有逻辑
# 直接生效。抽帧后台化：点「抽多帧」即启动后台任务，可关弹窗/离开页面；
# 候选落 cache/cover_candidates/<sha1(path)>/（meta.json + frame-*.jpg），
# 重启不丢，回来打开详情直接看到网格再选。同一视频进行中不重复抽；
# 最多保留 50 个视频的候选，超限删最旧。重启时未抽完的标 failed 可重抽。
_COVER_COUNT = 6
_COVER_JOB_MAX = 50
_COVER_TTL = 3600.0  # 候选抽好 1 小时没选封面自动删（已选的不删）
_cover_tasks: Dict[str, asyncio.Task] = {}


def candidate_seek_points(duration: Any, batch: int = 0,
                          count: int = _COVER_COUNT) -> List[float]:
    """6 帧均匀取点；batch>0 时整体错开半个间隔，换一批是新画面。

    时长未知退回固定时间点（同样按 batch 错开），短视频抽不到的点
    自然失败、候选少几张，不报错。
    """
    try:
        d = float(duration or 0)
    except (TypeError, ValueError):
        d = 0.0
    try:
        b = max(0, int(batch or 0))
    except (TypeError, ValueError):
        b = 0
    if d > 12:
        # 间隔 1/(count+1)，batch 错开以 0.5 个间隔为步长循环
        step = 1.0 / (count + 1)
        offset = step * (0.5 + 0.5 * (b % 2)) + step * 0.23 * ((b // 2) % 3)
        points = []
        for i in range(count):
            frac = offset + step * i
            if frac >= 0.97:
                frac -= step * count
            points.append(round(max(0.5, d * frac), 2))
        return sorted(points)
    base = [3.0, 10.0, 20.0, 40.0, 80.0, 160.0][:count]
    return [round(p + b * 7.0, 2) for p in base]


async def probe_duration(src: str, timeout: float = 25.0) -> float:
    """ffprobe 探时长（本地文件/HTTP 直链 Range 读元数据，不整下）。"""
    from services.thumb_common import ffprobe_bin as _ffprobe_bin
    probe = _ffprobe_bin()
    if not probe or not src:
        return 0.0
    try:
        proc = await asyncio.create_subprocess_exec(
            probe, "-v", "error", "-show_entries", "format=duration",
            "-of", "csv=p=0", src, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL)
        out, _ = await asyncio.wait_for(proc.communicate(), timeout=timeout)
        return max(0.0, float(out.decode().strip() or 0))
    except Exception:
        return 0.0


async def extract_candidate_frames(src: str, duration: Any = 0,
                                   batch: int = 0,
                                   point_timeout: float = 20.0,
                                   total_timeout: float = 90.0
                                   ) -> List[Dict[str, Any]]:
    """抽 6 帧候选（并发 2、单帧超时 20s）：[{seek,data,blank}]。

    废图帧不丢弃只标记 blank——全是白/黑片头时用户仍能自己挑；
    抽不到的点跳过。
    """
    bin_path = _ffmpeg_bin()
    if not bin_path or not src:
        return []
    points = candidate_seek_points(duration, batch)
    sem = asyncio.Semaphore(2)
    tmpdir = _cache_dir()
    try:
        os.makedirs(tmpdir, exist_ok=True)
    except OSError:
        return []

    async def _one(i: int, seek: float) -> Optional[Dict[str, Any]]:
        dst = os.path.join(
            tmpdir, f".cover-{os.getpid()}-{i}-{int(time.time()*1000)}.jpg")
        try:
            async with sem:
                ok = await _grab_one(bin_path, src, seek, dst, point_timeout)
            if not ok:
                return None
            with open(dst, "rb") as fh:
                data = fh.read()
            if not data:
                return None
            st = image_stats(data)
            blank = bool(st and is_blank_stats(st[0], st[1]))
            return {"seek": seek, "data": data, "blank": blank}
        except Exception:
            return None
        finally:
            try:
                os.remove(dst)
            except OSError:
                pass

    try:
        results = await asyncio.wait_for(
            asyncio.gather(*[_one(i, s) for i, s in enumerate(points)]),
            timeout=total_timeout)
    except Exception:
        return []
    return [r for r in results if r]


def _cover_key(remote_path: str) -> str:
    return hashlib.sha1(str(remote_path).encode("utf-8", "replace")).hexdigest()


def _cover_dir(remote_path: str) -> str:
    return os.path.join(paths.cache("cover_candidates"), _cover_key(remote_path))


def _cover_expired(meta: Dict[str, Any]) -> bool:
    """done 且没选过封面、抽好超过 1 小时 → 过期待删。"""
    if meta.get("state") != "done" or meta.get("picked"):
        return False
    try:
        return time.time() - float(meta.get("created") or 0) > _COVER_TTL
    except (TypeError, ValueError):
        return False


def _cover_meta(remote_path: str) -> Optional[Dict[str, Any]]:
    meta = load_json_or(os.path.join(_cover_dir(remote_path), "meta.json"), None)
    if not isinstance(meta, dict) or meta.get("path") != remote_path:
        return None
    if _cover_expired(meta):
        # 打开详情/查状态时过期检查：删候选图，状态回 expired 提示重抽
        shutil.rmtree(_cover_dir(remote_path), ignore_errors=True)
        return {"path": remote_path, "state": "expired", "batch": 0,
                "duration": 0.0, "items": [],
                "error": "候选已过期删除（1 小时未选封面），重新抽一批",
                "created": meta.get("created") or 0}
    # 重启后内存任务没了但 meta 还 running = 已中断，标失败可重抽
    if meta.get("state") == "running" and remote_path not in _cover_tasks:
        meta["state"] = "failed"
        meta["error"] = "抽帧被服务重启中断，可重新抽"
    return meta


def _save_cover_meta(remote_path: str, meta: Dict[str, Any]) -> None:
    d = _cover_dir(remote_path)
    os.makedirs(d, exist_ok=True)
    meta["updated"] = time.time()
    save_json(os.path.join(d, "meta.json"), meta)


def _prune_cover_jobs() -> None:
    base = paths.cache("cover_candidates")
    try:
        dirs = [os.path.join(base, n) for n in os.listdir(base)]
    except OSError:
        return
    dirs = [d for d in dirs if os.path.isdir(d)]
    # 定时/顺带清理：过期未选的候选整目录删（已选封面的不删）
    kept = []
    for d in dirs:
        meta = load_json_or(os.path.join(d, "meta.json"), None)
        if isinstance(meta, dict) and _cover_expired(meta):
            shutil.rmtree(d, ignore_errors=True)
        else:
            kept.append(d)
    dirs = kept
    dirs.sort(key=lambda d: os.path.getmtime(d))
    for d in dirs[:-_COVER_JOB_MAX] if len(dirs) > _COVER_JOB_MAX else []:
        shutil.rmtree(d, ignore_errors=True)


def cover_job_status(remote_path: str) -> Dict[str, Any]:
    """候选任务状态：none/running/done/failed + items（done 时）。"""
    rp = str(remote_path or "").strip()
    meta = _cover_meta(rp) if rp else None
    if not meta:
        return {"state": "none", "token": _cover_key(rp) if rp else "",
                "duration": 0.0, "batch": 0, "items": []}
    items = []
    if meta.get("state") == "done":
        items = [{"index": it["index"], "seek": it["seek"],
                  "blank": bool(it.get("blank"))}
                 for it in meta.get("items") or []]
    expires_at = 0.0
    if meta.get("state") == "done" and not meta.get("picked"):
        try:
            expires_at = float(meta.get("created") or 0) + _COVER_TTL
        except (TypeError, ValueError):
            expires_at = 0.0
    return {"state": meta.get("state") or "none", "token": _cover_key(rp),
            "duration": float(meta.get("duration") or 0),
            "batch": int(meta.get("batch") or 0), "items": items,
            "expires_at": expires_at,
            # 候选图版本号：同一视频重抽后 token/index 不变，必须靠它换 URL，
            # 否则浏览器会继续显示上一批的缓存图（max-age=1800）。
            "rev": int(float(meta.get("created") or 0) * 1000),
            "error": meta.get("error") or ""}


async def _download_temp(url: str, filename: str) -> str:
    """直链抽不动（碎片化 MP4 等）时整文件下到临时文件本地抽，抽完删。

    上限 3GB、磁盘可用不足 1GB 不下；只在用户主动抽候选且直链失败时走。
    """
    import httpx
    ext = os.path.splitext(filename or "")[1].lower() or ".mp4"
    if ext not in VIDEO_EXTS:
        ext = ".mp4"
    d = paths.cache("cover_candidates")
    os.makedirs(d, exist_ok=True)
    if shutil.disk_usage(d).free < 1024 ** 3:
        raise RuntimeError("服务器磁盘可用不足 1GB，无法下载临时文件抽帧")
    dst = os.path.join(d, f".dl-{os.getpid()}-{int(time.time()*1000)}{ext}")
    total = 0
    try:
        from services.proxy_service import httpx_kwargs_for_url as _proxy_kw
        async with httpx.AsyncClient(follow_redirects=True,
                                     timeout=httpx.Timeout(30.0, read=120.0), **_proxy_kw(url)) as c:
            async with c.stream("GET", url) as r:
                if r.status_code >= 400:
                    raise RuntimeError(f"下载临时文件失败：云盘直链 HTTP {r.status_code}")
                with open(dst, "wb") as fh:
                    async for chunk in r.aiter_bytes(262144):
                        total += len(chunk)
                        if total > 3 * 1024 ** 3:
                            raise RuntimeError("文件超过 3GB，不下载临时文件抽帧")
                        fh.write(chunk)
    except Exception:
        try:
            os.remove(dst)
        except OSError:
            pass
        raise
    if total <= 0:
        os.remove(dst)
        raise RuntimeError("下载临时文件为空，云盘直链无数据")
    return dst


async def _run_cover_job(rp: str, filename: str, local_path: str,
                         batch: int) -> None:
    tmp_dl = ""
    try:
        src = local_path if (local_path and os.path.isfile(local_path)) else ""
        url = ""
        if not src:
            url = await _cloud_direct_url(rp)
            if not url:
                raise RuntimeError("取不到云端直链（OpenList 未返回媒体流地址）")
            src = url
        duration = await probe_duration(src, timeout=12.0 if url else 25.0)
        frames = await extract_candidate_frames(
            src, duration, batch,
            point_timeout=15.0 if url else 20.0,
            total_timeout=60.0 if url else 90.0)
        if not frames and url:
            # 碎片化 MP4 等直链 Range 抽不动：下载临时文件本地抽（后台跑）
            log.info("thumb frame: 直链抽候选失败，下载临时文件重试 %s", rp[-48:])
            tmp_dl = await _download_temp(url, filename or rp)
            duration = await probe_duration(tmp_dl)
            frames = await extract_candidate_frames(tmp_dl, duration, batch)
            if not frames:
                raise RuntimeError(
                    "直链与下载临时文件都抽不到帧，文件可能损坏或编码不支持")
        if not frames:
            raise RuntimeError("本地文件抽不到帧，文件可能损坏或编码不支持")
        d = _cover_dir(rp)
        os.makedirs(d, exist_ok=True)
        items = []
        for i, f in enumerate(frames):
            name = f"frame-{i}.jpg"
            with open(os.path.join(d, name), "wb") as fh:
                fh.write(f["data"])
            items.append({"index": i, "seek": f["seek"],
                          "blank": bool(f["blank"]), "file": name})
        _save_cover_meta(rp, {"path": rp, "state": "done", "batch": batch,
                              "duration": duration, "items": items,
                              "created": time.time()})
        _prune_cover_jobs()
        log.info("thumb frame: 封面候选抽完 %s（%d 张）", rp[-48:], len(items))
    except Exception as exc:
        _save_cover_meta(rp, {"path": rp, "state": "failed", "batch": batch,
                              "duration": 0.0, "items": [],
                              "error": str(exc)[:160],
                              "created": time.time()})
    finally:
        if tmp_dl:
            try:
                os.remove(tmp_dl)
            except OSError:
                pass
        _cover_tasks.pop(rp, None)


async def cover_cleanup_loop() -> None:
    """定时清理过期候选（每 10 分钟），与打开详情时检查双保险。"""
    while True:
        await asyncio.sleep(600)
        try:
            _prune_cover_jobs()
        except Exception:
            pass


def start_cloud_cover_job(remote_path: str, filename: str = "",
                          local_path: str = "", batch: int = 0,
                          force: bool = False) -> Dict[str, Any]:
    """启动后台抽候选（立即返回状态）；进行中不重复抽。

    force=True（重新抽一批）才覆盖已有 done 候选；否则已有候选直接返回。
    """
    rp = str(remote_path or "").strip()
    if not rp or not _is_video(filename or rp):
        return {"state": "failed", "token": "", "duration": 0.0,
                "batch": batch, "items": [], "error": "该文件不可抽帧选封面"}
    cur = cover_job_status(rp)
    if cur["state"] == "running":
        return cur
    if cur["state"] == "done" and not force:
        return cur
    _save_cover_meta(rp, {"path": rp, "state": "running", "batch": batch,
                          "duration": cur.get("duration") or 0.0, "items": [],
                          "created": time.time()})
    task = asyncio.get_running_loop().create_task(
        _run_cover_job(rp, filename, local_path, batch))
    _cover_tasks[rp] = task
    return cover_job_status(rp)


def cover_candidate_frame(token: str, index: int) -> Optional[bytes]:
    """按 token（=sha1(path)）+ index 读落盘候选帧。"""
    tok = str(token or "")
    if not re.fullmatch(r"[0-9a-f]{40}", tok):
        return None
    d = os.path.join(paths.cache("cover_candidates"), tok)
    meta = load_json_or(os.path.join(d, "meta.json"), None)
    if not isinstance(meta, dict):
        return None
    try:
        idx = int(index)
    except (TypeError, ValueError):
        return None
    for it in meta.get("items") or []:
        if it.get("index") == idx:
            try:
                with open(os.path.join(d, it["file"]), "rb") as fh:
                    return fh.read() or None
            except (OSError, KeyError):
                return None
    return None


def select_cloud_cover(remote_path: str, token: str, index: int) -> bool:
    """点选候选设为封面：写入 frame_thumbs 缓存，刷新后卡片优先显示。"""
    rp = str(remote_path or "").strip()
    if not rp or token != _cover_key(rp):
        return False
    data = cover_candidate_frame(token, index)
    if not data:
        return False
    _store_cache(cloud_frame_key(rp), data)
    _cloud_failed.pop(cloud_frame_key(rp), None)
    meta = _cover_meta(rp)
    if isinstance(meta, dict) and meta.get("state") == "done":
        meta["picked"] = True
        meta["picked_index"] = index
        _save_cover_meta(rp, meta)
    log.info("thumb frame: 用户选封面 %s（候选 #%s，%d 字节）",
             rp[-48:], index, len(data))
    return True


# ---------------- 浏览页封面：640px 抽帧队列 ----------------
# pm-008：浏览下载页封面要清晰。TG 缩略图上限就是 320px，用 cover 铺满
# 243×151 的封面框就得放大（180×320 竖图放 1.35×，2x 屏 2.7×），又糊又
# 只剩中间一条。这里给已在本地（downloads/ 或已下载记录）或云端已归档的
# 视频按需抽 640px 款抽帧，写进同一 cache/frame_thumbs（键 = 主 uid），
# 卡片先渲染 320 图、640 抽帧到了原地替换。
#
# 边界（Planner 四条）：
# 1. **抽帧不触发下载**：只在 local_path 真在盘、或已有 cloud remote_path 时
#    抽；都没有就不入队（否则浏览页 30 张卡会启动一整轮 TG 下载）。
# 2. **不拖慢列表**：`/browse` 只入队不等，并发上限 _BROWSE_FRAME_CONCURRENCY，
#    单张超时 _BROWSE_FRAME_TIMEOUT；失败不重试（记 1 小时冷却）。
# 3. **失败静默回退**：抽不到就 404 → 前端保留 320 原图，不留空白框。
# 4. **遮蔽联动不回归**：只换 <img src>，模板/CSS 结构不动。
_BROWSE_FRAME_CONCURRENCY = 2
_BROWSE_FRAME_TIMEOUT = 45.0
_BROWSE_FRAME_QUEUE_MAX = 80
_BROWSE_FRAME_WIDTH = 640
_browse_frame_sem = asyncio.Semaphore(_BROWSE_FRAME_CONCURRENCY)
_browse_frame_inflight: Dict[str, asyncio.Task] = {}
_browse_frame_failed: Dict[str, float] = {}
# 「封面抽帧命中/回退」计数（验收看命中率；只在日志里输出计数，不带片名/路径）
_browse_frame_hits = 0
_browse_frame_misses = 0


def browse_frame_cover_path(uid: str) -> str:
    """浏览页封面抽帧缓存路径（与 frame_replacement 同一 key 空间）。"""
    return _cache_path(str(uid or ""))


def has_cached_browse_frame(uid: str) -> bool:
    """640 抽帧缓存是否存在（只 stat 不读字节）。"""
    u = str(uid or "").strip()
    if not u:
        return False
    try:
        p = browse_frame_cover_path(u)
        return os.path.isfile(p) and os.path.getsize(p) > 0
    except OSError:
        return False


def _browse_frame_counts() -> Tuple[int, int]:
    return _browse_frame_hits, _browse_frame_misses


def _browse_frame_note(hit: bool) -> None:
    global _browse_frame_hits, _browse_frame_misses
    if hit:
        _browse_frame_hits += 1
    else:
        _browse_frame_misses += 1


async def _extract_cover_640(src: str, duration: Any = 0
                              ) -> Optional[Tuple[bytes, float]]:
    """抽一帧 640 宽的封面候选：单点超时 + 整体超时，失败返回 None。"""
    bin_path = _ffmpeg_bin()
    if not bin_path or not src:
        return None
    points = seek_points(duration)
    deadline = time.monotonic() + _BROWSE_FRAME_TIMEOUT
    best: Optional[Tuple[bytes, float]] = None
    tmpdir = _cache_dir()
    try:
        os.makedirs(tmpdir, exist_ok=True)
    except OSError:
        return None
    for i, seek in enumerate(points):
        remain = deadline - time.monotonic()
        if remain <= 1:
            break
        dst = os.path.join(
            tmpdir, f".cover640-{os.getpid()}-{i}-{int(time.time() * 1000)}.jpg")
        try:
            # grab_frame 的 -vf 已是 scale=640:-2（force_original_aspect_ratio=decrease），
            # 正是 640px 抽帧，无需再传参数。
            ok = await grab_frame(bin_path, src, dst, seek, min(15.0, remain))
            if not ok:
                continue
            with open(dst, "rb") as fh:
                data = fh.read()
            st = image_stats(data)
            if st is None or is_blank_stats(st[0], st[1]):
                continue
            if best is None or st[1] > best[1]:
                best = (data, st[1])
        except Exception:
            continue
        finally:
            try:
                os.remove(dst)
            except OSError:
                pass
    return best


async def _run_browse_frame(uid: str, local_path: str,
                            remote_path: str, duration: Any = 0
                            ) -> Optional[bytes]:
    key = str(uid or "")
    if not key:
        return None
    hit = cached_frame(key)
    if hit:
        return hit
    frame: Optional[Tuple[bytes, float]] = None
    try:
        async with _browse_frame_sem:
            hit = cached_frame(key)
            if hit:
                return hit
            if local_path and os.path.isfile(local_path):
                frame = await _extract_cover_640(local_path, duration)
            if frame is None and remote_path:
                url = await _cloud_direct_url(remote_path)
                if url:
                    frame = await _extract_cover_640(url, duration)
    except Exception as exc:  # noqa: BLE001 — 抽帧失败必须静默回退到 320 原图
        log.debug("browse frame cover: 抽帧失败（%s）", type(exc).__name__)
        frame = None
    if frame is None:
        _browse_frame_failed[key] = time.monotonic()
        return None
    _store_cache(key, frame[0])
    _browse_frame_failed.pop(key, None)
    log.info("thumb frame: 浏览封面 640 抽帧成功（std=%.1f, %d 字节）",
             frame[1], len(frame[0]))
    return frame[0]


def schedule_browse_frame(uid: str, local_path: str = "",
                          remote_path: str = "",
                          duration: Any = 0) -> bool:
    """浏览页封面按需抽帧：只入队，不等结果、不阻塞渲染。

    已缓存 / 冷却中 / 都在抽 / 队列满 → False。没有本地文件也没有云端
    路径时返回 False（**不触发 TG 下载**）。须在事件循环内调用。
    """
    key = str(uid or "").strip()
    if not key:
        return False
    if cached_frame(key):
        return False
    lp = str(local_path or "")
    rp = str(remote_path or "")
    if not (lp and os.path.isfile(lp)) and not rp:
        return False
    if key in _browse_frame_inflight:
        return True
    failed_at = _browse_frame_failed.get(key)
    if failed_at is not None and (
            time.monotonic() - failed_at) < _CLOUD_FAIL_COOLDOWN:
        return False
    if len(_browse_frame_inflight) >= _BROWSE_FRAME_QUEUE_MAX:
        return False
    try:
        task = asyncio.get_running_loop().create_task(
            _run_browse_frame(key, lp, rp, duration))
    except RuntimeError:
        return False
    _browse_frame_inflight[key] = task
    task.add_done_callback(lambda _t, k=key: _browse_frame_inflight.pop(k, None))
    return True


async def browse_frame_bytes(uid: str) -> Optional[bytes]:
    """浏览页 640 封面字节：只读缓存，**从不等抽帧**（不拖慢 /browse）。

    命中 → 字节；未命中 → None，由路由层 404，前端保留 320 原图。
    """
    key = str(uid or "").strip()
    if not key:
        return None
    hit = cached_frame(key)
    _browse_frame_note(bool(hit))
    return hit


def cloud_card_meta(unique_ids: List[str]) -> Dict[str, Dict[str, int]]:
    """批量取卡片徽标数据：uid -> {duration, width, height}（索引 extra）。

    一次连接 IN 查询，避免逐卡开 sqlite。查不到的 uid 不在结果里，
    模板据此隐藏时长/分辨率徽标，不硬编。
    """
    uids = [str(u) for u in unique_ids if str(u or "").strip()]
    if not uids:
        return {}
    db = paths.backends(os.path.join("backend-kurigram", "index.db"))
    if not os.path.isfile(db):
        return {}
    import json as _json
    out: Dict[str, Dict[str, int]] = {}
    try:
        conn = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=3)
        conn.row_factory = sqlite3.Row
        marks = ",".join("?" * len(uids))
        rows = conn.execute(
            f"SELECT unique_id, duration, extra FROM files "
            f"WHERE unique_id IN ({marks})", uids).fetchall()
        conn.close()
        for r in rows:
            try:
                extra = _json.loads(r["extra"] or "{}")
            except Exception:
                extra = {}
            out[str(r["unique_id"])] = {
                "duration": int(r["duration"] or 0),
                "width": int(extra.get("width") or 0),
                "height": int(extra.get("height") or 0),
            }
    except Exception:
        return {}
    return out


def cloud_detail_duration(unique_id: str) -> float:
    """详情页时长：Kurigram 索引里有就用，没有返回 0（抽候选时 ffprobe 补）。"""
    if not str(unique_id or "").strip():
        return 0.0
    try:
        return float(_lookup_source(str(unique_id)).get("duration") or 0)
    except Exception:
        return 0.0
