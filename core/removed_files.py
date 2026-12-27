# -*- coding: utf-8 -*-
"""
core/removed_files.py — pm-005：「从 tgb 移除」忽略名单
=========================================================
浏览下载页的「从 tgb 移除」把一条视频从 tgb 列表里拿掉：以后不显示、
不再自动归档。**不动 TG 原消息、不动 OpenList 云端那份**。

设计口径（PM/Planner/Alma 定稿）：
1. **稳定键**：`<telegramId>:<chatId>:<messageId>`，不是列表行号/索引 ——
   搜索或排序后移除也不会误删下一条。没有 messageId 时退回 `uid:<uniqueId>`。
2. **原子写**：和 `.ui_config.json` 一样落 `state/`（写到临时文件再 rename），
   重启不丢。
3. **失败就整笔不生效**：调用方（路由层）先删本地缓存文件，删失败就**不写入**
   名单 —— 不允许出现「已进名单但文件还在」的半状态。
4. **撤销**：从名单删掉即可 —— 又回到列表、恢复自动归档资格，但**不自动重新
   下载**（本地文件已经删了不会回来），已归档的也不会触发重复上传。
5. 日志只带 message id / 键，不带片名、路径、file_id、token、OpenList 链接。
"""
import os
import time
from typing import Any, Dict, List, Optional

from core import paths
from core.logging import log
from core.state_io import load_json, save_json

_REMOVED_FILE = paths.state(".removed_files.json")
# key -> {key, tg, chat, msg, uid, removed_at}
_REMOVED: Dict[str, Dict[str, Any]] = {}
_loaded = False
_MAX_ENTRIES = 5000


def _key_of(tg: Any, chat: Any, msg: Any, uid: Any = "") -> str:
    """稳定键：优先 频道+消息 id，缺 messageId 时退回文件 uid。"""
    tgs, chs, ms = str(tg or "").strip(), str(chat or "").strip(), str(msg or "").strip()
    if tgs and chs and ms and ms != "0":
        return "%s:%s:%s" % (tgs, chs, ms)
    u = str(uid or "").strip()
    return ("uid:%s" % u) if u else ""


def _load() -> None:
    global _loaded
    if _loaded:
        return
    _loaded = True
    try:
        raw = load_json(_REMOVED_FILE)
        if isinstance(raw, dict):
            items = raw.get("items")
            if isinstance(items, dict):
                _REMOVED.update(
                    {str(k): dict(v) for k, v in items.items()
                     if isinstance(v, dict)})
                return
    except Exception as e:  # noqa: BLE001
        log.warning("读取 .removed_files.json 异常，按空忽略名单处理: %s",
                    type(e).__name__)
    _REMOVED.clear()


def _save() -> bool:
    """原子写；写失败返回 False（调用方据此回滚，不留下半状态）。"""
    try:
        save_json(_REMOVED_FILE, {"items": _REMOVED}, indent=2)
        return True
    except Exception as e:  # noqa: BLE001
        log.warning("保存 .removed_files.json 异常: %s", type(e).__name__)
        return False


def removed_key(tg: Any, chat: Any, msg: Any, uid: Any = "") -> str:
    return _key_of(tg, chat, msg, uid)


def is_removed(tg: Any, chat: Any, msg: Any, uid: Any = "") -> bool:
    """这条是否已在忽略名单里（浏览列表/自动归档都查它）。

    先按稳定键（频道:会话:消息 id）查；查不到再退回 uniqueId —— 同一条
    文件的转发副本 / 从任务列表来的记录只有 uid，也要能拦住。
    """
    _load()
    key = _key_of(tg, chat, msg, uid)
    if key and key in _REMOVED:
        return True
    u = str(uid or "").strip()
    if not u:
        return False
    if ("uid:%s" % u) in _REMOVED:
        return True
    return u in removed_uid_set()


def removed_uid_set() -> set:
    """当前忽略名单里出现过的 uniqueId 集合（自动归档扫描按它跳过）。"""
    _load()
    out = set()
    for k, v in _REMOVED.items():
        if k.startswith("uid:"):
            out.add(k[4:])
        u = str(v.get("uid") or "").strip()
        if u:
            out.add(u)
    return out


def add_removed(tg: Any, chat: Any, msg: Any, uid: Any = "",
                name: Any = "") -> Optional[str]:
    """加进忽略名单；返回写入的键（写不进去返回 None）。

    name 只是给「已移除 N 条」popover 显示的片名（可选）。它只留在本机
    state/ 里、只在管理员自己的页面上回显，**不进日志**。
    """
    _load()
    key = _key_of(tg, chat, msg, uid)
    if not key:
        return None
    if len(_REMOVED) >= _MAX_ENTRIES and key not in _REMOVED:
        _REMOVED.pop(next(iter(_REMOVED)), None)
    _REMOVED[key] = {"key": key, "tg": str(tg or ""), "chat": str(chat or ""),
                     "msg": str(msg or ""), "uid": str(uid or ""),
                     "name": str(name or "")[:300],
                     "removed_at": round(time.time(), 3)}
    if not _save():
        # 写盘失败：撤销内存改动，让路由层按「整笔不生效」回滚
        _REMOVED.pop(key, None)
        return None
    return key


def drop_removed(key: str) -> bool:
    """从忽略名单移除（撤销）。写盘失败返回 False。"""
    _load()
    k = str(key or "")
    if not k or k not in _REMOVED:
        return False
    old = _REMOVED.pop(k)
    if not _save():
        _REMOVED[k] = old
        return False
    return True


def removed_items() -> List[Dict[str, Any]]:
    """忽略名单条目（最新在前，供「已移除 N 条」popover 渲染）。"""
    _load()
    rows = [dict(v) for v in _REMOVED.values()]
    rows.sort(key=lambda r: float(r.get("removed_at") or 0), reverse=True)
    return rows


def removed_count() -> int:
    _load()
    return len(_REMOVED)


def reset_cache() -> None:
    """测试用：清空内存缓存并强制下次重读磁盘。"""
    global _loaded
    _REMOVED.clear()
    _loaded = False
