# -*- coding: utf-8 -*-
"""
core/config.py — 系统全局配置常量、环境变量与基础工具函数
=========================================================
本模块为底层核心配置模块，只依赖 Python 标准库，无任何上层模块反向依赖。
"""
import os
import re
import time
import logging
import posixpath
import secrets
from urllib.parse import urlsplit
from typing import Any, Dict, List, Optional
from core import paths

# ---------------------------------------------------------------------
# 目录与环境配置
# ---------------------------------------------------------------------
BASE_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
STATIC_DIR = os.path.join(BASE_DIR, "static")
TEMPLATES_DIR = os.path.join(BASE_DIR, "templates")

TG_API_URL = os.environ.get("TG_API_URL", "http://127.0.0.1:8123/api").rstrip("/")
# 多后端选择（单活）：kurigram=内嵌 Python MTProto 后端（默认/推荐）；
# tdlib=外部 Java telegram-files 后端（可选，兼容保留）。
# 所有账号共享这一个选定后端，不按账号绑后端。见 docs/plan-multi-backend-kurigram-tdlib.md
TG_BACKEND = os.environ.get("TG_BACKEND", "kurigram").strip().lower() or "kurigram"
BRIDGE_PORT = int(os.environ.get("BRIDGE_PORT", "8000"))
BRIDGE_HOST = os.environ.get("BRIDGE_HOST", "127.0.0.1")
SECURE_COOKIE = os.environ.get("BRIDGE_SECURE_COOKIE", "") == "1"
CACHE_TTL = float(os.environ.get("BRIDGE_CACHE_TTL", "8"))       # 秒，短 TTL
WS_RECONNECT_DELAY = float(os.environ.get("BRIDGE_WS_DELAY", "3"))

LOGIN_RATE_LIMIT = int(os.environ.get("BRIDGE_LOGIN_LIMIT", "10"))
LOGIN_RATE_WINDOW = float(os.environ.get("BRIDGE_LOGIN_WINDOW", "300"))
TRUSTED_PROXIES = [s.strip() for s in os.environ.get("BRIDGE_TRUSTED_PROXIES", "").split(",") if s.strip()]

# ---------------------------------------------------------------------
# socks5h:// → socks5:// 兼容层
# ---------------------------------------------------------------------
# 背景：httpx 0.27 的 Proxy 只接受 http/https/socks5 三种 scheme，
# 遇到 socks5h:// 直接抛 ValueError（import 期 / 建 client 时崩）。
# 而通过 clash/clashctl 之类工具导出的代理恰恰常用 socks5h://（本机 .bashrc
# 的 watch_proxy 就是）。httpx 的 socks5 传输本来就是把主机名交给代理解析
# （远程 DNS），语义与 socks5h 一致，只是 scheme 名字不认。
# 所以在**启动最早期**把环境里的 socks5h 归一化成 socks5，让任何 httpx 客户端
# （包括第三方库内部创建的）都能正常工作。
_SOCKS_SCHEME_FIX_KEYS = ("ALL_PROXY", "all_proxy", "HTTP_PROXY", "http_proxy",
                          "HTTPS_PROXY", "https_proxy")


def _normalize_socks_proxy_scheme() -> None:
    for key in _SOCKS_SCHEME_FIX_KEYS:
        val = os.environ.get(key)
        if val and val.lower().startswith("socks5h://"):
            os.environ[key] = "socks5://" + val[len("socks5h://"):]


_normalize_socks_proxy_scheme()
_LOGIN_FAILURE_MAX = 10000

# 数据目录唯一入口在 core.paths.default_root()：TG_DATA_DIR > 便携模式（冻结 exe /
# TGB_PORTABLE=1）程序旁 data/ > /root/tg-files/app-data（Linux/NAS/Docker 现状不变）
APP_ROOT_DIR = paths.default_root()

# ---------------------------------------------------------------------
# pm-010：数据目录启动自检（NAS 批次 1）
# ---------------------------------------------------------------------
# 群晖/飞牛上数据目录是用户指定的共享文件夹（TG_DATA_DIR 指到挂载点）。写不进去
# 时（目录不存在、挂载只读、权限不对）必须给一行看得懂的日志并退出，而不是让
# 后面某个 state 落盘函数抛栈——用户只看到「容器反复重启」，查不出原因。
def _check_data_dir(base: str) -> None:
    """数据目录必须存在且可写；不满足就打明确日志后退出（非测试进程）。

    测试进程走临时目录，不拦（下面的护栏逻辑会覆盖 APP_ROOT_DIR）。
    """
    # 测试进程不拦：conftest/护栏会把 APP_ROOT_DIR 换成临时目录，且本函数跑在
    # 导入期，PYTEST_CURRENT_TEST 那时还没设上 —— 用「是否 pytest 在跑」判定。
    import sys as _sys
    if os.environ.get("PYTEST_CURRENT_TEST") or "pytest" in _sys.modules:
        return
    problems = []
    if not os.path.isdir(base):
        # 父目录不可写时 makedirs 会连父目录一起造，失败信息反而误导 —— 先探父级
        parent = os.path.dirname(base.rstrip("/\\")) or ("/" if os.name != "nt" else os.path.splitdrive(base)[0] + "\\")
        if not os.access(parent, os.W_OK):
            problems.append(
                f"数据目录的上级不可写：{parent}（NAS 上请把共享文件夹权限给到 docker 用户，"
                f"或用 PUID/PGID 运行；当前 base={base}）")
        else:
            try:
                os.makedirs(base, exist_ok=True)
            except OSError as e:
                problems.append(f"数据目录无法创建：{base}（{e}）")
    if not problems and not os.access(base, os.W_OK):
        problems.append(f"数据目录不可写：{base}（检查挂载权限/属主，NAS 上常见于共享文件夹权限没给 docker 用户）")
    if problems:
        for line in problems:
            print("[tgb] 启动失败：" + line, file=sys.stderr, flush=True)
        sys.exit(1)


_check_data_dir(APP_ROOT_DIR)

# ---------------------------------------------------------------------
# 测试进程护栏：测试运行绝不允许写生产 app-data
# ---------------------------------------------------------------------
# 背景：本模块的 APP_ROOT_DIR 是导入期一次性求值的常量，一旦被导入就固化。
# `unittest discover -s tests` 会把测试模块当作**顶层模块**按字母序导入，
# 因此 tests/__init__.py 与 tests/conftest.py 都不会执行（unittest 不读 conftest，
# 顶层导入也不走包 __init__）。于是字母序靠前的测试模块（如 test_account_health_page）
# 先 `import bridge_server` → `import core.config`，把 APP_ROOT_DIR 固化为生产目录；
# 之后 test_subscriptions_e2e 再设置 TG_DATA_DIR 临时目录就完全失效，
# 它的 _subs_save()/_archive_save() 会直接写生产 app-data（曾造成 mock 残留，
# 以及近 5000 条 f<N>.mp4 测试条目把 /library/cloud 撑到 19.5MB）。
#
# 判据：unittest 的测试运行进程必定已导入 unittest 模块；生产服务进程
# （uvicorn 启动 bridge_server）不会导入它。该判据在测试模块导入期采样，
# 所以必须写在本模块顶部、紧随 APP_ROOT_DIR 定义之后。
#
# 策略（安全优先且不破坏测试）：
#   * 测试进程中若 TG_DATA_DIR 未指定 → 自动改用独立临时目录（进程退出清理）。
#   * 测试进程中若 TG_DATA_DIR 明确指向生产目录 → 直接报错中止。
import sys as _sys

_PROD_DATA_DIR = "/root/tg-files/app-data"
if "unittest" in _sys.modules:
    if os.path.abspath(APP_ROOT_DIR) == os.path.abspath(_PROD_DATA_DIR):
        if os.environ.get("TG_DATA_DIR"):
            # 显式指定成了生产目录 —— 宁可失败也不许写真实数据
            raise RuntimeError(
                "测试隔离失败：TG_DATA_DIR 指向生产数据目录 "
                f"{_PROD_DATA_DIR!r}。测试会覆盖真实数据，已中止。"
            )
        # 未指定：自动落到独立临时目录，保护生产数据
        import tempfile as _tempfile

        _test_data_dir = _tempfile.mkdtemp(prefix="tg-bridge-tests-")
        os.environ["TG_DATA_DIR"] = _test_data_dir
        APP_ROOT_DIR = _test_data_dir

for _mig_line in paths.migrate(APP_ROOT_DIR):
    # 启动迁移/软链自愈的 report 落进日志，否则线上查不到这一步做了什么
    # （用 stdlib logger 而非 core.logging.log：core.logging 反向依赖本模块）
    logging.getLogger("bridge").info("app-data 迁移: %s", _mig_line)

OPENLIST_URL = os.environ.get("OPENLIST_URL", "http://127.0.0.1:5244").rstrip("/")

# ---------------------------------------------------------------------
# 安全凭据与认证参数
# ---------------------------------------------------------------------
PORTAL_COOKIE = "tf_portal"
CSRF_COOKIE = "tf_portal_csrf"
CSRF_HEADER = "X-CSRF-Token"
# 浏览页「上次看的会话」：值是 tg:chat:type。刷新页面、从导航栏再次点进
# /browse（不带参数）都回到这个会话，而不是每次都跳回默认的收藏（用户 m03983）。
BROWSE_LAST_COOKIE = "tf_browse_last"

_SECRET_FILE = paths.secrets(".bridge_secret")
_INIT_FLAG_FILE = paths.state(".bridge_initialized")
PORTAL_TTL = 7 * 24 * 3600  # 7 天

# /m/ 是「自带 HMAC 签名的媒体出口」（缩略图/预览/下载），URL 本身即授权，
# 所以必须绕过 portal cookie 门禁 —— 否则发给别人、挂 CDN、给机器人用都会 401。
PUBLIC_PREFIXES = ("/static/", "/m/")
# /favicon.ico 必须公开：浏览器（含 RSS 阅读器、链接预览抓取）会不问页面
# 直接探根路径，命中登录门禁就成了 302 → 标签页显示成默认地球图标。
# /init/volumes：初始化页存储卷探测（路由内再校验初始化是否仍开放，完成后 403）
# /init/dirs、/init/dirs/mkdir：初始化页数据文件夹选择器（列目录 / 新建文件夹，同样在路由内校验门禁）
PUBLIC_PATHS = {"/login", "/init", "/init/volumes", "/init/dirs", "/init/dirs/mkdir", "/health", "/favicon.ico"}

def _ws_url() -> str:
    base = TG_API_URL
    if base.endswith("/api"):
        base = base[: -len("/api")]
    if base.startswith("https"):
        base = "ws" + base[len("https"):]
    elif base.startswith("http"):
        base = "ws" + base[len("http"):]
    return base

WS_BASE_URL = _ws_url()

CSRF_WHITELIST = {"/auth/bootstrap", "/auth/login"}

TG_API_METHOD_WHITELIST = {
    "SetAuthenticationPhoneNumber",
    "CheckAuthenticationCode",
    "CheckAuthenticationPassword",
    "CheckAuthenticationBotToken",
    "SetAuthenticationEmailAddress",
    "CheckAuthenticationEmailCode",
    "GetMe",
    "GetAuthorizationState",
    "getAuthorizationState",
    "GetRemoteFile",
    "GetMessage",
    # 频道/收藏监听：搜索会话消息（转发即下载的文本链接轮询用）
    "SearchChatMessages",
    "GetChatHistory",
    "DownloadFile",
    "SendMessage",
}

# ---------------------------------------------------------------------
# TDLib 状态码与常量
# ---------------------------------------------------------------------
TG_WAIT_PHONE = 306402531
TG_WAIT_CODE = 52643073
TG_WAIT_PASSWORD = 112238030
TG_WAIT_OTHER_DEVICE = 860166378
TG_READY = -1834871737
TG_LOGGING_OUT = 154449270
TG_CLOSING = 445855311
TG_CLOSED = 1526047584

TG_STATE_NAMES = {
    TG_WAIT_PHONE: "WAIT_PHONE_NUMBER",
    TG_WAIT_CODE: "WAIT_CODE",
    TG_WAIT_PASSWORD: "WAIT_PASSWORD",
    TG_WAIT_OTHER_DEVICE: "WAIT_OTHER_DEVICE_CONFIRMATION",
    TG_READY: "READY",
    TG_LOGGING_OUT: "LOGGING_OUT",
    TG_CLOSING: "CLOSING",
    TG_CLOSED: "CLOSED",
}

# ---------------------------------------------------------------------
# 日志格式
# ---------------------------------------------------------------------
_LOG_TIME_FMT = "%m-%d %H:%M:%S"
_LOG_STORE_LEVELS = ("INFO", "WARN", "ERROR")

# ---------------------------------------------------------------------
# ---------------------------------------------------------------------
# 持久化文件与水位参数
# ---------------------------------------------------------------------
_CREDS_FILE = paths.secrets(".backend_creds")

_WAITING_DISK_FILE = paths.state(".waiting_disk.json")
# 注意：磁盘水位阈值不在此处定义。真实生效值来自运行时可变配置
# _ARCHIVE_CONFIG["diskHighWatermarkPercent" / "diskLowWatermarkPercent"]
# （core/state.py，可在设置页调整并持久化到 .archive_config.json）。
# 曾在此处放置名为 _DISK_HIGH/LOW_WATERMARK_PERCENT 的常量，但它们从未被引用，
# 且默认值与真实值不一致，容易让运维误以为改这里能调水位 —— 已移除。

_ARCHIVE_FILE = paths.state(".archive_jobs.json")
# _ARCHIVE_CONFIG_FILE 的真实定义在 core/state.py —— 此处曾重复一份，从未被引用，已移除。
# 归档任务上限与并发信号量的真实定义在 core/state.py（_ARCHIVE_MAX_JOBS=5000、
# asyncio.Semaphore(2)），曾在此重复定义 _ARCHIVE_JOBS_MAX=1000 与
# _ARCHIVE_SEMAPHORE_LIMIT=2，与实际生效值矛盾且从未被引用 —— 已移除。

# _RETRIEVE_FILE 与 _RETRIEVE_SEMAPHORE_LIMIT 的真实定义分别在 core/state.py 与
# services/retrieve_service.py；此处曾各重复定义一份且从未被引用，已移除。

_SUBS_FILE = paths.state(".subscriptions.json")
_CUSTOM_NOTES_FILE = paths.state(".custom_file_notes.json")
_CUSTOM_FILE_NOTES: Dict[str, str] = {}

# 已下载台账（uniqueId → 文件名/大小/本地路径/时间）。
# 为什么需要它：查重原本只有两块事实来源 —— 本进程的 _ARCHIVE_JOBS（归档过才算）
# 与 data.db 的 downloadStatus/localPath。归档删本地后后端会把记录重置成
# idle + local_path=null，_ARCHIVE_JOBS 又只保留最近 5000 条，两边都查不到时
# 同一条链接就能被无限重复下载（用户 m02614）。台账是第三块、也是唯一持久的来源。
_DOWNLOADED_REGISTRY_FILE = paths.state(".downloaded_registry.json")

# _NOTIFY_CONFIG_FILE 的真实定义在 core/state.py —— 已移除重复定义。
_OPENLIST_FILE = paths.secrets(".openlist_auth")


_FLOOD_WAIT_FILE = paths.state(".flood_wait_state.json")

_PROTECTED_MEDIA_EXTENSIONS = (
    ".py", ".json", ".jsonl", ".db", ".sqlite", ".sh", ".env", ".key",
    ".pem", ".yml", ".yaml", ".conf", ".ini", ".log", ".bat", ".cmd"
)

FLOOD_WAIT_REGEX = re.compile(r"(?:FLOOD_WAIT_|retry after |flood wait of )(\d+)", re.IGNORECASE)

# ---------------------------------------------------------------------
# 基础纯工具函数
# ---------------------------------------------------------------------
def _pick(obj: Dict[str, Any], *keys: str, default: Any = None) -> Any:
    """从 dict 中按候选 key 依次取第一个非 None 值（防御后端字段名不一致）。"""
    if not isinstance(obj, dict):
        return default
    for k in keys:
        v = obj.get(k)
        if v is not None and v != "":
            return v
    return default


def _fmt_size(size: Any) -> str:
    """把字节数格式化为人类可读（如 1.7 GB）。已是字符串时原样回退。"""
    if size is None:
        return "—"
    if isinstance(size, str):
        return size
    try:
        num = float(size)
    except (TypeError, ValueError):
        return str(size)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if num < 1024.0:
            return "{:.0f} {}".format(num, unit) if unit == "B" else "{:.1f} {}".format(num, unit)
        num /= 1024.0
    return "{:.1f} PB".format(num)


def _fmt_time(ts: Any) -> str:
    """把后端时间戳/字符串时间格式化为 HH:MM:SS 供表格显示；无效则回退'—'。"""
    if not ts:
        return "—"
    if isinstance(ts, (int, float)):
        if ts > 1_000_000_000_000:
            ts = ts / 1000.0
        try:
            return time.strftime("%m-%d %H:%M", time.localtime(ts))
        except (OverflowError, OSError, ValueError):
            return "—"
    s = str(ts)
    if "T" in s:
        s = s.replace("T", " ")
    parts = s.split(" ")
    tail = parts[-1]
    tail = tail.split(".")[0][:8]
    if len(tail) == 5:
        tail += ":00"
    if len(parts) >= 2:
        date = parts[0][5:]
        return "%s %s" % (date, tail[:5])
    return tail[:5] or "—"


def _fmt_dur(ms: Any) -> str:
    """毫秒耗时 → 人类可读（如 2m 41s）；无效/负值回退 '—'。"""
    try:
        d = float(ms)
    except (TypeError, ValueError):
        return "—"
    if d < 0:
        return "—"
    secs = int(round(d / 1000.0))
    if secs < 60:
        return "%.0fs" % (d / 1000.0)
    if secs < 3600:
        return "%dm %02ds" % (secs // 60, secs % 60)
    return "%dh %02dm" % (secs // 3600, (secs % 3600) // 60)


def _pick_id(rec: Dict[str, Any]) -> Any:
    """文件记录的稳定唯一标识（FileRecord.uniqueId，TDLib remote id）。"""
    return _pick(rec, "uniqueId", "unique_id", "id", "fileId", "file_id", "messageId", "message_id")


_MEANINGLESS_NUMERIC_RE = re.compile(r"^\d{1,24}(?:\s*\(\d+\)|_\d+)?$")
_MEANINGLESS_PREFIX_RE = re.compile(
    r"^(?:video|vid|img|mov|doc|document|file|clip|media)[_\-\s]*\d[\d_\-\s:()]*$",
    re.IGNORECASE,
)


def _is_meaningless_filename(raw_name: str) -> bool:
    """判定文件名是否为空或无意义的自动生成名（如 `文件_AgAD...`、`3 (1).mp4`、`video_2024-...`、纯数字 ID）。"""
    s = str(raw_name or "").strip()
    if not s or s == "未命名":
        return True
    stem, _ = posixpath.splitext(s)
    stem = stem.strip()
    if not stem or stem == "未命名":
        return True
    if stem.startswith("文件 ") or stem.startswith("文件_"):
        return True
    if _MEANINGLESS_NUMERIC_RE.match(stem):
        return True
    if _MEANINGLESS_PREFIX_RE.match(stem):
        return True
    return False


def _sanitize_note_filename(note: str) -> str:
    """将用户在收藏里发送的备注文本净化为合法文件名主干（去换行、禁路径分隔符与控制字符）。"""
    raw = str(note or "").strip()
    if not raw:
        return ""
    first_line = ""
    for ln in raw.splitlines():
        s = ln.strip()
        if s:
            first_line = s
            break
    if not first_line:
        return ""
    cleaned = re.sub(r'[\\/:*?"<>|\x00-\x1f]', " ", first_line)
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" ._-")
    while ".." in cleaned:
        cleaned = cleaned.replace("..", "_")
    return cleaned[:80]


def _infer_rec_ext(rec: Dict[str, Any], raw_name: str = "") -> str:
    ext = posixpath.splitext(str(raw_name or ""))[1]
    if not ext:
        lp = str(_pick(rec, "localPath", "local_path", default="") or "")
        if lp and lp != "—":
            ext = posixpath.splitext(lp)[1]
    if not ext:
        mime = str(_pick(rec, "mimeType", "_mimeType", default="") or "").strip().lower()
        ext = _MIME_EXT.get(mime, "")
    if not ext:
        ftype = str(_pick(rec, "type", "_type", default="") or "").strip().lower()
        ext = {"video": ".mp4", "audio": ".mp3", "photo": ".jpg"}.get(ftype, "")
    return ext


def _human_name(rec: Dict[str, Any]) -> str:
    """后端可能用 fileName/title/name，取一个可靠的显示名。

    优先级：
    1. 用户在收藏/监听会话中为该视频备注的自定义名称（_CUSTOM_FILE_NOTES）；
    2. 原始 fileName（若非空且非无意义自动生成名）；
    3. 视频自带的 caption 文案首行（当原始 fileName 为空或如 `3 (1).mp4`、`video_2024-...` 等无意义名时）；
    4. 原始 fileName 兜底或 `文件 <uniqueId>`。
    """
    raw_name = str(_pick(rec, "fileName", "filename", "title", "name", "message", default="") or "").strip()
    uid = str(_pick(rec, "uniqueId", "unique_id", default="") or "").strip()
    chat_id = _pick(rec, "chatId", "chat_id", default="")
    msg_id = _pick(rec, "messageId", "message_id", default="")
    custom_note = ""
    if uid and uid in _CUSTOM_FILE_NOTES:
        custom_note = _CUSTOM_FILE_NOTES[uid]
    elif chat_id and msg_id and f"msg:{chat_id}:{msg_id}" in _CUSTOM_FILE_NOTES:
        custom_note = _CUSTOM_FILE_NOTES[f"msg:{chat_id}:{msg_id}"]
    if custom_note:
        ext = _infer_rec_ext(rec, raw_name)
        if ext and not custom_note.lower().endswith(ext.lower()):
            return f"{custom_note}{ext}"
        return custom_note

    if not raw_name or _is_meaningless_filename(raw_name):
        cap_raw = rec.get("caption")
        if isinstance(cap_raw, dict):
            cap_raw = cap_raw.get("text") or ""
        cap_str = str(cap_raw or "").strip()
        if cap_str:
            first_ln = next((ln.strip() for ln in cap_str.splitlines() if ln.strip()), "")
            if first_ln:
                cap_clean = _sanitize_note_filename(_clean_archive_filename(first_ln, enabled=True))
                if cap_clean and len(cap_clean) >= 2 and not _is_meaningless_filename(cap_clean):
                    ext = _infer_rec_ext(rec, raw_name)
                    if ext and not cap_clean.lower().endswith(ext.lower()):
                        return f"{cap_clean}{ext}"
                    return cap_clean

    if raw_name:
        return raw_name
    chat = _pick(rec, "chatTitle", "chat_title", "chatName", "channel", default="")
    return "文件 " + str(_pick_id(rec) or (chat or ""))


def _chat_title(rec: Dict[str, Any]) -> str:
    return str(_pick(rec, "chatTitle", "chat_title", "chatName", "channel", default=""))


def _resolve_host_local_path(lp: str) -> str:
    """兼容 Docker 容器路径：后端容器内 /app/data/... 映射到宿主机 APP_ROOT_DIR/..."""
    lp = str(lp or "").strip()
    if not lp or lp == "—":
        return ""
    if os.path.exists(lp):
        return lp
    if lp.startswith("/app/data/"):
        candidate = os.path.join(APP_ROOT_DIR, lp[len("/app/data/"):])
        if os.path.exists(candidate):
            return candidate
    return lp


def _norm_remote_path(p: str) -> Optional[str]:
    """校验并归一化远端路径：必须 / 开头，拒绝 .. 与反斜杠。"""
    p = (p or "").strip().replace("\\", "/")
    if not p.startswith("/"):
        return None
    parts = []
    for seg in p.split("/"):
        if seg in ("", "."):
            continue
        if seg == "..":
            return None
        parts.append(seg)
    return "/" + "/".join(parts)


def _archive_norm_dir(p: str) -> Optional[str]:
    """归一化 OpenList 目标目录：必须 / 开头，拒绝 .. 与反斜杠，空段折叠，防御 URL 编码穿透。"""
    p = (p or "").strip().replace("\\", "/")
    if "%2e" in p.lower() or "%2f" in p.lower():
        return None
    if not p.startswith("/"):
        return None
    parts = []
    for seg in p.split("/"):
        if seg in ("", "."):
            continue
        if seg == "..":
            return None
        parts.append(seg)
    return "/" + "/".join(parts)


# ---------------------------------------------------------------------
# 归档目录关键词分流（用户 m06028）
# ---------------------------------------------------------------------
# 需求：插件推送/批量下载的成品全落进默认归档目录根，几十个文件混在一起
# （/onedrive/yello 下堆成一片）。这里提供一张「文件名关键词 → 目标目录」表，
# 命中就把该次归档改投到子目录（cuteli 相关全进 cuteli/）。
# 规则字段：{id, keyword, dir, enabled}
#   keyword 逗号/顿号/空格分隔，大小写不敏感，**子串**命中
#   dir 以 / 开头 = 网盘绝对目录；不带 / = 默认归档目录下的子目录
_KEYWORD_DIRS_MAX = 50
_KEYWORD_LEN_MAX = 64
_KEYWORD_SPLIT_RE = re.compile(r"[,，、;；|\s]+")


def _keyword_dirs_clean(raw: Any) -> List[Dict[str, Any]]:
    """规范化关键词分流规则表；非法项直接丢弃，不抛异常。"""
    if not isinstance(raw, (list, tuple)):
        return []
    out: List[Dict[str, Any]] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        kw = " ".join(str(item.get("keyword") or "").split())
        if not kw:
            continue
        d = str(item.get("dir") or "").strip().replace("\\", "/")
        if not d:
            continue
        if d.startswith("/"):
            norm = _archive_norm_dir(d)
            if not norm or norm == "/":
                continue
            d = norm
        else:
            # 相对目录：先按绝对目录校验一遍，再把前导 / 去掉存回相对形式
            norm = _archive_norm_dir("/" + d)
            if not norm or norm == "/":
                continue
            d = norm.lstrip("/")
        out.append({
            "id": str(item.get("id") or "")[:32] or f"kw{len(out) + 1}",
            "keyword": kw[:_KEYWORD_LEN_MAX],
            "dir": d[:_KEYWORD_LEN_MAX * 2],
            "enabled": bool(item.get("enabled", True)),
        })
        if len(out) >= _KEYWORD_DIRS_MAX:
            break
    return out


def _keyword_dir_match(filename: str, rules: Any = None, base_dir: Optional[str] = None) -> str:
    """按文件名找关键词分流目录，未命中返回空串。

    相对规则（dir 不带 /）拼在 base_dir 下；base_dir 为空时退回
    _ARCHIVE_CONFIG["defaultDir"]；仍然没有就判定为未命中（不能投到网盘根）。
    """
    name = str(filename or "").lower()
    if not name:
        return ""
    if rules is None:
        try:
            from core.state import _ARCHIVE_CONFIG
            rules = _ARCHIVE_CONFIG.get("keywordDirs")
        except Exception:  # noqa: BLE001
            return ""
    for r in _keyword_dirs_clean(rules):
        if not r.get("enabled"):
            continue
        for kw in _KEYWORD_SPLIT_RE.split(str(r.get("keyword") or "").lower()):
            if not kw or kw not in name:
                continue
            d = r["dir"]
            if d.startswith("/"):
                return d
            base = base_dir
            if base is None:
                try:
                    from core.state import _ARCHIVE_CONFIG
                    base = str(_ARCHIVE_CONFIG.get("defaultDir") or "")
                except Exception:  # noqa: BLE001
                    base = ""
            norm_base = _archive_norm_dir(str(base or ""))
            if not norm_base or norm_base == "/":
                return ""
            return f"{norm_base}/{d}"
    return ""


def _norm_public_base(raw: str) -> str:
    """归一化 OpenList 对外访问域名（全局唯一，所有页面的「在 OpenList 中打开」共用）。

    接受 `pan.example.com` / `pan.example.com:5244` / `https://pan.example.com`，
    统一补成带 scheme 且无尾斜杠的形式；空串表示「清除，回落到服务器地址」。
    非法输入返回空串，由调用方决定是报错还是当作清除。
    """
    s = str(raw or "").strip()
    if not s:
        return ""
    if "://" in s:
        # 已带 scheme：只接受 http/https。其余（ftp://、file://、javascript: 等）
        # 一律拒绝。若在这里无脑补 http://，ftp://pan.example.com 会变成
        # http://ftp//pan.example.com —— host 被吃成 "ftp"，看似通过校验，
        # 实际指向一个不存在的地址。
        if not re.match(r"^https?://", s, re.I):
            return ""
    else:
        s = "http://" + s
    try:
        parts = urlsplit(s)
    except ValueError:
        return ""
    if parts.scheme.lower() not in ("http", "https") or not parts.hostname:
        return ""
    # 只允许 http(s) + host[:port][/base]，拒绝 userinfo / query / fragment：
    # 这个值会拼进前端跳转 URL，带 userinfo 或 query 太容易被用来伪造跳转。
    if parts.username or parts.password or parts.query or parts.fragment:
        return ""
    host = parts.hostname
    if not re.match(r"^[A-Za-z0-9._\-]+$", host or ""):
        return ""
    netloc = host
    try:
        if parts.port:
            netloc = f"{host}:{int(parts.port)}"
    except ValueError:
        return ""
    base_path = (parts.path or "").rstrip("/")
    return f"{parts.scheme.lower()}://{netloc}{base_path}"


def _archive_join(remote_dir: str, filename: str) -> str:
    """目录 + 文件名 → 完整远端路径（文件名里的 / \\ 落成 _，消除 .. 逃逸，防路径逃逸）。"""
    safe_name = str(filename or "").replace("/", "_").replace("\\", "_").strip() or "未命名"
    while ".." in safe_name:
        safe_name = safe_name.replace("..", "__")
    if not safe_name.strip("._"):
        safe_name = "未命名"
    base = "" if remote_dir == "/" else remote_dir
    return f"{base}/{safe_name}"



# @频道句柄 + 可选的尾部 `_<数字>`（Telegram 批量下载的兄弟文件序号）。
# 必须把序号单独捕获并保留：见 _clean_archive_filename 第 2 步的说明 —— 序号跟着
# 句柄一起被删掉，是同批文件洗成同名、进而互相覆盖的根源。
_AD_HANDLE_RE = re.compile(r"@[A-Za-z0-9_]{3,32}?(_[0-9]{1,6})?(?![A-Za-z0-9_])")
_INDEX_TAIL_RE = re.compile(r"_[0-9]{1,6}$")
# 纯数字名（清洗后只剩序号，如 `@channel_10.mp4` → `10.mp4`）：用作安全网二判定
_NUMERIC_ONLY_RE = re.compile(r"[0-9]{1,9}")


def _keep_trailing_index(m: "re.Match") -> str:
    """句柄整段删掉，但保留其尾部的 `_<数字>`（同批文件的区分标识）。"""
    idx = m.group(1) or ""
    return f" {idx.lstrip('_')} " if idx else " "


def _keep_index_tail(s: str) -> str:
    """把「名字尾部 `_<数字>`」规范成空格分隔，避免与下划线语义混淆。"""
    return _INDEX_TAIL_RE.sub(lambda m: " " + m.group(0)[1:], s)


# 方括号广告标签：要求括号内确实含广告特征词
# 为何**不能**把 `@` 当特征（数据丢失级事故，实测）：`【优优】…电报搜：@siwasc8`
# 含 `@` 会被整段清掉，而同一秒下载的兄弟文件是 `…@siwasc8_10/11/31.mp4`，
# 它们只差句柄后面的序号 —— 句柄一删，同一批文件全部洗成同一个名字，
# 归档时同一路径互相覆盖（云端只剩最后一个，且 deleteLocal 已删本地）。
# 句柄由下方第 2 步 `@[A-Za-z0-9_]{3,32}` 精确处理，无需进括号特征集。
_AD_BRACKET_RE = re.compile(
    r"[【\[（\(][^】\]）\)]*(?:电报|群|发布|分享|关注|首发|唯一|永久|地址|资源|频道|水印|防失联|防封|公众号|微信|企鹅|招商|t\.me|http)[^】\]）\)]*[】\]）\)]",
    re.IGNORECASE,
)
# 网址 / 域名：整段匹配（含 TLD 与路径）。
# 关键约束：TLD 前的标签必须至少含一个字母，否则「电影.2024.xyz」这种
# 纯数字标签会被当成域名啃掉年份；并且绝不能只匹配一半留下 `.com` 残渣。
_AD_URL_RE = re.compile(
    r"(?:https?://)?(?:"
    r"t\.me(?:/[^\s]*)?"
    r"|www\.[A-Za-z0-9_\-]+(?:\.[A-Za-z0-9_\-]+)+"
    r"|[A-Za-z0-9_\-]*[A-Za-z_\-][A-Za-z0-9_\-]*\.(?:com|net|org|xyz|top|cc|me|vip|tv|cn|io)(?:/[^\s]*)?"
    r")",
    re.IGNORECASE,
)


def _clean_archive_filename(raw_name: str, enabled: bool = True) -> str:
    """清洗归档文件名中的 Telegram 广告尾巴、推广群号、推广括号等，
    便于 Emby / Jellyfin / Infuse / 播放器完美刮削识别。

    两条硬约束（都来自真实的数据丢失事故）：

    1. **绝不能吃掉名字主体。** 旧实现在群号规则里写 `(?:电报群?|TG群?|资源群?|发布群?|...)`，
       `群?` 让「群」变成可选，于是独立的「资源」「发布」「首发」「电报」「TG」
       等完全正常的词也被整段删除：
           `资源 2024 1080p.mp4`  ->  `2024 1080p.mp4`   （名字被吃掉）
       域名规则 `www\\.[a-z0-9_]+` 不含 TLD，还会把 `www.example.com.mp4`
       啃掉一半变成 `com.mp4`。

    2. **必须保留扩展名。** 扩展名在清洗前先切分、清洗后原样拼回；
       顺序绝不能反，否则广告规则会顺着名字一路吃到后缀上。
    """
    if not enabled or not raw_name:
        return raw_name
    name, ext = posixpath.splitext(raw_name)
    if not ext:
        # 无扩展名：整体当作名字处理，且不要用 raw_name 覆盖（多后缀名会错位）
        name, ext = raw_name, ""
    original = name

    # 1) 方括号广告标签
    name = _AD_BRACKET_RE.sub(" ", name)
    # 2) @频道句柄
    #    关键（数据丢失级事故根源）：句柄字符集含 `_`，而 Telegram 批量下载的兄弟文件
    #    就差句柄后面的序号 —— `@siwasc8_10` / `@siwasc8_11` / `@siwasc8_31`。
    #    贪心的 `@[A-Za-z0-9_]{3,32}` 会把 `_10` 一起吃进句柄，三个不同文件于是洗出
    #    完全相同的名字，归档时争同一个 remote_path 互相覆盖。
    #    这里改成「照旧清掉整个句柄，但句柄尾部的 `_<数字>` 段保留下来当区分标识」。
    name = _AD_HANDLE_RE.sub(_keep_trailing_index, name)
    # 2b) 上面保留下来的序号若落在名字尾部、且紧贴下划线，规范成空格分隔
    name = _keep_index_tail(name)
    # 3) 推广群号：必须真的带「群 / 组」二字，或紧跟在广告词后的 @句柄。
    #    绝不允许把「资源」「发布」「首发」「电报」「TG」这类正常词单独吃掉。
    name = re.sub(r"(?:电报|TG|资源|发布|首发)(?:群|组)[@A-Za-z0-9_\-]*", " ", name, flags=re.IGNORECASE)
    name = re.sub(r"唯一地址[@A-Za-z0-9_\-]*", " ", name)
    # 4) 网址 / 域名（整段匹配，不留 `.com` 残渣）
    name = _AD_URL_RE.sub(" ", name)
    # 5) 上一步可能留下孤立的 `.tld` 尾巴（如「合集 .cc」），单独清掉
    name = re.sub(r"(?:(?<=\s)|^)\.(?:com|net|org|xyz|top|cc|me|vip|tv|cn|io)(?=\s|$)", " ", name, flags=re.IGNORECASE)
    name = re.sub(r"[ \t]+", " ", name)
    name = re.sub(r"(?:[ \t]*[-—][ \t]*){2,}", " - ", name)
    name = name.strip(" ._-—#")

    # 安全网：清洗过度一律回退原名。改名丢文件，远比留个广告尾巴严重。
    if not name or len(name) < 2:
        name = original.strip(" ._-—#") or original
    # 安全网二：名字被洗成「纯数字」（如 `@channel_10.mp4` → `10.mp4`）时，
    # 序号成了唯一的内容，反而看不出这是什么文件；把它退回原名形态
    # （保留句柄但至少认得出来），避免给用户一串无意义的数字名。
    if _NUMERIC_ONLY_RE.fullmatch(name.strip()):
        fallback = original.strip(" ._-—#") or original
        if fallback and not _NUMERIC_ONLY_RE.fullmatch(fallback.strip()):
            name = fallback
    return f"{name}{ext}" if ext else name


# 常见 MIME → 扩展名（后端未提供 fileName 时，用于把真实后缀补回来）
_MIME_EXT = {
    "video/mp4": ".mp4", "video/x-matroska": ".mkv", "video/webm": ".webm",
    "video/quicktime": ".mov", "video/x-msvideo": ".avi", "video/mpeg": ".mpeg",
    "audio/mpeg": ".mp3", "audio/mp4": ".m4a", "audio/flac": ".flac",
    "audio/ogg": ".ogg", "audio/wav": ".wav", "audio/x-wav": ".wav",
    "image/jpeg": ".jpg", "image/png": ".png", "image/gif": ".gif",
    "image/webp": ".webp", "application/pdf": ".pdf", "application/zip": ".zip",
}


def _ensure_archive_ext(name: str, local_path: str = "", mime: str = "", ftype: str = "") -> str:
    """确保归档文件名带扩展名。

    后端有时不返回 fileName，显示名会退化成「文件 <uniqueId>」（无后缀）。
    直接拿它归档，云端就会多出一个没有后缀的文件——播放器、Emby、Jellyfin
    全都认不出来，用户看到的就是「文件丢失了后缀名」。
    这里依次从 local_path / mimeType / type 推断真实后缀补回去。
    """
    nm = str(name or "").strip()
    if not nm:
        return nm
    if posixpath.splitext(nm)[1]:
        return nm  # 已有后缀，绝不改动
    ext = posixpath.splitext(str(local_path or ""))[1]
    if not ext:
        ext = _MIME_EXT.get(str(mime or "").strip().lower(), "")
    if not ext:
        ext = {"video": ".mp4", "audio": ".mp3", "photo": ".jpg"}.get(str(ftype or "").strip().lower(), "")
    return f"{nm}{ext}" if ext else nm


def _archive_unique_name(
    remote_dir: str,
    filename: str,
    owner_of: Optional[Dict[str, set]] = None,
    uid: str = "",
    suffix: str = "",
) -> str:
    """把清洗后的文件名唯一化：该路径已被**别的文件**占用时补 ` (N)`，返回文件名。

    为什么必须在归档路径上做这一步（数据丢失级事故）：

    1. 文件名清洗会整段删掉 Telegram 广告尾巴，而**区分文件的关键信息经常就长在
       尾巴里**（`…@siwasc8_10.mp4` / `…_11` / `…_31`）。清洗后它们变成完全相同的
       名字，于是多个不同文件指向同一个 `remote_path`。
    2. 后端 OpenList 的同路径上传是**覆盖**语义（受控实测：先传 300000B 再传
       500000B 到同一路径，远端只剩 500000B，两次都返回 200 OK，从返回码和目录
       列表都看不出丢了东西）；两个上传并发时则报
       `resourceModified`（eTag mismatch）。所以「批量失败、手动一个个点却成功」
       是同一处缺陷的两种表现。
    3. `deleteLocal` 默认 True，归档成功即删本地 —— 覆盖 + 删本地 = 云端只剩最后一个，
       其余本地也没了，两头落空。实测已造成 12 个文件（约 11.44 GB）无法找回。

    这里是**最后一道防线**：即使清洗规则本身有偏差（规则集里的 `@` 曾让整段
    方括号名被吃掉），也不会再有两个不同文件争同一个云端路径。

    `owner_of` 是 `{remote_path.lower(): {unique_id, ...}}`；同一 uid 复用自己
    的原路径算安全（同一份内容重复上传是幂等的），只有**别的** uid 占用才让路。
    `suffix` 用于「序号已被清洗吃掉」时把区分信息补回名字。
    """
    base_name = str(filename or "") or "未命名"
    stem, ext = posixpath.splitext(base_name)
    if not ext:
        stem, ext = base_name, ""
    if suffix and suffix not in stem:
        stem = f"{stem} {suffix}"

    def _taken(s: str) -> bool:
        others = (owner_of or {}).get(_archive_join(remote_dir, f"{s}{ext}").lower())
        return bool(others) and any(str(u) != str(uid) for u in others)

    if not _taken(stem):
        return f"{stem}{ext}"
    n = 1
    while _taken(f"{stem} ({n})"):
        n += 1
        if n > 9999:  # 兜底：极端情况用随机串保证唯一
            return f"{stem} ({secrets.token_hex(4)}){ext}"
    return f"{stem} ({n}){ext}"


def _archive_name_suffix(raw_name: str, clean_name: str) -> str:
    """清洗把区分序号吃掉了？返回可补回的短标识（否则空串）。

    背景：Telegram 同批文件常叫 `…@siwasc8_10.mp4` / `…_11` / `…_31`，**只差
    句柄后面的序号**。清洗规则会整段删掉 `@句柄`，序号跟着一起没了 —— 同批文件
    于是洗出同一个名字（实测 22 个不同文件撞同一路径）。

    这里在名字**已经**被洗得没有区分度时，把序号补回名字里，让用户一眼能分辨：
        清洗前 `【优优】…电报搜：@siwasc8_10.mp4`
        清洗后 `【优优】…电报搜：.mp4`       → 补成 `【优优】…电报搜： 10.mp4`
    只在「确实丢了区分信息」时才补：若清洗结果里已含该序号（或本来就没有序号），
    保持原样，避免给正常文件名加噪音。
    """
    raw = str(raw_name or "")
    clean = str(clean_name or "")
    if not raw or not clean:
        return ""
    # 取原始名里最后一个下划线/连字符后的数字段（Telegram 批量后缀）
    m = re.search(r"[_\-.]([0-9]{1,6})(?=\.[A-Za-z0-9]{1,5}$|$)", raw)
    if not m:
        return ""
    tok = m.group(1)
    # 清洗结果里已经保留了就说不上「被吃掉」
    if re.search(r"(?<![0-9])%s(?![0-9])" % re.escape(tok), clean):
        return ""
    return tok


def _same_file_name(a: str, b: str) -> bool:
    """判定两个文件名是否指向同一个文件（用于查重指纹）。

    只容忍「扩展名大小写不同」或「一方缺扩展名」这两种等价情况。

    绝不能用 `split(".")[0]` 比对——那会把
        `剧名.EP01.1080p.mp4`  与  `剧名.EP02.1080p.mp4`
    判成同一个文件，于是第二集在提交/归档时被当成重复**静默跳过**，
    用户真实丢文件。旧实现正是这么写的。
    """
    na = str(a or "").strip().lower()
    nb = str(b or "").strip().lower()
    if not na or not nb:
        return False
    if na == nb:
        return True
    sa, ea = posixpath.splitext(na)
    sb, eb = posixpath.splitext(nb)
    if not ea or not eb:
        # 一方没后缀：只允许主干完全相等（不是前缀、不是只比第一个点之前）
        return (sa or na) == (sb or nb)
    return sa == sb and ea == eb


def _sum_human(files: List[Dict[str, Any]]) -> str:
    total = 0
    has_any = False
    for f in files:
        # 任务行只带 _size_bytes（_to_local_file_from_task 的产物），
        # 只读 size_bytes 会让整页显示「合计 0 B」，文件明明都在盘上。
        b = f.get("size_bytes")
        if b is None:
            b = f.get("_size_bytes")
        if b is not None:
            try:
                total += int(b)
                has_any = True
            except (ValueError, TypeError):
                pass
    return _fmt_size(total) if has_any else "0 B"


def _classify_file_type(ftype: Any, mime: Any) -> str:
    t = str(ftype or "").strip().lower()
    if t in ("video", "animation"):
        return "video"
    if t == "photo":
        return "photo"
    if t == "audio":
        return "audio"
    m = str(mime or "").strip().lower()
    if m.startswith("video/"):
        return "video"
    if m.startswith("image/"):
        return "photo"
    if m.startswith("audio/"):
        return "audio"
    return "document"

# 视频后缀兜底：后端偶尔不给 type/mimeType（历史库里 type 可能落成 document），
# 这种记录靠文件名后缀认。表里只放「一定是视频」的容器，宁可漏也不放图片进来。
_VIDEO_EXTS = (".mp4", ".mkv", ".mov", ".webm", ".avi", ".flv", ".wmv", ".m4v",
               ".mpg", ".mpeg", ".ts", ".m2ts", ".3gp", ".rmvb", ".rm")


def _is_video_rec(rec: Dict[str, Any]) -> bool:
    """链接解析出来的一条记录是不是视频（用户 m06450：链接里混着的图片不要）。

    判据按可靠性排序：后端 type/mimeType 优先，其次文件名后缀；都不认识就判否 ——
    宁可漏掉一个罕见容器，也不让图片混进解析结果、缩略图九宫格和下载队列。
    """
    if not isinstance(rec, dict):
        return False
    ftype = _pick(rec, "type", "_type", default="")
    mime = _pick(rec, "mimeType", "_mimeType", default="")
    if _classify_file_type(ftype, mime) == "video":
        return True
    name = str(_pick(rec, "fileName", "filename", "name", "title", default="") or "").strip().lower()
    return bool(name) and name.endswith(_VIDEO_EXTS)



def _match_size_bucket(size_bytes: Any, bucket: str) -> bool:
    if not bucket:
        return True
    if size_bytes is None:
        return False
    try:
        b = int(size_bytes)
    except (TypeError, ValueError):
        return False
    if bucket == "lt100mb":
        return 0 < b < 100 * 1024 ** 2
    if bucket == "100mb-500mb":
        return 100 * 1024 ** 2 <= b < 500 * 1024 ** 2
    if bucket == "gt1gb":
        return b >= 1024 ** 3
    return False


def _mask_secret(val: Any) -> str:
    s = str(val or "")
    if not s:
        return ""
    if len(s) <= 4:
        return "****"
    return s[:2] + "****" + s[-2:]


def _mask_token(tok: str) -> str:
    tok = str(tok or "").strip()
    if len(tok) > 10:
        return tok[:6] + "******" + tok[-4:]
    elif tok:
        return "******"
    return ""



def _extract_flood_wait_seconds(data: Any) -> Optional[int]:
    """智能从 TDLib 返回、HTTP 响应体或异常中提取限流秒数。"""
    if not data:
        return None
    if isinstance(data, dict):
        params = data.get("parameters")
        if isinstance(params, dict) and params.get("retry_after"):
            try:
                return int(params["retry_after"])
            except (ValueError, TypeError):
                pass
        code = data.get("code") or data.get("error_code")
        msg = str(data.get("message") or data.get("description") or "")
        m = FLOOD_WAIT_REGEX.search(msg)
        if m:
            try:
                return int(m.group(1))
            except (ValueError, TypeError):
                pass
        if code in (420, 429):
            m = re.search(r"(\d+)", msg)
            if m:
                try:
                    return int(m.group(1))
                except (ValueError, TypeError):
                    pass
            return 30
    elif isinstance(data, (str, bytes)):
        s = data.decode("utf-8", errors="ignore") if isinstance(data, bytes) else str(data)
        m = FLOOD_WAIT_REGEX.search(s)
        if m:
            try:
                return int(m.group(1))
            except (ValueError, TypeError):
                pass
    elif isinstance(data, Exception):
        m = FLOOD_WAIT_REGEX.search(str(data))
        if m:
            try:
                return int(m.group(1))
            except (ValueError, TypeError):
                pass
    return None


ALLOWED_TG_DOMAINS = {"t.me", "telegram.me", "telegram.dog"}

RE_TG_PRIVATE = re.compile(
    r"^c/(\d{5,20})(?:/(\d+))?/(\d{1,12})$",
    re.IGNORECASE
)
RE_TG_PUBLIC = re.compile(
    r"^([a-zA-Z0-9_]{4,32})(?:/(\d+))?/(\d{1,12})$",
    re.IGNORECASE
)

_LINK_PATTERNS = [
    re.compile(r"t\.me/([A-Za-z0-9_]{4,32})/(\d{1,12})"),
    re.compile(r"t\.me/c/(\d{5,20})/(\d{1,12})"),
]


def _tg_err(e: Exception) -> str:
    """从 httpx.HTTPError / 后端错误体里提取可读信息。"""
    resp = getattr(e, "response", None)
    if resp is not None:
        try:
            data = resp.json()
            err = data.get("error")
            if isinstance(err, dict):
                return str(err.get("message") or err.get("code") or resp.status_code)
            if isinstance(err, str):
                return err
        except Exception:  # noqa: BLE001
            pass
        return f"后端返回 {resp.status_code}"
    msg = str(e).strip()
    return msg if msg else e.__class__.__name__


def _tg_err_public(e: Exception) -> str:
    """客户端安全版错误文案：不回显后端错误结构/内网 URL/部署拓扑。"""
    resp = getattr(e, "response", None)
    if resp is not None:
        code = resp.status_code
        if code == 429:
            return "操作过于频繁，请稍后重试"
        if code in (401, 403):
            return "没有权限执行该操作，请重新登录后重试"
        if code >= 500:
            return "后端服务暂时不可用，请稍后重试"
        return "操作失败，请稍后重试"
    return "操作失败，请稍后重试"

