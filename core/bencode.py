# -*- coding: utf-8 -*-
"""
core/bencode.py — .torrent 的 Bencode 最小工具（只服务于「补 Tracker」）
=====================================================================
rqbit v9.1.0 的 HTTP API 只能在入队时从 magnet 的 tr= 或 .torrent 的
announce / announce-list 读 Tracker，入队后没有追加 Tracker 的接口。
所以要在交给 rqbit 之前，把配置的 Tracker 写进种子：

  magnet_add_trackers 在 core/rqbit_client.py（磁力是文本，直接拼 tr=）
  torrent_add_trackers 在这里：保留 info 字典的原始字节（info_hash 不变），
  只重写顶层的 announce / announce-list，其余字段原样保留。
"""
import hashlib
from typing import Any, Dict, List, Sequence, Tuple


class BencodeError(ValueError):
    """.torrent 不是合法 Bencode / 缺少必要字段。"""


def _decode_at(buf: bytes, i: int) -> Tuple[Any, int]:
    if i >= len(buf):
        raise BencodeError("数据意外结束")
    c = buf[i:i + 1]
    if c == b"i":
        end = buf.find(b"e", i + 1)
        if end < 0:
            raise BencodeError("整数缺少结束符")
        try:
            return int(buf[i + 1:end]), end + 1
        except ValueError as e:
            raise BencodeError("整数格式不对") from e
    if c == b"l":
        i += 1
        out: List[Any] = []
        while True:
            if i >= len(buf):
                raise BencodeError("列表缺少结束符")
            if buf[i:i + 1] == b"e":
                return out, i + 1
            v, i = _decode_at(buf, i)
            out.append(v)
    if c == b"d":
        i += 1
        out: Dict[bytes, Any] = {}
        while True:
            if i >= len(buf):
                raise BencodeError("字典缺少结束符")
            if buf[i:i + 1] == b"e":
                return out, i + 1
            k, i = _decode_at(buf, i)
            if not isinstance(k, bytes):
                raise BencodeError("字典键必须是字符串")
            v, i = _decode_at(buf, i)
            out[k] = v
    if b"0" <= c <= b"9":
        colon = buf.find(b":", i)
        if colon < 0:
            raise BencodeError("字符串缺少冒号")
        try:
            n = int(buf[i:colon])
        except ValueError as e:
            raise BencodeError("字符串长度格式不对") from e
        start = colon + 1
        end = start + n
        if n < 0 or end > len(buf):
            raise BencodeError("字符串长度越界")
        return buf[start:end], end
    raise BencodeError("无法识别的 Bencode 前缀")


def _bkey(k: Any) -> bytes:
    return k if isinstance(k, bytes) else str(k).encode("utf-8")


def bencode(value: Any) -> bytes:
    if isinstance(value, bool):
        value = int(value)
    if isinstance(value, int):
        return b"i%de" % value
    if isinstance(value, str):
        value = value.encode("utf-8")
    if isinstance(value, (bytes, bytearray)):
        raw = bytes(value)
        return b"%d:%s" % (len(raw), raw)
    if isinstance(value, (list, tuple)):
        return b"l" + b"".join(bencode(v) for v in value) + b"e"
    if isinstance(value, dict):
        items = sorted(((_bkey(k), v) for k, v in value.items()), key=lambda kv: kv[0])
        return b"d" + b"".join(bencode(k) + bencode(v) for k, v in items) + b"e"
    raise BencodeError("不支持的 Bencode 类型: %s" % type(value).__name__)


def _split_top_dict(data: bytes) -> Tuple[List[bytes], Dict[bytes, bytes]]:
    """拆顶层字典：返回 (键顺序, 键 -> 原始 value 字节)。value 不重新编码。"""
    if not data or data[0:1] != b"d":
        raise BencodeError("种子文件顶层不是字典")
    i = 1
    order: List[bytes] = []
    raw: Dict[bytes, bytes] = {}
    while True:
        if i >= len(data):
            raise BencodeError("种子文件缺少结束符")
        if data[i:i + 1] == b"e":
            i += 1
            break
        k, i = _decode_at(data, i)
        if not isinstance(k, bytes):
            raise BencodeError("字典键必须是字符串")
        start = i
        _, i = _decode_at(data, i)
        if k not in raw:
            order.append(k)
        raw[k] = data[start:i]
    if i != len(data):
        raise BencodeError("种子文件尾部有多余数据")
    return order, raw


def _text_list(value: Any) -> List[str]:
    out: List[str] = []
    if isinstance(value, bytes):
        s = value.decode("utf-8", "replace").strip()
        if s:
            out.append(s)
    elif isinstance(value, list):
        for item in value:
            out.extend(_text_list(item))
    return out


def _dedupe(urls: Sequence[str]) -> List[str]:
    out: List[str] = []
    seen = set()
    for u in urls:
        s = str(u or "").strip()
        if not s or s.lower() in seen:
            continue
        seen.add(s.lower())
        out.append(s)
    return out


def torrent_info_hash(data: bytes) -> str:
    """按 BEP 3 算 info_hash：SHA-1(info 字典的原始 Bencode 字节)。"""
    _, raw = _split_top_dict(data)
    info = raw.get(b"info")
    if info is None:
        raise BencodeError("种子缺少 info 字典")
    return hashlib.sha1(info).hexdigest()


def torrent_add_trackers(data: bytes, trackers: Sequence[str]) -> bytes:
    """把 trackers 合并进 .torrent 的 announce / announce-list。

    - 已有 Tracker 保留在前，新增的按配置顺序追加，大小写不敏感去重；
    - 保留原 announce-list 的分层，新增 Tracker 各占一层；
    - info 等其余字段用原始字节回写，info_hash 不变。
    """
    order, raw = _split_top_dict(data)
    tiers: List[List[str]] = []
    announce = ""
    if b"announce" in raw:
        val, _ = _decode_at(raw[b"announce"], 0)
        announce = (_text_list(val) or [""])[0]
    if b"announce-list" in raw:
        val, _ = _decode_at(raw[b"announce-list"], 0)
        if isinstance(val, list):
            for tier in val:
                urls = _dedupe(_text_list(tier))
                if urls:
                    tiers.append(urls)
    if not tiers and announce:
        tiers = [[announce]]

    seen = {u.lower() for tier in tiers for u in tier}
    if announce:
        seen.add(announce.lower())
    changed = False
    for t in trackers or []:
        s = str(t or "").strip()
        if not s or s.lower() in seen:
            continue
        seen.add(s.lower())
        tiers.append([s])
        changed = True

    # 配置里没有可补的 Tracker 且原种子自带 announce-list：原样返回
    if not changed and b"announce-list" in raw:
        return data

    flat = _dedupe([u for tier in tiers for u in tier])
    if not flat:
        return data
    new_raw: Dict[bytes, bytes] = {
        k: raw[k] for k in order if k not in (b"announce", b"announce-list")
    }
    new_raw[b"announce"] = bencode(flat[0])
    new_raw[b"announce-list"] = bencode([[u for u in tier] for tier in tiers])
    out = bytearray(b"d")
    for k in sorted(new_raw):
        out += bencode(k) + new_raw[k]
    out += b"e"
    return bytes(out)
