# -*- coding: utf-8 -*-
"""services/mcp_service.py — MCP（Model Context Protocol）工具实现

把「这一坨下载/归档/存储能力」暴露给 AI 助手：Claude、Codex 这类客户端可以
直接问「上周下的 4K 有哪些」「帮我生成这个文件的下载链接」「把这个月的归档任务
重跑一遍」，而不用人去点界面。

协议面走 Streamable HTTP 的最小子集（JSON-RPC 2.0 单次请求）：
  initialize -> tools/list -> tools/call
没实现的 SSE 推流不影响绝大多数客户端 —— 它们本来就优先用 POST。

安全模型：
  · 独立令牌 app-data/.mcp_token（与浏览器 cookie、扩展 X-Ext-Token 三套分离），
    只能通过 /api/mcp/info 查看，泄漏了单独重置，不影响其它入口。
  · 写操作分两类：可逆（重试/取消/移动）直接执行；不可逆（删除）走两段式，
    第一次只返回预览 + 确认令牌，第二次带令牌才真删。
"""

from __future__ import annotations

import logging
import os
import secrets
import time
from typing import Any, Dict, List, Optional

from core.config import APP_ROOT_DIR
from core import paths

log = logging.getLogger("bridge.mcp")

__all__ = [
    "PROTOCOL_VERSION", "SERVER_INFO", "TOOLS", "handle_rpc",
    "get_or_create_token", "read_token", "reset_token", "verify_token",
]

PROTOCOL_VERSION = "2024-11-05"
SERVER_INFO = {"name": "tg-bridge-vault", "version": "1.0.0"}

_TOKEN_FILE = paths.secrets(".mcp_token")


# ----------------------------------------------------------------
# 令牌
# ----------------------------------------------------------------

def read_token() -> str:
    try:
        with open(_TOKEN_FILE, "r", encoding="utf-8") as fh:
            return fh.read().strip()
    except OSError:
        return ""


def get_or_create_token() -> str:
    tok = read_token()
    if tok:
        return tok
    return reset_token()


def reset_token() -> str:
    tok = secrets.token_urlsafe(32)
    try:
        os.makedirs(APP_ROOT_DIR, exist_ok=True)
        fd = os.open(_TOKEN_FILE, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(tok)
    except OSError as e:
        log.warning("MCP 令牌写入失败: %s", e)
    return tok


def verify_token(provided: str) -> bool:
    expect = read_token()
    if not expect or not provided:
        return False
    import hmac as _hmac
    return _hmac.compare_digest(str(provided).strip(), expect)


def token_info(reveal: bool = False) -> Dict[str, Any]:
    tok = read_token()
    return {"enabled": bool(tok),
            "masked": (tok[:4] + "…" + tok[-4:]) if len(tok) > 12 else "",
            # reveal 只在已登录的同源页面里开放（设置页要能复制完整令牌），
            # 未登录时 portal 门禁会先拦住请求本身。
            "token": tok if reveal else "",
            "file": _TOKEN_FILE,
            "protocolVersion": PROTOCOL_VERSION,
            "tools": [t["name"] for t in TOOLS]}


# ----------------------------------------------------------------
# 工具集
# ----------------------------------------------------------------

def _schema(props: Dict[str, Any], required: Optional[List[str]] = None) -> Dict[str, Any]:
    return {"type": "object", "properties": props,
            "required": list(required or []), "additionalProperties": False}


TOOLS: List[Dict[str, Any]] = [
    {
        "name": "vault_stats",
        "description": "汇总当前库的状态：下载任务数、归档进度、缩略图队列、存储索引、冷却与后台任务。回答“现在什么情况”时先调这个。",
        "inputSchema": _schema({}),
    },
    {
        "name": "list_cloud_files",
        "description": "分页列出已归档到网盘的文件（文件名、大小、网盘路径、归档时间）。",
        "inputSchema": _schema({
            "page": {"type": "integer", "minimum": 1, "description": "页码，从 1 开始"},
            "page_size": {"type": "integer", "minimum": 1, "maximum": 200},
            "query": {"type": "string", "description": "文件名关键字过滤（不区分大小写）"},
        }),
    },
    {
        "name": "list_local_files",
        "description": "分页列出本地下载任务（含未归档的），返回下载状态与本地路径。",
        "inputSchema": _schema({
            "limit": {"type": "integer", "minimum": 1, "maximum": 500},
            "query": {"type": "string"},
        }),
    },
    {
        "name": "search_files",
        "description": "在云端归档与本地任务里统一按文件名搜索，返回合并后的结果。",
        "inputSchema": _schema({
            "query": {"type": "string"},
            "scope": {"type": "string", "enum": ["all", "cloud", "local"]},
            "limit": {"type": "integer", "minimum": 1, "maximum": 200},
        }, ["query"]),
    },
    {
        "name": "get_download_link",
        "description": "为某个 unique_id 生成带签名的直链（thumb/preview/download），有效期可指定。链接自带授权，不需要 cookie。",
        "inputSchema": _schema({
            "unique_id": {"type": "string"},
            "kind": {"type": "string", "enum": ["thumb", "preview", "download"]},
            "ttl": {"type": "integer", "minimum": 30, "maximum": 604800},
        }, ["unique_id"]),
    },
    {
        "name": "list_remote_dir",
        "description": "列网盘（OpenList）某个目录下的文件与子目录。",
        "inputSchema": _schema({
            "path": {"type": "string", "description": "绝对路径，例如 /onedrive/yello"},
        }, ["path"]),
    },
    {
        "name": "openlist_storages",
        "description": "列出 OpenList 已挂载的存储源及其状态。",
        "inputSchema": _schema({}),
    },
    {
        "name": "archive_jobs",
        "description": "查看归档任务队列，可按状态过滤（queued/uploading/done/failed/unverified/cancelled）。",
        "inputSchema": _schema({
            "state": {"type": "string"},
            "limit": {"type": "integer", "minimum": 1, "maximum": 500},
        }),
    },
    {
        "name": "archive_requeue",
        "description": "把失败的归档任务重新排队（可逆操作，不会重复上传已成功的文件）。",
        "inputSchema": _schema({
            "job_ids": {"type": "array", "items": {"type": "string"}},
        }, ["job_ids"]),
    },
    {
        "name": "m3u8_tasks",
        "description": "查看 m3u8 下载任务（含分片进度、合并阶段）。",
        "inputSchema": _schema({"limit": {"type": "integer", "minimum": 1, "maximum": 200}}),
    },
    {
        "name": "m3u8_submit",
        "description": "提交一个 m3u8/HLS 链接下载任务，支持自定义文件名与归档目录。",
        "inputSchema": _schema({
            "url": {"type": "string"},
            "title": {"type": "string"},
            "remote_dir": {"type": "string"},
        }, ["url"]),
    },
    {
        "name": "m3u8_cancel",
        "description": "取消一个进行中的 m3u8 任务。",
        "inputSchema": _schema({"task_id": {"type": "string"}}, ["task_id"]),
    },
    {
        "name": "cloud_delete",
        "description": "删除网盘文件。破坏性操作：第一次调用只返回预览与确认令牌，第二次带 confirm_token 才真正删除。",
        "inputSchema": _schema({
            "paths": {"type": "array", "items": {"type": "string"}},
            "confirm_token": {"type": "string"},
        }, ["paths"]),
    },
    {
        "name": "runtime_stats",
        "description": "运维视角的细节：缩略图衍生队列、后台任务登记表、存储冷却分档、稳定 ID 索引。",
        "inputSchema": _schema({}),
    },
]

def _text(payload: Any, is_error: bool = False) -> Dict[str, Any]:
    import json as _json
    body = payload if isinstance(payload, str) else _json.dumps(
        payload, ensure_ascii=False, indent=2, default=str)
    return {"content": [{"type": "text", "text": body}], "isError": bool(is_error)}


# ----------------------------------------------------------------
# 各工具实现
# ----------------------------------------------------------------

async def _tool_vault_stats(_args: Dict[str, Any]) -> Dict[str, Any]:
    from services.task_service import tasks_all
    from core.state import _ARCHIVE_JOBS
    from services.derivative_queue import derivative_queue
    from services.storage_provider import storage_index
    from core.cooldown import cooldowns
    from core.task_registry import registry

    tasks = await tasks_all()
    done = [t for t in tasks if str(t.get("_download_status") or "") == "completed"]
    arch = list(_ARCHIVE_JOBS.values())
    arch_by_state: Dict[str, int] = {}
    for j in arch:
        s = str(j.get("state") or "unknown")
        arch_by_state[s] = arch_by_state.get(s, 0) + 1
    return {
        "downloads": {"total": len(tasks), "completed": len(done)},
        "archive": {"total": len(arch), "byState": arch_by_state},
        "derivatives": derivative_queue.stats(),
        "storageIndex": storage_index.stats(),
        "cooldowns": cooldowns.describe("openlist"),
        "backgroundTasks": registry.stats(),
    }


async def _tool_list_cloud_files(args: Dict[str, Any]) -> Dict[str, Any]:
    from services.archive_service import _cloud_archive_rows, _enrich_archive
    from services.openlist_service import _openlist_ready
    page = max(1, int(args.get("page") or 1))
    size = max(1, min(200, int(args.get("page_size") or 20)))
    query = str(args.get("query") or "").strip().lower()
    rows = await _cloud_archive_rows(check_remote=False)
    if query:
        rows = [r for r in rows if query in str(r.get("filename") or "").lower()]
    total = len(rows)
    start = (page - 1) * size
    page_rows = rows[start:start + size]
    ready = await _openlist_ready()
    out = []
    for r in page_rows:
        try:
            _enrich_archive(r, ready)
        except Exception:  # noqa: BLE001
            pass
        out.append({
            # 云端归档行同时有 camelCase 的 uniqueId（任务表原样）与
            # _enrich_archive 补的 unique_id，两者都要认。
            "unique_id": r.get("unique_id") or r.get("uniqueId") or "",
            "filename": r.get("filename"),
            "size": r.get("size"),
            "cloud_path": r.get("cloud_path"),
            "status": r.get("status"),
            "archived_time": r.get("archived_time"),
            "has_thumb": bool(r.get("ol_thumb")),
        })
    return {"total": total, "page": page, "pageSize": size,
            "pages": max(1, (total + size - 1) // size), "files": out}


async def _tool_list_local_files(args: Dict[str, Any]) -> Dict[str, Any]:
    from services.task_service import tasks_all
    limit = max(1, min(500, int(args.get("limit") or 50)))
    query = str(args.get("query") or "").strip().lower()
    tasks = await tasks_all()
    if query:
        tasks = [t for t in tasks if query in str(t.get("filename") or "").lower()]
    out = []
    for t in tasks[:limit]:
        out.append({
            "unique_id": t.get("_unique_id"),
            "filename": t.get("filename"),
            "size": t.get("size"),
            "status": t.get("_download_status"),
            "local_path": t.get("local_path"),
            "telegram_id": t.get("_telegram_id"),
        })
    return {"total": len(tasks), "files": out}


async def _tool_search_files(args: Dict[str, Any]) -> Dict[str, Any]:
    scope = str(args.get("scope") or "all")
    limit = max(1, min(200, int(args.get("limit") or 40)))
    hits: List[Dict[str, Any]] = []
    if scope in ("all", "cloud"):
        cloud = await _tool_list_cloud_files(
            {"page": 1, "page_size": limit, "query": args.get("query")})
        for f in cloud.get("files") or []:
            hits.append(dict(f, source="cloud"))
    if scope in ("all", "local"):
        local = await _tool_list_local_files(
            {"limit": limit, "query": args.get("query")})
        for f in local.get("files") or []:
            hits.append(dict(f, source="local"))
    return {"total": len(hits), "hits": hits[:limit]}


async def _tool_get_download_link(args: Dict[str, Any]) -> Dict[str, Any]:
    from core.signed_url import sign_media_url
    from services.storage_provider import storage_index
    uid = str(args.get("unique_id") or "").strip()
    kind = str(args.get("kind") or "thumb")
    ttl = args.get("ttl")
    if not uid:
        return {"ok": False, "message": "缺少 unique_id"}
    row = storage_index.get(uid) or {}
    signed = sign_media_url(kind, uid, ttl if ttl is None else int(ttl))
    return {"ok": True, "unique_id": uid, "kind": kind,
            "url": signed["url"], "expiresIn": signed["expiresIn"],
            "expiresAt": signed["expires"],
            "knownPath": row.get("path") or "",
            "note": "链接自带 HMAC 签名与过期时间，任何客户端可直接取用"}


async def _tool_list_remote_dir(args: Dict[str, Any]) -> Dict[str, Any]:
    from services.openlist_service import openlist_list_files
    path = str(args.get("path") or "/")
    res = await openlist_list_files(path)
    rows = res.get("files") or res.get("items") or []
    out = [{"name": r.get("name"), "is_dir": bool(r.get("is_dir")),
            "size": r.get("size"), "thumb": r.get("thumb") or ""} for r in rows]
    return {"path": path, "count": len(out), "entries": out[:500]}


async def _tool_openlist_storages(_args: Dict[str, Any]) -> Dict[str, Any]:
    from services.openlist_service import openlist_storages
    rows = await openlist_storages()
    return {"count": len(rows), "storages": rows}


async def _tool_archive_jobs(args: Dict[str, Any]) -> Dict[str, Any]:
    from core.state import _ARCHIVE_JOBS
    state = str(args.get("state") or "").strip()
    limit = max(1, min(500, int(args.get("limit") or 100)))
    rows = [dict(j) for j in _ARCHIVE_JOBS.values()]
    if state:
        rows = [r for r in rows if str(r.get("state") or "") == state]
    rows.sort(key=lambda r: float(r.get("updated_at") or 0), reverse=True)
    out = [{"id": r.get("id"), "unique_id": r.get("unique_id"),
            "filename": r.get("filename"), "state": r.get("state"),
            "progress": r.get("progress"), "remote_path": r.get("remote_path"),
            "size": r.get("size"), "error": r.get("error") or ""}
           for r in rows[:limit]]
    return {"total": len(rows), "jobs": out}


async def _tool_archive_requeue(args: Dict[str, Any]) -> Dict[str, Any]:
    from core.state import _ARCHIVE_JOBS
    from services.archive_service import _archive_enqueue, _archive_save
    ids = [str(x).strip() for x in (args.get("job_ids") or []) if str(x or "").strip()]
    if not ids:
        return {"ok": False, "message": "缺少 job_ids"}
    queued, skipped = [], []
    for jid in ids:
        job = _ARCHIVE_JOBS.get(jid)
        if not job:
            skipped.append({"id": jid, "reason": "任务不存在"})
            continue
        if str(job.get("state") or "") == "done":
            skipped.append({"id": jid, "reason": "已完成，无需重跑"})
            continue
        job["state"] = "queued"
        job["error"] = ""
        job["progress"] = 0
        job["updated_at"] = time.time()
        _archive_enqueue(job)
        queued.append(jid)
    if queued:
        _archive_save()
    return {"ok": True, "queued": queued, "skipped": skipped}


async def _tool_m3u8_tasks(args: Dict[str, Any]) -> Dict[str, Any]:
    from services.m3u8_service import get_m3u8_tasks
    limit = max(1, min(200, int(args.get("limit") or 50)))
    data = get_m3u8_tasks(limit)
    tasks = data.get("tasks") if isinstance(data, dict) else None
    rows = []
    for t in (tasks or [])[:limit]:
        rows.append({"id": t.get("id"), "title": t.get("title"),
                     "filename": t.get("filename"), "state": t.get("state"),
                     "phase": t.get("phase"),
                     "segments": "%s/%s" % (t.get("done_segments"), t.get("total_segments")),
                     "bytes": t.get("downloaded_bytes"),
                     "error": t.get("error") or ""})
    return {"count": len(rows), "tasks": rows}


async def _tool_m3u8_submit(args: Dict[str, Any]) -> Dict[str, Any]:
    from services.m3u8_service import submit_m3u8_task, is_ssrf_safe_url
    url = str(args.get("url") or "").strip()
    if not url:
        return {"ok": False, "message": "缺少 url"}
    safe, why = is_ssrf_safe_url(url)
    if not safe:
        return {"ok": False, "message": "链接被安全策略拒绝：%s" % why}
    task, dup = await submit_m3u8_task(
        url, None, str(args.get("title") or ""), str(args.get("remote_dir") or ""))
    return {"ok": True, "duplicate": bool(dup), "task_id": task.get("id"),
            "filename": task.get("filename"), "state": task.get("state")}


async def _tool_m3u8_cancel(args: Dict[str, Any]) -> Dict[str, Any]:
    from services.m3u8_service import cancel_m3u8_task
    tid = str(args.get("task_id") or "").strip()
    ok = await cancel_m3u8_task(tid) if tid else False
    return {"ok": bool(ok), "task_id": tid,
            "message": "已取消" if ok else "任务不存在或已结束"}


async def _tool_cloud_delete(args: Dict[str, Any]) -> Dict[str, Any]:
    import posixpath
    from core.confirm import confirmations
    from services.openlist_service import _openlist_fs_remove

    raw = args.get("paths") or []
    paths: List[str] = []
    seen = set()
    for item in raw:
        norm = posixpath.normpath("/" + str(item or "").strip().replace("\\", "/").lstrip("/"))
        if not norm or norm == "/" or norm in seen:
            continue
        if len([s for s in norm.split("/") if s]) < 2:
            return {"ok": False, "message": "不允许删除网盘挂载点本身：%s" % norm}
        seen.add(norm)
        paths.append(norm)
    if not paths:
        return {"ok": False, "message": "未指定要删除的路径"}

    token = str(args.get("confirm_token") or "").strip()
    if not token:
        issued = confirmations.issue("cloud_delete", actor="mcp", scope="openlist",
                                     targets=paths)
        return {"ok": False, "requiresConfirmation": True,
                "preview": {"count": len(paths), "paths": paths[:50]},
                "confirm_token": issued["token"],
                "expiresIn": issued["expiresIn"],
                "message": "破坏性操作：确认请带 confirm_token 再调一次"}

    status, why, _row = confirmations.consume(
        token, "cloud_delete", actor="mcp", scope="openlist", targets=paths)
    if status != "ok":
        return {"ok": False, "message": why, "status": status}

    grouped: Dict[str, List[str]] = {}
    for p in paths:
        parent, name = posixpath.split(p)
        grouped.setdefault(parent or "/", []).append(name)
    deleted, errors = [], []
    for parent, names in grouped.items():
        try:
            res = await _openlist_fs_remove(parent, names)
            if res.get("success", True):
                deleted.extend(["%s/%s" % (parent.rstrip("/"), n) for n in names])
            else:
                errors.append({"dir": parent, "message": res.get("message") or "删除失败"})
        except Exception as e:  # noqa: BLE001
            errors.append({"dir": parent, "message": str(e)})
    return {"ok": not errors, "deleted": len(deleted), "deletedPaths": deleted,
            "errors": errors}


async def _tool_runtime_stats(_args: Dict[str, Any]) -> Dict[str, Any]:
    from services.derivative_queue import derivative_queue
    from services.storage_provider import storage_index
    from core.cooldown import cooldowns
    from core.task_registry import registry
    return {
        "derivatives": derivative_queue.stats(),
        "derivativeSample": derivative_queue.snapshot(limit=10),
        "storageIndex": storage_index.stats(),
        "cooldownRows": cooldowns.rows(),
        "backgroundTasks": registry.snapshot(),
        "backgroundStats": registry.stats(),
    }


_HANDLERS = {
    "vault_stats": _tool_vault_stats,
    "list_cloud_files": _tool_list_cloud_files,
    "list_local_files": _tool_list_local_files,
    "search_files": _tool_search_files,
    "get_download_link": _tool_get_download_link,
    "list_remote_dir": _tool_list_remote_dir,
    "openlist_storages": _tool_openlist_storages,
    "archive_jobs": _tool_archive_jobs,
    "archive_requeue": _tool_archive_requeue,
    "m3u8_tasks": _tool_m3u8_tasks,
    "m3u8_submit": _tool_m3u8_submit,
    "m3u8_cancel": _tool_m3u8_cancel,
    "cloud_delete": _tool_cloud_delete,
    "runtime_stats": _tool_runtime_stats,
}


# ----------------------------------------------------------------
# JSON-RPC
# ----------------------------------------------------------------

def _rpc_ok(req_id: Any, result: Dict[str, Any]) -> Dict[str, Any]:
    return {"jsonrpc": "2.0", "id": req_id, "result": result}


def _rpc_err(req_id: Any, code: int, message: str) -> Dict[str, Any]:
    return {"jsonrpc": "2.0", "id": req_id,
            "error": {"code": code, "message": message}}


async def handle_rpc(payload: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """处理一条 JSON-RPC 请求；通知类（无 id）返回 None。"""
    if not isinstance(payload, dict):
        return _rpc_err(None, -32600, "Invalid Request")
    method = str(payload.get("method") or "")
    req_id = payload.get("id")
    params = payload.get("params") or {}
    if not isinstance(params, dict):
        params = {}

    if method.startswith("notifications/"):
        return None

    if method == "initialize":
        return _rpc_ok(req_id, {
            "protocolVersion": PROTOCOL_VERSION,
            "capabilities": {"tools": {"listChanged": False}},
            "serverInfo": SERVER_INFO,
            "instructions": "TG Vault 桥接服务：可查询下载/归档状态、列网盘目录、"
                            "生成带签名的文件直链、提交或取消 m3u8 任务。"
                            "删除网盘文件需要两段式确认。",
        })

    if method == "ping":
        return _rpc_ok(req_id, {})

    if method == "tools/list":
        return _rpc_ok(req_id, {"tools": TOOLS})

    if method == "tools/call":
        name = str(params.get("name") or "")
        args = params.get("arguments") or {}
        if not isinstance(args, dict):
            args = {}
        handler = _HANDLERS.get(name)
        if handler is None:
            return _rpc_err(req_id, -32602, "Unknown tool: %s" % name)
        try:
            result = await handler(args)
            return _rpc_ok(req_id, _text(result))
        except Exception as e:  # noqa: BLE001
            log.warning("MCP 工具 %s 执行失败: %s", name, e)
            return _rpc_ok(req_id, _text({"ok": False, "message": str(e)}, is_error=True))

    if method in ("resources/list", "prompts/list"):
        key = "resources" if method.startswith("resources") else "prompts"
        return _rpc_ok(req_id, {key: []})

    return _rpc_err(req_id, -32601, "Method not found: %s" % method)
