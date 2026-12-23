# -*- coding: utf-8 -*-
"""core/state_io.py — 状态 JSON 读写收口。

全仓状态文件统一走这里：读（缺失/损坏抛原异常，调用方按原语义容错）、
原子写（tmp + os.replace，崩溃不留截断 JSON，权限默认 600）。
"""
import json
import os
from typing import Any, Optional


def load_json(path: str) -> Any:
    """读 JSON 文件。FileNotFoundError / json 错误原样抛出。"""
    with open(path, "r", encoding="utf-8") as f:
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
    payload = json.dumps(obj, ensure_ascii=ensure_ascii, indent=indent).encode("utf-8")
    parent = os.path.dirname(os.path.abspath(path))
    os.makedirs(parent, exist_ok=True)
    tmp = f"{path}.tmp.{os.getpid()}"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, mode)
    try:
        os.write(fd, payload)
    finally:
        os.close(fd)
    os.replace(tmp, path)
