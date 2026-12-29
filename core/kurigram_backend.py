# -*- coding: utf-8 -*-
"""
core/kurigram_backend.py — Kurigram 内嵌后端（单活多后端的省内存档）
====================================================================
与 TdlibBackend（core/backend.py 的 BackendClient）实现同一套鸭子类型
接口：方法名、参数、返回 dict 形状一致，业务层经 BACKEND 门面调用，
不感知底下是谁。设计见 docs/plan-multi-backend-kurigram-tdlib.md。

要点：
- pyrogram（kurigram 包）只在真正启用本后端时懒加载，未选中零加载。
- 文件索引/下载任务/别名映射都在 app-data/backend-kurigram/index.db。
- session 落 app-data/backend-kurigram/sessions（目录 700、文件 600）。
- 下载并发读设置页 autoDownloadLimit（本地 settings.json），
  节流仍由 services/throttle_service 在提交层负责，本层不重复节流。
- 进度事件经 core.logging.HUB 的 "tasks" 通道推前端，与 TDLib 的
  WS relay 事件形状一致（{id,status,progress,filename}）。
"""
import os
import re
import json
import time
import asyncio
import hashlib
import sqlite3
import threading
from typing import Any, Callable, Dict, List, Optional

from core.browse_pins import ensure_migrated, is_chat_hidden
from core.state_io import load_json_or, save_json
from core.logging import log, HUB
from core import paths

# 设置页平铺键默认值（与 templates/settings.html 的默认值一致）
_SETTING_DEFAULTS: Dict[str, str] = {
    "automation": "false",
    "autoDownloadLimit": "5",
    "thumbnailAutoLoad": "false",
    "avgSpeedInterval": "300",
    "speedUnits": "bits",
    "uniqueOnly": "false",
    "alwaysHide": "false",
    "shareEnabled": "false",
    "showSensitiveContent": "false",
}

_SCHEMA = """
CREATE TABLE IF NOT EXISTS accounts(
  telegram_id INTEGER PRIMARY KEY,
  name TEXT DEFAULT '', username TEXT DEFAULT '', phone TEXT DEFAULT '',
  session_name TEXT DEFAULT '', authorized INTEGER DEFAULT 1,
  updated_at REAL DEFAULT 0);
CREATE TABLE IF NOT EXISTS chats(
  telegram_id INTEGER NOT NULL, chat_id INTEGER NOT NULL,
  title TEXT DEFAULT '', chat_type TEXT DEFAULT '', username TEXT DEFAULT '',
  updated_at REAL DEFAULT 0,
  PRIMARY KEY(telegram_id, chat_id));
CREATE TABLE IF NOT EXISTS files(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  telegram_id INTEGER NOT NULL, chat_id INTEGER NOT NULL,
  message_id INTEGER NOT NULL,
  unique_id TEXT DEFAULT '', file_id TEXT DEFAULT '',
  thumb_unique_id TEXT DEFAULT '', thumb_file_id TEXT DEFAULT '',
  file_name TEXT DEFAULT '', caption TEXT DEFAULT '',
  size INTEGER DEFAULT 0, mime_type TEXT DEFAULT '', type TEXT DEFAULT 'file',
  date INTEGER DEFAULT 0, duration INTEGER DEFAULT 0,
  download_status TEXT DEFAULT 'idle', downloaded_size INTEGER DEFAULT 0,
  local_path TEXT DEFAULT '', completion_date INTEGER DEFAULT 0,
  sha256 TEXT DEFAULT '', extra TEXT DEFAULT '{}',
  UNIQUE(telegram_id, chat_id, message_id));
CREATE INDEX IF NOT EXISTS idx_files_uid ON files(unique_id);
CREATE INDEX IF NOT EXISTS idx_files_thumb_uid ON files(thumb_unique_id);
CREATE INDEX IF NOT EXISTS idx_files_chat ON files(telegram_id, chat_id, message_id DESC);
CREATE INDEX IF NOT EXISTS idx_files_status ON files(download_status);
CREATE INDEX IF NOT EXISTS idx_files_name_size ON files(file_name, size);
CREATE TABLE IF NOT EXISTS downloads(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  file_row_id INTEGER NOT NULL UNIQUE,
  telegram_id INTEGER NOT NULL, chat_id INTEGER NOT NULL,
  message_id INTEGER NOT NULL, unique_id TEXT DEFAULT '',
  state TEXT DEFAULT 'queued', progress INTEGER DEFAULT 0,
  downloaded_size INTEGER DEFAULT 0, local_path TEXT DEFAULT '',
  error TEXT DEFAULT '', created_at REAL DEFAULT 0, updated_at REAL DEFAULT 0);
CREATE TABLE IF NOT EXISTS uid_aliases(
  kurigram_uid TEXT NOT NULL, tdlib_uid TEXT NOT NULL,
  telegram_id INTEGER DEFAULT 0, chat_id INTEGER DEFAULT 0,
  message_id INTEGER DEFAULT 0, file_name TEXT DEFAULT '',
  size INTEGER DEFAULT 0, source TEXT DEFAULT '', updated_at REAL DEFAULT 0,
  PRIMARY KEY(kurigram_uid, tdlib_uid));
CREATE INDEX IF NOT EXISTS idx_alias_tdlib ON uid_aliases(tdlib_uid);
CREATE INDEX IF NOT EXISTS idx_alias_msg ON uid_aliases(chat_id, message_id);
CREATE TABLE IF NOT EXISTS backfill_state(
  telegram_id INTEGER NOT NULL, chat_id INTEGER NOT NULL,
  oldest_message_id INTEGER DEFAULT 0, scanned INTEGER DEFAULT 0,
  done INTEGER DEFAULT 0, updated_at REAL DEFAULT 0,
  PRIMARY KEY(telegram_id, chat_id));
CREATE TABLE IF NOT EXISTS kv(key TEXT PRIMARY KEY, value TEXT DEFAULT '');
"""


def _now() -> float:
    return time.time()


def _safe_filename(name: str, fallback: str) -> str:
    name = re.sub(r"[\\/:*?\"<>|\x00-\x1f]", "_", str(name or "")).strip(" .")
    return (name or fallback)[:180]


def _write_json_600(path: str, data: Any) -> None:
    save_json(path, data)


def _read_json(path: str, default: Any) -> Any:
    return load_json_or(path, default)



def _import_pyrogram() -> None:
    """把 pyrogram（含 handlers）在后台线程里导入：首导入是同步重活，不能占住事件循环。"""
    import importlib
    importlib.import_module("pyrogram")
    importlib.import_module("pyrogram.handlers")


class KurigramIndex:
    """SQLite 文件索引：账号/会话/文件/下载任务/别名映射/回填进度。

    同步 sqlite3 + 线程锁：查询都是本地小查询，不值得引入 aiosqlite
    依赖；写操作短事务，锁粒度足够（单用户、单活后端）。
    """

    def __init__(self, db_path: str):
        os.makedirs(os.path.dirname(db_path), exist_ok=True)
        self.db_path = db_path
        self._lock = threading.RLock()
        self._closed = False
        self._conn = sqlite3.connect(db_path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        with self._lock:
            self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.execute("PRAGMA synchronous=NORMAL")
            self._conn.executescript(_SCHEMA)
            cols = {r[1] for r in self._conn.execute("PRAGMA table_info(files)")}
            if "sha256" not in cols:
                self._conn.execute(
                    "ALTER TABLE files ADD COLUMN sha256 TEXT DEFAULT ''")
                self._conn.execute(
                    "CREATE INDEX IF NOT EXISTS idx_files_sha256 ON files(sha256)")
            self._conn.commit()
        try:
            os.chmod(db_path, 0o600)
        except OSError:
            pass

    def close(self) -> None:
        """关闭 sqlite 连接（幂等）。Windows 上不关会锁住 index.db，临时目录清理报 WinError 32。"""
        with self._lock:
            if self._closed:
                return
            self._closed = True
            try:
                self._conn.commit()
            except Exception as e:  # noqa: BLE001
                log.debug("Kurigram 索引关闭前提交失败（忽略）: %s", e)
            self._conn.close()

    # -- 通用 ---------------------------------------------------------
    def _execute(self, sql: str, params: tuple = ()) -> sqlite3.Cursor:
        with self._lock:
            cur = self._conn.execute(sql, params)
            self._conn.commit()
            return cur

    def _query(self, sql: str, params: tuple = ()) -> List[Dict[str, Any]]:
        with self._lock:
            return [dict(r) for r in self._conn.execute(sql, params).fetchall()]

    def _query_one(self, sql: str, params: tuple = ()) -> Optional[Dict[str, Any]]:
        rows = self._query(sql, params)
        return rows[0] if rows else None

    # -- 账号/会话 ------------------------------------------------------
    def upsert_account(self, telegram_id: int, name: str = "", username: str = "",
                       phone: str = "", session_name: str = "",
                       authorized: bool = True) -> None:
        self._execute(
            "INSERT INTO accounts(telegram_id,name,username,phone,session_name,"
            "authorized,updated_at) VALUES(?,?,?,?,?,?,?) "
            "ON CONFLICT(telegram_id) DO UPDATE SET name=excluded.name,"
            "username=excluded.username,phone=excluded.phone,"
            "session_name=CASE WHEN excluded.session_name='' THEN accounts.session_name "
            "ELSE excluded.session_name END,authorized=excluded.authorized,"
            "updated_at=excluded.updated_at",
            (int(telegram_id), name, username, phone, session_name,
             1 if authorized else 0, _now()))

    def list_accounts(self) -> List[Dict[str, Any]]:
        return self._query("SELECT * FROM accounts ORDER BY telegram_id")

    def upsert_chat(self, telegram_id: int, chat_id: int, title: str = "",
                    chat_type: str = "", username: str = "") -> None:
        self._execute(
            "INSERT INTO chats(telegram_id,chat_id,title,chat_type,username,updated_at) "
            "VALUES(?,?,?,?,?,?) ON CONFLICT(telegram_id,chat_id) DO UPDATE SET "
            "title=excluded.title,chat_type=excluded.chat_type,"
            "username=excluded.username,updated_at=excluded.updated_at",
            (int(telegram_id), int(chat_id), title, chat_type, username, _now()))

    def list_chats(self, telegram_id: int) -> List[Dict[str, Any]]:
        return self._query(
            "SELECT * FROM chats WHERE telegram_id=? ORDER BY title",
            (int(telegram_id),))

    # -- 文件 -----------------------------------------------------------
    _FILE_COLS = ("telegram_id", "chat_id", "message_id", "unique_id", "file_id",
                  "thumb_unique_id", "thumb_file_id", "file_name", "caption",
                  "size", "mime_type", "type", "date", "duration", "extra")

    def upsert_file(self, rec: Dict[str, Any]) -> int:
        """插入/更新一条文件记录，返回行 id。下载态字段不被索引刷新覆盖。"""
        vals = [rec.get(c) for c in self._FILE_COLS]
        cols = ",".join(self._FILE_COLS)
        marks = ",".join("?" * len(self._FILE_COLS))
        updates = ",".join(
            f"{c}=excluded.{c}" for c in self._FILE_COLS
            if c not in ("telegram_id", "chat_id", "message_id"))
        with self._lock:
            self._conn.execute(
                f"INSERT INTO files({cols}) VALUES({marks}) "
                f"ON CONFLICT(telegram_id,chat_id,message_id) DO UPDATE SET {updates}",
                vals)
            self._conn.commit()
            row = self._conn.execute(
                "SELECT id FROM files WHERE telegram_id=? AND chat_id=? AND message_id=?",
                (rec["telegram_id"], rec["chat_id"], rec["message_id"])).fetchone()
            return int(row[0])

    def delete_file_message(self, telegram_id: int, chat_id: int,
                            message_id: int) -> None:
        self._execute(
            "DELETE FROM files WHERE telegram_id=? AND chat_id=? AND message_id=?",
            (int(telegram_id), int(chat_id), int(message_id)))

    def purge_chat_cache(self, chat_id: int,
                         telegram_id: Any = None) -> Dict[str, int]:
        """清某会话的文件索引缓存（开关关=不缓存）。

        保留已下载完成与正在下载的记录：前者是重复下载判定台账，
        后者是显式下载动作的台账，都不能因隐藏会话而丢。
        backfill_state 一并清，重新打开开关时从头回填。
        会话元数据（chats 表）保留，管理会话面板还要列全部。
        """
        keep = "download_status IN ('completed','downloading','paused')"
        cond = "chat_id=?"
        args: List[Any] = [int(chat_id)]
        if telegram_id is not None:
            cond += " AND telegram_id=?"
            args.append(int(telegram_id))
        with self._lock:
            cur = self._conn.execute(
                f"DELETE FROM downloads WHERE file_row_id IN "
                f"(SELECT id FROM files WHERE {cond} AND NOT ({keep}))",
                tuple(args))
            downloads = cur.rowcount
            cur = self._conn.execute(
                f"DELETE FROM files WHERE {cond} AND NOT ({keep})",
                tuple(args))
            files = cur.rowcount
            cur = self._conn.execute(
                f"DELETE FROM backfill_state WHERE {cond}", tuple(args))
            backfill = cur.rowcount
            self._conn.commit()
        return {"files": int(files or 0), "downloads": int(downloads or 0),
                "backfill": int(backfill or 0)}

    def get_file(self, row_id: int) -> Optional[Dict[str, Any]]:
        return self._query_one("SELECT * FROM files WHERE id=?", (int(row_id),))

    def find_file(self, telegram_id: Any = None, chat_id: Any = None,
                  message_id: Any = None, unique_id: str = "",
                  file_row_id: Any = None) -> Optional[Dict[str, Any]]:
        if file_row_id not in (None, "", 0):
            try:
                row = self.get_file(int(file_row_id))
            except (TypeError, ValueError):
                row = None
            if row:
                return row
        if telegram_id is not None and chat_id is not None and message_id is not None:
            try:
                row = self._query_one(
                    "SELECT * FROM files WHERE telegram_id=? AND chat_id=? AND message_id=?",
                    (int(telegram_id), int(chat_id), int(message_id)))
            except (TypeError, ValueError):
                row = None
            if row:
                return row
        if unique_id:
            row = self._query_one(
                "SELECT * FROM files WHERE unique_id=? OR thumb_unique_id=? "
                "ORDER BY (unique_id=?) DESC LIMIT 1",
                (unique_id, unique_id, unique_id))
            if row:
                return row
            # 别名映射：旧 TDLib uid 也能找到 Kurigram 记录
            alias = self._query_one(
                "SELECT kurigram_uid FROM uid_aliases WHERE tdlib_uid=? LIMIT 1",
                (unique_id,))
            if alias:
                return self._query_one(
                    "SELECT * FROM files WHERE unique_id=?",
                    (alias["kurigram_uid"],))
        return None

    @staticmethod
    def _type_filter(type_: str) -> tuple:
        t = str(type_ or "media").lower()
        if t == "media":
            return ("type IN ('video','photo','animation')", ())
        if t in ("video", "photo", "audio", "document", "file", "animation"):
            return ("type=?", (t,))
        return ("1=1", ())

    def list_files(self, telegram_id: int, chat_id: int, type_: str = "media",
                   before_message_id: int = 0, download_status: str = "",
                   limit: int = 500) -> List[Dict[str, Any]]:
        cond, params = self._type_filter(type_)
        sql = (f"SELECT * FROM files WHERE telegram_id=? AND chat_id=? AND {cond}")
        args: List[Any] = [int(telegram_id), int(chat_id), *params]
        if before_message_id:
            sql += " AND message_id<?"
            args.append(int(before_message_id))
        if download_status:
            sql += " AND download_status=?"
            args.append(download_status)
        sql += " ORDER BY message_id DESC LIMIT ?"
        args.append(int(limit))
        return self._query(sql, tuple(args))

    def list_all_files(self, before_id: int = 0, limit: int = 500,
                       query: str = "") -> List[Dict[str, Any]]:
        sql = "SELECT * FROM files WHERE 1=1"
        args: List[Any] = []
        if before_id:
            sql += " AND id<?"
            args.append(int(before_id))
        if query:
            sql += " AND (file_name LIKE ? OR caption LIKE ?)"
            args += [f"%{query}%", f"%{query}%"]
        sql += " ORDER BY date DESC, id DESC LIMIT ?"
        args.append(int(limit))
        return self._query(sql, tuple(args))

    def search_files(self, query: str, limit: int = 100) -> List[Dict[str, Any]]:
        return self.list_all_files(limit=limit, query=query)

    def set_download_state(self, row_id: int, status: str,
                           downloaded_size: Optional[int] = None,
                           local_path: Optional[str] = None,
                           completion_date: Optional[int] = None) -> None:
        sets = ["download_status=?"]
        args: List[Any] = [status]
        if downloaded_size is not None:
            sets.append("downloaded_size=?")
            args.append(int(downloaded_size))
        if local_path is not None:
            sets.append("local_path=?")
            args.append(local_path)
        if completion_date is not None:
            sets.append("completion_date=?")
            args.append(int(completion_date))
        args.append(int(row_id))
        self._execute(f"UPDATE files SET {','.join(sets)} WHERE id=?", tuple(args))

    def set_file_sha256(self, row_id: int, sha256: str) -> None:
        self._execute("UPDATE files SET sha256=? WHERE id=?",
                      (str(sha256 or ""), int(row_id)))

    def set_file_local_path(self, uid: str, new_path: str) -> int:
        """按 unique_id 回写 files.local_path（多盘迁移后台账改路径）。返回改动行数。"""
        uid = str(uid or "")
        new_path = str(new_path or "")
        if not uid or not new_path:
            return 0
        cur = self._execute("UPDATE files SET local_path=? WHERE unique_id=?",
                            (new_path, uid))
        try:
            self._execute("UPDATE downloads SET local_path=? WHERE unique_id=?",
                          (new_path, uid))
        except Exception:  # noqa: BLE001
            pass
        return int(cur.rowcount or 0)

    def find_by_sha256(self, sha256: str, exclude_row_id: int = 0):
        if not sha256:
            return None
        return self._query_one(
            "SELECT * FROM files WHERE sha256=? AND id!=? "
            "AND download_status='completed' ORDER BY completion_date LIMIT 1",
            (str(sha256), int(exclude_row_id or 0)))

    def files_missing_sha256(self, limit: int = 20):
        return self._query(
            "SELECT * FROM files WHERE download_status='completed' "
            "AND (sha256 IS NULL OR sha256='') AND local_path!='' "
            "ORDER BY completion_date LIMIT ?", (int(limit),))

    def sha256_stats(self):
        row = self._query_one(
            "SELECT COUNT(*) AS total, "
            "SUM(CASE WHEN sha256!='' THEN 1 ELSE 0 END) AS hashed "
            "FROM files WHERE download_status='completed'") or {}
        return {"total": int(row.get("total") or 0),
                "hashed": int(row.get("hashed") or 0)}

    # -- 下载任务 ---------------------------------------------------------
    def upsert_download(self, file_row: Dict[str, Any], state: str = "queued") -> int:
        with self._lock:
            self._conn.execute(
                "INSERT INTO downloads(file_row_id,telegram_id,chat_id,message_id,"
                "unique_id,state,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?) "
                "ON CONFLICT(file_row_id) DO UPDATE SET state=excluded.state,"
                "error='',updated_at=excluded.updated_at",
                (int(file_row["id"]), int(file_row["telegram_id"]),
                 int(file_row["chat_id"]), int(file_row["message_id"]),
                 str(file_row.get("unique_id") or ""), state, _now(), _now()))
            self._conn.commit()
            row = self._conn.execute(
                "SELECT id FROM downloads WHERE file_row_id=?",
                (int(file_row["id"]),)).fetchone()
            return int(row[0])

    def set_download_task(self, file_row_id: int, state: Optional[str] = None,
                          progress: Optional[int] = None,
                          downloaded_size: Optional[int] = None,
                          local_path: Optional[str] = None,
                          error: Optional[str] = None) -> None:
        sets = ["updated_at=?"]
        args: List[Any] = [_now()]
        for col, val in (("state", state), ("progress", progress),
                         ("downloaded_size", downloaded_size),
                         ("local_path", local_path), ("error", error)):
            if val is not None:
                sets.append(f"{col}=?")
                args.append(val)
        args.append(int(file_row_id))
        self._execute(
            f"UPDATE downloads SET {','.join(sets)} WHERE file_row_id=?", tuple(args))

    def list_downloads(self, states: Optional[tuple] = None) -> List[Dict[str, Any]]:
        if states:
            marks = ",".join("?" * len(states))
            return self._query(
                f"SELECT * FROM downloads WHERE state IN ({marks}) ORDER BY id",
                tuple(states))
        return self._query("SELECT * FROM downloads ORDER BY id")

    def active_download_count(self) -> int:
        row = self._query_one(
            "SELECT COUNT(*) AS n FROM downloads WHERE state IN ('queued','downloading')")
        return int(row["n"]) if row else 0

    def delete_download(self, file_row_id: int) -> None:
        self._execute("DELETE FROM downloads WHERE file_row_id=?", (int(file_row_id),))

    # -- 别名映射 ---------------------------------------------------------
    def put_alias(self, kurigram_uid: str, tdlib_uid: str, telegram_id: int = 0,
                  chat_id: int = 0, message_id: int = 0, file_name: str = "",
                  size: int = 0, source: str = "") -> None:
        if not kurigram_uid or not tdlib_uid or kurigram_uid == tdlib_uid:
            return
        self._execute(
            "INSERT INTO uid_aliases(kurigram_uid,tdlib_uid,telegram_id,chat_id,"
            "message_id,file_name,size,source,updated_at) VALUES(?,?,?,?,?,?,?,?,?) "
            "ON CONFLICT(kurigram_uid,tdlib_uid) DO UPDATE SET "
            "chat_id=excluded.chat_id,message_id=excluded.message_id,"
            "file_name=excluded.file_name,size=excluded.size,"
            "source=excluded.source,updated_at=excluded.updated_at",
            (kurigram_uid, tdlib_uid, int(telegram_id or 0), int(chat_id or 0),
             int(message_id or 0), file_name, int(size or 0), source, _now()))

    def alias_for_kurigram(self, kurigram_uid: str) -> Optional[Dict[str, Any]]:
        return self._query_one(
            "SELECT * FROM uid_aliases WHERE kurigram_uid=? LIMIT 1", (kurigram_uid,))

    # -- 回填进度 ---------------------------------------------------------
    def backfill_get(self, telegram_id: int, chat_id: int) -> Dict[str, Any]:
        row = self._query_one(
            "SELECT * FROM backfill_state WHERE telegram_id=? AND chat_id=?",
            (int(telegram_id), int(chat_id)))
        return row or {"telegram_id": int(telegram_id), "chat_id": int(chat_id),
                       "oldest_message_id": 0, "scanned": 0, "done": 0}

    def backfill_put(self, telegram_id: int, chat_id: int,
                     oldest_message_id: int, scanned_delta: int,
                     done: bool) -> None:
        cur = self.backfill_get(telegram_id, chat_id)
        self._execute(
            "INSERT INTO backfill_state(telegram_id,chat_id,oldest_message_id,"
            "scanned,done,updated_at) VALUES(?,?,?,?,?,?) "
            "ON CONFLICT(telegram_id,chat_id) DO UPDATE SET "
            "oldest_message_id=excluded.oldest_message_id,scanned=excluded.scanned,"
            "done=excluded.done,updated_at=excluded.updated_at",
            (int(telegram_id), int(chat_id), int(oldest_message_id),
             int(cur.get("scanned") or 0) + int(scanned_delta),
             1 if done else 0, _now()))

    def backfill_summary(self) -> Dict[str, Any]:
        row = self._query_one(
            "SELECT COUNT(*) AS chats, COALESCE(SUM(scanned),0) AS scanned, "
            "COALESCE(SUM(done),0) AS done_chats FROM backfill_state") or {}
        files = self._query_one("SELECT COUNT(*) AS n FROM files") or {}
        return {"chats": int(row.get("chats") or 0),
                "scanned": int(row.get("scanned") or 0),
                "doneChats": int(row.get("done_chats") or 0),
                "indexedFiles": int(files.get("n") or 0)}


def _media_of(message: Any) -> tuple:
    """从 pyrogram Message 抽媒体对象 → (type, media_obj)；无媒体 (None,None)。"""
    for kind in ("video", "photo", "document", "audio", "animation",
                 "voice", "video_note", "sticker"):
        obj = getattr(message, kind, None)
        if obj is not None:
            type_map = {"voice": "audio", "video_note": "video",
                        "sticker": "photo"}
            return type_map.get(kind, kind), obj
    return None, None


def _thumb_of(media: Any) -> tuple:
    thumbs = getattr(media, "thumbs", None) or []
    if thumbs:
        t = thumbs[-1]
        return (str(getattr(t, "file_unique_id", "") or ""),
                str(getattr(t, "file_id", "") or ""))
    return "", ""


def message_to_file_rec(telegram_id: int, message: Any) -> Optional[Dict[str, Any]]:
    """pyrogram Message → 索引文件记录；无媒体返回 None。"""
    type_, media = _media_of(message)
    if media is None:
        return None
    chat = getattr(message, "chat", None)
    chat_id = int(getattr(chat, "id", 0) or 0)
    date = getattr(message, "date", None)
    ts = int(date.timestamp()) if hasattr(date, "timestamp") else int(date or 0)
    caption = str(getattr(message, "caption", "") or "")
    file_name = str(getattr(media, "file_name", "") or "")
    if not file_name:
        ext = {"video": ".mp4", "photo": ".jpg", "audio": ".mp3",
               "animation": ".mp4"}.get(type_, ".bin")
        file_name = f"{type_}_{getattr(message, 'id', 0)}{ext}"
    thumb_uid, thumb_fid = _thumb_of(media)
    if type_ == "photo" and not thumb_uid:
        thumb_uid = str(getattr(media, "file_unique_id", "") or "")
        thumb_fid = str(getattr(media, "file_id", "") or "")
    return {
        "telegram_id": int(telegram_id), "chat_id": chat_id,
        "message_id": int(getattr(message, "id", 0) or 0),
        "unique_id": str(getattr(media, "file_unique_id", "") or ""),
        "file_id": str(getattr(media, "file_id", "") or ""),
        "thumb_unique_id": thumb_uid, "thumb_file_id": thumb_fid,
        "file_name": file_name, "caption": caption,
        "size": int(getattr(media, "file_size", 0) or 0),
        "mime_type": str(getattr(media, "mime_type", "") or ""),
        "type": type_, "date": ts,
        "duration": int(getattr(media, "duration", 0) or 0),
        "extra": json.dumps({
            "mediaAlbumId": int(getattr(message, "media_group_id", 0) or 0),
            "width": int(getattr(media, "width", 0) or 0),
            "height": int(getattr(media, "height", 0) or 0),
        }),
    }


def file_row_to_rec(row: Dict[str, Any]) -> Dict[str, Any]:
    """索引行 → 业务层文件 dict（形状对齐 Java 后端 /files 记录）。"""
    try:
        extra = json.loads(row.get("extra") or "{}")
    except Exception:
        extra = {}
    return {
        "id": int(row["id"]),
        "fileId": int(row["id"]),
        "telegramId": int(row["telegram_id"]),
        "chatId": int(row["chat_id"]),
        "messageId": int(row["message_id"]),
        "uniqueId": str(row.get("unique_id") or ""),
        "thumbnailUniqueId": str(row.get("thumb_unique_id") or ""),
        "thumbnail": "",
        "fileName": str(row.get("file_name") or ""),
        "filename": str(row.get("file_name") or ""),
        "caption": str(row.get("caption") or ""),
        "size": int(row.get("size") or 0),
        "mimeType": str(row.get("mime_type") or ""),
        "type": str(row.get("type") or "file"),
        "date": int(row.get("date") or 0),
        "downloadStatus": str(row.get("download_status") or "idle"),
        "downloadedSize": int(row.get("downloaded_size") or 0),
        "sha256": str(row.get("sha256") or ""),
        "localPath": str(row.get("local_path") or ""),
        "transferStatus": "idle",
        "completionDate": int(row.get("completion_date") or 0) * 1000,
        "extra": {"duration": int(row.get("duration") or 0), **extra},
    }


def message_to_tdlib_dict(message: Any) -> Dict[str, Any]:
    """pyrogram Message → TDLib 形状 dict（业务层历史/备注解析在用）。"""
    date = getattr(message, "date", None)
    ts = int(date.timestamp()) if hasattr(date, "timestamp") else int(date or 0)
    content: Dict[str, Any] = {}
    text = str(getattr(message, "text", "") or "")
    caption = str(getattr(message, "caption", "") or "")
    if text:
        content["text"] = {"text": text}
    if caption:
        content["caption"] = {"text": caption}
    type_, media = _media_of(message)
    if media is not None and type_ == "video":
        thumb_uid, _ = _thumb_of(media)
        content["video"] = {
            "fileName": str(getattr(media, "file_name", "") or ""),
            "duration": int(getattr(media, "duration", 0) or 0),
            "video": {
                "size": int(getattr(media, "file_size", 0) or 0),
                "remote": {
                    "uniqueId": str(getattr(media, "file_unique_id", "") or ""),
                    "id": str(getattr(media, "file_id", "") or ""),
                },
            },
            "thumbnail": {"remote": {"uniqueId": thumb_uid}},
        }
    elif media is not None:
        content[type_] = {
            "fileName": str(getattr(media, "file_name", "") or ""),
            "remote": {
                "uniqueId": str(getattr(media, "file_unique_id", "") or ""),
                "id": str(getattr(media, "file_id", "") or ""),
            },
        }
    reply_to = getattr(message, "reply_to_message_id", None)
    out: Dict[str, Any] = {
        "id": int(getattr(message, "id", 0) or 0),
        "date": ts,
        "mediaAlbumId": int(getattr(message, "media_group_id", 0) or 0),
        "forwardInfo": {} if getattr(message, "forward_date", None) else None,
        "content": content,
    }
    if reply_to:
        out["replyTo"] = {"messageId": int(reply_to)}
    return out


class KurigramBackend:
    """内嵌 Kurigram 后端。鸭子类型接口与 TdlibBackend 一致。"""

    name = "kurigram"

    def __init__(self, root_dir: Optional[str] = None,
                 client_factory: Optional[Callable[..., Any]] = None,
                 download_root: Optional[str] = None,
                 event_publisher: Optional[Callable] = None,
                 hidden_chat_ids_provider: Optional[Callable] = None):
        self.root_dir = root_dir or paths.backends("backend-kurigram")
        self.sessions_dir = os.path.join(self.root_dir, "sessions")
        self.download_root = download_root or os.environ.get(
            "TG_DOWNLOAD_DIR") or paths.backends("account")
        os.makedirs(self.sessions_dir, exist_ok=True)
        try:
            os.chmod(self.root_dir, 0o700)
            os.chmod(self.sessions_dir, 0o700)
        except OSError:
            pass
        self.index = KurigramIndex(os.path.join(self.root_dir, "index.db"))
        self._client_factory = client_factory
        self._publish = event_publisher or HUB.publish
        self._clients: Dict[int, Any] = {}          # telegram_id -> Client
        self._client_sessions: Dict[int, str] = {}  # telegram_id -> session 名
        self._started = False
        self._start_lock = asyncio.Lock()
        self._download_tasks: Dict[int, asyncio.Task] = {}
        self._pause_requested: set = set()
        self._hash_backfill_task: Optional[asyncio.Task] = None
        self._hash_backfill_done = 0
        self._semaphores: Dict[int, asyncio.Semaphore] = {}
        self._semaphore_limits: Dict[int, int] = {}
        # 缓存白名单判据：默认读「管理会话」隐藏集合（core/browse_pins
        # 同源同文件）；测试可注入。provider(chat_id, telegram_id)->bool
        self._is_hidden = hidden_chat_ids_provider or is_chat_hidden
        self._backfill_task: Optional[asyncio.Task] = None
        self._dialog_tasks: set = set()             # 会话刷新后台任务（close 时取消）
        self._backfill_queue: List[tuple] = []
        self._backfill_pause = asyncio.Event()
        self._backfill_pause.set()
        self._wizard: Optional[Dict[str, Any]] = None
        self._username = ""
        self._thumb_cache: Dict[str, tuple] = {}
        # 缩略图回源限流：浏览页一屏几十张图并发打 upload.GetFile 会触发
        # FloodWait 风暴（pyrogram 内部排队重试），连关机都卡住。限 4 并发
        # + 同 uid 去重 + 磁盘缓存（重启不重拉）+ 超时兜底。
        self._thumb_sem = asyncio.Semaphore(4)
        self._thumb_inflight: Dict[str, asyncio.Task] = {}
        self._seed_admin_from_saved_credentials()

    # ------------------------------------------------------------------
    # 本地配置：settings / 管理员 / api 凭据
    # ------------------------------------------------------------------
    @property
    def _settings_file(self) -> str:
        return os.path.join(self.root_dir, "settings.json")

    @property
    def _admin_file(self) -> str:
        return os.path.join(self.root_dir, "admin.json")

    @property
    def _api_creds_file(self) -> str:
        return os.path.join(self.root_dir, "api_credentials.json")

    def _load_settings(self) -> Dict[str, str]:
        data = _read_json(self._settings_file, {})
        out = dict(_SETTING_DEFAULTS)
        if isinstance(data, dict):
            out.update({str(k): str(v) for k, v in data.items()})
        return out

    async def get_setting(self, keys: str) -> Dict[str, Any]:
        settings = self._load_settings()
        wanted = [k.strip() for k in str(keys or "").split(",") if k.strip()]
        if not wanted:
            return dict(settings)
        return {k: settings.get(k, _SETTING_DEFAULTS.get(k, "")) for k in wanted}

    async def create_setting(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        settings = self._load_settings()
        for k, v in (payload or {}).items():
            settings[str(k)] = str(v).lower() if isinstance(v, bool) else str(v)
        _write_json_600(self._settings_file, settings)
        # 并发上限变了：清掉信号量缓存，下个任务按新值建
        self._semaphores.clear()
        self._semaphore_limits.clear()
        return {"ok": True}

    def _auto_download_limit(self) -> int:
        try:
            return max(1, min(20, int(self._load_settings()["autoDownloadLimit"])))
        except Exception:
            return 5

    @staticmethod
    def _hash_password(password: str, salt: Optional[bytes] = None) -> tuple:
        salt = salt or os.urandom(16)
        digest = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, 200_000)
        return salt.hex(), digest.hex()

    def _seed_admin_from_saved_credentials(self) -> None:
        """首次启用：用已保存的后端管理台凭据种本地管理员，登录不中断。"""
        if os.path.exists(self._admin_file):
            admin = _read_json(self._admin_file, {})
            self._username = str(admin.get("username") or "")
            return
        try:
            from core.config import _CREDS_FILE
            creds = _read_json(_CREDS_FILE, {})
        except Exception:
            creds = {}
        username = str(creds.get("username") or "")
        password = str(creds.get("password") or "")
        if username and password:
            salt, digest = self._hash_password(password)
            _write_json_600(self._admin_file, {
                "username": username, "salt": salt, "hash": digest})
            self._username = username
            log.info("Kurigram 后端：已用现有管理台凭据种本地管理员 %s", username)

    @property
    def username(self) -> str:
        return self._username

    def set_credentials(self, username: str, password: str) -> None:
        self._username = username

    def clear_cookies(self) -> None:
        pass  # 本地后端无 cookie 会话

    async def relogin(self) -> bool:
        return True

    def invalidate_cache(self) -> None:
        self._thumb_cache.clear()

    @staticmethod
    def safe_id(value: Any) -> str:
        s = str(value)
        if not re.fullmatch(r"-?[0-9A-Za-z_-]+", s):
            raise ValueError(f"非法 id: {value!r}")
        return s

    _safe_id = safe_id

    @staticmethod
    def unwrap_files(data: Any) -> List[Dict[str, Any]]:
        if isinstance(data, dict):
            files = data.get("files")
            return files if isinstance(files, list) else []
        return data if isinstance(data, list) else []

    _unwrap_files = unwrap_files

    # 管理台认证（门户登录）：本地管理员校验，形状对齐 Java 后端
    async def auth_session(self) -> Dict[str, Any]:
        return {"authenticated": bool(self._username),
                "username": self._username, "backend": self.name}

    async def auth_login(self, username: str, password: str) -> Dict[str, Any]:
        admin = _read_json(self._admin_file, {})
        if not admin:
            raise RuntimeError("尚未初始化管理员，请先完成初始化")
        if str(admin.get("username") or "") != str(username or ""):
            raise RuntimeError("用户名或密码错误")
        salt = bytes.fromhex(str(admin.get("salt") or ""))
        _, digest = self._hash_password(str(password or ""), salt)
        if digest != str(admin.get("hash") or ""):
            raise RuntimeError("用户名或密码错误")
        self._username = str(username)
        return {"ok": True, "username": self._username}

    async def bootstrap_status(self) -> Dict[str, Any]:
        required = not os.path.exists(self._admin_file)
        return {"required": required, "backend": self.name}

    async def ensure_bootstrap_status(self) -> Optional[Dict[str, Any]]:
        return await self.bootstrap_status()

    async def refresh_bootstrap_status(self) -> None:
        pass

    async def auth_bootstrap(self, code: str, username: str,
                             password: str) -> Dict[str, Any]:
        if os.path.exists(self._admin_file):
            raise RuntimeError("管理员已初始化")
        expected = os.environ.get("TG_BOOTSTRAP_CODE", "")
        if expected and str(code or "") != expected:
            raise RuntimeError("初始化码无效或已过期")
        salt, digest = self._hash_password(str(password or ""))
        _write_json_600(self._admin_file, {
            "username": str(username), "salt": salt, "hash": digest})
        self._username = str(username)
        return {"ok": True, "username": self._username}

    async def auth_password(self, old_password: str,
                            new_password: str) -> Dict[str, Any]:
        admin = _read_json(self._admin_file, {})
        if not admin:
            raise RuntimeError("尚未初始化管理员")
        salt = bytes.fromhex(str(admin.get("salt") or ""))
        _, digest = self._hash_password(str(old_password or ""), salt)
        if digest != str(admin.get("hash") or ""):
            raise RuntimeError("当前密码错误")
        salt, digest = self._hash_password(str(new_password or ""))
        _write_json_600(self._admin_file, {
            "username": str(admin.get("username") or ""),
            "salt": salt, "hash": digest})
        return {"ok": True}

    # api_id/api_hash：环境变量优先，其次本地 600 配置文件
    def api_credentials(self) -> tuple:
        api_id = os.environ.get("TELEGRAM_API_ID", "").strip()
        api_hash = os.environ.get("TELEGRAM_API_HASH", "").strip()
        if api_id and api_hash:
            return int(api_id), api_hash
        data = _read_json(self._api_creds_file, {})
        api_id = str(data.get("api_id") or "").strip()
        api_hash = str(data.get("api_hash") or "").strip()
        if api_id and api_hash:
            return int(api_id), api_hash
        return None, ""

    def save_api_credentials(self, api_id: Any, api_hash: str) -> None:
        _write_json_600(self._api_creds_file, {
            "api_id": int(api_id), "api_hash": str(api_hash).strip()})

    def has_api_credentials(self) -> bool:
        api_id, api_hash = self.api_credentials()
        return bool(api_id and api_hash)

    # ------------------------------------------------------------------
    # Client 生命周期
    # ------------------------------------------------------------------
    def _make_client(self, session_name: str) -> Any:
        if self._client_factory is not None:
            return self._client_factory(session_name, self.sessions_dir)
        api_id, api_hash = self.api_credentials()
        if not api_id or not api_hash:
            raise RuntimeError(
                "Kurigram 后端未配置 api_id/api_hash：请在设置页后端卡片填写，"
                "或设置环境变量 TELEGRAM_API_ID/TELEGRAM_API_HASH")
        from pyrogram import Client  # 懒加载：未选中本后端时不 import
        proxy = self._proxy_from_env()
        kwargs: Dict[str, Any] = {}
        if proxy:
            kwargs["proxy"] = proxy
        return Client(session_name, api_id=api_id, api_hash=api_hash,
                      workdir=self.sessions_dir, max_concurrent_transmissions=4,
                      **kwargs)

    @staticmethod
    def _proxy_from_env() -> Optional[Dict[str, Any]]:
        """生效代理（统一配置）：界面保存 > TG_PROXY > ALL_PROXY > 直连。
        具体解析在 services.proxy_service（延迟导入避免循环依赖）。"""
        try:
            from services.proxy_service import kurigram_proxy_dict
            return kurigram_proxy_dict()
        except Exception:
            return None

    def _session_names(self) -> List[str]:
        names = []
        try:
            for fn in sorted(os.listdir(self.sessions_dir)):
                if fn.endswith(".session"):
                    names.append(fn[:-len(".session")])
        except OSError:
            pass
        return names

    def _chmod_sessions(self) -> None:
        try:
            for fn in os.listdir(self.sessions_dir):
                try:
                    os.chmod(os.path.join(self.sessions_dir, fn), 0o600)
                except OSError:
                    pass
        except OSError:
            pass

    async def start(self) -> None:
        """拉起全部已登录账号的 Client + 恢复下载 + 增量监听。幂等。"""
        async with self._start_lock:
            if self._started:
                return
            self._started = True
            self._purge_hidden_cache()  # 启动清扫：隐藏会话存量索引清掉
            if not self.has_api_credentials() and self._client_factory is None:
                log.warning("Kurigram 后端已启用但未配置 api_id/api_hash，"
                            "等待设置页填写后登录")
                return
            for session_name in self._session_names():
                try:
                    await self._start_client(session_name)
                except Exception as e:  # noqa: BLE001
                    log.warning("Kurigram 账号 session %s 启动失败: %s",
                                session_name, e)
            self._chmod_sessions()
            await self._resume_downloads()
            self._schedule_hash_backfill()
            if self._clients:
                self._schedule_backfill(full=False)

    async def _start_client(self, session_name: str) -> Optional[int]:
        # pyrogram 首次 import 是纯同步 CPU 活（实测让事件循环整段冻住 3~5s，同期
        # 所有 HTTP 请求一起卡）：先丢线程里热导入，后面 _make_client 的 import 就命中缓存。
        if self._client_factory is None:
            await asyncio.to_thread(_import_pyrogram)
        client = self._make_client(session_name)
        await client.start()
        me = await client.get_me()
        tg_id = int(getattr(me, "id", 0) or 0)
        if not tg_id:
            await client.stop()
            return None
        self._clients[tg_id] = client
        self._client_sessions[tg_id] = session_name
        name = " ".join(x for x in [getattr(me, "first_name", ""),
                                    getattr(me, "last_name", "")] if x).strip()
        self.index.upsert_account(
            tg_id, name=name or str(getattr(me, "username", "") or ""),
            username=str(getattr(me, "username", "") or ""),
            phone=str(getattr(me, "phone_number", "") or ""),
            session_name=session_name, authorized=True)
        self._register_handlers(tg_id, client)
        self._spawn_dialog_refresh(tg_id)
        log.info("Kurigram 账号已连接: %s (%s)", tg_id, name)
        return tg_id

    async def _ensure_started(self) -> None:
        if not self._started:
            await self.start()

    async def close(self) -> None:
        self._started = False
        pending: List[asyncio.Task] = []
        for task in [self._backfill_task, self._hash_backfill_task,
                     *self._download_tasks.values(),
                     *list(self._thumb_inflight.values()),
                     *list(self._dialog_tasks)]:
            if task is not None and not task.done():
                task.cancel()
                pending.append(task)
        self._download_tasks.clear()
        self._backfill_task = None
        self._hash_backfill_task = None
        if pending:
            # 等被取消的后台任务真正退出，避免它们还握着 sqlite 句柄
            await asyncio.gather(*pending, return_exceptions=True)
        for tg_id, client in list(self._clients.items()):
            try:
                await client.stop()
            except Exception as e:  # noqa: BLE001
                log.warning("Kurigram Client %s 关闭失败: %s", tg_id, e)
        self._clients.clear()
        if self._wizard:
            try:
                await self._wizard["client"].disconnect()
            except Exception as e:  # noqa: BLE001
                log.debug("Kurigram 向导 client 断开失败: %s", e)
            self._wizard = None
        self._chmod_sessions()
        # 释放 sqlite 句柄：close() 是生命周期终点，切换/回滚都会新建实例，
        # 不复用本对象；不关的话 Windows 上 index.db 被占用，临时目录清理报 WinError 32
        self.index.close()

    async def reconnect_clients(self) -> Dict[str, Any]:
        """代理配置变更后重建全部 TG 连接：停掉现有 Client 并重新 start，
        新连接在 _make_client 时读生效代理（界面保存 > 环境变量 > 直连）。"""
        if getattr(self, "_reconnecting", False):
            return {"ok": False, "message": "正在重建 TG 连接，请稍候"}
        self._reconnecting = True
        try:
            await self.wizard_reset()
            n = len(self._clients)
            for tg_id, client in list(self._clients.items()):
                try:
                    await client.stop()
                except Exception as e:  # noqa: BLE001
                    log.warning("Kurigram Client %s 重连停机失败: %s", tg_id, e)
            self._clients.clear()
            self._client_sessions.clear()
            self._started = False
            await self.start()
            return {"ok": True,
                    "message": f"TG 连接已按当前代理重建（已登录账号 {len(self._clients)} 个）"}
        finally:
            self._reconnecting = False

    async def ping(self, ttl: float = 15.0) -> tuple:
        if not self.has_api_credentials() and self._client_factory is None:
            return False, "Kurigram 后端未配置 api_id/api_hash（设置页后端卡片填写）"
        # pm-006：ping 是页面渲染的一部分（/library/cloud、/ 都调），绝不能等整个
        # start 跑完 —— 冷启动时 start 里要拉起 Client，实测能把一次 ping 拖到 6.8s。
        # 这里最多等 0.25s：超时就先按「未就绪」返回，start 在后台继续跑。
        try:
            await asyncio.wait_for(asyncio.shield(self._ensure_started()), timeout=0.25)
        except asyncio.TimeoutError:
            pass
        if self._clients:
            return True, ""
        if self._session_names():
            return False, "Kurigram 账号连接失败，请查看日志或重新登录"
        return False, "Kurigram 后端尚未登录 Telegram 账号（账号页登录）"

    def backend_status(self) -> Dict[str, Any]:
        return {
            "backend": self.name,
            "accounts": len(self._clients),
            "hasApiCredentials": self.has_api_credentials(),
            "activeDownloads": self.index.active_download_count(),
            "backfill": self.index.backfill_summary(),
            "backfillRunning": bool(self._backfill_task
                                    and not self._backfill_task.done()),
            "sha256": {**self.index.sha256_stats(),
                       "backfillRunning": bool(
                           self._hash_backfill_task
                           and not self._hash_backfill_task.done()),
                       "backfilledThisRun": self._hash_backfill_done},
        }

    async def active_download_count(self) -> int:
        return self.index.active_download_count()

    def _client_for(self, telegram_id: Any = None) -> tuple:
        """(telegram_id, client)；指定账号优先，否则任一已连接账号。"""
        if telegram_id is not None:
            try:
                tg = int(telegram_id)
            except (TypeError, ValueError):
                tg = 0
            if tg in self._clients:
                return tg, self._clients[tg]
        for tg, client in self._clients.items():
            return tg, client
        return 0, None

    # ------------------------------------------------------------------
    # 增量监听 + 会话刷新 + 回填
    # ------------------------------------------------------------------
    def _register_handlers(self, tg_id: int, client: Any) -> None:
        if self._client_factory is not None and not hasattr(client, "add_handler"):
            return
        try:
            from pyrogram.handlers import (MessageHandler,
                                           EditedMessageHandler,
                                           DeletedMessagesHandler)
        except Exception:
            return

        async def _on_message(_client: Any, message: Any) -> None:
            try:
                self._index_message(tg_id, message)
            except Exception as e:  # noqa: BLE001
                log.debug("Kurigram 增量索引失败: %s", e)

        async def _on_deleted(_client: Any, messages: Any) -> None:
            for m in messages or []:
                chat = getattr(m, "chat", None)
                chat_id = int(getattr(chat, "id", 0) or 0)
                if chat_id:
                    self.index.delete_file_message(
                        tg_id, chat_id, int(getattr(m, "id", 0) or 0))

        try:
            client.add_handler(MessageHandler(_on_message))
            client.add_handler(EditedMessageHandler(_on_message))
            client.add_handler(DeletedMessagesHandler(_on_deleted))
        except Exception as e:  # noqa: BLE001
            log.warning("Kurigram handler 注册失败: %s", e)

    def _index_message(self, tg_id: int, message: Any,
                       force: bool = False) -> Optional[int]:
        """索引一条消息的文件记录。

        缓存白名单 = 管理会话显示开关：隐藏会话不索引（回填/增量/
        浏览现拉都走这里）；force=True 仅给显式下载/链接解析，
        下载台账需要落索引。会话元数据始终更新（面板要列全部）。
        """
        rec = message_to_file_rec(tg_id, message)
        if rec is None or not rec["chat_id"] or not rec["message_id"]:
            return None
        chat = getattr(message, "chat", None)
        if chat is not None:
            self.index.upsert_chat(
                tg_id, rec["chat_id"],
                title=str(getattr(chat, "title", "") or
                          getattr(chat, "first_name", "") or ""),
                chat_type=str(getattr(getattr(chat, "type", ""), "name", "")
                              or getattr(chat, "type", "") or ""),
                username=str(getattr(chat, "username", "") or ""))
        if not force and self._is_hidden(rec["chat_id"], tg_id):
            return None
        return self.index.upsert_file(rec)

    def _purge_hidden_cache(self) -> Dict[str, int]:
        """清扫全部隐藏会话的存量文件索引（启动时与开关关闭时共用）。"""
        total = {"chats": 0, "files": 0, "downloads": 0, "backfill": 0}
        seen = set()
        for acc in self.index.list_accounts():
            tg_id = int(acc["telegram_id"])
            for ch in self.index.list_chats(tg_id):
                cid = int(ch["chat_id"])
                if cid in seen or not self._is_hidden(cid, tg_id):
                    continue
                seen.add(cid)
                stats = self.index.purge_chat_cache(cid)
                total["chats"] += 1
                for k in ("files", "downloads", "backfill"):
                    total[k] += stats[k]
        # 索引里有文件但 chats 元数据缺失的隐藏会话也不能漏
        for row in self.index._query(
                "SELECT DISTINCT telegram_id, chat_id FROM files"):
            cid = int(row["chat_id"])
            if cid in seen or not self._is_hidden(cid, row["telegram_id"]):
                continue
            seen.add(cid)
            stats = self.index.purge_chat_cache(cid)
            total["chats"] += 1
            for k in ("files", "downloads", "backfill"):
                total[k] += stats[k]
        if total["files"] or total["backfill"]:
            log.info("Kurigram 缓存白名单清扫：隐藏会话 %d 个，"
                     "清文件索引 %d 条、下载任务 %d 条、回填状态 %d 条"
                     "（已下载完成记录保留）",
                     total["chats"], total["files"], total["downloads"],
                     total["backfill"])
        return total

    async def on_chat_visibility_changed(
            self, chat_ids: Any, shown: bool) -> Dict[str, Any]:
        """管理会话开关变更回调（routers/browse 调用，鸭子类型）。

        关（隐藏）：立即清该会话文件索引缓存（保留已下载完成）。
        开（显示）：触发该会话回填；chat_ids=None 表示全部恢复显示，
        只排一轮可见会话回填。批量打开很多时同理只排一轮。
        """
        ids: List[int] = []
        for c in chat_ids or []:
            try:
                ids.append(int(c))
            except (TypeError, ValueError):
                continue
        if not shown:
            total = {"files": 0, "downloads": 0, "backfill": 0}
            for cid in ids:
                stats = self.index.purge_chat_cache(cid)
                for k in total:
                    total[k] += stats[k]
            if total["files"] or total["backfill"]:
                log.info("Kurigram 隐藏会话清缓存：%d 个会话，清文件索引 "
                         "%d 条（已下载完成保留）", len(ids), total["files"])
            return {"ok": True, "purged": total}
        if chat_ids is None or len(ids) > 5:
            self._schedule_backfill(full=False)
        else:
            for cid in ids:
                self._schedule_backfill(full=False, chat_id=cid)
        return {"ok": True, "backfillScheduled": True}

    def _spawn_dialog_refresh(self, tg_id: int) -> None:
        task = asyncio.create_task(self._refresh_dialogs(tg_id))
        self._dialog_tasks.add(task)
        task.add_done_callback(self._dialog_tasks.discard)

    async def _refresh_dialogs(self, tg_id: int) -> None:
        _tg, client = self._client_for(tg_id)
        if client is None:
            return
        dialog_ids = []
        try:
            async for dialog in client.get_dialogs():
                chat = getattr(dialog, "chat", None)
                if chat is None or not getattr(chat, "id", None):
                    continue
                dialog_ids.append(int(chat.id))
                title = (getattr(chat, "title", "") or
                         " ".join(x for x in [getattr(chat, "first_name", ""),
                                              getattr(chat, "last_name", "")]
                                  if x).strip())
                self.index.upsert_chat(
                    tg_id, int(chat.id), title=str(title or ""),
                    chat_type=str(getattr(getattr(chat, "type", ""), "name", "")
                                  or getattr(chat, "type", "") or ""),
                    username=str(getattr(chat, "username", "") or ""))
        except Exception as e:  # noqa: BLE001
            log.warning("Kurigram 会话列表刷新失败 (%s): %s", tg_id, e)
            return
        # 旧黑名单→白名单迁移：dialog 全集 ∪ 索引里全部账号会话元数据
        # （多账号时单账号 dialog 不是全集，索引元数据补齐其余账号；
        # 新会话不在白名单 = 默认关，不回填不索引）。
        if self._is_hidden is is_chat_hidden:
            universe = list(dialog_ids)
            for acc in self.index.list_accounts():
                universe.extend(int(ch["chat_id"]) for ch in
                                self.index.list_chats(int(acc["telegram_id"])))
            if ensure_migrated(universe):
                self._purge_hidden_cache()

    def _schedule_backfill(self, full: bool = False,
                           telegram_id: Any = None,
                           chat_id: Any = None) -> None:
        # 队列化：回填进行中再打开某会话开关，请求不能被吞掉。
        job = (bool(full), telegram_id, chat_id)
        if job not in self._backfill_queue:
            self._backfill_queue.append(job)
        if self._backfill_task and not self._backfill_task.done():
            return
        self._backfill_task = asyncio.create_task(self._backfill_runner())

    async def _backfill_runner(self) -> None:
        while self._backfill_queue and self._started:
            full, telegram_id, chat_id = self._backfill_queue.pop(0)
            await self._backfill(full=full, telegram_id=telegram_id,
                                 chat_id=chat_id)

    async def start_backfill(self, full: bool = True, telegram_id: Any = None,
                             chat_id: Any = None) -> Dict[str, Any]:
        await self._ensure_started()
        self._backfill_pause.set()
        self._schedule_backfill(full=full, telegram_id=telegram_id,
                                chat_id=chat_id)
        return {"ok": True, "full": full,
                "running": bool(self._backfill_task
                                and not self._backfill_task.done())}

    def pause_backfill(self) -> Dict[str, Any]:
        self._backfill_pause.clear()
        return {"ok": True, "paused": True}

    def resume_backfill(self) -> Dict[str, Any]:
        self._backfill_pause.set()
        return {"ok": True, "paused": False}

    async def _backfill(self, full: bool = False, telegram_id: Any = None,
                        chat_id: Any = None) -> None:
        """限速分批回填历史文件进索引。

        full=False（首次启用默认）：每会话只扫最近 200 条消息；
        full=True（手动触发）：扫到底，进度落 backfill_state 可断点续。
        """
        recent_limit = 0 if full else 200
        targets = []
        for tg_id in list(self._clients):
            if telegram_id is not None and int(telegram_id) != tg_id:
                continue
            await self._refresh_dialogs(tg_id)
            for ch in self.index.list_chats(tg_id):
                if chat_id is not None and int(chat_id) != int(ch["chat_id"]):
                    continue
                # 缓存白名单：只回填显示中的会话（收藏永不隐藏，恒在内）
                if self._is_hidden(int(ch["chat_id"]), tg_id):
                    continue
                targets.append((tg_id, int(ch["chat_id"])))
        for tg_id, cid in targets:
            if not self._started:
                return
            if self._is_hidden(cid, tg_id):
                continue  # 回填途中被关掉开关：跳过，缓存已由回调清掉
            state = self.index.backfill_get(tg_id, cid)
            if full and state.get("done"):
                continue
            _tg, client = self._client_for(tg_id)
            if client is None:
                continue
            offset_id = int(state.get("oldest_message_id") or 0) if full else 0
            scanned = 0
            oldest = offset_id
            try:
                async for message in client.get_chat_history(
                        cid, limit=recent_limit, offset_id=offset_id or 0):
                    await self._backfill_pause.wait()
                    if not self._started:
                        return
                    self._index_message(tg_id, message)
                    scanned += 1
                    oldest = int(getattr(message, "id", 0) or oldest)
                    if scanned % 100 == 0:
                        self.index.backfill_put(tg_id, cid, oldest, 100,
                                                done=False)
                        await asyncio.sleep(0.5)  # 限速，防 FloodWait
                self.index.backfill_put(
                    tg_id, cid, oldest, scanned % 100,
                    done=bool(full))
            except Exception as e:  # noqa: BLE001
                wait = getattr(e, "value", None)
                log.warning("Kurigram 回填会话 %s 失败: %s", cid, e)
                if wait:
                    await asyncio.sleep(min(int(wait), 120))
        log.info("Kurigram 历史回填一轮完成 (full=%s)", full)

    # ------------------------------------------------------------------
    # 账号/会话/文件列表
    # ------------------------------------------------------------------
    async def list_telegrams(self, force: bool = False) -> List[Dict[str, Any]]:
        await self._ensure_started()
        out = []
        for acc in self.index.list_accounts():
            tg_id = int(acc["telegram_id"])
            connected = tg_id in self._clients
            out.append({
                "id": tg_id, "telegramId": tg_id,
                "name": acc.get("name") or acc.get("username") or "TG 账号",
                "username": acc.get("username") or "",
                "phoneNumber": acc.get("phone") or "",
                "authorized": bool(connected),
                "status": "active" if connected else "offline",
                "lastAuthorizationState": None if connected else
                {"constructor": 0},
            })
        return out

    async def list_telegrams_raw(self, authorized: Optional[str] = None
                                 ) -> List[Dict[str, Any]]:
        rows = await self.list_telegrams()
        if authorized == "false":
            return [r for r in rows if not r["authorized"]]
        if authorized == "true":
            return [r for r in rows if r["authorized"]]
        return rows

    async def link_telegram(self, force: bool = False) -> Optional[str]:
        await self._ensure_started()
        tg, _client = self._client_for()
        return str(tg) if tg else None

    async def list_chats(self, telegram_id: Any, force: bool = False
                         ) -> List[Dict[str, Any]]:
        await self._ensure_started()
        tg = int(telegram_id)
        if force or not self.index.list_chats(tg):
            await self._refresh_dialogs(tg)
        return [{
            "chatId": int(ch["chat_id"]), "id": int(ch["chat_id"]),
            "title": ch.get("title") or "聊天",
            "name": ch.get("title") or "聊天",
            "type": ch.get("chat_type") or "",
            "username": ch.get("username") or "",
            "telegramId": tg,
        } for ch in self.index.list_chats(tg)]

    async def _maybe_backfill_chat(self, tg: int, chat_id: int) -> None:
        """浏览某会话但索引为空时，按需回填该会话最近文件。

        隐藏会话不回填不索引：浏览走现拉（_live_list_files）。
        """
        if self._is_hidden(chat_id, tg):
            return
        if self.index.list_files(tg, chat_id, limit=1):
            return
        _tg, client = self._client_for(tg)
        if client is None:
            return
        try:
            scanned = 0
            async for message in client.get_chat_history(chat_id, limit=200):
                self._index_message(tg, message)
                scanned += 1
            log.info("Kurigram 按需回填会话 %s：%d 条", chat_id, scanned)
        except Exception as e:  # noqa: BLE001
            log.warning("Kurigram 按需回填失败 (%s): %s", chat_id, e)

    async def _live_list_files(self, tg: int, cid: int, type_: str,
                               limit: int, cursor: int = 0) -> tuple:
        """隐藏会话浏览现拉：直查历史组装记录，不落索引。

        已下载完成的保留记录按 unique_id 回填状态，卡片仍显示已下载；
        点下载时 start_download 会 force 建索引（显式动作）。
        返回 (files, next_cursor)。
        """
        _tg, client = self._client_for(tg)
        if client is None:
            return [], 0
        want_media = str(type_ or "media").lower() == "media"
        out: List[Dict[str, Any]] = []
        scanned = 0
        last_id = 0
        try:
            async for message in client.get_chat_history(
                    cid, limit=0, offset_id=int(cursor or 0)):
                scanned += 1
                last_id = int(getattr(message, "id", 0) or last_id)
                rec = message_to_file_rec(tg, message)
                if rec is not None:
                    if want_media:
                        match = rec["type"] in ("video", "photo", "animation")
                    else:
                        match = rec["type"] == str(type_).lower()
                    if match:
                        row = dict(rec)
                        row.update({"id": 0, "download_status": "idle",
                                    "downloaded_size": 0, "local_path": "",
                                    "completion_date": 0})
                        kept = self.index.find_file(
                            telegram_id=tg, chat_id=cid,
                            message_id=rec["message_id"])
                        if kept:
                            for k in ("id", "download_status",
                                      "downloaded_size", "local_path",
                                      "completion_date"):
                                row[k] = kept.get(k)
                        out.append(file_row_to_rec(row))
                        if len(out) >= int(limit):
                            break
                if scanned >= 1000:
                    break
        except Exception as e:  # noqa: BLE001
            log.warning("Kurigram 隐藏会话现拉失败 (%s): %s", cid, e)
        next_cursor = last_id if len(out) >= int(limit) else 0
        return out, next_cursor

    async def list_files(self, telegram_id: Any, chat_id: Any,
                         from_message_id: int = 0, type: str = "media",
                         download_status: str = "", force: bool = False
                         ) -> List[Dict[str, Any]]:
        await self._ensure_started()
        tg, cid = int(telegram_id), int(chat_id)
        if self._is_hidden(cid, tg):
            files, _next = await self._live_list_files(
                tg, cid, type, 500, cursor=int(from_message_id or 0))
            if download_status:
                files = [f for f in files
                         if f["downloadStatus"] == download_status]
            return files
        await self._maybe_backfill_chat(tg, cid)
        rows = self.index.list_files(
            tg, cid, type_=type, before_message_id=int(from_message_id or 0),
            download_status=download_status, limit=500)
        return [file_row_to_rec(r) for r in rows]

    async def list_chat_files_page(self, telegram_id: Any, chat_id: Any,
                                   type_: str = "media", limit: int = 30,
                                   cursor: int = 0) -> Any:
        await self._ensure_started()
        tg, cid = int(telegram_id), int(chat_id)
        if self._is_hidden(cid, tg):
            files, next_cursor = await self._live_list_files(
                tg, cid, type_, int(limit), cursor=int(cursor or 0))
            return {"files": files, "nextFromMessageId": next_cursor}
        await self._maybe_backfill_chat(tg, cid)
        rows = self.index.list_files(
            tg, cid, type_=type_, before_message_id=int(cursor or 0),
            limit=int(limit))
        files = [file_row_to_rec(r) for r in rows]
        next_cursor = files[-1]["messageId"] if len(files) >= int(limit) else 0
        return {"files": files, "nextFromMessageId": next_cursor}

    async def list_files_all_pages(self, telegram_id: Any, chat_id: Any,
                                   type: str = "media",
                                   download_status: str = "",
                                   force: bool = False, max_pages: int = 20
                                   ) -> List[Dict[str, Any]]:
        out: List[Dict[str, Any]] = []
        cursor = 0
        for _ in range(max_pages):
            page = await self.list_files(
                telegram_id, chat_id, from_message_id=cursor, type=type,
                download_status=download_status, force=force)
            if not page:
                break
            out.extend(page)
            cursor = int(page[-1]["messageId"])
            if len(page) < 500:
                break
        return out

    async def list_all_files(self, force: bool = False) -> List[Dict[str, Any]]:
        await self._ensure_started()
        return [file_row_to_rec(r) for r in self.index.list_all_files(limit=500)]

    async def list_all_files_page_info(self, force: bool = False) -> Any:
        await self._ensure_started()
        rows = self.index.list_all_files(limit=500)
        files = [file_row_to_rec(r) for r in rows]
        next_cursor = int(rows[-1]["id"]) if len(rows) >= 500 else 0
        return {"files": files, "nextFromMessageId": next_cursor}

    async def list_all_files_page(self, cursor: int) -> Any:
        rows = self.index.list_all_files(before_id=int(cursor or 0), limit=500)
        files = [file_row_to_rec(r) for r in rows]
        next_cursor = int(rows[-1]["id"]) if len(rows) >= 500 else 0
        return {"files": files, "nextFromMessageId": next_cursor}

    # ------------------------------------------------------------------
    # 下载引擎
    # ------------------------------------------------------------------
    def _semaphore(self, tg_id: int) -> asyncio.Semaphore:
        limit = self._auto_download_limit()
        if tg_id not in self._semaphores or \
                self._semaphore_limits.get(tg_id) != limit:
            self._semaphores[tg_id] = asyncio.Semaphore(limit)
            self._semaphore_limits[tg_id] = limit
        return self._semaphores[tg_id]

    def _download_dir(self, tg_id: int, type_: str, need_bytes: int = 0):
        """下载落盘目录。多盘配置时按 §7.4 选盘（容量预检）；所有盘都放不下 → None
        （调用方据此暂停任务并提示「盘不够了」，不删任何东西）。"""
        sub = {"video": "videos", "photo": "photos"}.get(type_, "files")
        # 多盘选盘（spec-storage-mode §7.4）：配了 TG_DATA_DIRS 时按「剩余最多/上次选择」
        # 选盘，相对数据盘根的目录结构原样保留；单盘未配置时与旧行为完全一致。
        base = self.download_root
        try:
            from services import multidisk
            if multidisk.disk_configured():
                last = multidisk.load_last_choice() or ""
                base = multidisk.pick_download_base(self.download_root, int(need_bytes or 0))
                if not base:
                    return None
                # §7.4.3：记住的盘满了/不够放 → 自动改落可用盘，并在任务日志写明（不中断、不报错）
                try:
                    odd = multidisk._owner_root(base) or ""
                    if last and odd and os.path.normpath(last) != os.path.normpath(odd):
                        _msg = (f"选盘：记住的盘 {last} 已满或空间不足，本次自动改落 {odd}")
                        log.info(_msg)
                        from core.logging import LOG_STORE as _LS
                        _LS.append("INFO", _msg)
                except Exception:  # noqa: BLE001
                    pass
        except Exception:
            base = self.download_root
        path = os.path.join(base, f"kurigram-{tg_id}", sub)
        os.makedirs(path, exist_ok=True)
        return path

    async def _publish_task(self, row: Dict[str, Any], status: str,
                            progress: int) -> None:
        uid = str(row.get("unique_id") or "")
        task_id = int(row["id"])
        if uid:
            h = hashlib.sha1(uid.encode()).hexdigest()[:12]
            task_id = int(h, 16) >> 4
        try:
            await self._publish("tasks", {
                "id": task_id, "status": status,
                "progress": int(progress),
                "filename": str(row.get("local_path") or
                                row.get("file_name") or uid),
            })
        except Exception:
            pass

    def update_local_path(self, uid: str, new_path: str) -> int:
        """多盘迁移后台账回写：把索引里该文件的 local_path 指向新路径。"""
        try:
            return int(self.index.set_file_local_path(uid, new_path) or 0)
        except Exception as e:  # noqa: BLE001
            log.warning("回写 local_path 失败 %s: %s", uid, e)
            return 0

    async def _resume_downloads(self) -> None:
        for task in self.index.list_downloads(states=("queued", "downloading")):
            row = self.index.get_file(int(task["file_row_id"]))
            if row:
                self._spawn_download(row)

    def _spawn_download(self, row: Dict[str, Any]) -> None:
        row_id = int(row["id"])
        existing = self._download_tasks.get(row_id)
        if existing and not existing.done():
            return
        self._download_tasks[row_id] = asyncio.create_task(
            self._run_download(row_id))

    @staticmethod
    def _sha256_file(path: str) -> str:
        h = hashlib.sha256()
        with open(path, "rb") as f:
            for chunk in iter(lambda: f.read(1024 * 1024), b""):
                h.update(chunk)
        return h.hexdigest()

    async def _hash_and_mark(self, row_id: int, path: str) -> str:
        """下载完成算 SHA-256 存索引；与已有完成记录同哈希则标记重复。"""
        try:
            digest = await asyncio.to_thread(self._sha256_file, path)
        except Exception as e:  # noqa: BLE001
            log.warning("SHA-256 计算失败 %s: %s", path, e)
            return ""
        self.index.set_file_sha256(row_id, digest)
        dup = self.index.find_by_sha256(digest, exclude_row_id=row_id)
        if dup:
            row = self.index.get_file(row_id) or {}
            try:
                extra = json.loads(row.get("extra") or "{}")
            except Exception:
                extra = {}
            extra["duplicateOf"] = {
                "uniqueId": dup.get("unique_id"),
                "filename": dup.get("file_name"),
                "localPath": dup.get("local_path")}
            self.index._execute(
                "UPDATE files SET extra=? WHERE id=?",
                (json.dumps(extra, ensure_ascii=False), int(row_id)))
            log.info("内容哈希重复: %s 与已有 %s 同哈希，已标记",
                     path, dup.get("local_path"))
        return digest

    def _schedule_hash_backfill(self) -> None:
        if self._hash_backfill_task and not self._hash_backfill_task.done():
            return
        self._hash_backfill_task = asyncio.create_task(self._hash_backfill())

    async def _hash_backfill(self) -> None:
        """存量已下载文件后台补算哈希：逐个算、间隔让行，不扫爆 IO。"""
        while self._started:
            rows = self.index.files_missing_sha256(limit=5)
            if not rows:
                return
            progressed = False
            for row in rows:
                if not self._started:
                    return
                path = str(row.get("local_path") or "")
                if path and os.path.exists(path):
                    await self._hash_and_mark(int(row["id"]), path)
                    self._hash_backfill_done += 1
                    progressed = True
                else:
                    # 本地已删（归档后清理）：标 '-' 避免每轮重试
                    self.index.set_file_sha256(int(row["id"]), "-")
                await asyncio.sleep(0.5)
            if not progressed:
                await asyncio.sleep(5)

    async def _run_download(self, row_id: int) -> None:
        row = self.index.get_file(row_id)
        if row is None:
            return
        tg_id = int(row["telegram_id"])
        async with self._semaphore(tg_id):
            row = self.index.get_file(row_id) or row
            if str(row.get("download_status") or "") == "paused" and \
                    row_id not in self._pause_requested:
                # 排队期间被暂停：不跑，释放并发槽
                return
            _tg, client = self._client_for(tg_id)
            if client is None:
                self.index.set_download_task(
                    row_id, state="error", error="账号未连接")
                self.index.set_download_state(row_id, "error")
                return
            _need = int(row.get("size") or 0)
            dest_dir = self._download_dir(tg_id, str(row.get("type") or "file"), _need)
            if not dest_dir:
                # §7.4.4：所有盘都不够放 → 该任务暂停并提示「盘不够了」，不删任何东西
                msg = "盘不够了：没有一块盘剩余空间足够放下这个文件（已暂停，腾出空间后点继续）"
                self.index.set_download_task(row_id, state="paused", error=msg)
                self.index.set_download_state(
                    row_id, "paused",
                    downloaded_size=int(row.get("downloaded_size") or 0))
                await self._publish_task(row, "paused", 0)
                log.warning("Kurigram 下载暂停（盘不够了）: %s", row.get("file_name") or row_id)
                try:
                    from services.notification_service import notify_disk_watermark_alert
                    notify_disk_watermark_alert(100.0, 85.0, 0.0, 1)
                except Exception:  # noqa: BLE001
                    pass
                return
            filename = _safe_filename(
                str(row.get("file_name") or ""),
                f"{row.get('unique_id') or row_id}.bin")
            dest = os.path.join(dest_dir, filename)
            if os.path.exists(dest) and \
                    os.path.getsize(dest) != int(row.get("size") or 0) and \
                    str(row.get("local_path") or "") != dest:
                stem, ext = os.path.splitext(filename)
                dest = os.path.join(
                    dest_dir, f"{stem}_{row['message_id']}{ext}")
            part = dest + ".part"
            total = int(row.get("size") or 0)
            done_bytes = os.path.getsize(part) if os.path.exists(part) else 0
            if total and done_bytes > total:
                os.remove(part)
                done_bytes = 0
            # 断点以 1MiB chunk 对齐：stream_media offset 按 chunk 跳
            chunk = 1024 * 1024
            offset_chunks = done_bytes // chunk
            if done_bytes % chunk:
                with open(part, "r+b") as f:
                    f.truncate(offset_chunks * chunk)
                done_bytes = offset_chunks * chunk
            pct0 = int(done_bytes * 100 / total) if total else 0
            self.index.set_download_task(
                row_id, state="downloading", progress=pct0,
                downloaded_size=done_bytes, local_path=dest)
            self.index.set_download_state(
                row_id, "downloading", downloaded_size=done_bytes,
                local_path=dest)
            await self._publish_task({**row, "local_path": dest},
                                     "download", pct0)
            last_pct = [pct0]
            try:
                if hasattr(client, "stream_media"):
                    with open(part, "ab") as f:
                        async for data in client.stream_media(
                                str(row.get("file_id") or ""),
                                offset=offset_chunks):
                            if row_id in self._pause_requested:
                                self._pause_requested.discard(row_id)
                                self.index.set_download_task(
                                    row_id, state="paused",
                                    progress=last_pct[0],
                                    downloaded_size=done_bytes,
                                    local_path=dest)
                                self.index.set_download_state(
                                    row_id, "paused",
                                    downloaded_size=done_bytes,
                                    local_path=dest)
                                await self._publish_task(
                                    {**row, "local_path": dest},
                                    "paused", last_pct[0])
                                log.info("Kurigram 下载已暂停: %s (%s/%s)",
                                         filename, done_bytes, total)
                                return
                            f.write(data)
                            done_bytes += len(data)
                            pct = int(done_bytes * 100 / total) if total else 0
                            if pct != last_pct[0]:
                                last_pct[0] = pct
                                self.index.set_download_task(
                                    row_id, progress=pct,
                                    downloaded_size=done_bytes)
                                self.index.set_download_state(
                                    row_id, "downloading",
                                    downloaded_size=done_bytes)
                                await self._publish_task(
                                    {**row, "local_path": dest},
                                    "download", pct)
                else:
                    loop = asyncio.get_running_loop()

                    def _progress(current: int, total_: int) -> None:
                        pct = int(current * 100 / total_) if total_ else 0
                        if pct != last_pct[0]:
                            last_pct[0] = pct
                            asyncio.run_coroutine_threadsafe(
                                self._publish_task(
                                    {**row, "local_path": dest},
                                    "download", pct), loop)
                    await client.download_media(
                        str(row.get("file_id") or ""), file_name=part,
                        progress=_progress)
                    done_bytes = os.path.getsize(part) \
                        if os.path.exists(part) else total
                if total and done_bytes != total:
                    raise RuntimeError(
                        f"下载不完整: {done_bytes}/{total} 字节")
                os.replace(part, dest)
                size = os.path.getsize(dest)
                self.index.set_download_task(
                    row_id, state="completed", progress=100,
                    downloaded_size=size, local_path=dest, error="")
                self.index.set_download_state(
                    row_id, "completed", downloaded_size=size,
                    local_path=dest, completion_date=int(_now()))
                await self._publish_task(
                    {**row, "local_path": dest}, "downloaded", 100)
                await self._hash_and_mark(row_id, dest)
                log.info("Kurigram 下载完成: %s", dest)
            except asyncio.CancelledError:
                self._pause_requested.discard(row_id)
                self.index.set_download_task(row_id, state="cancelled",
                                             error="用户取消")
                self.index.set_download_state(row_id, "idle",
                                              downloaded_size=0)
                for pth in (part,):
                    try:
                        if os.path.exists(pth):
                            os.remove(pth)
                    except OSError:
                        pass
                await self._publish_task(row, "pending", 0)
                raise
            except Exception as e:  # noqa: BLE001
                wait = getattr(e, "value", None)
                msg = f"FloodWait {wait}s" if wait else str(e)
                self.index.set_download_task(row_id, state="error", error=msg)
                self.index.set_download_state(row_id, "error")
                await self._publish_task(row, "failed", 0)
                log.warning("Kurigram 下载失败 %s: %s", filename, msg)
            finally:
                self._download_tasks.pop(row_id, None)

    def _resolve_payload_row(self, telegram_id: Any,
                             item: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        return self.index.find_file(
            telegram_id=item.get("telegramId", telegram_id),
            chat_id=item.get("chatId"), message_id=item.get("messageId"),
            unique_id=str(item.get("uniqueId") or ""),
            file_row_id=item.get("fileId") or item.get("id"))

    async def start_download(self, telegram_id: Any,
                             payload: Dict[str, Any]) -> Dict[str, Any]:
        await self._ensure_started()
        row = self._resolve_payload_row(telegram_id, payload or {})
        if row is None:
            # 索引里没有：先按 chat+message 回源建索引再下
            row = await self._fetch_and_index(
                telegram_id, (payload or {}).get("chatId"),
                (payload or {}).get("messageId"))
        if row is None:
            raise RuntimeError("文件不在 Kurigram 索引中，请先浏览该会话或回填")
        self._pause_requested.discard(int(row["id"]))
        self.index.upsert_download(row)
        self.index.set_download_state(int(row["id"]), "downloading",
                                      downloaded_size=0)
        self._spawn_download(row)
        return {"ok": True, "fileId": int(row["id"]),
                "uniqueId": row.get("unique_id")}

    async def start_download_multiple(self, payload: Dict[str, Any]
                                      ) -> Dict[str, Any]:
        files = (payload or {}).get("files") or []
        ok = 0
        errors = []
        for item in files:
            if not isinstance(item, dict):
                continue
            try:
                await self.start_download(item.get("telegramId"), item)
                ok += 1
            except Exception as e:  # noqa: BLE001
                errors.append(str(e))
        return {"ok": ok > 0 or not files, "count": ok, "errors": errors}

    async def cancel_download(self, telegram_id: Any,
                              payload: Dict[str, Any]) -> Dict[str, Any]:
        row = self._resolve_payload_row(telegram_id, payload or {})
        if row is None:
            return {"ok": False, "message": "任务不存在"}
        row_id = int(row["id"])
        task = self._download_tasks.get(row_id)
        if task and not task.done():
            task.cancel()
        else:
            self.index.set_download_task(row_id, state="cancelled",
                                         error="用户取消")
            self.index.set_download_state(row_id, "idle", downloaded_size=0)
        return {"ok": True}

    async def pause_download(self, telegram_id: Any,
                             payload: Dict[str, Any]) -> Dict[str, Any]:
        row = self._resolve_payload_row(telegram_id, payload or {})
        if row is None:
            return {"ok": False, "message": "任务不存在"}
        row_id = int(row["id"])
        task = self._download_tasks.get(row_id)
        if task and not task.done():
            self._pause_requested.add(row_id)
            return {"ok": True, "message": "正在暂停…"}
        self.index.upsert_download(row, state="paused")
        self.index.set_download_state(
            row_id, "paused",
            downloaded_size=int(row.get("downloaded_size") or 0))
        return {"ok": True, "message": "已暂停"}

    async def resume_download(self, telegram_id: Any,
                              payload: Dict[str, Any]) -> Dict[str, Any]:
        await self._ensure_started()
        row = self._resolve_payload_row(telegram_id, payload or {})
        if row is None:
            return {"ok": False, "message": "任务不存在"}
        row_id = int(row["id"])
        self._pause_requested.discard(row_id)
        self.index.upsert_download(row, state="queued")
        self.index.set_download_state(
            row_id, "downloading",
            downloaded_size=int(row.get("downloaded_size") or 0))
        self._spawn_download(self.index.get_file(row_id) or row)
        return {"ok": True, "message": "已继续下载"}

    async def upload_to_saved(self, telegram_id: Any, file_path: str,
                              filename: str = "",
                              progress: Any = None) -> Dict[str, Any]:
        """本地文件上传到收藏（Saved Messages），按类型分派并进索引。"""
        await self._ensure_started()
        tg, client = self._client_for(telegram_id)
        if client is None:
            return {"ok": False, "message": "Telegram 账号未连接"}
        size = os.path.getsize(file_path)
        if size > 2 * 1024 * 1024 * 1024:
            return {"ok": False,
                    "message": "文件超过 2GB，普通账号无法上传（Premium 上限 4GB）"}
        name = _safe_filename(filename or os.path.basename(file_path),
                              "upload.bin")
        ext = os.path.splitext(name)[1].lower()
        kwargs: Dict[str, Any] = {}
        if progress is not None:
            kwargs["progress"] = progress
        if ext in (".mp4", ".mov", ".mkv", ".webm", ".avi"):
            msg = await client.send_video("me", file_path, file_name=name,
                                          **kwargs)
        elif ext in (".jpg", ".jpeg", ".png", ".webp"):
            msg = await client.send_photo("me", file_path, **kwargs)
        elif ext in (".mp3", ".m4a", ".ogg", ".flac", ".wav"):
            msg = await client.send_audio("me", file_path, file_name=name,
                                          **kwargs)
        else:
            msg = await client.send_document("me", file_path, file_name=name,
                                             **kwargs)
        row_id = self._index_message(tg, msg, force=True)
        if row_id:
            digest = await asyncio.to_thread(self._sha256_file, file_path)
            self.index.set_file_sha256(row_id, digest)
        return {"ok": True, "messageId": int(getattr(msg, "id", 0) or 0),
                "filename": name, "size": size}

    async def remove_file(self, telegram_id: Any,
                          payload: Dict[str, Any]) -> Dict[str, Any]:
        row = self._resolve_payload_row(telegram_id, payload or {})
        if row is None:
            return {"ok": False, "message": "文件不存在"}
        row_id = int(row["id"])
        task = self._download_tasks.get(row_id)
        if task and not task.done():
            task.cancel()
        local = str(row.get("local_path") or "")
        if local and os.path.exists(local):
            try:
                os.remove(local)
            except OSError as e:
                log.warning("Kurigram 删除本地文件失败 %s: %s", local, e)
        self.index.delete_download(row_id)
        self.index.set_download_state(row_id, "idle", downloaded_size=0,
                                      local_path="", completion_date=0)
        return {"ok": True}

    async def _fetch_and_index(self, telegram_id: Any, chat_id: Any,
                               message_id: Any) -> Optional[Dict[str, Any]]:
        if chat_id is None or message_id is None:
            return None
        tg, client = self._client_for(telegram_id)
        if client is None:
            return None
        try:
            message = await client.get_messages(int(chat_id), int(message_id))
        except Exception as e:  # noqa: BLE001
            log.warning("Kurigram 回源消息失败: %s", e)
            return None
        if message is None:
            return None
        if isinstance(message, list):
            message = message[0] if message else None
            if message is None:
                return None
        # 显式下载动作：隐藏会话也落索引，下载台账需要
        row_id = self._index_message(tg, message, force=True)
        return self.index.get_file(row_id) if row_id else None

    # ------------------------------------------------------------------
    # 缩略图 / 链接解析
    # ------------------------------------------------------------------
    def _thumb_disk_path(self, uid: str) -> str:
        safe = re.sub(r"[^A-Za-z0-9_-]", "_", uid)
        return os.path.join(self.root_dir, "thumbs", safe + ".jpg")

    async def fetch_file_bytes(self, telegram_id: Any, unique_id: Any) -> tuple:
        await self._ensure_started()
        uid = str(unique_id)
        cached = self._thumb_cache.get(uid)
        if cached and cached[0] > time.monotonic():
            return cached[1], cached[2]
        # 磁盘缓存：缩略图不可变，重启后不重打 GetFile
        disk = self._thumb_disk_path(uid)
        try:
            with open(disk, "rb") as f:
                content = f.read()
            if content:
                self._cache_thumb(uid, content)
                return content, "image/jpeg"
        except OSError:
            pass
        task = self._thumb_inflight.get(uid)
        if task is None:
            task = asyncio.create_task(self._fetch_thumb_remote(uid, disk))
            self._thumb_inflight[uid] = task
            task.add_done_callback(
                lambda _t, u=uid: self._thumb_inflight.pop(u, None))
        return await asyncio.shield(task)

    def _cache_thumb(self, uid: str, content: bytes) -> None:
        if len(content) > 512 * 1024:
            return
        if len(self._thumb_cache) >= 160:
            self._thumb_cache.pop(next(iter(self._thumb_cache)), None)
        self._thumb_cache[uid] = (time.monotonic() + 3600, content,
                                  "image/jpeg")

    async def _fetch_thumb_remote(self, uid: str, disk: str) -> tuple:
        row = self.index.find_file(unique_id=uid)
        if row is None:
            raise RuntimeError("缩略图不在 Kurigram 索引中")
        tg, client = self._client_for(row["telegram_id"])
        if client is None:
            raise RuntimeError("Kurigram 账号未连接")
        is_thumb = uid == str(row.get("thumb_unique_id") or "")
        file_id = str(row.get("thumb_file_id") if is_thumb
                      else row.get("file_id") or "")
        if not file_id:
            file_id = str(row.get("file_id") or "")
        async with self._thumb_sem:
            buf = await asyncio.wait_for(
                client.download_media(file_id, in_memory=True), timeout=25)
        if buf is None:
            raise RuntimeError("缩略图下载失败")
        content = buf.getvalue() if hasattr(buf, "getvalue") else bytes(buf)
        self._cache_thumb(uid, content)
        if len(content) <= 512 * 1024:
            try:
                os.makedirs(os.path.dirname(disk), exist_ok=True)
                tmp = disk + f".tmp{os.getpid()}"
                with open(tmp, "wb") as f:
                    f.write(content)
                os.replace(tmp, disk)
            except OSError:
                pass
        return content, "image/jpeg"

    async def resolve_link(self, telegram_id: Any, link: str,
                           timeout: float = 90.0) -> List[Dict[str, Any]]:
        await self._ensure_started()
        tg, client = self._client_for(telegram_id)
        if client is None:
            raise RuntimeError("Kurigram 账号未连接，请先登录")
        chat_ref, message_id = self._parse_tme_link(link)
        if chat_ref is None:
            return []
        try:
            if message_id:
                message = await asyncio.wait_for(
                    client.get_messages(chat_ref, message_id), timeout)
            else:
                chat = await asyncio.wait_for(client.get_chat(chat_ref), timeout)
                return []
        except Exception as e:  # noqa: BLE001
            log.warning("Kurigram 解析链接失败 %s: %s", link, e)
            raise
        # 只缓存链接指向的当前文件本身（用户拍板）：不展开相册整组、
        # 不回填该会话、不索引同频道任何其他消息。目标在隐藏会话时
        # force 落这一条下载台账，下载完成后按已下载记录保留，
        # 但不因此把整个会话纳入缓存（回填/增量仍被白名单挡住）。
        if isinstance(message, list):
            message = next(
                (m for m in message
                 if int(getattr(m, "id", 0) or 0) == int(message_id)), None)
        if message is None:
            return []
        row_id = self._index_message(tg, message, force=True)
        if not row_id:
            return []
        row = self.index.get_file(row_id)
        return [file_row_to_rec(row)] if row else []

    @staticmethod
    def _parse_tme_link(link: str) -> tuple:
        """t.me 链接 → (chat_ref, message_id)。私密 c/ 链接转 -100 前缀。"""
        s = str(link or "").strip()
        m = re.search(r"(?:t\.me|telegram\.me|telegram\.dog)/(.+)$", s)
        path = m.group(1) if m else s.lstrip("/")
        path = path.split("?")[0].strip("/")
        parts = [p for p in path.split("/") if p]
        if not parts:
            return None, 0
        if parts[0] == "c" and len(parts) >= 3:
            # t.me/c/<internal>/<msg> 或 t.me/c/<internal>/<topic>/<msg>
            try:
                return int("-100" + parts[1]), int(parts[-1])
            except ValueError:
                return None, 0
        if parts[0].startswith("+") or parts[0] == "joinchat":
            return None, 0  # 邀请链接需先 join，解析阶段不自动加入
        if len(parts) >= 2 and parts[-1].isdigit():
            return parts[0], int(parts[-1])
        return parts[0], 0

    # ------------------------------------------------------------------
    # 具名方法（TDLib 直通的 Kurigram 实现，返回 TDLib 形状）
    # ------------------------------------------------------------------
    async def _history_messages(self, chat_id: Any, limit: int,
                                offset_id: int = 0) -> List[Any]:
        await self._ensure_started()
        _tg, client = self._client_for()
        if client is None:
            return []
        out = []
        async for message in client.get_chat_history(
                int(chat_id), limit=int(limit), offset_id=int(offset_id or 0)):
            out.append(message)
        return out

    async def get_chat_history(self, chat_id: Any, from_message_id: int = 0,
                               offset: int = 0, limit: int = 30,
                               only_local: bool = False,
                               timeout: float = 25.0) -> Any:
        msgs = await asyncio.wait_for(
            self._history_messages(chat_id, limit, from_message_id), timeout)
        tg, _c = self._client_for()
        for m in msgs:
            self._index_message(tg, m)
        return {"messages": [message_to_tdlib_dict(m) for m in msgs],
                "totalCount": len(msgs)}

    async def get_message(self, chat_id: Any, message_id: Any,
                          timeout: float = 20.0) -> Any:
        await self._ensure_started()
        tg, client = self._client_for()
        if client is None:
            return {}
        message = await asyncio.wait_for(
            client.get_messages(int(chat_id), int(message_id)), timeout)
        if isinstance(message, list):
            message = message[0] if message else None
        if message is None:
            return {}
        self._index_message(tg, message)
        return message_to_tdlib_dict(message)

    async def get_remote_file(self, remote_file_id: Any,
                              timeout: float = 20.0) -> Any:
        row = self.index.find_file(unique_id=str(remote_file_id))
        if row is None:
            return {}
        return {"id": str(remote_file_id),
                "uniqueId": str(row.get("unique_id") or ""),
                "size": int(row.get("size") or 0),
                "remote": {"uniqueId": str(row.get("unique_id") or ""),
                           "id": str(row.get("file_id") or "")}}

    async def download_file(self, file_id: Any, priority: int = 16,
                            offset: int = 0, limit: int = 0,
                            synchronous: bool = True,
                            timeout: float = 90.0) -> Any:
        """按 unique_id 下载单个文件（缩略图补图路径），返回 TDLib 形状。"""
        await self._ensure_started()
        row = self.index.find_file(unique_id=str(file_id))
        if row is None:
            return {"local": {"isDownloadingCompleted": False, "path": ""}}
        tg, client = self._client_for(row["telegram_id"])
        if client is None:
            return {"local": {"isDownloadingCompleted": False, "path": ""}}
        is_thumb = str(file_id) == str(row.get("thumb_unique_id") or "")
        fid = str(row.get("thumb_file_id") if is_thumb
                  else row.get("file_id") or "")
        thumb_dir = os.path.join(self.root_dir, "thumbs")
        os.makedirs(thumb_dir, exist_ok=True)
        dest = os.path.join(
            thumb_dir, _safe_filename(str(file_id), "thumb") + ".jpg")
        result = await asyncio.wait_for(
            client.download_media(fid, file_name=dest), timeout)
        final = str(result or dest)
        return {"local": {"isDownloadingCompleted": os.path.exists(final),
                          "path": final if os.path.exists(final) else ""}}

    async def send_text_message(self, chat_id: Any, text: str,
                                timeout: float = 15.0) -> Any:
        await self._ensure_started()
        _tg, client = self._client_for()
        if client is None:
            raise RuntimeError("Kurigram 账号未连接")
        # 通知走 Saved Messages：chat_id 传的是 telegram 账号 id 本身
        message = await asyncio.wait_for(
            client.send_message(int(chat_id), text), timeout)
        return {"id": int(getattr(message, "id", 0) or 0)}

    async def search_chat_messages(self, chat_id: Any, query: str = "t.me",
                                   offset_message_id: int = 0,
                                   limit: int = 30,
                                   timeout: float = 25.0) -> Any:
        await self._ensure_started()
        tg, client = self._client_for()
        if client is None:
            return {"messages": [], "totalCount": 0}

        async def _collect() -> List[Any]:
            out = []
            async for message in client.search_messages(
                    int(chat_id), query=query, limit=int(limit),
                    offset_id=int(offset_message_id or 0)):
                out.append(message)
            return out

        msgs = await asyncio.wait_for(_collect(), timeout)
        for m in msgs:
            self._index_message(tg, m)
        return {"messages": [message_to_tdlib_dict(m) for m in msgs],
                "totalCount": len(msgs)}

    async def probe_authorization_state(self) -> Dict[str, Any]:
        await self._ensure_started()
        return {"backend": self.name, "authorized": bool(self._clients),
                "accounts": len(self._clients)}

    async def telegram_create(self, proxy_name: Optional[str] = None
                              ) -> Dict[str, Any]:
        return {"id": None, "backend": self.name}

    async def api_call(self, method: str, params: Optional[Dict[str, Any]] = None,
                       timeout: float = 30.0) -> Any:
        raise RuntimeError(
            f"Kurigram 后端不支持 TDLib 直通方法 {method}，请用具名方法")

    async def telegram_api(self, method: str,
                           params: Optional[Dict[str, Any]] = None
                           ) -> Dict[str, Any]:
        raise RuntimeError(
            f"Kurigram 后端不支持 TDLib 直通方法 {method}，请用具名方法")

    # ------------------------------------------------------------------
    # 登录向导（Kurigram 模式；TDLib 模式走原 _tg_* 流程）
    # ------------------------------------------------------------------
    async def wizard_reset(self) -> None:
        if self._wizard:
            try:
                await self._wizard["client"].disconnect()
            except Exception:
                pass
            self._wizard = None

    async def wizard_send_code(self, phone: str) -> Dict[str, Any]:
        await self.wizard_reset()
        session_name = "account-%d" % int(_now())
        client = self._make_client(session_name)
        await client.connect()
        sent = await client.send_code(phone)
        self._wizard = {
            "client": client, "session_name": session_name, "phone": phone,
            "phone_code_hash": getattr(sent, "phone_code_hash", ""),
        }
        return {"ok": True, "state": "WAIT_CODE", "telegramId": None,
                "codeLength": 5}

    async def wizard_sign_in(self, code: str) -> Dict[str, Any]:
        if not self._wizard:
            return {"ok": False, "message": "登录会话尚未建立，请先发送验证码"}
        client = self._wizard["client"]
        try:
            user = await client.sign_in(
                self._wizard["phone"], self._wizard["phone_code_hash"], code)
        except Exception as e:  # noqa: BLE001
            name = type(e).__name__
            if "SessionPasswordNeeded" in name or "Password" in name and \
                    "Needed" in name:
                return {"ok": True, "state": "WAIT_PASSWORD",
                        "needPassword": True}
            if "PhoneCodeInvalid" in name or "PhoneCodeExpired" in name:
                return {"ok": False, "state": "WAIT_CODE",
                        "message": "验证码错误或已过期，请重新输入"}
            raise
        await self._wizard_finish(user)
        return {"ok": True, "state": "READY", "done": True}

    async def wizard_check_password(self, password: str) -> Dict[str, Any]:
        if not self._wizard:
            return {"ok": False, "message": "登录会话尚未建立，请先发送验证码"}
        client = self._wizard["client"]
        try:
            user = await client.check_password(password)
        except Exception as e:  # noqa: BLE001
            if "PasswordHashInvalid" in type(e).__name__:
                return {"ok": False, "state": "WAIT_PASSWORD",
                        "message": "两步验证密码错误，请重试"}
            raise
        await self._wizard_finish(user)
        return {"ok": True, "state": "READY", "done": True}

    async def _wizard_finish(self, user: Any) -> None:
        client = self._wizard["client"]
        session_name = self._wizard["session_name"]
        self._wizard = None
        try:
            await client.initialize()
        except Exception:
            pass
        me = user if getattr(user, "id", None) else await client.get_me()
        tg_id = int(getattr(me, "id", 0) or 0)
        self._clients[tg_id] = client
        self._client_sessions[tg_id] = session_name
        name = " ".join(x for x in [getattr(me, "first_name", ""),
                                    getattr(me, "last_name", "")] if x).strip()
        self.index.upsert_account(
            tg_id, name=name, username=str(getattr(me, "username", "") or ""),
            phone=str(getattr(me, "phone_number", "") or ""),
            session_name=session_name, authorized=True)
        self._register_handlers(tg_id, client)
        self._chmod_sessions()
        self._spawn_dialog_refresh(tg_id)
        self._schedule_backfill(full=False)
        log.info("Kurigram 新账号登录完成: %s (%s)", tg_id, name)

    # ------------------------------------------------------------------
    # 别名映射：旧 TDLib 台账 → Kurigram uid
    # ------------------------------------------------------------------
    def build_aliases_from_ledger(self) -> Dict[str, int]:
        """扫已下载台账+归档记录，按 chat+message / 文件名+大小建别名。

        切到 Kurigram 后调用一次（幂等）；切回 TDLib 时别名表反向可用
        （find_file 已支持用旧 uid 查 Kurigram 记录）。
        """
        matched = 0
        seen = 0
        records: List[Dict[str, Any]] = []
        try:
            from core.config import _DOWNLOADED_REGISTRY_FILE
            data = _read_json(_DOWNLOADED_REGISTRY_FILE, {})
            items = data.get("items") if isinstance(data, dict) else {}
            for uid, rec in (items or {}).items():
                if isinstance(rec, dict):
                    records.append({
                        "tdlib_uid": str(uid),
                        "file_name": str(rec.get("filename") or ""),
                        "size": int(rec.get("size") or 0),
                        "chat_id": rec.get("chat_id"),
                        "message_id": rec.get("msg_id"),
                    })
        except Exception as e:  # noqa: BLE001
            log.warning("别名映射：读已下载台账失败: %s", e)
        try:
            from core.config import _ARCHIVE_FILE
            data = _read_json(_ARCHIVE_FILE, {})
            jobs = data.values() if isinstance(data, dict) else data
            for job in jobs or []:
                if isinstance(job, dict) and job.get("unique_id"):
                    records.append({
                        "tdlib_uid": str(job["unique_id"]),
                        "file_name": str(job.get("filename") or
                                         job.get("raw_filename") or ""),
                        "size": int(job.get("size_bytes") or job.get("size") or 0),
                        "chat_id": job.get("chat_id") or job.get("chatId"),
                        "message_id": job.get("message_id") or job.get("msg_id"),
                    })
        except Exception as e:  # noqa: BLE001
            log.warning("别名映射：读归档记录失败: %s", e)
        for rec in records:
            seen += 1
            row = None
            source = ""
            if rec.get("chat_id") is not None and rec.get("message_id") is not None:
                rows = self.index._query(
                    "SELECT * FROM files WHERE chat_id=? AND message_id=?",
                    (int(rec["chat_id"]), int(rec["message_id"])))
                if rows:
                    row, source = rows[0], "chat_message"
            if row is None and rec.get("file_name") and rec.get("size"):
                rows = self.index._query(
                    "SELECT * FROM files WHERE file_name=? AND size=?",
                    (rec["file_name"], int(rec["size"])))
                if len(rows) == 1:
                    row, source = rows[0], "name_size"
            if row is not None and row.get("unique_id"):
                self.index.put_alias(
                    str(row["unique_id"]), rec["tdlib_uid"],
                    telegram_id=int(row["telegram_id"]),
                    chat_id=int(row["chat_id"]),
                    message_id=int(row["message_id"]),
                    file_name=rec["file_name"], size=int(rec["size"] or 0),
                    source=source)
                matched += 1
        log.info("Kurigram 别名映射：台账 %d 条，匹配 %d 条", seen, matched)
        return {"seen": seen, "matched": matched}
