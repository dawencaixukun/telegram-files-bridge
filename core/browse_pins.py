# -*- coding: utf-8 -*-
"""
core/browse_pins.py — 「管理会话」显示开关的白名单集合（单源）
============================================================
集合里存的是【显式打开】的会话 chatId 字符串：开关开 = 显示 = 缓存，
开关关 = 隐藏 = 不缓存（用户拍板：缓存白名单共用显示开关）。
不在集合 = 关 —— 新关注的频道/新会话默认不开启、不进侧栏、不缓存，
手动打开才显示+回填。收藏（chatId == telegramId）永不隐藏、永不进集合。

放在 core 层的原因：services/browse_service（侧栏过滤）与
core/kurigram_backend（回填/增量索引白名单）都要读同一份集合，
若 kurigram 反向 import services 会与 browse_service→core.backend
形成循环导入。两边都只依赖本模块，进程内集合与落盘文件同源。

chatId 格式：TDLib 与 Pyrogram/Kurigram 对超级群/频道都用 -100 前缀、
基本群负数、用户正数、收藏 = 账号 id 本身，两边字符串形式一致；
入库前统一 str(int(...)) 规范化，挡住 "+123"/"0123" 之类写法差异。

旧模型迁移（黑名单 → 白名单）：
旧文件 {"pins": [被隐藏的 chatId]}。白名单 = 当时会话全集 − 黑名单，
但全集只有拿到完整 dialog/会话列表时才知道，所以迁移是惰性的：
ensure_migrated(universe) 首次被完整全集调用时一次性翻转并落盘 v2
{"version": 2, "shown": [...]}，幂等、只跑一次。迁移完成前按旧黑名单
语义判定（不在黑名单 = 显示），保证当前开着的会话不被误关；迁移窗口
内手动开关的操作记在 pending 里，翻转时一并生效。
全集不完整的取舍：全集里缺失的会话翻转后默认关（可手动打开），
缺失的隐藏会话保持关（正确）；为降低误关概率，触发方只在完整列表
（dialog 刷新成功 / 全部账号 list_chats 成功）时调用。
"""
import json
import os
from typing import Any, Iterable, List, Set

from core import config as _config
from core.logging import log

_BROWSE_PIN_FILE = ".browse_pins.json"
# 集合对象永不重绑定（只原地增删）：持有引用的调用方看到活集合。
_BROWSE_PINS: Set[str] = set()          # 白名单：显式打开的会话
_LEGACY_HIDDEN: Set[str] = set()        # 迁移前的旧黑名单
_PENDING_SHOWN: Set[str] = set()        # 迁移窗口内手动打开的会话
_MIGRATED = False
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
    from core import paths
    new = paths.state(_BROWSE_PIN_FILE)
    old = os.path.join(_config.APP_ROOT_DIR, _BROWSE_PIN_FILE)
    if not os.path.exists(new) and os.path.isfile(old) \
            and not os.path.islink(old):
        paths.migrate(_config.APP_ROOT_DIR)
    return new


def _browse_pins_ensure_loaded() -> None:
    """首次访问时懒加载（不在导入期，避免多条状态加载路径）。"""
    global _BROWSE_PINS_LOADED
    if not _BROWSE_PINS_LOADED:
        _BROWSE_PINS_LOADED = True
        _browse_pins_load()


def _browse_pins_load() -> None:
    """从磁盘恢复白名单/旧黑名单。文件缺失或损坏都不应影响页面。

    缺失/损坏按旧模型空黑名单处理（全部显示），等首次拿到完整全集
    再翻转为白名单 —— 老用户没关过任何会话时不会被一夜全关。
    """
    global _MIGRATED
    try:
        with open(_browse_pin_path(), "r", encoding="utf-8") as f:
            data = json.load(f)
    except FileNotFoundError:
        return
    except Exception as e:  # noqa: BLE001
        log.warning("侧栏会话开关恢复失败: %s", e)
        return
    if isinstance(data, dict) and data.get("version") == 2:
        raw = data.get("shown")
        ids = {normalize_chat_id(x) for x in raw} if isinstance(raw, list) else set()
        _BROWSE_PINS.clear()
        _BROWSE_PINS.update(x for x in ids if x)
        _MIGRATED = True
        log.info("已恢复侧栏显示会话（白名单）: %d 个", len(_BROWSE_PINS))
        return
    raw = data.get("pins") if isinstance(data, dict) else data
    ids = {normalize_chat_id(x) for x in raw} if isinstance(raw, list) else set()
    _LEGACY_HIDDEN.clear()
    _LEGACY_HIDDEN.update(x for x in ids if x)
    if isinstance(data, dict):
        pend = data.get("pending_shown")
        pids = {normalize_chat_id(x) for x in pend} if isinstance(pend, list) else set()
        _PENDING_SHOWN.clear()
        _PENDING_SHOWN.update(x for x in pids if x)
    log.info("侧栏会话开关为旧黑名单模型（隐藏 %d 个），待完整会话列表触发迁移",
             len(_LEGACY_HIDDEN))


def _browse_pins_save() -> None:
    path = _browse_pin_path()
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        if _MIGRATED:
            payload_obj = {"version": 2, "shown": sorted(_BROWSE_PINS)}
        else:
            # 迁移前保持旧格式落盘，降级旧代码也能读。
            payload_obj = {"pins": sorted(_LEGACY_HIDDEN),
                           "pending_shown": sorted(_PENDING_SHOWN)}
        payload = json.dumps(payload_obj, ensure_ascii=False).encode("utf-8")
        # tmp + os.replace 原子写：崩溃不留截断 JSON。
        tmp = f"{path}.tmp.{os.getpid()}"
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        try:
            os.write(fd, payload)
        finally:
            os.close(fd)
        os.replace(tmp, path)
    except Exception as e:  # noqa: BLE001
        log.warning("侧栏会话开关持久化失败: %s", e)


def ensure_migrated(universe: Iterable[Any]) -> bool:
    """首次拿到完整会话全集时把旧黑名单翻转为白名单。幂等。

    shown = 全集 − 旧黑名单 + 迁移窗口内手动打开的。返回是否刚完成迁移。
    全集为空不迁移（还没登录/列表没拉到，不能把全部会话误关）。
    """
    global _MIGRATED
    _browse_pins_ensure_loaded()
    if _MIGRATED:
        return False
    ids = {normalize_chat_id(x) for x in universe or []}
    ids.discard("")
    if not ids:
        return False
    shown = (ids - _LEGACY_HIDDEN) | _PENDING_SHOWN
    _BROWSE_PINS.clear()
    _BROWSE_PINS.update(shown)
    _MIGRATED = True
    _browse_pins_save()
    log.info("侧栏会话开关迁移完成（黑名单→白名单）：全集 %d，开启 %d，关闭 %d；"
             "此后新会话默认不开启", len(ids), len(shown),
             len(ids - shown))
    return True


def is_migrated() -> bool:
    _browse_pins_ensure_loaded()
    return _MIGRATED


def _browse_pins_all() -> List[str]:
    """当前显式打开的会话（白名单）。迁移前返回迁移窗口内手动打开的。"""
    _browse_pins_ensure_loaded()
    return sorted(_BROWSE_PINS if _MIGRATED else _PENDING_SHOWN)


def shown_chat_ids() -> Set[str]:
    _browse_pins_ensure_loaded()
    return set(_BROWSE_PINS if _MIGRATED else _PENDING_SHOWN)


def hidden_chat_ids() -> Set[str]:
    """旧黑名单副本（仅迁移前有意义；迁移后隐藏集合 = 全集 − 白名单，
    无全集不可枚举，返回空集）。"""
    _browse_pins_ensure_loaded()
    return set() if _MIGRATED else set(_LEGACY_HIDDEN)


def hidden_among(universe: Iterable[Any],
                 telegram_ids: Iterable[Any] = ()) -> List[str]:
    """全集里当前关着的会话列表（管理面板开关状态用）。收藏不算隐藏。"""
    saved = {normalize_chat_id(x) for x in telegram_ids or []}
    out = []
    for x in universe or []:
        cid = normalize_chat_id(x)
        if cid and cid not in saved and is_chat_hidden(cid):
            out.append(cid)
    return sorted(set(out))


def is_chat_hidden(chat_id: Any, telegram_id: Any = None) -> bool:
    """该会话是否关着（=不显示、不缓存）。收藏永不隐藏。

    迁移后：不在白名单 = 关（新会话默认关）。迁移前：旧黑名单语义。
    """
    cid = normalize_chat_id(chat_id)
    if not cid:
        return False
    if telegram_id is not None and cid == normalize_chat_id(telegram_id):
        return False
    _browse_pins_ensure_loaded()
    if _MIGRATED:
        return cid not in _BROWSE_PINS
    return cid in _LEGACY_HIDDEN and cid not in _PENDING_SHOWN


def _apply_one(cid: str, pinned: bool) -> bool:
    """应用单个开关，返回显示态是否实际变化。"""
    before = not is_chat_hidden(cid)
    if _MIGRATED:
        if pinned:
            _BROWSE_PINS.add(cid)
        else:
            _BROWSE_PINS.discard(cid)
    else:
        if pinned:
            _LEGACY_HIDDEN.discard(cid)
            _PENDING_SHOWN.add(cid)
        else:
            _LEGACY_HIDDEN.add(cid)
            _PENDING_SHOWN.discard(cid)
    return before != pinned


def _browse_pins_clear() -> int:
    """显示全部（需全集，见 _browse_pins_clear_ids）。"""
    return len(_browse_pins_clear_ids())


def _browse_pins_clear_ids(universe: Iterable[Any] = None) -> List[str]:
    """显示全部会话，返回新打开的 chatId 列表（供缓存回填触发）。

    白名单模型下「全部」必须以全集为准；迁移前顺带完成迁移。
    无全集时迁移前可清旧黑名单（等价全部显示），迁移后无从枚举返回 []。
    """
    _browse_pins_ensure_loaded()
    ids = [normalize_chat_id(x) for x in universe or []]
    ids = [c for c in ids if c]
    if ids:
        ensure_migrated(ids)
        changed = [cid for cid in ids if _apply_one(cid, True)]
        if changed:
            _browse_pins_save()
            log.info("已显示全部会话: 新打开 %d 个", len(changed))
        return changed
    if not _MIGRATED and _LEGACY_HIDDEN:
        removed = sorted(_LEGACY_HIDDEN)
        _LEGACY_HIDDEN.clear()
        _browse_pins_save()
        log.info("已清空旧黑名单（全部显示）: %d 个", len(removed))
        return removed
    return []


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
    changed = [cid for cid in ids if _apply_one(cid, pinned)]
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
    _apply_one(cid, pinned)
    _browse_pins_save()
    return not is_chat_hidden(cid)
