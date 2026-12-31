# -*- coding: utf-8 -*-
"""
routers/media.py — 自带授权的媒体出口与破坏性操作确认端点
============================================================
两组端点：

1. **/m/{kind}/{key}**  签名媒体 URL。缩略图 / 预览 / 下载都从这里出，URL 里
   带 HMAC 签名与过期时间，所以：
     · 浏览器 <img> 不再依赖登录 cookie（换设备、发链接都能看）；
     · 可以挂 CDN 或图片代理（它们不会带 cookie）；
     · Bot / AI 能直接拿到一个能点的链接。

   签名只绑定 kind + key + 过期时刻，改任何一个字节都验不过；过期即失效。
   出错一律 403/404，不回显内部细节。

2. **/api/confirm/***  破坏性操作的一次性确认令牌。前端在批量删除前先 issue，
   拿到 token 后再带 confirmToken 调真正的删除接口 —— 确认的对象列表变了
   就不能过（指纹不匹配），过期也不能过。
"""
import os

from fastapi import APIRouter, Request
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse, Response

from core.signed_url import sign_media_url, verify_media_url
from core.confirm import confirmations

router = APIRouter()


def _fail(status: int, msg: str) -> JSONResponse:
    return JSONResponse({"ok": False, "message": msg}, status_code=status)


async def _uid_remote_path(uid: str) -> str:
    from services.storage_provider import storage_index
    path = storage_index.path_of(uid)
    if path:
        return path
    # 索引还没建立（老库升级瞬间）：回落到归档任务表里的 remote_path
    try:
        from core.state import _ARCHIVE_JOBS
        for job in _ARCHIVE_JOBS.values():
            if str(job.get("unique_id") or "") == uid:
                rp = str(job.get("remote_path") or "")
                if rp:
                    storage_index.remember(uid, rp, name=job.get("filename"))
                    return rp
    except Exception:  # noqa: BLE001
        pass
    return ""


async def _uid_local_path(uid: str) -> str:
    try:
        from services.task_service import tasks_all
        for t in await tasks_all():
            if str(t.get("_unique_id") or "") == uid:
                lp = str(t.get("local_path") or "")
                if lp:
                    try:
                        from core.state import _resolve_host_local_path
                        lp = _resolve_host_local_path(lp) or lp
                    except Exception:  # noqa: BLE001
                        pass
                return lp
    except Exception:  # noqa: BLE001
        pass
    return ""


@router.get("/m/{kind}/{key}")
async def signed_media(kind: str, key: str, request: Request, e: str = "", s: str = ""):
    """签名媒体出口。kind 取 thumb / preview / download。"""
    ok, why = verify_media_url(kind, key, e, s)
    if not ok:
        return _fail(403, why or "链接无效")

    if kind == "thumb":
        try:
            from services.storage_provider import get_provider, storage_index
            thumb = storage_index.thumb_of(key)
            if not thumb:
                thumb = await get_provider("openlist").thumb_url(key)
        except Exception:  # noqa: BLE001
            thumb = ""
        if not thumb:
            return _fail(404, "该文件没有可用的网盘缩略图")
        # 网盘缩略图是外部 URL：直接 302，让浏览器/CDN 去取，省一次中转。
        return RedirectResponse(thumb, status_code=302,
                                headers={"Cache-Control": "public, max-age=86400"})

    if kind == "preview":
        # key 形如 "<telegramId>:<thumbnailUniqueId>"
        tg_id, _, thumb_uid = str(key).partition(":")
        if not tg_id or not thumb_uid:
            return _fail(400, "预览标识格式应为 telegramId:uniqueId")
        try:
            from core.backend import BACKEND
            data, ctype = await BACKEND.fetch_file_bytes(tg_id, thumb_uid)
            return Response(content=data, media_type=ctype,
                            headers={"Cache-Control": "private, max-age=86400"})
        except Exception:  # noqa: BLE001
            return _fail(404, "预览不可用")

    if kind == "download":
        remote = await _uid_remote_path(key)
        if remote:
            try:
                from services.openlist_service import openlist_stream_url
                res = await openlist_stream_url(remote)
                url = ""
                if isinstance(res, dict):
                    url = str(res.get("url") or res.get("raw_url") or "")
                elif isinstance(res, str):
                    url = res
                if url.startswith("http"):
                    return RedirectResponse(url, status_code=302)
            except Exception:  # noqa: BLE001
                pass
        local = await _uid_local_path(key)
        if local and os.path.isfile(local):
            return FileResponse(local, filename=os.path.basename(local))
        return _fail(404, "文件不存在于网盘或本地")

    return _fail(400, "不支持的媒体类型")


@router.post("/api/media/sign")
async def api_media_sign(request: Request):
    """批量签发媒体直链。请求体：{uniqueIds:[...], kind:"thumb|preview|download", ttl?}。

    前端「复制直链」、浏览器扩展、Bot 都用这个口，不必各自实现签名逻辑。
    """
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        return _fail(400, "请求体不是合法 JSON")
    if not isinstance(body, dict):
        return _fail(400, "请求体格式错误")
    raw = body.get("uniqueIds")
    if not isinstance(raw, list):
        single = body.get("uniqueId")
        raw = [single] if single else []
    ids = [str(u).strip() for u in raw if str(u or "").strip()][:200]
    if not ids:
        return _fail(400, "缺少 uniqueId")
    kind = str(body.get("kind") or "thumb")
    if kind not in ("thumb", "preview", "download"):
        return _fail(400, "kind 只能是 thumb / preview / download")
    ttl = body.get("ttl")
    ttl_secs = None
    if ttl not in (None, ""):
        try:
            ttl_secs = int(ttl)
        except (TypeError, ValueError, OverflowError):
            return _fail(400, "ttl 必须是整数秒")
        if ttl_secs < 0:
            return _fail(400, "ttl 不能为负数")
    links = [dict(sign_media_url(kind, uid, ttl_secs), uniqueId=uid)
             for uid in ids]
    return {"ok": True, "kind": kind, "count": len(links), "links": links}


@router.post("/api/confirm/issue")
async def api_confirm_issue(request: Request):
    """签发确认令牌。请求体：{action, scope, targets:[...], ttl?}。"""
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        return _fail(400, "请求体不是合法 JSON")
    if not isinstance(body, dict):
        return _fail(400, "请求体格式错误")
    action = str(body.get("action") or "").strip()
    if not action:
        return _fail(400, "缺少 action")
    targets = body.get("targets")
    if not isinstance(targets, list):
        targets = []
    issued = confirmations.issue(
        action,
        actor=str(body.get("actor") or "web"),
        scope=str(body.get("scope") or ""),
        targets=targets,
        ttl=float(body.get("ttl") or 0) or None,
        meta={"issuedBy": "web"},
    )
    return {"ok": True, **issued,
            "message": "请在 %d 秒内完成确认" % issued["expiresIn"]}


@router.post("/api/confirm/consume")
async def api_confirm_consume(request: Request):
    """核销确认令牌（仅校验，不执行操作）。"""
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        return _fail(400, "请求体不是合法 JSON")
    if not isinstance(body, dict):
        return _fail(400, "请求体格式错误")
    status, why, row = confirmations.consume(
        str(body.get("token") or ""),
        str(body.get("action") or ""),
        actor=str(body.get("actor") or "web"),
        scope=str(body.get("scope") or ""),
        targets=body.get("targets") if isinstance(body.get("targets"), list) else [],
    )
    return {"ok": status == "ok", "status": status,
            "message": why or "确认有效", "row": row}


@router.get("/api/confirm/stats")
async def api_confirm_stats():
    return {"ok": True, **confirmations.stats()}
