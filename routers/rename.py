# -*- coding: utf-8 -*-
"""routers/rename.py — 乱码命名页与 API（扫描/拟名队列/确认改名/模型配置）。"""
from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, JSONResponse

from core.templates import templates
from services import rename_service as rs
from services.task_service import _ctx

router = APIRouter()


def _nas_mode() -> bool:
    try:
        from core.state import deployment_mode
        return deployment_mode() == "nas"
    except Exception:
        return False


def _effective_source(source: str) -> str:
    """NAS 藏全部云端入口（验收五条⑤B）：接口兜底强制本地。
    只影响本次请求的来源，不回写已存的 cloud 来源值——切回 VPS 仍可用旧配置。"""
    return "local" if _nas_mode() else source


@router.get("/rename", response_class=HTMLResponse)
async def rename_page(request: Request):
    # base.html 需要 alerts/alert_count/会话状态等公共上下文，必须走 _ctx，
    # 只传 request 会 jinja2 UndefinedError 整页 500。
    ctx = await _ctx(request, "rename", "rename")
    return templates.TemplateResponse("rename.html", ctx)


@router.get("/api/rename/config")
async def rename_config_get():
    return {"ok": True, "config": rs.public_config()}


def _bad_body(msg: str = "请求体格式错误") -> JSONResponse:
    return JSONResponse({"ok": False, "message": msg}, status_code=400)


@router.post("/api/rename/config")
async def rename_config_save(request: Request):
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        return _bad_body("请求体不是合法 JSON")
    if not isinstance(body, dict):
        return _bad_body()
    def _opt(k):  # 字段缺席 = 不改已存值（设置页/乱码页各存一半）
        return str(body.get(k)) if body.get(k) is not None else None
    name_spec = _opt("name_spec")
    if name_spec is not None:
        err = rs.spec_error(name_spec)
        if err:  # 非法命名规格：不保存任何字段，保留旧值
            return {"ok": False, "message": err}
    # NAS 时 config 端点不接收 source：强制本地靠 scan/dirs 兜底，这里不把 'local' 回写进已存配置
    rs.save_config(_opt("base_url"), _opt("model"), _opt("custom_prompt"),
                   _opt("root"),
                   str(body.get("api_key") or "") or None,
                   source=None if _nas_mode() else (_opt("source") or None),
                   local_root=_opt("local_root"),
                   name_spec=name_spec)
    return {"ok": True, "message": "已保存（api_key 不回显，留空不改旧 key）"}


@router.post("/api/rename/spec/preview")
async def rename_spec_preview(request: Request):
    """命名规格实时示例：校验模板 + 用最近一次扫描的真实文件名判定（不保存、不扫描）。"""
    body = {}
    try:
        body = await request.json()
    except Exception:
        pass
    body = body if isinstance(body, dict) else {}
    # name 可选（规则测试，spec §5.2）：透传；不带 name 的旧调用（设置页）行为不变
    _nm = body.get("name")
    return rs.spec_preview(str(body.get("template") or ""),
                           name=(str(_nm) if _nm is not None else None))


@router.post("/api/rename/models")
async def rename_models(request: Request):
    body = {}
    try:
        body = await request.json()
    except Exception:
        pass
    body = body if isinstance(body, dict) else {}
    return await rs.fetch_models(str(body.get("base_url") or ""),
                                 str(body.get("api_key") or "") or None)


@router.post("/api/rename/scan")
async def rename_scan(request: Request):
    body = {}
    try:
        body = await request.json()
    except Exception:
        pass
    body = body if isinstance(body, dict) else {}
    return await rs.scan(str(body.get("root") or ""),
                         source=_effective_source(str(body.get("source") or "")),
                         local_dir=str(body.get("local_root") or ""))


@router.get("/api/rename/items")
async def rename_items():
    sk = rs.list_skipped()
    return {"ok": True, "items": rs.load_items(), "queue": rs.queue_status(),
            "skipped": sk["items"], "skipped_total": sk["total"],
            "undo": rs.undo_info()}


@router.post("/api/rename/start")
async def rename_start():
    return rs.start_queue()


@router.post("/api/rename/confirm")
async def rename_confirm(request: Request):
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        return _bad_body("请求体不是合法 JSON")
    if not isinstance(body, dict):
        return _bad_body()
    return await rs.confirm_rename(str(body.get("id") or ""),
                                   str(body.get("newName") or ""))


@router.post("/api/rename/apply")
async def rename_apply(request: Request):
    """结果页「执行重命名」：批量确认改名，后端记一次撤销快照。"""
    body = {}
    try:
        body = await request.json()
    except Exception:
        pass
    body = body if isinstance(body, dict) else {}
    return await rs.apply_batch(body.get("items") or [])


@router.post("/api/rename/undo")
async def rename_undo():
    """撤销最近一批重命名（只保留一次）。"""
    return await rs.undo_last()


@router.post("/api/rename/dirs")
async def rename_dirs(request: Request):
    """目录选择弹窗：列指定来源某目录下的子目录（只列目录）。"""
    body = {}
    try:
        body = await request.json()
    except Exception:
        pass
    body = body or {}
    return await rs.list_dirs(_effective_source(str(body.get("source") or "")),
                              str(body.get("path") or ""))
