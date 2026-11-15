# -*- coding: utf-8 -*-
"""
routers/ext_m3u8.py — 表现层路由模块：OmniSnag 扩展端 M3U8 远端下载契约
========================================================================
实现 5 大标准契约端点：
  POST /api/ext/m3u8/resolve  — 探测播放列表
  POST /api/ext/m3u8/submit   — 提交下载任务
  GET  /api/ext/m3u8/tasks    — 获取任务列表
  POST /api/ext/m3u8/cancel   — 取消下载任务
  POST /api/ext/m3u8/retry    — 重试失败/取消任务
"""

from typing import Any, Dict, Optional
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from core import *
from services import (
    verify_ext_token,
    check_ext_rate_limit,
    is_ssrf_safe_url,
    resolve_m3u8,
    submit_m3u8_task,
    get_m3u8_tasks,
    cancel_m3u8_task,
    retry_m3u8_task,
    ext_token_info,
    reset_ext_token,
    ext_archive_dirs,
    delete_m3u8_task,
    normalize_m3u8_inputs,
    _M3U8_TASKS,
    _M3U8_MAX_QUEUE,
)

router = APIRouter()


def _authenticate_ext_request(request: Request) -> Optional[JSONResponse]:
    token = request.headers.get("X-Ext-Token", "").strip()
    if not token or not verify_ext_token(token):
        return JSONResponse(
            {
                "ok": False,
                "message": "Token 无效或缺失。请到「设置 → VPS 远程下载推送」核对服务端 .ext_token 里的值。",
            },
            status_code=401,
        )
    if not check_ext_rate_limit(token):
        return JSONResponse(
            {
                "ok": False,
                "message": "触发服务端限流（60 秒 / 120 次），请稍后再试。",
            },
            status_code=429,
        )
    return None


@router.post("/api/ext/m3u8/resolve")
async def ext_m3u8_resolve(request: Request):
    """探测播放列表，返回 master 变体列表或 media 分片摘要信息。"""
    auth_err = _authenticate_ext_request(request)
    if auth_err:
        return auth_err

    try:
        body = await request.json()
    except Exception:
        body = {}
    if not isinstance(body, dict):
        return JSONResponse({"ok": False, "message": "请求体格式错误，必须为 JSON 对象"}, status_code=400)

    url = str(body.get("url") or "").strip()
    if not url:
        return JSONResponse({"ok": False, "message": "缺少 m3u8 地址"}, status_code=400)

    headers = body.get("headers")
    ok, status, data = await resolve_m3u8(url, headers)
    return JSONResponse(data, status_code=status)


@router.post("/api/ext/m3u8/submit")
async def ext_m3u8_submit(request: Request):
    """提交 M3U8 下载任务（自动去重）。"""
    auth_err = _authenticate_ext_request(request)
    if auth_err:
        return auth_err

    try:
        body = await request.json()
    except Exception:
        body = {}
    if not isinstance(body, dict):
        return JSONResponse({"ok": False, "message": "请求体格式错误，必须为 JSON 对象"}, status_code=400)

    url = str(body.get("url") or "").strip()
    if not url:
        return JSONResponse({"ok": False, "message": "缺少 m3u8 地址"}, status_code=400)

    safe, reason = is_ssrf_safe_url(url)
    if not safe:
        return JSONResponse({"ok": False, "message": reason}, status_code=400)

    active_count = sum(1 for t in _M3U8_TASKS.values() if t.get("state") in ("queued", "running"))
    if active_count >= _M3U8_MAX_QUEUE:
        return JSONResponse({"ok": False, "message": "排队任务已达上限，请稍后再试"}, status_code=429)

    title = str(body.get("title") or "").strip()
    headers = body.get("headers")

    # 归档目标目录：插件可选传 remote_dir（别名 archive_dir）。
    # 必须是 / 开头的具体子目录，禁止 .. 与根目录，否则 400。
    from core.config import _archive_norm_dir
    raw_dir = str(body.get("remote_dir") or body.get("archive_dir") or "").strip()
    remote_dir = ""
    if raw_dir:
        norm = _archive_norm_dir(raw_dir)
        if norm is None or norm == "/" or ".." in norm:
            return JSONResponse(
                {"ok": False, "message": "remote_dir 非法：必须是 / 开头的具体子目录"},
                status_code=400,
            )
        remote_dir = norm

    task, duplicate = await submit_m3u8_task(url, headers=headers, title=title, remote_dir=remote_dir)

    return JSONResponse({
        "ok": True,
        "task_id": task["id"],
        "duplicate": duplicate,
        "state": task["state"],
        "remote_dir": remote_dir,
        "message": "服务端已有相同任务（未重复下载）" if duplicate else "已成功提交下载任务",
    })


@router.get("/api/ext/m3u8/tasks")
async def ext_m3u8_tasks(request: Request):
    """获取下载任务列表（进行中优先）。"""
    auth_err = _authenticate_ext_request(request)
    if auth_err:
        return auth_err

    try:
        limit = int(request.query_params.get("limit", 50))
    except (ValueError, TypeError):
        limit = 50
    limit = min(200, max(1, limit))

    res = get_m3u8_tasks(limit=limit)
    return JSONResponse(res)


@router.post("/api/ext/m3u8/cancel")
async def ext_m3u8_cancel(request: Request):
    """取消下载任务（中断网络流与 ffmpeg 子进程）。"""
    auth_err = _authenticate_ext_request(request)
    if auth_err:
        return auth_err

    try:
        body = await request.json()
    except Exception:
        body = {}
    if not isinstance(body, dict):
        return JSONResponse({"ok": False, "message": "请求体格式错误"}, status_code=400)

    task_id = str(body.get("task_id") or "").strip()
    if not task_id:
        return JSONResponse({"ok": False, "message": "缺少 task_id 参数"}, status_code=400)

    success = await cancel_m3u8_task(task_id)
    if not success:
        return JSONResponse({"ok": False, "message": "任务不存在，或当前状态不允许取消"}, status_code=404)

    return JSONResponse({"ok": True, "message": "任务已成功取消"})


@router.post("/api/ext/m3u8/retry")
async def ext_m3u8_retry(request: Request):
    """重试已失败或已取消的任务（支持断点续传）。"""
    auth_err = _authenticate_ext_request(request)
    if auth_err:
        return auth_err

    try:
        body = await request.json()
    except Exception:
        body = {}
    if not isinstance(body, dict):
        return JSONResponse({"ok": False, "message": "请求体格式错误"}, status_code=400)

    task_id = str(body.get("task_id") or "").strip()
    if not task_id:
        return JSONResponse({"ok": False, "message": "缺少 task_id 参数"}, status_code=400)

    success = await retry_m3u8_task(task_id)
    if not success:
        return JSONResponse({"ok": False, "message": "任务不存在，或当前状态不允许重试"}, status_code=404)

    return JSONResponse({
        "ok": True,
        "task_id": task_id,
        "state": "queued",
        "message": "任务已重新入队",
    })


@router.get("/api/ext/m3u8/dirs")
async def ext_m3u8_dirs(request: Request):
    """归档目录浏览（给插件选 remote_dir，实现与网页端 /openlist/dirs 一致）。"""
    auth_err = _authenticate_ext_request(request)
    if auth_err:
        return auth_err
    path = request.query_params.get("path") or "/"
    res = await ext_archive_dirs(path)
    return JSONResponse(res)


@router.post("/api/ext/m3u8/delete")
async def ext_m3u8_delete(request: Request):
    """删除终态任务（回收分片暂存目录与任务记录）。"""
    auth_err = _authenticate_ext_request(request)
    if auth_err:
        return auth_err

    try:
        body = await request.json()
    except Exception:
        body = {}
    if not isinstance(body, dict):
        return JSONResponse({"ok": False, "message": "请求体格式错误"}, status_code=400)

    task_id = str(body.get("task_id") or "").strip()
    if not task_id:
        return JSONResponse({"ok": False, "message": "缺少 task_id 参数"}, status_code=400)

    ok, message, freed = await delete_m3u8_task(task_id)
    if not ok:
        return JSONResponse({"ok": False, "message": message, "freed": 0}, status_code=404)
    return JSONResponse({"ok": True, "message": message, "freed": freed})


# ==================== 门户侧（需登录 + CSRF）====================
@router.get("/api/ext-token/info")
async def ext_token_info_ep():
    """设置页读取插件 Token（明文 + 掩码），走门户门禁。"""
    return JSONResponse(ext_token_info())


@router.post("/api/ext-token/reset")
async def ext_token_reset_ep():
    """设置页重置插件 Token：旧值立即失效。"""
    res = reset_ext_token()
    return JSONResponse(res, status_code=200 if res.get("ok") else 500)


@router.get("/api/m3u8/tasks")
async def portal_m3u8_tasks(limit: int = 50):
    """任务队列页「网页下载」分区：M3U8 任务列表（门户 Cookie 鉴权）。"""
    try:
        limit = int(limit or 50)
    except (TypeError, ValueError):
        limit = 50
    limit = min(200, max(1, limit))
    return JSONResponse(get_m3u8_tasks(limit=limit))


@router.post("/api/m3u8/submit")
async def portal_m3u8_submit(request: Request):
    """提交下载页的 M3U8 批量提交（门户 Cookie + CSRF 鉴权）。

    请求体：
      { "urls": "链接1,链接2\n链接3 自定义名称",  "names": "名称1\n名称2",
        "remote_dir": "/onedrive/剧集" }   # remote_dir 可选

    逐条提交，收集成功/失败明细返回，不做「一条失败全批回滚」——
    用户粘十几条时，坏的那条不该拖累其余。
    """
    try:
        body = await request.json()
    except Exception:
        body = {}
    if not isinstance(body, dict):
        return JSONResponse({"ok": False, "message": "请求体格式错误"}, status_code=400)

    raw = body.get("urls")
    if raw is None:
        raw = body.get("links")

    items, rejects = normalize_m3u8_inputs(raw, body.get("names"))
    if not items and not rejects:
        return JSONResponse({"ok": False, "message": "请至少填写一条 m3u8 链接"}, status_code=400)

    # 归档目标目录（可选）：与插件端点同一套校验
    from core.config import _archive_norm_dir
    raw_dir = str(body.get("remote_dir") or "").strip()
    remote_dir = ""
    if raw_dir:
        norm = _archive_norm_dir(raw_dir)
        if norm is None or norm == "/" or ".." in norm:
            return JSONResponse(
                {"ok": False, "message": "remote_dir 非法：必须是 / 开头的具体子目录"},
                status_code=400,
            )
        remote_dir = norm

    active_count = sum(1 for t in _M3U8_TASKS.values() if t.get("state") in ("queued", "running"))
    results = []
    ok_count = 0

    for it in items:
        url = it["url"]
        title = it["title"] or ""
        safe, reason = is_ssrf_safe_url(url)
        if not safe:
            results.append({"url": url, "title": title, "ok": False, "message": reason})
            continue
        if active_count >= _M3U8_MAX_QUEUE:
            results.append({"url": url, "title": title, "ok": False,
                            "message": "排队任务已达上限，请稍后再试"})
            continue
        try:
            task, duplicate = await submit_m3u8_task(
                url, headers=None, title=title, remote_dir=remote_dir)
        except Exception as e:  # noqa: BLE001
            results.append({"url": url, "title": title, "ok": False, "message": str(e)})
            continue
        if task.get("state") in ("queued", "running"):
            active_count += 1
        ok_count += 1
        results.append({
            "url": url,
            "title": title,
            "ok": True,
            "task_id": task["id"],
            "duplicate": duplicate,
            "filename": task.get("filename") or "",
            "message": "服务端已有相同任务（未重复下载）" if duplicate else "已提交",
        })

    return JSONResponse({
        "ok": ok_count > 0,
        "ok_count": ok_count,
        "total": len(items),
        "rejected": rejects,
        "results": results,
        "remote_dir": remote_dir,
        "message": f"已提交 {ok_count}/{len(items)} 条" if ok_count else "全部提交失败",
    })


@router.post("/api/m3u8/cancel")
async def portal_m3u8_cancel(request: Request):
    """任务队列页取消 M3U8 任务。"""
    try:
        body = await request.json()
    except Exception:
        body = {}
    task_id = str((body or {}).get("task_id") or "").strip()
    if not task_id:
        return JSONResponse({"ok": False, "message": "缺少 task_id 参数"}, status_code=400)
    if not await cancel_m3u8_task(task_id):
        return JSONResponse({"ok": False, "message": "任务不存在，或当前状态不允许取消"}, status_code=404)
    return JSONResponse({"ok": True, "message": "任务已取消"})


@router.post("/api/m3u8/retry")
async def portal_m3u8_retry(request: Request):
    """任务队列页重试 M3U8 任务（断点续传）。"""
    try:
        body = await request.json()
    except Exception:
        body = {}
    task_id = str((body or {}).get("task_id") or "").strip()
    if not task_id:
        return JSONResponse({"ok": False, "message": "缺少 task_id 参数"}, status_code=400)
    if not await retry_m3u8_task(task_id):
        return JSONResponse({"ok": False, "message": "任务不存在，或当前状态不允许重试"}, status_code=404)
    return JSONResponse({"ok": True, "message": "任务已重新入队", "task_id": task_id})


@router.post("/api/m3u8/delete")
async def portal_m3u8_delete(request: Request):
    """任务队列页删除 M3U8 任务（回收分片目录）。"""
    try:
        body = await request.json()
    except Exception:
        body = {}
    task_id = str((body or {}).get("task_id") or "").strip()
    if not task_id:
        return JSONResponse({"ok": False, "message": "缺少 task_id 参数"}, status_code=400)
    ok, message, freed = await delete_m3u8_task(task_id)
    if not ok:
        return JSONResponse({"ok": False, "message": message, "freed": 0}, status_code=404)
    return JSONResponse({"ok": True, "message": message, "freed": freed})

