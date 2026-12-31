# -*- coding: utf-8 -*-
"""core/signed_url.py — 自带授权的媒体 URL（HMAC 签名 + 过期时间）

现状的问题：缩略图是 <img src="/preview/{tg}/{uid}">，靠浏览器的登录 cookie
才显示。这意味着这张图：
  · 没法发给别人看（对方没有你的 cookie）；
  · 没法挂 CDN / 图片代理（它们不会带 cookie）；
  · 没法给机器人/AI 返回一个可点的图片链接。

签名 URL 让 URL 自身携带授权：/m/<kind>/<key>?e=<过期秒>&s=<签名>。
签名用会话密钥做 HMAC-SHA256，内容绑定 kind + key + 过期时刻 —— 改任何一个
字节都验不过，过期即失效。密钥来自 .bridge_secret（与登录 cookie 同一把），
所以重启不失效、多实例共享。
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import time
from typing import Any, Dict, Optional, Tuple

__all__ = ["sign_media_url", "verify_media_url", "canonical", "SECRET_OK"]


def _load_secret() -> Tuple[bytes, bool]:
    """优先复用登录会话密钥；拿不到就退化为进程内随机（仅本进程有效）。"""
    try:
        from core.auth import _portal_secret  # 与 cookie 同源，重启后仍可验签
        return _portal_secret(), True
    except Exception:  # noqa: BLE001 - 循环导入/初始化早期
        try:
            from core.config import _SECRET_FILE
            with open(_SECRET_FILE, "rb") as fh:
                data = fh.read()
            if data:
                return data, True
        except Exception:  # noqa: BLE001
            pass
    import secrets as _secrets
    return _secrets.token_bytes(32), False


_SECRET, SECRET_OK = _load_secret()

# 签名 URL 的默认有效期。缩略图给一天（浏览器私有缓存也是一天），
# 下载链接给一小时（大文件要能点完），分享链接给七天。
DEFAULT_TTL = {"thumb": 86400, "preview": 86400, "download": 3600, "share": 604800}


def canonical(kind: str, key: str, expires: int) -> str:
    return "%s:%s:%d" % (kind, key, int(expires))


def _active_secret() -> bytes:
    """当前会话密钥（每次都取实时值，不用导入期快照）。

    改密后 core.auth.rotate_portal_secret() 会换掉那把密钥；这里若继续用
    `_SECRET` 快照，已签发的 /m/ 链接在进程重启前仍然有效（与「改密即吊销」矛盾）。
    """
    try:
        from core import auth as _auth
        cur = getattr(_auth, "_PORTAL_SECRET", None)
        if cur:
            return cur
    except Exception:  # noqa: BLE001 - 初始化早期/循环导入
        pass
    return _SECRET


def _digest(msg: str) -> str:
    raw = hmac.new(_active_secret(), msg.encode("utf-8"), hashlib.sha256).digest()
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def sign_media_url(kind: str, key: str, ttl: Optional[int] = None,
                   base: str = "/m") -> Dict[str, Any]:
    """生成签名 URL 及其元信息。"""
    k = str(kind or "thumb").strip() or "thumb"
    ident = str(key or "").strip()
    if not ident:
        return {"url": "", "expires": 0, "expiresIn": 0, "kind": k}
    seconds = int(ttl if ttl is not None else DEFAULT_TTL.get(k, 3600))
    seconds = max(30, min(seconds, 30 * 24 * 3600))
    expires = int(time.time()) + seconds
    sig = _digest(canonical(k, ident, expires))
    return {
        "url": "%s/%s/%s?e=%d&s=%s" % (base.rstrip("/"), k, ident, expires, sig),
        "kind": k,
        "key": ident,
        "expires": expires,
        "expiresIn": seconds,
    }


def verify_media_url(kind: str, key: str, expires: Any, sig: str,
                     grace: int = 0) -> Tuple[bool, str]:
    """验签。返回 (是否通过, 失败原因)。grace 允许少量时钟偏差。"""
    try:
        exp = int(expires)
    except (TypeError, ValueError):
        return False, "expires 无效"
    if not sig or not isinstance(sig, str):
        return False, "缺少签名"
    now = int(time.time())
    if exp + int(grace) < now:
        return False, "链接已过期"
    expect = _digest(canonical(str(kind or ""), str(key or ""), exp))
    if not hmac.compare_digest(expect, sig):
        return False, "签名不匹配"
    return True, ""
