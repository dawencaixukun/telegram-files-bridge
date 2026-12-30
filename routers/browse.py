# -*- coding: utf-8 -*-

"""
routers/browse.py — 表现层路由模块：Telegram 频道资源浏览与文件批量下载
"""
from core import *
from services import *
import re
import time
import asyncio
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import unquote
from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, JSONResponse, Response
# pm-005：「从 tgb 移除」忽略名单（core/ 不在通配导出里，显式导入）
from core.removed_files import (add_removed, drop_removed, removed_count,
                                removed_items, removed_key)

# 「转发即下载」默认目录模板：转发场景会话名统一是收藏，按月份分目录。
router = APIRouter()

# 会话记忆 cookie 的存活期与合法字符（值形如 tg:chat:type；tg/chat 只允许数字）。
_BROWSE_LAST_TTL = 30 * 86400
_BROWSE_ID_RE = re.compile(r"-?[0-9]{1,25}")
# 缩略图/文件 uniqueId 是 Telegram 的 base64 级串（A-Za-z0-9_-）；
# 640 封面路由只接受这个字符集，非法即 404，不回显任何东西。
_BROWSE_UID_RE = re.compile(r"[A-Za-z0-9_-]{4,128}")


def _browse_has_chat(tree: List[Dict[str, Any]], tg: Any, chat: Any) -> bool:
    """记住的会话是否仍存在：退群/改名/换账号后不能把用户钉在一个空会话上。"""
    for acc in tree or []:
        if str(acc.get("telegramId")) != str(tg):
            continue
        return any(str(c.get("chatId")) == str(chat) for c in (acc.get("chats") or []))
    return False


def _browse_parse_last(raw: Any) -> Optional[Tuple[str, str, str]]:
    """解析「上次看的会话」cookie；格式非法一律当作没有（值来自浏览器，不可信）。"""
    parts = unquote(str(raw or "")).split(":")
    if len(parts) != 3:
        return None
    tg, chat, typ = (p.strip() for p in parts)
    if not _BROWSE_ID_RE.fullmatch(tg) or not _BROWSE_ID_RE.fullmatch(chat):
        return None
    if typ not in {t for t, _ in _BROWSE_TYPES}:
        typ = "media"
    return tg, chat, typ


@router.get("/browse", response_class=HTMLResponse)
async def browse_page(request: Request, tg: str = "", chat: str = "", type: str = "", hide_archived: str = ""):
    """聊天浏览页：选聊天 → 浏览文件 → 勾选下载（收藏 Saved Messages 置顶）。

    会话选择带记忆（用户 m03983）：URL 参数优先，其次上次记住的会话，最后才回落
    默认的收藏；最终选择写回 cookie —— 刷新页面、或从导航栏再点一次「浏览下载」
    （不带任何参数）都停在同一会话，不再跳回收藏。
    """
    tree = await _browse_tree()
    if not tg and not chat:
        saved = _browse_parse_last(request.cookies.get(BROWSE_LAST_COOKIE, ""))
        if saved and _browse_has_chat(tree, saved[0], saved[1]):
            tg, chat = saved[0], saved[1]
            if not type:
                type = saved[2]
    if (not tg or not chat) and tree:
        tg = str(tree[0]["telegramId"])
        chats0 = tree[0]["chats"]
        if chats0:
            chat = str(chats0[0]["chatId"])
    # 只保留「媒体 / 链接」两个入口；老链接里的 type=document/video/audio 一律回落 media。
    if type not in {t for t, _ in _BROWSE_TYPES}:
        type = "media"
    cur_title = "—"
    if tree and tg and chat:
        for acc in tree:
            if str(acc.get("telegramId")) == str(tg):
                for c in acc.get("chats", []):
                    if str(c.get("chatId")) == str(chat):
                        cur_title = str(c.get("title") or "聊天")
                        break
                break
    hide_arch = bool(hide_archived and hide_archived not in ("0", "false", "False"))
    (rows, count, cursor, dedup), ctx = await asyncio.gather(
        _browse_files(tg, chat, type, hide_archived=hide_arch),
        _ctx(request, "browse", "browse"),
    )
    ctx.update({
        "tree": tree,
        "sel_tg": str(tg or ""),
        "sel_chat": str(chat or ""),
        "sel_type": type,
        "cur_title": cur_title,
        "browse_rows": rows,
        "browse_count": count,
        "browse_cursor": cursor,
        "browse_collapsed": dedup["collapsed"],
        "browse_loaded": dedup["loaded"],
        "browse_types": _BROWSE_TYPES,
        "hide_archived": hide_arch,
        # OpenList 外部访问域名：卡片上的「OpenList」直达按钮要用它拼公网地址
        # （内网 127.0.0.1 在用户浏览器里打不开）。
        "openlist_public_base": str(_ARCHIVE_CONFIG.get("publicBaseUrl") or ""),
        # 侧栏白名单（显式打开的会话）
        "browse_pins": _browse_pins_all(),
        # pm-005：「已移除 N 条」pill 的数据源（0 条时模板整块不渲染）
        "browse_removed_count": removed_count(),
        "browse_removed_items": _removed_items_view(),
    })
    resp = templates.TemplateResponse("browse.html", ctx)
    # httponly=False：前端切会话时也要即时写同一个 cookie（省一次往返），
    # 服务端这里只是兜底 —— 首次进入、或前端 JS 没跑起来时也能记住。
    if tg and chat:
        resp.set_cookie(
            BROWSE_LAST_COOKIE, "%s:%s:%s" % (tg, chat, type),
            max_age=_BROWSE_LAST_TTL, httponly=False, samesite="lax",
            path="/", secure=SECURE_COOKIE,
        )
    return resp


@router.get("/browse/account-tree", response_class=JSONResponse)
async def browse_account_tree(tg: str = ""):
    """返回**完整**会话树（不做白名单过滤），供浏览页「管理会话」面板列出候选。

    必须用 full=True：面板要能列出全部会话。hidden 字段 = 全集里当前关着的
    chatId 列表（新会话默认关，也在里面）；shown = 显式打开的白名单。
    """
    tree = await _browse_tree(full=True)
    universe = [str(c.get("chatId")) for acc in tree
                for c in (acc.get("chats") or [])]
    tg_ids = [acc.get("telegramId") for acc in tree]
    hidden = hidden_among(universe, tg_ids)
    return JSONResponse({"ok": True, "tree": tree, "hidden": hidden,
                         "shown": _browse_pins_all()})


@router.post("/browse/pins")
async def browse_set_pins(request: Request):
    """设置单个会话的显示态（白名单模型：开 = 显示+缓存，关 = 隐藏）。

    体：{"tg": "<telegramId>", "chat": "<chatId>", "pinned": true|false}
    pinned=True  => 在侧栏显示；pinned=False => 从侧栏隐藏。
    返回的 shown 字段是该会话当前是否在侧栏显示。
    """
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        body = {}
    if not isinstance(body, dict):
        body = {}
    chat = str(body.get("chat") or "").strip()
    if not chat:
        return JSONResponse({"ok": False, "message": "缺少会话 ID"}, status_code=400)
    pinned = bool(body.get("pinned"))
    now_shown = _browse_pin_apply(chat, pinned)
    # 缓存白名单共用显示开关：关=清索引缓存，开=触发回填（Kurigram）
    hook = getattr(BACKEND, "on_chat_visibility_changed", None)
    if hook is not None:
        await hook([chat], now_shown)
    return JSONResponse({"ok": True, "chat": chat, "pinned": pinned,
                         "shown": now_shown})


@router.post("/browse/pins/bulk")
async def browse_set_pins_bulk(request: Request):
    """批量设置显示态。体：{"chats": [...], "pinned": true|false}

    pinned=True => 显示；pinned=False => 隐藏（白名单）。
    一次请求、一次落盘：前端「全选/取消全选」一次提交几十上百个 chatId。
    """
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        body = {}
    if not isinstance(body, dict):
        body = {}
    chats = body.get("chats")
    if not isinstance(chats, list):
        return JSONResponse({"ok": False, "message": "chats 必须是数组"}, status_code=400)
    shown = bool(body.get("pinned"))
    changed_ids = _browse_pins_apply_many_ids(chats, shown)
    hook = getattr(BACKEND, "on_chat_visibility_changed", None)
    if hook is not None and changed_ids:
        await hook(changed_ids, shown)
    return JSONResponse({"ok": True, "changed": len(changed_ids),
                         "shown": _browse_pins_all()})


@router.post("/browse/pins/clear")
async def browse_clear_pins(request: Request):
    """显示全部会话：把当前全集全部打开（白名单模型下「全部」以全集为准；
    之后新关注的会话仍默认关）。

    能一次做完就一次做完 —— 逐个 POST /browse/pins 会有 N 次磁盘写入与 N 次
    网络往返，且中途失败会留下「开了一半」的状态。
    """
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        body = {}
    if not isinstance(body, dict):
        body = {}
    tree = await _browse_tree(full=True)
    universe = [str(c.get("chatId")) for acc in tree
                for c in (acc.get("chats") or []) if not c.get("saved")]
    removed_ids = _browse_pins_clear_ids(universe)
    hook = getattr(BACKEND, "on_chat_visibility_changed", None)
    if hook is not None and removed_ids:
        await hook(None, True)  # 全部恢复显示：排一轮可见会话回填
    return JSONResponse({"ok": True, "removed": len(removed_ids),
                         "shown": _browse_pins_all()})


@router.get("/browse/watch-rules")
async def browse_watch_rules():
    """返回「转发即下载」状态：chatKey => watch 规则 id 映射。

    管理会话面板据此渲染每个会话的开关：一条 watch 订阅规则 = 一个自动下载会话。
    只输出 watch 规则（普通订阅规则不进这个面板，避免语义混淆）。
    """
    rules: Dict[str, Any] = {}
    for r in _SUB_RULES.values():
        if not r.get("watch"):
            continue
        key = f"{r.get('telegramId')}:{r.get('chatId')}"
        rules[key] = {
            "id": r.get("id"),
            "chatTitle": str(r.get("chatTitle") or ""),
            "enabled": bool(r.get("enabled")),
            "dirTemplate": str(r.get("dirTemplate") or ""),
        }
    return JSONResponse({"ok": True, "rules": rules})


@router.post("/browse/watch-rules")
async def browse_watch_rules_set(request: Request):
    """设置单个会话的「转发即下载」开关（无确认、即时落盘）。

    体：{"tg": "<telegramId>", "chat": "<chatId>", "title": "<会话名>", "on": true|false}
    on=true  => 建一条 watch=True 的订阅规则（默认目录模板，订阅页可改）
    on=false => 删除该会话的 watch 规则（规则不存在按成功处理，幂等）
    开关语义与「管理会话」一致：拨上去立即生效，成功失败都弹 toast，不弹确认框。
    """
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        body = {}
    if not isinstance(body, dict):
        body = {}
    tg = str(body.get("tg") or "").strip()
    chat = str(body.get("chat") or "").strip()
    title = str(body.get("title") or "聊天").strip() or "聊天"
    on = bool(body.get("on"))
    if not tg or not chat:
        return JSONResponse({"ok": False, "message": "缺少账号或会话 ID"}, status_code=400)

    # 定位该会话已有的规则（无论是否 watch —— 同一会话只允许一条规则）
    existing = None
    for r in _SUB_RULES.values():
        if str(r.get("telegramId")) == tg and str(r.get("chatId")) == chat:
            existing = r
            break

    if on:
        if existing is not None:
            # 已有规则：只翻 watch 开关，不动用户的目录模板等配置
            if not existing.get("watch"):
                existing["watch"] = True
                _subs_save()
            return JSONResponse({"ok": True, "on": True, "ruleId": existing.get("id"),
                                 "message": "已开启：新转发将自动下载并归档"})
        if len(_SUB_RULES) >= _SUBS_MAX_RULES:
            return JSONResponse({"ok": False, "message": "规则数量已达上限（%d 条）" % _SUBS_MAX_RULES})
        # 默认目录不写死网盘前缀（各机器 OpenList 挂载不同：本机是 /阿里云盘，34 是 /onedrive…）。
        # 以归档设置里的 defaultDir 为根（用户在设置页自己配的、必然是其 OpenList 实际存在的挂载）；
        # 未配置则拒绝开启并明确引导，绝不瞎猜挂载名（瞎猜 = "storage not found" 归档全挂）。
        base_dir = str(_ARCHIVE_CONFIG.get("defaultDir") or "").strip().rstrip("/")
        if not base_dir or base_dir == "/":
            return JSONResponse({
                "ok": False,
                "message": "请先在「归档设置 → 默认归档目录」里配置你的网盘目录（如 /onedrive 或 /阿里云盘），再开启转发即下载",
            })
        rule = {
            "id": secrets.token_hex(6),
            "telegramId": tg,
            "chatId": chat,
            "chatTitle": title,
            "enabled": True,
            "priority": 0,
            "dirTemplate": base_dir,
            "deleteLocal": bool(_ARCHIVE_CONFIG.get("deleteLocal", deployment_mode() != "nas")),
            "policy": "skip" if str(_ARCHIVE_CONFIG.get("policy") or "").lower() == "skip" else "overwrite",
            "watch": True,
            "created_at": time.time(),
            "stats": {"enqueued": 0, "done": 0, "failed": 0, "last_hit_at": 0.0},
        }
        _SUB_RULES[rule["id"]] = rule
        _subs_save()
        LOG_STORE.append("INFO", "开启转发即下载：%s（监听新消息自动下载归档）" % title)
        return JSONResponse({"ok": True, "on": True, "ruleId": rule["id"],
                             "message": "已开启：新转发将自动下载并归档"})

    # on=false：关掉监听。普通订阅规则只关 watch 开关（保留归档配置）；
    # 没有规则视为从未开启，幂等返回成功。
    if existing is None:
        return JSONResponse({"ok": True, "on": False, "message": "已关闭"})
    if existing.get("watch"):
        existing["watch"] = False
        _subs_save()
        LOG_STORE.append("INFO", "关闭转发即下载：%s" % str(existing.get("chatTitle") or title))
    return JSONResponse({"ok": True, "on": False, "message": "已关闭"})


@router.get("/partials/browse-files", response_class=HTMLResponse)
async def partial_browse_files(request: Request, tg: str = "", chat: str = "",
                               type: str = "media", cursor: str = "0", hide_archived: str = ""):
    """文件列表 htmx 片段（含"加载更多"游标行）。/partials/* 已由门禁返回 401 JSON。"""
    try:
        cur = int(cursor or 0)
    except ValueError:
        cur = 0
    if type not in {t for t, _ in _BROWSE_TYPES}:
        type = "media"
    hide_arch = bool(hide_archived and hide_archived not in ("0", "false", "False"))
    rows, count, next_cursor, dedup = await _browse_files(tg, chat, type, cur, hide_archived=hide_arch)
    # 「链接」页的行结构与文件卡片完全不同（没有 fileId/缩略图 uid，只有
    # 消息正文 + 链接），必须换片段渲染；调用方仍是同一个 htmx 链接与游标行。
    tpl_name = "partials/_browse_links.html" if type == "link" else "partials/_browse_files.html"
    return templates.TemplateResponse(tpl_name, {
        "request": request,
        "browse_rows": rows,
        "browse_count": count,
        "browse_cursor": next_cursor,
        "browse_collapsed": dedup["collapsed"],
        "browse_loaded": dedup["loaded"],
        "sel_tg": str(tg or ""),
        "sel_chat": str(chat or ""),
        "sel_type": type,
        "hide_archived": hide_arch,
    })


@router.get("/browse/frame-cover/{uid}")
async def browse_frame_cover(uid: str):
    """pm-008：浏览页封面的 640px 抽帧图。

    只读 cache/frame_thumbs，**绝不在请求里等抽帧**（Planner 边界②：不拖慢
    /browse）；没缓存就 404，前端保留 320 原图、不留空白框（边界③）。
    uid 只接受 base64 级字符，非法即 404。
    """
    key = str(uid or "").strip()
    if not key or not _BROWSE_UID_RE.fullmatch(key):
        return Response(status_code=404)
    data = await browse_frame_bytes(key)
    if not data:
        return Response(status_code=404)
    return Response(content=data, media_type="image/jpeg",
                    headers={"Cache-Control": "private, max-age=86400"})


@router.post("/browse/link-download")
async def browse_link_download(request: Request):
    """浏览页「链接」筛选的下载入口：{links:[t.me…]} → 两跳解析入队。

    与 /browse/download 的区别：链接页手里只有消息里的链接文本，没有
    FileRecord，必须先 GetMessageLinkInfo 解析出文件（同 /submit 的链路，
    复用 _resolve_links_to_files 的查重与节流）。
    """
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        body = {}
    if not isinstance(body, dict):
        body = {}
    raw = body.get("links")
    if isinstance(raw, str):
        raw = [raw]
    clean: List[str] = []
    for item in raw if isinstance(raw, list) else []:
        u = str(item or "").strip()
        if u and u not in clean:
            clean.append(u)
    if not clean:
        return JSONResponse({"ok": False, "message": "没有选中可下载的链接"})
    # 已归档的链接卡片点「⚡ 强制重新下载」要绕过查重（用户 m05830）：
    # 抽屉里的显式按钮就是「我知道它归档过，仍要重下」的唯一入口。
    force = bool(body.get("force"))
    raw_notes = body.get("notes")
    notes: Dict[str, str] = {}
    if isinstance(raw_notes, dict):
        for k, v in raw_notes.items():
            n = _sanitize_note_filename(str(v or ""))
            if n:
                notes[str(k)] = n
    # 磁盘水位熔断：链接解析成文件后同样要落盘，保护水位必须提前拦
    guard = await _disk_guard_or_enqueue_links(clean, "browse")
    if guard is not None:
        return JSONResponse(guard)
    try:
        ok_count, err = await _resolve_links_to_files(
            clean, force=force, notes_by_link=(notes or None))
    except Exception as e:  # noqa: BLE001
        log.error("browse 链接下载失败: %s", e)
        return JSONResponse({"ok": False, "message": _tg_err_public(e)})
    if ok_count:
        return JSONResponse({"ok": True, "count": ok_count,
                             "message": "已%s提交 %d 条链接" % ("强制" if force else "", ok_count)})
    return JSONResponse({"ok": False, "message": err or "链接解析不到可下载的文件"})


def _link_dup_of(row: Dict[str, Any]) -> Dict[str, Any]:
    """候选文件是否「已下过 / 已归档」。只查内存里的两块同步索引，
    解析阶段不打 tasks_all（6 条链接 × N 个候选，远程查询扛不住）。

    返回查重结果本身（含 asset.filename）而不是一个字符串：带备注名的候选要
    复用 _dedup_allows_custom_name 判断「改名重存」，只给类型会丢掉已存文件名。
    """
    uid = str(row.get("uniqueId") or "").strip()
    if not uid or uid in _DELETED_LOCAL_UIDS:
        return {}
    try:
        got = _downloaded_registry_get(uid)
    except Exception:  # noqa: BLE001
        got = None
    if got:
        return {"duplicate": True, "duplicateType": "history",
                "asset": {"filename": str((got or {}).get("filename") or row.get("filename") or "")}}
    try:
        job = _archive_registry_lookup(uid, str(row.get("filename") or ""), row.get("size"))
    except Exception:  # noqa: BLE001
        job = None
    if job:
        return {"duplicate": True, "duplicateType": "cloud",
                "asset": {"filename": str(job.get("filename") or job.get("raw_filename") or "")}}
    return {}


@router.post("/browse/link-resolve")
async def browse_link_resolve(request: Request):
    """「链接」页解析入口：{links:[t.me…], tg?:账号} → 文件候选（带缩略图）。

    相册/图集消息一条链接会解析出多条视频，前端据此「单条直下、多条弹窗选」。
    解析首跳要现取频道消息（实测 24.8 秒），结果在服务层缓存 10 分钟，
    卡片缩略图预取与弹窗下载复用同一份缓存，不重复打 TDLib。
    """
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        body = {}
    if not isinstance(body, dict):
        body = {}
    raw = body.get("links")
    if isinstance(raw, str):
        raw = [raw]
    clean: List[str] = []
    for item in raw if isinstance(raw, list) else []:
        u = str(item or "").strip()
        if u and u not in clean:
            clean.append(u)
    if not clean:
        return JSONResponse({"ok": False, "files": [], "message": "没有可解析的链接"})
    clean = clean[:6]      # 单次上限：每条最长 90 秒，别把请求拖成几分钟
    tg = body.get("tg") or None
    # 链接后写的文字就是这个视频的名字（用户 m02318）：前端从卡片 data-note 传上来
    raw_notes = body.get("notes")
    notes: Dict[str, str] = {}
    if isinstance(raw_notes, dict):
        for k, v in raw_notes.items():
            n = _sanitize_note_filename(str(v or ""))
            if n:
                notes[str(k)] = n
    results: List[Dict[str, Any]] = []
    files: List[Dict[str, Any]] = []
    seen_key: set = set()
    errors: List[str] = []
    for u in clean:
        try:
            res = await _resolve_link_candidates(u, tg_id=tg)
        except Exception as e:  # noqa: BLE001
            log.error("browse 链接解析失败(%s): %s", u, e)
            res = {"ok": False, "link": u, "files": [], "message": _tg_err_public(e)}
        note = notes.get(u, "")
        res = dict(res)            # 解析结果来自服务层缓存，改字段必须先 copy
        if note:
            res["note"] = note
        results.append(res)
        _before = len(files)      # 本轮摊平出来的候选从 files[_before:] 起
        for f in res.get("files") or []:
            k = (f.get("chatId"), f.get("messageId"))
            if k in seen_key:
                continue
            seen_key.add(k)
            row = dict(f)
            if note:
                # 弹窗与前端都用这个显示名：备注名 + 真实扩展名
                row["note"] = note
                row["displayName"] = _note_filename(note, row)
            # 已下过/已归档的候选必须挡住（用户 m04699）：以前只标个「已归档」还
            # 默认勾选，用户顺着点下去就是重复下载。现在标类型 + blocked，
            # 前端据此默认不勾、单条时不自动提交。
            # 带备注名且与已存名字不同 = 改名重存（用户 m02318），与
            # /browse/download 的判定保持一致，否则两边结论会打架。
            _dup = _link_dup_of(row)
            if _dup and note and _dedup_allows_custom_name(_dup, row.get("displayName") or ""):
                _dup = {}
            if _dup:
                row["dupType"] = _dup["duplicateType"]
                row["dupLabel"] = "已下载" if _dup["duplicateType"] == "history" else "已归档"
                row["blocked"] = True
            files.append(row)
        # 整条链接都被挡时前端要直接给结论，不用再逐个候选判断。
        # 必须看刚摊平出来的 row（带 blocked），res["files"] 是服务层缓存里的原件。
        # 按「本轮新增」切片而不是按 link 字段过滤：候选可能没带 link（单测/旧缓存），
        # 一旦过滤成空表 blocked 就成了 False，等于放行。
        _link_rows = files[_before:]
        res["blocked"] = bool(_link_rows) and all(x.get("blocked") for x in _link_rows)
        if not res.get("ok") and res.get("message"):
            errors.append(str(res["message"]))
    return JSONResponse({
        "ok": bool(files),
        "count": len(files),
        "links": results,
        "files": files,
        "message": "" if files else (errors[0] if errors else "链接解析不到可下载的文件"),
    })


@router.post("/browse/link-thumbs")
async def browse_link_thumbs(request: Request):
    """「链接」页缩略图预取：{links:[…], tg?} → {thumbs:{link:{src, fb}}}。

    前端一次请求拿整页的缩略图映射（一张「精灵表」），卡片不必先解析就能显示
    画面。服务端并发 4 解析、10 分钟缓存，重复渲染不再回 TDLib。
    """
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        body = {}
    if not isinstance(body, dict):
        body = {}
    raw = body.get("links")
    if isinstance(raw, str):
        raw = [raw]
    clean: List[str] = []
    for item in raw if isinstance(raw, list) else []:
        u = str(item or "").strip()
        if u and u not in clean:
            clean.append(u)
    if not clean:
        return JSONResponse({"ok": False, "thumbs": {}, "count": 0,
                             "message": "没有可解析的链接"})
    try:
        res = await _resolve_link_thumbs(clean, tg_id=body.get("tg") or None)
    except Exception as e:  # noqa: BLE001
        log.error("browse 批量取缩略图失败: %s", e)
        return JSONResponse({"ok": False, "thumbs": {}, "count": 0,
                             "message": _tg_err_public(e)})
    return JSONResponse(res)


@router.post("/browse/download")
async def browse_download(request: Request):
    """浏览页勾选下载：{files:[{telegramId,chatId,messageId,fileId}]} → 批量下载。
    与 /submit 的两跳链接解析不同，浏览页手里已是完整 FileRecord，
    直接走 /files/start-download-multiple（后端契约见 start_download_multiple）。
    """
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        body = {}
    # 请求体可能是合法 JSON 但不是对象（列表/字符串/数字）。下方多处按 dict 取值，
    # 不归一化就会 AttributeError → HTTP 500。归一化为 dict 后再处理。
    if not isinstance(body, dict):
        body = {}
    raw = body.get("files")
    seen = set()
    payload_files: List[Dict[str, Any]] = []
    skipped_dup = 0
    skipped_local = 0
    last_cloud_res = None
    last_local_res = None
    last_task_res = None
    skipped_task = 0
    notes_dirty = False
    # 提交成功后要写入已下载台账的元信息（uid/文件名/大小/来源消息）
    submit_meta: List[Dict[str, Any]] = []
    force = bool(body.get("force"))

    tasks_list = None
    if not force:
        try:
            tasks_list = await tasks_all()
        except Exception:
            tasks_list = []

    for f in raw if isinstance(raw, list) else []:
        if not isinstance(f, dict):
            continue
        try:
            item = {
                "telegramId": int(f.get("telegramId")),
                "chatId": int(f.get("chatId")),
                "messageId": int(f.get("messageId")),
                "fileId": int(f.get("fileId")),
            }
        except (TypeError, ValueError):
            continue
        uid = str(f.get("uniqueId") or "")
        fn = str(f.get("filename") or f.get("name") or "")
        sz = f.get("size")

        # 链接后写的文字 = 用户指定的文件名（用户 m02318）：写进 _CUSTOM_FILE_NOTES
        # 后，下载、归档、列表展示都会用这个名字，而不是 Telegram 原始文件名。
        note = _sanitize_note_filename(str(f.get("note") or ""))
        want_name = ""
        if note:
            if uid:
                _CUSTOM_FILE_NOTES[uid] = note
            if item["chatId"] and item["messageId"]:
                _CUSTOM_FILE_NOTES["msg:%s:%s" % (item["chatId"], item["messageId"])] = note
            want_name = _note_filename(note, {
                "uniqueId": uid, "fileName": fn,
                "mimeType": f.get("mimeType"), "type": f.get("type"),
            })
            notes_dirty = True

        # 查重指纹与智能关联（非 force 时）：已在云端网盘或本地在存均进行智能拦截与提示
        if not force:
            d_res = await _check_file_dedup(uid, fn, sz, tasks_list=tasks_list)
            # 同一个指纹但用户起了新名字 → 改名重存，不算重复（否则用户点了解析
            # 就只能拿到「云端已归档」的拦截提示，永远下不到自己命名的副本）
            if d_res.get("duplicate") and note and _dedup_allows_custom_name(d_res, want_name):
                d_res = {"duplicate": False, "duplicateType": "none"}
            if d_res.get("duplicate"):
                # 四种重复都必须拦下：云端已归档 / 本地在存 / 已下载过（台账）/
                # 已在下载队列。历史实现只拦 cloud 与 local，'task' 会顺着落到
                # 入队逻辑里 —— 连续点两次解析就会把同一文件提交两遍。
                dt = str(d_res.get("duplicateType") or "")
                if dt == "cloud":
                    skipped_dup += 1
                    last_cloud_res = d_res
                    continue
                elif dt == "task":
                    skipped_task += 1
                    last_task_res = d_res
                    continue
                else:
                    skipped_local += 1
                    last_local_res = d_res
                    continue

        key = (item["telegramId"], item["chatId"], uid) if uid else \
              (item["telegramId"], item["chatId"], item["messageId"], item["fileId"])
        if key in seen:
            skipped_dup += 1
            continue
        seen.add(key)
        payload_files.append(item)
        submit_meta.append({
            "uid": uid,
            # 台账里存「最终会落成的名字」：带备注时就是备注名，查重时才比得准
            "filename": want_name or fn,
            "size": sz,
            "chat_id": item["chatId"],
            "msg_id": item["messageId"],
            # 节流可能只放行一部分，靠这个三元组把没提交的剔出台账
            "key": (item["telegramId"], item["chatId"], item["messageId"]),
        })

    if notes_dirty:
        try:
            _custom_notes_save()     # 备注名持久化：重启后归档命名仍然生效
        except Exception as e:  # noqa: BLE001
            log.warning("保存自定义文件名失败: %s", e)

    if not payload_files:
        if last_cloud_res:
            arch_date = last_cloud_res["asset"]["archivedDate"]
            drive = last_cloud_res["asset"]["drive"]
            rp = last_cloud_res["asset"]["cloudPath"]
            msg = f"云端已于 {arch_date} 归档至 {drive} 路径：{rp}"
            return JSONResponse({
                "ok": False,
                "code": "DUPLICATE_ASSET",
                "duplicateType": "cloud",
                "message": msg,
                "skippedDup": skipped_dup,
                "asset": last_cloud_res["asset"],
                "actions": last_cloud_res["actions"]
            })
        elif last_local_res:
            # local（本地在存）与 history（台账已下载过）共用这条分支，
            # 消息文案直接用查重结果里的，避免把「已下载过」说成「本地在存」。
            msg = last_local_res.get("message") or "本地在存：该文件已在本地中转区存在，无需重复下载"
            return JSONResponse({
                "ok": False,
                "code": "DUPLICATE_ASSET",
                "duplicateType": last_local_res.get("duplicateType") or "local",
                "message": msg,
                "skippedDup": skipped_local,
                "asset": last_local_res.get("asset"),
                "actions": last_local_res.get("actions") or []
            })
        elif last_task_res:
            msg = last_task_res.get("message") or "该文件已在下载队列中，无需重复提交"
            return JSONResponse({
                "ok": False,
                "code": "DUPLICATE_ASSET",
                "duplicateType": "task",
                "message": msg,
                "skippedDup": skipped_task,
                "asset": last_task_res.get("asset"),
                "actions": last_task_res.get("actions") or []
            })
        if skipped_dup:
            msg = f"选中的 {skipped_dup} 个文件均已在网盘归档中，已自动跳过重复下载"
        elif skipped_local:
            msg = f"选中的 {skipped_local} 个文件均已下载过，已自动跳过重复下载"
        elif skipped_task:
            msg = f"选中的 {skipped_task} 个文件已在下载队列中，已自动跳过重复提交"
        else:
            msg = "没有选中可下载的文件"
        return JSONResponse({"ok": False, "message": msg, "skippedDup": skipped_dup + skipped_local + skipped_task})

    # 磁盘高低水位熔断保护：85% 熔断挂起 / 75% 唤醒
    guard = await _disk_guard_or_enqueue(raw, payload_files, "/browse/download")
    if guard is not None:
        guard["skippedDuplicates"] = skipped_dup
        return JSONResponse(guard)

    # TG 请求随机节流（防封号）：小批量直通；超并发/预算不足时分批放行或挂起次日续跑
    meta_by_file = {}
    for f in raw if isinstance(raw, list) else []:
        if isinstance(f, dict) and f.get("fileId") is not None:
            meta_by_file[str(f.get("fileId"))] = f
    plan = await throttle_plan_submit(payload_files, "browse", meta_by_file, "浏览页下载")
    if plan is not None:
        payload_files = plan.get("submit") or []
        if not payload_files:
            _tasks_cache_invalidate()
            return JSONResponse({
                "ok": False,
                "code": "THROTTLE_SUSPENDED" if plan.get("suspended") else "THROTTLE_QUEUED",
                "state": "waiting_throttle",
                "count": plan.get("queued", 0),
                "message": plan.get("message"),
                "skippedDuplicates": skipped_dup,
            })

    # 节流分批：台账只记真正下发出去的那些，否则排队中的文件会被误标成已下载
    _live_keys = {(x.get("telegramId"), x.get("chatId"), x.get("messageId")) for x in payload_files}
    submit_meta = [m for m in submit_meta if m.get("key") in _live_keys]

    try:
        await BACKEND.start_download_multiple({"files": payload_files})
        # 记进已下载台账：后端归档删本地后会把它自己的记录重置成 idle/null，
        # 那时再解析同一链接就完全查不到痕迹了（用户 m02614 的重复下载）。
        reg_dirty = False
        for m in submit_meta:
            if _downloaded_registry_put(m["uid"], filename=m["filename"], size=m["size"],
                                        chat_id=m["chat_id"], msg_id=m["msg_id"],
                                        state="queued"):
                reg_dirty = True
        if reg_dirty:
            try:
                _downloaded_registry_save()
            except Exception as e:  # noqa: BLE001
                log.warning("保存已下载台账失败: %s", e)
        _tasks_cache_invalidate()  # 任务页/角标立即可见新任务
        # 关键：/files 在 BackendClient._cached 还有独立 TTL 缓存，不清的话
        # 任务重建拿到的是提交前的旧数据 —— 新任务既进不了任务列表，也触发不了告警
        BACKEND.invalidate_cache()
        extra = {}
        if plan is not None:
            # 分批下发：告知用户总量与排队数（前端 toast 用 message）
            extra = {"message": plan.get("message"), "queuedCount": plan.get("queued", 0)}
        return JSONResponse({"ok": True, "count": len(payload_files),
                             "skippedDuplicates": skipped_dup + skipped_local + skipped_task,
                             **extra})
    except Exception as e:  # noqa: BLE001
        log.error("browse 批量下载失败: %s", e)
        return JSONResponse({"ok": False, "message": _tg_err_public(e)})



# ---------------------------------------------------------------------------
# pm-005：「从 tgb 移除」+ 撤销
# ---------------------------------------------------------------------------
# 语义（PM/Planner 定稿）：只把这条从 tgb 列表里拿掉 —— 不动 TG 原消息、
# 不动 OpenList 云端那份；tgb 本地缓存里如果有这个文件，一起删掉；
# 进行中的下载/归档任务顺手取消。以后浏览列表不显示它、自动归档跳过它。
# 「失败就整笔不生效」：删本地文件失败就不写忽略名单，不能出现
# 「已进名单但文件还在」的半状态。撤销 = 从名单删掉，重新出现在列表里
# （本地文件已经删了不会回来，也不自动重新下载）。
def _removed_row_name(rec: Dict[str, Any]) -> str:
    """popover 里要显示的片名（渲染在模板里做脱敏，这里只回原名）。"""
    return str(rec.get("name") or rec.get("filename") or rec.get("file_name") or "")


def _removed_items_view() -> List[Dict[str, Any]]:
    """忽略名单的对外视图（页面 popover 与 /browse/removed 共用同一份）。"""
    out: List[Dict[str, Any]] = []
    for it in removed_items():
        out.append({
            "key": str(it.get("key") or ""),
            "name": _removed_row_name(it),
            "tg": str(it.get("tg") or ""),
            "chat": str(it.get("chat") or ""),
            "msg": str(it.get("msg") or ""),
            "uid": str(it.get("uid") or ""),
            "removedAt": float(it.get("removed_at") or 0),
        })
    return out


async def _local_remove_for_uid(uid: str) -> Dict[str, Any]:
    """删掉这个 uid 在 tgb 本地的缓存文件（没有就算成功，不报错）。

    返回 {deleted, cancelled[], error}：
    - deleted：真的删掉了一个磁盘文件（撤销时据此回滚 / 提示）；
    - cancelled：顺手取消掉的进行中归档任务 id；
    - error：磁盘文件删不掉的原因（调用方据此整笔不生效）。
    路径只从后端任务台账 / 下载目录扫描还原 —— 不接受请求里给的路径。
    """
    out: Dict[str, Any] = {"deleted": False, "cancelled": [], "error": ""}
    want = str(uid or "").strip()
    if not want:
        return out

    local_path = ""
    try:
        for t in await tasks_all():
            if str(t.get("_unique_id") or t.get("uniqueId") or "") == want:
                local_path = _resolve_host_local_path(str(t.get("local_path") or ""))
                break
    except Exception as e:  # noqa: BLE001
        log.debug("browse remove: 查任务台账失败（uid 尾 %s）: %s", want[-4:],
                  type(e).__name__)
        local_path = ""
    if not local_path:
        try:
            local_path = _downloads_orphan_path(want)
        except Exception as e:  # noqa: BLE001
            log.debug("browse remove: 查下载目录失败（uid 尾 %s）: %s", want[-4:],
                      type(e).__name__)
            local_path = ""

    if local_path and os.path.exists(local_path):
        ok, err = await _safe_delete_local_path(local_path)
        if not ok:
            out["error"] = str(err or "删除磁盘文件失败")
            return out
        out["deleted"] = True
        try:
            _downloads_scan_invalidate()
        except Exception as e:  # noqa: BLE001
            log.debug("browse remove: 下载扫描缓存失效失败: %s", type(e).__name__)

    # 进行中的归档任务：文件已经不在本地了，不能让它继续往云端传脏数据。
    active = _archive_active_of(want)
    if active:
        jid = str(active.get("id") or "")
        task = _ARCHIVE_TASKS.get(jid) if jid else None
        if task is not None and not task.done():
            task.cancel()
        active["state"] = "cancelled"
        active["error"] = "文件已从 tgb 列表移除，归档已取消"
        active["updated_at"] = time.time()
        try:
            _archive_save()
        except Exception as e:  # noqa: BLE001
            log.debug("browse remove: 归档台账保存失败: %s", type(e).__name__)
        if jid:
            out["cancelled"].append(jid)

    if out["deleted"]:
        try:
            _DELETED_LOCAL_UIDS.add(want)
        except Exception as e:  # noqa: BLE001
            log.debug("browse remove: 记录已删 uid 失败: %s", type(e).__name__)
    return out


async def _cancel_archive_for_uid(uid: str) -> List[str]:
    """取消这个 uid 还在排队/上传的归档任务（已上传的不回滚，只是不再继续）。"""
    out: List[str] = []
    want = str(uid or "").strip()
    if not want:
        return out
    active = _archive_active_of(want)
    if not active:
        return out
    jid = str(active.get("id") or "")
    task = _ARCHIVE_TASKS.get(jid) if jid else None
    if task is not None and not task.done():
        task.cancel()
    active["state"] = "cancelled"
    active["error"] = "文件已从 tgb 列表移除，归档已取消"
    active["updated_at"] = time.time()
    try:
        _archive_save()
    except Exception as e:  # noqa: BLE001
        log.debug("browse remove: 归档台账保存失败: %s", type(e).__name__)
    if jid:
        out.append(jid)
    return out


async def _restore_local_removed(uid: str, removed_local: List[str]) -> None:
    """写名单失败时的回滚钩子：本地文件已经删了**回不来**，只把内存里的
    「已删 uid」标记撤掉，让用户至少可以重新下载同一条。"""
    if not uid or not removed_local:
        return
    try:
        _DELETED_LOCAL_UIDS.discard(str(uid))
    except Exception as e:  # noqa: BLE001
        log.debug("browse remove: 回滚已删 uid 标记失败: %s", type(e).__name__)
    try:
        _downloaded_registry_forget(str(uid))
        _downloaded_registry_save()
    except Exception as e:  # noqa: BLE001
        log.debug("browse remove: 回滚下载台账失败: %s", type(e).__name__)


@router.post("/browse/remove")
async def browse_remove(request: Request):
    """从 tgb 列表移除一条（确认由前端 __uiConfirm 完成，这里只执行）。

    体：{tg, chat, msg, uid}（tg/chat/msg 是稳定键的来源）。
    返回：{ok, key, removedLocal[], cancelled[]} —— 失败时整笔不生效。
    """
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        return JSONResponse({"ok": False, "message": "请求体不是合法 JSON"}, status_code=400)
    if not isinstance(body, dict):
        return JSONResponse({"ok": False, "message": "请求体格式错误"}, status_code=400)
    tg, chat, msg = body.get("tg"), body.get("chat"), body.get("msg")
    uid = str(body.get("uid") or "").strip()
    key = removed_key(tg, chat, msg, uid)
    if not key:
        return JSONResponse({"ok": False, "message": "缺少文件标识，无法移除"},
                            status_code=400)

    removed_local: List[str] = []
    cancelled: List[str] = []
    # 1) 本地缓存文件：有就删。删失败 → 整笔不生效（不写名单）。
    if uid:
        try:
            res = await _local_remove_for_uid(uid)
        except Exception as e:  # noqa: BLE001
            log.warning("browse remove: 删除本地缓存失败（消息 %s）: %s",
                        msg, type(e).__name__)
            return JSONResponse({"ok": False,
                                 "message": "操作没成功：本地缓存文件删不掉，已取消这次移除"},
                                status_code=500)
        if res.get("deleted"):
            removed_local.append(uid)
        if res.get("cancelled"):
            cancelled.extend(res["cancelled"])
        if res.get("error"):
            log.warning("browse remove: 本地删除失败（消息 %s）: %s", msg,
                        str(res.get("error"))[:80])
            return JSONResponse({"ok": False,
                                 "message": "操作没成功：本地缓存文件删不掉，已取消这次移除"},
                                status_code=500)

    # 2) 进行中的归档任务：顺手取消（已上传的不回滚，只是不再继续）
    if uid:
        try:
            cancelled.extend(await _cancel_archive_for_uid(uid))
        except Exception as e:  # noqa: BLE001
            log.debug("browse remove: 取消归档任务跳过: %s", type(e).__name__)

    # 3) 写忽略名单（原子写；写不进去 = 整笔不生效）
    # name 只用于「已移除 N 条」popover 显示，不进日志。
    written = add_removed(tg, chat, msg, uid,
                          name=str(body.get("name") or "").strip()[:300])
    if not written:
        try:
            await _restore_local_removed(uid, removed_local)
        except Exception as e:  # noqa: BLE001
            log.debug("browse remove: 回滚本地文件跳过: %s", type(e).__name__)
        return JSONResponse({"ok": False,
                             "message": "操作没成功：忽略名单写不进去，已取消这次移除"},
                            status_code=500)

    log.info("browse remove: 已从列表移除（消息 %s，本地删 %d 个，取消任务 %d 个）",
             msg, len(removed_local), len(cancelled))
    return JSONResponse({"ok": True, "key": written,
                         "removedLocal": removed_local,
                         "cancelled": cancelled,
                         "count": removed_count(),
                         "message": "已从 tgb 移除"})


@router.post("/browse/removed/restore")
async def browse_removed_restore(request: Request):
    """撤销移除：单条（{key}）或全部（{all:true}）。

    撤销只恢复「显示」和「归档资格」—— 本地文件已经删了不会回来，
    **不自动重新下载**，已归档的也不会触发重复上传。
    """
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        return JSONResponse({"ok": False, "message": "请求体不是合法 JSON"}, status_code=400)
    if not isinstance(body, dict):
        return JSONResponse({"ok": False, "message": "请求体格式错误"}, status_code=400)

    keys: List[str] = []
    if body.get("all"):
        keys = [str(it.get("key") or "") for it in removed_items()]
    else:
        k = str(body.get("key") or "").strip()
        if k:
            keys.append(k)
    keys = [k for k in keys if k]
    if not keys:
        return JSONResponse({"ok": False, "message": "没有要恢复的条目"},
                            status_code=400)

    restored = 0
    for k in keys:
        if drop_removed(k):
            restored += 1
    if not restored:
        return JSONResponse({"ok": False, "message": "恢复失败，忽略名单写不进去"},
                            status_code=500)
    log.info("browse removed: 已恢复 %d 条（列表重新显示，不自动重新下载）", restored)
    return JSONResponse({"ok": True, "restored": restored,
                         "count": removed_count(),
                         "message": "已恢复：共 %d 条" % restored})


@router.get("/browse/removed")
async def browse_removed_list():
    """被移除条目列表（「已移除 N 条」popover 的数据源）。"""
    items = _removed_items_view()
    return JSONResponse({"ok": True, "count": len(items), "items": items})
