# -*- coding: utf-8 -*-
"""services/storage_provider.py — 存储抽象层与稳定 ID 索引

要解决的问题（线上实测）：按「网盘里的绝对路径」找文件，改名/移动之后就对不上。
表现是云端归档页约三成卡片缩略图空白 —— 文件明明在网盘里躺着，只是路径漂了。

这里把两件事分开：

1. **稳定 ID**。unique_id 一入库就固定，之后改什么名、挪到哪个目录都不变。
   索引记 uid -> {path, name, size, thumb, driver, seen}，落盘到 app-data，
   重启不丢（旧方案 _CLOUD_VERIFY_CACHE 是内存态 90s TTL，重启即空，还得靠
   启动预热补，补完的窗口期里页面又是一片空白）。
2. **provider 契约**。把「探活 / 定位 / 读 / 取缩略图 / 删 / 移」收成一个接口。
   目前只有 OpenList 一个实现（本地文件不走这里，由 /m/download 直接流式返回）；
   调用方从此不再直接碰 _OPENLIST 全局字典，将来接第二个存储源不用全局改造。

路径（path）降级为「最后一次已知位置」的提示字段：查得到就用，查不到就当提示，
不再是唯一真相。
"""

from __future__ import annotations

import json
import logging
import os
import time
from typing import Any, Dict, List, Optional, Protocol

from core.config import APP_ROOT_DIR
from core import paths

log = logging.getLogger("bridge.storage")

__all__ = [
    "StorageProvider", "StorageIndex", "storage_index",
    "OpenListProvider", "get_provider", "providers",
]

_INDEX_FILE = paths.cache("storage_index.json")
_INDEX_SAVE_INTERVAL = 5.0   # 秒；索引是热路径，写盘要节流


class StorageIndex:
    """uid -> 最后已知位置 的持久索引。同目录下多份快照都归到这里。"""

    def __init__(self, path: str = _INDEX_FILE) -> None:
        self._path = path
        self._rows: Dict[str, Dict[str, Any]] = {}
        self._loaded = False
        self._dirty = 0
        self._last_save = 0.0

    # ---------- 持久化 ----------

    def load(self) -> None:
        if self._loaded:
            return
        self._loaded = True
        try:
            with open(self._path, "r", encoding="utf-8") as fh:
                raw = json.load(fh)
            rows = raw.get("by_uid") if isinstance(raw, dict) else None
            if isinstance(rows, dict):
                self._rows = {k: v for k, v in rows.items() if isinstance(v, dict)}
            log.info("存储索引已载入：%d 条", len(self._rows))
        except FileNotFoundError:
            return
        except Exception as e:  # noqa: BLE001
            log.warning("存储索引读取失败（按空表继续）: %s", e)

    def save(self, force: bool = False) -> None:
        now = time.time()
        if not force and (now - self._last_save) < _INDEX_SAVE_INTERVAL:
            self._dirty += 1
            return
        self._last_save = now
        self._dirty = 0
        try:
            parent = os.path.dirname(self._path)
            if parent:
                os.makedirs(parent, exist_ok=True)
            payload = json.dumps({"version": 1, "by_uid": self._rows},
                                 ensure_ascii=False).encode("utf-8")
            tmp = self._path + ".tmp"
            with open(tmp, "wb") as fh:
                fh.write(payload)
            os.replace(tmp, self._path)
        except Exception as e:  # noqa: BLE001
            log.warning("存储索引写入失败: %s", e)

    # ---------- 记账 ----------

    def remember(self, uid: str, path: str = "", **meta: Any) -> Optional[Dict[str, Any]]:
        """登记一次「我在这儿看到它了」。路径变了会覆盖旧路径并保留改名历史条数。"""
        key = str(uid or "").strip()
        if not key:
            return None
        self.load()
        now = time.time()
        row = self._rows.get(key) or {"uid": key, "first_seen": now, "moves": 0}
        new_path = str(path or "").strip()
        if new_path and new_path != str(row.get("path") or ""):
            if row.get("path"):
                row["moves"] = int(row.get("moves") or 0) + 1
                row["prev_path"] = row.get("path")
            row["path"] = new_path
        for k, v in meta.items():
            if v not in (None, ""):
                row[k] = v
        row["seen"] = now
        self._rows[key] = row
        self.save()
        return row

    def get(self, uid: str) -> Optional[Dict[str, Any]]:
        self.load()
        row = self._rows.get(str(uid or ""))
        return dict(row) if row else None

    def path_of(self, uid: str) -> str:
        row = self.get(uid)
        return str(row.get("path") or "") if row else ""

    def thumb_of(self, uid: str) -> str:
        row = self.get(uid)
        return str(row.get("thumb") or "") if row else ""

    def snapshot(self, limit: int = 100) -> List[Dict[str, Any]]:
        """按最近出现时间倒序的索引快照（运维视图用）。"""
        self.load()
        rows = [dict(v) for v in self._rows.values()]
        rows.sort(key=lambda v: float(v.get("seen") or 0), reverse=True)
        return rows[:max(1, int(limit))]

    def stats(self) -> Dict[str, Any]:
        self.load()
        moved = sum(1 for r in self._rows.values() if int(r.get("moves") or 0) > 0)
        with_thumb = sum(1 for r in self._rows.values() if r.get("thumb"))
        return {"entries": len(self._rows), "moved": moved,
                "withThumb": with_thumb, "dirty": self._dirty,
                "file": self._path}


storage_index = StorageIndex()


class StorageProvider(Protocol):
    """存储源契约。key 优先用稳定 ID（uid），实现内部负责解析成路径。

    只保留**真正被调用的**能力：全库唯一的调用点是「按 uid 取网盘缩略图」
    （routers/media.py 与 derivative_queue）。此前为「将来接第二个存储源」
    预留了 probe/stat/exists/read_url/list_dir/delete/move 一整套空壳，
    零调用方，已删除。
    """

    name: str

    async def thumb_url(self, key: str) -> str: ...


class OpenListProvider:
    """OpenList 实现：key 优先按 uid 索引解析，解析不到就当路径用。"""

    name = "openlist"

    async def resolve(self, key: str) -> str:
        ident = str(key or "").strip()
        if not ident:
            return ""
        if ident.startswith("/"):
            return ident
        row = storage_index.get(ident)
        if row and row.get("path"):
            return str(row["path"])
        # 兼容调用方直接传文件名的情况
        return ident if ident.startswith("/") else "/" + ident.lstrip("/")


    async def thumb_url(self, key: str) -> str:
        """先查持久索引（重启不丢），再查内存目录快照，最后空串交给调用方兜底。"""
        ident = str(key or "").strip()
        if not ident:
            return ""
        try:
            from services.openlist_service import _normalize_thumb_url
        except Exception:  # noqa: BLE001
            _normalize_thumb_url = lambda v: str(v or "")  # noqa: E731
        cached = _normalize_thumb_url(storage_index.thumb_of(ident))
        if cached:
            return cached
        path = await self.resolve(ident)
        if not path:
            return ""
        try:
            from services.archive_service import _ol_thumb_of_path
            return _ol_thumb_of_path(path) or ""
        except Exception:  # noqa: BLE001
            return ""

providers: Dict[str, Any] = {}


def get_provider(name: str = "openlist") -> Any:
    """按名字取 provider（首次访问时实例化并缓存）。"""
    key = str(name or "openlist").strip().lower()
    if key in providers:
        return providers[key]
    if key in ("openlist", "ol", "cloud"):
        providers[key] = OpenListProvider()
    else:
        providers[key] = OpenListProvider()
    return providers[key]
