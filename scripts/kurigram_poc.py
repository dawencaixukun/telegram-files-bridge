# -*- coding: utf-8 -*-
"""
scripts/kurigram_poc.py — Kurigram 后端 Phase 0 PoC（独立脚本，不碰生产）

验证三件事：
  1. 内存实测（登录后 / 列会话后 / 下载后的 RSS）
  2. 下载速度（下载一个小文件到 /tmp 并计时）
  3. file_unique_id 长什么样（与 TDLib uniqueId 对齐方式的依据）

用法：
  pip install -r requirements-kurigram.txt
  TELEGRAM_API_ID=xxx TELEGRAM_API_HASH=yyy python3 scripts/kurigram_poc.py
  TELEGRAM_API_ID=xxx TELEGRAM_API_HASH=yyy python3 scripts/kurigram_poc.py --chat-id -1001234567890

api_id/api_hash 只从环境变量读，绝不硬编码。复用现有 tg-files-api
容器里那套即可（api_id 标识应用不是 session，本脚本会新建独立
session，与生产 TDLib session 互不影响，可在 Telegram 设备列表
单独吊销）。首次运行交互式输入手机号/验证码/两步验证密码，
session 落在 --session-dir（默认 /tmp/kurigram-poc，权限收紧），
不要提交、不要外发——session 等同账号凭据。

注意单活原则：PoC 只做列会话 + 扫一个会话 + 下一个小文件，
不要与生产后端同时大批量下载，避免同账号双 session 抢下载
触发 FloodWait。
"""
import argparse
import asyncio
import os
import resource
import sys
import time


def rss_mb() -> float:
    """当前进程 RSS（MB）。优先读 /proc，读不到退回 ru_maxrss 峰值。"""
    try:
        with open("/proc/self/status", encoding="utf-8") as f:
            for line in f:
                if line.startswith("VmRSS:"):
                    return int(line.split()[1]) / 1024.0
    except Exception:  # noqa: BLE001
        pass
    # Linux ru_maxrss 单位 KB
    return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024.0


def media_of(msg):
    """从消息里取出媒体对象（document/video/photo/audio/voice/animation）。"""
    for attr in ("document", "video", "photo", "audio", "voice", "animation"):
        media = getattr(msg, attr, None)
        if media is not None:
            return attr, media
    return None, None


async def main() -> int:
    ap = argparse.ArgumentParser(description="Kurigram 后端 Phase 0 PoC")
    ap.add_argument("--chat-id", type=int, default=0,
                    help="要扫历史文件的会话 id（不填则列完会话后交互输入，留空跳过）")
    ap.add_argument("--dialogs-limit", type=int, default=30, help="列会话条数")
    ap.add_argument("--history-limit", type=int, default=100, help="扫历史消息条数")
    ap.add_argument("--max-download-mb", type=float, default=5.0,
                    help="只下载不超过这个大小的最小媒体文件")
    ap.add_argument("--session-dir", default="/tmp/kurigram-poc",
                    help="session 落盘目录（默认 /tmp/kurigram-poc）")
    ap.add_argument("--download-dir", default="/tmp/kurigram-poc-downloads",
                    help="下载文件落盘目录")
    args = ap.parse_args()

    api_id_raw = os.environ.get("TELEGRAM_API_ID", "").strip()
    api_hash = os.environ.get("TELEGRAM_API_HASH", "").strip()
    if not api_id_raw or not api_hash:
        print("缺环境变量：请设置 TELEGRAM_API_ID 和 TELEGRAM_API_HASH 再运行。\n"
              "复用现有 tg-files-api 容器里那套即可，不要把它们写进代码或聊天。")
        return 2
    try:
        api_id = int(api_id_raw)
    except ValueError:
        print("TELEGRAM_API_ID 不是整数，请检查环境变量。")
        return 2

    try:
        from pyrogram import Client
    except ImportError:
        print("未安装 Kurigram：先执行 pip install -r requirements-kurigram.txt")
        return 2

    os.makedirs(args.session_dir, exist_ok=True)
    try:
        os.chmod(args.session_dir, 0o700)
    except OSError:
        pass
    os.makedirs(args.download_dir, exist_ok=True)

    print(f"[rss] 启动前 {rss_mb():.1f} MB")
    app = Client(
        "kurigram_poc",
        api_id=api_id,
        api_hash=api_hash,
        workdir=args.session_dir,
    )
    # 首次运行会交互式提示手机号/验证码/两步验证密码
    await app.start()
    try:
        for name in os.listdir(args.session_dir):
            if name.endswith(".session"):
                try:
                    os.chmod(os.path.join(args.session_dir, name), 0o600)
                except OSError:
                    pass
        me = await app.get_me()
        print(f"[login] 已登录：id={me.id} name={me.first_name or ''} "
              f"username=@{me.username or '-'}")
        print(f"[rss] 登录后 {rss_mb():.1f} MB")

        print(f"\n== 会话列表（前 {args.dialogs_limit} 个）==")
        async for dialog in app.get_dialogs(limit=args.dialogs_limit):
            chat = dialog.chat
            title = chat.title or chat.first_name or chat.username or "-"
            print(f"  chat_id={chat.id} type={chat.type} unread={dialog.unread_messages_count} {title}")
        print(f"[rss] 列会话后 {rss_mb():.1f} MB")

        chat_id = args.chat_id
        if not chat_id:
            raw = input("\n输入要扫历史的 chat_id（直接回车跳过）：").strip()
            chat_id = int(raw) if raw else 0
        if not chat_id:
            print("跳过历史扫描与下载。")
            return 0

        print(f"\n== 扫会话 {chat_id} 最近 {args.history_limit} 条消息的媒体 ==")
        candidates = []
        scanned = 0
        async for msg in app.get_chat_history(chat_id, limit=args.history_limit):
            scanned += 1
            kind, media = media_of(msg)
            if media is None:
                continue
            size = int(getattr(media, "file_size", 0) or 0)
            print(f"  msg_id={msg.id} kind={kind} size={size} "
                  f"file_unique_id={media.file_unique_id} "
                  f"name={getattr(media, 'file_name', None) or '-'}")
            if 0 < size <= args.max_download_mb * 1024 * 1024:
                candidates.append((size, msg, media))
        print(f"扫了 {scanned} 条消息，媒体 {len(candidates)} 个在下载大小上限内")
        print(f"[rss] 扫历史后 {rss_mb():.1f} MB")

        if not candidates:
            print(f"没有 ≤{args.max_download_mb}MB 的媒体可下载，换个会话或调大 --max-download-mb。")
            return 0

        size, msg, media = min(candidates, key=lambda x: x[0])
        print(f"\n== 下载最小媒体：msg_id={msg.id} size={size} "
              f"file_unique_id={media.file_unique_id} ==")
        t0 = time.monotonic()
        path = await app.download_media(msg, file_name=args.download_dir + "/")
        dt = time.monotonic() - t0
        if path and os.path.exists(path):
            actual = os.path.getsize(path)
            speed = actual / dt / 1024 / 1024 if dt > 0 else 0
            print(f"[download] 完成：{path} 实际 {actual} 字节，"
                  f"耗时 {dt:.2f}s，约 {speed:.2f} MB/s")
        else:
            print(f"[download] 未拿到文件，download_media 返回 {path!r}")
        print(f"[rss] 下载后 {rss_mb():.1f} MB")
        return 0
    finally:
        await app.stop()


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
