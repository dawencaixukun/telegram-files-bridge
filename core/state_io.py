# -*- coding: utf-8 -*-
"""core/state_io.py — 状态 JSON 读写收口。

全仓状态文件统一走这里：读（缺失/损坏抛原异常，调用方按原语义容错）、
原子写（tmp + os.replace，崩溃不留截断 JSON，权限默认 600）。
"""
import json
import os
import threading
import time
import uuid
from typing import Any, Optional


def load_json(path: str) -> Any:
    """读 JSON 文件。FileNotFoundError / json 错误原样抛出。"""
    # errors="surrogatepass"：Linux 非 UTF-8 文件名经 os.scandir 得到孤代理字符名，
    # 写入时以 CESU-8 字节落盘、读回原样还原，避免 UnicodeEncodeError 炸保存路径。
    with open(path, "r", encoding="utf-8", errors="surrogatepass") as f:
        return json.load(f)


def load_json_or(path: str, default: Any = None) -> Any:
    """读 JSON，缺失或损坏返回 default。"""
    try:
        return load_json(path)
    except Exception:
        return default


def save_json(path: str, obj: Any, indent: Optional[int] = None,
              ensure_ascii: bool = False, mode: int = 0o600) -> None:
    """原子写 JSON：tmp 文件写完 os.replace 覆盖，目录自动建。"""
    payload = json.dumps(obj, ensure_ascii=ensure_ascii, indent=indent).encode(
        "utf-8", errors="surrogatepass")
    parent = os.path.dirname(os.path.abspath(path))
    os.makedirs(parent, exist_ok=True)
    # tmp 名带线程号 + 随机后缀：同进程多线程/多协程同写同一文件不互踩同一 tmp。
    tmp = f"{path}.tmp.{os.getpid()}.{threading.get_native_id()}.{uuid.uuid4().hex[:8]}"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, mode)
    try:
        view = memoryview(payload)
        while view:
            written = os.write(fd, view)
            view = view[written:]
        os.fsync(fd)
    finally:
        os.close(fd)
    # os.replace 在 Windows 上对被其它线程瞬时占用的目标会抛 PermissionError，
    # 短暂重试（Linux 上 replace 原子、不会走到重试）；失败则清理 tmp 不留残骸。
    for attempt in range(20):
        try:
            os.replace(tmp, path)
            break
        except PermissionError:
            if attempt == 19:
                try:
                    os.unlink(tmp)
                except OSError:
                    pass
                raise
            time.sleep(0.01 * (attempt + 1))
