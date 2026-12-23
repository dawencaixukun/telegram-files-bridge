# -*- coding: utf-8 -*-
"""routers/rename.py — 乱码命名页与 API（扫描/拟名队列/确认改名/模型配置）。"""
from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, JSONResponse

from core.templates import templates
from services import rename_service as rs
from services.task_service import _ctx

router = APIRouter()


@router.get("/rename", response_class=HTMLResponse)
async def rename_page(request: Request):
    # base.html 需要 alerts/alert_count/会话状态等公共上下文，必须走 _ctx，
    # 只传 request 会 jinja2 UndefinedError 整页 500。
    ctx = await _ctx(request, "rename", "rename")
    return templates.TemplateResponse("rename.html", ctx)


@router.get("/api/rename/config")
async def rename_config_get():
    return {"ok": True, "config": rs.public_config()}


@router.post("/api/rename/config")
async def rename_config_save(request: Request):
    body = await request.json()
    rs.save_config(str(body.get("base_url") or ""), str(body.get("model") or ""),
                   str(body.get("custom_prompt") or ""),
                   str(body.get("root") or ""),
                   str(body.get("api_key") or "") or None,
                   source=str(body.get("source") or "") or None,
                   local_root=(str(body.get("local_root"))
                               if body.get("local_root") is not None else None))
    return {"ok": True, "message": "已保存（api_key 不回显，留空不改旧 key）"}


@router.post("/api/rename/models")
async def rename_models(request: Request):
    body = {}
    try:
        body = await request.json()
    except Exception:
        pass
    body = body or {}
    return await rs.fetch_models(str(body.get("base_url") or ""),
                                 str(body.get("api_key") or "") or None)


@router.post("/api/rename/scan")
async def rename_scan(request: Request):
    body = {}
    try:
        body = await request.json()
    except Exception:
        pass
    body = body or {}
    return await rs.scan(str(body.get("root") or ""),
                         source=str(body.get("source") or ""),
                         local_dir=str(body.get("local_root") or ""))


@router.get("/api/rename/items")
async def rename_items():
    return {"ok": True, "items": rs.load_items(), "queue": rs.queue_status()}


@router.post("/api/rename/start")
async def rename_start():
    return rs.start_queue()


@router.post("/api/rename/confirm")
async def rename_confirm(request: Request):
    body = await request.json()
    return await rs.confirm_rename(str(body.get("id") or ""),
                                   str(body.get("newName") or ""))


@router.post("/api/rename/dirs")
async def rename_dirs(request: Request):
    """目录选择弹窗：列指定来源某目录下的子目录（只列目录）。"""
    body = {}
    try:
        body = await request.json()
    except Exception:
        pass
    body = body or {}
    return await rs.list_dirs(str(body.get("source") or ""),
                              str(body.get("path") or ""))
