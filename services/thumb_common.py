# -*- coding: utf-8 -*-
"""services/thumb_common.py — 缩略图共用原语。

local_thumb（本地成品抽帧）与 thumb_frame（白/黑废图检测+云端抽帧）
共用：ffmpeg 定位（60s 缓存）、单帧抽取、视频扩展名集合。
"""
import asyncio
import os
import sys
import shutil
import time
from typing import Dict, Optional, Union

VIDEO_EXTS = {".mp4", ".mkv", ".webm", ".mov", ".m4v", ".flv", ".avi",
              ".ts", ".wmv", ".mpg", ".mpeg", ".rmvb"}

_FFMPEG_CACHE: Dict[str, object] = {"bin": None, "checked": 0.0}


def _bundled_bin(name: str) -> str:
    """便携包捆绑的工具路径：exe 同目录 bin/（冻结）或仓库根 bin/（源码试跑）。"""
    names = [name]
    if os.name == "nt" and not name.endswith(".exe"):
        names.append(name + ".exe")
    roots = []
    if getattr(sys, "frozen", False):
        roots.append(os.path.dirname(os.path.abspath(sys.executable)))
    roots.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    for root in roots:
        for cand_name in names:
            cand = os.path.join(root, "bin", cand_name)
            if os.path.exists(cand):
                return cand
    return ""


def ffprobe_bin() -> str:
    """ffprobe 路径（FFPROBE_BIN > 捆绑 bin/ > PATH），与 ffmpeg_bin 同一口径。"""
    cand = str(os.environ.get("FFPROBE_BIN") or "").strip()
    if cand and os.path.exists(cand):
        return cand
    bundled = _bundled_bin("ffprobe")
    if bundled:
        return bundled
    return shutil.which("ffprobe") or ""


def ffmpeg_bin() -> str:
    """ffmpeg 可执行文件路径（FFMPEG_BIN 环境变量 > 捆绑 bin/ > PATH > 常见绝对路径）。"""
    now = time.monotonic()
    checked = float(_FFMPEG_CACHE.get("checked") or 0.0)
    if checked and now - checked < 60.0:
        return str(_FFMPEG_CACHE.get("bin") or "")
    cand = str(os.environ.get("FFMPEG_BIN") or "").strip()
    if cand and os.path.exists(cand):
        found = cand
    else:
        found = _bundled_bin("ffmpeg") or shutil.which("ffmpeg") or ""
        if not found:
            for p in ("/usr/bin/ffmpeg", "/usr/local/bin/ffmpeg",
                      "/opt/homebrew/bin/ffmpeg"):
                if os.path.exists(p):
                    found = p
                    break
    _FFMPEG_CACHE["bin"] = found
    _FFMPEG_CACHE["checked"] = now
    return found


async def grab_frame(bin_path: str, src: str, dst: str,
                     seek: Union[float, str, None],
                     timeout: float) -> bool:
    """抽一帧到 dst。-ss 在 -i 前：本地快速定位；HTTP 直链走 Range 分段。
    seek 为 ''/None 表示从文件开头取（短视频 -ss 会抽空时的兜底）。"""
    args = [bin_path, "-hide_banner", "-loglevel", "error", "-y"]
    if seek not in ("", None):
        args += ["-ss", str(seek)]
    args += ["-i", src, "-frames:v", "1",
             "-vf", "scale=640:-2:force_original_aspect_ratio=decrease",
             "-q:v", "4", dst]
    try:
        proc = await asyncio.create_subprocess_exec(
            *args, stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL)
    except Exception:
        return False
    try:
        await asyncio.wait_for(proc.wait(), timeout=timeout)
    except asyncio.TimeoutError:
        try:
            proc.kill()
        except Exception:
            pass
        return False
    except Exception:
        return False
    try:
        return proc.returncode == 0 and os.path.getsize(dst) > 0
    except OSError:
        return False
