# -*- coding: utf-8 -*-
"""
services/local_thumb_service.py — 下载落地目录（downloads/）的本地缩略图
======================================================================
m3u8 / 扩展下载的成品只躺在 APP_ROOT_DIR/downloads 里，既没有 TG 缩略图，
也没有网盘原生 thumb —— 页面只能显示文件图标。这里按需取图：

- 图片：直接把原文件交给浏览器（不复制、不转码）；
- 视频：用 ffmpeg 抽第 2 秒的一帧，落到 APP_ROOT_DIR/.local_thumbs 缓存，
  缓存键 = 绝对路径 + 大小 + mtime，源文件变了自然失效；
- ffmpeg 不存在 / 抽帧失败：返回空串，路由层回 404，前端已有的
  thumbFallback 会把破图降级成「扩展名占位」，不出现破图图标。

抽帧是 CPU/IO 活，串行化（同一进程内一把 asyncio 锁）+ 30s 超时，
避免一页几十张卡片同时拉满 CPU。
"""
import asyncio
import hashlib
import os
import shutil
import time
from typing import Dict, Optional

from core.config import APP_ROOT_DIR
from core.logging import log
from core import paths

# 缓存目录放在数据目录下（与 downloads/ 同级），不污染代码目录。
_LOCAL_THUMB_DIR = paths.cache(".local_thumbs")
# 缓存条数上限：单张 320px 级 JPEG 约 20~60 KB，800 条约 30 MB 封顶。
_LOCAL_THUMB_MAX = 800
_LOCAL_THUMB_TIMEOUT = 30.0

_VIDEO_EXTS = {".mp4", ".mkv", ".webm", ".mov", ".m4v", ".flv", ".avi",
               ".ts", ".wmv", ".mpg", ".mpeg", ".rmvb"}
_IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".webp", ".gif", ".bmp"}

# ffmpeg 位置探测结果缓存（60s）：系统装了就有，没装每次都 which 一遍太浪费。
_FFMPEG_CACHE: Dict[str, object] = {"bin": None, "checked": 0.0}
# 抽帧串行锁：同一时刻只跑一个 ffmpeg，避免首屏几十张卡片把 CPU 打满。
_THUMB_LOCK: Optional[asyncio.Lock] = None


def _ffmpeg_bin() -> str:
    """ffmpeg 可执行文件路径（FFMPEG_BIN 环境变量 > PATH > 常见绝对路径）。"""
    now = time.monotonic()
    checked = float(_FFMPEG_CACHE.get("checked") or 0.0)
    if checked and now - checked < 60.0:
        return str(_FFMPEG_CACHE.get("bin") or "")
    cand = str(os.environ.get("FFMPEG_BIN") or "").strip()
    if cand and os.path.exists(cand):
        found = cand
    else:
        found = shutil.which("ffmpeg") or ""
        if not found:
            for p in ("/usr/bin/ffmpeg", "/usr/local/bin/ffmpeg", "/opt/homebrew/bin/ffmpeg"):
                if os.path.exists(p):
                    found = p
                    break
    _FFMPEG_CACHE["bin"] = found
    _FFMPEG_CACHE["checked"] = now
    return found


def _local_thumb_kind(path: str) -> str:
    """image / video / ''（不可抽图）。按扩展名判断，不看 MIME（合成行未必有 MIME）。"""
    ext = os.path.splitext(str(path or ""))[1].lower()
    if ext in _IMAGE_EXTS:
        return "image"
    if ext in _VIDEO_EXTS:
        return "video"
    return ""


def _local_thumb_cache_path(src: str) -> str:
    """源文件 → 缓存文件路径。路径/大小/mtime 任一变化都会换新键。"""
    try:
        st = os.stat(src)
        sig = "%s|%d|%d" % (os.path.abspath(src), int(st.st_size), int(st.st_mtime_ns))
    except OSError:
        sig = os.path.abspath(src)
    key = hashlib.sha1(sig.encode("utf-8", "replace")).hexdigest()[:20]
    return os.path.join(_LOCAL_THUMB_DIR, key + ".jpg")


def _local_thumb_prune(keep: int = _LOCAL_THUMB_MAX) -> None:
    """缓存条数超上限时按 mtime 从旧到新删，防止长期运行把磁盘吃满。"""
    try:
        names = [n for n in os.listdir(_LOCAL_THUMB_DIR) if n.endswith(".jpg")]
    except OSError:
        return
    if len(names) <= keep:
        return
    rows = []
    for n in names:
        p = os.path.join(_LOCAL_THUMB_DIR, n)
        try:
            rows.append((os.path.getmtime(p), p))
        except OSError:
            continue
    rows.sort()
    for _mt, p in rows[: len(rows) - keep]:
        try:
            os.remove(p)
        except OSError:
            pass


async def _run_ffmpeg_grab(bin_path: str, src: str, dst: str, seek: str) -> bool:
    """抽一帧到 dst。seek 为 '' 表示从文件开头取（-ss 2s 对短视频会直接抽空）。"""
    args = [bin_path, "-hide_banner", "-loglevel", "error", "-y"]
    if seek:
        args += ["-ss", seek]
    args += ["-i", src, "-frames:v", "1",
             "-vf", "scale=640:-2:force_original_aspect_ratio=decrease",
             "-q:v", "4", dst]
    try:
        proc = await asyncio.create_subprocess_exec(
            *args,
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL,
        )
    except Exception as e:  # noqa: BLE001
        log.warning("本地缩略图：启动 ffmpeg 失败: %s", e)
        return False
    try:
        await asyncio.wait_for(proc.wait(), timeout=_LOCAL_THUMB_TIMEOUT)
    except asyncio.TimeoutError:
        try:
            proc.kill()
        except Exception:  # noqa: BLE001
            pass
        log.warning("本地缩略图：ffmpeg 抽帧超时 (%s)", src)
        return False
    except Exception as e:  # noqa: BLE001
        log.debug("本地缩略图：ffmpeg 抽帧异常: %s", e)
        return False
    try:
        return proc.returncode == 0 and os.path.getsize(dst) > 0
    except OSError:
        return False


async def _local_thumb_file(src: str) -> str:
    """把本地文件变成一个可以直接 img src 的路径；做不到返回空串。

    - 图片：返回原文件路径（浏览器直接读，零拷贝）；
    - 视频：返回缓存 JPEG；已有缓存且不比源文件旧就直接用；
    - 其余类型 / 文件不存在 / 抽帧失败：空串。
    """
    global _THUMB_LOCK
    path = str(src or "")
    if not path or not os.path.isfile(path):
        return ""
    kind = _local_thumb_kind(path)
    if kind == "image":
        return path
    if kind != "video":
        return ""

    cache = _local_thumb_cache_path(path)
    try:
        if (os.path.isfile(cache) and os.path.getsize(cache) > 0
                and os.path.getmtime(cache) >= os.path.getmtime(path)):
            return cache
    except OSError:
        pass

    bin_path = _ffmpeg_bin()
    if not bin_path:
        # 没装 ffmpeg：不生成、不报错，交给前端占位
        log.debug("本地缩略图：未找到 ffmpeg，跳过视频抽帧 (%s)", path)
        return ""

    if _THUMB_LOCK is None:
        _THUMB_LOCK = asyncio.Lock()
    async with _THUMB_LOCK:
        # 等锁期间别的请求可能已经生成好了
        try:
            if (os.path.isfile(cache) and os.path.getsize(cache) > 0
                    and os.path.getmtime(cache) >= os.path.getmtime(path)):
                return cache
        except OSError:
            pass
        try:
            os.makedirs(_LOCAL_THUMB_DIR, exist_ok=True)
        except OSError as e:  # noqa: BLE001
            log.warning("本地缩略图：创建缓存目录失败: %s", e)
            return ""
        tmp = cache + ".tmp.jpg"
        ok = await _run_ffmpeg_grab(bin_path, path, tmp, "2")
        if not ok:
            # 视频短于 2 秒 / 关键帧位置异常时从头再抽一次
            ok = await _run_ffmpeg_grab(bin_path, path, tmp, "")
        if not ok:
            try:
                os.remove(tmp)
            except OSError:
                pass
            return ""
        try:
            os.replace(tmp, cache)
        except OSError as e:  # noqa: BLE001
            log.debug("本地缩略图：缓存落地失败: %s", e)
            try:
                os.remove(tmp)
            except OSError:
                pass
            return ""
        _local_thumb_prune()
        return cache
