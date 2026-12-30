# -*- coding: utf-8 -*-
"""
core/paths.py — app-data 目录结构统一定义与旧布局迁移

新布局（根目录只留分类目录）：
  state/     状态 JSON / 台账 / data.db
  secrets/   密钥与令牌（目录 700，文件 600）
  cache/     可再生缓存（缩略图、索引、派生记录）
  downloads/ 下载落地（tg/ 子目录，bt/m3u8 共用）
  logs/      logs.jsonl + rqbit.log 等
  backends/  account(TDLib) / backend-kurigram / rqbit-session

迁移在 core.config 导入期、任何状态加载之前执行：旧位置文件幂等搬到
新位置，旧位置留相对软链兜底（Java 容器挂载 /app/data、rqbit systemd
unit 等外部引用继续可用），下一版本再清软链。
"""
import os
import shutil
import logging
import sys

log = logging.getLogger("bridge.paths")

_DEFAULT_ROOT = "/root/tg-files/app-data"


def program_dir() -> str:
    """程序所在目录：冻结包（PyInstaller）取 exe 同目录，源码运行取仓库根。"""
    if getattr(sys, "frozen", False):
        return os.path.dirname(os.path.abspath(sys.executable))
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def is_portable_mode() -> bool:
    """便携模式：冻结成 exe，或显式 TGB_PORTABLE=1（Windows 上先 `python bridge_server.py`
    试跑也能落点）。普通源码运行（Linux/NAS/Docker）不是便携模式，默认路径完全不变。"""
    if getattr(sys, "frozen", False):
        return True
    return os.environ.get("TGB_PORTABLE", "").strip().lower() in ("1", "true", "yes")


def default_root() -> str:
    """数据目录默认值（唯一入口）：TG_DATA_DIR > 便携模式程序旁 data/ > 现网默认。
    优先级与 docs/spec-windows-portable.md 一致：显式配置永远盖过自动落点。"""
    env = os.environ.get("TG_DATA_DIR", "").strip()
    if env:
        return env
    if is_portable_mode():
        return os.path.join(program_dir(), "data")
    return _DEFAULT_ROOT

CATEGORIES = ("state", "secrets", "cache", "downloads", "logs", "backends")

_STATE_FILES = [
    ".archive_jobs.json", "archive_jobs.json", ".archive_config.json",
    ".subscriptions.json", ".custom_file_notes.json",
    ".downloaded_registry.json", ".flood_wait_state.json",
    ".waiting_disk.json", ".retrieve_jobs.json", ".notify_config.json", ".ui_config.json",
    ".stream_stats.json", ".throttle_config.json", ".throttle_state.json",
    ".throttle_queue.json", ".watch_seen.json", ".browse_pins.json",
    ".link_files.json", ".disk_usage_history.json", ".bt_tasks.json",
    ".bt_config.json", ".m3u8_tasks.json", ".openlist_cooldown.json",
    ".openlist_relogin_state.json", ".openlist_mounts.json",
    ".backend_selection.json", ".bridge_initialized",
    "data.db", "data.db-wal", "data.db-shm",
]
_SECRET_FILES = [
    ".bridge_secret", ".backend_creds", ".openlist_auth", "openlist.json",
    ".ext_token", "rqbit.env",
    ".rqbit_auth",
]
_CACHE_ENTRIES = [".local_thumbs", "storage_index.json", "derivatives.json"]
_LOG_FILES = ["logs.jsonl", "logs.jsonl.1"]
_BACKEND_DIRS = ["account", "backend-kurigram", "rqbit-session"]

# (旧相对路径, 新相对路径)
MIGRATION_MAP = (
    [(n, f"state/{n}") for n in _STATE_FILES]
    + [(n, f"secrets/{n}") for n in _SECRET_FILES]
    + [(n, f"cache/{n}") for n in _CACHE_ENTRIES]
    + [(n, f"logs/{n}") for n in _LOG_FILES]
    + [(n, f"backends/{n}") for n in _BACKEND_DIRS]
    + [("session-backups", "state/session-backups")]
)

# 确认无代码引用的死文件/空目录，迁移时清理
_DEAD_FILES = [".browse_memory.json"]
_DEAD_EMPTY_DIRS = ["bt-downloads", "bt-watch", "m3u8-downloads"]


def root() -> str:
    # core.config 已导入时以其 APP_ROOT_DIR 为准（测试会动态改它）；
    # config 导入期调用 migrate 时传显式 base，不走这里。
    import sys
    cfg = sys.modules.get("core.config")
    if cfg is not None and getattr(cfg, "APP_ROOT_DIR", ""):
        return cfg.APP_ROOT_DIR
    return default_root()


def _join(cat: str, name: str = "") -> str:
    return os.path.join(root(), cat, name) if name else os.path.join(root(), cat)


def state(name: str = "") -> str:
    return _join("state", name)


def secrets(name: str = "") -> str:
    return _join("secrets", name)


def cache(name: str = "") -> str:
    return _join("cache", name)


def downloads(name: str = "") -> str:
    base = os.path.join(root(), "downloads", "tg")
    return os.path.join(base, name) if name else base


def logs(name: str = "") -> str:
    return _join("logs", name)


def backends(name: str = "") -> str:
    return _join("backends", name)


def _ensure_dirs(base: str) -> None:
    for cat in CATEGORIES:
        os.makedirs(os.path.join(base, cat), exist_ok=True)
    os.makedirs(os.path.join(base, "downloads", "tg"), exist_ok=True)
    try:
        os.chmod(os.path.join(base, "secrets"), 0o700)
    except OSError:
        pass


def _move_with_symlink(base: str, old_rel: str, new_rel: str, report: list) -> None:
    old = os.path.join(base, old_rel)
    new = os.path.join(base, new_rel)
    if os.path.islink(old):
        return
    if os.path.exists(old):
        if os.path.exists(new):
            report.append(f"冲突保留双份: {old_rel} 与 {new_rel} 均存在，未搬")
            return
        os.makedirs(os.path.dirname(new), exist_ok=True)
        shutil.move(old, new)
        report.append(f"搬移: {old_rel} -> {new_rel}")
    if os.path.exists(new) and not os.path.lexists(old):
        # 旧位置留相对软链，外部引用（Java 容器/rqbit unit）继续可用
        try:
            # Windows 上软链目标必须用本地分隔符，否则相对链接解析失败(Errno 22)
            target = os.path.relpath(new, os.path.dirname(old))
            os.symlink(target, old)
        except OSError as e:
            report.append(f"软链失败 {old_rel}: {e}")


def _rebuild_dangling_link(base: str, old_rel: str, new_rel: str,
                            report: list) -> None:
    """启动自检：旧位置软链断了（如旧版 Windows 正斜杠目标）而新目标在，重建它。"""
    old = os.path.join(base, old_rel)
    new = os.path.join(base, new_rel)
    if not os.path.islink(old) or os.path.exists(old):
        return
    if not os.path.exists(new):
        return
    try:
        os.unlink(old)
        os.symlink(os.path.relpath(new, os.path.dirname(old)), old)
        report.append(f"重建软链: {old_rel} -> {new_rel}")
    except OSError as e:
        report.append(f"重建软链失败 {old_rel}: {e}")


def _migrate_downloads(base: str, report: list) -> None:
    """downloads/ 本身变成分类目录，旧落地目录搬到 downloads/tg。"""
    old = os.path.join(base, "downloads")
    tg = os.path.join(old, "tg")
    if os.path.isdir(tg):
        return
    if os.path.isdir(old) and not os.path.islink(old):
        staging = os.path.join(base, ".downloads-migrating")
        if os.path.exists(staging):
            shutil.rmtree(staging, ignore_errors=True)
        os.rename(old, staging)
        os.makedirs(old, exist_ok=True)
        os.rename(staging, tg)
        report.append("搬移: downloads -> downloads/tg")
        _rewrite_download_paths(base, report)
    else:
        os.makedirs(tg, exist_ok=True)


def _rewrite_download_paths(base: str, report: list) -> None:
    """状态 JSON 与 Kurigram 索引里存的旧 downloads 绝对路径改到 downloads/tg。"""
    old_prefix = os.path.join(base, "downloads") + "/"
    new_prefix = os.path.join(base, "downloads", "tg") + "/"
    state_dir = os.path.join(base, "state")
    if os.path.isdir(state_dir):
        for name in os.listdir(state_dir):
            if not name.endswith(".json"):
                continue
            p = os.path.join(state_dir, name)
            try:
                with open(p, "r", encoding="utf-8") as f:
                    text = f.read()
                if old_prefix in text and new_prefix not in text.replace(
                        old_prefix, ""):
                    with open(p, "w", encoding="utf-8") as f:
                        f.write(text.replace(old_prefix, new_prefix))
                    report.append(f"路径改写: state/{name}")
            except OSError:
                pass
    index_db = os.path.join(base, "backends", "backend-kurigram", "index.db")
    if os.path.exists(index_db):
        try:
            import sqlite3
            con = sqlite3.connect(index_db)
            cur = con.execute(
                "UPDATE files SET local_path = REPLACE(local_path, ?, ?) "
                "WHERE local_path LIKE ?",
                (old_prefix, new_prefix, old_prefix + "%"))
            con.commit()
            if cur.rowcount:
                report.append(f"路径改写: kurigram index.db {cur.rowcount} 条")
            con.close()
        except Exception as e:  # noqa: BLE001
            report.append(f"index.db 路径改写失败: {e}")


def _clean_dead(base: str, report: list) -> None:
    for name in _DEAD_FILES:
        p = os.path.join(base, name)
        if os.path.isfile(p) and not os.path.islink(p):
            os.remove(p)
            report.append(f"清死文件: {name}")
    try:
        for name in os.listdir(base):
            if ".tmp." in name and os.path.isfile(os.path.join(base, name)):
                os.remove(os.path.join(base, name))
                report.append(f"清死文件: {name}")
    except OSError:
        pass
    for name in _DEAD_EMPTY_DIRS:
        p = os.path.join(base, name)
        if os.path.isdir(p) and not os.path.islink(p) and not os.listdir(p):
            os.rmdir(p)
            report.append(f"清空目录: {name}")


def migrate(base: str = "") -> list:
    """幂等迁移旧布局到分类目录。返回动作清单（日志与测试用）。"""
    base = base or root()
    report: list = []
    try:
        os.makedirs(base, exist_ok=True)
        _migrate_downloads(base, report)
        _ensure_dirs(base)
        for old_rel, new_rel in MIGRATION_MAP:
            _move_with_symlink(base, old_rel, new_rel, report)
            _rebuild_dangling_link(base, old_rel, new_rel, report)
        _clean_dead(base, report)
        # secrets 权限收紧
        secrets_dir = os.path.join(base, "secrets")
        if os.path.isdir(secrets_dir):
            for name in os.listdir(secrets_dir):
                p = os.path.join(secrets_dir, name)
                if os.path.isfile(p):
                    try:
                        os.chmod(p, 0o600)
                    except OSError:
                        pass
    except Exception as e:  # noqa: BLE001
        log.warning("app-data 迁移异常（不阻断启动）: %s", e)
        report.append(f"异常: {e}")
    for line in report:
        log.info("app-data 迁移: %s", line)
    return report
