# -*- coding: utf-8 -*-

"""
routers/library.py — 表现层路由模块：本地/云端资产库浏览、删除、失效清理与云端取回
"""
from core import *
from services import *
import os
import time
import mimetypes
import asyncio
import posixpath
from typing import Any, Dict, List
from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, JSONResponse, FileResponse, Response
from urllib.parse import quote as _url_quote
import services.openlist_service as _openlist_mod
import services.archive_service as _archive_mod
from core import paths



router = APIRouter()

# 云端归档卡片分页：一组先渲染 60 张。历史实现把 458 张卡一次性塞进 HTML（4 MB，
# 单卡约 8.8 KB 的属性/角标/按钮），服务端序列化和浏览器建 DOM 都要几百毫秒。
CLOUD_PAGE_SIZE = 60


def _cloud_groups_full(cloud_files, mounts) -> List[Dict[str, Any]]:
    """按「落在哪个网盘」分组（顺序：先按真实挂载顺序，再补历史记录里的网盘）。

    返回的每组都带完整 files 列表，页面渲染时再切片，避免两处逻辑各算一遍。
    """
    by_drive: Dict[str, List[Dict[str, Any]]] = {}
    for f in cloud_files:
        by_drive.setdefault(str(f.get("drive") or "默认网盘"), []).append(f)
    ordered_keys = [d for d in mounts if d in by_drive]
    ordered_keys += [k for k in by_drive if k not in ordered_keys]
    groups: List[Dict[str, Any]] = []
    for idx, k in enumerate(ordered_keys):
        rows = by_drive[k]
        total_bytes = sum(int(r.get("size_bytes") or 0) for r in rows)
        missing = sum(1 for r in rows if r.get("status") == "missing")
        groups.append({
            "key": idx,
            "drive": k,
            "files": rows,
            "count": len(rows),
            "size_human": _fmt_size(total_bytes),
            "missing_count": missing,
        })
    return groups


_CLOUD_VID_EXT = {"mp4", "mkv", "mov", "avi", "webm", "m4v", "flv", "wmv", "mpg", "mpeg", "ts", "m2ts", "3gp", "rmvb", "ogv"}
_CLOUD_IMG_EXT = {"jpg", "jpeg", "png", "gif", "webp", "bmp", "heic", "heif", "avif", "svg", "tif", "tiff"}


def _cloud_filename_of(f: Dict[str, Any]) -> str:
    """搜索匹配只用文件名 basename（⑧ 8.1）：f.filename 缺失时回落 path 的 basename，
    回落后比的仍只是那截 basename，目录里的词不算命中。"""
    fn = str(f.get("filename") or "")
    if fn:
        return fn
    raw = str(f.get("path") or f.get("cloud_path") or f.get("remote_path") or "")
    return posixpath.basename(raw) if raw else ""


def _cloud_mediakind_of(f: Dict[str, Any]) -> str:
    """与 _cloud_cards.html 的 _kind 同口径（视频/图片/其它）。"""
    fn = _cloud_filename_of(f)
    ext = fn.rsplit(".", 1)[-1].lower() if "." in fn else ""
    if f.get("_frame_selectable") or ext in _CLOUD_VID_EXT:
        return "video"
    if ext in _CLOUD_IMG_EXT:
        return "image"
    return "file"


def _cloud_highlight_html(filename: str, term: str) -> str:
    """文件名命中词高亮（⑧ 8.6.2）：先按原文找不重叠出现处（大小写不敏感），
    每段单独 HTML 转义后再包 <mark>，保留原文大小写；data-filename 属性不受影响。"""
    import html as _html
    if not term:
        return _html.escape(filename)
    low_fn = filename.lower()
    low_term = term.lower()
    out: List[str] = []
    i = 0
    while True:
        j = low_fn.find(low_term, i)
        if j < 0:
            out.append(_html.escape(filename[i:]))
            break
        out.append(_html.escape(filename[i:j]))
        out.append("<mark>" + _html.escape(filename[j:j + len(term)]) + "</mark>")
        i = j + len(term)
    return "".join(out)


def _cloud_search_filter(files, q: str = "", drive: str = "", remote_dir: str = "",
                         status: str = "", fmt: str = ""):
    """云端搜索/筛选的服务端口径（⑧ 8.1+8.2，AND 组合）。

    q：trim 后非空才生效，只对文件名 basename 做大小写不敏感整串子串匹配
    （不查路径/目录、不分词、不拆词）；命中行顺带挂 _filename_html 供卡片高亮。
    drive 含「默认网盘」兼容（与分组口径一致）；remote_dir/status 精确等值；
    fmt=all 不过滤，否则按 mediakind 等值。
    """
    term = str(q or "").strip().lower()
    drv = str(drive or "")
    rdir = str(remote_dir or "")
    st = str(status or "")
    fm = str(fmt or "all")
    out: List[Dict[str, Any]] = []
    for f in files:
        if term and term not in _cloud_filename_of(f).lower():
            continue
        if drv:
            fd = str(f.get("drive") or "")
            if fd != drv and not (drv == "默认网盘" and not fd):
                continue
        if rdir and str(f.get("remote_dir") or "") != rdir:
            continue
        if st and str(f.get("status") or "") != st:
            continue
        if fm != "all" and _cloud_mediakind_of(f) != fm:
            continue
        out.append(f)
    if term:
        for f in out:
            f["_filename_html"] = _cloud_highlight_html(_cloud_filename_of(f), str(q or "").strip())
    return out


def _cloud_groups_for_page(groups, page_size: int = CLOUD_PAGE_SIZE):
    """把每组截成首屏 page_size 张，并带上 total/rendered 供「加载更多」按钮使用。"""
    out = []
    for g in groups:
        rows = g["files"]
        shown = rows[:page_size]
        out.append({
            **g,
            "files": shown,
            "rendered": len(shown),
            "total": len(rows),
        })
    return out

def _attach_local_thumb(row: Dict[str, Any]) -> None:
    """给「没有任何远端缩略图来源」的本地行挂上本地取图地址。

    TG /preview 与网盘原生 thumb 都不需要它；downloads/ 落地文件两个来源都没有，
    页面只剩一个文件图标（用户 m03829 报的「本地文件缩略图」）。这里只标 uid，
    真正取图在 /library/local/thumb 里按磁盘现状校验 —— 模板拿到坏地址也只会
    触发前端 thumbFallback，降级成扩展名占位，不会出现破图图标。
    """
    if row.get("ol_thumb"):
        return
    if row.get("_telegram_id") and (row.get("_thumb_uid")
                                    or (row.get("_chat_id") and row.get("_msg_id"))):
        return
    lp = _resolve_host_local_path(row.get("local_path"))
    if not lp or not _local_thumb_kind(lp):
        return
    uid = str(row.get("unique_id") or "")
    if uid:
        row["_local_thumb_uid"] = uid


def _local_rows(tasks_list: List[Dict[str, Any]], openlist_ready: bool) -> List[Dict[str, Any]]:
    """本地在存的行 = 后端任务记录 + downloads/ 落地文件。

    downloads/ 里是 m3u8 / 扩展下载的产物，从不写进 Java 后端的 FileRecord，
    只按任务聚合就永远读不到它们：页面里看不到、下不了、删不了，只能占盘
    （用户 m03675 报的就是这个）。合成 uid 前缀 local:，删除/归档时路径只从
    扫描结果还原，不信任请求体。
    """
    _ai = _archive_index_snapshot()
    # 先 enrich 再去重：local_exists 是 _dedup_files 在重复身份之间取谁的依据。
    rows = _dedup_files([_enrich_archive(_to_local_file_from_task(t), openlist_ready, _ai)
                         for t in tasks_list])
    known = [_resolve_host_local_path(str(t.get("local_path") or "")) for t in tasks_list]
    # 合成行不再强制禁用归档：/archive/start 已支持 local: uid，走同一套
    # 上传/查重/删除本地逻辑，保留 _enrich_archive 算出来的按钮状态即可。
    for f in _downloads_orphan_rows(known):
        rows.append(_enrich_archive(f, openlist_ready, _ai))
    _meta = cloud_card_meta([str(r.get("_unique_id") or "") for r in rows])
    for row in rows:
        _attach_local_thumb(row)
        _m = _meta.get(str(row.get("_unique_id") or "")) or {}
        _dur = int(_m.get("duration") or 0)
        row["_dur_label"] = (f"{_dur // 3600}:{_dur % 3600 // 60:02d}:{_dur % 60:02d}"
                             if _dur >= 3600 else
                             f"{_dur // 60:02d}:{_dur % 60:02d}") if _dur else ""
        _w, _h = int(_m.get("width") or 0), int(_m.get("height") or 0)
        _short = min(_w, _h) if (_w and _h) else 0
        row["_res_label"] = (f"{_short}P" if _short in (240, 360, 480, 540, 720, 1080, 1440, 2160)
                             else (f"{_w}×{_h}" if _w and _h else ""))
        _fn = str(row.get("filename") or "")
        row["_ext_label"] = _fn.rsplit(".", 1)[-1].upper() if "." in _fn else ""
        row["_is_video"] = _is_video(_fn)
    # 多盘迁移状态（spec §7.5.6）：搬迁中的行标「搬迁中」+ 进度；迁移崩溃后两边都没了的行标「文件丢失」
    try:
        from services import multidisk as _md
        _mig = _md.migrating_uids()
        _mst = _md.migration_status() if _mig else {}
        _lost = _md.lost_files()
        for row in rows:
            _uid = str(row.get("_unique_id") or "")
            if _uid and _uid in _mig:
                row["_migrating"] = True
                row["_migrate_pct"] = int(_mst.get("percent") or 0) if _mst.get("currentUid") == _uid else 0
            if _uid and _uid in _lost:
                row["_migrate_lost"] = True
    except Exception as _mde:  # noqa: BLE001
        log.debug("本地行迁移状态标注跳过: %s", _mde)
    return rows


@router.get("/library/local", response_class=HTMLResponse)
async def library_local(request: Request, category: str = ""):
    tasks_list, openlist_ready, sources, ctx = await asyncio.gather(
        tasks_all(),
        _openlist_ready(),
        chat_sources(),
        _ctx(request, "library-local", "library", "local"),
    )
    # 本地在存：所有文件记录经过严格在盘门禁过滤，已归档且本地已删除的文件自动隐藏
    _ai = _archive_index_snapshot()
    all_files = _local_rows(tasks_list, openlist_ready)
    in_stock_files = [f for f in all_files if _is_local_in_stock(f)]
    unarchived_count = sum(1 for f in in_stock_files if not (f.get("archive") and f.get("archive", {}).get("state") == "done"))
    archived_count = sum(1 for f in in_stock_files if f.get("archive") and f.get("archive", {}).get("state") == "done")
    files = _filter_local_files(in_stock_files, archive_status=category) if category else in_stock_files
    total_size = _sum_human(files)

    # 让「已归档」的文件尽快切到网盘缩略图：对涉及的归档目录发**后台**快照刷新。
    # 只发不等（快照 90s TTL + 单轮 12 个目录上限，避免一次几十个并发打到
    # OpenList），所以本页渲染不会因此变慢 —— 这一轮渲染不到网的，下次访问就有。
    try:
        _dirs = set()
        for _f in files:
            _rp = str((_f.get("archive") or {}).get("remotePath") or "")
            if _rp and "/" in _rp:
                _dirs.add(_rp.rsplit("/", 1)[0])
        for _d in list(_dirs)[:8]:
            _archive_mod._cloud_verify_spawn(_d)
    except Exception as _e:  # noqa: BLE001
        log.debug("本地在存：网盘缩略图快照刷新跳过: %s", _e)
    ctx.update({
        "files": files,
        "total_size": total_size,
        "filtered": bool(category),
        "selected_category": category,
        "unarchived_count": unarchived_count,
        "archived_count": archived_count,
        # 来源聊天筛选选项 = 真实账号聊天列表（与 /tasks、/submit 同源）
        "chat_sources": sources,
    })
    return templates.TemplateResponse("library_local.html", ctx)


def _attach_cloud_frame_thumb(rows: List[Dict[str, Any]]) -> None:
    """给云端行挂抽帧补图地址；三路缩略图全缺的视频行入队后台抽帧。

    已有缩略图（TG /preview、网盘 thumb、minithumbnail）的行只挂地址作
    加载失败兜底，不入队、不动现有图。入队只发生在实际渲染的行上
    （首屏/加载更多各 60 张），不整库预抽。
    """
    _meta = cloud_card_meta([str(r.get("uniqueId") or "") for r in rows])
    for row in rows:
        rp = str(row.get("cloud_path") or "")
        if not rp or rp == "—" or row.get("status") == "missing":
            continue
        _m = _meta.get(str(row.get("uniqueId") or "")) or {}
        _dur = int(_m.get("duration") or 0)
        row["_dur_label"] = (f"{_dur // 3600}:{_dur % 3600 // 60:02d}:{_dur % 60:02d}"
                             if _dur >= 3600 else
                             f"{_dur // 60:02d}:{_dur % 60:02d}") if _dur else ""
        _h = int(_m.get("height") or 0)
        _w = int(_m.get("width") or 0)
        _short = min(_w, _h) if (_w and _h) else 0
        row["_res_label"] = (f"{_short}P" if _short in (240, 360, 480, 540, 720, 1080, 1440, 2160)
                             else (f"{_w}×{_h}" if _w and _h else ""))
        _fn = str(row.get("filename") or rp)
        row["_ext_label"] = (_fn.rsplit(".", 1)[-1].upper()
                             if "." in _fn else "")
        row["_dir_label"] = str(row.get("cloud_dir") or "").strip("/") + "/" \
            if str(row.get("cloud_dir") or "").strip("/") else ""
        row["_frame_thumb_url"] = "/library/cloud/frame-thumb?path=" + _url_quote(rp, safe="")
        # 已补帧缓存是用户明确补/强制重抽的结果，刷新后必须优先显示它；
        # 否则卡片又落回网盘/TG 缩略图分支（签名过期/白帧时像补图消失）。
        row["_frame_cached"] = has_cached_cloud_frame(rp)
        row["_has_thumb"] = bool(row["_frame_cached"] or row.get("ol_thumb")
                                 or row.get("thumb_uid") or row.get("thumb"))
        row["_frame_selectable"] = _is_video(str(row.get("filename") or rp))
        if not row["_has_thumb"]:
            try:
                schedule_cloud_frame(rp, str(row.get("filename") or ""),
                                     str(row.get("localPath") or ""))
            except Exception:
                pass



def _cloud_frame_source(path: str):
    """抽帧路径校验：台账 remote_path，或归档扫描根目录内的台账外文件。

    返回 (filename, local_path)；不允许返回 None。防任意云端路径抽帧。
    """
    want = posixpath.normpath("/" + str(path or "").strip().lstrip("/"))
    if want == "/" or ".." in want.split("/"):
        return None
    for j in list(_ARCHIVE_JOBS.values()):
        if j.get("state") == "done" and str(j.get("remote_path") or "") == want:
            return str(j.get("filename") or ""), str(j.get("local_path") or "")
    ledger_rows = [{"remote_dir": str(j.get("remote_dir") or "")}
                   for j in _ARCHIVE_JOBS.values() if j.get("state") == "done"]
    for root in _archive_mod._cloud_scan_roots(ledger_rows):
        root = root.rstrip("/")
        if want == root or want.startswith(root + "/"):
            return posixpath.basename(want), ""
    return None

@router.get("/library/cloud/frame-thumb")
async def library_cloud_frame_thumb(path: str = ""):
    """云端无图视频的抽帧补图：直链 Range 分段抽帧 + frame_thumbs 缓存。

    path 只接受归档台账里真实存在的 remote_path（防任意云端路径抽帧）；
    抽不到/冷却中返回 404，前端降级扩展名占位。
    """
    want = posixpath.normpath("/" + str(path or "").strip().lstrip("/"))
    src = _cloud_frame_source(want)
    if src is None:
        return Response(status_code=404)
    data = await cloud_frame_thumb(want, src[0], src[1])
    if not data:
        return Response(status_code=404)
    return Response(content=data, media_type="image/jpeg",
                    headers={"Cache-Control": "private, max-age=86400"})



@router.post("/library/cloud/frame-thumb/batch")
async def library_cloud_frame_batch(request: Request):
    """批量抽帧补图：paths 只接受台账或归档目录内路径（防任意路径），
    非视频/失效/台账外路径计入 rejected 不入队。force=已有缓存也重抽。"""
    try:
        body = await request.json()
    except Exception:
        body = {}
    paths = body.get("paths") if isinstance(body, dict) else None
    if not isinstance(paths, list) or not paths:
        return JSONResponse({"ok": False, "message": "未选择视频"}, status_code=400)
    force = bool(body.get("force"))
    items, rejected = [], 0
    for raw in paths[:300]:
        rp = posixpath.normpath("/" + str(raw or "").strip().lstrip("/"))
        src = _cloud_frame_source(rp)
        if src is None or not _is_video(src[0] or rp):
            rejected += 1
            continue
        items.append({"path": rp, "filename": src[0], "local_path": src[1]})
    if not items:
        return JSONResponse({"ok": False, "message": "所选文件均不可抽帧",
                             "rejected": rejected}, status_code=400)
    status = start_cloud_frame_batch(items, force=force)
    return JSONResponse({"ok": True, "rejected": rejected, **status})


@router.get("/library/cloud/frame-thumb/batch/{batch_id}")
async def library_cloud_frame_batch_status(batch_id: str):
    status = cloud_frame_batch_status(batch_id)
    if status is None:
        return JSONResponse({"ok": False, "message": "批次不存在或已过期"},
                            status_code=404)
    return JSONResponse({"ok": True, **status})

def _cloud_is_nas() -> bool:
    try:
        return deployment_mode() == "nas"
    except Exception:  # noqa: BLE001
        return False


def _cloud_thumb_source(row: Dict[str, Any]) -> str:
    """详情页缩略图来源标注（与卡片渲染优先序一致）。"""
    if row.get("_frame_cached"):
        return "抽帧封面"
    if _cloud_is_nas():
        # NAS：网盘自己的缩略图优先，TG 只兜底（⑤，防 TG 离线满屏占位 + 冷加载慢）
        if row.get("ol_thumb"):
            return "网盘缩略图"
        if row.get("thumb_uid") and row.get("telegramId"):
            return "TG 缩略图"
        if row.get("thumb"):
            return "TG 小缩略图"
    else:
        if row.get("thumb_uid") and row.get("telegramId"):
            return "TG 缩略图"
        if row.get("ol_thumb"):
            return "网盘缩略图"
        if row.get("thumb"):
            return "TG 小缩略图"
    if row.get("_frame_thumb_url"):
        return "抽帧补图"
    return "无"


def _cloud_preview_url(row: Dict[str, Any]) -> str:
    """详情大图地址，优先序与卡片模板一致（已选封面/补帧缓存第一）。

    NAS 时第二顺序换成网盘缩略图（ol_thumb）优先于 TG /preview（⑤⑤同源）。
    """
    if row.get("_frame_cached") and row.get("_frame_thumb_url"):
        return str(row["_frame_thumb_url"])
    if _cloud_is_nas() and row.get("ol_thumb"):
        return str(row["ol_thumb"])
    if row.get("thumb_uid") and row.get("telegramId"):
        url = (f"/preview/{row['telegramId']}/{row['thumb_uid']}"
               f"?chat={row.get('chatId') or ''}&msg={row.get('messageId') or ''}")
        if row.get("thumb_heal"):
            url += "&heal=1"
        return url
    if row.get("ol_thumb"):
        return str(row["ol_thumb"])
    if row.get("thumb"):
        return "data:image/jpeg;base64," + str(row["thumb"])
    return str(row.get("_frame_thumb_url") or "")


@router.get("/library/cloud/detail")
async def library_cloud_detail(path: str = ""):
    """云端视频详情弹窗数据：路径只接受台账或归档目录内文件。"""
    want = posixpath.normpath("/" + str(path or "").strip().lstrip("/"))
    src = _cloud_frame_source(want)
    if src is None:
        return JSONResponse({"ok": False, "message": "文件不在云端归档范围内"},
                            status_code=404)
    rows = await _cloud_archive_rows()
    row = next((r for r in rows
                if str(r.get("cloud_path") or "").lower() == want.lower()),
               None)
    if row is None:
        # 台账外文件扫描还没合并进来时，用路径合成最小行，详情照常打开
        row = {"id": "", "filename": src[0] or posixpath.basename(want),
               "size": "", "size_bytes": 0, "cloud_path": want,
               "cloud_dir": posixpath.dirname(want) or "/",
               "remote_dir": posixpath.dirname(want),
               "drive": _cloud_drive_of(want), "status": "archived",
               "archived_time": "OpenList 上传", "openlist_url": "",
               "source": "openlist", "in_ledger": False, "uniqueId": ""}
    else:
        row = dict(row)
    _attach_cloud_frame_thumb([row])
    in_ledger = row.get("in_ledger")
    if in_ledger is None:
        in_ledger = not str(row.get("id") or "").startswith("cloud:")
    duration = cloud_detail_duration(str(row.get("uniqueId") or ""))
    return JSONResponse({"ok": True, "detail": {
        "filename": row.get("filename") or posixpath.basename(want),
        "size": row.get("size") or "",
        "size_bytes": int(row.get("size_bytes") or row.get("sizeBytes") or 0),
        "duration": duration,
        "cloud_path": want,
        "cloud_dir": row.get("cloud_dir") or posixpath.dirname(want) or "/",
        "remote_dir": row.get("remote_dir") or posixpath.dirname(want),
        "drive": row.get("drive") or "",
        "status": row.get("status") or "archived",
        "archived_time": row.get("archived_time") or "",
        "in_ledger": bool(in_ledger),
        "source_label": "台账内" if in_ledger else "台账外（OpenList 上传）",
        "thumb_source": _cloud_thumb_source(row),
        "preview_url": _cloud_preview_url(row),
        "frame_url": row.get("_frame_thumb_url") or "",
        "frame_cached": bool(row.get("_frame_cached")),
        "is_video": bool(row.get("_frame_selectable")),
        "openlist_url": row.get("openlist_url") or "",
        "job_id": str(row.get("id") or ""),
    }})


def _cover_status_payload(rp: str, st: Dict[str, Any]) -> Dict[str, Any]:
    token = st.get("token") or ""
    rev = int(st.get("rev") or 0)
    items = [{**it, "url": "/library/cloud/cover/candidate?token="
              + _url_quote(token, safe="") + "&index=" + str(it["index"])
              + ("&v=" + str(rev) if rev else "")}
             for it in st.get("items") or []]
    return {"ok": True, "state": st.get("state") or "none", "token": token,
            "duration": st.get("duration") or 0,
            "batch": st.get("batch") or 0, "items": items,
            "expires_at": st.get("expires_at") or 0,
            "rev": rev, "error": st.get("error") or ""}


@router.post("/library/cloud/cover/candidates")
async def library_cloud_cover_candidates(request: Request):
    """启动后台抽 6 帧封面候选，立即返回；可关弹窗/离开页面。

    force=true 为重新抽一批（batch 错开画面）；进行中不重复抽，
    已有候选且非 force 直接返回已有网格。
    """
    try:
        body = await request.json()
    except Exception:
        body = {}
    if not isinstance(body, dict):
        body = {}
    rp = posixpath.normpath("/" + str(body.get("path") or "").strip().lstrip("/"))
    src = _cloud_frame_source(rp)
    if src is None or not _is_video(src[0] or rp):
        return JSONResponse({"ok": False, "message": "该文件不可抽帧选封面"},
                            status_code=400)
    try:
        batch = max(0, min(int(body.get("batch") or 0), 99))
    except (TypeError, ValueError):
        batch = 0
    st = start_cloud_cover_job(rp, src[0], src[1], batch=batch,
                               force=bool(body.get("force")))
    return JSONResponse(_cover_status_payload(rp, st))


@router.get("/library/cloud/cover/status")
async def library_cloud_cover_status(path: str = ""):
    """查候选任务状态（打开详情/轮询用）：none/running/done/failed。"""
    rp = posixpath.normpath("/" + str(path or "").strip().lstrip("/"))
    if _cloud_frame_source(rp) is None:
        return JSONResponse({"ok": False, "message": "文件不在云端归档范围内"},
                            status_code=404)
    return JSONResponse(_cover_status_payload(rp, cover_job_status(rp)),
                        headers={"Cache-Control": "no-store"})


@router.get("/library/cloud/cover/candidate")
async def library_cloud_cover_candidate(token: str = "", index: int = 0):
    data = cover_candidate_frame(token, index)
    if not data:
        return Response(status_code=404)
    return Response(content=data, media_type="image/jpeg",
                    headers={"Cache-Control": "private, max-age=1800"})


@router.post("/library/cloud/cover/select")
async def library_cloud_cover_select(request: Request):
    """点选候选设为封面：写入 frame_thumbs 缓存，卡片刷新优先显示。"""
    try:
        body = await request.json()
    except Exception:
        body = {}
    if not isinstance(body, dict):
        body = {}
    rp = posixpath.normpath("/" + str(body.get("path") or "").strip().lstrip("/"))
    if _cloud_frame_source(rp) is None:
        return JSONResponse({"ok": False, "message": "文件不在云端归档范围内"},
                            status_code=404)
    try:
        index = int(body.get("index"))
    except (TypeError, ValueError):
        return JSONResponse({"ok": False, "message": "未选择候选帧"},
                            status_code=400)
    if not select_cloud_cover(rp, str(body.get("token") or ""), index):
        return JSONResponse({"ok": False,
                             "message": "候选不存在，请重新抽一批"},
                            status_code=410)
    return JSONResponse({"ok": True, "message": "已设为封面",
                         "frame_url": "/library/cloud/frame-thumb?path="
                         + _url_quote(rp, safe="")})


async def _timed_ms(name: str, coro, sink: Dict[str, int]):
    """pm-006 诊断打点：只记录这一步耗时（毫秒）到 sink，不改任何行为/返回值。"""
    _t0 = time.monotonic()
    try:
        return await coro
    finally:
        sink[name] = int(round((time.monotonic() - _t0) * 1000))


@router.get("/library/cloud", response_class=HTMLResponse)
async def library_cloud(request: Request):
    # 云端归档 = bridge 实际上传到 OpenList 的文件（归档日志为源，尽力经
    # OpenList fs/list 校验云端仍在）。Java 后端 transferStatus 与本页无关。
    # 后端存活一并探掉：本页缩略图全部经 /preview 从 Java 后端取字节，
    # 后端离线时整页只剩空白破图，与「图片本身坏了」无法区分。放在同一批
    # gather 里并发，不额外串一个 RTT。
    # pm-006：各分支单独计时（只观测，不改行为）；gather 并发，所以各分支耗时
    # 互不叠加——谁慢谁撑大了总耗时一目了然。
    _t_page0 = time.monotonic()
    _perf: Dict[str, int] = {}
    cloud_files, mounts_res, backend_probe, ctx = await asyncio.gather(
        _timed_ms("cloud_archive_rows", _cloud_archive_rows(), _perf),
        _timed_ms("openlist_mounts", openlist_mounts(), _perf),
        _timed_ms("backend_ping", BACKEND.ping(), _perf),
        _timed_ms("ctx", _ctx(request, "library-cloud", "library", "cloud"), _perf),
    )
    backend_ok, backend_msg = backend_probe
    mounts = list(mounts_res.get("mounts") or [])
    if not mounts_res.get("ok"):
        log.warning("网盘分类：读取 OpenList 挂载失败，退化为按归档记录聚合: %s",
                    mounts_res.get("message"))

    # 按网盘分组（口径见 _cloud_groups_full）：每组先只渲染前 CLOUD_PAGE_SIZE 张，
    # 其余由「加载更多」经 /partials/cloud-cards 追加进来。
    drive_groups = _cloud_groups_for_page(_cloud_groups_full(cloud_files, mounts))
    for _g in drive_groups:
        _attach_cloud_frame_thumb(_g["files"])

    ctx.update({
        "cloud_files": cloud_files,
        "drive_groups": drive_groups,
        "openlist_public_base": str(_ARCHIVE_CONFIG.get("publicBaseUrl") or ""),
        "openlist_mounts": mounts,
        "openlist_mounts_ok": bool(mounts_res.get("ok")),
        "backend_ok": bool(backend_ok),
        "backend_msg": str(backend_msg or ""),
    })
    _t_render = time.monotonic()
    _resp = templates.TemplateResponse("library_cloud.html", ctx)
    _perf["render"] = int(round((time.monotonic() - _t_render) * 1000))
    _perf["total"] = int(round((time.monotonic() - _t_page0) * 1000))
    _ctx_perf = ctx.pop("_ctx_perf", None) or {}
    log.info("云端归档页计时(ms) %s | ctx内 %s",
             " ".join("%s=%d" % (k, _perf[k]) for k in sorted(_perf)),
             " ".join("%s=%d" % (k, _ctx_perf[k]) for k in sorted(_ctx_perf)) or "-")
    return _resp


@router.get("/partials/library-cloud-cards", response_class=HTMLResponse)
async def partial_library_cloud_cards(request: Request, q: str = "", drive: str = "", remoteDir: str = "",
                                      status: str = "", fmt: str = "all"):
    """pm-006：云端归档卡片区局部刷新（「校验中」胶囊消失后前端自动停轮询）。

    只渲染网盘分组的卡片网格，供 library_cloud.html 里的自动刷新替换 #cloudCardsArea。
    全程不阻塞：_cloud_archive_rows 用已有快照（不等待原始文件/树索引），
    openlist_mounts 命中缓存或共享 single-flight，不触发抓树。
    """
    cloud_files, mounts_res = await asyncio.gather(_cloud_archive_rows(), openlist_mounts())
    mounts = list(mounts_res.get("mounts") or [])
    # ⑧：带 q（或任一筛选）时服务端先过滤再分组渲染，只回命中卡片；
    # 计数用过滤后总数（片段的 cloud_files 即过滤集），不靠前端 DOM 数。
    _term = str(q or "").strip()
    _filtered = cloud_files
    if _term or drive or remoteDir or status or (fmt and fmt != "all"):
        _filtered = _cloud_search_filter(cloud_files, q=q, drive=drive, remote_dir=remoteDir,
                                         status=status, fmt=fmt)
    drive_groups = _cloud_groups_for_page(_cloud_groups_full(_filtered, mounts))
    for _g in drive_groups:
        _attach_cloud_frame_thumb(_g["files"])
    return templates.TemplateResponse("partials/_cloud_groups.html", {
        "request": request,
        "drive_groups": drive_groups,
        # 分组片段头部的「共 N 个归档文件」兜底文案靠 cloud_files|length：
        # 不传会渲染成「共 0 个」（pm-006 自动刷新换片段时肉眼可见的假数字）
        "cloud_files": _filtered,
        "search_q": _term,
        "search_total": len(_filtered) if _term else None,
        "search_drive": str(drive or ""), "search_remote_dir": str(remoteDir or ""),
        "search_status": str(status or ""), "search_fmt": str(fmt or "all"),
    })


@router.get("/partials/cloud-cards", response_class=HTMLResponse)
async def partial_cloud_cards(request: Request, drive: str = "", key: int = 0,
                              offset: int = CLOUD_PAGE_SIZE, limit: int = CLOUD_PAGE_SIZE,
                              q: str = "", remoteDir: str = "", status: str = "", fmt: str = "all"):
    """云端归档「加载更多」分片。

    返回两段：
      1. N 张卡片 —— htmx 以 beforeend 追加到 #cloudGrid-<key>（已渲染卡片不重建）；
      2. #cloudMore-<key> 块的带外替换（hx-swap-oob），更新按钮文案或显示「已显示全部」。
    """
    cloud_files, mounts_res = await asyncio.gather(_cloud_archive_rows(), openlist_mounts())
    mounts = list(mounts_res.get("mounts") or [])
    # ⑧：续载翻的是「过滤后列表」的页，offset/总数都基于过滤集
    _term = str(q or "").strip()
    if _term or remoteDir or status or (fmt and fmt != "all"):
        cloud_files = _cloud_search_filter(cloud_files, q=q, drive="", remote_dir=remoteDir,
                                           status=status, fmt=fmt)
    groups = _cloud_groups_full(cloud_files, mounts)
    group = next((g for g in groups if g["drive"] == drive), None)
    if group is None and 0 <= key < len(groups):
        group = groups[key]
    if group is None:
        return templates.TemplateResponse("partials/_cloud_more.html", {
            "request": request, "key": key, "drive": drive,
            "offset": 0, "total": 0, "oob": True,
        })
    try:
        limit = max(1, min(int(limit or CLOUD_PAGE_SIZE), 300))
    except (TypeError, ValueError):
        limit = CLOUD_PAGE_SIZE
    try:
        offset = max(0, int(offset or 0))
    except (TypeError, ValueError):
        offset = 0
    rows = group["files"]
    page = rows[offset:offset + limit]
    _attach_cloud_frame_thumb(page)
    return templates.TemplateResponse("partials/_cloud_cards_batch.html", {
        "request": request,
        "files": page,
        "key": group["key"],
        "drive": group["drive"],
        "offset": offset + len(page),
        "total": len(rows),
        "oob": True,
        "search_q": _term,
        "search_remote_dir": str(remoteDir or ""), "search_status": str(status or ""),
        "search_fmt": str(fmt or "all"),
    })


@router.get("/partials/local-files", response_class=HTMLResponse)
async def partial_local_files(request: Request, source: str = "", type: str = "", size: str = "", category: str = ""):
    """本地在存结果区局部刷新（htmx），与 /partials/tasks 同款模式。"""
    tasks_list = await tasks_all()
    openlist_ready = await _openlist_ready()
    _ai = _archive_index_snapshot()
    all_files = _local_rows(tasks_list, openlist_ready)
    files = [f for f in all_files if _is_local_in_stock(f)]
    filtered = _filter_local_files(files, source=source, ftype=type, fsize=size, archive_status=category)
    return templates.TemplateResponse("partials/_local_files.html", {
        "request": request,
        "files": filtered,
        "total_size": _sum_human(filtered),
        "filtered": bool(source or type or size or category),
        "selected_category": category,
    })


@router.get("/library/local/thumb")
async def library_local_thumb(uid: str = ""):
    """本地落地文件缩略图：图片直出原文件，视频用 ffmpeg 抽帧并缓存。

    uid 只接受两条可信来源（下载目录扫描结果、后端任务记录的 local_path），
    请求体/查询串里塞任意路径都还原不到文件，避免变成任意文件读取接口。
    """
    want = str(uid or "").strip()
    src = _downloads_orphan_path(want)
    if not src and want:
        for t in await tasks_all():
            if str(t.get("_unique_id") or "") == want:
                lp = _resolve_host_local_path(str(t.get("local_path") or ""))
                src = lp if lp and os.path.isfile(lp) else ""
                break
    if not src:
        return JSONResponse({"ok": False, "message": "找不到该文件的本地副本"}, status_code=404)
    served = await _local_thumb_file(src)
    if not served or not os.path.isfile(served):
        return JSONResponse({"ok": False, "message": "该文件暂无可用缩略图"}, status_code=404)
    media_type = mimetypes.guess_type(served)[0] or "image/jpeg"
    return FileResponse(served, media_type=media_type,
                        headers={"Cache-Control": "private, max-age=86400"})


@router.post("/library/local/delete")
@router.post("/api/local/delete")
async def library_local_delete(request: Request):
    """本地文件单项及批量删除端点。
    请求体：{"uniqueIds": ["uid1", ...]} 或 {"uniqueId": "uid1"}
    校验权限与严格路径（只删除合法本地下载文件，防任意路径逃逸），同步通知后端清理。
    """
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        return JSONResponse({"ok": False, "message": "请求体不是合法 JSON"}, status_code=400)
    if not isinstance(body, dict):
        return JSONResponse({"ok": False, "message": "请求体格式错误"}, status_code=400)

    uids_raw = body.get("uniqueIds")
    if not isinstance(uids_raw, list):
        single = body.get("uniqueId")
        uids_raw = [single] if single else []
    uids = [str(u).strip() for u in uids_raw if u and str(u).strip()]
    if not uids:
        return JSONResponse({"ok": False, "message": "未指定要删除的文件 (uniqueId)"}, status_code=400)
    if len(uids) > 100:
        return JSONResponse({"ok": False, "message": "单次最多删除 100 个文件"}, status_code=400)

    # 破坏性操作门禁：单个删除直接放行（不折腾），批量 ≥10 个要求二次确认。
    # 确认令牌绑定「这批 uid」的指纹 —— 确认后又改了勾选就过不了。
    from core.confirm import gate as _confirm_gate
    _v, _payload, _code = _confirm_gate(body, "local_delete", scope="local", targets=uids)
    if _v != "pass":
        return JSONResponse(_payload, status_code=_code)

    tasks_list = await tasks_all()
    by_uid = {str(t.get("_unique_id") or ""): t for t in tasks_list if t.get("_unique_id")}

    deleted = []
    errors = []
    try:
        from services import multidisk as _md
    except Exception:  # noqa: BLE001
        _md = None
    for uid in uids:
        # §7.5.6：搬迁中的文件禁止删除（可查看、可播放）
        if _md is not None and _md.is_migrating(uid):
            errors.append({"uniqueId": uid, "message": "该文件正在搬迁中，暂不可删除"})
            continue
        t = by_uid.get(uid)
        if not t:
            # 下载目录里的存量文件（uid 形如 local:<sha1>）：路径只从扫描结果还原
            op = _downloads_orphan_path(uid)
            if op:
                ok, err = await _safe_delete_local_path(op)
                if not ok:
                    errors.append({"uniqueId": uid, "message": f"删除磁盘文件失败: {err}"})
                    continue
                _downloads_scan_invalidate()
                deleted.append(uid)
                continue
            if uid in _DELETED_LOCAL_UIDS:
                deleted.append(uid)
                continue
            errors.append({"uniqueId": uid, "message": "找不到该文件的本地记录"})
            continue

        lp = _resolve_host_local_path(t.get("local_path"))
        if lp and os.path.exists(lp):
            ok, err = await _safe_delete_local_path(lp)
            if not ok:
                errors.append({"uniqueId": uid, "message": f"删除磁盘文件失败: {err}"})
                continue

        # 若该文件恰有进行中的归档任务，安全联动取消归档，防止脏上传
        active = _archive_active_of(uid)
        if active:
            act_task = _ARCHIVE_TASKS.get(active.get("id"))
            if act_task and not act_task.done():
                act_task.cancel()
            active["state"] = "cancelled"
            active["error"] = "本地文件已被删除，归档已取消"
            active["updated_at"] = time.time()
            _archive_save()

        _DELETED_LOCAL_UIDS.add(uid)
        # 台账条目一并摘掉：用户主动删了本地文件，就该允许重新下载，
        # 否则「已下载过」会把这条 uid 永久拦住。
        if _downloaded_registry_forget(uid):
            _downloaded_registry_save()
        deleted.append(uid)
        tg = t.get("_telegram_id")
        fid = t.get("_file_id")
        if tg and fid:
            try:
                await BACKEND.remove_file(tg, {"fileId": fid})
            except Exception as e:  # noqa: BLE001
                log.debug("通知后端删除记录失败: %s", e)

    if deleted:
        BACKEND.invalidate_cache()
        _tasks_cache_invalidate()

    if not deleted and errors:
        return {"ok": False, "deleted": 0, "errors": errors, "message": errors[0]["message"]}
    return {
        "ok": True,
        "deleted": len(deleted),
        "deletedUids": deleted,
        "errors": errors,
        "message": f"成功删除 {len(deleted)} 个本地文件" if not errors else f"已删除 {len(deleted)} 个文件，{len(errors)} 个失败"
    }


@router.post("/library/local/rename")
@router.post("/api/local/rename")
async def library_local_rename(request: Request):
    """重命名本地落地文件（downloads/ 里的插件推送 / m3u8 成品）。

    这些文件不在 Java 后端的 FileRecord 里，改名字没有第二条路：后端不认、
    插件也不会回写，只能由这里直接改磁盘。约束与云端改名一致：只改最后
    一段、禁路径分隔符与控制字符、不带后缀时沿用原后缀。

    TG 下载的任务文件不在此列 —— 它们的路径由后端 FileRecord 推导，单方面
    改磁盘会让后端与台账错位（表现为「提示本地已删除但磁盘还在」）。
    """
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        return JSONResponse({"ok": False, "message": "请求体不是合法 JSON"}, status_code=400)
    if not isinstance(body, dict):
        return JSONResponse({"ok": False, "message": "请求体格式错误"}, status_code=400)

    uid = str(body.get("uniqueId") or body.get("uid") or "").strip()
    new_name = str(body.get("newName") or "").strip()
    if not uid:
        return JSONResponse({"ok": False, "message": "缺少文件 ID"}, status_code=400)
    if not new_name:
        return JSONResponse({"ok": False, "message": "请输入新文件名"}, status_code=400)
    if "/" in new_name or "\\" in new_name or any(ord(ch) < 32 for ch in new_name):
        return JSONResponse({"ok": False, "message": "新文件名不能包含路径分隔符或控制字符"}, status_code=400)
    if new_name in (".", "..") or new_name.startswith("."):
        return JSONResponse({"ok": False, "message": "新文件名不合法"}, status_code=400)

    try:
        from services import multidisk as _rmd
        if _rmd.is_migrating(uid):
            return JSONResponse({"ok": False, "message": "该文件正在搬迁中，暂不可重命名"}, status_code=409)
    except Exception:  # noqa: BLE001
        pass
    src = _downloads_orphan_path(uid)
    if not src or not os.path.isfile(src):
        return JSONResponse({"ok": False, "message": "只能重命名下载目录里的落地文件"}, status_code=404)

    parent = os.path.dirname(src)
    old_name = os.path.basename(src)
    if new_name == old_name:
        return {"ok": True, "changed": False, "newName": old_name, "message": "名字未变化"}
    if not os.path.splitext(new_name)[1] and os.path.splitext(old_name)[1]:
        new_name += os.path.splitext(old_name)[1]
    if new_name == old_name:
        return {"ok": True, "changed": False, "newName": old_name, "message": "名字未变化"}

    dst = os.path.join(parent, new_name)
    if os.path.exists(dst):
        return JSONResponse(
            {"ok": False, "message": f"下载目录已存在同名文件「{new_name}」，请换一个名字"},
            status_code=409,
        )
    try:
        os.rename(src, dst)
    except OSError as e:  # noqa: BLE001
        log.error("本地落地文件改名失败 (%s -> %s): %s", src, new_name, e)
        return JSONResponse({"ok": False, "message": f"改名失败: {e}"}, status_code=500)

    _downloads_scan_invalidate()
    _downloads_after_rename(src, dst, new_name)
    log.info("本地落地文件改名: %s -> %s", old_name, new_name)
    return {
        "ok": True,
        "changed": True,
        "newName": new_name,
        "newPath": dst,
        "message": f"已改名「{old_name}」→「{new_name}」",
    }



@router.post("/library/cloud/delete")
@router.post("/archive/cloud/delete")
async def library_cloud_delete(request: Request):
    """云端文件删除接口：调用 OpenList POST /api/fs/remove 并在本地归档日志清理记录。
    支持 {"remotePath": "..."}, {"remotePaths": [...]}, {"jobId": "..."}, {"jobIds": [...]}
    """
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        return JSONResponse({"ok": False, "message": "请求体不是合法 JSON"}, status_code=400)
    if not isinstance(body, dict):
        return JSONResponse({"ok": False, "message": "请求体格式错误"}, status_code=400)

    paths_to_delete: List[str] = []
    jids_to_delete: List[str] = []

    raw_paths = body.get("remotePaths")
    if not isinstance(raw_paths, list):
        p = body.get("remotePath") or body.get("cloudPath")
        raw_paths = [p] if p else []
    for p in raw_paths:
        norm = _norm_remote_path(str(p or ""))
        if norm and norm != "/":
            paths_to_delete.append(norm)

    raw_jids = body.get("jobIds")
    if not isinstance(raw_jids, list):
        jid = body.get("jobId") or body.get("id")
        raw_jids = [jid] if jid else []
    for jid in raw_jids:
        jid_str = str(jid or "").strip()
        if jid_str and jid_str in _ARCHIVE_JOBS:
            jids_to_delete.append(jid_str)
            job_path = _ARCHIVE_JOBS[jid_str].get("remote_path")
            norm = _norm_remote_path(str(job_path or ""))
            if norm and norm not in paths_to_delete:
                paths_to_delete.append(norm)

    if not paths_to_delete and not jids_to_delete:
        return JSONResponse({"ok": False, "message": "未指定要删除的云端文件或任务"}, status_code=400)

    # 破坏性操作门禁（与本地删除同一套）：批量 ≥10 个走二次确认。
    from core.confirm import gate as _confirm_gate
    _v, _payload, _code = _confirm_gate(
        body, "cloud_delete", scope="openlist", targets=paths_to_delete)
    if _v != "pass":
        return JSONResponse(_payload, status_code=_code)

    grouped: Dict[str, List[str]] = {}
    for rp in paths_to_delete:
        parent_dir, fname = posixpath.split(rp)
        if not parent_dir:
            parent_dir = "/"
        grouped.setdefault(parent_dir, []).append(fname)

    errors = []
    deleted_paths = []

    token = ""
    try:
        token = await _openlist_token()
    except Exception as e:  # noqa: BLE001
        log.warning("获取 OpenList token 失败，将仅清理本地日志: %s", e)

    for pdir, names in grouped.items():
        if token:
            try:
                async def _rm_once(tok: str):
                    return await _openlist_client.post(
                        "/api/fs/remove",
                        json={"dir": pdir, "names": names},
                        headers={"Authorization": tok}
                    )
                resp = await _rm_once(token)
                code, data, msg = _openlist_env(resp)
                if resp.status_code == 401 or code in (401, 403):
                    token = await _openlist_relogin()
                    resp = await _rm_once(token)
                    code, data, msg = _openlist_env(resp)
                if code != 200 and "not found" not in msg.lower() and "no such file" not in msg.lower():
                    errors.append({"dir": pdir, "names": names, "message": msg or f"OpenList 业务码 {code}"})
                else:
                    for n in names:
                        deleted_paths.append(f"{'' if pdir == '/' else pdir}/{n}")
            except Exception as e:  # noqa: BLE001
                log.error("调用 OpenList fs/remove 异常: %s", e)
                errors.append({"dir": pdir, "names": names, "message": str(e)})
        else:
            for n in names:
                deleted_paths.append(f"{'' if pdir == '/' else pdir}/{n}")

    to_pop = set(jids_to_delete)
    for jid, j in list(_ARCHIVE_JOBS.items()):
        if str(j.get("remote_path") or "") in paths_to_delete:
            to_pop.add(jid)
    for jid in to_pop:
        _ARCHIVE_JOBS.pop(jid, None)
    if to_pop:
        _archive_save()

    return {
        "ok": len(deleted_paths) > 0 or len(to_pop) > 0,
        "deleted": len(deleted_paths) or len(to_pop),
        "cleanedJobs": len(to_pop),
        "errors": errors,
        "message": f"成功删除 {len(deleted_paths) or len(to_pop)} 个云端记录" if not errors else f"已处理删除，存在 {len(errors)} 个报错"
    }


@router.post("/library/cloud/rename")
@router.post("/archive/cloud/rename")
async def library_cloud_rename(request: Request):
    """网页端重命名已归档文件：OpenList 云端 fs/rename + 本地归档记录回写。

    请求体：{"remotePath": "/网盘/目录/旧名.mkv", "newName": "新名字.mkv", "jobId": "可选"}
    约束：
    - 只允许改最后一段（文件名），目录不动 —— 目录改名会破坏整套 remote_dir/模板语义；
    - 新名字禁出现路径分隔符与控制字符；不带扩展名时自动沿用旧名后缀；
    - 改名成功后回写 _ARCHIVE_JOBS 中所有 remote_path 匹配的 job（done 记录），
      保证「管理台云端页 / OpenList 直链 / 取回」三处口径一致。
    """
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        return JSONResponse({"ok": False, "message": "请求体不是合法 JSON"}, status_code=400)
    if not isinstance(body, dict):
        return JSONResponse({"ok": False, "message": "请求体格式错误"}, status_code=400)

    old_path = str(body.get("remotePath") or "").strip().replace("\\", "/")
    new_name = str(body.get("newName") or "").strip()
    if not old_path or old_path == "/":
        return JSONResponse({"ok": False, "message": "缺少云端路径"}, status_code=400)
    if not new_name:
        return JSONResponse({"ok": False, "message": "请输入新文件名"}, status_code=400)
    if "/" in new_name or "\\" in new_name or any(ord(ch) < 32 for ch in new_name):
        return JSONResponse({"ok": False, "message": "新文件名不能包含路径分隔符或控制字符"}, status_code=400)
    if new_name in (".", ".."):
        return JSONResponse({"ok": False, "message": "新文件名不合法"}, status_code=400)

    old_path_norm = posixpath.normpath("/" + old_path.lstrip("/"))
    old_name = posixpath.basename(old_path_norm)
    parent_dir = posixpath.dirname(old_path_norm)
    if not old_name or not parent_dir or parent_dir == "/":
        return JSONResponse({"ok": False, "message": "云端路径不合法（无法解析目录）"}, status_code=400)
    if new_name == old_name:
        return JSONResponse({"ok": True, "changed": False, "newPath": old_path_norm,
                             "message": "名字未变化"})

    # 扩展名保护：用户忘了写后缀时自动沿用旧后缀（否则云端文件会丢类型，播放器/刮削器认不出）
    if not posixpath.splitext(new_name)[1] and posixpath.splitext(old_name)[1]:
        new_name += posixpath.splitext(old_name)[1]

    new_path = posixpath.join(parent_dir, new_name)

    # 目标名冲突预检：OpenList 的 rename 对"已存在同名"的行为不可靠，先 fs/list 查重。
    token = ""
    try:
        token = await _openlist_token()
    except Exception as e:  # noqa: BLE001
        return JSONResponse({"ok": False, "message": f"OpenList 未就绪: {e}"}, status_code=502)

    try:
        # 翻页拉全：目录超过 500 个文件时，只看第一页会漏掉后面同名文件，
        # 于是改名变成静默覆盖（OpenList rename 对同名行为不可靠）。
        code, content, msg = await _openlist_list_all(token, parent_dir)
        if code in (401, 403):
            token = await _openlist_relogin()
            code, content, msg = await _openlist_list_all(token, parent_dir)
        if code == 200:
            existing = {str(c.get("name") or "") for c in content}
            if new_name in existing:
                return JSONResponse({"ok": False,
                                     "message": f"云端目录已存在同名文件「{new_name}」，请换一个名字"},
                                    status_code=409)
        # 列目录失败不阻断：交给 rename 本身报错
    except Exception as e:  # noqa: BLE001
        log.warning("改名预检列目录失败（继续尝试 rename）: %s", e)

    # ---- 执行 OpenList fs/rename ----
    try:
        resp = await _openlist_client.post(
            "/api/fs/rename",
            json={"path": old_path_norm, "name": new_name},
            headers={"Authorization": token})
        code, data, msg = _openlist_env(resp)
        if resp.status_code == 401 or code in (401, 403):
            token = await _openlist_relogin()
            resp = await _openlist_client.post(
                "/api/fs/rename",
                json={"path": old_path_norm, "name": new_name},
                headers={"Authorization": token})
            code, data, msg = _openlist_env(resp)
        if resp.status_code != 200 or code != 200:
            raise RuntimeError(msg or f"OpenList 返回业务码 {code}")
    except Exception as e:  # noqa: BLE001
        log.error("云端改名失败 (%s -> %s): %s", old_path_norm, new_name, e)
        return JSONResponse({"ok": False, "message": f"云端改名失败: {e}"}, status_code=502)

    # ---- 回写本地归档记录（所有 remote_path 匹配的 job）----
    old_lc = old_path_norm.lower()
    changed = 0
    for j in _ARCHIVE_JOBS.values():
        if str(j.get("remote_path") or "").strip().replace("\\", "/").lower() == old_lc:
            j["remote_path"] = new_path
            if str(j.get("filename") or "") == old_name or posixpath.splitext(str(j.get("filename") or ""))[0] == posixpath.splitext(old_name)[0]:
                j["filename"] = new_name
            if str(j.get("raw_filename") or "") == old_name:
                j["raw_filename"] = new_name
            changed += 1
    if changed:
        _archive_save()
        log.info("云端改名成功: %s -> %s（回写 %d 条归档记录）", old_path_norm, new_path, changed)

    return {
        "ok": True,
        "changed": True,
        "newPath": new_path,
        "newName": new_name,
        "updatedJobs": changed,
        "message": f"已改名「{old_name}」→「{new_name}」",
    }


@router.post("/library/cloud/clear-missing")
@router.post("/archive/cloud/clear-missing")
async def library_cloud_clear_missing():
    """清理已失效记录：扫描当前 _cloud_archive_rows() 中 status == 'missing' 的任务，从本地日志中移除。

    这里必须用 check_remote="sync"：清理是不可逆操作，不能拿过期快照当真相
    （常态读取走非阻塞的陈旧返回，见 _cloud_archive_rows 的说明）。
    """
    rows = await _cloud_archive_rows(check_remote="sync")
    missing_paths = {r["cloud_path"].lower() for r in rows if r.get("status") == "missing"}
    missing_ids = {r["id"] for r in rows if r.get("status") == "missing" and r.get("id")}

    to_remove = []
    for jid, j in list(_ARCHIVE_JOBS.items()):
        if jid in missing_ids or str(j.get("remote_path") or "").lower() in missing_paths:
            to_remove.append(jid)

    for jid in to_remove:
        _ARCHIVE_JOBS.pop(jid, None)

    if to_remove:
        _archive_save()

    return {
        "ok": True,
        "cleared": len(to_remove),
        "message": f"已清理 {len(to_remove)} 条云端失效记录"
    }


@router.post("/library/cloud/retrieve")
@router.post("/archive/cloud/retrieve")
async def library_cloud_retrieve(request: Request):
    """云端文件取回：从 OpenList 下载文件写回本地磁盘。
    请求体：{"remotePath": "...", "overwrite": false} 或 {"jobId": "..."}
    """
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        return JSONResponse({"ok": False, "message": "请求体不是合法 JSON"}, status_code=400)
    if not isinstance(body, dict):
        return JSONResponse({"ok": False, "message": "请求体格式错误"}, status_code=400)

    remote_path = _norm_remote_path(str(body.get("remotePath") or body.get("cloudPath") or ""))
    job_id = str(body.get("jobId") or body.get("id") or "").strip()
    overwrite = bool(body.get("overwrite"))

    arch_job = None
    if job_id and job_id in _ARCHIVE_JOBS:
        arch_job = _ARCHIVE_JOBS[job_id]
        if not remote_path:
            remote_path = _norm_remote_path(str(arch_job.get("remote_path") or ""))
    elif remote_path:
        for j in _ARCHIVE_JOBS.values():
            if str(j.get("remote_path") or "").lower() == remote_path.lower():
                arch_job = j
                break

    if not remote_path or remote_path == "/":
        return JSONResponse({"ok": False, "message": "请提供合法的云端文件路径 (remotePath)"}, status_code=400)

    filename = posixpath.basename(remote_path)
    if not filename:
        return JSONResponse({"ok": False, "message": "无法从路径中解析出文件名"}, status_code=400)

    target_path = ""
    if arch_job and arch_job.get("local_path"):
        target_path = _resolve_host_local_path(arch_job["local_path"])
    if not target_path:
        target_path = paths.downloads(filename)

    # 目标落盘路径安全校验：防止覆盖受保护的系统/代码/配置文件或写入软链接
    target_base = os.path.basename(target_path)
    if not target_base or target_base.startswith("."):
        return JSONResponse({"ok": False, "message": f"拒绝取回目标为隐藏/点号文件: {target_base}"}, status_code=400)
    if target_base.endswith((".py", ".json", ".jsonl", ".db", ".sqlite", ".sh", ".env", ".key", ".pem", ".yml", ".yaml", ".md", ".html", ".js", ".css")):
        return JSONResponse({"ok": False, "message": f"受保护的系统/代码/配置文件，拒绝取回写入: {target_base}"}, status_code=400)
    if os.path.islink(target_path):
        return JSONResponse({"ok": False, "message": "取回目标路径为软链接，拒绝写入"}, status_code=400)

    # 防重复机制 1：已有同目标路径或同远端路径的进行中取回任务
    for rj in _RETRIEVE_JOBS.values():
        if rj.get("state") in ("queued", "downloading"):
            if rj.get("remote_path") == remote_path or rj.get("target_path") == target_path:
                return {
                    "ok": True,
                    "alreadyRunning": True,
                    "job": _retrieve_public(rj),
                    "message": f"文件「{filename}」已在取回队列中"
                }

    # 防重复机制 2：本地文件已存在且未指定 overwrite
    if os.path.exists(target_path) and os.path.isfile(target_path) and os.path.getsize(target_path) > 0 and not overwrite:
        return {
            "ok": True,
            "alreadyExists": True,
            "filename": filename,
            "targetPath": target_path,
            "message": f"本地已存在同名文件 ({filename})，无需重复取回"
        }

    job = {
        "id": secrets.token_hex(6),
        "remote_path": remote_path,
        "filename": filename,
        "target_path": target_path,
        "state": "queued",
        "progress": 0,
        "size_bytes": arch_job.get("size_bytes") if arch_job else 0,
        "downloaded_bytes": 0,
        "error": "",
        "created_at": time.time(),
        "updated_at": time.time(),
        "finished_at": 0.0,
    }
    _RETRIEVE_JOBS[job["id"]] = job
    # 超上限裁剪：终态且最旧的先出局，防止取回记录无界累积。
    if len(_RETRIEVE_JOBS) > _RETRIEVE_JOBS_MAX:
        _done = sorted(
            (j for j in _RETRIEVE_JOBS.values()
             if str(j.get("status") or "") not in ("queued", "running")),
            key=lambda j: j.get("created_at") or 0.0)
        for j in _done[: len(_RETRIEVE_JOBS) - _RETRIEVE_JOBS_MAX]:
            _RETRIEVE_JOBS.pop(j.get("id"), None)
    _RETRIEVE_TASKS[job["id"]] = asyncio.create_task(_retrieve_worker(job))

    return {
        "ok": True,
        "job": _retrieve_public(job),
        "message": f"已将「{filename}」加入取回队列"
    }


@router.get("/library/cloud/retrieve/status")
@router.get("/archive/cloud/retrieve/status")
async def library_cloud_retrieve_status():
    """查询最近的取回任务状态。"""
    jobs = sorted(_RETRIEVE_JOBS.values(), key=lambda j: j.get("created_at") or 0.0, reverse=True)
    return {"ok": True, "jobs": [_retrieve_public(j) for j in jobs[:50]]}


@router.post("/library/cloud/retrieve/cancel")
async def library_cloud_retrieve_cancel(request: Request):
    """取消进行中的取回任务。"""
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        body = {}
    jid = str((body or {}).get("jobId") or "").strip()
    job = _RETRIEVE_JOBS.get(jid)
    if not job:
        return JSONResponse({"ok": False, "message": "任务不存在"}, status_code=404)
    if job.get("state") not in ("queued", "downloading"):
        return {"ok": True, "job": _retrieve_public(job)}
    task = _RETRIEVE_TASKS.get(jid)
    if task and not task.done():
        task.cancel()
    job["state"] = "cancelled"
    job["error"] = "用户已取消"
    job["updated_at"] = time.time()
    return {"ok": True, "job": _retrieve_public(job)}


@router.get("/library/cloud/files")
@router.get("/archive/cloud/files")
async def library_cloud_files():
    """返回当前云端归档文件列表（供前端搜索、筛选、动态加载）。"""
    files = await _cloud_archive_rows()
    return {"ok": True, "files": files}


@router.get("/api/cloud/mounts")
async def api_cloud_mounts():
    """获取 OpenList 当前已挂载的全部网盘根路径列表（如 ["/onedrive", "/wopan"]）。"""
    mounts_res = await openlist_mounts()
    mounts = list(mounts_res.get("mounts") or [])
    norm_mounts = [posixpath.normpath("/" + str(m).strip().lstrip("/")) for m in mounts if str(m).strip()]
    if not norm_mounts:
        seen = set()
        for j in _ARCHIVE_JOBS.values():
            rp = str(j.get("remote_path") or "").strip().replace("\\", "/").lstrip("/")
            if rp:
                seg = rp.split("/")[0]
                if seg:
                    seen.add("/" + seg)
        norm_mounts = sorted(seen)
    return {"ok": True, "mounts": norm_mounts}


@router.post("/api/cloud/copy")
@router.post("/library/cloud/copy")
async def api_cloud_copy(request: Request):
    """复制 OpenList 云端文件到其他网盘或目录。

    请求体：{"src_dir": "/onedrive", "dst_dir": "/wopan", "names": ["video.mp4"]}
    或支持单文件格式：{"remotePath": "/onedrive/video.mp4", "dst_dir": "/wopan"}
    """
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        return JSONResponse({"ok": False, "message": "请求体不是合法 JSON"}, status_code=400)
    if not isinstance(body, dict):
        return JSONResponse({"ok": False, "message": "请求体格式错误"}, status_code=400)

    src_dir = str(body.get("src_dir") or "").strip().replace("\\", "/")
    dst_dir = str(body.get("dst_dir") or "").strip().replace("\\", "/")
    names = body.get("names")
    if not names:
        single_name = str(body.get("name") or "").strip()
        if single_name:
            names = [single_name]
    remote_path = str(body.get("remotePath") or body.get("cloudPath") or "").strip().replace("\\", "/")

    if remote_path and not src_dir:
        norm_rp = posixpath.normpath("/" + remote_path.lstrip("/"))
        src_dir = posixpath.dirname(norm_rp)
        if not names:
            names = [posixpath.basename(norm_rp)]

    if not src_dir or src_dir == "/":
        src_dir = "/"
    else:
        src_dir = posixpath.normpath("/" + src_dir.lstrip("/"))

    if not dst_dir:
        return JSONResponse({"ok": False, "message": "缺少目标目录 dst_dir"}, status_code=400)
    dst_dir = posixpath.normpath("/" + dst_dir.lstrip("/"))

    if not names or not isinstance(names, list):
        return JSONResponse({"ok": False, "message": "缺少要复制的文件名 names 列表"}, status_code=400)

    clean_names = [posixpath.basename(str(n).strip()) for n in names if str(n).strip()]
    if not clean_names:
        return JSONResponse({"ok": False, "message": "缺少有效的文件名"}, status_code=400)

    if src_dir == dst_dir:
        return JSONResponse({"ok": False, "message": "源目录与目标目录相同，无需复制"}, status_code=400)

    res = await _openlist_mod._openlist_fs_copy(src_dir, dst_dir, clean_names)
    if not res.get("ok"):
        status = 502 if "就绪" in str(res.get("message")) else 400
        return JSONResponse({"ok": False, "message": res.get("message") or "复制失败"}, status_code=status)

    return {
        "ok": True,
        "src_dir": src_dir,
        "dst_dir": dst_dir,
        "names": clean_names,
        "message": f"已成功提交复制任务：{len(clean_names)} 个文件复制到「{dst_dir}」",
        "data": res.get("data"),
    }


@router.post("/api/cloud/move")
@router.post("/library/cloud/move")
async def api_cloud_move(request: Request):
    """移动 OpenList 云端文件到其他网盘或目录，并同步回写系统归档记录。

    请求体：{"src_dir": "/onedrive", "dst_dir": "/wopan", "names": ["video.mp4"]}
    或支持单文件格式：{"remotePath": "/onedrive/video.mp4", "dst_dir": "/wopan"}
    """
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        return JSONResponse({"ok": False, "message": "请求体不是合法 JSON"}, status_code=400)
    if not isinstance(body, dict):
        return JSONResponse({"ok": False, "message": "请求体格式错误"}, status_code=400)

    src_dir = str(body.get("src_dir") or "").strip().replace("\\", "/")
    dst_dir = str(body.get("dst_dir") or "").strip().replace("\\", "/")
    names = body.get("names")
    if not names:
        single_name = str(body.get("name") or "").strip()
        if single_name:
            names = [single_name]
    remote_path = str(body.get("remotePath") or body.get("cloudPath") or "").strip().replace("\\", "/")

    if remote_path and not src_dir:
        norm_rp = posixpath.normpath("/" + remote_path.lstrip("/"))
        src_dir = posixpath.dirname(norm_rp)
        if not names:
            names = [posixpath.basename(norm_rp)]

    if not src_dir or src_dir == "/":
        src_dir = "/"
    else:
        src_dir = posixpath.normpath("/" + src_dir.lstrip("/"))

    if not dst_dir:
        return JSONResponse({"ok": False, "message": "缺少目标目录 dst_dir"}, status_code=400)
    dst_dir = posixpath.normpath("/" + dst_dir.lstrip("/"))

    if not names or not isinstance(names, list):
        return JSONResponse({"ok": False, "message": "缺少要移动的文件名 names 列表"}, status_code=400)

    clean_names = [posixpath.basename(str(n).strip()) for n in names if str(n).strip()]
    if not clean_names:
        return JSONResponse({"ok": False, "message": "缺少有效的文件名"}, status_code=400)

    if src_dir == dst_dir:
        return JSONResponse({"ok": False, "message": "源目录与目标目录相同，无需移动"}, status_code=400)

    res = await _openlist_mod._openlist_fs_move(src_dir, dst_dir, clean_names)
    if not res.get("ok"):
        status = 502 if "就绪" in str(res.get("message")) else 400
        return JSONResponse({"ok": False, "message": res.get("message") or "移动失败"}, status_code=status)

    # 移动成功：同步回写本地归档记录（匹配 old_remote 路径）
    changed = 0
    for fname in clean_names:
        old_remote = posixpath.normpath(posixpath.join(src_dir, fname)).lower()
        new_remote = posixpath.normpath(posixpath.join(dst_dir, fname))
        for j in _ARCHIVE_JOBS.values():
            cur_p = str(j.get("remote_path") or "").strip().replace("\\", "/").lower()
            if cur_p == old_remote:
                j["remote_path"] = new_remote
                j["remote_dir"] = dst_dir
                changed += 1

    if changed:
        _archive_save()
        log.info("云端移动成功: %s -> %s（同步回写 %d 条归档记录）", src_dir, dst_dir, changed)
        try:
            import services.archive_service as _arch_mod
            getattr(_arch_mod, "_OPENLIST_DIR_LIST_CACHE", {}).clear()
        except Exception:
            pass

    return {
        "ok": True,
        "src_dir": src_dir,
        "dst_dir": dst_dir,
        "names": clean_names,
        "updatedJobs": changed,
        "message": f"已成功移动 {len(clean_names)} 个文件到「{dst_dir}」",
        "data": res.get("data"),
    }


@router.get("/api/cloud/tasks")
async def api_cloud_tasks():
    """获取 OpenList 跨网盘复制与移动任务进度列表。"""
    tasks = await _openlist_mod.openlist_get_cloud_tasks()
    return {"ok": True, "data": tasks}


@router.get("/api/admin/task/{kind}/undone")
@router.get("/api/task/{kind}/undone")
async def api_admin_task_undone(kind: str):
    """代理 OpenList /api/admin/task/{kind}/undone 任务进度查询接口，供前端卡片轮询进度条。"""
    tasks = await _openlist_mod._openlist_tasks_undone(kind)
    # 若 OpenList 返回空但本地 tracker 存在该 action 的 running 任务，合成对应任务项
    if not tasks:
        cloud_transfers = getattr(_openlist_mod, "_CLOUD_TRANSFER_TASKS", {})
        for t in cloud_transfers.values():
            if t.get("action") == kind and t.get("state") == "running":
                fn_str = ", ".join(t.get("names") or [])
                tasks.append({
                    "id": t.get("id"),
                    "name": f"{kind} [{fn_str}] to [{t.get('dst_dir')}]",
                    "progress": t.get("progress", 0.0),
                    "state": 1,
                    "status": "running",
                })
    return {"code": 200, "message": "success", "data": tasks}

