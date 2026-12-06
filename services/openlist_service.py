# -*- coding: utf-8 -*-
"""
services/openlist_service.py — OpenList 云存储网关客户端与文件流式传输服务
========================================================================
负责与本地/远程 OpenList (端口 5244) 通信：令牌管理、挂载探针、分片上传与直链生成。
"""
import os
import re
import time
import asyncio
import json
import posixpath
from datetime import datetime as _dt_cls
from urllib.parse import quote, urljoin, urlsplit, urlunsplit
from typing import Any, Dict, List, Optional, Tuple
import httpx
import httpx as _httpx
from fastapi.responses import JSONResponse
from core.config import OPENLIST_URL, APP_ROOT_DIR, _archive_norm_dir, _fmt_size
from core.state import (
    _OPENLIST, _openlist_client, _openlist_upload_client, _openlist_save, _archive_save, _ARCHIVE_CONFIG
)
from core.logging import log

_UPLOAD_CHUNK = 4 << 20  # 4MB 分块
# 历史值 1MB：流式写盘对每个分块做一次 await asyncio.to_thread(fh.write, chunk)，
# 10GB 文件 = 10240 次线程池往返。放大到 4MB 后降到约 1/4，内存峰值仍只有
# chunk × 并发数（_RETRIEVE_SEM 限 2）。上传侧读取同一常量，行为一致。

# 删除类接口的专用超时（秒）。OpenList 的 fs/remove 在 OneDrive 上是同步删除，
# 实测空目录就要 9~16 秒，远超共享客户端默认的 10 秒 —— 线上表现为稳定的
# ReadTimeout + 空错误消息（「删除失败: 」）。改名/删除都走这个额度。
_OPENLIST_REMOVE_TIMEOUT = float(os.environ.get("BRIDGE_OPENLIST_REMOVE_TIMEOUT", "180"))

# 内存跨网盘复制/移动传输任务追踪器（供前端进度条轮询与 Telegram Bot 查询）
_CLOUD_TRANSFER_TASKS: Dict[str, Dict[str, Any]] = {}
_TRANSFER_TRACKER_TASKS: set = set()


async def _openlist_api_login(username: str, password: str) -> Tuple[str, str]:
    """调 OpenList POST /api/auth/login（唯一认证路径）。返回 (token, message)。"""
    try:
        resp = await _openlist_client.post(
            "/api/auth/login", json={"username": username, "password": password})
    except Exception as e:  # noqa: BLE001
        return "", "OpenList 服务不可达（%s）" % e.__class__.__name__
    if resp.status_code >= 400:
        return "", "OpenList 返回 HTTP %d" % resp.status_code
    try:
        env = resp.json()
    except Exception:  # noqa: BLE001
        return "", "OpenList 返回了无法解析的响应"
    try:
        code = int(env.get("code", 0))
    except (TypeError, ValueError):
        code = 0
    if code == 200:
        token = str((env.get("data") or {}).get("token") or "")
        if token:
            return token, ""
        return "", "OpenList 未返回令牌"
    return "", str(env.get("message") or "用户名或密码错误")


_OPENLIST_VERIFY_CACHE: Dict[str, Any] = {"token": "", "expire": 0.0, "mock_id": None}


async def _openlist_verify_token(token: str) -> bool:
    """GET /api/me 验证 token（包络 code==200 即有效；Authorization 直传 JWT）。"""
    if not token:
        return False
    mock_get = _openlist_client.__dict__.get("get")
    now = time.monotonic()
    if (mock_get is None
            and _OPENLIST_VERIFY_CACHE.get("token") == token
            and _OPENLIST_VERIFY_CACHE.get("expire", 0.0) > now):
        return True
    try:
        resp = await _openlist_client.get("/api/me", headers={"Authorization": token})
    except Exception:  # noqa: BLE001
        return False
    try:
        ok = int(resp.json().get("code", 0)) == 200
        if ok and mock_get is None:
            _OPENLIST_VERIFY_CACHE["token"] = token
            _OPENLIST_VERIFY_CACHE["expire"] = now + 15.0
        return ok
    except Exception:  # noqa: BLE001
        return False


# ---------------------------------------------------------------------
# 自动重登熔断（防止把 OpenList 登录接口打到限流 / 账号锁定）
# ---------------------------------------------------------------------
# 背景（线上真实事故）：_openlist_status() 被 _openlist_ready() / _openlist_token()
# 反复调用，而它们又会被归档、浏览、目录列表、缩略图快照这些并发路径成批触发。
# 密码一旦不对或 OpenList 自己把账号锁了，旧实现是**每次调用都打一次
# /api/auth/login**，几秒内就能打十几发，OpenList 直接回
#   Too many unsuccessful sign-in attempts have been made ...
# 于是越重试越锁、锁了更登不上，永久死循环。
#
# 现在的规则：
#   * 并发单飞：同一时刻只有一路真的在登录，其余等它的结果；
#   * 连续失败 1 次 → 冷却 30s，2 次 → 冷却 120s；
#   * 连续失败 3 次 → **停用自动重登**，只保留手动登录（落盘，重启也保持），
#     等人在设置页把密码改对再手动登一次。
_OPENLIST_RELOGIN_MAX_FAILS = 3
_OPENLIST_RELOGIN_BACKOFF = (30.0, 120.0)
_OPENLIST_RELOGIN_STATE_FILE = os.path.join(APP_ROOT_DIR, ".openlist_relogin_state.json")

_OPENLIST_RELOGIN: Dict[str, Any] = {
    "fails": 0,        # 连续失败次数（成功后清零）
    "next_at": 0.0,    # monotonic 冷却截止；不落盘（跨进程无意义）
    "stopped": False,  # 已达上限，停用自动重登
    "last_msg": "",    # 最后一次失败原因
}
_OPENLIST_RELOGIN_LOCK = asyncio.Lock()
_OPENLIST_RELOGIN_LOADED = False

# 结构化冷却：按「哪个账号 + 因为什么 + 什么时候能恢复」记账，而不是一个笼统的
# 「OpenList 坏了」。密码错了和配额用完的恢复动作完全不同 —— 前者要改密码，
# 后者等重置。前端拿 retryAt 就能直接显示「还有 3 小时 12 分」。
from core.cooldown import CooldownRegistry as _CooldownRegistry
_OL_COOLDOWN = _CooldownRegistry(os.path.join(APP_ROOT_DIR, ".openlist_cooldown.json"))


def _openlist_relogin_load_once() -> None:
    """惰性读取熔断状态（模块导入期不碰磁盘，避免加载顺序问题）。"""
    global _OPENLIST_RELOGIN_LOADED
    if _OPENLIST_RELOGIN_LOADED:
        return
    _OPENLIST_RELOGIN_LOADED = True
    try:
        with open(_OPENLIST_RELOGIN_STATE_FILE, "r", encoding="utf-8") as f:
            d = json.load(f) or {}
    except FileNotFoundError:
        return
    except Exception as e:  # noqa: BLE001
        log.debug("读取 OpenList 自动重登状态失败: %s", e)
        return
    try:
        _OPENLIST_RELOGIN["fails"] = max(0, int(d.get("fails") or 0))
        _OPENLIST_RELOGIN["stopped"] = bool(d.get("stopped"))
        _OPENLIST_RELOGIN["last_msg"] = str(d.get("last_msg") or "")
    except (TypeError, ValueError):
        pass
    if _OPENLIST_RELOGIN["stopped"]:
        log.warning(
            "OpenList 自动登录仍处停用状态（此前连续失败 %d 次）。"
            " 请到「设置 → OpenList 云端存储」手动登录后再恢复自动重登。",
            _OPENLIST_RELOGIN["fails"])


def _openlist_relogin_save() -> None:
    try:
        tmp = f"{_OPENLIST_RELOGIN_STATE_FILE}.tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({
                "fails": int(_OPENLIST_RELOGIN.get("fails") or 0),
                "stopped": bool(_OPENLIST_RELOGIN.get("stopped")),
                "last_msg": str(_OPENLIST_RELOGIN.get("last_msg") or ""),
                "updated": time.time(),
            }, f, ensure_ascii=False)
        os.replace(tmp, _OPENLIST_RELOGIN_STATE_FILE)
    except Exception as e:  # noqa: BLE001
        log.debug("保存 OpenList 自动重登状态失败: %s", e)


def _openlist_relogin_reset(reason: str = "") -> None:
    """清零熔断、恢复自动重登。手动登录成功或用户主动重置时调用。"""
    prev = int(_OPENLIST_RELOGIN.get("fails") or 0)
    was_stopped = bool(_OPENLIST_RELOGIN.get("stopped"))
    _OPENLIST_RELOGIN.update({"fails": 0, "next_at": 0.0, "stopped": False, "last_msg": ""})
    try:
        _OL_COOLDOWN.record_success("openlist", str(_OPENLIST.get("username") or ""))
    except Exception:  # noqa: BLE001
        pass
    _openlist_relogin_save()
    if was_stopped or prev:
        log.info("OpenList 自动重登已恢复（%s；此前连续失败 %d 次）",
                 reason or "手动重置", prev)


def _openlist_relogin_mark_fail(msg: str) -> None:
    fails = int(_OPENLIST_RELOGIN.get("fails") or 0) + 1
    _OPENLIST_RELOGIN["fails"] = fails
    _OPENLIST_RELOGIN["last_msg"] = str(msg or "")[:200]
    if fails >= _OPENLIST_RELOGIN_MAX_FAILS:
        _OPENLIST_RELOGIN["stopped"] = True
        _OPENLIST_RELOGIN["next_at"] = 0.0
        log.error(
            "OpenList 自动登录已连续失败 %d 次，已停止自动重试（避免触发 OpenList 登录限流 / 账号锁定）。"
            " 请到「设置 → OpenList 云端存储」手动登录。最后一次错误：%s",
            fails, msg)
    else:
        wait = _OPENLIST_RELOGIN_BACKOFF[min(fails - 1, len(_OPENLIST_RELOGIN_BACKOFF) - 1)]
        _OPENLIST_RELOGIN["next_at"] = time.monotonic() + wait
        log.warning("OpenList 自动登录失败（第 %d/%d 次），%d 秒内不再重试：%s",
                    fails, _OPENLIST_RELOGIN_MAX_FAILS, int(wait), msg)
    try:
        _OL_COOLDOWN.record_failure(
            "openlist", str(_OPENLIST.get("username") or ""),
            message=msg, fails=fails)
    except Exception as _ce:  # noqa: BLE001
        log.debug("记录 OpenList 冷却失败: %s", _ce)
    _openlist_relogin_save()


def _openlist_relogin_mark_ok() -> None:
    if int(_OPENLIST_RELOGIN.get("fails") or 0) or _OPENLIST_RELOGIN.get("stopped"):
        _openlist_relogin_reset("自动重登成功")


async def _openlist_auto_relogin(reason: str = "令牌失效") -> Tuple[bool, str]:
    """受熔断保护的自动重登，返回 (是否成功, 说明)。"""
    _openlist_relogin_load_once()

    if _OPENLIST_RELOGIN.get("stopped"):
        return False, (
            "OpenList 自动登录已停用（连续 %d 次失败）。"
            " 请到「设置 → OpenList 云端存储」手动登录后再试。"
            % int(_OPENLIST_RELOGIN.get("fails") or 0))

    if not _OPENLIST.get("password"):
        return False, "OpenList 未保存密码，无法自动重登，请到设置页手动登录"

    wait = float(_OPENLIST_RELOGIN.get("next_at") or 0.0) - time.monotonic()
    if wait > 0:
        return False, (
            "OpenList 自动重登冷却中（%d 秒后可再试；连续失败 %d/%d 次）"
            % (int(wait) + 1, int(_OPENLIST_RELOGIN.get("fails") or 0),
               _OPENLIST_RELOGIN_MAX_FAILS))

    async with _OPENLIST_RELOGIN_LOCK:
        # 排队期间可能已被别的请求刷过 token：进锁后先复查。
        # 不做这层的话，20 个并发请求会依次打 20 次登录，熔断形同虚设。
        if await _openlist_verify_token(str(_OPENLIST.get("token") or "")):
            _openlist_relogin_mark_ok()
            return True, ""
        if _OPENLIST_RELOGIN.get("stopped"):
            return False, "OpenList 自动登录已停用，请到设置页手动登录"
        token, msg = await _openlist_api_login(
            str(_OPENLIST.get("username") or ""),
            str(_OPENLIST.get("password") or ""))
        if token:
            _OPENLIST["token"] = token
            _OPENLIST["logged_at"] = time.time()
            _openlist_save()
            _openlist_relogin_mark_ok()
            log.info("OpenList %s，已自动重登（用户: %s）",
                     reason, _OPENLIST.get("username"))
            return True, ""
        _openlist_relogin_mark_fail(msg)
        return False, msg


async def _openlist_status() -> Dict[str, Any]:
    """当前 OpenList 登录态；token 失效且存有密码时**受熔断保护地**静默重登。

    返回值带熔断字段，供设置页给出「自动登录已停用，请手动登录」这类明确结论，
    而不是让人对着一个 loggedIn=true / verified=false 的糊涂状态猜。
    """
    _openlist_relogin_load_once()
    username = _OPENLIST.get("username", "")
    base_url = _OPENLIST.get("baseUrl") or OPENLIST_URL

    def _base(verified: bool, message: str, logged_in: bool = True) -> Dict[str, Any]:
        cd = _OL_COOLDOWN.describe("openlist", str(username or ""))
        return {
            "loggedIn": logged_in,
            "username": username,
            "baseUrl": base_url,
            "verified": verified,
            "loggedAt": _OPENLIST.get("logged_at", 0.0),
            "message": message,
            "autoReloginStopped": bool(_OPENLIST_RELOGIN.get("stopped")),
            "reloginFails": int(_OPENLIST_RELOGIN.get("fails") or 0),
            "reloginMaxFails": _OPENLIST_RELOGIN_MAX_FAILS,
            "reloginWait": max(0, int(float(_OPENLIST_RELOGIN.get("next_at") or 0.0) - time.monotonic())),
            "reloginLastMsg": str(_OPENLIST_RELOGIN.get("last_msg") or ""),
            # ---- 结构化冷却（第 4 项）----
            "reason": cd.get("reason") or "",
            "reasonText": cd.get("reasonText") or "",
            "retryAt": cd.get("retryAt") or "",
            "retryAtEpoch": cd.get("retryAtEpoch") or 0.0,
            "retryAfter": cd.get("retryIn") or 0,
            "writeBlocked": bool(cd.get("writeBlocked")),
            # 读路径（浏览、列目录、取已有文件的缩略图）**不受冷却影响**：
            # 登录失败只挡上传。整店关门是最常见的过度反应。
            "readAllowed": True,
        }

    if not username:
        return _base(False, "尚未登录", logged_in=False)

    verified = await _openlist_verify_token(_OPENLIST.get("token", ""))
    relogin_msg = ""
    if not verified and _OPENLIST.get("password"):
        verified, relogin_msg = await _openlist_auto_relogin("token 失效")
    if verified:
        return _base(True, "")
    return _base(False, relogin_msg or "令牌已失效，请到设置页重新登录")


async def _openlist_ready() -> bool:
    """OpenList 是否已挂载可用（登录且令牌验证通过）——「立即归档」亮起的总开关。"""
    try:
        return bool((await _openlist_status()).get("verified"))
    except Exception as e:  # noqa: BLE001
        log.warning("openlist_ready 判定失败: %s", e)
        return False


async def _openlist_token() -> str:
    """取可用 token（失效时 _openlist_status 已静默重登）；不可用抛 RuntimeError。"""
    st = await _openlist_status()
    if not st.get("verified"):
        raise RuntimeError(st.get("message") or "OpenList 未登录或令牌失效，请到设置页登录")
    return str(_OPENLIST.get("token") or "")


async def _openlist_relogin() -> str:
    """上传中途令牌失效的兜底：用存量密码重登一次（同样受熔断保护）。"""
    ok, msg = await _openlist_auto_relogin("上传中途令牌失效")
    if not ok:
        raise RuntimeError("OpenList 令牌已失效且无法自动重登：" + (msg or "未知原因"))
    return str(_OPENLIST.get("token") or "")


def _openlist_env(resp: httpx.Response) -> Tuple[int, Dict[str, Any], str]:
    """OpenList /api 包络 → (code, data, message)。错误也是 HTTP 200，必须看包络码。

    注意 3xx：共享单例 _openlist_client 设了 follow_redirects=False。若 OpenList
    前面挂了反代、把请求 302 到 /login，这里只会拿到一段 HTML，json() 解析失败
    后返回 code=0，调用方一律当「业务失败」处理且**永不重登** —— 表现为「凭据
    明明是好的，却一直报未登录」。这里显式把 3xx 映射为未认证码 401，让调用方
    已有的 `code in (401, 403)` 重登逻辑生效。
    """
    if 300 <= resp.status_code < 400:
        return 401, {}, f"OpenList 返回重定向 HTTP {resp.status_code}（疑似反代跳登录）"
    try:
        env = resp.json()
    except Exception:  # noqa: BLE001
        return 0, {}, "OpenList 返回了无法解析的响应"
    try:
        code = int(env.get("code", 0))
    except (TypeError, ValueError):
        code = 0
    return code, (env.get("data") or {}), str(env.get("message") or "")


async def _openlist_mkdir_tree(token: str, remote_dir: str) -> None:
    """逐级建目录；「已存在」类错误视为成功（多网盘/mount 各层都覆盖）。"""
    cur = ""
    for seg in [s for s in remote_dir.split("/") if s]:
        cur += "/" + seg
        try:
            resp = await _openlist_client.post(
                "/api/fs/mkdir", json={"path": cur}, headers={"Authorization": token})
        except Exception as e:  # noqa: BLE001
            raise RuntimeError(f"创建目录 {cur} 失败：OpenList 服务不可达") from e
        if resp.status_code >= 400:
            raise RuntimeError(f"创建目录 {cur} 失败：HTTP {resp.status_code}")
        code, _, msg = _openlist_env(resp)
        if code != 200 and "exist" not in msg.lower():
            raise RuntimeError(f"创建目录 {cur} 失败：{msg or code}")


async def _openlist_relocate_after_rename(token: str, remote_path: str,
                                          size_bytes: int = 0) -> Optional[str]:
    """按【同目录 + 相同文件大小】在云端重定位改名后的文件，返回新路径。

    场景：用户在 OpenList 网页里把文件改名 —— 归档记录里存的旧路径立刻失效
    （OpenList 按钮回落首页、取回失败）。改名不改内容，所以"同目录下唯一一个
    大小相同的文件"几乎必然就是它。

    返回：
      * 找到唯一匹配 -> 新路径（调用方应回写归档记录，实现自愈）
      * 找到 0 个或多个匹配 -> None（多匹配说明无法确定是哪个，宁可失败
        也不能静默改指向别的文件 —— 那是数据错乱）
    """
    raw = str(remote_path or "").strip().replace("\\", "/").lstrip("/")
    # raw 先 lstrip 再拼根：直接 normpath("/" + raw) 会让 POSIX 把开头的 "//"
    # 当成特殊双斜杠路径原样保留（实测 parent 变 '//onedrive/d'）。
    parent = posixpath.dirname(posixpath.normpath("/" + raw))
    if not parent:
        return None
    try:
        lst = await openlist_list_files(parent)
    except Exception as e:  # noqa: BLE001
        log.debug("改名重定位：列目录失败 %s: %s", parent, e)
        return None
    if not lst.get("ok"):
        return None
    size = int(size_bytes or 0)
    if size <= 0:
        return None
    cands = []
    for f in lst.get("files") or []:
        try:
            if int(f.get("size") or 0) == size:
                cands.append(str(f.get("name") or ""))
        except (TypeError, ValueError):
            continue
    old_name = posixpath.basename(norm_remote := posixpath.normpath("/" + raw))
    cands = [c for c in cands if c != old_name]
    if len(cands) == 1:
        new_path = posixpath.join(parent, cands[0])
        log.info("改名自愈：%s -> %s（按大小 %d 字节唯一匹配）", remote_path, new_path, size)
        return new_path
    if len(cands) > 1:
        log.info("改名重定位：同目录有 %d 个同大小文件，无法唯一确定，放弃", len(cands))

    # 同目录里没有 —— 说明不只是改名，而是**被整理进了子文件夹**。
    # 从最近的祖先目录起逐级向上，用递归索引在子树里找（索引覆盖整棵子树，
    # 所以最深的那个祖先就足够；更上层只在缓存里顺手查一下，不阻塞）。
    want = {old_name}
    anc = parent
    hops = 0
    while anc and anc != "/" and hops < 3:
        try:
            idx = await _openlist_tree_index(anc, want, block=(hops == 0),
                                             timeout=20)
        except Exception as e:  # noqa: BLE001
            log.debug("子目录重定位：索引不可用 %s: %s", anc, e)
            idx = None
        hit = _openlist_tree_locate(idx, old_name, size)
        if hit:
            log.info("子目录重定位：%s -> %s（名字唯一命中）", remote_path, hit)
            return hit
        if idx and size > 0:
            # 连名字都改了：只能靠「整棵子树里唯一同大小」认人
            same = [p for p in (idx.get("by_size", {}).get(size) or []) if p != remote_path]
            if len(same) == 1:
                log.info("子目录重定位：%s -> %s（子树内同大小唯一匹配）", remote_path, same[0])
                return same[0]
        nxt = posixpath.dirname(anc)
        if not nxt or nxt == anc:
            break
        anc = nxt
        hops += 1
    return None


# ---------------------------------------------------------------------
# 云端探测的三态语义（ok / missing / unknown）
# ---------------------------------------------------------------------
# 历史缺陷（线上实测）：_openlist_stat 把「请求超时/连接抖动」和「文件确实
# 不存在」都压成同一个 None，调用方无从区分。上传完成后回查云端大小时，
# OneDrive 侧冷启动/限流会让 /api/fs/get 从常态 0.6~1.0s 飙到 10~12s，
# 而共享客户端的总超时恰好是 10s —— 请求刚超时、OpenList 在 11s 又返回了
# 200 并已落盘。于是「文件其实传完了」被写成「上传后云端存在性核验失败」，
# 53 条告警里 8 条都是这个假失败，用户重试也大概率再次撞上。
# 现在拆成三态：探测失败(unknown)绝不当成「不存在」，先重试再兜底列目录，
# 只有明确拿到 missing 才允许走「云端不存在」的分支。
_OPENLIST_STAT_TIMEOUT = float(os.environ.get("BRIDGE_OPENLIST_STAT_TIMEOUT", "45"))
_OPENLIST_STAT_ATTEMPTS = int(os.environ.get("BRIDGE_OPENLIST_STAT_ATTEMPTS", "3"))
_OPENLIST_STAT_BACKOFF = 1.5

STAT_OK = "ok"
STAT_MISSING = "missing"
STAT_UNKNOWN = "unknown"


async def _openlist_stat_ex(token: str, remote_path: str,
                            attempts: Optional[int] = None) -> Tuple[str, int, Dict[str, Any]]:
    """三态探测云端文件：(status, size, raw)，status ∈ ok / missing / unknown。

    * ok      —— 拿到了元数据（size 可能为 0，0 字节残片由调用方判定不完整）
    * missing —— OpenList 明确回答「不存在」
    * unknown —— 超时/连接失败/响应不可解析：**结论未知**，调用方不得当成不存在

    只对 unknown 重试：missing 是确定性结论，重试没有意义。
    """
    tries = max(1, int(attempts if attempts is not None else _OPENLIST_STAT_ATTEMPTS))
    last_err = ""
    for i in range(tries):
        try:
            resp = await _openlist_client.post(
                "/api/fs/get", json={"path": remote_path},
                headers={"Authorization": token},
                timeout=httpx.Timeout(_OPENLIST_STAT_TIMEOUT))
        except Exception as e:  # noqa: BLE001
            last_err = f"{e.__class__.__name__}: {e}"
        else:
            code, data, msg = _openlist_env(resp)
            if code == 200 and isinstance(data, dict):
                try:
                    size = int(data.get("size") or 0)
                except (TypeError, ValueError):
                    size = 0
                return STAT_OK, size, data
            if code in (401, 403):
                # 鉴权失效是确定性结论，交给调用方重登，不要在这里空转重试。
                return STAT_UNKNOWN, 0, {"auth": True, "message": msg or f"HTTP {code}"}
            if code in (404, 500) and not msg:
                last_err = f"业务码 {code}"
            elif code != 200 and "not" in str(msg).lower():
                # OpenList 明确回答不存在（各驱动文案不一，统一按关键字识别）
                return STAT_MISSING, 0, {"message": msg}
            else:
                last_err = msg or f"业务码 {code}"
        if i < tries - 1:
            await asyncio.sleep(_OPENLIST_STAT_BACKOFF * (i + 1))
    return STAT_UNKNOWN, 0, {"message": last_err or "探测失败"}


async def _openlist_locate_via_list(token: str, remote_path: str) -> Tuple[str, int]:
    """兜底：用父目录 /api/fs/list 反查文件大小，绕开单文件 fs/get 的慢路径。

    OneDrive 驱动对单个文件做 fs/get 时会走一次远端元数据拉取（实测 10s+），
    而列目录经常命中 OpenList 自己的缓存（实测 1ms~1s）。核验失败时用它二次
    确认，能救回绝大部分「其实已经传完」的假失败。
    """
    raw = str(remote_path or "").strip().replace("\\", "/").lstrip("/")
    if not raw:
        return STAT_UNKNOWN, 0
    parent = posixpath.dirname(posixpath.normpath("/" + raw))
    name = posixpath.basename(posixpath.normpath("/" + raw))
    if not parent or not name:
        return STAT_UNKNOWN, 0
    try:
        # 必须翻页拉全：单页上限 500，目录一旦超过 500 个文件，落到第二页的
        # 文件会被误判成「不存在」——核验时就会把一个已传完的文件判成失败。
        code, content, _msg = await _openlist_list_all(
            token, parent, timeout=_OPENLIST_STAT_TIMEOUT)
    except Exception as e:  # noqa: BLE001
        log.debug("核验兜底列目录失败 %s: %s", parent, e)
        return STAT_UNKNOWN, 0
    if code != 200:
        return STAT_UNKNOWN, 0
    for c in content:
        if not isinstance(c, dict) or c.get("is_dir"):
            continue
        if str(c.get("name") or "") == name:
            try:
                return STAT_OK, int(c.get("size") or 0)
            except (TypeError, ValueError):
                return STAT_OK, 0
    return STAT_MISSING, 0


async def _openlist_verify_size(token: str, remote_path: str,
                                attempts: Optional[int] = None) -> Tuple[str, int]:
    """上传后核验云端真实大小：(status, size)。unknown 表示「确实没查成」。

    顺序：fs/get 三态重试 → 失败则父目录 fs/list 兜底 → 仍失败才返回 unknown。
    **unknown 不等于 0 字节**：调用方必须把「查不到」和「查到了但大小不符」
    分开处理，绝不能因为一次超时就派发「覆盖上传」重传几个 GB。
    """
    status, size, raw = await _openlist_stat_ex(token, remote_path, attempts=attempts)
    if status != STAT_UNKNOWN:
        return status, size
    if raw.get("auth"):
        raise _OpenListAuthErr()
    status2, size2 = await _openlist_locate_via_list(token, remote_path)
    if status2 != STAT_UNKNOWN:
        log.info("云端核验 fs/get 超时，已用目录列表兜底确认: %s（%s，%d 字节）",
                 remote_path, status2, size2)
        return status2, size2
    return STAT_UNKNOWN, 0


# OpenList /api/fs/list 单页硬上限 500（实测：per_page=500 返回 500/总数 635；
# per_page=600 返回 600；per_page=0 表示不分页）。历史缺陷：所有调用点都写死
# "page": 1, "per_page": 500 且只看第一页，于是当一个目录里的文件数超过 500 时，
# 第 501 个之后的文件在程序眼里"不存在"——云端归档页把 80 条已成功归档的记录
# 误判成「云端失效（已被删除或移动）」，用户点「重新取回」也会失败。
# 统一走 _openlist_list_all，按 total 翻页把 content 拉全。
_OPENLIST_LIST_PAGE_SIZE = 500
_OPENLIST_LIST_MAX_PAGES = 200


async def _openlist_list_all(token: str, path: str, per_page: int = _OPENLIST_LIST_PAGE_SIZE,
                             refresh: bool = False,
                             timeout: Optional[float] = None) -> Tuple[int, List[Dict[str, Any]], str]:
    """按页拉取目录下的全部条目，返回 (code, content, message)。

    OpenList 的 per_page 上限是 500，且响应里带 total —— 只要 content 还没拉满
    total 就继续翻页。任何一页失败都返回该页的错误码，调用方按「列目录失败」
    处理，绝不允许把"只拉到第一页"当成"目录里就这么多文件"（那会把真实存在
    的文件误判为不存在）。per_page<=0 视为不分页（OpenList 原生语义）。
    """
    if per_page <= 0:
        per_page = 0
    page_size = per_page or 1000
    all_items: List[Dict[str, Any]] = []
    kw: Dict[str, Any] = {}
    if timeout is not None:
        kw["timeout"] = httpx.Timeout(timeout)
    page = 1
    total = -1
    while page <= _OPENLIST_LIST_MAX_PAGES:
        resp = await _openlist_client.post(
            "/api/fs/list",
            json={"path": path, "password": "", "page": page, "per_page": per_page,
                  "refresh": bool(refresh)},
            headers={"Authorization": token}, **kw)
        code, data, msg = _openlist_env(resp)
        if resp.status_code == 401 or code in (401, 403):
            return 401, [], msg or "OpenList 令牌失效"
        if code != 200 or not isinstance(data, dict):
            return code, [], msg or f"OpenList 返回业务码 {code}"
        content = [c for c in (data.get("content") or []) if isinstance(c, dict)]
        try:
            total = int(data.get("total") or 0)
        except (TypeError, ValueError):
            total = 0
        all_items.extend(content)
        # 没有 total 或已经拉齐，或本页不足一页（说明到底了）就收工
        if not content or total <= 0 or len(all_items) >= total:
            break
        if 0 < len(content) < page_size:
            break
        page += 1
    # 翻页期间目录可能被并发改动（上传/删除），同一文件可能出现在两页里；
    # 按 (名字, 是否目录) 去重，保持首次出现顺序。
    seen: set = set()
    deduped: List[Dict[str, Any]] = []
    for it in all_items:
        key = (str(it.get("name") or ""), bool(it.get("is_dir")))
        if key in seen:
            continue
        seen.add(key)
        deduped.append(it)
    return 200, deduped, ""


# ---------------------------------------------------------------------
# 归档目录递归索引 —— 容忍 OpenList 侧把文件整理进任意层子文件夹
# ---------------------------------------------------------------------
# 线上场景：用户把归档目录 /onedrive/yello 下的 500 多个视频按名字整理成
#   /onedrive/yello/悠悠/悠悠.mp4
#   /onedrive/yello/>100/xxx.mp4
# …然后归档记录里的 remote_path 还停在整理前的扁平路径。云端归档页只列
# **父目录一层**，于是 501 张卡片全部被判成「云端失效」——文件其实好端端
# 躺在子目录里，只是没人去树里找。
#
# 这里按根目录建一份递归索引（文件名 → 路径列表、字节数 → 路径列表），
# 供云端归档页 / 取回链路把「被移动过」的文件重新定位。索引按 TTL 缓存、
# 后台单飞构建；构建支持「只找这几个名字」，命中即收工，避免为定位几个
# 文件把整棵树爬穿。
_OPENLIST_TREE_TTL = float(os.environ.get("BRIDGE_OPENLIST_TREE_TTL", "180"))
_OPENLIST_TREE_MAX_DEPTH = int(os.environ.get("BRIDGE_OPENLIST_TREE_MAX_DEPTH", "8"))
_OPENLIST_TREE_MAX_DIRS = int(os.environ.get("BRIDGE_OPENLIST_TREE_MAX_DIRS", "300"))
_OPENLIST_TREE_CONCURRENCY = int(os.environ.get("BRIDGE_OPENLIST_TREE_CONCURRENCY", "6"))
_OPENLIST_TREE_TIMEOUT = float(os.environ.get("BRIDGE_OPENLIST_TREE_TIMEOUT", "45"))

# root -> {"by_name", "by_size", "files", "complete", "ok", "dirs", "ts"}
_OPENLIST_TREE: Dict[str, Dict[str, Any]] = {}
_OPENLIST_TREE_INFLIGHT: Dict[str, Any] = {}


def _tree_norm_root(root: str) -> str:
    """归一化索引根目录：/onedrive/yello、onedrive/yello/ 都收敛成一个键。"""
    raw = str(root or "").strip().replace("\\", "/").lstrip("/")
    if not raw or raw == ".":
        return "/"
    norm = posixpath.normpath("/" + raw)
    return norm if norm.startswith("/") else "/" + norm


async def _openlist_tree_build(token: str, root: str,
                               wanted: Optional[set] = None) -> Dict[str, Any]:
    """递归遍历 root 建索引。返回的 complete=True 才允许推导「这棵树里没有它」。

    wanted 非空时只关心这些文件名：全部命中就提前收工（complete 置 False，
    因为没爬完），这样「文件就在第一层子目录里」的常见情形只需 1~2 次列目录。
    """
    root = _tree_norm_root(root)
    idx: Dict[str, Any] = {"root": root, "by_name": {}, "by_size": {}, "files": {},
                           "dirs": 0, "ok": True, "complete": False, "ts": time.monotonic()}
    if not token:
        try:
            token = await _openlist_token()
        except Exception as e:  # noqa: BLE001
            log.debug("递归索引：取 OpenList 令牌失败 %s", e)
            idx["ok"] = False
            idx["ts"] = 0.0
            return idx

    want = {str(w) for w in (wanted or ()) if w}
    found: set = set()
    sem = asyncio.Semaphore(max(1, _OPENLIST_TREE_CONCURRENCY))
    frontier: List[Tuple[str, int]] = [(root, 0)]
    visited = 0
    truncated = False
    early = False

    async def _list_dir(d: str):
        async with sem:
            return await _openlist_list_all(token, d)

    while frontier:
        wave = frontier
        frontier = []
        results = await asyncio.gather(*[_list_dir(d) for d, _ in wave],
                                       return_exceptions=True)
        for (d, depth), res in zip(wave, results):
            visited += 1
            if isinstance(res, BaseException):
                idx["ok"] = False
                continue
            code, content, _msg = res
            if code in (401, 403):
                # 令牌失效：这份索引不可信，且继续爬只会刷 401
                idx["ok"] = False
                idx["auth"] = True
                frontier = []
                break
            if code != 200:
                idx["ok"] = False
                continue
            for c in content:
                if not isinstance(c, dict):
                    continue
                name = str(c.get("name") or "")
                if not name:
                    continue
                full = (d.rstrip("/") + "/" + name) if d != "/" else "/" + name
                if c.get("is_dir"):
                    if depth + 1 > _OPENLIST_TREE_MAX_DEPTH:
                        truncated = True
                    elif visited + len(frontier) >= _OPENLIST_TREE_MAX_DIRS:
                        # 目录数超预算：标记不完整，绝不用这份索引下「不存在」结论
                        truncated = True
                    else:
                        frontier.append((full, depth + 1))
                    continue
                try:
                    size = int(c.get("size") or 0)
                except (TypeError, ValueError):
                    size = 0
                idx["by_name"].setdefault(name, []).append(full)
                if size > 0:
                    idx["by_size"].setdefault(size, []).append(full)
                idx["files"][full] = size
                if want and name in want:
                    found.add(name)
        if want and want.issubset(found):
            early = True
            break

    idx["dirs"] = visited
    idx["complete"] = bool(idx["ok"]) and not early and not truncated and not frontier
    return idx


def _openlist_tree_locate(idx: Optional[Dict[str, Any]], name: str,
                          size: int = 0) -> Optional[str]:
    """在索引里定位文件：同名唯一 / 同名同大小唯一 / 同大小唯一，才给结论。"""
    if not idx:
        return None
    name = str(name or "")
    if not name:
        return None
    try:
        size = int(size or 0)
    except (TypeError, ValueError):
        size = 0
    cands = list(idx.get("by_name", {}).get(name) or [])
    if len(cands) == 1:
        return cands[0]
    if len(cands) > 1:
        # 同名多份（整理出多套同名文件）：只有大小也唯一的那个才敢认
        if size > 0:
            exact = [p for p in cands if int(idx.get("files", {}).get(p) or 0) == size]
            if len(exact) == 1:
                return exact[0]
        return None
    if size > 0:
        same = list(idx.get("by_size", {}).get(size) or [])
        if len(same) == 1:
            return same[0]
    return None


async def _openlist_tree_refresh(root: str, wanted: Optional[set] = None) -> Dict[str, Any]:
    """重建一份索引并写进缓存（单飞入口，失败也缓存一个 ok=False 的空索引）。"""
    root = _tree_norm_root(root)
    idx: Dict[str, Any]
    try:
        token = await _openlist_token()
        idx = await asyncio.wait_for(
            _openlist_tree_build(token, root, wanted), timeout=_OPENLIST_TREE_TIMEOUT)
    except Exception as e:  # noqa: BLE001
        log.debug("递归索引构建失败(%s): %s", root, e)
        idx = {"root": root, "by_name": {}, "by_size": {}, "files": {},
               "dirs": 0, "ok": False, "complete": False, "ts": time.monotonic()}
    _OPENLIST_TREE[root] = idx
    _OPENLIST_TREE_INFLIGHT.pop(root, None)
    return idx


def _openlist_tree_spawn(root: str, wanted: Optional[set] = None) -> None:
    """后台重建索引；同根目录同时只跑一个（单飞）。"""
    root = _tree_norm_root(root)
    task = _OPENLIST_TREE_INFLIGHT.get(root)
    if task is not None and not task.done():
        return
    # 第 3 处 _swallow：同样换成统一登记表（single-flight + 取消静默）。
    # 旧写法里 except Exception 拦不住 CancelledError（BaseException 子类），
    # 关闭/重启时 asyncio 会打一整段「Exception in callback _swallow」。
    from core.task_registry import registry
    handle = registry.spawn("openlist-tree:" + str(root),
                            lambda: _openlist_tree_refresh(root, wanted),
                            label="OpenList 递归索引")
    if handle is not None:
        _OPENLIST_TREE_INFLIGHT[root] = handle.task


async def _openlist_tree_index(root: str, wanted: Optional[set] = None,
                              block: bool = False,
                              timeout: Optional[float] = None) -> Optional[Dict[str, Any]]:
    """拿根目录的递归索引。

    block=True  —— 等这一轮构建跑完（清理失效、取回这类「要真相」的调用方）；
    block=False —— 立刻返回手里最新的一份（哪怕过期），过期就丢后台刷新，
                   一次索引都没有时给 50ms 极短窗口，拿不到就转后台。
    """
    root = _tree_norm_root(root)
    idx = _OPENLIST_TREE.get(root)
    if idx is not None and (time.monotonic() - float(idx.get("ts") or 0.0)) < _OPENLIST_TREE_TTL:
        return idx
    if block:
        try:
            return await asyncio.wait_for(_openlist_tree_refresh(root, wanted),
                                          timeout=timeout or _OPENLIST_TREE_TIMEOUT)
        except Exception:  # noqa: BLE001
            return _OPENLIST_TREE.get(root)
    if idx is None:
        try:
            return await asyncio.wait_for(_openlist_tree_refresh(root, wanted), timeout=0.05)
        except Exception:  # noqa: BLE001
            _openlist_tree_spawn(root, wanted)
            return _OPENLIST_TREE.get(root)
    _openlist_tree_spawn(root, wanted)
    return idx


async def _openlist_stat(token: str, remote_path: str) -> Optional[Dict[str, Any]]:
    """探测远端文件元数据（含 size）。**明确不存在**或探测最终失败返回 None。

    与 _openlist_exists 的区别：必须拿到 **size**。历史事故：上传被取消后
    OneDrive 会留下 0 字节残片，只判「存在与否」会把它当成已归档，
    接着按 deleteLocal 删掉本地文件 —— 本地没了、云端是空壳，真实数据丢失。

    需要区分「不存在」和「探测失败」的调用方请直接用 _openlist_stat_ex；
    本函数只为兼容既有调用点保留（内部已带重试与兜底）。
    """
    status, size, raw = await _openlist_stat_ex(token, remote_path)
    if status == STAT_OK:
        return {"size": size, "raw": raw}
    if status == STAT_UNKNOWN and raw.get("auth"):
        raise _OpenListAuthErr()
    return None


async def _openlist_exists(token: str, remote_path: str) -> bool:
    """/api/fs/get 探测远端文件是否已存在（探测失败按不存在处理，交给上传层报错）。"""
    return (await _openlist_stat(token, remote_path)) is not None


class _OpenListAuthErr(Exception):
    """鉴权失效信号：worker/目录接口捕获后重登重试一次。"""


async def _openlist_put_once(token: str, job: Dict[str, Any]) -> None:
    """单次流式 PUT。成功返回；业务失败抛 RuntimeError；鉴权失败抛 _OpenListAuthErr。"""
    remote_path = str(job["remote_path"])
    size = int(job.get("size_bytes") or 0)
    headers = {
        "Authorization": token,
        "File-Path": quote(remote_path, safe=""),
        "Content-Type": "application/octet-stream",
        "Content-Length": str(size),
        "As-Task": "false",
    }
    sent = 0
    last_flush = 0.0

    async def gen():
        nonlocal sent, last_flush
        fh = await asyncio.to_thread(open, job["local_path"], "rb")
        try:
            while True:
                chunk = await asyncio.to_thread(fh.read, _UPLOAD_CHUNK)
                if not chunk:
                    break
                sent += len(chunk)
                job["progress"] = min(99, int(sent * 100 / max(size, 1)))
                now = time.monotonic()
                if now - last_flush >= 2.0:
                    last_flush = now
                    _archive_save()
                yield chunk
        finally:
            try:
                await asyncio.to_thread(fh.close)
            except Exception:  # noqa: BLE001
                pass

    resp = await _openlist_upload_client.put(
        "/api/fs/put", content=gen(), headers=headers)
    if resp.status_code == 401:
        raise _OpenListAuthErr()
    code, _, msg = _openlist_env(resp)
    if code in (401, 403):
        raise _OpenListAuthErr()
    if code != 200:
        raise RuntimeError(msg or f"OpenList 返回业务码 {code}")


def _openlist_direct_url(remote_path: str) -> str:
    """生成在 OpenList Web 界面中定位到该文件的 URL（与“浏览下载”页一致）。

    注意：这里保留**文件完整路径**。实测“浏览下载”页的 OpenList 按钮正是用它
    并成功定位到文件所在位置，故两页保持同一语义，不再另造“父目录”版本。
    """
    if not remote_path or remote_path == "—":
        return ""
    base = (_ARCHIVE_CONFIG.get("publicBaseUrl") or _OPENLIST.get("baseUrl") or OPENLIST_URL).rstrip("/")
    raw = str(remote_path or "").strip().replace("\\", "/")
    norm = posixpath.normpath("/" + raw).lstrip("/")
    if not norm or norm.startswith("..") or norm == ".":
        return ""
    clean_path = quote(norm, safe="/")
    return f"{base}/{clean_path}"


async def openlist_dirs(path: str = "/") -> Dict[str, Any]:
    """归档弹窗的目录选择器：逐级列出 OpenList 挂载的目录（多网盘浏览）。"""
    d = _archive_norm_dir(path)
    if d is None:
        return {"ok": False, "message": "非法路径"}
    try:
        token = await _openlist_token()
    except RuntimeError as e:
        return {"ok": False, "message": str(e)}
    try:
        code, content, msg = await _openlist_list_all(token, d)
        if code in (401, 403):
            token = await _openlist_relogin()
            code, content, msg = await _openlist_list_all(token, d)
        if code != 200:
            return {"ok": False, "message": msg or f"OpenList 返回业务码 {code}"}
        base = "" if d == "/" else d
        dirs = []
        for c in content:
            if c.get("is_dir"):
                name = str(c.get("name") or "")
                if name:
                    dirs.append({"name": name, "path": f"{base}/{name}"})
        return {"ok": True, "path": d, "dirs": dirs}
    except RuntimeError as e:
        return {"ok": False, "message": str(e)}
    except Exception as e:  # noqa: BLE001
        log.error("读取 OpenList 目录失败（%s）: %s", d, e)
        return {"ok": False, "message": "读取 OpenList 目录失败，请稍后重试"}


_ORIG_OPENLIST_DIRS = openlist_dirs
_OPENLIST_MOUNTS_CACHE: Dict[str, Any] = {"expire": 0.0, "value": None}


async def openlist_mounts() -> Dict[str, Any]:
    """列出 OpenList 根目录下的真实挂载网盘（云端归档页「网盘分类」的唯一数据源）。

    返回 {"ok": bool, "mounts": [name, ...], "message": str}。
    OpenList 未登录/不可达时 ok=False 且 mounts 为空，调用方应退化为
    仅按归档记录里真实出现过的网盘聚合，绝不回退到任何硬编码列表。
    """
    is_unmocked = (
        _openlist_client.__dict__.get("post") is None
        and openlist_dirs is _ORIG_OPENLIST_DIRS
    )
    now = time.monotonic()
    if is_unmocked and _OPENLIST_MOUNTS_CACHE["expire"] > now and _OPENLIST_MOUNTS_CACHE["value"]:
        return dict(_OPENLIST_MOUNTS_CACHE["value"])
    d = await openlist_dirs("/")
    if not d.get("ok"):
        return {"ok": False, "mounts": [], "message": str(d.get("message") or "")}
    mounts = [str(x.get("name") or "") for x in (d.get("dirs") or []) if x.get("name")]
    res = {"ok": True, "mounts": mounts, "message": ""}
    if is_unmocked and mounts:
        _OPENLIST_MOUNTS_CACHE["expire"] = now + 30.0
        _OPENLIST_MOUNTS_CACHE["value"] = res
    return res


async def openlist_stream_url(path: str = "") -> Any:
    """获取视频在线播放直链（OpenList 302直链/WebDAV直链）。"""
    if not path:
        return JSONResponse({"ok": False, "message": "缺少 path 参数"}, status_code=400)
    norm = posixpath.normpath("/" + str(path).strip().replace("\\", "/"))
    filename = posixpath.basename(norm)
    direct_url = _openlist_direct_url(norm)

    raw_url = ""
    try:
        token = await _openlist_token()
        async def _get_link(tok: str):
            return await _openlist_client.post(
                "/api/fs/link",
                json={"path": norm},
                headers={"Authorization": tok}
            )
        resp = await _get_link(token)
        code, data, _ = _openlist_env(resp)
        if resp.status_code == 401 or code in (401, 403):
            token = await _openlist_relogin()
            resp = await _get_link(token)
            code, data, _ = _openlist_env(resp)
        if code == 200 and isinstance(data, dict) and data.get("url"):
            raw_url = str(data["url"])
    except Exception as e:
        log.debug("获取 OpenList 视频串流直链失败，回退 Web 界面直达: %s", e)

    if not raw_url:
        raw_url = direct_url

    return {
        "ok": True,
        "url": raw_url,
        "directUrl": direct_url,
        "path": norm,
        "filename": filename,
    }


async def openlist_list_files(path: str = "/") -> Dict[str, Any]:
    """列出 OpenList 目录下的**文件**（含大小与修改时间），用于会话冷备列表。

    与 openlist_dirs 的区别：这里要的是文件而非子目录。
    返回 {"ok": bool, "files": [{name, path, size, modified}], "message": str}。
    OpenList 未登录/不可达时 ok=False，调用方必须退化为「仅本地快照」，
    绝不允许用任何硬编码列表冒充云端真实内容。
    """
    d = _archive_norm_dir(path)
    if d is None:
        return {"ok": False, "files": [], "message": "非法路径"}
    try:
        token = await _openlist_token()
    except RuntimeError as e:
        return {"ok": False, "files": [], "message": str(e)}
    try:
        code, content, msg = await _openlist_list_all(token, d)
        if code in (401, 403):
            token = await _openlist_relogin()
            code, content, msg = await _openlist_list_all(token, d)
        if code != 200:
            return {"ok": False, "files": [], "message": msg or f"OpenList 返回业务码 {code}"}
        base = "" if d == "/" else d
        files = []
        for c in content:
            if not isinstance(c, dict) or c.get("is_dir"):
                continue
            name = str(c.get("name") or "")
            if not name:
                continue
            files.append({
                "name": name,
                "path": f"{base}/{name}",
                "size": int(c.get("size") or 0),
                "modified": str(c.get("modified") or ""),
            })
        return {"ok": True, "files": files, "message": ""}
    except RuntimeError as e:
        return {"ok": False, "files": [], "message": str(e)}
    except Exception as e:  # noqa: BLE001
        log.error("读取 OpenList 文件列表失败（%s）: %s", d, e)
        return {"ok": False, "files": [], "message": "读取 OpenList 目录失败，请稍后重试"}


DRIVER_LABELS: Dict[str, str] = {
    "onedrive": "OneDrive",
    "wopan": "沃家云盘",
    "googledrive": "Google Drive",
    "google": "Google Drive",
    "quark": "夸克网盘",
    "115": "115网盘",
    "115 open": "115网盘",
    "115 cloud": "115网盘",
    "123pan": "123云盘",
    "aliyundrive": "阿里云盘",
    "aliyundriveopen": "阿里云盘",
    "baidunetdisk": "百度网盘",
    "lanzou": "蓝奏云",
    "local": "本地存储",
    "webdav": "WebDAV",
    "sftp": "SFTP",
    "ftp": "FTP",
    "smb": "SMB",
}

VIDEO_EXTS = {"mp4", "mkv", "mov", "avi", "webm", "flv", "m4v", "ts", "wmv", "rmvb"}

# OneDrive 等网盘的缩略图 URL 带 width=…/height=… 尺寸参数，默认值很小（如 220），
# 网格里被拉伸后模糊。统一改写成 800：实测 OneDrive thumb 带 width=800 时直接返回
# 800px 高清图。只动含 width= 的 URL（其它盘的 thumb 无此参数，保持原样）。
_THUMB_SIZE_RE = re.compile(r"([?&])(width|height)=\d+", re.IGNORECASE)


def _upgrade_thumb_url(thumb: str) -> str:
    """把缩略图 URL 里的 width=NN / height=NN 重写为 800（仅对含 width= 的 URL 生效）。"""
    t = str(thumb or "")
    if "width=" not in t.lower():
        return t
    return _THUMB_SIZE_RE.sub(lambda m: m.group(1) + m.group(2) + "=800", t)


def _openlist_thumb_base() -> str:
    """缩略图 URL 的回退基址：优先用户配置的对外域名，其次真实 OpenList 地址。"""
    return str(
        _ARCHIVE_CONFIG.get("publicBaseUrl")
        or _OPENLIST.get("baseUrl")
        or OPENLIST_URL
        or ""
    ).strip().rstrip("/")


def _join_thumb_base(base: str, path: str) -> str:
    """把 OpenList 返回的相对缩略图路径拼到基址上，保留基址自带的子路径。"""
    if not base:
        return path
    try:
        bp = urlsplit(base)
    except ValueError:
        return path
    prefix = (bp.path or "").rstrip("/")
    rel = "/" + str(path or "").lstrip("/")
    return urlunsplit((bp.scheme, bp.netloc, prefix + rel, "", ""))


def _is_internal_thumb_host(host: str) -> bool:
    """判断缩略图 URL 是否指向本机/内网地址；这类地址浏览器访问不到。"""
    h = str(host or "").strip("[]").lower()
    if not h:
        return False
    if h in ("localhost", "0.0.0.0", "::1"):
        return True
    if h.startswith("127.") or h.startswith("10.") or h.startswith("192.168."):
        return True
    if h.startswith("172."):
        try:
            second = int(h.split(".")[1])
            if 16 <= second <= 31:
                return True
        except (IndexError, ValueError):
            pass
    return False


def _openlist_thumb_allowed_hosts() -> set:
    """同源缩略图代理只允许回源到 OpenList 自己，避免被当成任意 URL 代理。"""
    hosts = set()
    for base in (_OPENLIST.get("baseUrl"), OPENLIST_URL):
        raw = str(base or "").strip()
        if not raw:
            continue
        try:
            host = (urlsplit(raw).hostname or "").lower()
        except ValueError:
            host = ""
        if host:
            hosts.add(host)
    return hosts


def _thumb_proxy_url(target: str) -> str:
    """把要由 bridge 中转的缩略图 URL 包成同源路径。"""
    return "/openlist/thumb?u=" + quote(str(target or ""), safe="")


def openlist_thumb_proxy_target(raw: str) -> str:
    """校验并解析 /openlist/thumb 的 u 参数；只允许 OpenList 自身地址。"""
    t = str(raw or "").strip()
    if not t or len(t) > 4096:
        return ""
    if t.startswith("/"):
        t = _join_thumb_base(_OPENLIST.get("baseUrl") or OPENLIST_URL, t)
    try:
        parts = urlsplit(t)
    except ValueError:
        return ""
    if parts.scheme not in ("http", "https"):
        return ""
    host = (parts.hostname or "").lower()
    if not host or host not in _openlist_thumb_allowed_hosts():
        return ""
    return t


async def openlist_fetch_thumb(url: str, timeout: float = 15.0) -> Tuple[int, bytes, str]:
    """经 bridge 从 OpenList 取缩略图字节；供 /openlist/thumb 同源代理使用。

    - 带上 OpenList token，兼容需要登录才能访问 /d 的部署；
    - 手动跟随重定向：OpenList 可能 302 到 OneDrive/Google 的签名地址，此时
      不能把 OpenList token 一起发出去，只在同主机重定向时保留 Authorization；
    - 部分 OpenList 版本本地存储缩略图 /d/ 返回 500、/sd/ 正常，失败时自动重试一次。
    """
    target = openlist_thumb_proxy_target(url)
    if not target:
        return 403, b"", ""
    client = httpx.AsyncClient(
        timeout=httpx.Timeout(timeout), follow_redirects=False, trust_env=False)
    headers = {}
    token = str(_OPENLIST.get("token") or "").strip()
    if token:
        headers["Authorization"] = token
    try:
        current = target
        resp = await client.get(current, headers=headers)
        for _ in range(3):
            if resp.status_code not in (301, 302, 303, 307, 308):
                break
            location = str(resp.headers.get("location") or "").strip()
            if not location:
                break
            nxt = urljoin(current, location)
            try:
                nxt_parts = urlsplit(nxt)
                target_parts = urlsplit(target)
                if nxt_parts.scheme not in ("http", "https"):
                    break
                same_origin = ((nxt_parts.scheme, nxt_parts.hostname, nxt_parts.port)
                               == (target_parts.scheme, target_parts.hostname, target_parts.port))
            except ValueError:
                break
            current = nxt
            resp = await client.get(current, headers=headers if same_origin else {})
        if resp.status_code != 200:
            alt = _thumb_sd_retry_url(target)
            if alt:
                resp = await client.get(alt, headers=headers)
        if resp.status_code != 200:
            return resp.status_code, b"", ""
        return 200, resp.content, str(resp.headers.get("content-type") or "image/jpeg")
    except Exception:
        return 502, b"", ""
    finally:
        await client.aclose()


def _thumb_sd_retry_url(target: str) -> str:
    """OpenList 本地存储缩略图 /d/ 偶发 500，同路径 /sd/ 通常可用；仅替换路径段。"""
    try:
        parts = urlsplit(target)
    except ValueError:
        return ""
    idx = parts.path.find("/d/")
    if idx < 0:
        return ""
    alt_path = parts.path[:idx] + "/sd/" + parts.path[idx + 3:]
    return urlunsplit((parts.scheme, parts.netloc, alt_path, parts.query, parts.fragment))


def _normalize_thumb_url(thumb: str) -> str:
    """把 OpenList 的 thumb 统一成浏览器能直接加载的 URL。

    OpenList 的本地存储驱动在未配置 site_url 时会把缩略图拼成 /d/...，
    浏览器会把它当作 bridge 自己的路径（404）；配置了 site_url 但用的是
    127.0.0.1/内网地址时，远端用户同样打不开。这里统一按
    _ARCHIVE_CONFIG.publicBaseUrl -> _OPENLIST.baseUrl -> OPENLIST_URL
    的顺序补全；没有 publicBaseUrl 时走 bridge 的 /openlist/thumb 同源代理，
    这样即使 OpenList 只监听 127.0.0.1，远端浏览器也能看到图。
    外部 OneDrive/Google 等绝对 URL 原样保留。
    """
    t = _upgrade_thumb_url(str(thumb or "").strip())
    if not t:
        return ""
    if t.startswith("//"):
        t = "https:" + t
    low = t.lower()
    if low.startswith("data:image/") or low.startswith("blob:"):
        return t
    if t.startswith("/openlist/thumb?"):
        return t
    public = str(_ARCHIVE_CONFIG.get("publicBaseUrl") or "").strip().rstrip("/")
    if t.startswith("/"):
        full = _join_thumb_base(_openlist_thumb_base(), t)
        return full if public else _thumb_proxy_url(full)
    if not low.startswith(("http://", "https://")):
        return ""
    try:
        parts = urlsplit(t)
    except ValueError:
        return t
    host = (parts.hostname or "").lower()
    if _is_internal_thumb_host(host) or host in _openlist_thumb_allowed_hosts():
        if public:
            base = urlsplit(public)
            prefix = (base.path or "").rstrip("/")
            return urlunsplit((base.scheme, base.netloc,
                               prefix + "/" + parts.path.lstrip("/"),
                               parts.query, parts.fragment))
        return _thumb_proxy_url(t)
    return t


def get_driver_label(driver_or_name: str) -> str:
    if not driver_or_name:
        return ""
    key = str(driver_or_name).strip().lower()
    return DRIVER_LABELS.get(key) or DRIVER_LABELS.get(key.replace(" ", "")) or str(driver_or_name).strip()


async def openlist_storages() -> List[Dict[str, Any]]:
    """获取 OpenList 挂载的存储列表（优先查 /api/admin/storage/list，降级到 openlist_mounts）。"""
    storages = []
    try:
        token = await _openlist_token()
        resp = await _openlist_client.get(
            "/api/admin/storage/list",
            headers={"Authorization": token}
        )
        code, data, _ = _openlist_env(resp)
        if resp.status_code == 401 or code in (401, 403):
            token = await _openlist_relogin()
            resp = await _openlist_client.get(
                "/api/admin/storage/list",
                headers={"Authorization": token}
            )
            code, data, _ = _openlist_env(resp)
        if code == 200 and isinstance(data, dict):
            for s in (data.get("content") or []):
                m_path = str(s.get("mount_path") or "")
                if not m_path.startswith("/"):
                    m_path = "/" + m_path
                clean_path = posixpath.normpath(m_path)
                m_name = clean_path.strip("/").split("/")[0] if clean_path.strip("/") else clean_path
                driver = str(s.get("driver") or "")
                status = str(s.get("status") or "work")
                remark = str(s.get("remark") or "")
                display = get_driver_label(driver) or get_driver_label(m_name) or m_name
                storages.append({
                    "mount_path": clean_path,
                    "name": m_name,
                    "driver": driver or m_name,
                    "display_name": display,
                    "status": status,
                    "status_label": "正常在线" if status == "work" else status,
                    "remark": remark,
                    "capacity_str": "就绪",
                    "openlist_url": _openlist_direct_url(clean_path),
                })
    except Exception as e:
        log.debug("读取 OpenList admin/storage/list 失败: %s", e)

    if not storages:
        m_res = await openlist_mounts()
        for m in (m_res.get("mounts") or []):
            clean_m = str(m or "").strip().lstrip("/")
            if not clean_m:
                continue
            display = get_driver_label(clean_m) or clean_m
            storages.append({
                "mount_path": f"/{clean_m}",
                "name": clean_m,
                "driver": clean_m.capitalize(),
                "display_name": display,
                "status": "work",
                "status_label": "正常在线",
                "remark": "",
                "capacity_str": "就绪",
                "openlist_url": _openlist_direct_url(f"/{clean_m}"),
            })
    return storages


def _openlist_mtime_epoch(raw: str) -> float:
    """OpenList 的 modified/created 字符串 → epoch 秒（排序用）。

    实测 OpenList 可能返回这些形态，必须都吃得住，解析不出来就返回 0：
      "2026-08-20T15:30:12+08:00"   RFC3339 带时区
      "2026-08-20T15:30:12Z"        UTC
      "2026-08-20 15:30:12"         裸本地时间
      "2026-08-20"                  只有日期
      "" / "0001-01-01T00:00:00Z"   未提供（Go 零值）

    为什么不在前端排：字符串比较在缺秒/缺时间时会给出错误顺序，
    而时区不归一时 UTC 与本地时间混排同样错乱。统一在服务端转成
    数值下发，前端只比大小。
    """
    s = str(raw or "").strip()
    if not s:
        return 0.0
    # Go 的零值时间代表「未提供」，当成 0 而不是 1970 之前的一个真实时刻
    if s.startswith("0001-01-01"):
        return 0.0
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    # fromisoformat 覆盖 "2026-08-20T15:30:12+08:00" / "2026-08-20 15:30:12"
    # / "2026-08-20T15:30" / "2026-08-20" 全部形态（3.11+ 连 "Z" 都直接认，
    # 上面那步替换是给 3.10 及更早兜底）。
    try:
        return float(_dt_cls.fromisoformat(s).timestamp())
    except Exception:  # noqa: BLE001
        pass
    # 非 ISO 的兜底：只有年-月-日的带斜杠写法等
    for fmt in ("%Y/%m/%d %H:%M:%S", "%Y/%m/%d %H:%M", "%Y/%m/%d"):
        try:
            return float(time.mktime(time.strptime(s, fmt)))
        except ValueError:
            continue
    log.debug("无法解析的修改时间，按 0 排序: %r", raw)
    return 0.0


async def openlist_fs_list_all(path: str = "/", refresh: bool = False) -> Dict[str, Any]:
    norm_path = posixpath.normpath("/" + str(path or "").strip().replace("\\", "/").lstrip("/"))
    if not norm_path or norm_path == ".":
        norm_path = "/"

    breadcrumbs = [{"name": "全部网盘", "path": "/", "is_last": norm_path == "/"}]
    if norm_path != "/":
        parts = [p for p in norm_path.strip("/").split("/") if p]
        curr = ""
        for i, p in enumerate(parts):
            curr += "/" + p
            breadcrumbs.append({
                "name": p,
                "path": curr,
                "is_last": (i == len(parts) - 1)
            })

    parent_path = "/"
    if norm_path != "/":
        parent_path = posixpath.dirname(norm_path)
        if not parent_path:
            parent_path = "/"

    try:
        token = await _openlist_token()
    except Exception as e:
        return {
            "ok": False,
            "path": norm_path,
            "parent_path": parent_path,
            "breadcrumbs": breadcrumbs,
            "entries": [],
            "dirs_count": 0,
            "files_count": 0,
            "total_size": 0,
            "total_size_human": "—",
            "message": str(e),
            "openlist_ready": False,
        }

    async def _list_call(tok: str):
        return await _openlist_client.post(
            "/api/fs/list",
            json={"path": norm_path, "password": "", "page": 1, "per_page": 0, "refresh": bool(refresh)},
            headers={"Authorization": tok}
        )

    try:
        resp = await _list_call(token)
        code, data, msg = _openlist_env(resp)
        if resp.status_code == 401 or code in (401, 403):
            token = await _openlist_relogin()
            resp = await _list_call(token)
            code, data, msg = _openlist_env(resp)
        if code != 200:
            return {
                "ok": False,
                "path": norm_path,
                "parent_path": parent_path,
                "breadcrumbs": breadcrumbs,
                "entries": [],
                "dirs_count": 0,
                "files_count": 0,
                "total_size": 0,
                "total_size_human": "—",
                "message": msg or f"OpenList 返回错误码 {code}",
                "openlist_ready": True,
            }

        content = data.get("content") or []
        dirs = []
        files = []
        total_size = 0

        top_drive = norm_path.strip("/").split("/")[0] if norm_path != "/" else ""
        top_drive_label = get_driver_label(top_drive) if top_drive else ""

        for item in content:
            if not isinstance(item, dict):
                continue
            name = str(item.get("name") or "")
            if not name:
                continue
            is_dir = bool(item.get("is_dir"))
            size = int(item.get("size") or 0)
            item_path = posixpath.join(norm_path, name)
            item_thumb = _normalize_thumb_url(str(item.get("thumb") or ""))
            item_type = int(item.get("type") or (1 if is_dir else 0))
            ext = name.rsplit(".", 1)[-1].lower() if "." in name else ""
            is_video = (item_type == 2) or (ext in VIDEO_EXTS)

            item_drive = top_drive or (name if norm_path == "/" else "")
            item_drive_label = top_drive_label or get_driver_label(item_drive)

            # 修改时间同时给出「人看的字符串」和「机器排序用的 epoch 秒」。
            # 前端按大小/时间排序必须用数值：直接比较 "2026-08-20 15:30" 这种
            # 字符串在缺秒、缺时间（OpenList 有时只给日期）时排序结果是错的，
            # 而解析失败时统一退化为 0（排到最后）也比乱序好。
            _raw_modified = str(item.get("modified") or item.get("created") or "")
            entry = {
                "name": name,
                "path": item_path,
                "is_dir": is_dir,
                "size": size,
                "size_human": "—" if is_dir else _fmt_size(size),
                "modified": _raw_modified[:19].replace("T", " "),
                "mtime": _openlist_mtime_epoch(_raw_modified),
                "thumb": item_thumb,
                "type": item_type,
                "is_video": is_video,
                "ext": ext.upper() if ext else ("DIR" if is_dir else "FILE"),
                "drive": item_drive,
                "drive_label": item_drive_label,
                "openlist_url": _openlist_direct_url(item_path),
            }
            if is_dir:
                dirs.append(entry)
            else:
                files.append(entry)
                total_size += size

        dirs.sort(key=lambda x: x["name"].lower())
        files.sort(key=lambda x: x["name"].lower())
        entries = dirs + files

        return {
            "ok": True,
            "path": norm_path,
            "parent_path": parent_path,
            "breadcrumbs": breadcrumbs,
            "entries": entries,
            "dirs_count": len(dirs),
            "files_count": len(files),
            "total_size": total_size,
            "total_size_human": _fmt_size(total_size),
            "write": bool(data.get("write", True)),
            "message": "",
            "openlist_ready": True,
        }
    except Exception as e:
        log.error("列出 OpenList 文件异常: %s", e)
        return {
            "ok": False,
            "path": norm_path,
            "parent_path": parent_path,
            "breadcrumbs": breadcrumbs,
            "entries": [],
            "dirs_count": 0,
            "files_count": 0,
            "total_size": 0,
            "total_size_human": "—",
            "message": f"连接 OpenList 失败: {e}",
            "openlist_ready": False,
        }


async def _openlist_tasks_undone(kind: str = "copy") -> List[Dict[str, Any]]:
    """获取 OpenList 正在进行的后台任务列表（copy / move 等）。"""
    try:
        token = await _openlist_token()
    except Exception:
        return []
    url = f"/api/admin/task/{kind}/undone"
    try:
        resp = await _openlist_client.get(url, headers={"Authorization": token})
        if resp.status_code == 404:
            resp = await _openlist_client.get(f"/api/task/{kind}/undone", headers={"Authorization": token})
        code, data, _ = _openlist_env(resp)
        if code == 200 and isinstance(data, list):
            return data
    except Exception as e:
        log.debug("获取 OpenList %s 任务失败: %s", kind, e)
    return []


async def _openlist_tasks_done(kind: str = "copy") -> List[Dict[str, Any]]:
    """获取 OpenList 已完成的任务列表（copy / move 等）。"""
    try:
        token = await _openlist_token()
    except Exception:
        return []
    url = f"/api/admin/task/{kind}/done"
    try:
        resp = await _openlist_client.get(url, headers={"Authorization": token})
        if resp.status_code == 404:
            resp = await _openlist_client.get(f"/api/task/{kind}/done", headers={"Authorization": token})
        code, data, _ = _openlist_env(resp)
        if code == 200 and isinstance(data, list):
            return data
    except Exception as e:
        log.debug("获取 OpenList 已完成 %s 任务失败: %s", kind, e)
    return []


async def openlist_get_cloud_tasks() -> Dict[str, Any]:
    """汇总当前正在执行的跨网盘复制与移动任务（融合 OpenList 实时任务与本地追踪器）。"""
    copy_tasks = await _openlist_tasks_undone("copy")
    move_tasks = await _openlist_tasks_undone("move")
    active_local = [t for t in _CLOUD_TRANSFER_TASKS.values() if t.get("state") == "running"]
    return {
        "ok": True,
        "copy": copy_tasks,
        "move": move_tasks,
        "active_local": active_local,
        "total": len(copy_tasks) + len(move_tasks) + len(active_local),
    }


async def _track_cloud_task(action: str, src_dir: str, dst_dir: str, names: List[str]) -> None:
    """后台轮询 OpenList 任务队列，并在开始、完成或失败时向 Telegram Bot 派发通知。"""
    task_id = f"transfer_{int(time.time()*1000)}_{action}"
    task_record = {
        "id": task_id,
        "action": action,
        "src_dir": src_dir,
        "dst_dir": dst_dir,
        "names": names,
        "progress": 0.0,
        "state": "running",
        "started_at": time.time(),
        "updated_at": time.time(),
        "error": "",
    }
    _CLOUD_TRANSFER_TASKS[task_id] = task_record

    # 派发开始通知
    try:
        from services.notification_service import notify_cloud_transfer_start
        notify_cloud_transfer_start(action, src_dir, dst_dir, names)
    except Exception as e:
        log.debug("派发跨盘传输开始通知异常: %s", e)

    start_time = time.time()
    max_wait = 3600  # 1小时最长保护
    poll_interval = 1.5
    matched_openlist_task_id = None
    seen_running = False

    while (time.time() - start_time) < max_wait:
        await asyncio.sleep(poll_interval)
        try:
            undone = await _openlist_tasks_undone(action)
            found = None
            for t in undone:
                t_name = str(t.get("name") or "")
                for fname in names:
                    if fname in t_name or (matched_openlist_task_id and t.get("id") == matched_openlist_task_id):
                        found = t
                        matched_openlist_task_id = t.get("id")
                        break
                if found:
                    break

            if found:
                seen_running = True
                pct = float(found.get("progress") or 0.0)
                task_record["progress"] = pct
                task_record["updated_at"] = time.time()
                if pct >= 100.0:
                    break
            else:
                done_list = await _openlist_tasks_done(action)
                done_task = None
                for t in done_list:
                    t_name = str(t.get("name") or "")
                    for fname in names:
                        if fname in t_name or (matched_openlist_task_id and t.get("id") == matched_openlist_task_id):
                            done_task = t
                            break
                    if done_task:
                        break
                if done_task:
                    state = int(done_task.get("state") or 2)
                    err = str(done_task.get("error") or "")
                    if state == 2 or not err:
                        task_record["progress"] = 100.0
                        task_record["state"] = "succeeded"
                        break
                    else:
                        task_record["state"] = "failed"
                        task_record["error"] = err
                        break
                elif seen_running:
                    task_record["progress"] = 100.0
                    task_record["state"] = "succeeded"
                    break
                else:
                    if (time.time() - start_time) >= 6.0:
                        task_record["progress"] = 100.0
                        task_record["state"] = "succeeded"
                        break
        except Exception as e:
            log.debug("轮询 OpenList 传输任务异常: %s", e)

    elapsed = max(1, int(time.time() - start_time))
    task_record["elapsed"] = elapsed
    task_record["updated_at"] = time.time()

    # 派发完成或失败通知
    try:
        from services.notification_service import (
            notify_cloud_transfer_completed,
            notify_cloud_transfer_failed,
        )
        if task_record.get("state") == "failed":
            notify_cloud_transfer_failed(action, src_dir, dst_dir, names, task_record.get("error") or "任务执行失败")
        else:
            task_record["state"] = "succeeded"
            task_record["progress"] = 100.0
            notify_cloud_transfer_completed(action, src_dir, dst_dir, names, elapsed)
    except Exception as e:
        log.debug("派发跨盘传输结束通知异常: %s", e)

    # 内存留存 120 秒供前端展示 100% 完成
    await asyncio.sleep(120.0)
    _CLOUD_TRANSFER_TASKS.pop(task_id, None)


async def _openlist_fs_copy(src_dir: str, dst_dir: str, names: List[str]) -> Dict[str, Any]:
    """调用 OpenList /api/fs/copy 进行跨目录/跨网盘文件复制。

    OpenList 规范：POST /api/fs/copy {"src_dir": "...", "dst_dir": "...", "names": ["..."]}
    返回 {"ok": bool, "code": int, "data": Any, "message": str}。
    """
    s_dir = posixpath.normpath("/" + str(src_dir or "").strip().replace("\\", "/").lstrip("/"))
    d_dir = posixpath.normpath("/" + str(dst_dir or "").strip().replace("\\", "/").lstrip("/"))
    clean_names = [str(n).strip() for n in (names or []) if str(n).strip()]
    if not clean_names:
        return {"ok": False, "code": 400, "message": "缺少要复制的文件名"}
    if s_dir == d_dir:
        return {"ok": False, "code": 400, "message": "源目录与目标目录相同，无需复制"}
    try:
        token = await _openlist_token()
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "code": 502, "message": f"OpenList 未就绪: {e}"}

    async def _copy_once(tok: str):
        return await _openlist_client.post(
            "/api/fs/copy",
            json={"src_dir": s_dir, "dst_dir": d_dir, "names": clean_names},
            headers={"Authorization": tok},
        )

    try:
        resp = await _copy_once(token)
        code, data, msg = _openlist_env(resp)
        if resp.status_code == 401 or code in (401, 403):
            token = await _openlist_relogin()
            resp = await _copy_once(token)
            code, data, msg = _openlist_env(resp)
        if resp.status_code != 200 or code != 200:
            return {"ok": False, "code": code, "message": msg or f"OpenList 返回业务码 {code}"}

        # 启动后台异步任务追踪与 Bot 通知
        trk_task = asyncio.create_task(_track_cloud_task("copy", s_dir, d_dir, clean_names))
        _TRANSFER_TRACKER_TASKS.add(trk_task)
        trk_task.add_done_callback(_TRANSFER_TRACKER_TASKS.discard)

        return {"ok": True, "code": 200, "data": data, "message": msg or "复制任务已提交"}
    except Exception as e:  # noqa: BLE001
        log.error("OpenList fs/copy 异常 (%s -> %s, %s): %s", s_dir, d_dir, clean_names, e)
        return {"ok": False, "code": 500, "message": f"复制失败: {e}"}


async def _openlist_fs_move(src_dir: str, dst_dir: str, names: List[str]) -> Dict[str, Any]:
    """调用 OpenList /api/fs/move 进行跨目录/跨网盘文件移动。

    OpenList 规范：POST /api/fs/move {"src_dir": "...", "dst_dir": "...", "names": ["..."]}
    返回 {"ok": bool, "code": int, "data": Any, "message": str}。
    """
    s_dir = posixpath.normpath("/" + str(src_dir or "").strip().replace("\\", "/").lstrip("/"))
    d_dir = posixpath.normpath("/" + str(dst_dir or "").strip().replace("\\", "/").lstrip("/"))
    clean_names = [str(n).strip() for n in (names or []) if str(n).strip()]
    if not clean_names:
        return {"ok": False, "code": 400, "message": "缺少要移动的文件名"}
    if s_dir == d_dir:
        return {"ok": False, "code": 400, "message": "源目录与目标目录相同，无需移动"}
    try:
        token = await _openlist_token()
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "code": 502, "message": f"OpenList 未就绪: {e}"}

    async def _move_once(tok: str):
        return await _openlist_client.post(
            "/api/fs/move",
            json={"src_dir": s_dir, "dst_dir": d_dir, "names": clean_names},
            headers={"Authorization": tok},
        )

    try:
        resp = await _move_once(token)
        code, data, msg = _openlist_env(resp)
        if resp.status_code == 401 or code in (401, 403):
            token = await _openlist_relogin()
            resp = await _move_once(token)
            code, data, msg = _openlist_env(resp)
        if resp.status_code != 200 or code != 200:
            return {"ok": False, "code": code, "message": msg or f"OpenList 返回业务码 {code}"}

        # 启动后台异步任务追踪与 Bot 通知
        trk_task = asyncio.create_task(_track_cloud_task("move", s_dir, d_dir, clean_names))
        _TRANSFER_TRACKER_TASKS.add(trk_task)
        trk_task.add_done_callback(_TRANSFER_TRACKER_TASKS.discard)

        return {"ok": True, "code": 200, "data": data, "message": msg or "移动任务已提交"}
    except Exception as e:  # noqa: BLE001
        log.error("OpenList fs/move 异常 (%s -> %s, %s): %s", s_dir, d_dir, clean_names, e)
        return {"ok": False, "code": 500, "message": f"移动失败: {e}"}





async def _openlist_fs_remove(dir_path: str, names: List[str]) -> Dict[str, Any]:
    """调用 OpenList /api/fs/remove 批量删除同一目录下的多个文件/目录。

    OpenList 规范：POST /api/fs/remove {"dir": "...", "names": ["..."]}。
    一次请求删多个名字 —— 逐个发请求在「勾选 50 个文件」时会打到反代限流，
    而且失败一半时用户根本不知道哪几个没删掉。

    返回 {"ok", "code", "message", "deleted": [...], "failed": [...]}，
    逐项成败都要能报出来：批量删除不能只说「成功」而不说删了几个。
    """
    d_dir = posixpath.normpath("/" + str(dir_path or "").strip().replace("\\", "/").lstrip("/"))
    clean_names = [posixpath.basename(str(n).strip()) for n in (names or []) if str(n).strip()]
    clean_names = [n for n in clean_names if n and n not in (".", "..")]
    if not clean_names:
        return {"ok": False, "code": 400, "message": "缺少要删除的文件名"}
    try:
        token = await _openlist_token()
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "code": 502, "message": f"OpenList 未就绪: {e}"}

    async def _remove_once(tok: str):
        # 必须显式放宽超时：_openlist_client 默认只有 10 秒，而 OneDrive 侧的
        # fs/remove 是**同步**执行（要真的把文件从云盘删掉），实测单个空目录
        # 就要 9~16 秒，删几十个文件更久。用默认超时会稳定抛 ReadTimeout，
        # 异常 message 还是空字符串 → 用户只看到「删除失败: 」一个冒号。
        return await _openlist_client.post(
            "/api/fs/remove",
            json={"dir": d_dir, "names": clean_names},
            headers={"Authorization": tok},
            timeout=_OPENLIST_REMOVE_TIMEOUT,
        )

    try:
        resp = await _remove_once(token)
        code, data, msg = _openlist_env(resp)
        if resp.status_code == 401 or code in (401, 403):
            token = await _openlist_relogin()
            resp = await _remove_once(token)
            code, data, msg = _openlist_env(resp)
        # 「不存在」不算失败：用户可能刚在别处删过，报错只会制造噪音
        missing = ("not found" in (msg or "").lower()
                   or "no such file" in (msg or "").lower()
                   or "object not found" in (msg or "").lower())
        if resp.status_code != 200 or (code != 200 and not missing):
            return {"ok": False, "code": code,
                    "message": msg or f"OpenList 返回业务码 {code}",
                    "deleted": [], "failed": list(clean_names)}
        return {"ok": True, "code": 200 if code == 200 else code,
                "message": msg or f"已删除 {len(clean_names)} 项",
                "deleted": list(clean_names), "failed": []}
    except Exception as e:  # noqa: BLE001
        log.error("OpenList fs/remove 异常 (%s, %s): %s", d_dir, clean_names, e)
        # httpx 的超时异常 str() 是空的，直接 f"删除失败: {e}" 会变成
        # 「删除失败: 」—— 用户完全看不出发生了什么。这里显式区分。
        if isinstance(e, _httpx.TimeoutException):
            return {"ok": False, "code": 504,
                    "message": (f"删除请求超时（{int(_OPENLIST_REMOVE_TIMEOUT)} 秒）："
                                f"云盘侧仍在处理，请刷新页面确认结果，"
                                f"不要立即重复删除"),
                    "deleted": [], "failed": list(clean_names)}
        return {"ok": False, "code": 500,
                "message": f"删除失败：{type(e).__name__}: {e}",
                "deleted": [], "failed": list(clean_names)}





async def openlist_download_to_file(remote_path: str, local_path: str, max_bytes: int = 0) -> Tuple[bool, str]:
    """把 OpenList 上的文件流式下载到本地（云端冷备取回还原时使用）。

    实现要点（线上实测结论）：
    - 必须先用 /api/fs/link 取真实直链；OpenList 的 /d/、/p/ 代理路径对
      API token 不认（返回 401 HTML），不能作为下载通道。
    - 直链是 OneDrive 临时地址，需要 follow_redirects=True 且读超时放宽到小时级。
    返回 (ok, message)。
    """
    if not remote_path or not remote_path.startswith("/"):
        return False, "非法远端路径"
    try:
        token = await _openlist_token()
    except RuntimeError as e:
        return False, str(e)
    try:
        resp = await _openlist_client.post(
            "/api/fs/link", json={"path": remote_path}, headers={"Authorization": token})
        code, data, msg = _openlist_env(resp)
        if resp.status_code == 401 or code in (401, 403):
            token = await _openlist_relogin()
            resp = await _openlist_client.post(
                "/api/fs/link", json={"path": remote_path}, headers={"Authorization": token})
            code, data, msg = _openlist_env(resp)
        if code != 200:
            return False, msg or f"获取云端直链失败（业务码 {code}）"
        url = str((data or {}).get("url") or "")
        if not url:
            return False, "云端未返回可用下载直链"

        timeout = httpx.Timeout(connect=15.0, read=3600.0, write=3600.0, pool=15.0)
        written = 0
        os.makedirs(os.path.dirname(local_path), exist_ok=True)
        try:
            async with httpx.AsyncClient(follow_redirects=True, timeout=timeout) as c:
                async with c.stream("GET", url) as r:
                    if r.status_code >= 400:
                        return False, f"云端下载返回 HTTP {r.status_code}"
                    fd = os.open(local_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
                    with os.fdopen(fd, "wb") as f:
                        async for chunk in r.aiter_bytes(1 << 20):
                            if not chunk:
                                continue
                            written += len(chunk)
                            if max_bytes and written > max_bytes:
                                return False, f"云端文件超过允许大小上限（>{max_bytes} 字节），已中止"
                            await asyncio.to_thread(f.write, chunk)
        except Exception:
            # 中途断流不得留下半截文件冒充完整备份包
            try:
                os.remove(local_path)
            except OSError:
                pass
            raise
        if written == 0:
            try:
                os.remove(local_path)
            except OSError:
                pass
            return False, "云端下载得到 0 字节内容"
        return True, f"已下载 {written} 字节"
    except Exception as e:  # noqa: BLE001
        log.warning("从 OpenList 下载文件失败（%s）: %s", remote_path, e)
        return False, f"云端下载失败: {e}"
