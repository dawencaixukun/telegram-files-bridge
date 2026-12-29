# -*- coding: utf-8 -*-
"""services/proxy_service.py — 网络代理：统一配置、自动嗅探、生效注入。

方案见 docs/spec-proxy-autodetect.md（owner 2026-12-29 批准）：
- 一份配置管全部外联：界面保存 > TG_PROXY 环境变量 > ALL_PROXY > 直连；
- 嗅探只给候选，用户点选确认后才保存生效（不自动偷切）；
- 本机回环 / 内网地址不走代理（httpx_kwargs_for_url 按目标主机判定）；
- 带账号密码只存 secrets/（600），界面永不回显；
- 磁力：rqbit 支持 --socks-url / RQBIT_SOCKS_PROXY_URL（v9.1.0 实测 --help 有此项，
  对全部出站连接生效），socks5 代理保存/清除时同步写 rqbit.env，重启 rqbit 后生效。
"""
import asyncio
import ipaddress
import json
import logging
import os
import re
import subprocess
import sys
import time
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import quote, urlsplit, unquote

from core import paths
from core.state_io import load_json_or, save_json

log = logging.getLogger("bridge.proxy")

SCHEMES = ("socks5", "http")
_CANDIDATE_PORTS = (7897, 7890, 7891, 7892, 2080, 1080, 10809)
_PORT_LABELS = {
    7897: "Clash Verge",
    7890: "Clash / mihomo",
    7891: "Clash / mihomo",
    7892: "Clash / mihomo",
    2080: "sing-box",
    10809: "v2rayN",
    1080: "v2rayN / SOCKS5",
}
_PROC_HINTS = (
    ("clash", "Clash"), ("mihomo", "Clash / mihomo"),
    ("sing-box", "sing-box"), ("sing_box", "sing-box"),
    ("v2ray", "v2rayN"),
)
_TG_TEST_HOST = "149.154.167.50"
_TG_TEST_PORT = 443
_PROBE_HOST = "telegram.org"
_PROBE_PORT = 443
_PROBE_TIMEOUT = 1.8


def _config_file() -> str:
    return paths.state(".proxy_config.json")


def _auth_file() -> str:
    return paths.secrets(".proxy_auth.json")


def _load_ui() -> Dict[str, Any]:
    cfg = load_json_or(_config_file(), {}) or {}
    if not isinstance(cfg, dict):
        cfg = {}
    return {"saved": bool(cfg.get("saved")),
            "enabled": bool(cfg.get("enabled")),
            "scheme": str(cfg.get("scheme") or ""),
            "host": str(cfg.get("host") or ""),
            "port": int(cfg.get("port") or 0)}


def _load_auth() -> Dict[str, str]:
    d = load_json_or(_auth_file(), {}) or {}
    if not isinstance(d, dict):
        return {"username": "", "password": ""}
    return {"username": str(d.get("username") or ""),
            "password": str(d.get("password") or "")}


def _save_auth(username: str, password: str) -> None:
    if not username and not password:
        try:
            os.remove(_auth_file())
        except OSError:
            pass
        return
    os.makedirs(os.path.dirname(_auth_file()), exist_ok=True)
    fd = os.open(_auth_file(), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        os.write(fd, json.dumps({"username": username, "password": password},
                                ensure_ascii=False).encode())
    finally:
        os.close(fd)
    try:
        os.chmod(_auth_file(), 0o600)
    except OSError:
        pass


def parse_proxy_url(raw: str) -> Optional[Dict[str, Any]]:
    m = re.match(r"(socks5h?|socks|https?)://(?:([^:@/]+)(?::([^@/]*))?@)?([^:/\s]+):(\d+)\s*$",
                 str(raw or "").strip(), re.I)
    if not m:
        return None
    scheme, user, pwd, host, port = m.groups()
    scheme = "socks5" if scheme.lower().startswith("socks") else "http"
    return {"scheme": scheme, "host": host.strip(), "port": int(port),
            "username": unquote(user or ""), "password": unquote(pwd or "")}


def env_proxy() -> Optional[Dict[str, Any]]:
    raw = (os.environ.get("TG_PROXY") or os.environ.get("ALL_PROXY")
           or os.environ.get("all_proxy") or "").strip()
    return parse_proxy_url(raw) if raw else None


def effective_proxy() -> Optional[Dict[str, Any]]:
    ui = _load_ui()
    if ui["saved"]:
        if not ui["enabled"]:
            return None
        auth = _load_auth()
        return {"scheme": ui["scheme"], "host": ui["host"], "port": ui["port"],
                "username": auth["username"], "password": auth["password"]}
    return env_proxy()


def proxy_url(proxy: Optional[Dict[str, Any]] = None) -> str:
    p = proxy if proxy is not None else effective_proxy()
    if not p:
        return ""
    auth = ""
    if p.get("username"):
        auth = quote(str(p["username"]), safe="")
        if p.get("password"):
            auth += ":" + quote(str(p["password"]), safe="")
        auth += "@"
    return f"{p['scheme']}://{auth}{p['host']}:{int(p['port'])}"


def kurigram_proxy_dict(proxy: Optional[Dict[str, Any]] = None) -> Optional[Dict[str, Any]]:
    p = proxy if proxy is not None else effective_proxy()
    if not p:
        return None
    out: Dict[str, Any] = {"scheme": p["scheme"], "hostname": p["host"],
                           "port": int(p["port"])}
    if p.get("username"):
        out["username"] = p["username"]
    if p.get("password"):
        out["password"] = p["password"]
    return out


def is_private_host(host: str) -> bool:
    h = str(host or "").strip().lower().rstrip(".")
    if not h or h == "localhost" or h.endswith((".local", ".lan", ".home", ".internal")):
        return True
    if "." not in h and ":" not in h:
        return True
    try:
        ip = ipaddress.ip_address(h)
    except ValueError:
        return False
    return bool(ip.is_loopback or ip.is_private or ip.is_link_local
                or ip.is_reserved or ip.is_unspecified or ip.is_multicast)


def httpx_kwargs_for_url(url: str = "") -> Dict[str, Any]:
    kw: Dict[str, Any] = {"trust_env": False}
    p = effective_proxy()
    if not p:
        return kw
    if url:
        try:
            host = urlsplit(str(url)).hostname or ""
        except ValueError:
            host = ""
        if host and is_private_host(host):
            return kw
    kw["proxy"] = proxy_url(p)
    return kw


def public_config() -> Dict[str, Any]:
    ui = _load_ui()
    env = env_proxy()
    eff = effective_proxy()
    if ui["saved"]:
        source = "ui"
        mode = "proxy" if (ui["enabled"] and eff) else "direct"
        cur: Dict[str, Any] = {"scheme": ui["scheme"] if ui["enabled"] else "",
                              "host": ui["host"] if ui["enabled"] else "",
                              "port": ui["port"] if ui["enabled"] else 0}
    elif env:
        source, mode, cur = "env", "proxy", env
    else:
        source, mode, cur = "", "direct", {"scheme": "", "host": "", "port": 0}
    auth = _load_auth()
    return {"ok": True, "mode": mode, "source": source,
            "scheme": cur.get("scheme") or "", "host": cur.get("host") or "",
            "port": int(cur.get("port") or 0),
            "has_auth": bool(auth["username"] or auth["password"]) if source == "ui"
                        else bool((env or {}).get("username") or (env or {}).get("password")),
            "rqbit": rqbit_status(eff),
            "platform": sys.platform}


def validate_manual(scheme: str, host: str, port: Any) -> str:
    if str(scheme or "").strip().lower() not in SCHEMES:
        return "代理类型请选择 SOCKS5 或 HTTP"
    h = str(host or "").strip()
    if not h or "://" in h or "/" in h or any(c.isspace() for c in h):
        return "代理地址填写不正确（只填主机，如 127.0.0.1，不要带 http://）"
    try:
        p = int(port)
    except (TypeError, ValueError):
        return "代理端口填写不正确（应为 1-65535 的数字）"
    if not (1 <= p <= 65535):
        return "代理端口应在 1-65535 之间"
    return ""


def save_proxy(scheme: str, host: str, port: Any,
               username: str = "", password: str = "") -> Dict[str, Any]:
    err = validate_manual(scheme, host, port)
    if err:
        return {"ok": False, "message": err}
    save_json(_config_file(), {"saved": True, "enabled": True,
                               "scheme": str(scheme).strip().lower(),
                               "host": str(host).strip(), "port": int(port)})
    _save_auth(str(username or ""), str(password or ""))
    rq = sync_rqbit_env()
    return {"ok": True, "message": "代理已保存，TG 连接将重建；外联请求立即生效"
            + ("。磁力：" + rq["message"] if rq.get("message") else ""),
            "config": public_config()}


def disable_proxy() -> Dict[str, Any]:
    save_json(_config_file(), {"saved": True, "enabled": False,
                               "scheme": "", "host": "", "port": 0})
    _save_auth("", "")
    rq = sync_rqbit_env()
    return {"ok": True, "message": "代理已关闭，全部外联走直连"
            + ("。磁力：" + rq["message"] if rq.get("message") else ""),
            "config": public_config()}


def _rqbit_env_file() -> str:
    return paths.secrets("rqbit.env")


def sync_rqbit_env() -> Dict[str, Any]:
    p = effective_proxy()
    path = _rqbit_env_file()
    if not os.path.exists(path):
        return {"synced": False, "supported": bool(p and p["scheme"] == "socks5"),
                "message": "未找到 rqbit.env，磁力代理需在 rqbit 启动环境设 "
                           "RQBIT_SOCKS_PROXY_URL=socks5://主机:端口 并重启 rqbit"}
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            lines = f.read().splitlines()
    except OSError:
        return {"synced": False, "supported": False,
                "message": "rqbit.env 不可读，磁力代理未同步"}
    keep = [ln for ln in lines if not ln.startswith("RQBIT_SOCKS_PROXY_URL=")]
    supported = bool(p and p["scheme"] == "socks5")
    if supported:
        keep.append("RQBIT_SOCKS_PROXY_URL=" + proxy_url(p))
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        try:
            os.write(fd, ("\n".join(keep) + "\n").encode())
        finally:
            os.close(fd)
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass
    except OSError as e:
        return {"synced": False, "supported": supported,
                "message": f"写入 rqbit.env 失败（{e}），磁力代理未同步"}
    if supported:
        return {"synced": True, "supported": True,
                "message": "已写入 rqbit.env，重启 rqbit 服务后磁力/tracker 走该 SOCKS5 代理"}
    if p:
        return {"synced": True, "supported": False,
                "message": "当前是 HTTP 代理，rqbit 只认 SOCKS5，磁力未走代理"}
    return {"synced": True, "supported": False,
            "message": "已从 rqbit.env 清除代理，重启 rqbit 后磁力恢复直连"}


def rqbit_status(proxy: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    p = proxy if proxy is not None else effective_proxy()
    if not p:
        return {"covered": False, "text": "未配置代理，磁力直连"}
    if p["scheme"] != "socks5":
        return {"covered": False,
                "text": "当前 HTTP 代理 rqbit 不支持，磁力/tracker 未走代理"}
    synced = False
    try:
        with open(_rqbit_env_file(), encoding="utf-8", errors="replace") as f:
            synced = "RQBIT_SOCKS_PROXY_URL=socks5://" in f.read()
    except OSError:
        pass
    if synced:
        return {"covered": True,
                "text": "磁力代理已写入 rqbit.env（RQBIT_SOCKS_PROXY_URL），重启 rqbit 后生效"}
    return {"covered": False,
            "text": "磁力代理未同步到 rqbit（需在 rqbit 启动环境设 RQBIT_SOCKS_PROXY_URL 并重启）"}


async def _probe_socks5(host: str, port: int, timeout: float = _PROBE_TIMEOUT) -> bool:
    try:
        r, w = await asyncio.wait_for(asyncio.open_connection(host, port), timeout=timeout)
    except (OSError, asyncio.TimeoutError):
        return False
    try:
        w.write(b"\x05\x01\x00")
        await asyncio.wait_for(w.drain(), timeout=timeout)
        resp = await asyncio.wait_for(r.readexactly(2), timeout=timeout)
        if resp[:2] != b"\x05\x00":
            return False
        name = _PROBE_HOST.encode()
        req = b"\x05\x01\x00\x03" + bytes([len(name)]) + name + _PROBE_PORT.to_bytes(2, "big")
        w.write(req)
        await asyncio.wait_for(w.drain(), timeout=timeout)
        head = await asyncio.wait_for(r.readexactly(4), timeout=timeout)
        return head[1] == 0x00
    except (OSError, asyncio.TimeoutError, asyncio.IncompleteReadError):
        return False
    finally:
        try:
            w.close()
        except Exception:
            pass


async def _probe_http(host: str, port: int, timeout: float = _PROBE_TIMEOUT) -> bool:
    try:
        r, w = await asyncio.wait_for(asyncio.open_connection(host, port), timeout=timeout)
    except (OSError, asyncio.TimeoutError):
        return False
    try:
        req = (f"CONNECT {_PROBE_HOST}:{_PROBE_PORT} HTTP/1.1\r\n"
               f"Host: {_PROBE_HOST}:{_PROBE_PORT}\r\n\r\n").encode()
        w.write(req)
        await asyncio.wait_for(w.drain(), timeout=timeout)
        line = await asyncio.wait_for(r.readline(), timeout=timeout)
        return b"200" in line
    except (OSError, asyncio.TimeoutError):
        return False
    finally:
        try:
            w.close()
        except Exception:
            pass


async def probe_proxy(host: str, port: int, scheme: str) -> Tuple[bool, int]:
    t0 = time.monotonic()
    ok = await (_probe_socks5(host, port) if scheme == "socks5" else _probe_http(host, port))
    return ok, int((time.monotonic() - t0) * 1000)


async def direct_tg_ok(timeout: float = _PROBE_TIMEOUT) -> bool:
    try:
        r, w = await asyncio.wait_for(
            asyncio.open_connection(_TG_TEST_HOST, _TG_TEST_PORT), timeout=timeout)
        w.close()
        return True
    except (OSError, asyncio.TimeoutError):
        return False


def _system_proxy_windows() -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    try:
        import winreg
        key = winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                             r"Software\Microsoft\Windows\CurrentVersion\Internet Settings")
        try:
            enabled = int(winreg.QueryValueEx(key, "ProxyEnable")[0] or 0)
            server = str(winreg.QueryValueEx(key, "ProxyServer")[0] or "")
        except OSError:
            return out
        finally:
            winreg.CloseKey(key)
        if not enabled or not server:
            return out
        entries: Dict[str, str] = {}
        for part in server.split(";"):
            part = part.strip()
            if "=" in part:
                k, v = part.split("=", 1)
                entries[k.strip().lower()] = v.strip()
            elif part:
                entries["http"] = part
        for scheme_key, scheme in (("socks", "socks5"), ("https", "http"), ("http", "http")):
            raw = entries.get(scheme_key)
            if not raw:
                continue
            if ":" in raw:
                host, port = raw.rsplit(":", 1)
                try:
                    out.append({"host": host, "port": int(port), "scheme": scheme,
                                "source": "系统代理"})
                except ValueError:
                    pass
            if scheme_key == "socks":
                break
    except Exception:
        pass
    return out


def _system_proxy_macos() -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    try:
        r = subprocess.run(["scutil", "--proxy"], capture_output=True, text=True, timeout=5)
        txt = r.stdout or ""
    except Exception:
        return out

    def _get(k: str) -> str:
        m = re.search(rf"{re.escape(k)}\s*:\s*(\S+)", txt)
        return m.group(1) if m else ""

    for enable_k, host_k, port_k, scheme in (
            ("SOCKSEnable", "SOCKSProxy", "SOCKSPort", "socks5"),
            ("HTTPSEnable", "HTTPSProxy", "HTTPSPort", "http"),
            ("HTTPEnable", "HTTPProxy", "HTTPPort", "http")):
        if _get(enable_k) == "1" and _get(host_k) and _get(port_k):
            try:
                out.append({"host": _get(host_k), "port": int(_get(port_k)),
                            "scheme": scheme, "source": "系统代理"})
            except ValueError:
                pass
    return out


def _system_proxy() -> List[Dict[str, Any]]:
    if sys.platform.startswith("win"):
        return _system_proxy_windows()
    if sys.platform == "darwin":
        return _system_proxy_macos()
    out: List[Dict[str, Any]] = []
    env = env_proxy()
    if env:
        out.append({k: env[k] for k in ("host", "port", "scheme")})
        out[-1]["source"] = "环境变量"
    for k in ("http_proxy", "https_proxy", "HTTP_PROXY", "HTTPS_PROXY"):
        p = parse_proxy_url(os.environ.get(k) or "")
        if p and all(not (c["host"] == p["host"] and c["port"] == p["port"]
                          and c["scheme"] == p["scheme"]) for c in out):
            out.append({"host": p["host"], "port": p["port"], "scheme": p["scheme"],
                        "source": "环境变量"})
            break
    return out


def _detect_proxy_processes() -> List[str]:
    found: List[str] = []
    try:
        if sys.platform.startswith("win"):
            r = subprocess.run(["tasklist", "/FO", "CSV", "/NH"],
                               capture_output=True, text=True, timeout=8)
            names = re.findall(r'"([^"]+)"', r.stdout or "")
        elif sys.platform == "darwin":
            r = subprocess.run(["ps", "-axo", "comm"], capture_output=True, text=True, timeout=8)
            names = (r.stdout or "").splitlines()
        else:
            names = []
            for pid in os.listdir("/proc"):
                if not pid.isdigit():
                    continue
                try:
                    with open(f"/proc/{pid}/comm", encoding="utf-8", errors="replace") as f:
                        names.append(f.read().strip())
                except OSError:
                    continue
    except Exception:
        return found
    low = [str(n).lower() for n in names]
    for key, label in _PROC_HINTS:
        if any(key in n for n in low) and label not in found:
            found.append(label)
    return found


def _label_for(port: int, processes: List[str]) -> str:
    if port in _PORT_LABELS:
        return _PORT_LABELS[port]
    return processes[0] if processes else "本机代理"


async def sniff() -> Dict[str, Any]:
    t0 = time.monotonic()
    direct = await direct_tg_ok()
    processes = await asyncio.to_thread(_detect_proxy_processes)
    raw_candidates: List[Dict[str, Any]] = []
    seen = set()

    def _add(host, port, scheme, source):
        key = (host, int(port), scheme)
        if key in seen:
            return
        seen.add(key)
        raw_candidates.append({"host": host, "port": int(port),
                               "scheme": scheme, "source": source})

    for c in _system_proxy():
        _add(c["host"], c["port"], c["scheme"], c.get("source") or "系统代理")
    env = env_proxy()
    if env:
        _add(env["host"], env["port"], env["scheme"], "环境变量")
    for port in _CANDIDATE_PORTS:
        _add("127.0.0.1", port, "socks5", "端口探测")
        _add("127.0.0.1", port, "http", "端口探测")

    async def _check(c):
        ok, ms = await probe_proxy(c["host"], c["port"], c["scheme"])
        return ok, ms, c

    results = await asyncio.gather(*[_check(c) for c in raw_candidates])
    candidates = []
    for ok, ms, c in results:
        if not ok:
            continue
        cand = dict(c)
        cand["label"] = _label_for(c["port"], processes)
        cand["latency_ms"] = ms
        candidates.append(cand)
    candidates.sort(key=lambda c: (0 if c["source"] in ("系统代理", "环境变量") else 1,
                                   c["port"]))
    hints: List[str] = []
    if direct:
        hints.append("当前网络可直连 TG，无需代理")
    if processes and not candidates:
        hints.append("检测到 " + "、".join(processes)
                     + " 正在运行，但没找到能连通的混合端口，请手动填写端口")
    elif processes and not any(c["label"] in processes for c in candidates):
        hints.append("检测到 " + "、".join(processes) + " 正在运行，"
                     "但命中的端口与进程名对不上，以验证通过的为准")
    return {"ok": True, "direct_ok": direct, "candidates": candidates,
            "processes": processes, "hints": hints,
            "took_ms": int((time.monotonic() - t0) * 1000),
            "config": public_config()}


async def test_candidate(scheme: str, host: str, port: Any) -> Dict[str, Any]:
    err = validate_manual(scheme, host, port)
    if err:
        return {"ok": False, "message": err}
    ok, ms = await probe_proxy(str(host).strip(), int(port),
                               str(scheme).strip().lower())
    return {"ok": ok, "latency_ms": ms,
            "message": "能连通 Telegram，保存后即可使用" if ok
                       else "连不通 Telegram（代理没开或端口/类型不对）"}
