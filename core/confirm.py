# -*- coding: utf-8 -*-
"""core/confirm.py — 破坏性操作的一次性确认令牌

批量删除、清空本地缓存这类操作现在是「点一下就执行」。网页上还算可控，
但 Telegram 机器人侧风险很大：消息可能被转发、按钮可能被误点、回调可能被重放。

令牌的设计要点：
  · 18 字节随机（base64url），不可猜、不可枚举；
  · 绑定 (actor, action, scope, targets)，targets 是「要删的文件 ID 列表」的
    SHA256 —— 用户确认的是「这 12 个文件」，实际执行时列表变了就不能过；
  · 一次性：consume 成功即删除；
  · 5 分钟过期，过期后必须重新发一次确认；
  · 返回四态 ok / missing / expired / mismatch，前端能精确提示。
"""

from __future__ import annotations

import hashlib
import secrets
import time

from typing import Any, Dict, Iterable, List, Optional, Tuple

__all__ = ["ConfirmationStore", "confirmations", "fingerprint", "gate"]

DEFAULT_TTL = 300.0


def fingerprint(targets: Optional[Iterable[Any]]) -> str:
    """把待操作对象列表折叠成一个稳定指纹（顺序无关）。"""
    if not targets:
        return ""
    items = sorted({str(t).strip() for t in targets if str(t or "").strip()})
    if not items:
        return ""
    raw = "\n".join(items).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()[:32]


class ConfirmationStore:
    """内存态令牌表。进程重启即清空 —— 这正是期望行为（确认只管 5 分钟）。"""

    def __init__(self, ttl: float = DEFAULT_TTL, capacity: int = 512) -> None:
        self._ttl = float(ttl)
        self._cap = int(capacity)
        self._rows: Dict[str, Dict[str, Any]] = {}

    # ---------- 内部 ----------

    def _prune(self) -> None:
        now = time.time()
        dead = [k for k, v in self._rows.items() if float(v.get("expiresAt") or 0) < now]
        for k in dead:
            self._rows.pop(k, None)
        if len(self._rows) > self._cap:
            # 超容量按过期时间淘汰最旧的，避免被刷爆内存
            ordered = sorted(self._rows.items(), key=lambda kv: float(kv[1].get("expiresAt") or 0))
            for k, _v in ordered[: max(0, len(self._rows) - self._cap)]:
                self._rows.pop(k, None)

    def _match(self, row: Dict[str, Any], actor: str, action: str,
               scope: str, target_fp: str) -> Tuple[bool, str]:
        if str(row.get("action") or "") != str(action or ""):
            return False, "操作类型不一致"
        if str(row.get("actor") or "") != str(actor or ""):
            return False, "确认人与执行人不一致"
        if str(row.get("scope") or "") != str(scope or ""):
            return False, "操作范围不一致"
        if str(row.get("targets") or "") != str(target_fp or ""):
            return False, "待操作对象已变化，请重新确认"
        return True, ""

    # ---------- 对外 ----------

    def issue(
        self,
        action: str,
        actor: str = "",
        scope: str = "",
        targets: Optional[Iterable[Any]] = None,
        ttl: Optional[float] = None,
        meta: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """签发一枚确认令牌。targets 参与指纹，执行时列表必须完全一致。"""
        self._prune()
        seconds = float(ttl if ttl is not None else self._ttl)
        now = time.time()
        token = secrets.token_urlsafe(18)
        tfp = fingerprint(targets)
        row = {
            "token": token,
            "action": str(action or ""),
            "actor": str(actor or ""),
            "scope": str(scope or ""),
            "targets": tfp,
            "count": len([t for t in (targets or []) if str(t or "").strip()]),
            "issuedAt": now,
            "expiresAt": now + seconds,
            "meta": dict(meta or {}),
        }
        self._rows[token] = row
        return {
            "token": token,
            "action": row["action"],
            "expiresAt": row["expiresAt"],
            "expiresIn": int(seconds),
            "count": row["count"],
            "targets": tfp,
        }

    def consume(
        self,
        token: str,
        action: str,
        actor: str = "",
        scope: str = "",
        targets: Optional[Iterable[Any]] = None,
    ) -> Tuple[str, str, Optional[Dict[str, Any]]]:
        """核销令牌。返回 (status, message, row)。status 取 ok/missing/expired/mismatch。"""
        self._prune()
        tok = str(token or "")
        row = self._rows.get(tok)
        if row is None:
            return "missing", "确认令牌不存在或已被使用", None
        if float(row.get("expiresAt") or 0) < time.time():
            self._rows.pop(tok, None)
            return "expired", "确认已过期，请重新发起操作", None
        ok, why = self._match(row, actor, action, scope, fingerprint(targets))
        if not ok:
            return "mismatch", why, None
        self._rows.pop(tok, None)
        return "ok", "", dict(row)

    def cancel(self, token: str, actor: str = "") -> bool:
        row = self._rows.get(str(token or ""))
        if row is None:
            return False
        if actor and str(row.get("actor") or "") != str(actor):
            return False
        self._rows.pop(str(token), None)
        return True

    def stats(self) -> Dict[str, Any]:
        self._prune()
        return {"pending": len(self._rows), "ttl": self._ttl}

    def snapshot(self) -> List[Dict[str, Any]]:
        self._prune()
        return [dict(v) for v in self._rows.values()]


confirmations = ConfirmationStore()


DEFAULT_THRESHOLD = 10


def gate(body: Optional[Dict[str, Any]], action: str, actor: str = "web",
         scope: str = "", targets: Optional[Iterable[Any]] = None,
         threshold: int = DEFAULT_THRESHOLD) -> Tuple[str, Dict[str, Any], int]:
    """破坏性操作门禁。返回 (verdict, payload, http_status)。

    verdict 三种：
      pass         —— 放行，调用方照常执行
      need_confirm —— 未带令牌且目标数超过阈值（或显式 dryRun），返回 428 + 令牌
      reject       —— 令牌无效/过期/目标已变，返回 428

    为什么默认放行单个删除：日常删一个文件弹二次确认只会让人烦，而「误删」
    的代价主要发生在批量——尤其是 Bot 侧，消息可能被转发、按钮可能被误点。
    """
    data = body if isinstance(body, dict) else {}
    token = str(data.get("confirmToken") or data.get("confirm_token") or "").strip()
    dry = bool(data.get("dryRun") or data.get("dry_run"))
    tgt = [t for t in (targets or []) if str(t or "").strip()]
    if token:
        status, why, _row = confirmations.consume(
            token, action, actor=actor, scope=scope, targets=tgt)
        if status == "ok":
            return "pass", {}, 200
        return "reject", {"ok": False, "message": why, "status": status,
                          "requiresConfirmation": True}, 428
    if dry or len(tgt) >= max(1, int(threshold)):
        issued = confirmations.issue(action, actor=actor, scope=scope, targets=tgt)
        return "need_confirm", {
            "ok": False,
            "requiresConfirmation": True,
            "confirmToken": issued["token"],
            "count": issued["count"],
            "expiresIn": issued["expiresIn"],
            "message": ("破坏性操作需要二次确认：请在 %d 秒内带 confirmToken 重新提交"
                        % issued["expiresIn"]),
        }, 428
    return "pass", {}, 200
