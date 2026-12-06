# -*- coding: utf-8 -*-
"""core/cooldown.py — 结构化冷却（按 会计+服务商+原因 三元组记账）

和「一个全局布尔量表示某某坏了」的区别：

1. **原因分档**。bad_credentials 要改密码，rate_limited 等一会儿就好，
   locked_out 得先去解锁，quota_exhausted 等配额重置 —— 四种的恢复动作完全
   不同，糊成一个「登录失败」用户就无从下手。
2. **给的是绝对恢复时间**。前端/机器人直接显示「还有 3 小时 12 分恢复」，
   比「剩余 11232 秒」这种相对量好理解，也不受轮询间隔影响。
3. **只卡写，不卡读**。密码错了的时候「上传」确实不行，但「浏览已有文件」
   「读缩略图」根本不受影响。整店关门是最常见的过度反应。
"""

from __future__ import annotations

import json
import logging
import os
import time
from typing import Any, Dict, List, Optional

log = logging.getLogger("bridge.cooldown")

__all__ = [
    "REASON_BAD_CREDENTIALS", "REASON_RATE_LIMITED", "REASON_LOCKED_OUT",
    "REASON_QUOTA", "REASON_UNREACHABLE", "REASON_UNKNOWN",
    "classify_reason", "CooldownRegistry", "cooldowns",
]

REASON_BAD_CREDENTIALS = "bad_credentials"
REASON_RATE_LIMITED = "rate_limited"
REASON_LOCKED_OUT = "locked_out"
REASON_QUOTA = "quota_exhausted"
REASON_UNREACHABLE = "unreachable"
REASON_UNKNOWN = "unknown"

# 每种原因的默认冷却时长（秒）。bad_credentials / locked_out 属于人工介入型，
# 不靠等待自愈，所以只给一个短冷却避免刷屏，真正的恢复靠用户改密码/解锁。
_DEFAULT_COOLDOWN = {
    REASON_BAD_CREDENTIALS: 600.0,
    REASON_RATE_LIMITED: 120.0,
    REASON_LOCKED_OUT: 900.0,
    REASON_QUOTA: 3600.0,
    REASON_UNREACHABLE: 60.0,
    REASON_UNKNOWN: 120.0,
}

_MANUAL_REASONS = {REASON_BAD_CREDENTIALS, REASON_LOCKED_OUT}

_REASON_HINTS = {
    REASON_BAD_CREDENTIALS: "账号或密码错误：改对密码后点「恢复自动重登」",
    REASON_RATE_LIMITED: "请求过于频繁被限流：冷却结束会自动恢复",
    REASON_LOCKED_OUT: "已锁定登录：先解锁（重启 openlist 容器最快）再改密码",
    REASON_QUOTA: "目标存储今日配额已用完：等配额重置或切换存储源",
    REASON_UNREACHABLE: "服务不可达：检查容器/端口是否正常",
    REASON_UNKNOWN: "原因未知：可手动登录验证一次",
}


def classify_reason(message: str, status_code: int = 0) -> str:
    """从错误文案/状态码推断冷却原因，用于分档恢复指引。"""
    m = str(message or "").lower()
    if status_code in (401, 403):
        return REASON_BAD_CREDENTIALS
    if "invalid username or password" in m or "incorrect password" in m or "账号或密码" in m:
        return REASON_BAD_CREDENTIALS
    if "too many unsuccessful" in m or "locked" in m or "锁定" in m:
        return REASON_LOCKED_OUT
    if status_code == 429 or "rate limit" in m or "too many requests" in m or "限流" in m:
        return REASON_RATE_LIMITED
    if "quota" in m or "storage full" in m or "空间不足" in m or "配额" in m:
        return REASON_QUOTA
    if "connect" in m or "timeout" in m or "unreachable" in m or "拒绝" in m:
        return REASON_UNREACHABLE
    return REASON_UNKNOWN


def _iso(ts: float) -> str:
    if not ts:
        return ""
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(ts))


class CooldownRegistry:
    """按 (provider, account, reason) 记账的冷却表，可落盘。"""

    def __init__(self, path: str = "") -> None:
        self._path = path or ""
        self._rows: Dict[str, Dict[str, Any]] = {}
        self._loaded = False

    # ---------- 持久化 ----------

    @staticmethod
    def _key(provider: str, account: str, reason: str) -> str:
        return "%s|%s|%s" % (provider or "unknown", account or "default",
                             reason or REASON_UNKNOWN)

    def _load(self) -> None:
        if self._loaded:
            return
        self._loaded = True
        if not self._path:
            return
        try:
            with open(self._path, "r", encoding="utf-8") as fh:
                raw = json.load(fh)
            rows = raw.get("rows") if isinstance(raw, dict) else None
            if isinstance(rows, dict):
                self._rows = {k: v for k, v in rows.items() if isinstance(v, dict)}
        except FileNotFoundError:
            return
        except Exception as e:  # noqa: BLE001
            log.warning("冷却状态读取失败（按空表继续）: %s", e)

    def _save(self) -> None:
        if not self._path:
            return
        try:
            parent = os.path.dirname(self._path)
            if parent:
                os.makedirs(parent, exist_ok=True)
            payload = json.dumps({"rows": self._rows}, ensure_ascii=False).encode("utf-8")
            tmp = self._path + ".tmp"
            with open(tmp, "wb") as fh:
                fh.write(payload)
            os.replace(tmp, self._path)
        except Exception as e:  # noqa: BLE001
            log.warning("冷却状态写入失败: %s", e)

    # ---------- 记账 ----------

    def record_failure(
        self,
        provider: str,
        account: str = "",
        *,
        reason: str = "",
        message: str = "",
        fails: int = 1,
        cooldown: float = 0.0,
    ) -> Dict[str, Any]:
        self._load()
        rsn = reason or classify_reason(message)
        holds = float(cooldown or _DEFAULT_COOLDOWN.get(rsn, 120.0))
        now = time.time()
        row = {
            "provider": provider,
            "account": account or "default",
            "reason": rsn,
            "message": str(message or "")[:400],
            "fails": int(fails or 1),
            "since": now,
            "until": now + holds,
            "manual": rsn in _MANUAL_REASONS,
            "hint": _REASON_HINTS.get(rsn, ""),
        }
        self._rows[self._key(provider, account, rsn)] = row
        self._save()
        return row

    def record_success(self, provider: str, account: str = "") -> int:
        """一次成功清掉该 provider+account 下的全部冷却档。"""
        self._load()
        prefix = "%s|%s|" % (provider or "unknown", account or "default")
        removed = [k for k in self._rows if k.startswith(prefix)]
        for k in removed:
            self._rows.pop(k, None)
        if removed:
            self._save()
        return len(removed)

    # ---------- 查询 ----------

    def active(self, provider: str, account: str = "") -> Optional[Dict[str, Any]]:
        """返回当前仍在冷却期内的最严重一档（人工介入型优先）。"""
        self._load()
        now = time.time()
        prefix = "%s|%s|" % (provider or "unknown", account or "default")
        alive = [v for k, v in self._rows.items()
                 if k.startswith(prefix) and float(v.get("until") or 0) > now]
        if not alive:
            return None
        alive.sort(key=lambda v: (0 if v.get("manual") else 1,
                                  -float(v.get("until") or 0)))
        return dict(alive[0])

    def describe(self, provider: str, account: str = "") -> Dict[str, Any]:
        """给前端/机器人用的视图：绝对恢复时间 + 剩余秒数 + 原因 + 读是否可用。"""
        row = self.active(provider, account)
        now = time.time()
        if not row:
            return {"cooling": False, "provider": provider,
                    "writeBlocked": False, "readAllowed": True}
        until = float(row.get("until") or 0)
        return {
            "cooling": True,
            "provider": provider,
            "reason": row.get("reason"),
            "reasonText": _REASON_HINTS.get(str(row.get("reason")), ""),
            "message": row.get("message"),
            "fails": row.get("fails"),
            "manual": bool(row.get("manual")),
            "retryAt": _iso(until),
            "retryAtEpoch": until,
            "retryIn": max(0, int(until - now)),
            "writeBlocked": True,
            "readAllowed": True,
        }

    def rows(self) -> List[Dict[str, Any]]:
        self._load()
        now = time.time()
        return [dict(v, alive=float(v.get("until") or 0) > now)
                for v in self._rows.values()]

    def clear(self, provider: str = "", account: str = "") -> int:
        self._load()
        if not provider:
            n = len(self._rows)
            self._rows.clear()
        else:
            prefix = "%s|%s|" % (provider, account or "default")
            keys = [k for k in self._rows if k.startswith(prefix)]
            for k in keys:
                self._rows.pop(k, None)
            n = len(keys)
        if n:
            self._save()
        return n


cooldowns = CooldownRegistry()
