# -*- coding: utf-8 -*-
"""
core/rqbit_client.py — rqbit BitTorrent 引擎的 HTTP 客户端
=========================================================
只负责与 127.0.0.1:3030 的 rqbit 进程通信：凭据读取、请求发送、错误归一。
不含任务编排与归档语义（那属于 services/bt_service.py）。

rqbit v9.1.0 实测契约（无 OpenAPI 规范，只能靠实测维护）：
  POST /torrents                 body=原始 .torrent 二进制 或 magnet 字符串
                                ?list_only=true 只解析不入队；?output_folder= 覆盖落盘目录
  GET  /torrents                清单 {torrents:[{id,info_hash,name,output_folder,total_pieces}]}
  GET  /torrents/{id}/stats/v1  唯一可用的单任务渐进进度端点
  POST /torrents/{id}/pause | start | forget
  DELETE /torrents/{id}?delete_files=true  → 405（本版不可用，删盘由调用方自己做）

两个必须记住的坑：
1. id 是进程内自增，重启后重排 —— 调用方一律以 info_hash 为主键，id 只当缓存。
2. 磁力带非法 btih 时 rqbit 直接断开连接（curl 返回码 000），不给 4xx，
   所以入参必须在调用前自己校验格式。
"""
import base64
import logging
import os
import re
from typing import Any, Dict, List, Optional, Sequence, Tuple
from urllib.parse import parse_qsl, quote

import httpx

from core import paths

log = logging.getLogger("rqbit")

RQBIT_BASE = os.environ.get("RQBIT_HTTP_API", "http://127.0.0.1:3030").rstrip("/")
# 服务端与 tgb 共处一台机：短超时。add 解析 torrent 可能慢一些，单独给长超时。
_TIMEOUT_SHORT = 6.0
_TIMEOUT_ADD = 45.0

_BTIH_RE = re.compile(r"xt=urn:btih:([0-9a-zA-Z]{32,40})", re.I)
_MAGNET_RE = re.compile(r"^magnet:\?", re.I)


class RqbitError(RuntimeError):
    """rqbit 不可达 / 返回非 2xx / 返回体无法解析。"""


def _auth_path() -> str:
    """凭据文件位置：显式 env > 数据目录同级 > 数据目录内。"""
    explicit = os.environ.get("RQBIT_AUTH_FILE", "").strip()
    if explicit:
        return explicit
    parent = os.path.dirname(os.path.abspath(paths.root().rstrip("/")))
    for cand in (os.path.join(parent, ".rqbit_auth"), paths.secrets(".rqbit_auth")):
        if os.path.exists(cand):
            return cand
    return os.path.join(parent, ".rqbit_auth")


def rqbit_auth() -> Optional[Tuple[str, str]]:
    """读 basic auth 凭据，格式 user:pass；文件缺失或格式不对返回 None。"""
    path = _auth_path()
    try:
        with open(path, "r", encoding="utf-8") as f:
            raw = f.read().strip()
    except OSError:
        return None
    if not raw or ":" not in raw:
        return None
    user, _, pwd = raw.partition(":")
    user, pwd = user.strip(), pwd.strip()
    if not user or not pwd:
        return None
    return user, pwd


def rqbit_available() -> bool:
    """配置层面是否可用（凭据存在）。真实连通性由 rqbit_ping() 判定。"""
    return rqbit_auth() is not None


def magnet_valid(magnet: str) -> bool:
    if not _MAGNET_RE.match(str(magnet or "").strip()):
        return False
    return bool(_BTIH_RE.search(str(magnet)))


def magnet_info_hash(magnet: str) -> str:
    """从磁力抽出 40 位小写 hex info_hash；不合法返回空串。

    btih 有 hex(40) 与 base32(32) 两种写法，后者要转成 hex 才能和
    rqbit 返回的 info_hash 对齐做任务主键。
    """
    m = _BTIH_RE.search(str(magnet or ""))
    if not m:
        return ""
    val = m.group(1)
    if len(val) == 40:
        return val.lower()
    if len(val) == 32:
        try:
            return base64.b32decode(val.upper()).hex()
        except Exception:  # noqa: BLE001
            return ""
    return ""


def magnet_trackers(magnet: str) -> List[str]:
    """取出磁力里已有的 tr= 参数（已 URL 解码，去重）。"""
    q = str(magnet or "").strip()
    idx = q.find("?")
    if not _MAGNET_RE.match(q) or idx < 0:
        return []
    out: List[str] = []
    for k, v in parse_qsl(q[idx + 1:], keep_blank_values=False):
        v = v.strip()
        if k.lower() == "tr" and v and v not in out:
            out.append(v)
    return out


def magnet_add_trackers(magnet: str, trackers: Sequence[str]) -> str:
    """把配置的 Tracker 补进磁力：已有 tr= 保留在前，缺的按顺序追加。

    rqbit 只在入队时读取 magnet 的 tr=，之后没有追加接口，所以必须在
    交给 rqbit 之前拼好。已有 Tracker 大小写不敏感去重，不覆盖用户自带。
    """
    q = str(magnet or "").strip()
    seen = {t.lower() for t in magnet_trackers(q)}
    extra: List[str] = []
    for t in trackers or []:
        u = str(t or "").strip()
        if not u or u.lower() in seen:
            continue
        seen.add(u.lower())
        extra.append(u)
    if not extra:
        return q
    sep = "&" if ("?" in q and not q.endswith(("?", "&"))) else ""
    return q + sep + "&".join("tr=" + quote(t, safe="") for t in extra)


def _client(timeout: float = _TIMEOUT_SHORT) -> httpx.AsyncClient:
    auth = rqbit_auth()
    if not auth:
        raise RqbitError("rqbit 凭据缺失（.rqbit_auth），BT 引擎未配置")
    return httpx.AsyncClient(base_url=RQBIT_BASE, timeout=timeout, auth=auth)


async def rqbit_ping() -> bool:
    try:
        async with _client(3.0) as c:
            r = await c.get("/torrents")
            return r.status_code == 200
    except Exception as e:  # noqa: BLE001
        log.debug("rqbit 探活失败: %s", e)
        return False


async def rqbit_add(
    payload: Any,
    list_only: bool = False,
    output_folder: str = "",
) -> Dict[str, Any]:
    """入队。payload 为 bytes（.torrent 原始二进制）或 str（magnet）。"""
    if not payload:
        raise RqbitError("种子内容为空")
    if isinstance(payload, str):
        if not magnet_valid(payload):
            raise RqbitError("磁力链接格式不合法（必须含 xt=urn:btih: 与合法 info_hash）")
        body = payload.strip().encode("utf-8")
    elif isinstance(payload, (bytes, bytearray)):
        body = bytes(payload)
    else:
        raise RqbitError("不支持的种子入参类型")

    params: Dict[str, str] = {}
    if list_only:
        params["list_only"] = "true"
    if output_folder:
        params["output_folder"] = output_folder

    try:
        async with _client(_TIMEOUT_ADD) as c:
            r = await c.post("/torrents", content=body, params=params or None)
    except httpx.HTTPError as e:
        raise RqbitError(f"rqbit 不可达：{e}") from e
    if r.status_code >= 400:
        raise RqbitError(f"rqbit 拒绝入队（HTTP {r.status_code}）：{r.text[:200]}")
    try:
        return r.json()
    except Exception as e:  # noqa: BLE001
        raise RqbitError(f"rqbit 返回体无法解析：{e}") from e


async def rqbit_list() -> List[Dict[str, Any]]:
    """清单（无进度）。用它重建 info_hash → id 映射，抵消 rqbit 重启后 id 漂移。"""
    try:
        async with _client() as c:
            r = await c.get("/torrents")
    except httpx.HTTPError as e:
        raise RqbitError(f"rqbit 不可达：{e}") from e
    if r.status_code != 200:
        raise RqbitError(f"rqbit 清单读取失败（HTTP {r.status_code}）")
    try:
        data = r.json()
    except Exception as e:  # noqa: BLE001
        raise RqbitError(f"rqbit 清单无法解析：{e}") from e
    out = data.get("torrents") if isinstance(data, dict) else None
    return out if isinstance(out, list) else []


async def rqbit_stat(rid: int) -> Dict[str, Any]:
    """单任务渐进进度（stats/v1）。这是唯一带 progress_bytes 的端点。"""
    try:
        async with _client() as c:
            r = await c.get(f"/torrents/{int(rid)}/stats/v1")
    except httpx.HTTPError as e:
        raise RqbitError(f"rqbit 不可达：{e}") from e
    if r.status_code != 200:
        raise RqbitError(f"rqbit 进度读取失败（HTTP {r.status_code}）")
    try:
        return r.json() or {}
    except Exception as e:  # noqa: BLE001
        raise RqbitError(f"rqbit 进度无法解析：{e}") from e


async def rqbit_action(rid: int, action: str) -> bool:
    """pause / start / forget。forget 只清列表，不清磁盘文件。"""
    act = str(action or "").strip().lower()
    if act not in ("pause", "start", "forget"):
        raise RqbitError(f"不支持的动作：{action}")
    try:
        async with _client() as c:
            r = await c.post(f"/torrents/{int(rid)}/{act}")
    except httpx.HTTPError as e:
        raise RqbitError(f"rqbit 不可达：{e}") from e
    if r.status_code >= 400:
        log.warning("rqbit 动作 %s 失败（HTTP %s）: %s", act, r.status_code, r.text[:160])
        return False
    return True


async def rqbit_global_stats() -> Dict[str, Any]:
    try:
        async with _client() as c:
            r = await c.get("/stats")
            if r.status_code != 200:
                return {}
            return r.json() or {}
    except Exception:  # noqa: BLE001
        return {}
