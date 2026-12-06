# -*- coding: utf-8 -*-
"""
routers/mcp.py — MCP 接入端点（Streamable HTTP 的 JSON-RPC 子集）
==================================================================
客户端（Claude Desktop / Codex / Rikka 等）配置：

    URL:    https://<你的域名>/mcp
    Header: X-MCP-Token: <从 设置 → AI 接入 页复制>

不支持 SSE 推流（GET /mcp 会明确返回 405 并说明），绝大多数客户端用 POST 就够。
"""
import json
from typing import Any, Dict, List

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, Response

from services.mcp_service import (
    PROTOCOL_VERSION, SERVER_INFO, TOOLS, handle_rpc,
    get_or_create_token, reset_token, token_info, verify_token,
)

router = APIRouter()


def _token_from(request: Request) -> str:
    tok = request.headers.get("x-mcp-token") or request.headers.get("X-MCP-Token") or ""
    if tok:
        return tok.strip()
    auth = request.headers.get("authorization") or ""
    if auth.lower().startswith("bearer "):
        return auth[7:].strip()
    return str(request.query_params.get("token") or "").strip()


@router.post("/mcp")
async def mcp_endpoint(request: Request):
    """JSON-RPC 单一入口。批量数组也支持（最多 32 条）。"""
    if not verify_token(_token_from(request)):
        return JSONResponse(
            {"jsonrpc": "2.0", "id": None,
             "error": {"code": -32001, "message": "令牌无效或未配置"}},
            status_code=401)
    try:
        payload = await request.json()
    except Exception:  # noqa: BLE001
        return JSONResponse(
            {"jsonrpc": "2.0", "id": None,
             "error": {"code": -32700, "message": "Parse error"}},
            status_code=400)

    if isinstance(payload, list):
        out: List[Dict[str, Any]] = []
        for item in payload[:32]:
            res = await handle_rpc(item) if isinstance(item, dict) else None
            if res is not None:
                out.append(res)
        return JSONResponse(out if out else {}, status_code=200)

    if not isinstance(payload, dict):
        return JSONResponse(
            {"jsonrpc": "2.0", "id": None,
             "error": {"code": -32600, "message": "Invalid Request"}},
            status_code=400)

    result = await handle_rpc(payload)
    if result is None:
        # 通知（notifications/initialized 等）没有响应体
        return Response(status_code=202)
    return JSONResponse(result)


@router.get("/mcp")
async def mcp_get():
    return JSONResponse({
        "ok": False,
        "message": "本端点不支持 SSE 推流，请用 POST 发送 JSON-RPC 请求",
        "protocolVersion": PROTOCOL_VERSION,
        "serverInfo": SERVER_INFO,
        "methods": ["initialize", "tools/list", "tools/call", "ping"],
    }, status_code=405)


@router.get("/api/mcp/info")
async def api_mcp_info(reveal: bool = False):
    return {"ok": True, **token_info(reveal=reveal), "serverInfo": SERVER_INFO,
            "endpoint": "/mcp",
            "tools": TOOLS}


@router.post("/api/mcp/token/reset")
async def api_mcp_token_reset():
    tok = reset_token()
    return {"ok": True, "token": tok,
            "message": "已生成新的 MCP 令牌，旧令牌立即失效",
            "endpoint": "/mcp"}


@router.get("/api/mcp/tools")
async def api_mcp_tools():
    return {"ok": True, "count": len(TOOLS), "tools": TOOLS}
