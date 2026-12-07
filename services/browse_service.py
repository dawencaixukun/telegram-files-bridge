# -*- coding: utf-8 -*-
"""
services/browse_service.py — 聊天资源浏览与流式分页去重服务
============================================================
负责账号聊天树构建、频道媒体按类检索、消息级转发副本折叠去重与资源浏览行渲染。
"""
import json
import os
import posixpath
import re
import time
import asyncio
from typing import Any, Dict, List, Tuple
from core.config import (_pick, _pick_id, _fmt_size, _fmt_time, _human_name, _sanitize_note_filename,
                          _infer_rec_ext, _is_video_rec)
from core import config as _config
from core.state import _archive_index_snapshot, _archive_registry_lookup, _downloaded_registry_get
from core.backend import BACKEND
from core.logging import log
from services.openlist_service import _openlist_direct_url

# 用户 m02966：「浏览下载」只留「媒体」与「链接」两个入口，
# 「全部(document)」「视频(video)」「音频(audio)」标签及其功能整体删除。
# 「图片」更早已经移除；photo 保留在 _BROWSE_TYPE_LABELS 仅作类型标注兜底。
# 白名单外的 type（含老书签 type=document/video/audio/photo）统一回落 media。
_BROWSE_TYPES = (
    ("media", "媒体"),
    ("link", "链接"),
)
_BROWSE_TYPE_LABELS = {
    "video": "视频", "photo": "图片", "audio": "音频", "document": "文档",
    "file": "文件", "animation": "动图", "url": "链接", "media": "媒体",
    "unknown": "未知",
}

_BROWSE_SEEN: Dict[Tuple[str, str, str], Dict[str, Any]] = {}
_BROWSE_SEEN_TTL = 1800.0
_BROWSE_SEEN_MAX = 64

CHAT_SOURCE_CACHE: Dict[str, Any] = {"key": None, "value": None}

# ---------------------------------------------------------------------------
# 侧栏会话隐藏（黑名单，用户手动「关掉不想看的会话」）
#
# 侧栏会话来自账号的 dialog 列表（可能上百个，且绝大多数与归档无关）。
# 集合里存的是【被隐藏】会话的 **chatId 字符串**：关掉谁，谁从侧栏消失；
# 集合为空 = 显示全部；收藏是硬性标准项，永不进集合（不会被隐藏）。
# （历史语义曾是白名单收窄：勾=留。用户实测后明确要求改为直觉模型。）
# 每个进程各自持有内存集合 + 落盘 JSON；进程外改文件不会即时生效（与
# .subscriptions.json 等既有状态文件同一取舍）。
# ---------------------------------------------------------------------------
_BROWSE_PIN_FILE = ".browse_pins.json"
_BROWSE_PINS: set = set()
_BROWSE_PINS_LOADED = False


def _browse_pin_path() -> str:
    # 每次按当前 APP_ROOT_DIR 解析：测试会切 TG_DATA_DIR，不能模块加载时固化。
    return os.path.join(_config.APP_ROOT_DIR, _BROWSE_PIN_FILE)


def _browse_pins_ensure_loaded() -> None:
    """首次访问时懒加载。

    不在模块导入期加载：core.state 已经把「状态文件统一在状态层加载」定为单点，
    这里再插一个导入期加载会重新引入多条加载路径；而懒加载对 TG_DATA_DIR 的
    切换（测试环境）天然正确。
    """
    global _BROWSE_PINS_LOADED
    if not _BROWSE_PINS_LOADED:
        _BROWSE_PINS_LOADED = True
        _browse_pins_load()


def _browse_pins_load() -> None:
    """启动/首次访问时从磁盘恢复置顶列表。文件缺失或损坏都不应影响页面。"""
    global _BROWSE_PINS
    try:
        with open(_browse_pin_path(), "r", encoding="utf-8") as f:
            data = json.load(f)
        raw = data.get("pins") if isinstance(data, dict) else data
        _BROWSE_PINS = {str(x) for x in raw} if isinstance(raw, list) else set()
        if _BROWSE_PINS:
            log.info("已恢复侧栏隐藏会话（黑名单）: %d 个", len(_BROWSE_PINS))
    except FileNotFoundError:
        pass
    except Exception as e:  # noqa: BLE001
        log.warning("侧栏置顶会话恢复失败: %s", e)


def _browse_pins_save() -> None:
    path = _browse_pin_path()
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        payload = json.dumps({"pins": sorted(_BROWSE_PINS)}, ensure_ascii=False).encode("utf-8")
        # tmp + os.replace 原子写：直接 O_TRUNC 直写时崩溃会留下被截断的 JSON，
        # 下次启动整个置顶列表就丢了（与 _archive_config_save 同一处理）。
        tmp = f"{path}.tmp.{os.getpid()}"
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        try:
            os.write(fd, payload)
        finally:
            os.close(fd)
        os.replace(tmp, path)
    except Exception as e:  # noqa: BLE001
        log.warning("侧栏置顶会话持久化失败: %s", e)


def _browse_pins_all() -> List[str]:
    _browse_pins_ensure_loaded()
    return sorted(_BROWSE_PINS)


def _browse_pins_clear() -> int:
    """一键清空全部置顶。返回被清除的条数。

    单次落盘而不是逐个删除：逐条调用会产生 N 次磁盘写入与 N 个中间状态。
    """
    _browse_pins_ensure_loaded()
    n = len(_BROWSE_PINS)
    if n:
        _BROWSE_PINS.clear()
        _browse_pins_save()
        log.info("已一键清空侧栏置顶会话: %d 个", n)
    return n


def _browse_pins_apply_many(chat_ids: Any, pinned: bool) -> int:
    """批量设置会话显示态。返回实际变更的条数。

    pinned=True  => 开关"开" => 在侧栏显示 => 从黑名单【移除】
    pinned=False => 开关"关" => 隐藏 => 加入黑名单
    （字段名 pinned 沿用旧契约，语义已按黑名单翻转。）

    单次落盘：逐个 _browse_pin_apply 会有 N 次磁盘写入，且中途异常会留下
    「改了一半」的状态。这里先在内存里改完再写一次。
    """
    _browse_pins_ensure_loaded()
    # 必须显式拒绝字符串：迭代 str 会逐字符产出，把 "notalist" 变成
    # a/i/l/n/o/s/t 七个"会话 ID"写进置顶列表（实测复现）。路由层虽已校验
    # 是 list，但服务函数自身也要挡住 —— 它会被其它调用方直接使用。
    if not isinstance(chat_ids, (list, tuple, set)):
        return 0
    ids = [str(c).strip() for c in chat_ids if str(c).strip()]
    if not ids:
        return 0
    changed = 0
    for cid in ids:
        if pinned:
            if cid in _BROWSE_PINS:
                _BROWSE_PINS.discard(cid)
                changed += 1
        else:
            if cid not in _BROWSE_PINS:
                _BROWSE_PINS.add(cid)
                changed += 1
    if changed:
        _browse_pins_save()
        log.info("批量%s侧栏会话: %d 个", "显示" if pinned else "隐藏", changed)
    return changed


def _browse_pin_apply(chat_id: Any, pinned: bool) -> bool:
    """设置单个会话显示态。返回操作后该会话是否在侧栏显示。

    pinned=True  => 显示 => 移出黑名单
    pinned=False => 隐藏 => 加入黑名单（收藏不受此约束，调用侧已排除）
    """
    _browse_pins_ensure_loaded()
    cid = str(chat_id or "").strip()
    if not cid:
        return False
    if pinned:
        _BROWSE_PINS.discard(cid)
    else:
        _BROWSE_PINS.add(cid)
    _browse_pins_save()
    return cid not in _BROWSE_PINS


def _browse_seen_key(tg_id: Any, chat_id: Any, type_: str) -> Tuple[str, str, str]:
    return (str(tg_id), str(chat_id), str(type_))


def _browse_seen_state(key: Tuple[str, str, str]) -> Dict[str, Any]:
    now = time.monotonic()
    for k in [k for k, v in _BROWSE_SEEN.items() if v["expire"] < now]:
        _BROWSE_SEEN.pop(k, None)
    state = _BROWSE_SEEN.get(key)
    if state is None:
        state = {"seen": set(), "collapsed": 0, "loaded": 0, "expire": now + _BROWSE_SEEN_TTL}
        _BROWSE_SEEN[key] = state
        if len(_BROWSE_SEEN) > _BROWSE_SEEN_MAX:
            oldest = min(_BROWSE_SEEN, key=lambda k: _BROWSE_SEEN[k]["expire"])
            _BROWSE_SEEN.pop(oldest, None)
    state["expire"] = now + _BROWSE_SEEN_TTL
    return state


def _browse_dedup_page(state: Dict[str, Any], files: List[Dict[str, Any]], cursor: int) -> List[Dict[str, Any]]:
    if not cursor:
        state["seen"] = set()
        state["collapsed"] = 0
        state["loaded"] = 0
    kept: List[Dict[str, Any]] = []
    for rec in files:
        uid = str(rec.get("uniqueId") or "")
        if uid:
            if uid in state["seen"]:
                state["collapsed"] += 1
                continue
            state["seen"].add(uid)
        kept.append(rec)
    state["loaded"] += len(kept)
    return kept


# ---------------------------------------------------------------------------
# 「链接」类型：收藏里以**链接消息**（纯文本）保存的视频
#
# 为什么不能复用文件索引：Java 后端只索引媒体（file_record.type 只有
# video/photo/file），纯文本链接消息永远不进库 —— 浏览页因此看不到它们。
# 这里直接走 TDLib GetChatHistory 拉历史、正则抽链接，下载时才交给
# services.task_service._resolve_links_to_files 两跳解析（第一跳
# GetMessageLinkInfo），与 /submit 粘贴链接是同一条链路。
# ---------------------------------------------------------------------------

# t.me 消息链接（公开频道 /t.me/name/123、私密频道 /t.me/c/123/456、话题 123/456）
_LINK_IN_TEXT = re.compile(
    r"https?://t(?:elegram)?\.(?:me|dog)/[A-Za-z0-9_/+.-]+",
    re.IGNORECASE)
# 任意 http(s) 链接：非 t.me 的只做展示（没有解析器，点了也下不了）
_URL_IN_TEXT = re.compile(r"https?://[^\s<>()\[\]{}，。；、）】]+", re.IGNORECASE)
# 纯文本里没带协议头的裸链接（用户复制时常常省略 https://）
_TME_BARE_IN_TEXT = re.compile(r"(?<![\w/])(?:t\.me|telegram\.me|telegram\.dog)/[A-Za-z0-9_/+.-]+",
                               re.IGNORECASE)


def _extract_links(text: str) -> List[str]:
    out: List[str] = []
    for m in _LINK_IN_TEXT.finditer(text or ""):
        u = m.group(0).rstrip("/_")
        if u not in out:
            out.append(u)
    return out


def _extract_urls(text: str) -> List[str]:
    out: List[str] = []
    for m in _URL_IN_TEXT.finditer(text or ""):
        u = m.group(0).rstrip("/_,.")
        if u not in out:
            out.append(u)
    return out


def _first_line(text: str, limit: int = 90) -> str:
    for line in (text or "").splitlines():
        s = line.strip()
        if s:
            return s[:limit]
    return ""


def _msg_text_of(rec: Dict[str, Any]) -> str:
    """取 TDLib 消息正文：messageText.text，媒体消息则取 caption.text。

    转发消息由 TDLib 展开，content 已是真实内容，无需再追 forwardedFrom。
    """
    content = rec.get("content") if isinstance(rec.get("content"), dict) else {}
    for key in ("text", "caption"):
        node = content.get(key)
        if isinstance(node, dict) and isinstance(node.get("text"), str):
            return node["text"]
    # 兜底：后端若把正文摊平到 message 顶层
    for key in ("text", "caption"):
        if isinstance(rec.get(key), str):
            return str(rec[key])
    return ""


def _link_note_of(text: str, links: List[str] | None = None) -> str:
    """链接消息里「链接后面写的文字」= 用户给这条视频起的名字。

    收藏里常见写法「https://t.me/weme_LMZ/49508?single 恋痛猫-西施」，链接后的
    「恋痛猫-西施」应当直接成为下载/归档后的文件名（用户 m02318）。剥掉所有
    链接（带协议头的、裸 t.me 的、以及传进来的 t.me 链接）后，取首个非空行。
    """
    body = str(text or "")
    if not body.strip():
        return ""
    # 顺序要紧：先按整条 URL 剥（能把 https://t.me/x/1?single 的查询串一起吃掉），
    # 再剥裸域名写法。反过来做会先在 "?single" 处截断，留下 "single" 残字，
    # 备注名变成「single 恋痛猫-西施」（线上实测踩坑）。
    body = _URL_IN_TEXT.sub(" ", body)
    body = _TME_BARE_IN_TEXT.sub(" ", body)
    for u in (links or []):
        if u:
            body = body.replace(u, " ")
    first = ""
    for line in body.splitlines():
        s = re.sub(r"\s+", " ", line).strip(" \t·•-—:：,，?？#")
        if s:
            first = s
            break
    if not first:
        return ""
    return _sanitize_note_filename(first)


def _note_filename(note: str, rec: Dict[str, Any] | None = None) -> str:
    """备注名 + 该记录推断出的扩展名；没有备注返回空串。

    「恋痛猫-西施」+ video/mp4 → 「恋痛猫-西施.mp4」（用户 m02318）。
    """
    name = _sanitize_note_filename(note)
    if not name:
        return ""
    rec = rec if isinstance(rec, dict) else {}
    raw = str(_pick(rec, "fileName", "filename", "name", default="") or "")
    ext = _infer_rec_ext(rec, raw)
    if ext and not name.lower().endswith(ext.lower()):
        return "%s%s" % (name, ext)
    return name


def _link_row_of(rec: Dict[str, Any], tg_id: Any, chat_id: Any) -> Dict[str, Any] | None:
    """把一条含链接的 TDLib 消息渲染成链接卡片行；无链接返回 None。"""
    text = _msg_text_of(rec)
    links = _extract_links(text)
    urls = _extract_urls(text)
    if not links and not urls:
        return None
    content = rec.get("content") if isinstance(rec.get("content"), dict) else {}
    wp = content.get("webPage") if isinstance(content.get("webPage"), dict) else {}
    # 链接预览缩略图：TDLib 的 minithumbnail.data 是 40px 级 base64。
    # 有它就先把卡片铺上「画面」，比纯图标可辨识得多（不需要 /preview 回源）。
    thumb = ""
    for node in (wp.get("photo"), wp.get("thumbnail")):
        if not isinstance(node, dict):
            continue
        mini = node.get("minithumbnail")
        if isinstance(mini, dict) and isinstance(mini.get("data"), str) and mini["data"]:
            thumb = mini["data"]
            break
    primary = links[0] if links else urls[0]
    host = re.sub(r"^https?://", "", primary).split("/")[0].split(":")[0].lower()
    try:
        date_str = time.strftime("%Y-%m-%d %H:%M", time.localtime(int(rec.get("date") or 0)))
    except (TypeError, ValueError, OSError):
        date_str = ""
    title = str(wp.get("title") or "").strip() or _first_line(text) or primary
    note = _link_note_of(text, links)
    return {
        "telegramId": tg_id,
        "chatId": chat_id,
        "messageId": rec.get("id"),
        "links": links,
        "urls": urls,
        "primary": primary,
        "host": host,
        "title": title[:120],
        "note": note,
        "desc": str(wp.get("description") or "").strip()[:200],
        "site": str(wp.get("siteName") or "").strip(),
        "text": text.strip()[:400],
        "date_str": date_str,
        "thumb": thumb,
        "count": len(links) or len(urls),
        "downloadable": bool(links),
    }


async def _browse_links(tg_id: Any, chat_id: Any, cursor: int = 0, limit: int = 30,
                        hide_archived: bool = False) -> tuple:
    """「链接」页数据源：TDLib 历史扫描 → 抽链接 → 卡片行。

    与文件页的差别：链接消息不在 Java 后端文件索引里，也没有 count 端点，
    所以「共 N 条」只能是本页实际列出的条数（模板已按"已列 N"展示）。
    翻页游标 = 本页最后一条消息 id；分页边界那条会被重复取到，用
    mid >= cursor 直接跳过，保证不重不漏。
    """
    if not tg_id or not chat_id:
        return [], 0, 0, {"collapsed": 0, "loaded": 0}
    from core.backend import telegram_api_call
    try:
        ch = int(chat_id)
    except (TypeError, ValueError):
        return [], 0, 0, {"collapsed": 0, "loaded": 0}
    page_size = max(1, int(limit or 30))
    # 一次性归档索引：整页逐行查归档台账（hide_archived 或标「已归档」时）
    _ai = _archive_index_snapshot()
    # 一条链接消息往往夹在一堆普通消息之间：一次多拉几倍原文，少跑几个来回
    raw_limit = max(page_size * 4, 100)
    rows: List[Dict[str, Any]] = []
    seen_mids: set = set()
    cur = int(cursor or 0)
    next_cursor = 0
    # TDLib 冷缓存时同一个 GetChatHistory 会先回一小段、再补满（实测 1 → 51 → 100 条）。
    # 所以「短页」不等于「历史到底」：同一游标重试，直到条数不再增长才认账。
    prev_len = -1
    for _round in range(12):
        try:
            res = await telegram_api_call("GetChatHistory", {
                "chatId": ch,
                "fromMessageId": cur,
                "offset": 0,
                "limit": raw_limit,
                "onlyLocal": False,
            }, timeout=25.0)
        except Exception as e:  # noqa: BLE001
            log.warning("browse links(%s,%s) 拉取历史失败: %s", tg_id, chat_id, e)
            break
        msgs = res.get("messages") if isinstance(res, dict) else None
        if not isinstance(msgs, list) or not msgs:
            next_cursor = 0
            break
        got = len(msgs)
        if got < raw_limit and got > prev_len and _round < 11:
            # 没拉满但比上一轮多 —— TDLib 还在补缓存，同一游标再来一次
            prev_len = got
            continue
        prev_len = -1
        oldest = 0
        fresh = 0
        for rec in msgs:
            if not isinstance(rec, dict):
                continue
            try:
                mid = int(rec.get("id") or 0)
            except (TypeError, ValueError):
                mid = 0
            if mid:
                if mid in seen_mids:
                    continue
                seen_mids.add(mid)
                fresh += 1
                if not oldest or mid < oldest:
                    oldest = mid
                if cur and mid >= cur:
                    # 分页边界消息：上一页已经处理过
                    continue
            row = _link_row_of(rec, tg_id, chat_id)
            if row is not None:
                # 已解析过的链接直接对归档台账：链接卡没有 uniqueId，
                # 只能靠 .link_files.json 这张映射把「链接」翻成「文件指纹」。
                st = _link_archive_state(row.get("links"), _ai)
                if st["known"]:
                    row["archive"] = st
                    row["archived"] = st["state"] in ("archived", "downloaded")
                if hide_archived and row.get("archived"):
                    # 「隐藏已归档」对链接页同样生效（用户 m04699）：整条链接不再列出
                    continue
                rows.append(row)
        if not fresh:
            next_cursor = 0          # 这一批全是见过的消息：没有更早的历史了
            break
        next_cursor = oldest
        if len(rows) >= page_size:
            # 凑够一页就在这批里截断：游标必须指向最后一条**真正展示**的链接消息，
            # 用批次最老的 id 会把中间那些链接消息跳过（用户 m04996）。
            rows = rows[:page_size]
            try:
                next_cursor = int(rows[-1].get("messageId") or 0)
            except (TypeError, ValueError):
                next_cursor = 0
            break
        if got < raw_limit:
            next_cursor = 0          # 重试后仍不满页 = 历史到底，没有更多了
            break
        cur = oldest
    loaded = len(rows)
    return rows, loaded, next_cursor, {"collapsed": 0, "loaded": loaded}


# ---------------------------------------------------------------------------
# 链接解析：把 t.me 链接变成「文件候选」（前端选片下载的来源）
#
# 一条链接可能解析出多条视频 —— 目标消息是相册/图集（media group）时，
# GetMessageLinkInfo 会带回整组文件。所以这里返回列表而不是单条：
# 前端据此「只有 1 条就直接下、多条弹窗让用户挑」（用户 m01971 的问题 1）。
# 每条候选带上后端返回的 minithumbnail base64（问题 2：链接也要有缩略图）。
# 首次解析要现取频道消息（实测 24.8 秒，第二次 0.5 秒），因此加 10 分钟
# 进程内缓存：卡片预取缩略图与弹窗下载复用同一份结果，不重复打 TDLib。
# ---------------------------------------------------------------------------
_LINK_RESOLVE_TTL = 600.0
_LINK_RESOLVE_CACHE_MAX = 200
_LINK_RESOLVE_CACHE: Dict[str, tuple] = {}


def _link_resolve_get(key: str):
    item = _LINK_RESOLVE_CACHE.get(key)
    if not item:
        return None
    if item[0] <= time.monotonic():
        _LINK_RESOLVE_CACHE.pop(key, None)
        return None
    return item[1]


def _link_resolve_put(key: str, value: Dict[str, Any]) -> None:
    if len(_LINK_RESOLVE_CACHE) >= _LINK_RESOLVE_CACHE_MAX:
        now = time.monotonic()
        for k in [k for k, v in _LINK_RESOLVE_CACHE.items() if v[0] <= now]:
            _LINK_RESOLVE_CACHE.pop(k, None)
        while len(_LINK_RESOLVE_CACHE) >= _LINK_RESOLVE_CACHE_MAX:
            _LINK_RESOLVE_CACHE.pop(next(iter(_LINK_RESOLVE_CACHE)), None)
    _LINK_RESOLVE_CACHE[key] = (time.monotonic() + _LINK_RESOLVE_TTL, value)


# ---------------------------------------------------------------------------
# 链接 → 文件指纹台账（用户 m04699）
#
# 链接卡片本身没有 uniqueId：要点了「解析」（或缩略图预取）才知道这条链接里
# 是哪几个文件，而解析结果只缓存 10 分钟。于是每次翻页/刷新都重新「探查」一遍，
# 已经归档过的视频照样能被解析出来、再点一次下载。归档台账只记 unique_id，
# 认不出「它属于哪条链接」，所以中间必须有一张持久映射。
#
# 这里把「解析出来的链接 ↔ 文件指纹」落盘到 .link_files.json：
# 列表页据此在卡片上直接标「已归档」，hide_archived 时整条链接不再列出；
# 解析弹窗据此把已归档候选默认不勾选。
# ---------------------------------------------------------------------------
_LINK_INDEX_FILE = os.path.join(_config.APP_ROOT_DIR, ".link_files.json")
_LINK_INDEX: Dict[str, Dict[str, Any]] = {}
_LINK_INDEX_LOADED = False
_LINK_INDEX_MAX = 4000
_LINK_INDEX_SAVED_AT = 0.0
_LINK_INDEX_SAVE_GAP = 2.0


def _link_key(link: Any) -> str:
    """链接台账的键：去空白、去 fragment、去尾部斜杠，host 统一小写。

    只归一化到这一层：t.me 链接的 ?single / ?comment= 参数决定「具体是哪条
    消息/图集里的哪一张」，抹掉会把 A 视频的归档状态误判到 B 视频头上。
    """
    u = str(link or "").strip()
    if not u:
        return ""
    u = u.split("#", 1)[0].rstrip("/")
    m = re.match(r"^(https?://)([^/]+)(.*)$", u, re.I)
    if m:
        return m.group(1).lower() + m.group(2).lower() + m.group(3)
    return u


def _link_index_load() -> None:
    global _LINK_INDEX_LOADED
    if _LINK_INDEX_LOADED:
        return
    _LINK_INDEX_LOADED = True
    try:
        with open(_LINK_INDEX_FILE, "rb") as f:
            d = json.loads(f.read().decode("utf-8"))
    except FileNotFoundError:
        return
    except Exception as e:  # noqa: BLE001
        log.warning("恢复链接台账失败: %s", e)
        return
    items = d.get("links") if isinstance(d, dict) else None
    if not isinstance(items, dict):
        return
    for k, v in items.items():
        if isinstance(k, str) and k and isinstance(v, dict):
            _LINK_INDEX[k] = v
    if _LINK_INDEX:
        log.info("已恢复链接台账（%d 条）", len(_LINK_INDEX))


def _link_index_save() -> None:
    """节流落盘：一屏链接会连续 put 几十次，每次都写盘没必要。"""
    global _LINK_INDEX_SAVED_AT
    now = time.monotonic()
    if now - _LINK_INDEX_SAVED_AT < _LINK_INDEX_SAVE_GAP:
        return
    _LINK_INDEX_SAVED_AT = now
    try:
        os.makedirs(_config.APP_ROOT_DIR, exist_ok=True)
        payload = json.dumps({"links": _LINK_INDEX}, ensure_ascii=False).encode("utf-8")
        fd = os.open(_LINK_INDEX_FILE, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "wb") as f:
            f.write(payload)
    except Exception as e:  # noqa: BLE001
        log.warning("保存链接台账失败: %s", e)


def _link_index_put(link: str, files: Any) -> None:
    """记录「这条链接解析出来的文件指纹」；内容没变只刷新时间戳。"""
    key = _link_key(link)
    if not key:
        return
    _link_index_load()
    rows: List[Dict[str, Any]] = []
    for f in files if isinstance(files, (list, tuple)) else []:
        if not isinstance(f, dict):
            continue
        uid = str(f.get("uniqueId") or f.get("uid") or "").strip()
        fn = str(f.get("filename") or "").strip()
        if not uid and not fn:
            continue
        rows.append({
            "uid": uid,
            "filename": fn,
            "size": f.get("size") or 0,
            "chatId": f.get("chatId"),
            "messageId": f.get("messageId"),
        })
    if not rows:
        return
    prev = _LINK_INDEX.get(key)
    if isinstance(prev, dict) and prev.get("files") == rows:
        prev["at"] = time.time()
        return
    _LINK_INDEX[key] = {"files": rows, "at": time.time()}
    if len(_LINK_INDEX) > _LINK_INDEX_MAX:
        drop = len(_LINK_INDEX) - _LINK_INDEX_MAX
        for k in sorted(_LINK_INDEX, key=lambda x: _LINK_INDEX[x].get("at") or 0)[:drop]:
            _LINK_INDEX.pop(k, None)
    _link_index_save()


def _link_index_files(link: Any) -> List[Dict[str, Any]]:
    _link_index_load()
    ent = _LINK_INDEX.get(_link_key(link))
    if not isinstance(ent, dict):
        return []
    files = ent.get("files")
    return [f for f in files if isinstance(f, dict)] if isinstance(files, list) else []


def _link_archive_state(links: Any, ai: Any = None) -> Dict[str, Any]:
    """这条链接里的文件「下过没有 / 归档没有」。

    ai 是 _archive_index_snapshot() 建的一次性索引（整页渲染共用，O(1) 查询）；
    不传则退回全表扫描（单条调用场景，比如测试或零星查询）。
    """
    out: Dict[str, Any] = {
        "known": 0, "archived": 0, "downloaded": 0, "state": "",
        "uid": "", "filename": "", "size": 0, "sizeText": "", "remotePath": "",
        "url": "", "archivedAt": "",
    }
    entries: List[Dict[str, Any]] = []
    seen: set = set()
    for link in links if isinstance(links, (list, tuple)) else []:
        for f in _link_index_files(link):
            uid = str(f.get("uid") or "")
            key = uid or ("name", str(f.get("filename") or ""), f.get("size"))
            if key in seen:
                continue
            seen.add(key)
            entries.append(f)
    if not entries:
        return out
    lookup = ai.registry_lookup if ai is not None else _archive_registry_lookup
    out["known"] = len(entries)
    hit_job = None
    for f in entries:
        uid = str(f.get("uid") or "")
        try:
            job = lookup(uid, str(f.get("filename") or ""), f.get("size"))
        except Exception:  # noqa: BLE001
            job = None
        if job and (job.get("state") in ("done", "uploading", "queued") or job.get("remote_path")):
            out["archived"] += 1
            if hit_job is None:
                hit_job = job
            continue
        if uid:
            try:
                if _downloaded_registry_get(uid):
                    out["downloaded"] += 1
            except Exception:  # noqa: BLE001
                pass
    if out["archived"] >= out["known"]:
        out["state"] = "archived"
    elif out["archived"]:
        out["state"] = "partial"
    elif out["downloaded"] >= out["known"]:
        out["state"] = "downloaded"
    if hit_job:
        rp = str(hit_job.get("remote_path") or "")
        out["uid"] = str(hit_job.get("unique_id") or "")
        out["filename"] = str(hit_job.get("filename") or hit_job.get("raw_filename") or "")
        out["size"] = hit_job.get("size_bytes") or 0
        # 资产详情抽屉要「642.2 MB / 12-08 03:12」这种人话（用户 m05830）：
        # 只给字节数和原始时间戳，卡片与抽屉只能显示成「—」或一长串数字。
        out["sizeText"] = _fmt_size(out["size"]) if out["size"] else ""
        out["remotePath"] = rp
        _arch_ts = hit_job.get("archived_at") or hit_job.get("created_at") or 0
        out["archivedAt"] = _fmt_time(_arch_ts) if _arch_ts else ""
        try:
            out["url"] = _openlist_direct_url(rp) if rp else ""
        except Exception:  # noqa: BLE001
            out["url"] = ""
    if not out["sizeText"]:
        # 只有「已下载」没有归档 job 时拿不到 size_bytes：退回链接索引里的原文件大小
        for f in entries:
            try:
                _sz = int(f.get("size") or 0)
            except (TypeError, ValueError):
                _sz = 0
            if _sz > 0:
                out["size"] = _sz
                out["sizeText"] = _fmt_size(_sz)
                break
    return out


def _link_rec_candidate(rec: Dict[str, Any], tg_id: Any, link: str) -> Dict[str, Any] | None:
    """后端 resolve_link 的一条文件记录 → 前端候选（字段对齐 /browse/download）。"""
    if not isinstance(rec, dict):
        return None
    # 用户 m06450：一条链接里经常混着图片/封面，图片不需要。解析阶段就丢掉，
    # 于是卡片缩略图九宫格、解析弹窗候选、链接下载走的都是同一份「只有视频」的结果。
    if not _is_video_rec(rec):
        return None
    try:
        chat_id = int(rec.get("chatId"))
        mid = int(rec.get("messageId"))
    except (TypeError, ValueError):
        return None
    fid = rec.get("fileId") or rec.get("id")
    try:
        fid = int(fid)
    except (TypeError, ValueError):
        fid = 0
    if not fid and not mid:
        return None
    name = str(_human_name(rec) or rec.get("fileName") or "").strip()
    size = rec.get("size") if isinstance(rec.get("size"), (int, float)) else 0
    # 缩略图两条路：
    #   thumbUrl —— 记录里带 thumbnailUniqueId 时走同源 /preview，实测 14KB/320px 真图；
    #   thumb    —— thumbnail 字段是裸 base64（minithumbnail 级，约 40px，放大很糊），
    #               只作 /preview 失败时的兜底（前端 onerror 切换）。
    thumb = ""
    raw_thumb = rec.get("thumbnail")
    if isinstance(raw_thumb, str) and raw_thumb and len(raw_thumb) <= 60000:
        thumb = raw_thumb if raw_thumb.startswith("data:") else "data:image/jpeg;base64," + raw_thumb
    tg = int(rec.get("telegramId") or tg_id or 0)
    tuid = str(rec.get("thumbnailUniqueId") or "").strip()
    thumb_url = ("/preview/%s/%s?chat=%s&msg=%s" % (tg, tuid, chat_id, mid)) if (tuid and tg) else ""
    mime = str(rec.get("mimeType") or "")
    rtype = str(rec.get("type") or "")
    return {
        "telegramId": tg,
        "chatId": chat_id,
        "messageId": mid,
        "fileId": fid,
        "uniqueId": str(_pick_id(rec) or rec.get("uniqueId") or ""),
        "filename": name,
        "size": int(size),
        "sizeText": _fmt_size(size) if size else "",
        "mimeType": mime,
        "type": rtype,
        "isVideo": bool(rtype == "video" or mime.lower().startswith("video/")),
        "thumb": thumb,
        "thumbUrl": thumb_url,
        "link": link,
    }


async def _resolve_link_candidates(link: str, tg_id: Any = None,
                                   timeout: float = 90.0) -> Dict[str, Any]:
    """解析单个 t.me 链接 → {ok, link, files:[候选…], message}。"""
    link = str(link or "").strip()
    if not link:
        return {"ok": False, "link": link, "files": [], "message": "空链接"}
    key = "%s|%s" % (tg_id or "", link)
    hit = _link_resolve_get(key)
    if hit is not None:
        return hit
    try:
        sources = await chat_sources()
    except Exception as e:  # noqa: BLE001
        log.warning("link resolve: chat_sources 失败: %s", e)
        return {"ok": False, "link": link, "files": [], "message": "后端不可达，请稍后再试"}
    if not sources:
        return {"ok": False, "link": link, "files": [], "message": "尚未绑定 Telegram 账号，请先完成 TG 登录"}
    # 优先当前浏览账号，失败再换其它账号（链接归属哪个账号未知）
    ordered = [s for s in sources if str(s.get("telegramId")) == str(tg_id)]
    ordered += [s for s in sources if str(s.get("telegramId")) != str(tg_id)]
    message = ""
    tried: set = set()
    for s in ordered:
        tid = s.get("telegramId")
        if tid is None or str(tid) in tried:
            continue
        tried.add(str(tid))
        try:
            recs = await BACKEND.resolve_link(tid, link, timeout=timeout)
        except Exception as e:  # noqa: BLE001
            tn = type(e).__name__
            message = ("解析超时：首次解析要现取频道消息（约 20~30 秒），请再点一次"
                       if "Timeout" in tn else "解析失败：%s" % (str(e) or tn))
            log.warning("link resolve(%s) 账号 %s 失败: %s: %s", link, tid, tn, e)
            continue
        files: List[Dict[str, Any]] = []
        seen_mid: set = set()
        for rec in recs or []:
            cand = _link_rec_candidate(rec, tid, link)
            if not cand or cand["messageId"] in seen_mid:
                continue
            seen_mid.add(cand["messageId"])
            files.append(cand)
        if files:
            out = {"ok": True, "link": link, "files": files, "message": ""}
            _link_resolve_put(key, out)
            # 解析一次就记住「这条链接里是哪些文件」：缓存 10 分钟过期后，
            # 列表页仍能凭这条台账标出「已归档」，不用再回 TDLib 探查（用户 m04699）
            _link_index_put(link, files)
            return out
        message = "这条链接里没有视频（图片和文件不解析）"
    return {"ok": False, "link": link, "files": [], "message": message or "链接解析不到可下载的文件"}


_LINK_THUMB_BATCH_MAX = 24
# 一条链接最多回几张图：卡片缩略图区是 16:10，2x2 已经是可读上限，
# 更多的视频只在「解析」弹窗里列（用户 m02245）。
_LINK_THUMB_ITEMS_MAX = 4


def _link_thumb_item(cand: Dict[str, Any]) -> Dict[str, Any]:
    """候选文件 → 卡片九宫格里的一格（优先同源 /preview 真图，base64 兜底）。"""
    src = cand.get("thumbUrl") or cand.get("thumb") or ""
    return {
        "src": src,
        "fb": cand.get("thumb") or "",
        "filename": cand.get("filename") or "",
        "sizeText": cand.get("sizeText") or "",
    }


async def _resolve_link_thumbs(links, tg_id: Any = None,
                               limit: int = _LINK_THUMB_BATCH_MAX,
                               concurrency: int = 4,
                               timeout: float = 25.0) -> Dict[str, Any]:
    """一屏链接卡片的缩略图打包（前端一次请求拿整页画面）。

    链接消息本身没有视频帧：t.me 链接的 webPage 预览要么缺失、要么只有 40px
    minithumbnail，真图必须解析目标消息才有 thumbnailUniqueId。所以这里把整页
    链接一次性提交解析：并发 4、复用 _resolve_link_candidates 的 10 分钟缓存，
    返回 {link: {src, fb, items[], count, …}} —— 前端拿到后立刻铺到所有卡片，
    不必先点「解析」（用户 m02140）；items 是这条链接里的每个视频各一张，
    相册链接就在卡片里铺成九宫格（用户 m02245）。
    单条超时/失败只影响自己那条，不阻断整批；超时压到 25 秒，避免预取请求挂住。
    """
    clean: List[str] = []
    for item in links if isinstance(links, (list, tuple)) else []:
        u = str(item or "").strip()
        if u and u not in clean:
            clean.append(u)
    try:
        cap = max(1, int(limit))
    except (TypeError, ValueError):
        cap = _LINK_THUMB_BATCH_MAX
    clean = clean[:cap]
    if not clean:
        return {"ok": False, "thumbs": {}, "count": 0,
                "message": "没有可解析的链接"}

    sem = asyncio.Semaphore(max(1, int(concurrency or 1)))

    async def _one(u: str):
        async with sem:
            try:
                return await _resolve_link_candidates(u, tg_id=tg_id, timeout=timeout)
            except Exception as e:  # noqa: BLE001
                log.warning("link thumbs(%s) 失败: %s: %s", u, type(e).__name__, e)
                return {"ok": False, "link": u, "files": [], "message": ""}

    results = await asyncio.gather(*[_one(u) for u in clean])
    thumbs: Dict[str, Any] = {}
    hits = 0
    for link, res in zip(clean, results):
        files = (res or {}).get("files") or []
        if not files:
            continue
        items = [_link_thumb_item(f) for f in files[:_LINK_THUMB_ITEMS_MAX]]
        items = [it for it in items if it["src"]]
        if not items:
            continue
        hits += 1
        first = files[0]
        thumbs[link] = {
            # src/fb 保留单图口径（老前端/老缓存直接可用）；
            # items 是整组画面：一条链接含 2 条视频就回 2 张（用户 m02245）。
            "src": items[0]["src"],
            "fb": items[0]["fb"],
            "items": items,
            "count": len(files),
            "filename": first.get("filename") or "",
            "sizeText": first.get("sizeText") or "",
            "isVideo": bool(first.get("isVideo")),
        }
    # 解析完顺手把「归档了没有」一起带回去（用户 m04879）：列表页首屏渲染时
    # 台账里可能还没有这条链接（从没在本应用里解析过），卡片只能先当普通链接；
    # 这一轮解析刚把文件指纹写进 _LINK_INDEX，据此标出「已归档」，前端不用等
    # 用户再点一次「解析」才看到终态。
    archive: Dict[str, Any] = {}
    try:
        aidx = _archive_index_snapshot()
    except Exception:  # noqa: BLE001
        aidx = None
    for link in clean:
        try:
            st = _link_archive_state([link], aidx)
        except Exception as e:  # noqa: BLE001
            log.warning("link archive state(%s) 失败: %s", link, e)
            continue
        known = int(st.get("known") or 0)
        state = str(st.get("state") or "")
        if not known or state not in ("archived", "partial", "downloaded"):
            continue
        if state == "archived":
            label = ("%d 个已归档" % known) if known > 1 else "已归档"
        elif state == "partial":
            label = "部分已归档"
        else:
            label = "已下载"
        archive[link] = {
            "archived": state in ("archived", "downloaded"),
            "state": state,
            "known": known,
            "label": label,
            "filename": st.get("filename") or "",
            "remotePath": st.get("remotePath") or "",
            # 预取路径也要够撑起资产详情抽屉（用户 m05830）：
            # 首屏没渲染出这几个字段时，点卡片就是一片空白。
            "uid": st.get("uid") or "",
            "sizeText": st.get("sizeText") or "",
            "url": st.get("url") or "",
            "archivedAt": st.get("archivedAt") or "",
        }
    return {"ok": bool(thumbs), "thumbs": thumbs, "count": hits, "total": len(clean),
            "archive": archive,
            "message": "" if thumbs else "这几个链接暂时解析不到画面"}


async def _chat_sources(force: bool = False) -> List[Dict[str, Any]]:
    sources: List[Dict[str, Any]] = []
    try:
        telegrams = await BACKEND.list_telegrams(force=force)
    except Exception as e:  # noqa: BLE001
        log.warning("list_telegrams 失败: %s", e)
        return sources
    if not isinstance(telegrams, list):
        return sources

    async def _gather_chat(tg: Dict[str, Any]):
        tg_id = _pick(tg, "telegramId", "telegram_id", "id")
        if tg_id is None:
            return []
        try:
            chats = await BACKEND.list_chats(tg_id, force=force)
        except Exception as e:  # noqa: BLE001
            log.warning("list_chats(%s) 失败: %s", tg_id, e)
            return []
        out = []
        if isinstance(chats, list):
            for ch in chats:
                out.append({
                    "chatId": _pick(ch, "chatId", "chat_id", "id"),
                    "title": str(_pick(ch, "title", "name", "channel", "chatName", default="聊天")),
                    "telegramId": tg_id,
                })
        return out

    results = await asyncio.gather(*[_gather_chat(t) for t in telegrams])
    for group in results:
        sources.extend(group)
    return sources


async def chat_sources(force: bool = False) -> List[Dict[str, Any]]:
    key = int(time.time()) // 30
    if not force and CHAT_SOURCE_CACHE["key"] == key:
        return CHAT_SOURCE_CACHE["value"]
    value = await _chat_sources(force=force)
    CHAT_SOURCE_CACHE["key"] = key
    CHAT_SOURCE_CACHE["value"] = value
    return value


async def _browse_tree(force: bool = False, full: bool = False) -> List[Dict[str, Any]]:
    """构建账号→会话树。

    full=False（默认）：应用**黑名单隐藏** —— 用户在「管理会话」里关掉的会话
    从侧栏消失，其余全部照常显示；集合为空 = 显示全部。收藏永不被隐藏。
    （历史语义曾是白名单收窄：勾=留。用户实测后明确要求改为"关=隐藏"的
    直觉模型 —— 关掉谁谁就消失，不需要先勾其它会话。）
    full=True：返回**完整**列表，不做隐藏。供「管理会话」面板列候选使用。
    """
    _browse_pins_ensure_loaded()
    tree: List[Dict[str, Any]] = []
    try:
        telegrams = await BACKEND.list_telegrams(force=force)
    except Exception as e:  # noqa: BLE001
        log.warning("browse tree: list_telegrams 失败: %s", e)
        return tree
    if not isinstance(telegrams, list):
        return tree
    # 黑名单隐藏：集合里的是【被隐藏】的会话（收藏不会进集合）。空集 = 全显示。
    # full=True 时跳过（管理面板要列全部候选）。
    hidden = _BROWSE_PINS
    filtering = bool(hidden) and not full
    for tg in telegrams:
        tg_id = _pick(tg, "telegramId", "telegram_id", "id")
        if tg_id is None:
            continue
        try:
            chats = await BACKEND.list_chats(tg_id, force=force)
        except Exception as e:  # noqa: BLE001
            log.warning("browse tree: list_chats(%s) 失败: %s", tg_id, e)
            chats = []
        items: List[Dict[str, Any]] = []
        if isinstance(chats, list):
            for ch in chats:
                cid = _pick(ch, "chatId", "chat_id", "id")
                if cid is None:
                    continue
                saved = str(cid) == str(tg_id)
                # 黑名单：命中即隐藏；收藏是硬性标准项，永不隐藏
                if filtering and not saved and str(cid) in hidden:
                    continue
                title = str(_pick(ch, "title", "name", "channel", "chatName", default="聊天"))
                items.append({
                    "chatId": cid,
                    "title": "收藏 (Saved Messages)" if saved else title,
                    "saved": saved,
                })
        # 排序：收藏恒第 1（硬性标准），其余保持后端返回顺序
        items.sort(key=lambda c: 0 if c["saved"] else 1)
        tree.append({
            "telegramId": tg_id,
            "name": (str(_pick(tg, "name", "username", "phone", default="TG 账号")).strip() or "TG 账号"),
            "chats": items,
        })
    return tree


def _browse_rows(files: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    rows: List[Dict[str, Any]] = []
    # 一次性归档索引：下面逐条记录都要查归档表，逐个全表扫描在归档量大时是主要开销
    _ai = _archive_index_snapshot()
    for rec in files:
        try:
            date_str = ""
            d = rec.get("date")
            if d:
                date_str = time.strftime("%Y-%m-%d %H:%M", time.localtime(int(d)))
        except (TypeError, ValueError):
            date_str = ""
        extra = rec.get("extra") if isinstance(rec.get("extra"), dict) else {}
        dur = extra.get("duration")
        dur_str = ""
        if isinstance(dur, int) and dur > 0:
            dur_str = f"{dur // 3600}:{dur % 3600 // 60:02d}:{dur % 60:02d}"
        name = _human_name(rec)
        ext = name.rsplit(".", 1)[-1][:4] if "." in name else "file"
        uid_str = str(rec.get("uniqueId") or "")
        arch_job = _ai.registry_lookup(uid_str, name, rec.get("size"))
        is_archived = bool(arch_job and arch_job.get("state") == "done")
        is_archiving = bool(arch_job and arch_job.get("state") in ("queued", "uploading"))
        cloud_path = str(arch_job.get("remote_path") or "") if arch_job else ""
        cloud_drive = (cloud_path.strip("/").split("/")[0] if "/" in cloud_path.strip("/") else "默认网盘") if cloud_path else ""
        # 用户 m03284：云端改名后浏览卡片的名字要跟着走。
        # _human_name 只看 Telegram 侧（备注 / 原始文件名 / caption），拿不到云端新名；
        # 归档记录的 filename 由 POST /library/cloud/rename 回写，所以已归档行以它为准。
        # 云端路径末段才是"云端现在叫什么"的唯一权威事实：改名接口即便因为
        # 归档记录 filename 与云端 basename 不一致而不回写 filename，这里也不会
        # 显示旧名（用户 m03284 要的就是"改名后浏览下载同步到 openlist"）。
        cloud_name = posixpath.basename(cloud_path) if cloud_path else ""
        if is_archived:
            _cloud_shown = cloud_name or str(arch_job.get("filename") or "").strip()
            if _cloud_shown:
                name = _cloud_shown
                ext = _cloud_shown.rsplit(".", 1)[-1][:4] if "." in _cloud_shown else ext
        openlist_url = _openlist_direct_url(cloud_path) if cloud_path else ""
        arch_ts = (arch_job.get("archived_at") or arch_job.get("created_at") or 0.0) if arch_job else 0.0
        archived_date = _fmt_time(arch_ts) if arch_ts else ""
        is_downloaded = (str(rec.get("downloadStatus") or "").lower() == "completed")
        local_path = str(rec.get("localPath") or "")

        rows.append({
            "fileId": rec.get("id"),
            "messageId": rec.get("messageId"),
            "chatId": rec.get("chatId"),
            "telegramId": rec.get("telegramId"),
            "uniqueId": uid_str,
            "name": name,
            "ext": ext.upper(),
            "size_str": _fmt_size(rec.get("size")),
            "date_str": date_str,
            "type": str(rec.get("type") or "unknown"),
            "type_label": _BROWSE_TYPE_LABELS.get(str(rec.get("type") or ""), "文件"),
            "thumb": str(rec.get("thumbnail") or ""),
            "thumb_uid": str(rec.get("thumbnailUniqueId") or ""),
            "dl": str(rec.get("downloadStatus") or "idle"),
            "tr": str(rec.get("transferStatus") or "idle"),
            "dur_str": dur_str,
            "is_archived": is_archived,
            "is_archiving": is_archiving,
            "cloud_path": cloud_path,
            "cloud_drive": cloud_drive,
            "cloud_name": cloud_name,
            "openlist_url": openlist_url,
            "archived_date": archived_date,
            "is_downloaded": is_downloaded,
            "local_path": local_path,
        })
    return rows


async def _browse_files(tg_id: Any, chat_id: Any, type_: str = "media",
                        cursor: int = 0, limit: int = 30, hide_archived: bool = False) -> tuple:
    if not tg_id or not chat_id:
        return [], 0, 0, {"collapsed": 0, "loaded": 0}
    if type_ not in {t for t, _ in _BROWSE_TYPES}:
        type_ = "media"
    # 「链接」不是文件类型：产品端没有对应记录，必须改走 TDLib 消息历史。
    # 归档状态在 _browse_links 里靠 .link_files.json 台账单独查（链接卡没有
    # uniqueId，这里建的文件索引快照对链接页用不上），所以提前分派。
    if type_ == "link":
        return await _browse_links(tg_id, chat_id, cursor, limit, hide_archived)
    # 一次性归档索引：补页循环里逐文件查归档表（hide_archived 时）
    _ai = _archive_index_snapshot()
    params: Dict[str, Any] = {"type": type_, "limit": limit}
    if cursor:
        params["fromMessageId"] = cursor
    state = _browse_seen_state(_browse_seen_key(tg_id, chat_id, type_))
    # 过滤规则（用户要求，两次迭代）：
    # 1. 图片在浏览页全站屏蔽（包括「全部」分类，收藏里只见视频）；
    # 2. hide_archived 再滤掉已归档件。
    # 历史缺陷：后端每页 limit=30 条原始记录，过滤后可能只剩 0~1 条 ——
    # 表现为「一页只有一张卡，要狂点加载更多才能凑满一屏」。
    # 修复：过滤后数量不足一屏（< limit 的 60%）时，自动连续回源后端
    # 下一页补足，直到凑够 limit 条或后端没有更多（游标不再前进）。
    # 上限 8 轮防后端异常时死循环。
    _is_video = lambda f: (str(f.get("type") or "").lower() == "video"
                           or str(f.get("mimeType") or "").lower().startswith("video/"))
    collected: List[Dict[str, Any]] = []
    seen_uids: set = set()
    cur = cursor
    next_cursor = 0
    min_fill = max(1, int(limit * 0.6))
    for _round in range(8):
        params: Dict[str, Any] = {"type": type_, "limit": limit}
        if cur:
            params["fromMessageId"] = cur
        try:
            tg = BACKEND._safe_id(tg_id)
            ch = BACKEND._safe_id(chat_id)
            cache_key = f"browse_files:{tg}:{ch}:{type_}:{limit}:{cur}"
            raw = await BACKEND._cached(
                cache_key,
                lambda _p=dict(params): BACKEND._request("GET", f"/telegram/{tg}/chat/{ch}/files", params=_p),
                ttl=60.0,
            )
        except Exception as e:  # noqa: BLE001
            log.warning("browse files(%s,%s) 失败: %s", tg_id, chat_id, e)
            break
        page = BACKEND._unwrap_files(raw)
        if not page and _round == 0:
            return [], 0, 0, {"collapsed": 0, "loaded": 0}
        if isinstance(raw, dict):
            try:
                next_cursor = int(raw.get("nextFromMessageId") or 0)
            except (TypeError, ValueError):
                next_cursor = 0
        if next_cursor and next_cursor == cur:
            next_cursor = 0
        page = _browse_dedup_page(state, page, cur)
        for f in page:
            uid = str(f.get("uniqueId") or "")
            if uid and uid in seen_uids:
                continue
            if uid:
                seen_uids.add(uid)
            if not _is_video(f):
                continue
            if hide_archived and _ai.registry_lookup(str(f.get("uniqueId") or ""), _human_name(f), f.get("size")):
                continue
            collected.append(f)
        # 凑够一屏（>= limit 的 60%），或后端没有更多（游标不前进/空页）→ 停止补页
        if len(collected) >= min_fill or not next_cursor or not page:
            break
        cur = next_cursor
    files = collected
    # 「已列 N / 共 M」口径：过滤后前端实际可见数（后端 count 是未过滤总数）
    count = len(files)
    return _browse_rows(files), count, next_cursor, {"collapsed": state["collapsed"], "loaded": state["loaded"]}


async def prewarm_browse_cache() -> None:
    """后台静默预热默认会话（收藏）浏览缓存，使首次点击 /browse 即达毫秒级响应。"""
    while True:
        try:
            tree = await _browse_tree()
            if tree and tree[0].get("chats"):
                tg = str(tree[0]["telegramId"])
                ch = str(tree[0]["chats"][0]["chatId"])
                for t in ("media", "link"):
                    await _browse_files(tg, ch, t, 0, hide_archived=False)
        except asyncio.CancelledError:
            break
        except Exception:  # noqa: BLE001
            pass
        try:
            await asyncio.sleep(45.0)
        except asyncio.CancelledError:
            break