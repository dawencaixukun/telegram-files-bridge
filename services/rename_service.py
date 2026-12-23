# -*- coding: utf-8 -*-
"""services/rename_service.py — 云端乱码命名：检测、抽帧拟名、确认改名。

流程：扫描云端树挑出乱码/无意义命名的视频 → 队列并发 1 逐个直链分段
抽 4 帧拼图 → OpenAI 兼容视觉模型拟名 → 用户逐个确认后 OpenList 改名
并同步台账。默认不自动改名；本模块没有任何删除文件的路径。
"""
import asyncio
import base64
import hashlib
import logging
import os
import posixpath
import re
import shutil
import tempfile
import time
from typing import Any, Dict, List, Optional, Tuple

import httpx

from core import paths
from core.state_io import load_json_or, save_json
from services.thumb_common import VIDEO_EXTS, ffmpeg_bin, grab_frame

log = logging.getLogger("bridge.rename")

DEFAULT_PROMPT = (
    "你是视频文件命名助手。看这组视频帧，只做元数据提取："
    "1) 画面水印/字幕里的作者名或账号链接（来源站、搬运频道、下载站水印不算作者）；"
    "2) 主要服装；3) 场景。"
    "只输出一个文件名，不要解释、不要身体或动作的露骨描述。"
    "格式：有作者用「作者-服装场景」，无作者用「服装-场景特征」；"
    "认不出作者绝不编造人名。不要带扩展名，不要用 / \\ : * ? \" < > | 字符。"
)

_REFUSAL_HINTS = ("无法处理", "不能处理", "无法完成", "抱歉", "i can't", "i cannot",
                  "unable to", "refuse", "content policy", "不适合")
_SOURCE_HINTS = ("tg搜", "电报搜", "资源来源", "luolcy", "loibus", "sifangktv",
                 "fljcangku", "糖心vlog", "性爱乐园", "snd99x", "@", "http")
_DATE_RE = re.compile(r"^(\d{1,2}月\d{1,2}日|\d{4}[-_]\d{1,2}[-_]\d{1,2}|"
                      r"\d{1,2}[-_.]\d{1,2})([\s(（].*)?$")
_REMARKED_RE = re.compile(r"^[\u4e00-\u9fffA-Za-z]{2,12}[\s_-]?\d{1,3}$")
_HASH_RE = re.compile(r"^[0-9a-fA-F]{16,}$")
_LONG_ID_RE = re.compile(r"^\d{1,3}_\d{10,}$")
_RANDOM_RE = re.compile(r"^[A-Za-z0-9_-]{14,}$")
_SERIAL_RE = re.compile(r"^(img|vid|dsc|mov|proc|trim_head|file|video|"
                        r"download|output|export)[-_ ]?[\w-]*$", re.I)
_NUMERIC_RE = re.compile(r"^[\d\s()（）._~-]+$")


def classify_name(name: str) -> Optional[str]:
    """乱码/无意义命名分类；正常命名返回 None。已备注人名+序号跳过。"""
    stem, ext = posixpath.splitext(str(name or ""))
    if ext.lower() not in VIDEO_EXTS:
        return None
    s = stem.strip()
    if not s:
        return "empty"
    low = s.lower()
    if any(h in low for h in _SOURCE_HINTS) and not re.search(
            r"[\u4e00-\u9fff]{4,}", re.sub(r"(tg搜|电报搜|资源来源|全网优质|丝袜资源)", "", s)):
        # 来源站默认名；带实质中文标题的（如噗噗那批）不算
        if not re.search(r"[\u4e00-\u9fff]{2,}[-—].{2,}", s):
            return "source"
    if _DATE_RE.match(s):
        return "date_only"
    if _REMARKED_RE.match(s) and re.search(r"[\u4e00-\u9fff]", s):
        return None  # 优优1 / 台北娜娜2 这类已备注，不碰
    if _HASH_RE.match(s) or _LONG_ID_RE.match(s) or s.lower().startswith("trim_head_"):
        return "hash"
    if _SERIAL_RE.match(s):
        return "serial"
    if _NUMERIC_RE.match(s) or re.fullmatch(r"\(?\d+\)?(\s*\(\d+\))?", s):
        return "numeric"
    if _RANDOM_RE.match(s) and not re.search(r"[\u4e00-\u9fff]", s):
        letters = sum(c.isalpha() for c in s)
        digits = sum(c.isdigit() for c in s)
        if letters and digits and (sum(c.isupper() for c in s) and
                                   sum(c.islower() for c in s) or digits >= 4):
            return "hash"
    if "%" in s or "�" in s:
        return "mojibake"
    return None


def sanitize_suggestion(raw: str, ext: str) -> str:
    """模型输出 → 安全文件名（带原扩展名）；拒答/垃圾返回空串。"""
    text = str(raw or "").strip()
    if not text or any(h in text.lower() for h in _REFUSAL_HINTS):
        return ""
    # 取第一行，去掉引号/代码块/JSON 壳
    text = text.splitlines()[0].strip().strip("`\"' ")
    m = re.search(r'"(?:name|filename|文件名)"\s*:\s*"([^"]+)"', text)
    if m:
        text = m.group(1)
    text = re.sub(r'[/\\:*?"<>|\x00-\x1f]', "", text).strip(" .")
    stem, e = posixpath.splitext(text)
    if e.lower() in VIDEO_EXTS:
        text = stem
    text = re.sub(r"\s+", "", text)[:80].strip("-_ .")
    if len(text) < 2:
        return ""
    return text + ext.lower()


def dedupe_name(name: str, taken: set) -> str:
    """与已有文件名冲突时加 -2/-3…，不覆盖。"""
    if name.lower() not in taken:
        return name
    stem, ext = posixpath.splitext(name)
    for i in range(2, 1000):
        cand = f"{stem}-{i}{ext}"
        if cand.lower() not in taken:
            return cand
    return name


def build_messages(prompt: str, images_b64: List[str], old_name: str) -> List[Dict[str, Any]]:
    content: List[Dict[str, Any]] = [
        {"type": "text", "text": f"原文件名：{old_name}。按规则只输出新文件名。"}]
    for b64 in images_b64:
        content.append({"type": "image_url",
                        "image_url": {"url": f"data:image/jpeg;base64,{b64}"}})
    return [{"role": "system", "content": prompt},
            {"role": "user", "content": content}]


# ---------------- 配置与状态 ----------------

def _config_file() -> str:
    return paths.state(".rename_config.json")


def _items_file() -> str:
    return paths.state(".rename_items.json")


def _key_file() -> str:
    return paths.secrets(".rename_api_key")


def load_config() -> Dict[str, Any]:
    cfg = load_json_or(_config_file(), {}) or {}
    return {"base_url": str(cfg.get("base_url") or ""),
            "model": str(cfg.get("model") or ""),
            "custom_prompt": str(cfg.get("custom_prompt") or ""),
            "root": str(cfg.get("root") or "")}


def save_config(base_url: str, model: str, custom_prompt: str,
                root: str, api_key: Optional[str] = None) -> None:
    save_json(_config_file(), {"base_url": base_url.strip().rstrip("/"),
                               "model": model.strip(),
                               "custom_prompt": custom_prompt,
                               "root": root.strip()})
    if api_key:  # 空 = 不改旧 key；key 只存 secrets 600，永不回显
        os.makedirs(os.path.dirname(_key_file()), exist_ok=True)
        fd = os.open(_key_file(), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        try:
            os.write(fd, api_key.strip().encode())
        finally:
            os.close(fd)
        os.chmod(_key_file(), 0o600)


def _api_key() -> str:
    try:
        with open(_key_file(), encoding="utf-8") as f:
            return f.read().strip()
    except OSError:
        return ""


def public_config() -> Dict[str, Any]:
    cfg = load_config()
    cfg["has_key"] = bool(_api_key())
    cfg["default_prompt"] = DEFAULT_PROMPT
    return cfg


_items: List[Dict[str, Any]] = []
_items_loaded = False
_queue_task: Optional[asyncio.Task] = None
_queue_state = {"running": False, "paused_disk": False, "current": ""}


def load_items() -> List[Dict[str, Any]]:
    global _items, _items_loaded
    if not _items_loaded:
        _items_loaded = True
        raw = load_json_or(_items_file(), [])
        _items = [r for r in raw if isinstance(r, dict)] if isinstance(raw, list) else []
    return _items


def _save_items() -> None:
    save_json(_items_file(), _items)


def _item_id(path: str) -> str:
    return hashlib.sha1(path.encode()).hexdigest()[:16]


def default_root() -> str:
    cfg_root = load_config()["root"]
    if cfg_root:
        return cfg_root
    try:
        from core.state import _ARCHIVE_CONFIG
        d = str(_ARCHIVE_CONFIG.get("defaultDir") or "").strip()
        if d and d != "/":
            return d
    except Exception:
        pass
    return "/onedrive/yello"


async def scan(root: str = "") -> Dict[str, Any]:
    """扫描云端树，刷新乱码清单（保留已有拟名/状态）。"""
    from services.openlist_service import _openlist_tree_index
    root = (root or default_root()).strip()
    idx = await _openlist_tree_index(root, block=True, timeout=120)
    if not idx or not idx.get("ok"):
        return {"ok": False, "message": "云端扫描失败（OpenList 未就绪或超时）"}
    old = {r["path"]: r for r in load_items()}
    items, skipped = [], 0
    for path, size in sorted((idx.get("files") or {}).items()):
        name = posixpath.basename(path)
        cat = classify_name(name)
        if cat is None:
            if posixpath.splitext(name)[1].lower() in VIDEO_EXTS:
                skipped += 1
            continue
        prev = old.get(path, {})
        items.append({"id": _item_id(path), "path": path, "name": name,
                      "size": int(size or 0), "category": cat,
                      "status": prev.get("status") or "pending",
                      "suggested": prev.get("suggested") or "",
                      "error": prev.get("error") or "",
                      "updated": prev.get("updated") or 0})
    global _items
    _items = items
    _save_items()
    return {"ok": True, "root": root, "total": len(items),
            "skipped_normal": skipped, "complete": bool(idx.get("complete"))}


# ---------------- 抽帧与模型 ----------------

async def _duration(bin_path: str, src: str) -> float:
    probe = shutil.which("ffprobe") or ""
    if not probe:
        return 0.0
    try:
        proc = await asyncio.create_subprocess_exec(
            probe, "-v", "error", "-show_entries", "format=duration",
            "-of", "csv=p=0", src, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL)
        out, _ = await asyncio.wait_for(proc.communicate(), timeout=30)
        return float(out.decode().strip() or 0)
    except Exception:
        return 0.0


async def extract_montage(remote_path: str) -> List[bytes]:
    """直链 Range 分段抽 4 帧拼 2x2 图；拼图失败退回多张单帧。临时文件用完删。"""
    from services.openlist_service import openlist_stream_url
    res = await openlist_stream_url(remote_path)
    url = ""
    if isinstance(res, dict):
        url = str(res.get("url") or "")
        if url == str(res.get("directUrl") or ""):
            url = ""
    bin_path = ffmpeg_bin()
    if not url or not bin_path:
        return []
    dur = await _duration(bin_path, url)
    seeks = [dur * f for f in (0.1, 0.25, 0.5, 0.75)] if dur > 20 else [5, 15, 30, 60]
    with tempfile.TemporaryDirectory(prefix="rename-frames-") as td:
        frames = []
        for i, seek in enumerate(seeks):
            dst = os.path.join(td, f"{i}.jpg")
            if await grab_frame(bin_path, url, dst, round(seek, 2), 30):
                frames.append(dst)
        if not frames:
            return []
        if len(frames) >= 2:
            montage = os.path.join(td, "montage.jpg")
            inputs = []
            for f in frames:
                inputs += ["-i", f]
            layout = "|".join(f"{(i % 2) * 640}_{(i // 2) * 360}"
                               for i in range(len(frames)))
            try:
                proc = await asyncio.create_subprocess_exec(
                    bin_path, "-hide_banner", "-loglevel", "error", "-y",
                    *inputs, "-filter_complex",
                    f"xstack=inputs={len(frames)}:layout={layout}",
                    "-frames:v", "1", "-q:v", "4", montage,
                    stdout=asyncio.subprocess.DEVNULL,
                    stderr=asyncio.subprocess.DEVNULL)
                await asyncio.wait_for(proc.wait(), timeout=30)
                if proc.returncode == 0 and os.path.getsize(montage) > 0:
                    with open(montage, "rb") as fh:
                        return [fh.read()]
            except Exception:
                pass
        out = []
        for f in frames:
            with open(f, "rb") as fh:
                out.append(fh.read())
        return out


async def call_model(images: List[bytes], old_name: str) -> str:
    cfg = load_config()
    if not cfg["base_url"] or not cfg["model"]:
        raise RuntimeError("未配置视觉模型（base_url/model）")
    prompt = cfg["custom_prompt"].strip() or DEFAULT_PROMPT
    b64 = [base64.b64encode(b).decode() for b in images]
    headers = {"Content-Type": "application/json"}
    if _api_key():
        headers["Authorization"] = f"Bearer {_api_key()}"
    async with httpx.AsyncClient(timeout=120) as client:
        resp = await client.post(
            cfg["base_url"].rstrip("/") + "/chat/completions",
            json={"model": cfg["model"], "temperature": 0.2,
                  "messages": build_messages(prompt, b64, old_name)},
            headers=headers)
    if resp.status_code != 200:
        raise RuntimeError(f"模型返回 {resp.status_code}")
    data = resp.json()
    return str(data["choices"][0]["message"]["content"] or "")


def _disk_paused() -> bool:
    try:
        usage = shutil.disk_usage(paths.root())
        return usage.free < 500 * 1024 * 1024 or usage.used / usage.total > 0.95
    except OSError:
        return False


async def _process_one(item: Dict[str, Any], taken: set) -> None:
    item["status"] = "running"
    _save_items()
    try:
        images = await asyncio.wait_for(extract_montage(item["path"]), timeout=180)
        if not images:
            raise RuntimeError("抽帧失败")
        raw = await call_model(images, item["name"])
        ext = posixpath.splitext(item["name"])[1]
        name = sanitize_suggestion(raw, ext)
        if not name:
            raise RuntimeError("模型拒答或输出不可用，可重试或换模型/提示词")
        item["suggested"] = dedupe_name(name, taken)
        taken.add(item["suggested"].lower())
        item["status"] = "suggested"
        item["error"] = ""
    except Exception as e:  # 失败不阻塞队列
        item["status"] = "failed"
        item["error"] = str(e)[:200]
    item["updated"] = int(time.time())
    _save_items()


async def _queue_run() -> None:
    _queue_state["running"] = True
    try:
        taken = {r["name"].lower() for r in load_items()}
        taken |= {r["suggested"].lower() for r in load_items() if r.get("suggested")}
        for item in list(load_items()):
            if item["status"] not in ("pending", "failed"):
                continue
            while _disk_paused():  # 磁盘水位暂停，恢复自动继续
                _queue_state["paused_disk"] = True
                await asyncio.sleep(30)
            _queue_state["paused_disk"] = False
            _queue_state["current"] = item["name"]
            await _process_one(item, taken)  # 并发 1 逐个
            await asyncio.sleep(1)
    finally:
        _queue_state.update(running=False, current="", paused_disk=False)


def start_queue() -> Dict[str, Any]:
    global _queue_task
    if _queue_task and not _queue_task.done():
        return {"ok": True, "message": "拟名队列已在运行"}
    _queue_task = asyncio.create_task(_queue_run())
    return {"ok": True, "message": "拟名队列已启动（并发 1）"}


def queue_status() -> Dict[str, Any]:
    items = load_items()
    counts: Dict[str, int] = {}
    for r in items:
        counts[r["status"]] = counts.get(r["status"], 0) + 1
    return {"counts": counts, **_queue_state}


# ---------------- 确认改名 ----------------

def sync_ledger(old_path: str, new_path: str, new_name: str) -> Tuple[int, int]:
    """台账同步：archive_jobs + storage_index。返回 (jobs, index) 更新数。"""
    jobs_changed = 0
    try:
        from core.state import _ARCHIVE_JOBS, _archive_save
        old_name = posixpath.basename(old_path)
        for j in _ARCHIVE_JOBS.values():
            if str(j.get("remote_path") or "").replace("\\", "/").lower() == old_path.lower():
                j["remote_path"] = new_path
                if str(j.get("filename") or "") == old_name:
                    j["filename"] = new_name
                if str(j.get("raw_filename") or "") == old_name:
                    j["raw_filename"] = new_name
                jobs_changed += 1
        if jobs_changed:
            _archive_save()
    except Exception as e:
        log.warning("rename 台账 archive_jobs 同步失败: %s", e)
    index_changed = 0
    try:
        from services.storage_provider import storage_index
        storage_index.load()
        for uid, row in list(storage_index._rows.items()):
            if str(row.get("path") or "").lower() == old_path.lower():
                storage_index.remember(uid, new_path, name=new_name)
                index_changed += 1
        if index_changed:
            storage_index.save(force=True)
    except Exception as e:
        log.warning("rename 台账 storage_index 同步失败: %s", e)
    return jobs_changed, index_changed


async def confirm_rename(item_id: str, new_name: str) -> Dict[str, Any]:
    """用户确认后才改名：冲突预检 → OpenList rename → 台账同步。绝不删除。"""
    item = next((r for r in load_items() if r["id"] == item_id), None)
    if not item:
        return {"ok": False, "message": "条目不存在，请重新扫描"}
    ext = posixpath.splitext(item["name"])[1]
    clean = sanitize_suggestion(new_name, ext)
    if not clean:
        return {"ok": False, "message": "新文件名不合法"}
    parent = posixpath.dirname(item["path"])
    new_path = posixpath.join(parent, clean)
    import importlib
    ol = importlib.import_module("services.openlist_service")
    token = await ol._openlist_token()
    code, content, _ = await ol._openlist_list_all(token, parent)
    if code == 200 and clean.lower() in {
            str(c.get("name") or "").lower() for c in content}:
        return {"ok": False, "message": f"同目录已有「{clean}」，请换名"}
    resp = await ol._openlist_client.post(
        "/api/fs/rename", json={"path": item["path"], "name": clean},
        headers={"Authorization": token})
    code, _data, msg = ol._openlist_env(resp)
    if resp.status_code != 200 or code != 200:
        return {"ok": False, "message": f"改名失败: {msg or code}"}
    jobs, index = sync_ledger(item["path"], new_path, clean)
    item.update(path=new_path, name=clean, suggested="", status="done",
                error="", updated=int(time.time()))
    _save_items()
    return {"ok": True, "newPath": new_path, "updatedJobs": jobs,
            "updatedIndex": index, "message": f"已改名「{clean}」"}
