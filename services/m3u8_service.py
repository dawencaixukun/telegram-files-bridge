# -*- coding: utf-8 -*-
"""
services/m3u8_service.py — OmniSnag 远端 M3U8 下载桥接服务
=========================================================
负责 M3U8 播放列表探测解析、任务队列调度、分片流式下载、
AES-128 解密、ffmpeg 转封装/拼接合并、断点续传与持久化。
"""

import asyncio
import hmac
import ipaddress
import json
import logging
import os
import re
import secrets
import shutil
import socket
import threading
import time
import urllib.parse
import urllib.request
from typing import Any, Dict, List, Optional, Tuple

import httpx

from core.config import BASE_DIR
from core import paths
from core.state_io import load_json, save_json
from services.proxy_service import httpx_kwargs_for_url as _proxy_kw
from services.thumb_common import ffmpeg_bin as _ffmpeg_tool

log = logging.getLogger("m3u8_service")

# ---------------------------------------------------------------------
# 常量与路径配置
# ---------------------------------------------------------------------
DOWNLOADS_DIR = paths.downloads()


def _dl_dir() -> str:
    """当前下载落盘根：界面选盘（spec §10.5）保存即生效，每次现算。"""
    try:
        from services import multidisk
        got = multidisk.active_downloads_dir()
        if got:
            return got
    except Exception:  # noqa: BLE001
        pass
    return DOWNLOADS_DIR
_M3U8_TASKS_FILE = paths.state(".m3u8_tasks.json")

_M3U8_MAX_CONCURRENT_DOWNLOADS = 3
_M3U8_MAX_QUEUE = 50
_M3U8_SEGMENT_CONCURRENCY = 6

_M3U8_TASKS: Dict[str, Dict[str, Any]] = {}
_M3U8_ACTIVE_TASKS: Dict[str, asyncio.Task] = {}
_M3U8_SUBPROCESSES: Dict[str, asyncio.subprocess.Process] = {}
_M3U8_CANCELLED_SET = set()
_M3U8_SEMAPHORE: Optional[asyncio.Semaphore] = None

# 落地路径分配锁：同名任务并发合并时，os.path.exists 检查会同时通过，
# 两个任务都拿到同一个 name.mp4，后者（ffmpeg -y）覆盖前者。这里用进程内
# 保留集合把「已分配但还没落盘」的名字也算成占用，任务结束后再释放。
_OUTPUT_PATH_LOCK = threading.Lock()
_RESERVED_OUTPUT_PATHS: set = set()

# 限流记录：token -> [timestamps]
_RATE_LIMITS: Dict[str, List[float]] = {}


# ---------------------------------------------------------------------
# 1. Token 鉴权管理
# ---------------------------------------------------------------------
def _ext_token_path() -> str:
    if os.environ.get("EXT_TOKEN_FILE"):
        return os.environ["EXT_TOKEN_FILE"]
    base_token = os.path.join(BASE_DIR, ".ext_token")
    if os.path.exists(base_token):
        return base_token
    app_data_token = paths.secrets(".ext_token")
    if os.path.exists(app_data_token):
        return app_data_token
    return base_token


def get_or_create_ext_token() -> str:
    """读取或创建插件 Token（权限 0600）。"""
    path = _ext_token_path()
    if os.path.exists(path):
        try:
            with open(path, "r", encoding="utf-8") as f:
                t = f.read().strip()
                if t:
                    return t
        except Exception as e:
            log.warning("读取 .ext_token 失败: %s", e)

    token = secrets.token_urlsafe(32)
    try:
        flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC
        fd = os.open(path, flags, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(token + "\n")
        # 兼容 app-data 目录
        alt_path = paths.secrets(".ext_token")
        if alt_path != path:
            try:
                fd_alt = os.open(alt_path, flags, 0o600)
                with os.fdopen(fd_alt, "w", encoding="utf-8") as f_alt:
                    f_alt.write(token + "\n")
            except Exception:
                pass
    except Exception as e:
        log.error("创建 .ext_token 失败: %s", e)
    return token


def verify_ext_token(provided_token: str) -> bool:
    """比对 X-Ext-Token（常数时间防时序攻击）。"""
    if not provided_token or not isinstance(provided_token, str):
        return False
    expected = get_or_create_ext_token()
    if not expected:
        return False
    return hmac.compare_digest(provided_token.strip(), expected.strip())


# ---------------------------------------------------------------------
# 2. SSRF 护栏与限流
# ---------------------------------------------------------------------
# 代理 TUN + fake-ip（Clash/mihomo 等）会把所有域名解析成 RFC 2544 基准段
# 198.18.0.0/15 内的假地址，系统解析结果不能代表目标真实地址：此时改用
# 公共 DNS over HTTPS（按 IP 直连，不依赖本机 DNS）复核真实 A/AAAA 后再判定。
# /15 已同时覆盖 198.18.0.0/16 与 198.19.0.0/16。
_FAKE_IP_NETS = (ipaddress.ip_network("198.18.0.0/15"),)
_DOH_ENDPOINTS = (
    "https://223.5.5.5/resolve?name={name}&type={rtype}",   # AliDNS
    "https://1.1.1.1/dns-query?name={name}&type={rtype}",   # Cloudflare
    "https://8.8.8.8/resolve?name={name}&type={rtype}",     # Google
)
_DOH_TIMEOUT = 4.0
# 整轮复核的总耗时上限：没网/被墙时不让每个端点都吃满 _DOH_TIMEOUT
# （3 端点 × 2 记录类型 × 4s = 24s 会把提交接口拖死）。
_DOH_TOTAL_BUDGET = 8.0


def _is_fake_ip(ip: Any) -> bool:
    return any(ip in net for net in _FAKE_IP_NETS)


def _is_blocked_ip(ip: Any) -> bool:
    return (
        ip.is_loopback
        or ip.is_private
        or ip.is_link_local
        or ip.is_multicast
        or ip.is_reserved
        or ip.is_unspecified
    )


def _doh_open(req, url: str, timeout: float):
    """DoH 请求统一出口：配置了代理时走代理（SSRF 复核在国内无 TUN 也能通）；
    http 代理走 urllib ProxyHandler，socks5 代理走 httpx 同步客户端。"""
    kw = _proxy_kw(url)
    proxy = kw.get("proxy") or ""
    if not proxy:
        return urllib.request.urlopen(req, timeout=timeout)
    if proxy.startswith("socks"):
        import httpx as _httpx
        return _httpx.Client(**kw, timeout=timeout, follow_redirects=True).get(url)
    opener = urllib.request.build_opener(
        urllib.request.ProxyHandler({"http": proxy, "https": proxy}))
    return opener.open(req, timeout=timeout)


def _doh_resolve(hostname: str) -> Tuple[List[str], List[str]]:
    """用公共 DoH 解析真实 A/AAAA 记录。返回 (IP 列表, 错误明细列表)。

    逐个端点尝试，某个端点拿到任一记录即返回；全部失败返回 ([], errors)。
    整轮复核受 _DOH_TOTAL_BUDGET 约束，预算耗尽即返回（调用方按 fail-closed 拦截）。
    """
    errors: List[str] = []
    qname = urllib.parse.quote(hostname, safe="")
    deadline = time.monotonic() + _DOH_TOTAL_BUDGET
    for tmpl in _DOH_ENDPOINTS:
        host_label = urllib.parse.urlparse(tmpl).hostname or tmpl
        if deadline - time.monotonic() <= 0:
            errors.append(f"{host_label}: 公共 DNS 复核总耗时超过 {_DOH_TOTAL_BUDGET:.0f}s，已放弃")
            return [], errors
        ips: List[str] = []
        answered = False
        for rtype in ("A", "AAAA"):
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                errors.append(f"{host_label} {rtype}: 公共 DNS 复核总耗时超过 {_DOH_TOTAL_BUDGET:.0f}s，已放弃")
                return ([], errors) if not ips else (ips, errors)
            url = tmpl.format(name=qname, rtype=rtype)
            try:
                req = urllib.request.Request(
                    url,
                    headers={"accept": "application/dns-json", "user-agent": "tgb-ssrf-check/1.0"},
                )
                with _doh_open(req, url, min(_DOH_TIMEOUT, remaining)) as resp:
                    data = json.loads(resp.read(65536).decode("utf-8", "replace"))
                answered = True
                for ans in data.get("Answer") or []:
                    if ans.get("type") in (1, 28) and ans.get("data"):
                        cand = str(ans["data"]).strip()
                        try:
                            ipaddress.ip_address(cand)
                        except ValueError:
                            continue
                        if cand not in ips:
                            ips.append(cand)
            except Exception as e:  # noqa: BLE001
                errors.append(f"{host_label} {rtype}: {e}")
        if ips:
            return ips, errors
        if answered:
            errors.append(f"{host_label}: 无 A/AAAA 记录")
    return [], errors


def is_ssrf_safe_url(url: str) -> Tuple[bool, str]:
    """SSRF 护栏：解析目标域名后拒绝私网/环回/链路本地/保留地址，仅允许 http(s)。

    若系统解析结果为代理 fake-IP（198.18.0.0/15），改用公共 DoH 复核真实 IP 再判定；
    复核失败则按拦截处理（fail-closed），并在原因里带上可诊断明细。
    """
    if os.environ.get("EXT_M3U8_ALLOW_LOCAL"):
        return True, ""
    try:
        parsed = urllib.parse.urlparse(url)
    except Exception as e:
        return False, f"无效的 URL 格式: {e}"

    if parsed.scheme.lower() not in ("http", "https"):
        return False, "只允许 http:// 或 https:// 协议"

    hostname = parsed.hostname
    if not hostname:
        return False, "缺少有效的主机名"

    try:
        ip = ipaddress.ip_address(hostname)
        # 字面量 fake-IP（198.18.0.0/15）直接拦：没有域名可回查真实 IP，不能放行。
        if _is_blocked_ip(ip) or _is_fake_ip(ip):
            return False, f"目标地址被 SSRF 护栏拦截（禁止访问私网/环回/保留地址：{hostname}）"
        return True, ""
    except ValueError:
        pass

    try:
        addr_infos = socket.getaddrinfo(hostname, None)
    except socket.gaierror as e:
        return False, f"域名解析失败: {e}"
    except Exception as e:
        return False, f"域名解析异常: {e}"
    if not addr_infos:
        return False, "域名解析失败（未获得有效 IP）"

    resolved: List[Any] = []
    for addr in addr_infos:
        try:
            ip = ipaddress.ip_address(str(addr[4][0]).split("%", 1)[0])
        except (ValueError, IndexError):
            continue
        if ip not in resolved:
            resolved.append(ip)
    if not resolved:
        return False, "域名解析失败（未获得有效 IP）"

    fake_ips = [str(ip) for ip in resolved if _is_fake_ip(ip)]
    # 非 fake-IP 的系统解析结果一律按真实地址校验：即使同时混入 fake-IP，
    # 只要还有真实的私网/环回地址就立即拦截，避免「fake + 内网」混合应答
    # 借 DoH 复核结果把内网地址一起放过去。
    real_blocked = [str(ip) for ip in resolved if not _is_fake_ip(ip) and _is_blocked_ip(ip)]
    if real_blocked:
        log.warning("SSRF 拦截: %s → %s", hostname, real_blocked)
        return False, f"目标地址被 SSRF 护栏拦截（禁止访问私网/环回/保留地址：{hostname} → {', '.join(real_blocked)}）"
    if fake_ips:
        doh_ips, doh_errors = _doh_resolve(hostname)
        doh_parsed: List[Any] = []
        for s in doh_ips:
            try:
                doh_parsed.append(ipaddress.ip_address(s))
            except ValueError:
                continue
        if not doh_parsed:
            detail = "；".join(doh_errors[:4]) or "公共 DNS 无返回"
            log.warning("SSRF 复核失败: %s 系统解析=%s（fake-IP），DoH 无结果: %s", hostname, resolved, detail)
            return False, (
                f"目标地址疑似代理 fake-IP（{hostname} → {', '.join(fake_ips)}），"
                f"公共 DNS 复核未取得真实 IP（{detail}），已按 SSRF 护栏拦截"
            )
        resolved = doh_parsed

    blocked = [str(ip) for ip in resolved if _is_blocked_ip(ip)]
    if blocked:
        via = f"（代理 fake-IP {', '.join(fake_ips)} → 真实 IP）" if fake_ips else ""
        log.warning("SSRF 拦截: %s → %s%s", hostname, blocked, via)
        return False, f"目标地址被 SSRF 护栏拦截（禁止访问私网/环回/保留地址：{hostname} → {', '.join(blocked)}）"

    if fake_ips:
        log.info("SSRF 放行: %s 系统解析为 fake-IP %s，公共 DNS 复核为 %s", hostname, fake_ips, [str(i) for i in resolved])
    return True, ""


def check_ext_rate_limit(token: str, max_requests: int = 120, window: float = 60.0) -> bool:
    """限流：每 Token 60 秒 120 次。"""
    now = time.time()
    times = _RATE_LIMITS.setdefault(token, [])
    cutoff = now - window
    times[:] = [t for t in times if t > cutoff]
    if len(times) >= max_requests:
        return False
    times.append(now)
    return True


# ---------------------------------------------------------------------
# 3. M3U8 解析逻辑
# ---------------------------------------------------------------------
def _parse_m3u8_attrs(attr_str: str) -> Dict[str, str]:
    res = {}
    for k, v1, v2 in re.findall(r"([A-Z0-9\-]+)=(?:\"([^\"]*)\"|([^,]*))", attr_str):
        res[k] = v1 if v1 != "" else v2
    return res


def parse_m3u8_content(content: str, base_url: str) -> Dict[str, Any]:
    """解析 M3U8 内容：区分 master 与 media 变体。"""
    lines = [line.strip() for line in content.splitlines() if line.strip()]
    if any(line.startswith("#EXT-X-STREAM-INF") for line in lines):
        variants = []
        i = 0
        while i < len(lines):
            line = lines[i]
            if line.startswith("#EXT-X-STREAM-INF:"):
                clean_attrs = _parse_m3u8_attrs(line[len("#EXT-X-STREAM-INF:"):])
                uri = None
                j = i + 1
                while j < len(lines):
                    if not lines[j].startswith("#"):
                        uri = lines[j]
                        i = j
                        break
                    j += 1
                if uri:
                    full_url = urllib.parse.urljoin(base_url, uri)
                    bw = int(clean_attrs.get("BANDWIDTH", 0) or 0)
                    res = clean_attrs.get("RESOLUTION", "")
                    codecs = clean_attrs.get("CODECS", "")
                    name = clean_attrs.get("NAME") or res or (f"{bw // 1000}k" if bw else f"variant_{len(variants) + 1}")
                    variants.append({
                        "url": full_url,
                        "name": name,
                        "resolution": res,
                        "bandwidth": bw,
                        "codecs": codecs
                    })
            i += 1
        return {"kind": "master", "variants": variants}

    segments = []
    durations = []
    encrypted = False
    init_segment = False

    i = 0
    while i < len(lines):
        line = lines[i]
        if line.startswith("#EXT-X-KEY:"):
            clean_attrs = _parse_m3u8_attrs(line[len("#EXT-X-KEY:"):])
            method = clean_attrs.get("METHOD", "").upper()
            if method and method != "NONE":
                encrypted = True
        elif line.startswith("#EXT-X-MAP:"):
            init_segment = True
        elif line.startswith("#EXTINF:"):
            inf = line[len("#EXTINF:"):].split(",")[0].strip()
            try:
                durations.append(float(inf))
            except Exception:
                durations.append(0.0)
            j = i + 1
            while j < len(lines):
                if not lines[j].startswith("#"):
                    seg_uri = lines[j]
                    if ".m4s" in seg_uri.lower():
                        init_segment = True
                    segments.append(seg_uri)
                    i = j
                    break
                j += 1
        i += 1

    return {
        "kind": "media",
        "url": base_url,
        "segments": len(segments),
        "duration_secs": round(sum(durations), 2),
        "encrypted": encrypted,
        "init_segment": init_segment
    }


def _build_upstream_headers(headers: Optional[Dict[str, Any]] = None) -> Dict[str, str]:
    out = {}
    if headers and isinstance(headers, dict):
        ref = headers.get("referer") or headers.get("Referer")
        ua = headers.get("user_agent") or headers.get("User-Agent")
        if ref:
            out["Referer"] = str(ref)
        if ua:
            out["User-Agent"] = str(ua)
    if "User-Agent" not in out:
        out["User-Agent"] = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
    return out


_M3U8_MAX_REDIRECTS = 5


async def _ssrf_guarded_get(url: str, *, headers: Dict[str, str], timeout: float,
                            what: str = "上游地址"):
    """带 SSRF 校验的 GET，返回 (resp, 最终 URL)：请求前验一次，每跳 302 再验一次。

    播放列表里的变体/分片/密钥/init URL 全部来自外部文件（提交者可控）。
    原先只校验入口 URL、拉取时还开着自动跟跳 —— 分片指向
    http://127.0.0.1:... 或先 302 跳内网都会被服务端拉回来拼进成品文件。
    这里改成手动跟跳：每一跳都先过 is_ssrf_safe_url，被拦就抛 RuntimeError。
    """
    cur = url
    for _hop in range(_M3U8_MAX_REDIRECTS + 1):
        ok, reason = is_ssrf_safe_url(cur)
        if not ok:
            raise RuntimeError(f"{what}未通过 SSRF 校验：{reason}")
        async with httpx.AsyncClient(timeout=timeout, follow_redirects=False,
                                     **_proxy_kw(cur)) as client:
            resp = await client.get(cur, headers=headers)
        if resp.status_code in (301, 302, 303, 307, 308):
            loc = resp.headers.get("location") or ""
            if not loc:
                return resp, cur
            cur = urllib.parse.urljoin(cur, loc)
            continue
        return resp, cur
    raise RuntimeError(f"{what}重定向次数过多（超过 {_M3U8_MAX_REDIRECTS} 跳）")


async def resolve_m3u8(url: str, headers: Optional[Dict[str, Any]] = None) -> Tuple[bool, int, Dict[str, Any]]:
    """探测解析 M3U8 目标地址。返回 (success, status_code, data_or_error_dict)。"""
    safe, reason = is_ssrf_safe_url(url)
    if not safe:
        return False, 400, {"ok": False, "message": reason}

    req_headers = _build_upstream_headers(headers)
    try:
        resp, final_url = await _ssrf_guarded_get(
            url, headers=req_headers, timeout=20.0, what="入口播放列表")
        if resp.status_code >= 400:
            return False, 502, {"ok": False, "message": f"上游服务器返回 HTTP {resp.status_code}"}
        content = resp.text
    except Exception as e:
        return False, 502, {"ok": False, "message": f"连接上游失败: {e}"}

    if not content or ("#EXTM3U" not in content and "#EXT-X-" not in content):
        return False, 502, {"ok": False, "message": "上游响应内容不是合法的 M3U8 播放列表"}

    try:
        parsed = parse_m3u8_content(content, final_url)
        res = {"ok": True}
        res.update(parsed)
        return True, 200, res
    except Exception as e:
        return False, 502, {"ok": False, "message": f"解析 M3U8 格式失败: {e}"}


# ---------------------------------------------------------------------
# 4. 任务状态持久化与管理
# ---------------------------------------------------------------------
def _m3u8_tasks_load() -> None:
    global _M3U8_TASKS
    if not os.path.exists(_M3U8_TASKS_FILE):
        _M3U8_TASKS = {}
        return
    try:
        data = load_json(_M3U8_TASKS_FILE)
        if isinstance(data, list):
            _M3U8_TASKS = {t["id"]: t for t in data if isinstance(t, dict) and "id" in t}
        elif isinstance(data, dict):
            items = data.get("tasks", data)
            if isinstance(items, list):
                _M3U8_TASKS = {t["id"]: t for t in items if isinstance(t, dict) and "id" in t}
            elif isinstance(items, dict):
                _M3U8_TASKS = items
        # 重启后将未完成任务标记为中断
        changed = False
        for t in _M3U8_TASKS.values():
            if t.get("state") in ("queued", "running"):
                t["state"] = "failed"
                t["error"] = "服务重启，任务已中断"
                t["updated_at"] = time.time()
                changed = True
        if changed:
            _m3u8_tasks_save()
    except Exception as e:
        log.warning("读取 .m3u8_tasks.json 失败: %s", e)
        _M3U8_TASKS = {}


def _m3u8_tasks_save() -> None:
    try:
        save_json(_M3U8_TASKS_FILE, {"tasks": list(_M3U8_TASKS.values())}, indent=2)
    except Exception as e:
        log.warning("保存 .m3u8_tasks.json 失败: %s", e)


def _clean_old_m3u8_tasks(keep_count: int = 100, max_age_days: int = 7) -> None:
    now = time.time()
    max_age_secs = max_age_days * 86400
    finished = [
        t for t in _M3U8_TASKS.values()
        if t.get("state") in ("done", "failed", "cancelled")
    ]
    finished.sort(key=lambda t: t.get("updated_at", 0), reverse=True)
    to_delete = set()
    for idx, t in enumerate(finished):
        age = now - t.get("updated_at", now)
        if idx >= keep_count or age > max_age_secs:
            to_delete.add(t["id"])
    if to_delete:
        for tid in to_delete:
            gone = _M3U8_TASKS.pop(tid, None)
            if gone is not None:
                # 记录都没了就没法再「重试续传」，分片目录留着只是占盘，跟着回收
                try:
                    _safe_remove_task_dir(gone)
                except Exception:  # noqa: BLE001
                    pass
        _m3u8_tasks_save()


# ---------------------------------------------------------------------
# 5. 文件名清洗与查重
# ---------------------------------------------------------------------
def _clean_m3u8_filename(title: str, url: str) -> str:
    name = (title or "").strip()
    if not name:
        parsed = urllib.parse.urlparse(url)
        path_name = os.path.basename(parsed.path)
        if path_name and path_name.lower().endswith(".m3u8"):
            name = path_name[:-5]
        elif path_name:
            name = path_name
        else:
            name = "m3u8_video"
    name = re.sub(r'[\\/:*?"<>|\x00-\x1f]', "_", name).strip(". ")
    name = re.sub(r"_+", "_", name)
    if not name:
        name = "m3u8_video"
    if not name.lower().endswith(".mp4"):
        name += ".mp4"
    return name


def _resolve_unique_filepath(downloads_dir: str, filename: str) -> str:
    """分配一个不与他人冲突的落地路径，并**立刻保留**它。

    只查 os.path.exists 不够：两个同名任务并发合并时文件都还没落盘，两边
    会同时通过检查拿到同一个路径，后写的那个覆盖前一个（ffmpeg -y）。
    保留集合把「已分配、未落盘」也算作占用；任务结束由 _release_output_path 释放。
    """
    base, ext = os.path.splitext(filename)
    candidate = filename
    counter = 1
    with _OUTPUT_PATH_LOCK:
        while True:
            path = os.path.abspath(os.path.join(downloads_dir, candidate))
            if not os.path.exists(path) and path not in _RESERVED_OUTPUT_PATHS:
                _RESERVED_OUTPUT_PATHS.add(path)
                return path
            candidate = f"{base}_{counter}{ext}"
            counter += 1


def _release_output_path(path: str) -> None:
    """任务结束（成功/失败/取消）后释放路径保留，避免集合无界增长。"""
    if not path:
        return
    with _OUTPUT_PATH_LOCK:
        _RESERVED_OUTPUT_PATHS.discard(os.path.abspath(path))


# ---------------------------------------------------------------------
# 6. AES-128 解密助手
# ---------------------------------------------------------------------
def _decrypt_aes_128(data: bytes, key: bytes, iv: bytes) -> bytes:
    from cryptography.hazmat.primitives import padding
    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

    cipher = Cipher(algorithms.AES(key), modes.CBC(iv))
    decryptor = cipher.decryptor()
    decrypted = decryptor.update(data) + decryptor.finalize()
    unpadder = padding.PKCS7(128).unpadder()
    try:
        return unpadder.update(decrypted) + unpadder.finalize()
    except Exception:
        return decrypted


# ---------------------------------------------------------------------
# 7. 任务下载与合并核心 Worker
# ---------------------------------------------------------------------
def _get_semaphore() -> asyncio.Semaphore:
    global _M3U8_SEMAPHORE
    if _M3U8_SEMAPHORE is None:
        _M3U8_SEMAPHORE = asyncio.Semaphore(_M3U8_MAX_CONCURRENT_DOWNLOADS)
    return _M3U8_SEMAPHORE


async def _download_worker(task_id: str) -> None:
    sem = _get_semaphore()
    async with sem:
        task = _M3U8_TASKS.get(task_id)
        if not task or task.get("state") == "cancelled" or task_id in _M3U8_CANCELLED_SET:
            return

        task["state"] = "running"
        task["phase"] = "downloading"
        task["updated_at"] = time.time()
        _m3u8_tasks_save()

        url = task["url"]
        headers = task.get("headers") or {}
        req_headers = _build_upstream_headers(headers)

        dl_dir = _dl_dir()
        os.makedirs(dl_dir, exist_ok=True)
        tmp_dir = os.path.join(dl_dir, f".m3u8_tmp_{task_id}")
        os.makedirs(tmp_dir, exist_ok=True)

        final_out_path = ""
        try:
            # 1. 获取最新 playlist
            resp, url = await _ssrf_guarded_get(
                url, headers=req_headers, timeout=20.0, what="播放列表")
            if resp.status_code >= 400:
                raise RuntimeError(f"拉取播放列表失败: HTTP {resp.status_code}")
            content = resp.text

            # 若为 master 播放列表，自动选择最高清晰度变体
            parsed = parse_m3u8_content(content, url)
            if parsed.get("kind") == "master":
                variants = parsed.get("variants") or []
                if not variants:
                    raise RuntimeError("主播放列表无有效清晰度变体")
                variants.sort(key=lambda v: (v.get("bandwidth") or 0), reverse=True)
                target_url = variants[0]["url"]
                resp, target_url = await _ssrf_guarded_get(
                    target_url, headers=req_headers, timeout=20.0, what="变体播放列表")
                if resp.status_code >= 400:
                    raise RuntimeError(f"拉取变体列表失败: HTTP {resp.status_code}")
                content = resp.text
                url = target_url

            # 2. 逐行详细解析 segments 与 keys
            lines = [line.strip() for line in content.splitlines() if line.strip()]
            segment_items = []
            init_item = None
            media_seq = 0
            current_key_raw = None
            durations = []

            i = 0
            while i < len(lines):
                line = lines[i]
                if line.startswith("#EXT-X-MEDIA-SEQUENCE:"):
                    try:
                        media_seq = int(line.split(":", 1)[1])
                    except Exception:
                        pass
                elif line.startswith("#EXT-X-KEY:"):
                    current_key_raw = _parse_m3u8_attrs(line[len("#EXT-X-KEY:"):])
                elif line.startswith("#EXT-X-MAP:"):
                    map_attrs = _parse_m3u8_attrs(line[len("#EXT-X-MAP:"):])
                    init_uri = map_attrs.get("URI")
                    if init_uri:
                        init_item = urllib.parse.urljoin(url, init_uri)
                elif line.startswith("#EXTINF:"):
                    inf = line[len("#EXTINF:"):].split(",")[0].strip()
                    try:
                        dur = float(inf)
                    except Exception:
                        dur = 0.0
                    durations.append(dur)
                    j = i + 1
                    while j < len(lines):
                        if not lines[j].startswith("#"):
                            seg_uri = lines[j]
                            seq_idx = media_seq + len(segment_items)
                            segment_items.append({
                                "idx": len(segment_items),
                                "url": urllib.parse.urljoin(url, seg_uri),
                                "seq": seq_idx,
                                "key_info": dict(current_key_raw) if current_key_raw else None,
                            })
                            i = j
                            break
                        j += 1
                i += 1

            if not segment_items:
                raise RuntimeError("播放列表未包含有效媒体分片")

            task["total_segments"] = len(segment_items)
            task["duration_secs"] = round(sum(durations), 2)
            task["encrypted"] = any(s.get("key_info") and s["key_info"].get("METHOD", "").upper() == "AES-128" for s in segment_items)
            task["init_segment"] = bool(init_item) or any(".m4s" in s["url"].lower() for s in segment_items)
            _m3u8_tasks_save()

            # 3. 密钥拉取与缓存
            key_cache: Dict[str, bytes] = {}
            for item in segment_items:
                kinfo = item.get("key_info")
                if kinfo and kinfo.get("METHOD", "").upper() == "AES-128":
                    kuri = kinfo.get("URI")
                    if kuri:
                        abs_kurl = urllib.parse.urljoin(url, kuri)
                        if abs_kurl not in key_cache:
                            kresp, _ = await _ssrf_guarded_get(
                                abs_kurl, headers=req_headers, timeout=15.0, what="解密密钥")
                            if kresp.status_code != 200:
                                raise RuntimeError(f"拉取解密密钥失败: HTTP {kresp.status_code}")
                            key_cache[abs_kurl] = kresp.content

            # 4. 下载 init 分片（若存在）
            init_file = None
            if init_item:
                init_file = os.path.join(tmp_dir, "init.mp4")
                if not (os.path.exists(init_file) and os.path.getsize(init_file) > 0):
                    iresp, _ = await _ssrf_guarded_get(
                        init_item, headers=req_headers, timeout=20.0, what="init 分片")
                    if iresp.status_code != 200:
                        raise RuntimeError(f"拉取 init 分片失败: HTTP {iresp.status_code}")
                    with open(init_file, "wb") as f:
                        f.write(iresp.content)

            # 5. 并发下载媒体分片（支持断点续传）
            seg_sem = asyncio.Semaphore(_M3U8_SEGMENT_CONCURRENCY)
            downloaded_bytes = 0
            done_segments = 0
            last_speed_time = time.time()
            last_speed_bytes = 0

            # 扫描已下载的分片（用于续传）
            for item in segment_items:
                sfile = os.path.join(tmp_dir, f"seg_{item['idx']:06d}.ts")
                if os.path.exists(sfile) and os.path.getsize(sfile) > 0:
                    done_segments += 1
                    downloaded_bytes += os.path.getsize(sfile)

            task["done_segments"] = done_segments
            task["downloaded_bytes"] = downloaded_bytes
            _m3u8_tasks_save()

            async def _fetch_segment(item: Dict[str, Any]):
                nonlocal downloaded_bytes, done_segments, last_speed_time, last_speed_bytes
                if task_id in _M3U8_CANCELLED_SET or task.get("state") == "cancelled":
                    raise asyncio.CancelledError()

                sfile = os.path.join(tmp_dir, f"seg_{item['idx']:06d}.ts")
                if os.path.exists(sfile) and os.path.getsize(sfile) > 0:
                    return

                async with seg_sem:
                    if task_id in _M3U8_CANCELLED_SET or task.get("state") == "cancelled":
                        raise asyncio.CancelledError()

                    sresp, _ = await _ssrf_guarded_get(
                        item["url"], headers=req_headers, timeout=30.0,
                        what=f"分片 {item['idx']}")
                    if sresp.status_code != 200:
                        raise RuntimeError(f"分片 {item['idx']} 下载失败: HTTP {sresp.status_code}")
                    data = sresp.content

                    kinfo = item.get("key_info")
                    if kinfo and kinfo.get("METHOD", "").upper() == "AES-128":
                        abs_kurl = urllib.parse.urljoin(url, kinfo.get("URI", ""))
                        key = key_cache.get(abs_kurl)
                        if not key:
                            raise RuntimeError("未找到分片对应的解密密钥")
                        iv_raw = kinfo.get("IV")
                        if iv_raw:
                            iv_clean = iv_raw[2:] if iv_raw.lower().startswith("0x") else iv_raw
                            iv = bytes.fromhex(iv_clean)
                        else:
                            iv = item["seq"].to_bytes(16, "big")
                        data = _decrypt_aes_128(data, key, iv)

                    tmp_sfile = f"{sfile}.tmp.{os.getpid()}"
                    with open(tmp_sfile, "wb") as sf:
                        sf.write(data)
                    os.replace(tmp_sfile, sfile)

                    downloaded_bytes += len(data)
                    done_segments += 1
                    now = time.time()
                    if now - last_speed_time >= 1.0:
                        speed = int((downloaded_bytes - last_speed_bytes) / (now - last_speed_time) * 8)
                        task["speed_bps"] = max(0, speed)
                        last_speed_bytes = downloaded_bytes
                        last_speed_time = now

                    task["done_segments"] = done_segments
                    task["downloaded_bytes"] = downloaded_bytes
                    task["updated_at"] = now

            # 滚动窗口而不是 gather 全部：HLS 几千个分片时 gather 会一次性建几千个
            # Task（1974MB 的机器上是实打实的内存峰值），且「一个分片卡在 CDN、
            # 同批已经下完的几十个只能干等」。窗口法谁先完成谁补位，失败立刻停。
            from collections import deque as _deque
            from core.rolling import run_rolling_window
            _seg_queue = _deque(segment_items)

            async def _load_segments(_n: int):
                out = []
                while _seg_queue and len(out) < _n:
                    out.append(_seg_queue.popleft())
                return out

            await run_rolling_window(
                _M3U8_SEGMENT_CONCURRENCY,
                _load_segments,
                _fetch_segment,
                is_cancelled=lambda: (task_id in _M3U8_CANCELLED_SET
                                      or task.get("state") == "cancelled"),
            )

            # 6. 合并分片
            # 大文件 ffmpeg 拼接耗时明显（几十秒到数分钟），而此时分片计数已满、
            # 进度 100%，前端看起来像卡死。单列 phase=merging 让页面能显示「合并中」。
            out_filename = task.get("filename") or _clean_m3u8_filename(task.get("title", ""), url)
            final_out_path = _resolve_unique_filepath(_dl_dir(), out_filename)
            task["filename"] = os.path.basename(final_out_path)

            task["phase"] = "merging"
            task["speed_bps"] = 0
            task["updated_at"] = time.time()
            _m3u8_tasks_save()

            if task.get("init_segment"):
                # fMP4: 字节拼接 init + 分片得到碎片化 MP4（空 stbl、无 sidx），
                # ExoPlayer/nps 拿不到总时长与 seek 映射、进度条一顿一顿。
                # 拼接后必须流式转封装为普通 MP4（-c copy + faststart moov 前置）。
                frag_path = os.path.join(tmp_dir, "frag.mp4")
                with open(frag_path, "wb") as out_f:
                    if init_file and os.path.exists(init_file):
                        with open(init_file, "rb") as init_f:
                            shutil.copyfileobj(init_f, out_f)
                    for s in segment_items:
                        sfile = os.path.join(tmp_dir, f"seg_{s['idx']:06d}.ts")
                        with open(sfile, "rb") as sf:
                            shutil.copyfileobj(sf, out_f)
                # ffmpeg 统一走 thumb_common.ffmpeg_bin()：FFMPEG_BIN > 便携包 bin/ > 系统路径
                # （原来写死 /usr/bin/ffmpeg 或 PATH，Windows 便携包里找不到捆绑的 ffmpeg.exe）
                ffmpeg_bin = _ffmpeg_tool()
                if not ffmpeg_bin:
                    raise RuntimeError("未找到 ffmpeg：请确认便携包 bin/ 里有 ffmpeg.exe，"
                                       "或设置环境变量 FFMPEG_BIN")
                cmd = [
                    ffmpeg_bin, "-y",
                    "-i", frag_path,
                    "-c", "copy",
                    "-movflags", "+faststart",
                    final_out_path
                ]
                proc = await asyncio.create_subprocess_exec(
                    *cmd,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE,
                    cwd=tmp_dir
                )
                _M3U8_SUBPROCESSES[task_id] = proc
                stdout, stderr = await proc.communicate()
                _M3U8_SUBPROCESSES.pop(task_id, None)
                if proc.returncode != 0:
                    raise RuntimeError(
                        f"fMP4 转封装失败: {stderr.decode(errors='replace')[:200]}"
                    )
                task["remuxed_faststart"] = True
            else:
                # TS 分片：通过 ffmpeg 拼接
                concat_path = os.path.join(tmp_dir, "concat.txt")
                with open(concat_path, "w", encoding="utf-8") as cf:
                    for s in segment_items:
                        sname = f"seg_{s['idx']:06d}.ts"
                        cf.write(f"file '{sname}'\n")

                ffmpeg_bin = _ffmpeg_tool()
                if not ffmpeg_bin:
                    raise RuntimeError("未找到 ffmpeg：请确认便携包 bin/ 里有 ffmpeg.exe，"
                                       "或设置环境变量 FFMPEG_BIN")
                cmd = [
                    ffmpeg_bin, "-y",
                    "-f", "concat",
                    "-safe", "0",
                    "-i", concat_path,
                    "-c", "copy",
                    "-movflags", "+faststart",
                    final_out_path
                ]
                proc = await asyncio.create_subprocess_exec(
                    *cmd,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE,
                    cwd=tmp_dir
                )
                _M3U8_SUBPROCESSES[task_id] = proc
                stdout, stderr = await proc.communicate()
                _M3U8_SUBPROCESSES.pop(task_id, None)

                if proc.returncode != 0:
                    err_msg = stderr.decode(errors="replace")[:300]
                    log.warning(f"ffmpeg -c copy 退出码 {proc.returncode}，尝试重编码降级合并: {err_msg}")
                    cmd_fallback = [
                        ffmpeg_bin, "-y",
                        "-f", "concat",
                        "-safe", "0",
                        "-i", concat_path,
                        "-c:v", "libx264",
                        "-c:a", "aac",
                        "-movflags", "+faststart",
                        final_out_path
                    ]
                    proc_fb = await asyncio.create_subprocess_exec(
                        *cmd_fallback,
                        stdout=asyncio.subprocess.PIPE,
                        stderr=asyncio.subprocess.PIPE,
                        cwd=tmp_dir
                    )
                    _M3U8_SUBPROCESSES[task_id] = proc_fb
                    stdout_fb, stderr_fb = await proc_fb.communicate()
                    _M3U8_SUBPROCESSES.pop(task_id, None)
                    if proc_fb.returncode != 0:
                        raise RuntimeError(f"ffmpeg 合并失败: {stderr_fb.decode(errors='replace')[:200]}")

            if not os.path.exists(final_out_path) or os.path.getsize(final_out_path) == 0:
                raise RuntimeError("合并输出文件生成失败或为空")

            task["state"] = "done"
            task["phase"] = "done"
            task["output_size"] = os.path.getsize(final_out_path)
            task["speed_bps"] = 0
            task["error"] = ""
            task["updated_at"] = time.time()
            task["output_path"] = final_out_path
            shutil.rmtree(tmp_dir, ignore_errors=True)
            _archive_enqueue_task(task, final_out_path)
            _clean_old_m3u8_tasks()
            # 顺手兜底回收历史残留的 .m3u8_tmp_*（按小时节流，不会每次都扫）
            sweep_m3u8_tmp_dirs_maybe()
            _m3u8_tasks_save()

        except asyncio.CancelledError:
            task["state"] = "cancelled"
            task["phase"] = "cancelled"
            task["error"] = "用户取消"
            task["speed_bps"] = 0
            task["updated_at"] = time.time()
            _m3u8_tasks_save()
        except Exception as e:
            task["state"] = "failed"
            task["phase"] = "failed"
            task["error"] = str(e)
            task["speed_bps"] = 0
            task["updated_at"] = time.time()
            _m3u8_tasks_save()
        finally:
            # 成功时文件已在磁盘（exists 会继续挡住同名），失败/取消时释放名字给后来者。
            _release_output_path(final_out_path)
            _M3U8_ACTIVE_TASKS.pop(task_id, None)
            _M3U8_SUBPROCESSES.pop(task_id, None)
            _M3U8_CANCELLED_SET.discard(task_id)


# ---------------------------------------------------------------------
# 8. 对外业务接口封装
# ---------------------------------------------------------------------

# ---- 完成后自动归档（复用既有归档管线；受设置页「自动归档」总开关约束）----
def _archive_enqueue_task(task: Dict[str, Any], out_path: str) -> None:
    """成品落盘后登记一条归档任务。失败只记日志，不改任务结果。"""
    try:
        import hashlib
        from services.archive_service import _ARCHIVE_JOBS, _ARCHIVE_CONFIG, _archive_enqueue
        from core.config import _archive_norm_dir, _archive_join, _archive_unique_name, _keyword_dir_match
        from core.state import _archive_path_owners

        from core.state import upload_to_cloud_enabled
        if not upload_to_cloud_enabled():
            log.info("上传到网盘已关闭，跳过 m3u8 任务 %s", task.get("id"))
            return
        if not bool(_ARCHIVE_CONFIG.get("autoArchive", True)):
            log.info("自动归档开关已关闭，跳过 m3u8 任务 %s", task.get("id"))
            return
        raw_name = str(task.get("filename") or os.path.basename(out_path) or "m3u8.mp4")
        remote_dir = _archive_norm_dir(str(task.get("remote_dir") or ""))
        if not remote_dir:
            remote_dir = _archive_norm_dir(str(_ARCHIVE_CONFIG.get("defaultDir") or ""))
            # 关键词分流（用户 m06028）：插件推送通常不带 remote_dir，成品全砸在
            # 默认目录根，几十个文件混在一起。文件名命中设置页的关键词表就改投子目录。
            # 只在「没显式指定目录」时生效 —— 显式指定的目录是用户意图，不覆盖。
            if remote_dir and remote_dir != "/":
                kw_dir = _keyword_dir_match(raw_name, base_dir=remote_dir)
                if kw_dir:
                    log.info("m3u8 任务 %s 命中名称关键词，归档目录改投 %s", task.get("id"), kw_dir)
                    remote_dir = kw_dir
        if not remote_dir or remote_dir == "/":
            remote_dir = "/m3u8"
        digest = hashlib.sha1(str(task.get("url") or "").encode("utf-8")).hexdigest()[:16]
        uid = f"m3u8-{digest}"
        # 云端同名唯一化：本地唯一化只看 downloads/ 目录，管不到网盘上已有的同名
        # 文件；直接 PUT 到同一 remote_path 是覆盖语义（远端只剩后写的那个），
        # 而 deleteLocal 默认 True，本地副本也会被删 —— 两头落空。
        clean_name = _archive_unique_name(
            remote_dir, raw_name, owner_of=_archive_path_owners(), uid=uid)
        task["filename"] = clean_name
        job = {
            "id": secrets.token_hex(6),
            "unique_id": uid,
            "filename": clean_name,
            "raw_filename": raw_name,
            "size_bytes": os.path.getsize(out_path) if os.path.exists(out_path) else None,
            "local_path": out_path,
            "remote_dir": remote_dir,
            "remote_path": _archive_join(remote_dir, clean_name),
            "policy": "skip" if str(_ARCHIVE_CONFIG.get("policy") or "").lower() == "skip" else "overwrite",
            "delete_local": bool(_ARCHIVE_CONFIG.get("deleteLocal", True)),
            "state": "queued",
            "progress": 0,
            "error": "",
            "created_at": time.time(),
            "updated_at": time.time(),
            "archived_at": 0.0,
            "auto": True,
            "auto_attempts": 1,
            "rule_id": "m3u8",
        }
        _ARCHIVE_JOBS[job["id"]] = job
        _archive_enqueue(job)
        task["archived_job_id"] = job["id"]
        task["remote_dir"] = remote_dir
        log.info("m3u8 任务 %s 已入队归档 → %s", task.get("id"), job["remote_path"])
    except Exception as e:  # noqa: BLE001
        log.warning("m3u8 任务自动归档失败（%s）: %s", task.get("id"), e)

async def submit_m3u8_task(url: str, headers: Optional[Dict[str, Any]] = None, title: str = "", remote_dir: str = "") -> Tuple[Dict[str, Any], bool]:
    """提交下载任务，返回 (task, is_duplicate)。"""
    norm_url = url.strip()
    # 查重：同一 url 已有活跃或成功任务则复用
    for t in _M3U8_TASKS.values():
        if t.get("url") == norm_url and t.get("state") in ("queued", "running", "done"):
            return t, True

    task_id = secrets.token_hex(6)
    filename = _clean_m3u8_filename(title, norm_url)

    task = {
        "id": task_id,
        "url": norm_url,
        "title": title or "",
        "filename": filename,
        "state": "queued",
        "total_segments": 0,
        "done_segments": 0,
        "downloaded_bytes": 0,
        "speed_bps": 0,
        "duration_secs": 0.0,
        "encrypted": False,
        "init_segment": False,
        "output_size": 0,
        "error": "",
        "headers": headers or {},
        "remote_dir": str(remote_dir or ""),
        "archived_job_id": "",
        "phase": "queued",
        "created_at": time.time(),
        "updated_at": time.time(),
    }
    _M3U8_TASKS[task_id] = task
    _m3u8_tasks_save()

    t = asyncio.create_task(_download_worker(task_id))
    _M3U8_ACTIVE_TASKS[task_id] = t
    return task, False


def get_m3u8_tasks(limit: int = 50) -> Dict[str, Any]:
    """获取任务列表（进行中优先）。"""
    tasks = list(_M3U8_TASKS.values())
    active_count = sum(1 for t in tasks if t.get("state") in ("queued", "running"))

    def _sort_key(t):
        st = t.get("state", "")
        # running > queued > others
        prio = 0 if st == "running" else (1 if st == "queued" else 2)
        return (prio, -t.get("updated_at", 0))

    tasks.sort(key=_sort_key)
    paged = tasks[:limit]

    res_tasks = []
    for t in paged:
        res_tasks.append({
            "id": t.get("id"),
            "filename": t.get("filename") or "未命名任务",
            "state": t.get("state") or "queued",
            "total_segments": t.get("total_segments") or 0,
            "done_segments": t.get("done_segments") or 0,
            "downloaded_bytes": t.get("downloaded_bytes") or 0,
            "speed_bps": t.get("speed_bps") or 0,
            "duration_secs": t.get("duration_secs") or 0.0,
            "encrypted": bool(t.get("encrypted")),
            "output_size": t.get("output_size") or 0,
            "archived_job_id": t.get("archived_job_id") or "",
            "remote_dir": t.get("remote_dir") or "",
            # 旧任务没有 phase 字段，按 state 兜底，保证前端永远拿到值
            "phase": t.get("phase") or (t.get("state") or "queued"),
            "error": t.get("error") or ""
        })
    return {"ok": True, "active": active_count, "tasks": res_tasks}


async def cancel_m3u8_task(task_id: str) -> bool:
    """取消下载任务。"""
    task = _M3U8_TASKS.get(task_id)
    if not task:
        return False
    if task.get("state") not in ("queued", "running"):
        return False

    _M3U8_CANCELLED_SET.add(task_id)
    t = _M3U8_ACTIVE_TASKS.get(task_id)
    if t and not t.done():
        t.cancel()

    proc = _M3U8_SUBPROCESSES.get(task_id)
    if proc:
        try:
            proc.kill()
        except Exception:
            pass

    task["state"] = "cancelled"
    task["error"] = "用户取消"
    task["speed_bps"] = 0
    task["updated_at"] = time.time()
    _m3u8_tasks_save()
    return True


async def retry_m3u8_task(task_id: str) -> bool:
    """重试已失败或已取消的任务（支持断点续传）。"""
    task = _M3U8_TASKS.get(task_id)
    if not task:
        return False
    if task.get("state") not in ("failed", "cancelled"):
        return False

    _M3U8_CANCELLED_SET.discard(task_id)
    task["state"] = "queued"
    task["error"] = ""
    task["speed_bps"] = 0
    task["updated_at"] = time.time()
    _m3u8_tasks_save()

    t = asyncio.create_task(_download_worker(task_id))
    _M3U8_ACTIVE_TASKS[task_id] = t
    return True


# ---------------------------------------------------------------------
# 9. 插件 Token 管理（门户设置页用，需登录 + CSRF 保护）
# ---------------------------------------------------------------------
_EXT_TOKEN_MASK_HEAD = 4


def ext_token_info() -> Dict[str, Any]:
    """返回给设置页展示的 Token 摘要（明文 + 掩码 + 长度）。"""
    token = get_or_create_ext_token()
    masked = ""
    if token:
        head = token[:_EXT_TOKEN_MASK_HEAD]
        tail = token[-4:] if len(token) > _EXT_TOKEN_MASK_HEAD + 4 else ""
        masked = f"{head}****{tail}"
    return {"ok": True, "token": token, "masked": masked,
            "length": len(token or ""), "path": _ext_token_path()}


def reset_ext_token() -> Dict[str, Any]:
    """重置 Token：写入新值，旧值立即失效（校验时重新读文件）。"""
    new_token = secrets.token_hex(20)
    path = _ext_token_path()
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = f"{path}.tmp.{os.getpid()}"
        with open(tmp, "w", encoding="utf-8") as f:
            f.write(new_token + "\n")
        try:
            os.chmod(tmp, 0o600)
        except OSError:
            pass
        os.replace(tmp, path)
    except Exception as e:  # noqa: BLE001
        log.error("重置 .ext_token 失败: %s", e)
        return {"ok": False, "message": f"写入 Token 失败: {e}"}
    _RATE_LIMITS.clear()
    return {"ok": True, "token": new_token,
            "masked": f"{new_token[:_EXT_TOKEN_MASK_HEAD]}****{new_token[-4:]}",
            "length": len(new_token), "path": path,
            "message": "Token 已重置，插件的旧 Token 立即失效"}


# ---------------------------------------------------------------------
# 10. 归档目录（给插件选目标目录）
# ---------------------------------------------------------------------
async def ext_archive_dirs(path: str = "/") -> Dict[str, Any]:
    """插件端点版的归档目录浏览：与网页端 /openlist/dirs 同一实现。"""
    try:
        from services.openlist_service import openlist_dirs as _dirs
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "message": f"目录服务不可用: {e}"}
    return await _dirs(path)


# ---------------------------------------------------------------------
# 11. 删除任务（回收分片暂存目录与任务记录）
# ---------------------------------------------------------------------
def _task_dir_of(task: Dict[str, Any]) -> Optional[str]:
    """任务的分片暂存目录（下载期是 DOWNLOADS_DIR/.m3u8_tmp_<id>）。"""
    task_id = str(task.get("id") or "")
    if not task_id or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", task_id):
        return None
    return os.path.join(_dl_dir(), f".m3u8_tmp_{task_id}")


def _safe_remove_task_dir(task: Dict[str, Any]) -> int:
    """删除任务暂存目录，带目录红线：真实路径必须落在 DOWNLOADS_DIR 内。"""
    target = _task_dir_of(task)
    if not target:
        return 0
    try:
        real_base = os.path.realpath(_dl_dir())
        real_target = os.path.realpath(target)
    except OSError:
        return 0
    if not real_target.startswith(real_base + os.sep):
        log.warning("拒绝删除越界目录: %s", real_target)
        return 0
    if os.path.basename(real_target) != f".m3u8_tmp_{task.get('id')}":
        return 0
    if not os.path.isdir(real_target):
        return 0
    freed = 0
    for root, _dirs, files in os.walk(real_target):
        for fn in files:
            try:
                freed += os.path.getsize(os.path.join(root, fn))
            except OSError:
                pass
    shutil.rmtree(real_target, ignore_errors=True)
    return freed


# ---------------------------------------------------------------------
# 11.5 分片暂存目录清扫（合并完成后不留 .m3u8_tmp_*）
# ---------------------------------------------------------------------
# 成功合并的分片目录在 worker 里已经 rmtree；但下面三种情况会留下垃圾：
#   1. 进程被 kill / OOM，成功分支根本没跑到；
#   2. 失败或取消后任务记录被 _clean_old_m3u8_tasks 清掉，目录成了孤儿；
#   3. 历史版本留下的老目录（比如 .m3u8_tmp_ce938cb960fe 这类几十 MB 的分片）。
# 用户报障「ts 合并完成后不自动删除」看到的就是这些残留。
_M3U8_TMP_DIR_RE = re.compile(r"^\.m3u8_tmp_([A-Za-z0-9_-]{1,64})$")
# 失败/取消任务的目录保留一段时间，让「重试」还能从已下好的分片续传。
_M3U8_TMP_KEEP_SECS = 3 * 86400
# 没有任务记录的孤儿目录只留 1 天（刚被 GC 掉记录时别立刻丢分片）。
_M3U8_TMP_ORPHAN_KEEP_SECS = 86400
_M3U8_SWEEP_INTERVAL = 3600.0
_m3u8_sweep_last = 0.0


def sweep_m3u8_tmp_dirs(keep_secs: float = _M3U8_TMP_KEEP_SECS) -> Dict[str, Any]:
    """回收 downloads/ 下已无用的 .m3u8_tmp_* 分片目录。

    保留范围只有两种：正在下载/合并（queued/running 或协程还活着）的任务，
    以及保留期内 failed/cancelled 任务（重试可续传）。其余一律删掉——
    包括状态已是 done 但目录还在的（进程崩溃后重启的典型残留）。
    """
    dl_dir = _dl_dir()
    if not os.path.isdir(dl_dir):
        return {"ok": True, "removed": [], "freed": 0, "kept": 0}
    now = time.time()
    removed: List[str] = []
    freed = 0
    kept = 0
    try:
        entries = list(os.scandir(dl_dir))
    except OSError as e:  # noqa: BLE001
        return {"ok": False, "message": f"读取下载目录失败: {e}",
                "removed": [], "freed": 0, "kept": 0}

    for ent in entries:
        try:
            if not ent.is_dir(follow_symlinks=False):
                continue
        except OSError:
            continue
        m = _M3U8_TMP_DIR_RE.match(ent.name)
        if not m:
            continue
        tid = m.group(1)
        task = _M3U8_TASKS.get(tid)
        active = _M3U8_ACTIVE_TASKS.get(tid)
        if active is not None and not active.done():
            kept += 1
            continue
        if task is not None:
            state = str(task.get("state") or "")
            if state in ("queued", "running"):
                kept += 1
                continue
            try:
                age = now - float(task.get("updated_at") or 0)
            except (TypeError, ValueError):
                age = 0.0
            if state in ("failed", "cancelled") and age < keep_secs:
                kept += 1
                continue
        else:
            try:
                age = now - ent.stat().st_mtime
            except OSError:
                age = 0.0
            if age < _M3U8_TMP_ORPHAN_KEEP_SECS:
                kept += 1
                continue

        one = _safe_remove_task_dir({"id": tid})
        if one or not os.path.isdir(ent.path):
            removed.append(ent.name)
            freed += one
        else:
            # 撞到 _safe_remove_task_dir 的红线（越界/名字不符）就不动它
            kept += 1

    if removed:
        log.info("回收 m3u8 分片目录 %d 个，释放 %.1f MB：%s",
                 len(removed), freed / 1024.0 / 1024.0, ", ".join(removed))
    return {"ok": True, "removed": removed, "freed": freed, "kept": kept}


def sweep_m3u8_tmp_dirs_maybe() -> None:
    """按小时节流的自动清扫：合并成功后顺手跑一次，不额外起后台循环。"""
    global _m3u8_sweep_last
    now = time.time()
    if now - _m3u8_sweep_last < _M3U8_SWEEP_INTERVAL:
        return
    _m3u8_sweep_last = now
    try:
        sweep_m3u8_tmp_dirs()
    except Exception as e:  # noqa: BLE001
        log.warning("m3u8 分片目录清扫失败: %s", e)


async def delete_m3u8_task(task_id: str) -> Tuple[bool, str, int]:
    """删除一个终态任务：回收分片目录、移除任务记录。返回 (ok, message, freed)。"""
    task = _M3U8_TASKS.get(str(task_id or ""))
    if not task:
        return False, "任务不存在", 0
    state = str(task.get("state") or "")
    if state in ("queued", "running"):
        return False, "任务仍在进行中，请先取消再删除", 0
    active = _M3U8_ACTIVE_TASKS.get(task_id)
    if active is not None and not active.done():
        return False, "任务协程仍在收尾，请稍后再试", 0
    freed = _safe_remove_task_dir(task)
    _M3U8_TASKS.pop(task_id, None)
    _M3U8_ACTIVE_TASKS.pop(task_id, None)
    _m3u8_tasks_save()
    return True, "已删除", freed


def normalize_m3u8_inputs(raw_urls, raw_names=None):
    """把提交页粘进来的 m3u8 链接规整成 [{"url":..,"title":..}, ...]。

    支持：逗号/中文逗号/顿号/分号/换行/空格混合分隔；每行「链接 + 自定义名称」
    （空格或 ｜ 分隔，前后都认）；也可在单独的「名称」输入框里按行对应填写。
    非法行不静默丢弃，收进 rejects 交前端提示。
    """
    items, rejects = [], []
    if isinstance(raw_urls, (list, tuple)):
        text = "\n".join(str(x or "") for x in raw_urls)
    else:
        text = str(raw_urls or "")

    if isinstance(raw_names, (list, tuple)):
        names = [str(x or "").strip() for x in raw_names]
    else:
        names = [s.strip() for s in str(raw_names or "").splitlines()]
    names = [n for n in names if n]

    for line in re.split(r"[\r\n]+", text):
        line = line.strip()
        if not line:
            continue
        # 一行里可能塞了多条：按分隔符切，或在下一个 http 前断开
        parts = re.split(r"\s*(?:,|，|、|;|；|\|)\s*|\s+(?=https?://)", line)
        for part in parts:
            part = part.strip()
            if not part:
                continue
            m = re.search(r"https?://[^\s,，、;；|｜]+", part, re.I)
            if not m:
                rejects.append({"raw": part[:120], "reason": "不是 http/https 链接"})
                continue
            url = m.group(0).rstrip(".,;")
            note = (part[m.end():] or "").strip()
            if not note:
                note = part[:m.start()].strip()
            note = note.strip(" \t|｜,，、;；")
            items.append({"url": url, "title": note})

    # 名称输入框补位：只补行内没写名称的条目，按出现顺序对齐
    if names:
        idx = 0
        for it in items:
            if not it["title"]:
                if idx < len(names):
                    it["title"] = names[idx]
            idx += 1

    return items, rejects


# 模块导入时初始化
_m3u8_tasks_load()
get_or_create_ext_token()
