"""
services/media_service.py — 缩略图自愈引擎
==========================================
负责全尺寸缩略图异步自愈（GetMessage 定位 / GetRemoteFile 兜底 + 同步补下载）。

注：原 HTTP 206 范围请求解析、文件分片流式读取与 /api/media/* 系列接口
（「边下边播 / 本地在线播放」）已按需求整体移除，本模块不再承担流式传输职责。
"""
import os
import time
import asyncio
from typing import Any, Dict, List, Optional, Set
from core.backend import telegram_api_call
from core.config import APP_ROOT_DIR
from core.logging import log
from services.throttle_service import throttle_thumb_allow as _throttle_thumb_allow

_THUMB_HEAL_TTL = 300.0
_THUMB_HEAL_MAX_BYTES = 10 * 1024 * 1024
_thumb_heal_failed: Dict[str, float] = {}
_thumb_heal_inflight: Set[str] = set()
_thumb_heal_lock = asyncio.Lock()
_THUMB_HEAL_SEM = asyncio.Semaphore(4)

# 补图成功后落盘的本地路径（uid -> path）。
# 后端 GET /api/{tg}/file/{uid} 只认它自己库里的 FileRecord：链接解析
# （GetMessageLinkInfo）出来的消息不在文件库里，TDLib 明明把缩略图下载到盘上了，
# 后端仍回 500 {"error":"File not found or not downloaded"}，/preview 就永远 404，
# 卡片只能落 40px minithumbnail，视觉上就是一张黑色糊图（用户 m03983）。
# 这里把路径记下来，/preview 直接读盘，不再反复问后端。
_THUMB_HEAL_LOCAL: Dict[str, str] = {}
_THUMB_HEAL_LOCAL_MAX = 400

# 补图落地路径的「容器 → 宿主机」前缀映射：后端 tg-files-api 跑在 Docker 里
# （/root/tg-files/app-data -> /app/data），它回报的是**容器内**路径；桥接进程
# 在宿主机上，直接 open 容器路径只会 ENOENT（实测 exists=False），必须先换。
_THUMB_HEAL_PATH_MAP = ("/app/data", "/data")


def _thumb_heal_host_path(raw: Any) -> str:
    """把后端报的文件路径换成本机可读路径；换完仍读不到返回空串。"""
    p = str(raw or "")
    if not p:
        return ""
    if os.path.isfile(p):
        return p
    for pref in _THUMB_HEAL_PATH_MAP:
        if not p.startswith(pref + "/"):
            continue
        cand = os.path.join(APP_ROOT_DIR, p[len(pref) + 1:])
        if os.path.isfile(cand):
            return cand
    return ""


def _thumb_heal_remember(uid: Any, path: Any) -> None:
    """记下补图落地的本地文件路径（带条数上限，按插入顺序淘汰）。"""
    key = str(uid or "")
    if not key:
        return
    val = _thumb_heal_host_path(path)
    if not val:
        log.info("thumb heal: 缩略图落地路径读不到 %s（%s）", key[:24], str(path)[:120])
        return
    if key not in _THUMB_HEAL_LOCAL and len(_THUMB_HEAL_LOCAL) >= _THUMB_HEAL_LOCAL_MAX:
        _THUMB_HEAL_LOCAL.pop(next(iter(_THUMB_HEAL_LOCAL)), None)
    _THUMB_HEAL_LOCAL[key] = val
    log.debug("thumb heal: 本地缩略图 %s -> %s", key[:24], val)


def _thumb_heal_local_bytes(uid: Any) -> Optional[tuple]:
    """补图落地的缩略图字节 (bytes, ctype)；拿不到返回 None。

    只读 /preview 用得到的图片级文件（补图目标本身就被 _THUMB_HEAL_MAX_BYTES
    限制在 10 MB 内），文件消失时顺手摘掉记录，避免一直读空。
    """
    key = str(uid or "")
    path = _THUMB_HEAL_LOCAL.get(key)
    if not path:
        return None
    try:
        if not os.path.isfile(path):
            _THUMB_HEAL_LOCAL.pop(key, None)
            return None
        with open(path, "rb") as fh:
            data = fh.read()
    except OSError:
        _THUMB_HEAL_LOCAL.pop(key, None)
        return None
    if not data:
        return None
    return data, "image/jpeg"


def _collect_file_nodes(node: Any, out: List[Dict[str, Any]], depth: int = 0) -> None:
    if depth > 12 or len(out) >= 16:
        return
    if isinstance(node, dict):
        rid = node.get("id")
        remote = node.get("remote") if isinstance(node.get("remote"), dict) else {}
        if isinstance(rid, int) and remote:
            out.append({
                "id": rid,
                "size": node.get("size") or node.get("expectedSize") or 0,
                "uniqueId": str(remote.get("uniqueId") or ""),
                "remoteId": str(remote.get("id") or ""),
            })
        for v in node.values():
            _collect_file_nodes(v, out, depth + 1)
    elif isinstance(node, list):
        for v in node:
            _collect_file_nodes(v, out, depth + 1)


async def _heal_thumbnail(unique_id: str, chat_id: Any = None, message_id: Any = None) -> Optional[str]:
    """补下载缩略图，返回可用于 /file 端点的当前 uniqueId；失败返回 None。"""
    if time.monotonic() - _thumb_heal_failed.get(unique_id, 0.0) < _THUMB_HEAL_TTL:
        return None
    # TG 请求随机节流：补图是第二大 TG 请求源（云端归档翻页每卡片一次 GetMessage）。
    # 计入同一份日预算，预算不足时直接放弃补图 → 调用方落占位图，次日再补。
    # 放在 inflight 标记之前判定：被节流拒绝的请求不该留下"处理中"痕迹。
    if not _throttle_thumb_allow():
        return None
    async with _thumb_heal_lock:
        if unique_id in _thumb_heal_inflight:
            return None
        _thumb_heal_inflight.add(unique_id)
    try:
        async with _THUMB_HEAL_SEM:
            target: Optional[Dict[str, Any]] = None
            if chat_id is not None and message_id is not None:
                try:
                    msg = await telegram_api_call(
                        "GetMessage",
                        {"chatId": int(chat_id), "messageId": int(message_id)},
                        timeout=20.0,
                    )
                    nodes: List[Dict[str, Any]] = []
                    _collect_file_nodes(msg, nodes)
                    for n in nodes:
                        if unique_id in (n["uniqueId"], n["remoteId"]):
                            if 0 < int(n["size"] or 0) <= _THUMB_HEAL_MAX_BYTES:
                                target = n
                            break
                    if target is None:
                        sized = [n for n in nodes
                                 if n["uniqueId"] and 0 < int(n["size"] or 0) <= _THUMB_HEAL_MAX_BYTES]
                        if sized:
                            thumbs = [n for n in sized if n["uniqueId"].startswith("AQAD")]
                            # 历史缺陷（用户可见：云端归档缩略图比浏览页模糊）：
                            # min() 永远挑【最小】的可下载节点 —— TG 照片消息带
                            # 多档尺寸（i/m/j…），补图结果恒为最小档，卡片上
                            # 一拉伸就糊。同一 /preview 端点在浏览页不糊，正因为
                            # 浏览页视频只有单档缩略图、图片又被全站屏蔽。
                            # 改为：优先 AQAD 缩略图、同档内挑最大；无 AQAD 时
                            # （照片多档尺寸全是 AgAC）也在全部候选里挑最大，
                            # 上限 _THUMB_HEAL_MAX_BYTES 不变。视频消息 sized 里
                            # 只有缩略图（主文件远超 10MB 上限被过滤），行为不变。
                            target = max(thumbs or sized, key=lambda n: int(n["size"]))
                except Exception as e:  # noqa: BLE001
                    log.info("thumb heal: GetMessage 失败: %s", str(e)[:120])
            if target is None:
                remote = await telegram_api_call("GetRemoteFile", {"remoteFileId": unique_id}, 20.0)
                remote = remote if isinstance(remote, dict) else {}
                if remote.get("id"):
                    target = {"id": remote["id"], "uniqueId": unique_id}
            if target is None:
                _thumb_heal_failed[unique_id] = time.monotonic()
                log.info("thumb heal: 消息对象里没有可用的缩略图 File")
                return None
            dl = await telegram_api_call(
                "DownloadFile",
                {"fileId": target["id"], "priority": 16, "offset": 0, "limit": 0, "synchronous": True},
                timeout=90.0,
            )
            local = (dl if isinstance(dl, dict) else {}).get("local") or {}
            if local.get("isDownloadingCompleted") and local.get("path"):
                log.info("thumb heal: 补图成功 %s -> %s", unique_id[:24], (target["uniqueId"] or "?")[:24])
                # 两个 key 都记：补图后引用可能漂移，调用方手里的 uid 与 target 的
                # uniqueId 未必相同，任一路径来都要能读到同一份字节。
                _thumb_heal_remember(target["uniqueId"], local["path"])
                _thumb_heal_remember(unique_id, local["path"])
                return target["uniqueId"] or unique_id
            _thumb_heal_failed[unique_id] = time.monotonic()
            log.info("thumb heal: DownloadFile 未完成: %s", str(dl)[:160])
            return None
    except ValueError as e:
        log.warning("thumb heal: 拒绝 %s: %s", unique_id, e)
        _thumb_heal_failed[unique_id] = time.monotonic()
        return None
    except Exception as e:  # noqa: BLE001
        log.info("thumb heal: %s 失败: %s", unique_id, e)
        _thumb_heal_failed[unique_id] = time.monotonic()
        return None
    finally:
        _thumb_heal_inflight.discard(unique_id)
