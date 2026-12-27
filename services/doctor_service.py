# -*- coding: utf-8 -*-
"""
services/doctor_service.py — System Doctor 全链路健康检查与依赖自检探针服务
========================================================================
五大并发探针（Java 后端、TDLib 会话、OpenList 网盘、本地存储水位、磁力/种子引擎），2.5s 单项超时隔离，SLA < 3.0s。
"""
import os
import time
import shutil
import asyncio
import httpx
from typing import Any, Dict
from core.config import BASE_DIR, _mask_secret, _fmt_size
from core import paths   # _doctor_probe_local_storage 用 paths.cache()/paths.root()（漏导入会让探针误报 NameError → 显示成只读/磁盘满）
from core.state import _OPENLIST, _is_flood_wait_active
from core.backend import BACKEND
from services.openlist_service import _openlist_ready, openlist_dirs

# 单个探针的总时间预算（秒）。四大探针并发执行，整个 doctor 的 SLA 是 < 3.0s，
# 因此每个探针内部的多步串联调用必须共享同一预算，不能各自独立设置超时叠加。
# （曾因 OpenList 探针 2.5s + 2.5s 串行、TDLib 探针 2.5s + 1.0s 串行而击穿 SLA。）
_DOCTOR_PROBE_BUDGET = 2.5


def _doctor_hint_rqbit() -> str:
    """rqbit 排查建议按运行环境自适应（pm-010 批次 3 提前落地一小块）。

    容器里（NAS 群晖/飞牛）没有 systemctl，照抄 VPS 的提示会给出用户敲不动的命令。
    判定只看 .dockerenv / 容器内环境变量，不认发行版、不认厂商。
    """
    if os.path.exists("/.dockerenv") or os.environ.get("container"):
        return "请检查 rqbit 容器是否运行（docker compose restart rqbit），或 :3030 是否被改动"
    return "请检查 rqbit 服务是否运行（systemctl status rqbit），或 :3030 端口是否被改动"


def _doctor_hint_restart(unit: str) -> str:
    """同上：服务重启建议在容器内换成 compose 命令。"""
    if os.path.exists("/.dockerenv") or os.environ.get("container"):
        return "docker compose restart " + unit
    return "systemctl restart " + unit


async def _doctor_probe_java_backend() -> Dict[str, Any]:
    start = time.perf_counter()
    try:
        data = await asyncio.wait_for(BACKEND.auth_session(), timeout=2.5)
        lat = round((time.perf_counter() - start) * 1000, 1)
        auth = bool(data.get("authenticated")) if isinstance(data, dict) else False
        is_ok = bool(data) and auth
        return {
            "name": "Java 后端核心 (tg-files-api)",
            "status": "healthy" if is_ok else ("warning" if data else "critical"),
            "latencyMs": lat,
            "message": "服务在线，会话认证有效" if is_ok else ("服务在线，但会话未登录" if data else "服务响应异常"),
            "recommendation": "" if is_ok else "请检查 Java Vert.x 核心服务会话凭据",
            "details": {
                "endpoint": "http://backend-service:8123",
                "authenticated": auth,
                "version": "0.4.0",
            }
        }
    except Exception as e:
        lat = round((time.perf_counter() - start) * 1000, 1)
        return {
            "name": "Java 后端核心 (tg-files-api)",
            "status": "critical",
            "latencyMs": lat,
            "message": f"连接失败（{e.__class__.__name__}）",
            "recommendation": "Java 后端不可达，请检查 Docker 或守护进程是否运行在 :8123 端口",
            "details": {
                "endpoint": "http://backend-service:8123",
                "authenticated": False,
            }
        }


async def _doctor_probe_tdlib() -> Dict[str, Any]:
    """TDLib 客户端会话探针（双信号裁决）。

    历史缺陷（用户反馈「TDLib 会话一直异常」）：旧逻辑主探针
    getAuthorizationState 一旦抛非超时异常（后端 502/连接拒绝等 HTTP 层
    失败）就立即 raise 判 critical，哪怕 Telegram 会话实际在跑——
    只要 Java 后端那个端点抖动就一票否决，账号列表兜底形同虚设。

    现在改为双信号：
    1. 主探针 getAuthorizationState → READY 即 healthy；
    2. 传输层/HTTP 层失败（HTTPStatusError/TransportError/超时）不再
       判死，退回 list_telegrams 的 authorized 兜底二次确认；
    3. 两路信号都拿不到授权确认才判 critical，且报错带上 HTTP 状态码。
    TDLib 业务层 error 对象（如 Unauthorized）不属于传输故障，
    仍按登录未完成处理，交由账号列表裁决。
    """
    start = time.perf_counter()
    try:
        is_fw = _is_flood_wait_active()
        is_ready = False
        acc_name = "default"
        acc_count = 1
        td_err_msg = ""

        # 主探针：probe_authorization_state()
        # 与兜底探针共享同一时间预算，避免 2.5s + 1.0s 串行叠加击穿 3.0s SLA。
        td_deadline = time.perf_counter() + _DOCTOR_PROBE_BUDGET
        try:
            td_budget = max(0.05, td_deadline - time.perf_counter())
            td_res = await asyncio.wait_for(BACKEND.probe_authorization_state(), timeout=td_budget)
            if isinstance(td_res, dict):
                state_type = str(td_res.get("@type") or td_res.get("constructor") or "")
                if state_type in ("authorizationStateReady", "READY", "-1834871737"):
                    is_ready = True
                elif state_type == "error":
                    td_err_msg = str(td_res.get("message") or "TDLib 返回错误")
        except Exception as e:
            if isinstance(e, (asyncio.TimeoutError, TimeoutError)):
                td_err_msg = "TDLib 探针超时（2.5s）"
            elif isinstance(e, (httpx.HTTPStatusError, httpx.TransportError)):
                status = getattr(getattr(e, "response", None), "status_code", None)
                td_err_msg = f"HTTP {status}" if status else e.__class__.__name__
            else:
                # 未知异常维持旧行为：向上抛，走 critical 兜底
                raise

        # 兜底信号：账号列表授权状态（仅使用主探针剩余预算）
        try:
            fb_budget = max(0.05, td_deadline - time.perf_counter())
            telegrams = await asyncio.wait_for(BACKEND.list_telegrams(), timeout=fb_budget)
            if isinstance(telegrams, list) and telegrams:
                acc_count = len(telegrams)
                for t in telegrams:
                    if isinstance(t, dict) and (t.get("authorized") is True or t.get("lastAuthorizationState") is None):
                        acc_name = str(t.get("phone") or t.get("telegramId") or "default")
                        is_ready = True
                        break
        except Exception:
            pass

        lat = round((time.perf_counter() - start) * 1000, 1)
        if is_fw:
            status = "warning"
            msg = "Telegram 账号处于限流冷却中（风控保护）"
            rec = "风控冷却中，倒计时结束后将自动续跑"
        elif is_ready:
            status = "healthy"
            msg = "Telegram 会话已就绪且已授权"
            rec = ""
        elif td_err_msg:
            # 主探针失败且账号列表也未能确认授权 → 才判 critical
            status = "critical"
            msg = f"TDLib 探针失败（{td_err_msg}），账号列表亦未确认授权"
            rec = "请检查 Telegram 服务端 (8123) 与 TDLib 客户端运行状态"
        else:
            status = "warning"
            msg = "Telegram 登录未完成" if acc_count > 0 else "未绑定任何 Telegram 账号"
            rec = "请前往控制台进行 TG 账号登录向导"
        return {
            "name": "TDLib 客户端会话",
            "status": status,
            "latencyMs": lat,
            "message": msg,
            "recommendation": rec,
            "details": {
                "activeAccount": _mask_secret(acc_name),
                "accountCount": acc_count,
                "isFloodWait": is_fw,
            }
        }

    except Exception as e:
        lat = round((time.perf_counter() - start) * 1000, 1)
        return {
            "name": "TDLib 客户端会话",
            "status": "critical",
            "latencyMs": lat,
            "message": f"TDLib 探针异常（{e.__class__.__name__}）",
            "recommendation": "无法连接 TDLib 会话，请检查 Telegram 服务端运行状态",
            "details": {
                "isFloodWait": _is_flood_wait_active(),
            }
        }




async def _doctor_probe_openlist() -> Dict[str, Any]:
    # SLA：整个 doctor 必须 < 3.0s。原实现先 wait_for(_openlist_ready, 2.5) 再
    # wait_for(openlist_dirs, 2.5)，两个超时**串行**叠加成 5.0s，一旦 OpenList
    # 慢或不可达就直接击穿 SLA。改为共享同一个总预算：先做就绪探测，剩余预算
    # 才用于列目录，总耗时不超过 _DOCTOR_PROBE_BUDGET。
    start = time.perf_counter()
    user_masked = _mask_secret(_OPENLIST.get("username", ""))
    deadline = start + _DOCTOR_PROBE_BUDGET
    try:
        # 不能拿 _OPENLIST["token"] 做提前短路：token 为空并不等于不能用 ——
        # _openlist_status() 在存有密码时会静默重登并拿到新 token。旧实现
        # `if has_token:` 会在「凭据已配置但 token 字段为空/被清」时直接跳过
        # 探测并报 critical「未登录或令牌失效」，而实际归档功能完全正常，
        # 属于医生误诊。_openlist_ready() 自身在无 token 无密码时立即返回
        # False（无 HTTP 往返），因此直接调用既正确又不影响 SLA。
        verified = False
        remaining = max(0.05, deadline - time.perf_counter())
        try:
            verified = await asyncio.wait_for(_openlist_ready(), timeout=remaining)
        except (asyncio.TimeoutError, Exception):  # noqa: BLE001
            verified = False
        mount_count = 0
        if verified:
            remaining = max(0.05, deadline - time.perf_counter())
            try:
                dirs_res = await asyncio.wait_for(openlist_dirs("/"), timeout=remaining)
                if isinstance(dirs_res, dict) and dirs_res.get("ok"):
                    mount_count = len(dirs_res.get("dirs") or [])
                elif isinstance(dirs_res, list):
                    mount_count = len(dirs_res)
            except (asyncio.TimeoutError, Exception):  # noqa: BLE001
                mount_count = 0
        lat = round((time.perf_counter() - start) * 1000, 1)
        status = "healthy" if (verified and mount_count > 0) else ("warning" if verified else "critical")
        msg = f"网盘引擎在线，已挂载 {mount_count} 个云端存储" if (verified and mount_count > 0) else ("网盘服务在线但尚未挂载任何云盘" if verified else "OpenList 未登录或令牌失效")
        rec = "" if (verified and mount_count > 0) else ("请在 OpenList 管理台添加至少一个网盘挂载" if verified else "请在设置页输入 OpenList 凭据重新登录")
        return {
            "name": "OpenList 云端网盘引擎",
            "status": status,
            "latencyMs": lat,
            "message": msg,
            "recommendation": rec,
            "details": {
                "endpoint": "http://openlist-service:5244",
                "tokenValid": verified,
                "username": user_masked or "未配置",
                "mountCount": mount_count,
            }
        }
    except Exception as e:
        lat = round((time.perf_counter() - start) * 1000, 1)
        return {
            "name": "OpenList 云端网盘引擎",
            "status": "critical",
            "latencyMs": lat,
            "message": f"OpenList 探测失败（{e.__class__.__name__}）",
            "recommendation": "请检查 OpenList 服务容器是否在端口 :5244 正常运行",
            "details": {
                "endpoint": "http://openlist-service:5244",
                "tokenValid": False,
                "username": user_masked or "未配置",
            }
        }


async def _doctor_probe_local_storage() -> Dict[str, Any]:
    start = time.perf_counter()
    try:
        test_file = paths.cache(".doctor_probe.tmp")
        os.makedirs(os.path.dirname(test_file), exist_ok=True)
        with open(test_file, "wb") as f:
            f.write(b"DOCTOR_OK")
        if os.path.exists(test_file):
            os.remove(test_file)
        usage = shutil.disk_usage(paths.root() if os.path.isdir(paths.root()) else BASE_DIR)
        total = usage.total
        free = usage.free
        used = usage.used
        pct = (used / total * 100.0) if total else 0.0
        lat = round((time.perf_counter() - start) * 1000, 1)
        status = "healthy" if pct < 85.0 else ("warning" if pct < 95.0 else "critical")
        msg = f"存储读写正常，磁盘使用率 {pct:.1f}%（{'水位正常' if pct < 85.0 else '触发高水位预警'}）"
        try:
            from services.backup_service import backup_rotation_status
            _bk = backup_rotation_status()
            msg += (f"；备份目录 {_bk['dir']} 占用 {_fmt_size(_bk['deployBackupBytes'])}"
                    f"（{_bk['deployBackupCount']} 份，{_bk['policy']}）")
        except Exception:
            _bk = {}
        rec = "" if pct < 85.0 else "本地磁盘使用率超 85%，建议及时归档清理本地文件以防下载熔断"
        return {
            "name": "VPS 本地存储与水位",
            "status": status,
            "latencyMs": lat,
            "message": msg,
            "recommendation": rec,
            "details": {
                "writable": True,
                "totalSpace": _fmt_size(total),
                "freeSpace": _fmt_size(free),
                "usedPercent": round(pct, 1),
                "isWatermarkMeltdown": pct >= 85.0,
                "backup": _bk,
            }
        }
    except Exception as e:
        lat = round((time.perf_counter() - start) * 1000, 1)
        return {
            "name": "VPS 本地存储与水位",
            "status": "critical",
            "latencyMs": lat,
            "message": f"本地存储探测异常（{e.__class__.__name__}）",
            "recommendation": "本地存储目录无写入权限或磁盘已满，请检查目录权限与挂载状态",
            "details": {
                "writable": False,
                "isWatermarkMeltdown": True,
            }
        }


async def _doctor_probe_bt_engine() -> Dict[str, Any]:
    """磁力 / 种子下载引擎（rqbit）探针。

    三层判定：
    1. 凭据缺失（.rqbit_auth 不存在）→ disabled：不参与总体裁决，
       否则没部署 BT 的实例会永远停在「部分预警」；
    2. 探活成功（GET /torrents）+ 全局统计（GET /stats）→ healthy，
       顺带报任务数、上下行速率与活跃 peer；
    3. 探活失败/超时 → critical，附 systemctl 排查建议。

    与其它探针共享 _DOCTOR_PROBE_BUDGET：两次 HTTP 不各自计时叠加，
    否则慢盘上会击穿 3.0s SLA。
    """
    start = time.perf_counter()
    # 局部导入：services 层互相引用较多，放函数里避免导入期成环。
    from core.rqbit_client import (
        RQBIT_BASE, rqbit_available, rqbit_global_stats, rqbit_list)
    from services.bt_service import bt_config_load, get_bt_tasks

    def _lat() -> float:
        return round((time.perf_counter() - start) * 1000, 1)

    endpoint = RQBIT_BASE
    if not rqbit_available():
        return {
            "name": "磁力 / 种子引擎 (rqbit)",
            "status": "disabled",
            "latencyMs": _lat(),
            "message": "BT 引擎未启用（未找到 .rqbit_auth 凭据）",
            "recommendation": "",
            "details": {"endpoint": endpoint, "engineConfigured": False, "alive": False},
        }

    deadline = start + _DOCTOR_PROBE_BUDGET
    alive = False
    torrents = 0
    err = ""
    try:
        lst = await asyncio.wait_for(rqbit_list(), timeout=max(0.05, deadline - time.perf_counter()))
        alive = True
        torrents = len(lst or [])
    except asyncio.TimeoutError:
        err = "探活超时"
    except Exception as e:  # noqa: BLE001
        err = (str(e) or e.__class__.__name__)[:80]

    stats: Dict[str, Any] = {}
    if alive:
        try:
            stats = await asyncio.wait_for(
                rqbit_global_stats(), timeout=max(0.05, deadline - time.perf_counter())) or {}
        except Exception:  # noqa: BLE001
            stats = {}

    try:
        tinfo = get_bt_tasks(limit=1)
    except Exception:  # noqa: BLE001
        tinfo = {}
    tasks_total = int(tinfo.get("total") or 0)
    tasks_active = int(tinfo.get("active") or 0)
    try:
        max_active = int(bt_config_load().get("maxActive") or 0)
    except Exception:  # noqa: BLE001
        max_active = 0

    down = str(((stats.get("download_speed") or {}).get("human_readable")) or "0 MiB/s")
    up = str(((stats.get("upload_speed") or {}).get("human_readable")) or "0 MiB/s")
    peers_live = int(((stats.get("peers") or {}).get("live")) or 0)
    uptime = int(stats.get("uptime_seconds") or 0)

    if alive:
        status = "healthy"
        msg = f"种子引擎在线，{tasks_total} 个任务（{tasks_active} 个进行中），下行 {down} / 上行 {up}"
        rec = ""
    else:
        status = "critical"
        msg = f"rqbit 服务不可达（{err}）"
        rec = _doctor_hint_rqbit()

    return {
        "name": "磁力 / 种子引擎 (rqbit)",
        "status": status,
        "latencyMs": _lat(),
        "message": msg,
        "recommendation": rec,
        "details": {
            "endpoint": endpoint,
            "engineConfigured": True,
            "alive": alive,
            "torrentsInEngine": torrents,
            "tasksTotal": tasks_total,
            "tasksActive": tasks_active,
            "maxActive": max_active,
            "downloadSpeed": down,
            "uploadSpeed": up,
            "livePeers": peers_live,
            "uptimeSeconds": uptime,
        },
    }


async def _run_system_doctor_check() -> Dict[str, Any]:
    start_total = time.perf_counter()
    probes = [
        _doctor_probe_java_backend(),
        _doctor_probe_tdlib(),
        _doctor_probe_openlist(),
        _doctor_probe_local_storage(),
        _doctor_probe_bt_engine(),
    ]
    results = await asyncio.gather(*probes, return_exceptions=True)
    res_list = []
    for r in results:
        if isinstance(r, Exception):
            res_list.append({
                "name": "未识别组件",
                "status": "critical",
                "latencyMs": 0.0,
                "message": f"探针执行异常（{r.__class__.__name__}）",
                "recommendation": "请查看系统日志",
                "details": {}
            })
        else:
            res_list.append(r)

    java_b, tdlib_b, openlist_b, storage_b, bt_b = res_list
    comps = {
        "javaBackend": java_b,
        "tdlib": tdlib_b,
        "openlist": openlist_b,
        "localStorage": storage_b,
        "btEngine": bt_b,
    }

    # disabled（如未部署 rqbit）不参与总体裁决：不用 BT 的实例不该被标成预警。
    statuses = [c.get("status") for c in comps.values() if c.get("status") != "disabled"]
    if "critical" in statuses:
        overall = "critical"
        summary_msg = "系统发现关键依赖组件故障，部分转存服务可能不可用"
    elif "warning" in statuses:
        overall = "warning"
        summary_msg = "系统整体运行中，但存在预警项（如限流冷却或高磁盘水位）"
    else:
        overall = "healthy"
        summary_msg = "所有核心服务与依赖探针均运行良好，全链路健康"

    recs = [c["recommendation"] for c in comps.values() if c.get("recommendation")]
    total_lat = round((time.perf_counter() - start_total) * 1000, 1)

    return {
        "ok": True,
        "timestamp": time.time(),
        "overallStatus": overall,
        "summaryMessage": summary_msg,
        "totalLatencyMs": total_lat,
        "components": comps,
        "recommendations": recs,
    }
