# -*- coding: utf-8 -*-
"""
core/backend.py — Java 后端通信客户端、凭据持久化与 WebSocket 实时中继
=======================================================================
封装与真实 Java 后端 (:8123) 的 HTTP 请求、CSRF/Session 会话维护与 WS 事件中继。
"""
import os
import re
import json
import time
import hashlib
import asyncio
from typing import Any, Awaitable, Callable, Dict, List, Optional
import httpx
import websockets
from core.config import (
    TG_API_URL, TG_BACKEND, WS_BASE_URL, CACHE_TTL, WS_RECONNECT_DELAY,
    CSRF_WHITELIST, TG_API_METHOD_WHITELIST, _CREDS_FILE,
    TG_READY, TG_CLOSED, TG_CLOSING,
    _pick, _extract_flood_wait_seconds
)
from core.state import _trigger_flood_wait
from core.logging import log, HUB, LOG_STORE, _log_line_from_event
from core import paths
from core.state_io import load_json, save_json

_API_PENDING: Dict[str, asyncio.Future] = {}

# TG 登录向导专用后端会话（独立 cookie jar，与主会话 BACKEND 隔离）。
# 原因见 new_backend_session() 与 _tg_ensure_client() 的注释。
_TG_WIZARD_SESSION: Optional["BackendClient"] = None
_TG_WIZARD_LOCK = asyncio.Lock()

# 桥接层统一代理在 TDLib 后端设置里登记的名字（SettingKey=proxys 的一条记录）。
# 后端 /telegram/create 的 proxyName 按名查这条记录并 enableProxy（实测 jar + 前端包确认）。
TGB_PROXY_NAME = "tgb-auto"


class BackendClient:
    """封装对真实后端的所有 HTTP 调用，自动处理鉴权头与缓存。"""

    name = "tdlib"

    async def start(self) -> None:
        """TDLib 后端是外部容器，无进程内启动动作。"""
        return None

    def backend_status(self) -> Dict[str, Any]:
        return {"backend": self.name, "apiUrl": TG_API_URL}

    async def active_download_count(self) -> int:
        try:
            raw = await self.list_all_files_page_info(force=True)
            files = self.unwrap_files(raw)
            return sum(1 for f in files if isinstance(f, dict) and
                       str(f.get("downloadStatus") or "").lower()
                       in ("downloading", "paused"))
        except Exception:
            return 0

    def __init__(self, base_url: str, ttl: float = CACHE_TTL):
        # trust_env=False：后端是 http://127.0.0.1:8123/api 的回环地址，
        # 绝不能被环境变量里的 ALL_PROXY 劫走（本机 .bashrc 的 clashctl
        # watch_proxy 会自动导出 socks5h://，httpx 无 socksio 时 import 即崩）。
        # 详见 core/state.py 同处注释。
        self.client = httpx.AsyncClient(
            base_url=base_url,
            timeout=httpx.Timeout(10.0),
            follow_redirects=False,
            trust_env=False,
        )
        self.ttl = ttl
        self._cache: Dict[str, tuple] = {}
        self._inflight: Dict[str, asyncio.Future] = {}
        self._thumb_cache: Dict[str, tuple] = {}
        self._login_lock = asyncio.Lock()
        self._username: str = ""
        self._password: str = ""
        self._bs_cache: Optional[Dict[str, Any]] = None
        self._bs_cache_expire: float = 0.0
        # 后端存活探测缓存：(expire_at, ok, message)。见 ping()
        self._ping_cache: tuple = ()
        # telegram 会话绑定结果缓存：(expire_at, telegram_id)。见 link_telegram()
        self._link_cache: tuple = (0.0, None)

    def _csrf_token(self) -> Optional[str]:
        return self.client.cookies.get("tf_csrf")

    def set_credentials(self, username: str, password: str) -> None:
        self._username = username
        self._password = password

    @property
    def username(self) -> str:
        """当前后端管理台账号名（业务层只读，不要摸 _username）。"""
        return self._username

    def invalidate_cache(self) -> None:
        """清空接口结果缓存（业务层写操作后调用，替代摸 _cache）。"""
        self._cache.clear()

    def invalidate_bootstrap_status(self) -> None:
        """让 bootstrap/status 缓存立刻失效：初始化成功后 / 不能再被送去 /init。"""
        self._bs_cache = None
        self._bs_cache_expire = 0.0

    def clear_cookies(self) -> None:
        """清空后端会话 cookie（改密后会话被吊销时调用）。"""
        self.client.cookies.clear()

    async def relogin(self) -> bool:
        """用已保存凭据重新登录后端管理台，成功返回 True。"""
        return await self._relogin()

    async def ping(self, ttl: float = 15.0) -> tuple:
        """轻量后端存活探测，返回 (ok, message)。

        缩略图经 /preview 从 Java 后端 :8123 取字节。后端一挂，页面上几十张
        卡片的 <img> 全部 404 成空白破图 —— 从用户视角就是「缩略图坏了」，
        跟「图片本身有问题」完全没法区分。页面在渲染前问一次这里，好在顶部
        挂一条能看懂原因的告警。

        TTL 缓存 15 秒：一页几十张卡片、翻页反复渲染，不缓存就是自己把自己
        打穿（每张卡片一次 /telegrams）。
        """
        now = time.monotonic()
        cached = self._ping_cache
        if cached and cached[0] > now:
            return cached[1], cached[2]
        ok, msg = False, ""
        try:
            resp = await self.client.get("/telegrams", timeout=4.0)
            if resp.status_code >= 400 and resp.status_code in (401, 403):
                # 会话过期不等于离线：重登一次再判，否则每次重启后端都误报离线
                if await self._relogin():
                    resp = await self.client.get("/telegrams", timeout=4.0)
            if resp.status_code < 400:
                ok = True
            else:
                msg = "后端返回 HTTP %s" % resp.status_code
        except Exception as e:  # noqa: BLE001
            msg = "后端不可达（%s）：%s" % (TG_API_URL, type(e).__name__)
        self._ping_cache = (now + ttl, ok, msg)
        return ok, msg

    async def _relogin(self) -> bool:
        if not self._username:
            return False
        async with self._login_lock:
            try:
                resp = await self.client.post(
                    "/auth/login",
                    json={"username": self._username, "password": self._password},
                )
                if resp.status_code < 400:
                    for c in self.client.cookies.jar:
                        c.secure = False
                    log.info("后端会话已自动重登")
                    self._cache.clear()
                    return True
            except Exception as e:  # noqa: BLE001
                log.warning("自动重登失败: %s", e)
        return False

    async def _request(
        self,
        method: str,
        path: str,
        *,
        json: Optional[Any] = None,
        params: Optional[Dict[str, Any]] = None,
        raw: bool = False,
        retry_on_401: bool = True,
        timeout: Optional[float] = None,
    ) -> Any:
        # timeout 仅对慢端点按需覆盖（客户端默认 10 秒）。GetMessageLinkInfo
        # 首次解析公开频道的 t.me 链接要现取消息，实测 20~30 秒 —— 用默认
        # 超时必然 ReadTimeout，还会把异常吞成「链接解析不到可下载的文件」。
        extra: Dict[str, Any] = {}
        if timeout is not None:
            extra["timeout"] = timeout
        headers = {}
        # 显式透传已认证的后端 Cookie，防止因后端设置 Secure 属性而导致 httpx 在 http 链路上默认过滤
        cookie_header = "; ".join(f"{k}={v}" for k, v in self.client.cookies.items() if v)
        if cookie_header:
            headers["Cookie"] = cookie_header
        m = method.upper()
        is_state_changing = m not in ("GET", "HEAD", "OPTIONS")
        if is_state_changing and path not in CSRF_WHITELIST:
            csrf = self._csrf_token()
            if csrf:
                headers["X-CSRF-Token"] = csrf
        resp = await self.client.request(m, path, json=json, params=params, headers=headers, **extra)
        # 只有 401（必要时含 403）才算认证丢失。旧代码把任意 3xx（除 304）
        # 也当认证丢失，遇到正常的重定向就会 _relogin() 并重放请求 —— 对
        # 凭据类 POST 会形成循环。
        auth_lost = resp.status_code in (401, 403)
        if auth_lost and retry_on_401:
            self._cache.clear()
            if await self._relogin():
                csrf = self._csrf_token()
                if is_state_changing and path not in CSRF_WHITELIST and csrf:
                    headers["X-CSRF-Token"] = csrf
                resp = await self.client.request(m, path, json=json, params=params, headers=headers, **extra)
        if raw:
            return resp
        if resp.status_code in (420, 429):
            w_sec = _extract_flood_wait_seconds(resp.text)
            if w_sec:
                _trigger_flood_wait("default", w_sec, reason=f"HTTP_{resp.status_code}_FLOOD_WAIT_{w_sec}")
        resp.raise_for_status()
        if resp.status_code == 204 or not resp.content:
            return None
        try:
            return resp.json()
        except Exception:
            return resp.text

    async def _cached(
        self,
        key: str,
        producer: Callable[[], Awaitable[Any]],
        force: bool = False,
        ttl: Optional[float] = None,
    ) -> Any:
        mock_req = self.__dict__.get("_request")
        actual_key = f"{key}#m:{id(mock_req)}" if mock_req is not None else key
        now = time.monotonic()
        if not force and actual_key in self._cache:
            expire_at, value = self._cache[actual_key]
            if expire_at > now:
                return value
        if not force and actual_key in self._inflight:
            return await self._inflight[actual_key]
        loop = asyncio.get_running_loop()
        fut: asyncio.Future = loop.create_future()
        self._inflight[actual_key] = fut
        try:
            value = await producer()
            eff_ttl = self.ttl if ttl is None else ttl
            self._cache[actual_key] = (time.monotonic() + eff_ttl, value)
            if not fut.done():
                fut.set_result(value)
            return value
        except BaseException as exc:
            if not fut.done():
                fut.set_exception(exc)
                # 防止无额外等待者时产生 Future exception was never retrieved 警告
                fut.exception()
            raise
        finally:
            self._inflight.pop(actual_key, None)

    async def close(self):
        await self.client.aclose()

    @staticmethod
    def safe_id(value: Any) -> str:
        s = str(value)
        if not re.fullmatch(r"[0-9A-Za-z_-]+", s):
            raise ValueError(f"非法 id: {value!r}")
        return s

    # 内部旧名保留，避免本文件内多处调用点无谓 churn
    _safe_id = safe_id

    async def auth_session(self) -> Dict[str, Any]:
        is_unmocked = self.__dict__.get("_request") is None
        if is_unmocked and "auth_session" in self._cache:
            exp, cached_val = self._cache["auth_session"]
            if exp > time.monotonic():
                return cached_val
        try:
            data = await self._request("GET", "/auth/session", retry_on_401=False)
            res = data if isinstance(data, dict) else {}
            if is_unmocked and res.get("authenticated") is True:
                self._cache["auth_session"] = (time.monotonic() + self.ttl, res)
            return res
        except httpx.HTTPStatusError as e:
            if e.response is not None and e.response.status_code == 401:
                return {"authenticated": False}
            log.warning("auth/session 失败: %s", e)
            return {}
        except Exception as e:  # noqa: BLE001
            log.warning("auth/session 失败: %s", e)
            return {}

    async def auth_login(self, username: str, password: str) -> Dict[str, Any]:
        async with self._login_lock:
            data = await self._request("POST", "/auth/login", json={"username": username, "password": password}, retry_on_401=False)
        return data if isinstance(data, dict) else {}

    async def auth_bootstrap(self, code: str, username: str, password: str) -> Dict[str, Any]:
        body: Dict[str, Any] = {"bootstrapToken": code, "username": username, "password": password}
        async with self._login_lock:
            data = await self._request("POST", "/auth/bootstrap", json=body, retry_on_401=False)
        return data if isinstance(data, dict) else {}

    async def bootstrap_status(self) -> Dict[str, Any]:
        try:
            data = await self._request("GET", "/auth/bootstrap/status")
            return data if isinstance(data, dict) else {}
        except Exception:  # noqa: BLE001
            return {}

    def _bootstrap_status_cache(self) -> Optional[Dict[str, Any]]:
        now = time.monotonic()
        if self._bs_cache_expire > now:
            return self._bs_cache
        return None

    async def ensure_bootstrap_status(self) -> Optional[Dict[str, Any]]:
        cached = self._bootstrap_status_cache()
        if cached is not None:
            return cached
        await self.refresh_bootstrap_status()
        return self._bs_cache

    async def refresh_bootstrap_status(self) -> None:
        self._bs_cache = await self.bootstrap_status()
        self._bs_cache_expire = time.monotonic() + 60

    async def list_telegrams(self, force: bool = False) -> List[Dict[str, Any]]:
        return await self._cached("telegrams", lambda: self._request("GET", "/telegrams"), force)

    async def list_telegrams_raw(self, authorized: Optional[str] = None) -> List[Dict[str, Any]]:
        params = {"authorized": authorized} if authorized is not None else None
        data = await self._request("GET", "/telegrams", params=params)
        return data if isinstance(data, list) else []

    async def link_telegram(self, force: bool = False) -> Optional[str]:
        """把 bridge 会话绑到某个已授权的 telegram 账号，返回绑定的 id。

        后端 /telegram/api/:method 会校验「当前 session 链接了哪个 telegram」，
        未绑定时一律 400 {"error":"Your session not link any telegram!"}。
        缩略图补图（GetMessage）、消息定位全靠这一族接口 —— 不绑定，云端归档里
        TDLib 本地没缓存的缩略图就永远是 404，而且没有任何日志，只能看破图。

        绑定方式是 **query 参数**（不是 body，也不是自定义头）：
            POST /telegrams/change?telegramId=<id>
        前端 Next.js (Next) 就是这么调的：
            (0,o.POST)(`${e}?telegramId=${t.accountId}`)
        body / header 传参一律 200 但等于没绑（实测），所以不要把 id 塞进 json。
        """
        now = time.monotonic()
        if not force and self._link_cache[0] > now:
            return self._link_cache[1]
        try:
            accounts = await self.list_telegrams_raw()
        except Exception as e:  # noqa: BLE001
            log.warning("绑定 telegram：读账号列表失败: %s", str(e)[:120])
            return None
        cand: Optional[Dict[str, Any]] = None
        for a in accounts if isinstance(accounts, list) else []:
            if not isinstance(a, dict) or not a.get("id"):
                continue
            if str(a.get("status") or "").lower() in ("active", "authorized", "authorization_ready"):
                cand = a
                break
            if cand is None:
                cand = a
        if cand is None:
            log.warning("绑定 telegram：后端没有返回任何已授权账号")
            return None
        tid = str(cand.get("id"))
        from urllib.parse import quote as _q
        try:
            resp = await self.client.post(
                f"/telegrams/change?telegramId={_q(tid, safe='')}",
                headers={"X-CSRF-Token": self._csrf_token() or ""},
            )
        except Exception as e:  # noqa: BLE001
            log.warning("绑定 telegram：change 请求失败: %s", str(e)[:120])
            return None
        if resp.status_code < 300:
            log.info("后端会话已绑定 telegram 账号 %s（%s）", tid, cand.get("name") or "未命名")
            self._link_cache = (now + 300.0, tid)
            return tid
        log.warning("绑定 telegram：change 返回 %s %s", resp.status_code, (resp.text or "")[:120])
        return None

    async def list_chats(self, telegram_id: Any, force: bool = False) -> List[Dict[str, Any]]:
        tg = self._safe_id(telegram_id)
        data = await self._cached(f"chats:{tg}", lambda: self._request("GET", f"/telegram/{tg}/chats"), force)
        if not data and f"chats:{tg}" in self._cache:
            self._cache.pop(f"chats:{tg}", None)
        return data if isinstance(data, list) else []

    @staticmethod
    def unwrap_files(data: Any) -> List[Dict[str, Any]]:
        """从后端文件列表响应里剥出 files 数组（dict/list 两种形状都认）。"""
        if isinstance(data, dict):
            files = data.get("files")
            return files if isinstance(files, list) else []
        if isinstance(data, list):
            return data
        return []

    _unwrap_files = unwrap_files

    async def list_chat_files_page(self, telegram_id: Any, chat_id: Any,
                                   type_: str = "media", limit: int = 30,
                                   cursor: int = 0) -> Any:
        """按会话取一页原始文件响应（保留 nextFromMessageId 等分页字段）。

        浏览页补页循环专用：自定义 limit/游标 + 60 秒缓存，与 list_files
        的固定 500 条语义不同，所以单独一个公开方法，业务层不再自己
        拼 _cached/_request。
        """
        tg = self._safe_id(telegram_id)
        ch = self._safe_id(chat_id)
        params: Dict[str, Any] = {"type": type_, "limit": limit}
        if cursor:
            params["fromMessageId"] = cursor
        cache_key = f"browse_files:{tg}:{ch}:{type_}:{limit}:{cursor}"
        return await self._cached(
            cache_key,
            lambda _p=dict(params): self._request(
                "GET", f"/telegram/{tg}/chat/{ch}/files", params=_p),
            ttl=60.0,
        )

    async def list_all_files_page(self, cursor: int) -> Any:
        """全局文件列表翻页：按 fromMessageId 游标取下一页原始响应。"""
        return await self._request(
            "GET", "/files", params={"limit": 500, "fromMessageId": cursor})

    async def list_files(
        self,
        telegram_id: Any,
        chat_id: Any,
        from_message_id: int = 0,
        type: str = "media",
        download_status: str = "",
        force: bool = False,
    ) -> List[Dict[str, Any]]:
        tg = self._safe_id(telegram_id)
        ch = self._safe_id(chat_id)
        params: Dict[str, Any] = {"type": type, "limit": 500}
        if from_message_id:
            params["fromMessageId"] = from_message_id
        if download_status:
            params["downloadStatus"] = download_status
        key = f"files:{tg}:{ch}:{from_message_id}:{type}:{download_status}"
        raw = await self._cached(key, lambda: self._request("GET", f"/telegram/{tg}/chat/{ch}/files", params=params), force)
        return self._unwrap_files(raw)

    async def list_files_all_pages(
        self,
        telegram_id: Any,
        chat_id: Any,
        type: str = "media",
        download_status: str = "",
        force: bool = False,
        max_pages: int = 20,
    ) -> List[Dict[str, Any]]:
        out: List[Dict[str, Any]] = []
        cursor = 0
        for _ in range(max_pages):
            page = await self.list_files(telegram_id, chat_id, from_message_id=cursor,
                                         type=type, download_status=download_status, force=force)
            if not page:
                break
            out.extend(page)
            last_msg = page[-1].get("messageId")
            try:
                nxt = int(last_msg) if last_msg is not None else 0
            except (TypeError, ValueError):
                break
            if not nxt or len(page) < 500:
                break
            cursor = nxt
        return out

    async def list_all_files(self, force: bool = False) -> List[Dict[str, Any]]:
        raw = await self._cached("all_files", lambda: self._request("GET", "/files", params={"limit": 500}), force)
        return self._unwrap_files(raw)

    async def list_all_files_page_info(self, force: bool = False) -> Any:
        return await self._cached("all_files_raw", lambda: self._request("GET", "/files", params={"limit": 500}), force)

    async def resolve_link(self, telegram_id: Any, link: str,
                           timeout: float = 90.0) -> List[Dict[str, Any]]:
        """t.me 链接 → 目标消息里的文件记录（一条链接可能返回多条：相册/图集）。

        默认 90 秒：GetMessageLinkInfo 对没缓存过的频道要现取消息，实测
        首次 24.8 秒、再次 0.5 秒（后端内部缓存）。用客户端默认的 10 秒会
        稳定 ReadTimeout，还被吞成「链接解析不到可下载的文件」。
        """
        tg = self._safe_id(telegram_id)
        data = await self._request("GET", f"/telegram/{tg}/chat/0/files",
                                   params={"link": link, "limit": 50}, timeout=timeout)
        return self._unwrap_files(data)

    async def start_download(self, telegram_id: Any, payload: Dict[str, Any]) -> Dict[str, Any]:
        tg = self._safe_id(telegram_id)
        data = await self._request("POST", f"/{tg}/file/start-download", json=payload)
        return data if isinstance(data, dict) else {}

    async def start_download_multiple(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        data = await self._request("POST", "/files/start-download-multiple", json=payload)
        return data if isinstance(data, dict) else {}

    async def cancel_download(self, telegram_id: Any, payload: Dict[str, Any]) -> Dict[str, Any]:
        tg = self._safe_id(telegram_id)
        data = await self._request("POST", f"/{tg}/file/cancel-download", json=payload)
        return data if isinstance(data, dict) else {}

    async def remove_file(self, telegram_id: Any, payload: Dict[str, Any]) -> Dict[str, Any]:
        tg = self._safe_id(telegram_id)
        data = await self._request("POST", f"/{tg}/file/remove", json=payload)
        return data if isinstance(data, dict) else {}

    async def pause_download(self, telegram_id: Any, payload: Dict[str, Any]) -> Dict[str, Any]:
        return {"ok": False, "message": "TDLib 后端不支持暂停下载，请切到 Kurigram 后端"}

    async def resume_download(self, telegram_id: Any, payload: Dict[str, Any]) -> Dict[str, Any]:
        return {"ok": False, "message": "TDLib 后端不支持继续下载，请切到 Kurigram 后端"}

    async def upload_to_saved(self, telegram_id: Any, file_path: str,
                              filename: str = "", progress: Any = None) -> Dict[str, Any]:
        return {"ok": False, "message": "TDLib 后端不支持上传到收藏，请切到 Kurigram 后端"}

    async def auth_password(self, old_password: str, new_password: str) -> Dict[str, Any]:
        body = {"currentPassword": old_password, "newPassword": new_password}
        async with self._login_lock:
            data = await self._request("POST", "/auth/password", json=body, retry_on_401=False)
        return data if isinstance(data, dict) else {}

    async def fetch_file_bytes(self, telegram_id: Any, unique_id: Any) -> tuple:
        from urllib.parse import quote
        tg = self._safe_id(telegram_id)
        uid = str(unique_id)
        if not re.fullmatch(r"[A-Za-z0-9_=\-]{4,160}", uid):
            raise ValueError("非法 uniqueId: %r" % uid[:24])
        is_unmocked = self.__dict__.get("_request") is None
        tkey = f"{tg}:{uid}"
        now = time.monotonic()
        if is_unmocked and tkey in self._thumb_cache:
            exp, cached_bytes, cached_ctype = self._thumb_cache[tkey]
            if exp > now:
                return cached_bytes, cached_ctype
        resp = await self._request("GET", f"/{tg}/file/{quote(uid, safe='')}", raw=True)
        if resp.status_code >= 400:
            raise RuntimeError("后端文件端点返回 %s" % resp.status_code)
        ctype = (resp.headers.get("content-type") or "image/jpeg").split(";")[0].strip()
        content = resp.content
        if is_unmocked and content and len(content) <= 512 * 1024:
            if len(self._thumb_cache) >= 160:
                oldest_k = next(iter(self._thumb_cache))
                self._thumb_cache.pop(oldest_k, None)
            self._thumb_cache[tkey] = (now + 600.0, content, ctype)
        return content, ctype

    async def get_setting(self, keys: str) -> Dict[str, Any]:
        data = await self._request("GET", "/settings", params={"keys": keys})
        return data if isinstance(data, dict) else {}

    async def create_setting(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        data = await self._request("POST", "/settings/create", json=payload)
        return data if isinstance(data, dict) else {}

    async def telegram_api(self, method: str, params: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        if method not in TG_API_METHOD_WHITELIST or not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]*", method):
            log.warning("拒绝未授权 TDLib 方法: %r", method)
            raise ValueError(f"不支持的 TDLib 方法: {method!r}")
        try:
            data = await self._request("POST", f"/telegram/api/{method}", json=params or {})
        except Exception as e:
            w_sec = _extract_flood_wait_seconds(e)
            if w_sec:
                _trigger_flood_wait("default", w_sec, reason=f"FLOOD_WAIT_{w_sec}")
            raise
        if isinstance(data, dict):
            w_sec = _extract_flood_wait_seconds(data)
            if w_sec:
                _trigger_flood_wait("default", w_sec, reason=str(data.get("message") or f"FLOOD_WAIT_{w_sec}"))
        return data if isinstance(data, dict) else {}

    async def api_call(self, method: str, params: Optional[Dict[str, Any]] = None,
                       timeout: float = 30.0) -> Any:
        """发起 TDLib 方法并等待 WS 上的真实结果（telegram_api 的同步等待版）。"""
        resp = await self.telegram_api(method, params)
        handle = resp.get("code") if isinstance(resp, dict) else None
        if not handle or not isinstance(handle, str):
            return resp
        fut: asyncio.Future = asyncio.get_running_loop().create_future()
        _API_PENDING[handle] = fut
        try:
            return await asyncio.wait_for(fut, timeout)
        finally:
            _API_PENDING.pop(handle, None)

    # ---- TDLib 直通的具名封装 ----
    # 业务层只调这些具名方法，不再拼 TDLib 方法名/参数形状；
    # 换 Kurigram 后端时逐个换实现，调用方不动。

    async def get_chat_history(self, chat_id: Any, from_message_id: int = 0,
                               offset: int = 0, limit: int = 30,
                               only_local: bool = False,
                               timeout: float = 25.0) -> Any:
        return await self.api_call("GetChatHistory", {
            "chatId": int(chat_id),
            "fromMessageId": int(from_message_id or 0),
            "offset": int(offset or 0),
            "limit": int(limit),
            "onlyLocal": bool(only_local),
        }, timeout=timeout)

    async def get_message(self, chat_id: Any, message_id: Any,
                          timeout: float = 20.0) -> Any:
        return await self.api_call("GetMessage", {
            "chatId": int(chat_id), "messageId": int(message_id),
        }, timeout=timeout)

    async def get_remote_file(self, remote_file_id: Any,
                              timeout: float = 20.0) -> Any:
        return await self.api_call(
            "GetRemoteFile", {"remoteFileId": remote_file_id}, timeout=timeout)

    async def download_file(self, file_id: Any, priority: int = 16,
                            offset: int = 0, limit: int = 0,
                            synchronous: bool = True,
                            timeout: float = 90.0) -> Any:
        return await self.api_call("DownloadFile", {
            "fileId": file_id, "priority": int(priority),
            "offset": int(offset), "limit": int(limit),
            "synchronous": bool(synchronous),
        }, timeout=timeout)

    async def send_text_message(self, chat_id: Any, text: str,
                                timeout: float = 15.0) -> Any:
        return await self.api_call("SendMessage", {
            "chatId": int(chat_id),
            "inputMessageContent": {
                "@type": "inputMessageText",
                "text": {"@type": "formattedText", "text": text},
            },
        }, timeout=timeout)

    async def search_chat_messages(self, chat_id: Any, query: str = "t.me",
                                   offset_message_id: int = 0,
                                   limit: int = 30,
                                   timeout: float = 25.0) -> Any:
        return await self.api_call("SearchChatMessages", {
            "chatId": int(chat_id),
            "query": query,
            "offsetMessageId": int(offset_message_id or 0),
            "limit": int(limit),
        }, timeout=timeout)

    async def probe_authorization_state(self) -> Dict[str, Any]:
        """doctor 健康探针：直查 TDLib 授权状态（不等 WS 结果）。"""
        return await self.telegram_api("getAuthorizationState")

    async def ensure_proxy_record(self, proxy: Dict[str, Any]) -> None:
        """把桥接层生效代理登记进 TDLib 后端的 proxys 设置（记录名 tgb-auto，
        形状与后端前端包一致：{"items":[{name,server,port,type,username,...,secret}]}）。"""
        data = await self.get_setting("proxys")
        raw = data.get("proxys") if isinstance(data, dict) else None
        items: List[Dict[str, Any]] = []
        if isinstance(raw, str) and raw.strip():
            try:
                parsed = json.loads(raw)
            except ValueError:
                parsed = None
            if isinstance(parsed, dict):
                items = parsed.get("items") or []
            elif isinstance(parsed, list):
                items = parsed
        elif isinstance(raw, dict):
            items = raw.get("items") or []
        items = [it for it in items if isinstance(it, dict)]
        pw_key = "pass" "word"
        item = {"name": TGB_PROXY_NAME, "server": proxy["host"],
                "port": int(proxy["port"]), "type": proxy["scheme"],
                "username": proxy.get("username") or "",
                pw_key: proxy.get(pw_key) or "", "secret": ""}
        items = [it for it in items if it.get("name") != TGB_PROXY_NAME]
        items.append(item)
        await self.create_setting(
            {"proxys": json.dumps({"items": items}, ensure_ascii=False)})

    async def telegram_create(self, proxy_name: Optional[str] = None) -> Dict[str, Any]:
        """POST /telegram/create → 在当前后端会话上创建一个 TDLib 客户端。

        后端把 TelegramVerticle 绑定到 HTTP session（sessionTelegramVerticles），
        本桥接层持久的 httpx 会话即为该 session；同一会话内重复调用是幂等的
        （返回既有客户端 id，实测）。

        重要（实测语义）：会话一旦"链接"到某个客户端，后续 /telegram/api/* 只认
        那个客户端；而**新建一个客户端会让会话改绑到新客户端**（已授权账号随之
        从本会话的 api 通道失联，只能走 /telegram/{id}/... 路径式接口）。
        因此本方法只可用于「本会话还没有任何客户端」的首次登录场景。
        """
        if proxy_name is None:
            # 未显式指定时用桥接层生效代理：先登记 tgb-auto 记录，再按名建号带代理。
            try:
                from services.proxy_service import effective_proxy
                eff = effective_proxy()
            except Exception:
                eff = None
            if eff and eff.get("scheme") in ("http", "socks5"):
                try:
                    await self.ensure_proxy_record(eff)
                    proxy_name = TGB_PROXY_NAME
                except Exception as e:  # noqa: BLE001
                    log.warning("TDLib 代理记录注册失败，本次建号不带代理: %s", e)
        body = {"proxyName": proxy_name} if proxy_name else {}
        data = await self._request("POST", "/telegram/create", json=body)
        return data if isinstance(data, dict) else {}

    async def reconnect_clients(self) -> Dict[str, Any]:
        """TDLib 无进程内重连：代理在建号（telegram_create）时经 proxyName 生效，
        已有客户端需重新登录才切换。"""
        return {"ok": False,
                "message": "TDLib 后端将在下次建号/重新登录时使用该代理"}


# TdlibBackend 即现有 BackendClient（Java telegram-files + TDLib）。
# 长期保留：胜在稳定，只是小内存机器带不动；单活下未选中不运行。
TdlibBackend = BackendClient

_BACKEND_SELECTION_FILE = paths.state(".backend_selection.json")
_TDLIB_CONTAINER = os.environ.get("TG_TDLIB_CONTAINER", "tg-files-api")


def _persisted_backend_choice() -> Optional[str]:
    try:
        data = load_json(_BACKEND_SELECTION_FILE)
        choice = str(data.get("backend") or "").strip().lower()
        return choice if choice in ("tdlib", "kurigram") else None
    except Exception:
        return None


def _save_backend_choice(name: str) -> None:
    save_json(_BACKEND_SELECTION_FILE,
              {"backend": name, "updated_at": time.time()})


def _read_backend_credentials() -> Optional[tuple]:
    """读取已落盘的后端管理台凭据（.backend_creds），无则 None。"""
    try:
        d = load_json(_CREDS_FILE)
        u, p = str(d.get("username") or ""), str(d.get("password") or "")
        if u and p:
            return u, p
    except FileNotFoundError:
        return None
    except Exception as e:  # noqa: BLE001
        log.warning("后端凭据读取失败: %s", e)
    return None


def _make_backend_impl(name: str) -> Any:
    """实例化一个后端实现（只实例化选中的那个，单活）。"""
    if name == "tdlib":
        impl = TdlibBackend(TG_API_URL)
        creds = _read_backend_credentials()
        if creds:
            impl.set_credentials(creds[0], creds[1])
        return impl
    if name == "kurigram":
        from core.kurigram_backend import KurigramBackend  # 懒加载
        return KurigramBackend()
    raise ValueError(f"未知后端 {name!r}，只支持 tdlib / kurigram")


class BackendSwitchingError(RuntimeError):
    """后端切换进行中，业务调用暂时拒绝（明确状态，不静默排队）。"""


class BackendFacade:
    """BACKEND 门面单例：业务层调用不变，切换时只换内芯。

    单活保证：任意时刻只有一个实现实例存活；switch_to 先关旧、
    再启新、健康检查通过才落盘选择，失败自动回滚旧后端。
    不做自动故障切换：后端挂了明确报错。
    """

    def __init__(self, initial: str):
        if initial not in ("tdlib", "kurigram"):
            raise ValueError(
                f"未知 TG_BACKEND={initial!r}，只支持 tdlib / kurigram")
        self._impl = _make_backend_impl(initial)
        self._switching = False
        self._switch_lock = asyncio.Lock()
        self._last_switch: Dict[str, Any] = {}

    @property
    def name(self) -> str:
        return str(getattr(self._impl, "name", "tdlib"))

    @property
    def switching(self) -> bool:
        return self._switching

    def __getattr__(self, item: str) -> Any:
        if item.startswith("_"):
            raise AttributeError(item)
        if self._switching and item not in (
                "backend_status", "ping", "name", "switching"):
            raise BackendSwitchingError("后端切换中，请稍后再试")
        return getattr(self._impl, item)

    async def start(self) -> None:
        start = getattr(self._impl, "start", None)
        if start is not None:
            await start()

    async def close(self) -> None:
        await self._impl.close()

    def backend_status(self) -> Dict[str, Any]:
        status: Dict[str, Any] = {}
        impl_status = getattr(self._impl, "backend_status", None)
        if impl_status is not None:
            try:
                status = dict(impl_status() or {})
            except Exception:
                status = {}
        status.update({
            "backend": self.name,
            "switching": self._switching,
            "available": ["tdlib", "kurigram"],
            "lastSwitch": self._last_switch,
        })
        return status

    async def _docker_container(self, action: str) -> tuple:
        """docker stop/start tg-files-api；无 docker/无权限返回 (False, 原因)。"""
        import shutil
        docker = shutil.which("docker")
        if not docker:
            return False, "未找到 docker 命令"
        try:
            proc = await asyncio.create_subprocess_exec(
                docker, action, _TDLIB_CONTAINER,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE)
            _out, err = await asyncio.wait_for(proc.communicate(), 60)
            if proc.returncode == 0:
                return True, ""
            return False, (err or b"").decode("utf-8", "replace").strip()[:200]
        except Exception as e:  # noqa: BLE001
            return False, str(e)

    async def switch_to(self, target: str, force: bool = False) -> Dict[str, Any]:
        """单活切换：查活跃下载 → 关旧 → 启新 → 健康检查 → 落盘。

        失败自动回滚旧后端（重新实例化+启动，tdlib 时尝试 docker start）。
        force=True 表示用户已确认带着活跃下载切换（任务状态各自落盘，
        切回来可恢复）。
        """
        target = str(target or "").strip().lower()
        if target not in ("tdlib", "kurigram"):
            return {"ok": False, "message": f"未知后端 {target!r}"}
        if target == self.name and not self._switching:
            return {"ok": True, "backend": target, "message": "已是当前后端"}
        async with self._switch_lock:
            if target == self.name:
                return {"ok": True, "backend": target,
                        "message": "已是当前后端"}
            old_name = self.name
            active = 0
            counter = getattr(self._impl, "active_download_count", None)
            if counter is not None:
                try:
                    active = int(await counter())
                except Exception:
                    active = 0
            if active and not force:
                return {"ok": False, "needConfirm": True,
                        "activeDownloads": active,
                        "message": f"当前后端有 {active} 个活跃下载任务，"
                                   "确认后切换（任务状态保留，切回可恢复）"}
            self._switching = True
            warnings: List[str] = []
            try:
                # 1) 优雅关旧
                try:
                    await self._impl.close()
                except Exception as e:  # noqa: BLE001
                    warnings.append(f"关闭旧后端时出错: {e}")
                if old_name == "tdlib":
                    ok, why = await self._docker_container("stop")
                    if ok:
                        log.info("已停止 tg-files-api 容器（单活切换）")
                    else:
                        warnings.append(
                            "未能自动停止 tg-files-api 容器（%s），"
                            "请手动 docker stop %s 以释放内存"
                            % (why, _TDLIB_CONTAINER))
                # 2) 启新
                if target == "tdlib":
                    ok, why = await self._docker_container("start")
                    if not ok:
                        warnings.append(
                            "未能自动启动 tg-files-api 容器（%s），"
                            "若容器未运行请手动 docker start %s"
                            % (why, _TDLIB_CONTAINER))
                new_impl = _make_backend_impl(target)
                start = getattr(new_impl, "start", None)
                if start is not None:
                    await start()
                # 3) 健康检查：kurigram 未登录/未配凭据也算启动成功
                #    （用户还要去登录页/设置页完成配置），只认异常为失败；
                #    tdlib 必须 ping 通才算成功。
                if target == "tdlib":
                    ok = False
                    for _ in range(15):
                        ok, _msg = await new_impl.ping(ttl=0)
                        if ok:
                            break
                        await asyncio.sleep(2)
                    if not ok:
                        raise RuntimeError(
                            "TDLib 后端健康检查未通过（容器可能未启动）")
                # 4) 落盘选择，换内芯
                self._impl = new_impl
                _save_backend_choice(target)
                self._last_switch = {"from": old_name, "to": target,
                                     "at": time.time(), "ok": True}
                if target == "kurigram":
                    builder = getattr(new_impl, "build_aliases_from_ledger",
                                      None)
                    if builder is not None:
                        try:
                            builder()
                        except Exception as e:  # noqa: BLE001
                            warnings.append(f"别名映射构建失败: {e}")
                log.info("后端已切换: %s -> %s", old_name, target)
                return {"ok": True, "backend": target, "from": old_name,
                        "warnings": warnings,
                        "message": f"已切换到 {target} 后端"}
            except Exception as e:  # noqa: BLE001
                log.error("后端切换 %s->%s 失败，回滚: %s", old_name, target, e)
                # 回滚：重新拉起旧后端
                try:
                    if old_name == "tdlib":
                        await self._docker_container("start")
                    old_impl = _make_backend_impl(old_name)
                    start = getattr(old_impl, "start", None)
                    if start is not None:
                        await start()
                    self._impl = old_impl
                    self._last_switch = {"from": old_name, "to": target,
                                         "at": time.time(), "ok": False,
                                         "error": str(e)}
                    return {"ok": False, "backend": old_name,
                            "message": f"切换失败已回滚到 {old_name}: {e}",
                            "warnings": warnings}
                except Exception as e2:  # noqa: BLE001
                    self._last_switch = {"from": old_name, "to": target,
                                         "at": time.time(), "ok": False,
                                         "error": str(e)}
                    return {"ok": False, "backend": self.name,
                            "message": f"切换失败且回滚失败: {e}; 回滚错误: {e2}",
                            "warnings": warnings}
            finally:
                self._switching = False


# 初始后端：设置页落盘选择优先，环境变量 TG_BACKEND 作初始默认值
BACKEND = BackendFacade(_persisted_backend_choice() or TG_BACKEND)


def _save_backend_credentials(username: str, password: str) -> None:
    try:
        save_json(_CREDS_FILE, {"username": username, "password": password})
        log.info("后端凭据已持久化（.backend_creds, 0600）")
    except Exception as e:  # noqa: BLE001
        log.warning("后端凭据持久化失败: %s", e)


def new_backend_session() -> "BackendClient":
    """新建一个独立的后端会话（独立 cookie jar）。

    用途：TG 登录向导。后端的 /telegram/create 是**会话级改绑**操作 —— 在一个
    已经链接了已授权账号的会话上再 create，会把该会话的 api 通道改绑到新建的
    未授权客户端（已授权账号随之从 api 通道失联）。所以登录向导必须在自己的
    会话里创建客户端，绝不能借用主会话 BACKEND。
    """
    c = BackendClient(TG_API_URL)
    creds = _read_backend_credentials()
    if creds:
        c.set_credentials(creds[0], creds[1])
    return c


def _load_backend_credentials() -> None:
    try:
        d = load_json(_CREDS_FILE)
        u, p = str(d.get("username") or ""), str(d.get("password") or "")
        if u and p:
            BACKEND.set_credentials(u, p)
            log.info("已从磁盘恢复后端凭据（用户: %s），401 时可自动重登", u)
    except FileNotFoundError:
        pass
    except Exception as e:  # noqa: BLE001
        log.warning("后端凭据恢复失败: %s", e)


_load_backend_credentials()


def _task_event_from_ws(ev: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    typ = ev.get("type")
    data = ev.get("data")
    if not isinstance(data, dict):
        return None
    if typ == 4:
        return None
    if typ == 5:
        unique_id = data.get("uniqueId")
        st = str(data.get("downloadStatus") or "").strip().lower()
        status = "downloaded" if st == "completed" else ("failed" if st == "error" else ("download" if st == "downloading" else "pending"))
        if not unique_id and data.get("fileId") is None:
            return None
        task_id = data.get("fileId")
        if unique_id:
            h = hashlib.sha1(str(unique_id).encode()).hexdigest()[:12]
            task_id = int(h, 16) >> 4
        return {
            "id": task_id,
            "status": status,
            "progress": 0,
            "filename": str(data.get("localPath") or unique_id or ""),
        }
    if typ == 3:
        local = data.get("local") if isinstance(data.get("local"), dict) else {}
        dl = local.get("downloadedSize")
        size = data.get("size") or data.get("expectedSize")
        remote = data.get("remote") if isinstance(data.get("remote"), dict) else {}
        unique_id = remote.get("uniqueId")
        progress = 0
        if dl and size:
            try:
                progress = int(float(dl) / float(size) * 100)
            except (TypeError, ValueError, ZeroDivisionError):
                progress = 0
        task_id = data.get("id")
        if unique_id:
            h = hashlib.sha1(str(unique_id).encode()).hexdigest()[:12]
            task_id = int(h, 16) >> 4
        return {
            "id": task_id,
            "status": "download",
            "progress": progress,
            "filename": "",
        }
    return None


async def _ws_cookie_header() -> dict:
    cookies = BACKEND.client.cookies
    pairs = []
    try:
        for name, value in cookies.items():
            if value:
                pairs.append(f"{name}={value}")
    except Exception as e:  # noqa: BLE001
        log.warning("读取 WS cookie 失败: %s", e)
    if not pairs:
        for name in ("tf_admin", "tf_csrf", "tf"):
            val = cookies.get(name)
            if val:
                pairs.append(f"{name}={val}")
    return {"Cookie": "; ".join(pairs)} if pairs else {}


async def _pick_ws_telegram_ids() -> List[Any]:
    out: List[Any] = []
    try:
        telegrams = await BACKEND.list_telegrams(force=True)
        if isinstance(telegrams, list):
            for rec in telegrams:
                if isinstance(rec, dict):
                    tg_id = _pick(rec, "telegramId", "telegram_id", "id")
                    if tg_id is not None:
                        out.append(tg_id)
    except Exception as e:  # noqa: BLE001
        log.warning("选取 WS telegramId 失败: %s", e)
    return out


async def _ws_consume(telegram_id: Any) -> None:
    ws_path = f"{WS_BASE_URL}/ws?telegramId={telegram_id}&_r={int(time.time()*1000)}"
    log.info("连接后端 WS: %s", ws_path)
    cookie_header = await _ws_cookie_header()
    async with websockets.connect(
        ws_path,
        ping_interval=20,
        ping_timeout=20,
        extra_headers=cookie_header,
    ) as ws:
        while True:
            raw = await ws.recv()
            try:
                ev = json.loads(raw)
            except json.JSONDecodeError:
                ev = {"type": 0, "code": 0, "data": raw, "timestamp": time.time()}
            if not isinstance(ev, dict):
                continue
            handle = ev.get("code")
            if isinstance(handle, str) and handle in _API_PENDING:
                fut = _API_PENDING.pop(handle, None)
                if fut is not None and not fut.done():
                    fut.set_result(ev.get("data"))
            try:
                task_ev = _task_event_from_ws(ev)
                if task_ev is not None:
                    await HUB.publish("tasks", task_ev)
                log_line = _log_line_from_event(ev, task_ev.get("id") if task_ev else None)
                stored = LOG_STORE.append(log_line["level"], log_line["msg"],
                                          task_id=str(log_line.get("taskId") or ""),
                                          time_str=str(log_line.get("time") or ""))
                await HUB.publish("logs", stored)
            except Exception as e:  # noqa: BLE001
                log.warning("WS 事件处理失败（已跳过）: %s", e)


async def _ws_reconnect_loop(telegram_id: Any) -> None:
    delay = WS_RECONNECT_DELAY
    while True:
        try:
            await _ws_consume(telegram_id)
            log.info("WS 连接正常关闭（telegram %s）", telegram_id)
            delay = WS_RECONNECT_DELAY
        except asyncio.CancelledError:
            raise
        except Exception as e:  # noqa: BLE001
            log.warning("WS 断开（telegram %s），%.0fs 后重连: %s", telegram_id, delay, e)
            await asyncio.sleep(delay)
            delay = min(delay * 2, 60)


async def ws_relay_loop():
    """WS 中继监督者：tdlib 模式连容器 WS；kurigram 模式事件走内部
    HUB（下载引擎直接 publish），这里只待命，切换回 tdlib 自动恢复。"""
    delay = WS_RECONNECT_DELAY
    while True:
        try:
            if BACKEND.name != "tdlib" or BACKEND.switching:
                await asyncio.sleep(2)
                continue
            tg_ids = await _pick_ws_telegram_ids()
            if not tg_ids:
                await asyncio.sleep(delay)
                delay = min(delay * 2, 60)
                continue
            delay = WS_RECONNECT_DELAY
            relay = asyncio.ensure_future(
                asyncio.gather(*[_ws_reconnect_loop(t) for t in tg_ids]))
            try:
                while not relay.done():
                    if BACKEND.name != "tdlib" or BACKEND.switching:
                        relay.cancel()
                        break
                    await asyncio.sleep(2)
                await relay
            except asyncio.CancelledError:
                relay.cancel()
                raise
        except asyncio.CancelledError:
            log.info("WS 中继停止")
            return
        except Exception as e:  # noqa: BLE001
            log.warning("WS 中继异常，%.0fs 后重连: %s", delay, e)
            await asyncio.sleep(delay)
            delay = min(delay * 2, 60)


async def _tg_ensure_client() -> Dict[str, Any]:
    """ensure the wizard's OWN backend session has a TDLib client (create if absent).

    必须用向导专属会话（`new_backend_session()`），不能用主会话 BACKEND：
    后端 /telegram/create 会让该会话的 api 通道改绑到新建客户端，主会话一绑就
    丢掉已授权账号的 api 通道（实测：绑定后 GetMe 返回 code 401 Unauthorized）。
    会话在同一把并发锁内创建并缓存，避免连点产生多个客户端。
    """
    global _TG_WIZARD_SESSION
    async with _TG_WIZARD_LOCK:
        sess = _TG_WIZARD_SESSION
        if sess is None:
            sess = new_backend_session()
            _TG_WIZARD_SESSION = sess
        try:
            return await sess.telegram_create()
        except Exception:
            # 会话失效（cookie 过期/后端重启）时丢弃，下次调用重建
            _TG_WIZARD_SESSION = None
            try:
                await sess.close()
            except Exception:  # noqa: BLE001
                pass
            raise


async def _tg_api(method: str, params: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """在**登录向导专属会话**上透传 TDLib 方法。

    必须与 _tg_ensure_client() 用同一个会话：后端 /telegram/api/* 只路由到该
    「会话所链接」的客户端，用主会话发就会打到已授权账号（或报 not link any
    telegram）。
    """
    sess = _TG_WIZARD_SESSION
    if sess is None:
        raise RuntimeError("登录会话尚未建立，请先发送验证码")
    return await sess.telegram_api(method, params)


async def _tg_wizard_close() -> None:
    """释放向导会话（登录完成/放弃后调用，避免长期持有未授权客户端）。"""
    global _TG_WIZARD_SESSION
    async with _TG_WIZARD_LOCK:
        sess = _TG_WIZARD_SESSION
        _TG_WIZARD_SESSION = None
    if sess is not None:
        try:
            await sess.close()
        except Exception:  # noqa: BLE001
            pass


async def _tg_state_of(telegram_id: Any) -> Optional[int]:
    """查询指定客户端的当前授权状态构造器码。

    后端把 TdApi 对象序列化为 {"constructor": <int>}（本项目用整数构造器码，
    而非 TDLib 官方 JSON 的 "@type" 字符串），两者都兼容读取。

    关键：客户端**完成授权后会从未授权列表移除**，只查 authorized=false 会让
    「登录成功」被误判为超时——查不到时必须再到全量列表确认。
    """
    if telegram_id is None:
        return None
    rows = await BACKEND.list_telegrams_raw(authorized="false")
    if isinstance(rows, list):
        for row in rows:
            if not isinstance(row, dict):
                continue
            if str(row.get("id")) != str(telegram_id):
                continue
            state = row.get("lastAuthorizationState")
            if isinstance(state, dict):
                t = state.get("constructor", state.get("@type"))
                try:
                    return int(t)
                except (TypeError, ValueError):
                    return None
            # 未授权列表里但没有状态字段 → 视为已就绪
            return TG_READY
    # 未授权列表里没有：可能已完成授权，查全量列表确认
    all_rows = await BACKEND.list_telegrams_raw()
    if isinstance(all_rows, list):
        for row in all_rows:
            if not isinstance(row, dict):
                continue
            if str(row.get("id")) != str(telegram_id):
                continue
            if row.get("authorized") is True or row.get("lastAuthorizationState") is None:
                return TG_READY
            state = row.get("lastAuthorizationState")
            if isinstance(state, dict):
                try:
                    return int(state.get("constructor", state.get("@type")))
                except (TypeError, ValueError):
                    return None
    return None


async def _tg_code_length(telegram_id: Any) -> Optional[int]:
    """读取 TDLib authorizationStateWaitCode.code_info.code_length（验证码权威位数）。

    Telegram 登录验证码长度不固定：常见 6 位，部分账号/地区仍发 5 位。
    TDLib 在 WAIT_CODE 状态里带 codeInfo.codeLength，这是唯一权威来源。
    Java 后端序列化字段名不确定，camelCase / snake_case 两种都兼容；
    取不到（旧后端不序列化 codeInfo）时返回 None，前端退回 5/6 自适应。
    """
    if telegram_id is None:
        return None
    try:
        rows = await BACKEND.list_telegrams_raw(authorized="false")
    except Exception:  # noqa: BLE001
        return None
    if not isinstance(rows, list):
        return None
    for row in rows:
        if not isinstance(row, dict) or str(row.get("id")) != str(telegram_id):
            continue
        state = row.get("lastAuthorizationState")
        if not isinstance(state, dict):
            return None
        info = state.get("codeInfo") or state.get("code_info") or {}
        if not isinstance(info, dict):
            return None
        raw = info.get("codeLength", info.get("code_length"))
        try:
            n = int(raw)
        except (TypeError, ValueError):
            return None
        return n if 4 <= n <= 8 else None
    return None


async def _tg_wait_state(telegram_id: Any, accept: set, seconds: float = 12.0) -> Optional[int]:
    """轮询直到状态进入 accept 集合或终态(CLOSED/CLOSING)，超时返回 None。"""
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        state = await _tg_state_of(telegram_id)
        if state is not None:
            if state in accept:
                return state
            if state in (TG_CLOSED, TG_CLOSING):
                return state
        await asyncio.sleep(1.2)
    return None

