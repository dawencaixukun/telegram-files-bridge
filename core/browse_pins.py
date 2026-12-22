# -*- coding: utf-8 -*-
"""
core/browse_pins.py — 「管理会话」显示开关的隐藏集合（单源）
============================================================
集合里存的是【被隐藏】会话的 chatId 字符串：开关关 = 隐藏 = 不缓存，
开关开 = 显示 = 缓存（用户拍板：缓存白名单共用显示开关）。
集合为空 = 显示全部；收藏（chatId == telegramId）永不隐藏、永不进集合。

放在 core 层的原因：services/browse_service（侧栏过滤）与
core/kurigram_backend（回填/增量索引白名单）都要读同一份集合，
若 kurigram 反向 import services 会与 browse_service→core.backend
形成循环导入。两边都只依赖本模块，进程内集合与落盘文件同源。

chatId 格式：TDLib 与 Pyrogram/Kurigram 对超级群/频道都用 -100 前缀、
基本群负数、用户正数、收藏 = 账号 id 本身，两边字符串形式一致；
入库前统一 str(int(...)) 规范化，挡住 "+123"/"0123" 之类写法差异。
"""
import json
import os
from typing import Any, Iterable, List, Set

from core import config as _config
from core.logging import log

_BROWSE_PIN_FILE = ".browse_pins.json"
# 集合对象永不重绑定（只原地增删）：browse_service 等持有引用的
# 调用方看到的永远是同一份活集合。
_BROWSE_PINS: Set[str] = set()
_BROWSE_PINS_LOADED = False


def normalize_chat_id(chat_id: Any) -> str:
    """chatId → 规范字符串；非数字原样 strip 返回（不误伤未知格式）。"""
    s = str(chat_id or "").strip()
    if not s:
        return ""
    try:
        return str(int(s))
    except ValueError:
        return s


def _browse_pin_path() -> str:
    # 每次按当前 APP_ROOT_DIR 解析：测试会切 TG_DATA_DIR，不能模块加载时固化。
    return os.path.join(_config.APP_ROOT_DIR, _BROWSE_PIN_FILE)


def _browse_pins_ensure_loaded() -> None:
    """首次访问时懒加载（不在导入期，避免多条状态加载路径）。"""
    global _BROWSE_PINS_LOADED
    if not _BROWSE_PINS_LOADED:
        _BROWSE_PINS_LOADED = True
        _browse_pins_load()


def _browse_pins_load() -> None:
    """从磁盘恢复隐藏集合。文件缺失或损坏都不应影响页面。"""
    try:
        with open(_browse_pin_path(), "r", encoding="utf-8") as f:
            data = json.load(f)
        raw = data.get("pins") if isinstance(data, dict) else data
        ids = {normalize_chat_id(x) for x in raw} if isinstance(raw, list) else set()
        _BROWSE_PINS.clear()
        _BROWSE_PINS.update(x for x in ids if x)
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
        payload = json.dumps({"pins": sorted(_BROWSE_PINS)},
                             ensure_ascii=False).encode("utf-8")
        # tmp + os.replace 原子写：崩溃不留截断 JSON。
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


def hidden_chat_ids() -> Set[str]:
    """当前隐藏集合的副本（缓存白名单判据：不在集合 = 显示 = 缓存）。"""
    _browse_pins_ensure_loaded()
    return set(_BROWSE_PINS)


def is_chat_hidden(chat_id: Any, telegram_id: Any = None) -> bool:
    """该会话是否被隐藏（=不缓存）。收藏永不隐藏。"""
    cid = normalize_chat_id(chat_id)
    if not cid:
        return False
    if telegram_id is not None and cid == normalize_chat_id(telegram_id):
        return False
    _browse_pins_ensure_loaded()
    return cid in _BROWSE_PINS


def _browse_pins_clear() -> int:
    """一键清空全部隐藏。返回被清除的条数。"""
    return len(_browse_pins_clear_ids())


def _browse_pins_clear_ids() -> List[str]:
    """一键清空，返回被恢复显示的 chatId 列表（供缓存回填触发）。"""
    _browse_pins_ensure_loaded()
    ids = sorted(_BROWSE_PINS)
    if ids:
        _BROWSE_PINS.clear()
        _browse_pins_save()
        log.info("已一键清空侧栏置顶会话: %d 个", len(ids))
    return ids


def _browse_pins_apply_many(chat_ids: Any, pinned: bool) -> int:
    """批量设置显示态。返回实际变更条数。pinned=True 显示，False 隐藏。"""
    return len(_browse_pins_apply_many_ids(chat_ids, pinned))


def _browse_pins_apply_many_ids(chat_ids: Any, pinned: bool) -> List[str]:
    """批量设置显示态，返回实际变更的 chatId 列表。"""
    _browse_pins_ensure_loaded()
    # 必须显式拒绝字符串：迭代 str 会逐字符产出假会话 ID。
    if not isinstance(chat_ids, (list, tuple, set)):
        return []
    ids = [normalize_chat_id(c) for c in chat_ids]
    ids = [c for c in ids if c]
    changed: List[str] = []
    for cid in ids:
        if pinned:
            if cid in _BROWSE_PINS:
                _BROWSE_PINS.discard(cid)
                changed.append(cid)
        else:
            if cid not in _BROWSE_PINS:
                _BROWSE_PINS.add(cid)
                changed.append(cid)
    if changed:
        _browse_pins_save()
        log.info("批量%s侧栏会话: %d 个", "显示" if pinned else "隐藏",
                 len(changed))
    return changed


def _browse_pin_apply(chat_id: Any, pinned: bool) -> bool:
    """设置单个会话显示态。返回操作后该会话是否在侧栏显示。"""
    _browse_pins_ensure_loaded()
    cid = normalize_chat_id(chat_id)
    if not cid:
        return False
    if pinned:
        _BROWSE_PINS.discard(cid)
    else:
        _BROWSE_PINS.add(cid)
    _browse_pins_save()
    return cid not in _BROWSE_PINS
