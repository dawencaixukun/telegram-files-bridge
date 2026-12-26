# -*- coding: utf-8 -*-
"""
routers/bt.py — 种子（BitTorrent）下载门户接口
================================================
全部走门户 Cookie 鉴权（CSRF 由中间件统一校验，路由内不重复写）。
前端在 templates/submit.html 的「磁力 / 种子」模式里调用。

.torrent 用 base64 走 JSON，不用 multipart —— 少一个 python-multipart 依赖。
"""
import base64
import binascii

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from services.bt_service import (
    bt_config_public,
    bt_config_save,
    bt_engine_status,
    cancel_bt_task,
    delete_bt_task,
    fetch_trackers_from_url,
    get_bt_tasks,
    retry_bt_task,
    submit_bt,
)

router = APIRouter()


def _bt_err(message: str, code: int = 400) -> JSONResponse:
    return JSONResponse({"ok": False, "message": message}, status_code=code)


async def _bt_body(request: Request) -> dict:
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        return {}
    return body if isinstance(body, dict) else {}


@router.get("/api/bt/tasks")
async def bt_tasks(limit: int = 100):
    return JSONResponse(get_bt_tasks(limit=limit))


@router.get("/api/bt/status")
async def bt_status():
    try:
        return JSONResponse({"ok": True, **(await bt_engine_status())})
    except Exception as e:  # noqa: BLE001
        return JSONResponse({"ok": False, "message": str(e)}, status_code=500)


@router.post("/api/bt/submit")
async def bt_submit(request: Request):
    """提交磁力链接（一条）。远端目录可选，留空走默认归档目录与关键词分流。"""
    body = await _bt_body(request)
    magnet = str(body.get("magnet") or body.get("url") or "").strip()
    if not magnet:
        return _bt_err("请填写磁力链接")
    if len(magnet) > 8192:
        return _bt_err("磁力链接过长")
    remote_dir = str(body.get("remote_dir") or "").strip()
    from core.config import _archive_norm_dir
    if remote_dir:
        norm = _archive_norm_dir(remote_dir)
        if norm is None or norm == "/":
            return _bt_err("remote_dir 非法：必须是 / 开头的具体子目录")
        remote_dir = norm
    try:
        task, duplicate = await submit_bt(magnet, remote_dir=remote_dir)
    except Exception as e:  # noqa: BLE001
        return _bt_err(str(e))
    return JSONResponse({
        "ok": True,
        "duplicate": duplicate,
        "task": task,
        "message": "该种子已在下载队列中" if duplicate else "已加入下载队列",
    })


@router.post("/api/bt/torrent")
async def bt_torrent(request: Request):
    """提交 .torrent：body {"data_base64": "...", "filename": "...", "remote_dir": ""}"""
    body = await _bt_body(request)
    raw_b64 = str(body.get("data_base64") or "").strip()
    if not raw_b64:
        return _bt_err("缺少种子文件内容")
    if "," in raw_b64 and raw_b64.lower().startswith("data:"):
        raw_b64 = raw_b64.split(",", 1)[1]
    try:
        data = base64.b64decode(raw_b64, validate=True)
    except (binascii.Error, ValueError):
        return _bt_err("种子文件内容不是合法 base64")
    if not data:
        return _bt_err("种子文件为空")
    if len(data) > 8 * 1024 * 1024:
        return _bt_err("种子文件过大（上限 8 MB）")
    if b"d8:announce" not in data[:4096] and not data.startswith(b"d"):
        return _bt_err("不是合法的 .torrent 文件")
    remote_dir = str(body.get("remote_dir") or "").strip()
    from core.config import _archive_norm_dir
    if remote_dir:
        norm = _archive_norm_dir(remote_dir)
        if norm is None or norm == "/":
            return _bt_err("remote_dir 非法：必须是 / 开头的具体子目录")
        remote_dir = norm
    try:
        task, duplicate = await submit_bt(data, remote_dir=remote_dir)
    except Exception as e:  # noqa: BLE001
        return _bt_err(str(e))
    return JSONResponse({
        "ok": True,
        "duplicate": duplicate,
        "task": task,
        "message": "该种子已在下载队列中" if duplicate else "已加入下载队列",
    })


async def _bt_task_id(request: Request) -> str:
    body = await _bt_body(request)
    return str(body.get("info_hash") or body.get("task_id") or "").strip().lower()


@router.post("/api/bt/cancel")
async def bt_cancel(request: Request):
    ih = await _bt_task_id(request)
    if not ih:
        return _bt_err("缺少 info_hash")
    if not await cancel_bt_task(ih):
        return _bt_err("任务不存在", 404)
    return JSONResponse({"ok": True, "message": "已暂停"})


@router.post("/api/bt/retry")
async def bt_retry(request: Request):
    ih = await _bt_task_id(request)
    if not ih:
        return _bt_err("缺少 info_hash")
    if not await retry_bt_task(ih):
        return _bt_err("任务不存在或无法继续", 404)
    return JSONResponse({"ok": True, "message": "已继续下载"})


@router.post("/api/bt/delete")
async def bt_delete(request: Request):
    ih = await _bt_task_id(request)
    if not ih:
        return _bt_err("缺少 info_hash")
    ok, message, freed = await delete_bt_task(ih)
    if not ok:
        return _bt_err(message, 404)
    return JSONResponse({"ok": True, "message": message, "freed": freed})


@router.get("/api/bt/config")
async def bt_config_get():
    return JSONResponse({"ok": True, "config": bt_config_public()})


@router.post("/api/bt/config")
async def bt_config_set(request: Request):
    body = await _bt_body(request)
    cfg = body.get("config") if isinstance(body.get("config"), dict) else body
    return JSONResponse({"ok": True, "config": bt_config_save(cfg)})


@router.post("/api/bt/trackers/fetch")
async def bt_trackers_fetch(request: Request):
    """按链接导入 Tracker 列表：服务端拉取并解析，返回可用 Tracker 给设置页合并。"""
    body = await _bt_body(request)
    url = str(body.get("url") or "").strip()
    if not url:
        return _bt_err("请填写 Tracker 列表链接")
    if len(url) > 2048:
        return _bt_err("链接过长")
    try:
        items = await fetch_trackers_from_url(url)
    except Exception as e:  # noqa: BLE001
        return _bt_err(str(e))
    if not items:
        return _bt_err("该链接里没有可用的 Tracker（支持 udp / http / https）")
    return JSONResponse({"ok": True, "trackers": items, "count": len(items)})
