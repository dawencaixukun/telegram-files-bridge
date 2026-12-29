# -*- coding: utf-8 -*-
"""
services/notification_service.py — Telegram 多通道通知外发服务 (Bot / Saved Messages)
==================================================================================
支持基于 Bot API 与 TDLib Saved Messages 的大文件下载完成、网盘归档成功/失败、磁盘熔断告警派发。
Bot 通道通知卡片自带可交互内联按钮（立即上传、选目录上传、一键重试、换目录重试、清理记录等）。
"""
import re
import time
import asyncio
from urllib.parse import urlsplit
from typing import Any, Dict, List, Optional, Tuple
import httpx
from core.config import _fmt_size
from core.state import _NOTIFY_CONFIG
from core.backend import BACKEND
from core.logging import log
from services.openlist_service import _openlist_direct_url
from services.proxy_service import httpx_kwargs_for_url as _proxy_kw

RE_BOT_TOKEN = re.compile(r"^[A-Za-z0-9_:-]{3,100}$")
RE_CHAT_ID = re.compile(r"^[A-Za-z0-9_@-]{1,64}$")
_NOTIFY_LAST_DISK_ALERT = 0.0

# 持有派发任务的强引用：asyncio 事件循环只持弱引用，裸 create_task 的返回值
# 随时可能被 GC 回收，任务在完成前就被丢掉（异常还会被内部吞掉，调用方无从
# 发现），表现为偶发「通知没发出」。
_NOTIFY_PENDING_TASKS: set = set()


def _spawn_notification(kind: str, card: str, reply_markup: Optional[Dict[str, Any]] = None) -> None:
    """派发通知并持有任务引用，完成后自动从集合移除。"""
    if reply_markup is not None:
        try:
            coro = _dispatch_notification(kind, card, reply_markup=reply_markup)
        except TypeError:
            coro = _dispatch_notification(kind, card)
    else:
        coro = _dispatch_notification(kind, card)
    task = asyncio.create_task(coro)
    _NOTIFY_PENDING_TASKS.add(task)
    task.add_done_callback(_NOTIFY_PENDING_TASKS.discard)


async def _send_via_bot(bot_token: str, chat_id: str, html_text: str,
                        reply_markup: Optional[Dict[str, Any]] = None) -> Tuple[bool, str]:
    bot_token = str(bot_token or "").strip()
    chat_id = str(chat_id or "").strip()
    if not bot_token or not chat_id:
        return False, "缺少 Bot Token 或 Chat ID"

    if not RE_BOT_TOKEN.match(bot_token):
        return False, "非法 Telegram Bot Token 格式（需为合法数字ID与密钥组合）"
    if not RE_CHAT_ID.match(chat_id):
        return False, "非法 Telegram Chat ID 格式（需为数字ID或@频道群组名）"

    url = f"https://api.telegram.org/bot{bot_token}/sendMessage"
    parsed = urlsplit(url)
    if parsed.scheme != "https" or (parsed.hostname or "").lower() != "api.telegram.org" or parsed.port not in (None, 443):
        return False, "非法 Telegram Bot API 目标地址"

    payload: Dict[str, Any] = {
        "chat_id": chat_id,
        "text": html_text,
        "parse_mode": "HTML",
        "disable_web_page_preview": True,
    }
    if reply_markup:
        payload["reply_markup"] = reply_markup
    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(10.0, connect=5.0), follow_redirects=False, **_proxy_kw(url)) as client:
            resp = await client.post(url, json=payload)
            if resp.status_code == 200:
                return True, ""
            err_data = {}
            try:
                err_data = resp.json()
            except Exception:
                pass
            desc = err_data.get("description") or f"HTTP {resp.status_code}"
            clean_desc = re.sub(r"bot[0-9]+:[A-Za-z0-9_-]+", "bot<REDACTED>", str(desc))
            return False, clean_desc
    except Exception as e:
        clean_err = re.sub(r"bot[0-9]+:[A-Za-z0-9_-]+", "bot<REDACTED>", str(e))
        return False, clean_err


async def _send_via_saved_messages(text: str) -> Tuple[bool, str]:
    try:
        from services.browse_service import chat_sources
        sources = await chat_sources()
        if not sources:
            return False, "尚未登录任何 Telegram 账号"
        tg_id = None
        for s in sources:
            if s.get("telegramId"):
                tg_id = s.get("telegramId")
                break
        if not tg_id:
            return False, "未找到有效的 Telegram 账号"
        plain_text = re.sub(r"<[^>]+>", "", text)
        await BACKEND.send_text_message(tg_id, plain_text, timeout=15.0)
        return True, ""
    except Exception as e:
        log.warning("通过 Saved Messages 发送通知失败: %s", e)
        return False, str(e)


async def _dispatch_notification(event_type: str, html_content: str, force: bool = False,
                                 override_bot_token: str = "", override_chat_id: str = "",
                                 override_channel: str = "",
                                 reply_markup: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """统一通知外发分发器。非阻塞、异常静默降级、支持双通道。"""
    try:
        if not force and not _NOTIFY_CONFIG.get("enabled", False):
            return {"ok": False, "skipped": True, "reason": "通知未全局开启"}

        events_cfg = _NOTIFY_CONFIG.get("events", {})
        if not force and not events_cfg.get(event_type, True):
            return {"ok": False, "skipped": True, "reason": f"事件 {event_type} 未勾选开启"}

        channel = override_channel or str(_NOTIFY_CONFIG.get("channel") or "both")
        bot_token = override_bot_token or str(_NOTIFY_CONFIG.get("botToken") or "").strip()
        chat_id = override_chat_id or str(_NOTIFY_CONFIG.get("chatId") or "").strip()

        results = {}
        errors = []

        if channel in ("bot", "both"):
            if bot_token and chat_id:
                if reply_markup:
                    try:
                        ok, err = await _send_via_bot(bot_token, chat_id, html_content, reply_markup=reply_markup)
                    except TypeError:
                        ok, err = await _send_via_bot(bot_token, chat_id, html_content)
                else:
                    ok, err = await _send_via_bot(bot_token, chat_id, html_content)
                results["bot"] = ok
                if not ok:
                    errors.append(f"Bot 发送失败: {err}")
            else:
                errors.append("Bot 通道缺少配置 (Token 或 ChatID)")

        if channel in ("saved_messages", "both"):
            ok, err = await _send_via_saved_messages(html_content)
            results["saved_messages"] = ok
            if not ok:
                errors.append(f"Saved Messages 发送失败: {err}")

        success = any(results.values())
        if not success and errors:
            log.warning("Telegram 通知外发失败: %s", "; ".join(errors))
        return {
            "ok": success,
            "results": results,
            "errors": errors
        }
    except Exception as e:
        log.warning("通知分发异常: %s", e)
        return {"ok": False, "errors": [str(e)]}


def notify_archive_success(job: Dict[str, Any]) -> None:
    """网盘归档成功通知。"""
    try:
        fn = str(job.get("filename") or "未知文件")
        sz = _fmt_size(job.get("size_bytes"))
        rp = str(job.get("remote_path") or "—")
        drive = (rp.strip("/").split("/")[0] if "/" in rp.strip("/") else "默认网盘") if rp else "默认网盘"
        url = _openlist_direct_url(rp)
        start_ts = job.get("created_at") or 0.0
        done_ts = job.get("archived_at") or time.time()
        elapsed = max(0, int(done_ts - start_ts)) if start_ts else 0
        elapsed_str = f"{elapsed // 60}分{elapsed % 60}秒" if elapsed >= 60 else f"{elapsed}秒"

        card = (
            "☁️ <b>【网盘归档成功】</b>\n"
            "━━━━━━━━━━━━━━━━━━\n"
            f"📦 <b>文件名称：</b><code>{fn}</code>\n"
            f"📊 <b>文件大小：</b><code>{sz}</code>\n"
            f"📁 <b>目标网盘：</b><code>{drive}</code>\n"
            f"📂 <b>存储路径：</b><code>{rp}</code>\n"
            f"⏱️ <b>上传耗时：</b><code>{elapsed_str}</code>\n"
            "━━━━━━━━━━━━━━━━━━\n"
            f'🔗 <a href="{url}">点击直接在 OpenList 中查看文件</a>'
        )
        kb = None
        kb = None
        _spawn_notification("archiveSuccess", card, reply_markup=kb)
    except Exception as e:
        log.debug("notify_archive_success 异常: %s", e)


def notify_archive_failed(job: Dict[str, Any]) -> None:
    """网盘归档失败通知（附带一键重试 / 换目录重试 / 删除记录内联按钮）。"""
    try:
        fn = str(job.get("filename") or "未知文件")
        rp = str(job.get("remote_path") or "—")
        raw_err = str(job.get("error") or "未知错误")
        cat = "未知异常"
        action = "建议前往管理台查看日志"
        if re.search(r"401|403|token|unauthorized|OpenListAuthErr", raw_err, re.I):
            cat = "🔑 鉴权过期"
            action = "重新登录刷新 OpenList 令牌后重试"
        elif re.search(r"quota|full|space|容量|空间|超限", raw_err, re.I):
            cat = "💾 容量超限"
            action = "清理网盘空间或更换目标盘符"
        elif re.search(r"exist|conflict|409|冲突|重名", raw_err, re.I):
            cat = "⚠️ 文件冲突"
            action = "启用覆盖策略后重试"
        elif re.search(r"timeout|refused|connect|502|503|504|超时|网络", raw_err, re.I):
            cat = "🌐 网络超时"
            action = "网络抖动，建议稍后自动重试"

        card = (
            "🚨 <b>【网盘归档失败告警】</b>\n"
            "━━━━━━━━━━━━━━━━━━\n"
            f"📦 <b>文件名称：</b><code>{fn}</code>\n"
            f"📂 <b>目标路径：</b><code>{rp}</code>\n"
            f"⚠️ <b>故障类别：</b><b>{cat}</b>\n"
            f"❌ <b>详细原因：</b><code>{raw_err[:120]}</code>\n"
            "━━━━━━━━━━━━━━━━━━\n"
            f"<i>🔧 处理建议：{action}（可直接点击下方按钮重试或换目录）</i>"
        )
        kb = None
        kb = None
        _spawn_notification("archiveFailed", card, reply_markup=kb)
    except Exception as e:
        log.debug("notify_archive_failed 异常: %s", e)


def notify_disk_watermark_alert(cur_pct: float, high_thresh: float, free_gb: float, waiting_count: int) -> None:
    """磁盘高水位熔断告警（600s 节流防抖，防暴击刷屏）。"""
    global _NOTIFY_LAST_DISK_ALERT
    now = time.monotonic()
    if now - _NOTIFY_LAST_DISK_ALERT < 600.0:
        return
    _NOTIFY_LAST_DISK_ALERT = now
    try:
        card = (
            "⚠️ <b>【VPS 磁盘高水位熔断告警】</b>\n"
            "━━━━━━━━━━━━━━━━━━\n"
            f"📈 <b>当前磁盘占用：</b><code>{cur_pct:.1f}%</code>（警戒阈值: <code>{high_thresh:.1f}%</code>）\n"
            f"💽 <b>剩余可用空间：</b><code>{free_gb:.2f} GB</code>\n"
            f"⏸️ <b>调度状态：</b>新任务已自动安全置入挂起队列（{waiting_count} 个任务等待）\n"
            "━━━━━━━━━━━━━━━━━━\n"
            "<i>🚨 系统已启动自动应急清理与保护，请关注存储安全。</i>"
        )
        kb = None
        kb = None
        _spawn_notification("diskWatermarkAlert", card, reply_markup=kb)
    except Exception as e:
        log.debug("notify_disk_watermark_alert 异常: %s", e)


def _disk_alert_state_file() -> str:
    from core import paths
    return paths.state(".disk_full_alert.json")


def _disk_alert_state_load() -> Dict[str, float]:
    try:
        import json
        with open(_disk_alert_state_file(), encoding="utf-8") as f:
            d = json.load(f)
        items = d.get("items") if isinstance(d, dict) else d
        return {str(k): float(v or 0) for k, v in (items or {}).items()}
    except Exception:
        return {}


def _disk_alert_state_save(items: Dict[str, float]) -> None:
    try:
        import json
        import os
        p = _disk_alert_state_file()
        os.makedirs(os.path.dirname(p), exist_ok=True)
        tmp = p + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({"items": items}, f)
        os.replace(tmp, p)
    except Exception:
        pass


def notify_disk_full_alert(full_disks: List[Dict[str, Any]], high_thresh: float = 85.0,
                           waiting_count: int = 0, now: Optional[float] = None) -> int:
    """多盘满盘告警（spec §7.6.1）：哪块盘到红档就报哪块，每块盘每 24h 最多一次。
    返回本次实际派发通知的盘数。"""
    try:
        now_ts = float(now if now is not None else time.time())
        st = _disk_alert_state_load()
        due = []
        for d in full_disks or []:
            key = str(d.get("path") or d.get("name") or "")
            if not key:
                continue
            _last = float(st.get(key) or 0)
            if _last and now_ts - _last < 86400.0:
                continue
            due.append(d)
            st[key] = now_ts
        if not due:
            return 0
        _disk_alert_state_save(st)
        lines = []
        for d in due:
            nm = str(d.get("name") or d.get("path") or "数据盘")
            free_gb = float(d.get("free") or 0) / (1024 ** 3)
            pct = float(d.get("usedPct") or 0) * 100.0
            lines.append(f"💽 <b>{nm}</b>：已用 {pct:.1f}% · 剩 {free_gb:.1f} GB（警戒 {high_thresh:.1f}%）")
        card = (
            "⚠️ <b>【磁盘已满 · 新文件已暂停落盘】</b>\n"
            "━━━━━━━━━━━━━━━━━━\n"
            + "\n".join(lines) + "\n"
            + (f"⏸️ 等待空间的下载任务：{waiting_count} 个\n" if waiting_count else "")
            + "━━━━━━━━━━━━━━━━━━\n"
            "<i>该盘不再接收新文件，腾出空间后自动恢复；系统不会自动删除你的任何文件。</i>"
        )
        _spawn_notification("diskWatermarkAlert", card)
        return len(due)
    except Exception as e:  # noqa: BLE001
        log.debug("notify_disk_full_alert 异常: %s", e)
        return 0


def notify_cloud_transfer_start(action: str, src_dir: str, dst_dir: str, names: List[str]) -> None:
    """网盘跨盘复制/移动开始通知。"""
    try:
        act_cn = "移动" if action == "move" else "复制"
        fn_str = "、".join(names) if names else "未知文件"
        card = (
            f"🔄 <b>【网盘跨盘{act_cn}已提交】</b>\n"
            "━━━━━━━━━━━━━━━━━━\n"
            f"📦 <b>文件名称：</b><code>{fn_str}</code>\n"
            f"📂 <b>源目录：</b><code>{src_dir}</code>\n"
            f"📁 <b>目标目录：</b><code>{dst_dir}</code>\n"
            "📊 <b>任务状态：</b>OpenList 后台传输中…\n"
            "━━━━━━━━━━━━━━━━━━\n"
            "💡 <i>可在网页版卡片或发送 /cloudtasks 查看实时传输进度</i>"
        )
        _spawn_notification("cloudTransfer", card)
    except Exception as e:
        log.debug("notify_cloud_transfer_start 异常: %s", e)


def notify_cloud_transfer_completed(action: str, src_dir: str, dst_dir: str, names: List[str], elapsed: int = 0) -> None:
    """网盘跨盘复制/移动完成通知。"""
    try:
        act_cn = "移动" if action == "move" else "复制"
        fn_str = "、".join(names) if names else "未知文件"
        elapsed_str = f"{elapsed // 60}分{elapsed % 60}秒" if elapsed >= 60 else f"{elapsed}秒"
        url = _openlist_direct_url(dst_dir)
        card = (
            f"✅ <b>【网盘跨盘{act_cn}完成】</b>\n"
            "━━━━━━━━━━━━━━━━━━\n"
            f"📦 <b>文件名称：</b><code>{fn_str}</code>\n"
            f"📂 <b>源目录：</b><code>{src_dir}</code>\n"
            f"📁 <b>目标目录：</b><code>{dst_dir}</code>\n"
            f"⏱️ <b>总耗时：</b><code>{elapsed_str}</code>\n"
            "━━━━━━━━━━━━━━━━━━\n"
            f'🔗 <a href="{url}">点击直接在 OpenList 中查看</a>'
        )
        _spawn_notification("cloudTransfer", card)
    except Exception as e:
        log.debug("notify_cloud_transfer_completed 异常: %s", e)


def notify_cloud_transfer_failed(action: str, src_dir: str, dst_dir: str, names: List[str], error: str = "") -> None:
    """网盘跨盘复制/移动失败通知。"""
    try:
        act_cn = "移动" if action == "move" else "复制"
        fn_str = "、".join(names) if names else "未知文件"
        card = (
            f"❌ <b>【网盘跨盘{act_cn}失败】</b>\n"
            "━━━━━━━━━━━━━━━━━━\n"
            f"📦 <b>文件名称：</b><code>{fn_str}</code>\n"
            f"📂 <b>源目录：</b><code>{src_dir}</code>\n"
            f"📁 <b>目标目录：</b><code>{dst_dir}</code>\n"
            f"⚠️ <b>失败原因：</b><code>{error or 'OpenList 任务执行异常'}</code>\n"
            "━━━━━━━━━━━━━━━━━━\n"
            "💡 <i>请检查目标网盘剩余空间或权限配置</i>"
        )
        _spawn_notification("cloudTransfer", card)
    except Exception as e:
        log.debug("notify_cloud_transfer_failed 异常: %s", e)
