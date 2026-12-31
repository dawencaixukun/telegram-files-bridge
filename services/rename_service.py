# -*- coding: utf-8 -*-
"""services/rename_service.py — 乱码命名：检测、抽帧拟名、确认改名。

扫描来源二选一（默认云端）：云端走 OpenList 递归树、直链分段抽帧、
OpenList 改名；本地扫 downloads/tg 落地目录、本地 ffmpeg 抽帧、本地
文件 rename。队列并发 1 逐个抽 4 帧拼图 → OpenAI 兼容视觉模型拟名 →
用户逐个确认后改名并同步台账。默认不自动改名；本模块没有任何删除
文件的路径。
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
from urllib.parse import quote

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
                 "fljcangku", "糖心vlog", "性爱乐园", "snd99x", "@", "http",
                 "看更多影片", "更多影片", "看更多", "点击下载", "点击查看", "免费观看")
_SOURCE_FILLER_RE = re.compile(
    r"(tg搜|电报搜|资源来源|全网优质|丝袜资源|看更多影片|更多影片|看更多|"
    r"点击下载|点击查看|免费观看|最新地址|永久地址)")
# 录屏/截图分段名：ScreenRecording_20250101-123456、屏幕录制 2024-05-01 12.30.45、录屏 3
_RECORDING_RE = re.compile(
    r"^(?:screen[\s_-]?record(?:ing)?|screen[\s_-]?capture|屏幕录制|屏幕录像|录屏|"
    r"replay|record(?:ing)?)"
    r"(?:[\s_-]*(?:at|am|pm)?[\s_-]*\d{1,4}(?:[-_.:]\d{1,4})*)*$", re.I)
# 重复下载后缀：(1)、（2）、- 副本、copy 2、_3、-3
_DUP_SUFFIX_RE = re.compile(
    r"^(.*?)(?:\s*[\(（]\d+[\)）]|[\s_-]*(?:副本|copy)(?:\s*\d+)?|[\s_-]+\d{1,3})$",
    re.I)
# 括号编号后缀（「 (1)」「（1）」）：下载重名副本标记，只是尾巴——判本体前先剥掉，
# 本体干净就跳过、仍乱记本体原因（不再单独归 dup_suffix）
_BRACKET_DUP_RE = re.compile(r"[\s_]*[\(（]\d+[\)）]$")
# 录屏分段名（云端真实样本）：
#   824是小桃呢-00.00.00.000-00.08.18.382-seg1.mp4
#   Joioio_犬九.-00.11.19.570-00.22.41.451-seg2.mp4
# 两段「时.分.秒.毫秒」时间戳 + 可选 segN，任意前缀（作者名）都算。
_SEGMENT_RE = re.compile(
    r"(?:^|[-_\s])\d{1,2}(?:\.\d{2,3}){2,3}"
    r"[-_\s]+\d{1,2}(?:\.\d{2,3}){2,3}(?:[-_\s]*seg[-_\s]?\d+)?$", re.I)
_DATE_RE = re.compile(r"^(\d{1,2}月\d{1,2}日|\d{4}[-_]\d{1,2}[-_]\d{1,2}|"
                      r"\d{1,2}[-_.]\d{1,2})([\s(（].*)?$")
_REMARKED_RE = re.compile(r"^[\u4e00-\u9fffA-Za-z]{2,12}[\s_-]?\d{1,3}$")
_HASH_RE = re.compile(r"^[0-9a-fA-F]{16,}$")
_LONG_ID_RE = re.compile(r"^\d{1,3}_\d{10,}$")
_RANDOM_RE = re.compile(r"^[A-Za-z0-9_-]{14,}$")
_SERIAL_RE = re.compile(r"^(img|vid|dsc|mov|proc|trim_head|file|video|"
                        r"download|output|export)[-_ ]?[\w-]*$", re.I)
_NUMERIC_RE = re.compile(r"^[\d\s()（）._~-]+$")
# TG file_id 式：可选中文通用前缀 + file_id 前缀（大小写敏感）+ 随机串。
# 如「文件 AgADHQYAAl8nyEc」；带实质描述的（如…-台北娜娜）整串不匹配不误判。
_TG_FILE_ID_RE = re.compile(
    r"^(?:(?:文件|视频|影片|录像|录影|媒体|附件|下载)[\s_：:-]*)?"
    r"(?:AgAD|BQAD|BAAD|AQAD|AgAC|BQAC|BAAC|AQAC|AwAD|AwAC|CQAD|DQAD|"
    r"CAAD|CgAD|EgAD)[A-Za-z0-9_-]{6,}"
    r"(?:\s*[\(（]\d+[\)）])?$")
# 无意义通用名 + 可选序号，如「我的视频 (1)」「未命名2」「新建视频」
_GENERIC_RE = re.compile(
    r"^(?:我的(?:视频|影片|文件|录像)|未命名(?:视频|影片|文件)?|"
    r"新建(?:视频|影片|文件)|新视频|视频|影片|录像|文件|"
    r"untitled(?:\s+video)?|my\s+video|new\s+video)"
    r"[\s_-]*(?:[\(（]\d+[\)）]|\d{1,3})?$", re.I)
# hashtag 堆叠：#标签 本身不算标题。去掉标签后只剩平台/通用词
# （如「推特 #一口白桃七 #白丝 #骑乘..._2」）或空无一物即乱码；
# 作者-描述式实质标题带标签后缀（如「台北娜娜-红色高跟鞋 #白丝」）不误判。
_HASHTAG_RE = re.compile(r"[#＃][^\s#＃]+")
_HASHTAG_FILLER = ("看更多影片", "更多影片", "看更多", "点击查看", "点击下载", "免费观看",
                   "最新地址", "永久地址", "推特", "twitter", "微博", "抖音", "小红书", "telegram",
                   "onlyfans", "视频", "影片", "录像", "文件", "资源",
                   "搬运", "转载", "分享", "合集", "tg", "x", "of")
_RARE_BIGRAMS = ("rz", "zr", "nm", "qx", "xq", "xj", "jx", "zj", "jz",
                 "vx", "xv", "xz", "zx", "qb", "qf", "qg", "qk", "qv",
                 "bq", "fq", "gq", "kq", "vq", "bn", "fg", "gj", "hq",
                 "jq", "pq", "wq", "yq", "zq")


def _is_lowercase_random(s: str) -> bool:
    """纯小写随机串（如 rrzaihanm）：多信号叠加才判定，防误判人名。

    带下划线/数字/连字符的作者名（olive_emmm、jenny123）不进此规则；
    jennypinky、christina、annabelle、katarzyna 这类正常英文名至多
    命中 1 个信号，要求 >=2 个才算随机串。
    """
    if not re.fullmatch(r"[a-z]{7,20}", s):
        return False
    vowels = sum(c in "aeiou" for c in s)
    # y 按元音处理，避免 jennypinky 的 nnyp 被算成辅音簇
    clusters = [len(c) for c in re.findall(r"[^aeiouy]+", s)]
    signals = 0
    if clusters and max(clusters) >= 3:
        signals += 1
    if s[0] == s[1] and s[0] not in "aeiouy":
        signals += 1  # rr/zz 开头，人名极少
    if any(b in s for b in _RARE_BIGRAMS):
        signals += 1
    if vowels / len(s) < 0.25:
        signals += 1
    if not any(c in "aeiou" for c in s[:4]) or \
            not any(c in "aeiou" for c in s[-4:]):
        signals += 1
    return signals >= 2


def _meaningful_len(s: str) -> int:
    return len(re.findall(r"[\u4e00-\u9fffA-Za-z0-9]", s))


def _classify_hashtag(s: str) -> Optional[str]:
    """含 #标签 时的判定：返回 "hashtag" / None（放行）/ ""（无标签）。

    - 已备注人名+序号（标签外部分）跳过，不碰；
    - 作者-描述式实质标题、或足够长的描述带标签后缀，放行不误判；
    - 其余：>=2 个标签堆叠、或单标签且无实质描述，判乱码。
    """
    tags = _HASHTAG_RE.findall(s)
    if not tags:
        return ""
    rest = _HASHTAG_RE.sub(" ", s)
    # 去掉尾部序号/省略号等下载残留：..._2、(2)、_2、-2
    rest = re.sub(r"[\s._\-—…·]*(?:[\(（]\d+[\)）]|_\d+)?[\s._\-—…·]*$",
                  "", rest.strip())
    rest = rest.strip(" \t-_—–·.,，。:：;；()（）[]【】")
    if _REMARKED_RE.match(rest) and re.search(r"[\u4e00-\u9fff]", rest):
        return None  # 优优1 #白丝 这类已备注，不碰
    # 剔除平台/通用填充词后看还剩多少实质内容
    core = rest
    for filler in _HASHTAG_FILLER:
        if filler.isascii():  # x/of/tg 只剔独立词，不啃英文名内部字母
            core = re.sub(rf"(?<![A-Za-z]){re.escape(filler)}(?![A-Za-z])",
                          " ", core, flags=re.I)
        else:
            core = core.replace(filler, " ")
    core = core.strip(" \t-_—–·.,，。:：;；()（）[]【】")
    # 作者-描述：分隔符两侧都有实质内容（填充词已剔，推特-白丝 不算）
    parts = [p.strip() for p in re.split(r"[-—–]", core) if p.strip()]
    if len(parts) >= 2 and all(_meaningful_len(p) >= 2 for p in parts[:2]) \
            and _meaningful_len(core) >= 5:
        return None
    if _meaningful_len(core) >= 6:
        return None  # 足够长的实质描述带标签后缀
    return "hashtag"


def _is_underscore_stack(s: str) -> bool:
    """下划线堆叠名：没有「作者-描述」的连字符，却被下划线切成 3 段以上。

    真实样本（TG 转发的旧备注名）：
    「cocopie0218_最新作品_脸逼同框天然巨乳高颜值女神_sosoe_mp4 2.mp4」。
    作者-描述式规格名（含 - / — / –）不进本规则，
    「你的kk-儿子用骚妈的内裤打飞机被抓包_黑丝高跟老师的淫语课外辅导 1」不误判。
    """
    if any(ch in s for ch in "-—–"):
        return False
    parts = [p for p in s.split("_") if p.strip()]
    return len(parts) >= 3 and len(s) >= 8


# ---------------- 命名规格模板（owner 自定义） ----------------
# 模板用花括号占位符 {作者} / {描述}，其余字符（含分隔符 -、固定前缀）按字面匹配；
# 不符合规格的才算乱码候选，交给 AI 按规格拟名。空模板 = 用下面内置乱码判定规则。
_SPEC_PLACEHOLDER_RE = re.compile(r"\{([^{}]*)\}")
_SPEC_TOKEN_RE = re.compile(r"\{(作者|描述)\}")
_SPEC_TOKENS = ("作者", "描述")
_SPEC_AUTHOR_RE = r"(?=[^\-—–]*\S)[^\-—–]+"  # 作者段：至少 1 个非空白字符、可含空格（Ms Ahri），但不含 -/—/–
_SPEC_DESC_RE = r".+"
_SPEC_SEP_CHUNK_RE = re.compile(r"\s*[-—–]\s*")


def _spec_literal_pat(chunk: str) -> str:
    r"""模板字面段 → 正则：分隔符 -/—/– 两侧的空格放宽为 \s*（「七崽 - Cos」也算符合），
    其余字符原样字面匹配。"""
    out = []
    for part in _SPEC_SEP_CHUNK_RE.split(chunk):
        out.append(re.escape(part))
    # split 丢了分隔符本身，按 chunk 里分隔符出现次数补回 \s*[-—–]\s*
    seps = _SPEC_SEP_CHUNK_RE.findall(chunk)
    pat = out[0]
    for sep, part in zip(seps, out[1:]):
        pat += r"\s*[-—–]\s*" + part
    return pat


def spec_templates(spec: Any) -> List[str]:
    """把配置里的命名规格拆成模板列表：一行一个模板（老单模板配置自动兼容为一行）。"""
    return [ln.strip() for ln in str(spec or "").splitlines() if ln.strip()]


def _spec_error_detail(spec: Any):
    """裁决二结构化版：(错误文案, 出错行有效序|None)。
    行号=trim去空后有效序(1-based)，只要有错必带「第N行：」前缀；与 errorRow 同源同值，
    前端标红只认 errorRow、不许解析文案。"""
    todo = [ln.strip() for ln in str(spec or "").splitlines() if ln.strip()]
    for eff_idx, s in enumerate(todo, 1):
        prefix = f"第{eff_idx}行："
        for ph in _SPEC_PLACEHOLDER_RE.findall(s):
            if ph not in _SPEC_TOKENS:
                return f"{prefix}不认识的占位符 {{{ph}}}，只支持 {{作者}} {{描述}}", eff_idx
        if not any(tok in s for tok in _SPEC_TOKENS):
            return f"{prefix}模板至少要包含一个占位符 {{作者}} 或 {{描述}}", eff_idx
    return "", None


def spec_error(spec: Any) -> str:
    """校验命名规格模板（可多行，一行一个）；合法（含留空）返回 ""，否则返回中文错误文案。
    行号为有效序（见 _spec_error_detail）。不成对的单个 { / } 当字面量，不报错。"""
    msg, _row = _spec_error_detail(spec)
    return msg


def spec_matches(name: str, spec: str) -> bool:
    r"""文件名是否符合任一命名规格模板（多模板一行一个，符合任意一个即算合规）：
    去扩展名 + strip 后整串锚定匹配。字面量 re.escape（分隔符 -/—/– 两侧空格放宽
    为 \s*），{作者} 可含空格但不含 -/—/– 且至少一个非空白字符，{描述} .+，
    大小写敏感。成对的 {作者}/{描述} 才是占位符，不成对的 { / } 当字面量。
    空模板 / 任一行非法 → 视为未启用规格，一律返回 False。"""
    s = str(spec or "")
    if not s.strip() or spec_error(s):
        return False
    return any(_spec_matches_one(name, tpl) for tpl in spec_templates(s))


def _spec_matches_one(name: str, s: str) -> bool:
    """单个命名规格模板的整串锚定匹配（见 spec_matches 的口径说明）。"""
    stem, _ext = posixpath.splitext(str(name or ""))
    target = stem.strip()
    parts: List[str] = []
    pos = 0
    for m in _SPEC_TOKEN_RE.finditer(s):
        parts.append(_spec_literal_pat(s[pos:m.start()]))
        parts.append(_SPEC_AUTHOR_RE if m.group(1) == "作者" else _SPEC_DESC_RE)
        pos = m.end()
    parts.append(_spec_literal_pat(s[pos:]))
    try:
        return re.fullmatch("".join(parts), target, flags=re.DOTALL) is not None
    except re.error:
        return False


def _classify_builtin(name: str, spec: str = "") -> Optional[str]:
    """内置乱码判定规则本体；返回细分原因或 None。"""
    stem, ext = posixpath.splitext(str(name or ""))
    # 无扩展名的 TG 文件（如「文件 AgADHQYAAl8nyEc」）也要能识别；其它扩展名照旧跳过
    if ext and ext.lower() not in VIDEO_EXTS:
        return None
    s = stem.strip()
    if not s:
        return "empty"
    # 先剥尾再判本体（designer 裁决 2026-12-29）：下载副本括号后缀「 (1)」「（6）」只是尾巴，
    # 剥掉后对本体判乱码规则——本体干净直接跳过（好名+(1) 不进 AI 队列），本体仍乱则
    # 返回本体细分原因（录屏分段/来源，(1) 不单独成因）。剥空了就不剥。
    for _ in range(3):
        m = _BRACKET_DUP_RE.search(s)
        if not m or not s[:m.start()].strip():
            break
        s = s[:m.start()].rstrip()
    low = s.lower()
    if any(h in low for h in _SOURCE_HINTS) and not re.search(
            r"[\u4e00-\u9fff]{4,}", _SOURCE_FILLER_RE.sub("", s)):
        # 来源站默认名；带实质中文标题的（如噗噗那批）不算
        if not re.search(r"[\u4e00-\u9fff]{2,}[-—].{2,}", s):
            return "source"
    if _RECORDING_RE.match(s) or _SEGMENT_RE.search(s):
        return "recording"
    if _DATE_RE.match(s):
        return "date_only"
    if _TG_FILE_ID_RE.match(s):
        return "tg_file_id"
    if _GENERIC_RE.match(s):
        return "generic"  # 须在已备注跳过前：未命名2 不是人名备注
    hashtag = _classify_hashtag(s)
    if hashtag != "":
        return hashtag  # hashtag 乱码，或实质标题/已备注带标签后缀放行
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
    if _is_lowercase_random(s):
        return "random"
    if "%" in s or "�" in s:
        return "mojibake"
    if _is_underscore_stack(s):
        return "underscore"
    dup = _DUP_SUFFIX_RE.match(s)
    if dup and dup.group(1).strip():
        # 括号编号尾已在函数开头剥掉，这里只剩 - 副本 / copy / _2 / -3 类尾缀：
        # 本体干净 → 跳过；本体仍乱 → dup_suffix（本体毛病由本体规则已在上方判过，
        # 走到这里说明本体在带尾缀形态下未命中、剥尾后却命中了乱名规则）
        if classify_name(dup.group(1).strip() + (ext or ".mp4"), spec) is not None:
            return "dup_suffix"  # 乱名 + 重复下载后缀，如 xxx_2 / xxx - 副本
    return None


def classify_name(name: str, spec: str = "") -> Optional[str]:
    """乱码/无意义命名分类；正常命名返回 None。已备注人名+序号跳过。

    先判内置明确乱名（designer 裁决，gtask_2359364570）：命中内置规则 →
    返回细分原因（recording/numeric/tg_file_id/source/underscore…），
    括号副本尾「 (1)」先剥掉判本体：本体干净跳过、本体乱记本体原因；
    不因为符合自定义规格模板就放行；内置未命中再看规格——spec 非空且合法时，
    符合规格 → None（跳过），不符合 → "spec"（不符合规格，交给 AI 按规格拟名）。
    spec 留空或非法 → 与原来内置规则完全一致。
    """
    s = str(spec or "")
    active = bool(s.strip()) and not spec_error(s)
    cat = _classify_builtin(name, s if active else "")
    if cat is not None:
        return cat
    if active and not spec_matches(name, s):
        return "spec"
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
    """与已有文件名冲突时加 -2/-3…，不覆盖。

    穷举（-2..-999）全被占用时抛 ValueError 而非静默返回原名——返回会撞车的名字
    会让调用方（如 _vision_one 已在 try 内，条目判 failed 并提示）无声覆盖同名文件。
    """
    if name.lower() not in taken:
        return name
    stem, ext = posixpath.splitext(name)
    for i in range(2, 1000):
        cand = f"{stem}-{i}{ext}"
        if cand.lower() not in taken:
            return cand
    raise ValueError(f"同名文件过多（-2..-999 均被占用），无法生成不冲突的新名：{name}")


def spec_instruction(spec: Any) -> str:
    """命名规格模板 → 给模型的硬指令；空/非法模板返回 ""（不加任何指令）。"""
    tpls = spec_templates(spec)
    if not tpls or spec_error(spec):
        return ""
    if len(tpls) == 1:
        head = f"新文件名必须严格符合命名规格模板：`{tpls[0]}`。"
    else:
        head = ("新文件名必须严格符合以下命名规格模板中的任意一个："
                + "；".join(f"`{x}`" for x in tpls) + "。")
    return (
        head
        + "把 {作者} 换成识别出的作者名（认不出就按原提示词写法，绝不编造人名），"
        "把 {描述} 换成服装+场景简述；"
        "模板里其它文字和分隔符（例如固定前缀「优优-」和「-」）必须原样保留；"
        "严格按模板结构输出，只输出一个文件名，带原扩展名，不要解释。"
    )


def build_messages(prompt: str, images_b64: List[str], old_name: str,
                   spec: str = "") -> List[Dict[str, Any]]:
    extra = spec_instruction(spec)
    system_prompt = f"{prompt}\n\n{extra}" if extra else prompt
    content: List[Dict[str, Any]] = [
        {"type": "text", "text": f"原文件名：{old_name}。按规则只输出新文件名。"}]
    for b64 in images_b64:
        content.append({"type": "image_url",
                        "image_url": {"url": f"data:image/jpeg;base64,{b64}"}})
    return [{"role": "system", "content": system_prompt},
            {"role": "user", "content": content}]


# ---------------- 配置与状态 ----------------

def _config_file() -> str:
    return paths.state(".rename_config.json")


def _items_file() -> str:
    return paths.state(".rename_items.json")


def _key_file() -> str:
    return paths.secrets(".rename_api_key")


SOURCES = ("cloud", "local")


def _norm_source(source: Any) -> str:
    """来源归一：只有 local 是本地，其余（含旧配置无此字段）默认云端。"""
    return "local" if str(source or "").strip().lower() == "local" else "cloud"


def load_config() -> Dict[str, Any]:
    cfg = load_json_or(_config_file(), {}) or {}
    return {"base_url": str(cfg.get("base_url") or ""),
            "model": str(cfg.get("model") or ""),
            "custom_prompt": str(cfg.get("custom_prompt") or ""),
            "root": str(cfg.get("root") or ""),
            "local_root": str(cfg.get("local_root") or ""),
            "source": _norm_source(cfg.get("source")),
            "name_spec": str(cfg.get("name_spec") or "")}


def save_config(base_url: Optional[str] = None, model: Optional[str] = None,
                custom_prompt: Optional[str] = None,
                root: Optional[str] = None, api_key: Optional[str] = None,
                source: Optional[str] = None,
                local_root: Optional[str] = None,
                name_spec: Optional[str] = None) -> None:
    # 部分保存：None = 保留已存值。视觉模型在设置页、扫描目录在乱码页，
    # 两处各存各的字段，互不覆盖；显式传空字符串才是清空。
    old = load_config()
    if base_url is None:
        base_url = old["base_url"]
    if model is None:
        model = old["model"]
    if custom_prompt is None:
        custom_prompt = old["custom_prompt"]
    if root is None:
        root = old["root"]
    if source is None:
        source = old["source"]
    if local_root is None:  # 云端/本地目录各记各的，互不覆盖
        local_root = old["local_root"]
    if name_spec is None:  # 命名规格模板：None = 不改已存值，"" = 清空回内置规则
        name_spec = old["name_spec"]
    save_json(_config_file(), {"base_url": base_url.strip().rstrip("/"),
                               "model": model.strip(),
                               "custom_prompt": custom_prompt,
                               "root": normalize_cloud_dir(root) if root.strip() else "",
                               "local_root": local_root.strip(),
                               "source": _norm_source(source),
                               "name_spec": str(name_spec).strip()})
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
    cfg["root"] = cfg["root"] or archive_default_root()
    cfg["local_root"] = cfg["local_root"] or local_root()
    cfg["has_key"] = bool(_api_key())
    cfg["default_prompt"] = DEFAULT_PROMPT
    return cfg


def _vision_missing() -> List[str]:
    """视觉模型配置缺项（中文名）。空列表 = 可跑拟名；key 也校验（拉模型/调模型都要）。"""
    cfg = load_config()
    missing = []
    if not cfg["base_url"].strip():
        missing.append("Base URL")
    if not cfg["model"].strip():
        missing.append("模型")
    if not _api_key():
        missing.append("API Key")
    return missing


def _vision_error(missing: List[str]) -> str:
    return ("未配置视觉模型：缺少 " + " / ".join(missing)
            + "，请先到设置页保存视觉模型再开始拟名")


_items: List[Dict[str, Any]] = []
_items_loaded = False
_queue_task: Optional[asyncio.Task] = None
_queue_state = {"running": False, "paused_disk": False, "current": "", "error": ""}


def _reset_stale_running() -> int:
    """进程退出/异常中断留下的 running 已没有队列在跑：重置为 pending 重新排队，
    同时清掉中断那次留下的旧 error（否则页面一直挂着旧报错）。"""
    if _queue_state.get("running"):
        return 0
    n = 0
    for r in load_items():
        if r.get("status") == "running":
            r["status"] = "pending"
            r["error"] = ""
            r["updated"] = int(time.time())
            n += 1
    if n:
        _save_items()
    return n


def load_items() -> List[Dict[str, Any]]:
    global _items, _items_loaded
    if not _items_loaded:
        _items_loaded = True
        raw = load_json_or(_items_file(), [])
        _items = [r for r in raw if isinstance(r, dict)] if isinstance(raw, list) else []
        for r in _items:  # 旧清单无 source 字段，一律云端
            r["source"] = _norm_source(r.get("source"))
        _reset_stale_running()
    return _items


def _save_items() -> None:
    save_json(_items_file(), _items)


def _item_id(path: str, source: str = "cloud") -> str:
    # 云端保持旧 id 算法兼容已存清单；本地加前缀防同路径撞 id
    key = path if _norm_source(source) == "cloud" else f"local:{path}"
    return hashlib.sha1(key.encode()).hexdigest()[:16]


def archive_default_root() -> str:
    try:
        from core.state import _ARCHIVE_CONFIG
        d = str(_ARCHIVE_CONFIG.get("defaultDir") or "").strip()
        if d and d != "/":
            return d
    except Exception:
        pass
    return "/onedrive/yello"


def default_root() -> str:
    return load_config()["root"] or archive_default_root()


def normalize_cloud_dir(path: str) -> str:
    """云端目录归一：补前导 /、折叠 . 与 ..、去尾斜杠。空返回空。"""
    raw = str(path or "").strip().replace("\\", "/")
    if not raw:
        return ""
    if "\x00" in raw:
        return ""
    norm = posixpath.normpath("/" + raw.lstrip("/"))
    return norm


def local_base() -> str:
    """本地可选范围：app-data/downloads（默认扫其下 tg 落地目录）。"""
    return os.path.dirname(paths.downloads())


def validate_local_dir(path: str) -> Tuple[str, str]:
    """校验本地目录：必须存在且在 downloads 范围内（防穿越/全盘）。

    返回 (归一绝对路径, 错误信息)；成功时错误为空。
    """
    raw = str(path or "").strip()
    base = os.path.realpath(local_base())
    cand = os.path.realpath(raw) if raw else os.path.realpath(paths.downloads())
    if cand != base and not cand.startswith(base + os.sep):
        return "", f"本地目录只能选下载目录范围内（{base} 之下）"
    if not os.path.isdir(cand):
        return "", f"本地目录不存在：{cand}"
    return cand, ""


async def list_cloud_dirs(path: str = "") -> Dict[str, Any]:
    """列云端某目录下的子目录（只列目录，供弹窗逐级浏览）。"""
    cur = normalize_cloud_dir(path) or default_root()
    import importlib
    ol = importlib.import_module("services.openlist_service")
    token = await ol._openlist_token()
    code, content, msg = await ol._openlist_list_all(token, cur)
    if code != 200:
        return {"ok": False, "source": "cloud", "path": cur,
                "message": f"列目录失败：{msg or code}"}
    dirs = [{"name": str(c.get("name") or ""),
             "path": posixpath.join(cur, str(c.get("name") or ""))}
            for c in content if c.get("is_dir") and c.get("name")]
    dirs.sort(key=lambda d: d["name"].lower())
    parent = posixpath.dirname(cur) if cur != "/" else ""
    return {"ok": True, "source": "cloud", "path": cur,
            "parent": parent, "dirs": dirs}


def list_local_dirs(path: str = "") -> Dict[str, Any]:
    """列本地某目录下的子目录（限定 downloads 范围，只列目录）。"""
    cur, err = validate_local_dir(path)
    if err:
        return {"ok": False, "source": "local", "path": str(path or ""),
                "message": err}
    base = os.path.realpath(local_base())
    dirs = []
    try:
        names = sorted(os.listdir(cur), key=str.lower)
    except OSError as e:
        return {"ok": False, "source": "local", "path": cur,
                "message": f"列目录失败：{e}"}
    for name in names:
        full = os.path.join(cur, name)
        if os.path.isdir(full) and not os.path.islink(full):
            dirs.append({"name": name, "path": full})
    parent = os.path.dirname(cur) if cur != base else ""
    return {"ok": True, "source": "local", "path": cur,
            "parent": parent, "dirs": dirs}


async def list_dirs(source: str = "", path: str = "") -> Dict[str, Any]:
    if _norm_source(source) == "local":
        return list_local_dirs(path)
    return await list_cloud_dirs(path)


def _merge_scan(source: str, found: List[Dict[str, Any]],
                skipped: int) -> int:
    """把本次扫描结果并入清单：只替换同来源条目，另一来源保留；
    同路径已有拟名/状态沿用。返回本来源条目数。"""
    global _items
    old = {(r.get("source"), r["path"]): r for r in load_items()}
    items = []
    for f in found:
        prev = old.get((source, f["path"]), {})
        prev_status = prev.get("status") or "pending"
        prev_error = prev.get("error") or ""
        if prev_status == "running" and not _queue_state.get("running"):
            prev_status, prev_error = "pending", ""  # 残留 running 不算状态
        items.append({"id": _item_id(f["path"], source), "source": source,
                      "path": f["path"], "name": f["name"],
                      "size": int(f.get("size") or 0),
                      "category": f["category"],
                      "status": prev_status,
                      "suggested": prev.get("suggested") or "",
                      "error": prev_error,
                      "updated": prev.get("updated") or 0})
    _items = [r for r in load_items() if r.get("source") != source] + items
    _save_items()
    return len(items)


# 未识别（classify_name 返回 None）的视频：扫描时顺手记下来，供结果页
# 「全部」视图显示跳过原因。只改展示侧数据，不动 classify_name 判定规则。
SKIPPED_REASON = "未命中乱码规则（名称已按规格备注）"
SKIPPED_REASON_TAIL = "名称符合规格，已跳过（忽略尾部 (1) 副本后缀）"


def skipped_reason_for(name: str) -> str:
    """跳过条目的原因文案：仅带括号副本尾被剥掉而跳过的好名注明「忽略尾部 (1)」。"""
    stem = posixpath.splitext(str(name or ""))[0].strip()
    return SKIPPED_REASON_TAIL if _BRACKET_DUP_RE.search(stem) else SKIPPED_REASON
_SKIPPED_MAX = 500
_skipped_cache: Dict[str, Any] = {}
_skipped_loaded = False


def _skipped_file() -> str:
    return paths.state(".rename_skipped.json")


def load_skipped() -> Dict[str, Any]:
    """{"cloud": [...], "local": [...], "total": {"cloud": n, "local": m}}"""
    global _skipped_cache, _skipped_loaded
    if not _skipped_loaded:
        _skipped_loaded = True
        raw = load_json_or(_skipped_file(), {})
        if isinstance(raw, dict):
            _skipped_cache = {
                "cloud": [r for r in (raw.get("cloud") or []) if isinstance(r, dict)],
                "local": [r for r in (raw.get("local") or []) if isinstance(r, dict)],
                "total": dict(raw.get("total") or {}),
            }
        else:
            _skipped_cache = {"cloud": [], "local": [], "total": {}}
    return _skipped_cache


def _save_skipped(source: str, rows: List[Dict[str, Any]], total: int) -> None:
    d = load_skipped()
    d[source] = rows[:_SKIPPED_MAX]
    d.setdefault("total", {})[source] = int(total)
    save_json(_skipped_file(), d)


def list_skipped() -> Dict[str, Any]:
    """结果页「全部」视图：未识别条目（含跳过原因）+ 各自总数。"""
    d = load_skipped()
    rows = []
    for src in ("cloud", "local"):
        for r in d.get(src) or []:
            rows.append({"source": src, "path": str(r.get("path") or ""),
                         "name": str(r.get("name") or ""),
                         "reason": str(r.get("reason") or SKIPPED_REASON)})
    total = d.get("total") or {}
    return {"items": rows,
            "total": {"cloud": int(total.get("cloud") or len(d.get("cloud") or [])),
                      "local": int(total.get("local") or len(d.get("local") or []))},
            "listed": len(rows)}


async def scan_cloud(root: str = "") -> Dict[str, Any]:
    """扫描云端树，刷新云端乱码清单（保留本地条目与已有拟名/状态）。"""
    from services.openlist_service import _openlist_tree_index
    root = normalize_cloud_dir(root) or default_root()
    if root == "/":
        return {"ok": False, "source": "cloud",
                "message": "请指定云端扫描目录，不要扫根目录（全盘）"}
    idx = await _openlist_tree_index(root, block=True, timeout=120)
    if not idx or not idx.get("ok"):
        return {"ok": False, "source": "cloud",
                "message": "云端扫描失败（OpenList 未就绪或超时）"}
    found, skipped, skip_rows = [], 0, []
    spec = load_config()["name_spec"]
    for path, size in sorted((idx.get("files") or {}).items()):
        name = posixpath.basename(path)
        cat = classify_name(name, spec)
        if cat is None:
            if posixpath.splitext(name)[1].lower() in VIDEO_EXTS:
                skipped += 1
                if len(skip_rows) < _SKIPPED_MAX:
                    skip_rows.append({"path": path, "name": name,
                                      "reason": skipped_reason_for(name)})
            continue
        found.append({"path": path, "name": name, "size": size,
                      "category": cat})
    _save_skipped("cloud", skip_rows, skipped)
    total = _merge_scan("cloud", found, skipped)
    return {"ok": True, "source": "cloud", "root": root, "total": total,
            "skipped_normal": skipped, "skipped_listed": len(skip_rows),
            "complete": bool(idx.get("complete"))}


def local_root() -> str:
    return load_config()["local_root"] or paths.downloads()


def scan_local(root: str = "") -> Dict[str, Any]:
    """扫描选定的本地目录（默认 downloads/tg，递归），刷新本地清单。"""
    base, err = validate_local_dir(root or local_root())
    if err:
        return {"ok": False, "source": "local", "message": err}
    found, skipped, skip_rows = [], 0, []
    spec = load_config()["name_spec"]
    for dirpath, dirnames, filenames in os.walk(base):
        dirnames[:] = sorted(d for d in dirnames
                             if not os.path.islink(os.path.join(dirpath, d)))
        for name in sorted(filenames):
            ext = os.path.splitext(name)[1].lower()
            if ext and ext not in VIDEO_EXTS:
                continue  # 无扩展名的也过一遍：可识别「文件 AgAD…」式 TG 文件
            cat = classify_name(name, spec)
            if cat is None:
                if ext in VIDEO_EXTS:
                    skipped += 1
                    if len(skip_rows) < _SKIPPED_MAX:
                        skip_rows.append({"path": os.path.join(dirpath, name),
                                          "name": name,
                                          "reason": skipped_reason_for(name)})
                continue
            full = os.path.join(dirpath, name)
            try:
                size = os.path.getsize(full)
            except OSError:
                continue
            found.append({"path": full, "name": name, "size": size,
                          "category": cat})
    _save_skipped("local", skip_rows, skipped)
    total = _merge_scan("local", found, skipped)
    return {"ok": True, "source": "local", "root": base, "total": total,
            "skipped_normal": skipped, "skipped_listed": len(skip_rows),
            "complete": True}


async def scan(root: str = "", source: str = "",
               local_dir: str = "") -> Dict[str, Any]:
    """按来源扫描；source 空时用配置里存的选择（默认云端）。"""
    src = _norm_source(source) if str(source or "").strip()         else load_config()["source"]
    if src == "local":
        return scan_local(local_dir)
    return await scan_cloud(root)


# ---------------- 抽帧与模型 ----------------

async def _duration(bin_path: str, src: str) -> float:
    from services.thumb_common import ffprobe_bin as _ffprobe_bin
    probe = _ffprobe_bin()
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


async def extract_montage(remote_path: str,
                          source: str = "cloud") -> List[bytes]:
    """抽 4 帧拼 2x2 图；拼图失败退回多张单帧。临时文件用完删。

    云端走直链 Range 分段抽帧不整下；本地直接对落地文件 ffmpeg。
    """
    if _norm_source(source) == "local":
        url = remote_path if os.path.isfile(remote_path) else ""
    else:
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


def _models_url(base_url: str) -> str:
    base = str(base_url or "").strip().rstrip("/")
    for suffix in ("/chat/completions", "/models"):
        if base.lower().endswith(suffix):
            base = base[: -len(suffix)].rstrip("/")
            break
    return base + "/models" if base else ""


def parse_models(data: Any) -> List[str]:
    """OpenAI 兼容 /models 响应 → 模型 id 列表（去重排序）。

    各家网关形状不一：OpenAI 标准 {"data":[{id}]}，也有直接返回列表、
    或包在 {"models":[...]} / {"result":[...]} / {"items":[...]} 里的；
    一份响应里只要有一处列表就算数，不能因为字段名不对就只回 0/1 个。
    """
    rows = None
    if isinstance(data, dict):
        for key in ("data", "models", "result", "items", "list"):
            if isinstance(data.get(key), list):
                rows = data[key]
                break
    elif isinstance(data, list):
        rows = data
    ids: List[str] = []
    for row in rows or []:
        if isinstance(row, dict):
            mid = row.get("id") or row.get("model") or row.get("name") or ""
        else:
            mid = row
        mid = str(mid or "").strip()
        if mid and mid not in ids:
            ids.append(mid)
    return sorted(ids)


# 单次拉取最多翻的页数：防上游 has_more 恒为 true 时死循环
_MODELS_MAX_PAGES = 50


def _models_page_meta(data: Any) -> Tuple[bool, str, str]:
    """解析 /models 列表分页元信息 → (has_more, after 游标, next 链接)。

    OpenAI 列表分页：{"data": [...], "has_more": true, "last_id": "xxx"}，
    下一页带 ?after=<last_id>；也兼容直接给 "next" 完整链接的网关。
    """
    if not isinstance(data, dict) or not data.get("has_more"):
        return False, "", ""
    nxt = data.get("next")
    nxt = nxt if isinstance(nxt, str) and nxt.startswith(("http://", "https://")) else ""
    last_id = data.get("last_id")
    if not last_id:
        rows = None
        for key in ("data", "models", "result", "items", "list"):
            if isinstance(data.get(key), list):
                rows = data[key]
                break
        if rows:
            tail = rows[-1]
            if isinstance(tail, dict):
                last_id = (tail.get("id") or tail.get("model")
                           or tail.get("name") or "")
            else:
                last_id = tail
    return True, str(last_id or "").strip(), nxt


def _with_query(url: str, key: str, value: str) -> str:
    sep = "&" if "?" in url else "?"
    return f"{url}{sep}{key}={quote(str(value), safe='')}"


async def fetch_models(base_url: str = "",
                       api_key: Optional[str] = None) -> Dict[str, Any]:
    """服务端代调 GET {base_url}/models 拉模型列表；key 不回显。

    base_url/api_key 留空时用已存配置/secrets 的 key。
    响应带 has_more 时按列表分页继续翻页（after=last_id / next 链接 /
    page=N 兜底），把全部模型拉全；翻页中途出错就返回已拿到的部分。
    """
    cfg = load_config()
    url = _models_url(base_url or cfg["base_url"])
    if not url:
        return {"ok": False, "models": [],
                "message": "先填 base_url 再拉取模型"}
    key = (api_key or "").strip() or _api_key()
    headers = {"Accept": "application/json"}
    if key:
        headers["Authorization"] = f"Bearer {key}"

    ids: List[str] = []
    seen = set()
    pages = 0
    target = url
    mode = "after"   # has_more 翻页方式：after 游标 → page 兜底 → next 链接
    page_no = 1
    from services.proxy_service import httpx_kwargs_for_url as _proxy_kw
    async with httpx.AsyncClient(timeout=30, **_proxy_kw(url)) as client:
        while pages < _MODELS_MAX_PAGES:
            pages += 1
            try:
                resp = await client.get(target, headers=headers)
            except httpx.HTTPError as e:
                if pages == 1:
                    return {"ok": False, "models": [],
                            "message": f"拉取模型失败：连不上 {url}（{type(e).__name__}）"}
                log.warning("rename: /models 第 %d 页请求失败（%s），返回已拿到的 %d 个模型",
                            pages, type(e).__name__, len(ids))
                break
            if resp.status_code != 200:
                if pages == 1:
                    detail = ""
                    try:
                        err = resp.json()
                        detail = str((err.get("error") or {}).get("message")
                                     or err.get("message") or "")[:160]
                    except Exception:
                        detail = resp.text.strip()[:160]
                    return {"ok": False, "models": [],
                            "message": f"拉取模型失败：HTTP {resp.status_code}"
                                       + (f" {detail}" if detail else "")
                                       + "（检查 base_url 与 api_key）"}
                log.warning("rename: /models 第 %d 页返回 HTTP %d，返回已拿到的 %d 个模型",
                            pages, resp.status_code, len(ids))
                break
            try:
                data = resp.json()
                page_ids = parse_models(data)
            except Exception:
                if pages == 1:
                    return {"ok": False, "models": [],
                            "message": "拉取模型失败：响应不是 JSON 模型列表"}
                break
            new_ids = [m for m in page_ids if m not in seen]
            seen.update(new_ids)
            ids.extend(new_ids)
            has_more, last_id, nxt = _models_page_meta(data)
            if not has_more:
                break
            if nxt:
                mode = "next"
                target = nxt
            elif mode == "after" and last_id and new_ids:
                target = _with_query(url, "after", last_id)
            elif mode == "after":
                # 网关不认 after（本页没拿到新模型）或没给游标：改 page=N 兜底
                mode = "page"
                page_no = 2
                target = _with_query(url, "page", str(page_no))
            elif mode == "page" and new_ids:
                page_no += 1
                target = _with_query(url, "page", str(page_no))
            else:
                break  # 翻页不再有新模型（或 next 页无进展），停
    if not ids:
        return {"ok": False, "models": [],
                "message": "拉取模型失败：接口返回空模型列表"}
    models = sorted(ids)
    return {"ok": True, "models": models,
            "message": f"拉到 {len(models)} 个模型，下拉选择后保存配置"}


async def call_model(images: List[bytes], old_name: str,
                     spec: Optional[str] = None) -> str:
    missing = _vision_missing()
    if missing:
        raise RuntimeError(_vision_error(missing))
    cfg = load_config()
    prompt = cfg["custom_prompt"].strip() or DEFAULT_PROMPT
    if spec is None:  # 不传 = 用当前已存配置的命名规格（空 = 不加规格指令）
        spec = cfg["name_spec"]
    b64 = [base64.b64encode(b).decode() for b in images]
    headers = {"Content-Type": "application/json"}
    if _api_key():
        headers["Authorization"] = f"Bearer {_api_key()}"
    from services.proxy_service import httpx_kwargs_for_url as _proxy_kw
    async with httpx.AsyncClient(timeout=120, **_proxy_kw(cfg["base_url"])) as client:
        resp = await client.post(
            cfg["base_url"].rstrip("/") + "/chat/completions",
            json={"model": cfg["model"], "temperature": 0.2,
                  "messages": build_messages(prompt, b64, old_name, spec)},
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


def _taken_names(items: List[Dict[str, Any]], item: Dict[str, Any]) -> set:
    """同来源同目录已占用的名字（防重名只在会撞的范围内算）。"""
    src, parent = _norm_source(item.get("source")), posixpath.dirname(
        item["path"].replace(os.sep, "/"))
    taken = set()
    for r in items:
        if _norm_source(r.get("source")) != src:
            continue
        if posixpath.dirname(r["path"].replace(os.sep, "/")) != parent:
            continue
        taken.add(r["name"].lower())
        if r.get("suggested"):
            taken.add(r["suggested"].lower())
    return taken


async def _process_one(item: Dict[str, Any]) -> None:
    item["status"] = "running"
    item["error"] = ""  # 重新拟名前先清旧报错，失败会写新的
    _save_items()
    try:
        missing = _vision_missing()  # 抽帧前先校验配置，别白抽帧
        if missing:
            raise RuntimeError(_vision_error(missing))
        images = await asyncio.wait_for(
            extract_montage(item["path"], item.get("source") or "cloud"),
            timeout=180)
        if not images:
            raise RuntimeError("抽帧失败")
        raw = await call_model(images, item["name"])
        ext = posixpath.splitext(item["name"])[1]
        name = sanitize_suggestion(raw, ext)
        if not name:
            raise RuntimeError("模型拒答或输出不可用，可重试或换模型/提示词")
        item["suggested"] = dedupe_name(
            name, _taken_names(load_items(), item))
        item["status"] = "suggested"
        item["error"] = ""
    except Exception as e:  # 失败不阻塞队列
        item["status"] = "failed"
        item["error"] = str(e)[:200]
    item["updated"] = int(time.time())
    _save_items()


async def _queue_run() -> None:
    _queue_state["running"] = True
    _queue_state["error"] = ""
    try:
        for item in list(load_items()):
            if item["status"] not in ("pending", "failed"):
                continue
            missing = _vision_missing()  # 中途配置被清空：整队停下给明确提示，不逐条打错误
            if missing:
                _queue_state["error"] = _vision_error(missing)
                break
            while _disk_paused():  # 磁盘水位暂停，恢复自动继续
                _queue_state["paused_disk"] = True
                await asyncio.sleep(30)
            _queue_state["paused_disk"] = False
            _queue_state["current"] = item["name"]
            await _process_one(item)  # 并发 1 逐个，云端/本地混排兼容
            await asyncio.sleep(1)
    finally:
        _queue_state.update(running=False, current="", paused_disk=False)


def start_queue() -> Dict[str, Any]:
    global _queue_task
    if _queue_task and not _queue_task.done():
        return {"ok": True, "message": "拟名队列已在运行"}
    missing = _vision_missing()
    if missing:
        return {"ok": False, "message": _vision_error(missing)}
    _reset_stale_running()  # 上次残留的 running 归位 pending 才会被队列跑到
    _queue_task = asyncio.create_task(_queue_run())
    return {"ok": True, "message": "拟名队列已启动（并发 1）"}


def queue_status() -> Dict[str, Any]:
    items = load_items()
    counts: Dict[str, int] = {}
    for r in items:
        counts[r["status"]] = counts.get(r["status"], 0) + 1
    return {"counts": counts, **_queue_state}


# ---------------- 确认改名 ----------------

def sync_ledger(old_path: str, new_path: str, new_name: str,
                source: str = "cloud") -> Tuple[int, int]:
    """台账同步：archive_jobs + storage_index。返回 (jobs, index) 更新数。

    云端改 remote_path；本地改 local_path（含已下载台账），
    storage_index 里存的是哪种路径就改哪种。
    """
    src = _norm_source(source)
    old_name = posixpath.basename(old_path.replace(os.sep, "/"))
    jobs_changed = 0
    try:
        from core import state as core_state
        field = "local_path" if src == "local" else "remote_path"
        for j in core_state._ARCHIVE_JOBS.values():
            if str(j.get(field) or "").replace("\\", "/").lower() == \
                    old_path.replace(os.sep, "/").lower():
                j[field] = new_path
                if str(j.get("filename") or "") == old_name:
                    j["filename"] = new_name
                if str(j.get("raw_filename") or "") == old_name:
                    j["raw_filename"] = new_name
                jobs_changed += 1
        if jobs_changed:
            core_state._archive_save()
        if src == "local":  # 已下载台账的 local_path/filename 一并跟上
            reg_changed = 0
            for row in core_state._DOWNLOADED_REGISTRY.values():
                if str(row.get("local_path") or "").lower() == old_path.lower():
                    row["local_path"] = new_path
                    if str(row.get("filename") or "") == old_name:
                        row["filename"] = new_name
                    reg_changed += 1
            if reg_changed:
                core_state._downloaded_registry_save()
                jobs_changed += reg_changed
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
            elif src == "local" and str(row.get("local_path") or "").lower() == old_path.lower():
                row["local_path"] = new_path
                if str(row.get("name") or "") == old_name:
                    row["name"] = new_name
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
    src = _norm_source(item.get("source"))
    if src == "local":
        return _confirm_local(item, clean)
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
    jobs, index = sync_ledger(item["path"], new_path, clean, "cloud")
    item.update(path=new_path, name=clean, suggested="", status="done",
                error="", updated=int(time.time()))
    _save_items()
    return {"ok": True, "newPath": new_path, "updatedJobs": jobs,
            "updatedIndex": index, "message": f"已改名「{clean}」"}


def _confirm_local(item: Dict[str, Any], clean: str) -> Dict[str, Any]:
    """本地确认改名：同目录冲突预检 → os.rename（不覆盖、不删除）→ 台账同步。"""
    old_path = item["path"]
    if not os.path.isfile(old_path):
        return {"ok": False, "message": "本地文件已不存在，请重新扫描"}
    parent = os.path.dirname(old_path)
    new_path = os.path.join(parent, clean)
    # 精确字符串判同名（不用 normcase）：纯大小写改名（A.mp4→a.mp4）在大小写敏感的
    # Linux 卷上是真实改名，不应被误杀；Windows 上 os.rename 同路径大小写切换
    # 由下行单独处理。
    if new_path == old_path:
        return {"ok": False, "message": "新名与原名相同"}
    try:
        # 冲突集合排除「自己」（按精确名）：大小写-only 改名时 clean.lower() 必然
        # 命中自己，放行它但不放行任何其它同折叠名文件（Linux 上 A.mp4→a.mp4
        # 若另有 a.MP4 仍必须拦，POSIX rename 会覆盖它）。
        own_name = os.path.basename(old_path)
        taken = {n.lower() for n in os.listdir(parent) if n != own_name}
    except OSError as e:
        return {"ok": False, "message": f"改名失败: {e}"}
    if clean.lower() in taken:
        return {"ok": False, "message": f"同目录已有「{clean}」，请换名"}
    try:
        if os.path.normcase(new_path) == os.path.normcase(old_path):
            # 大小写-only：同卷临时名中转再落位，避免 Windows 同名 no-op。
            # 临时名带 pid+随机后缀且落位前复查不存在，仍满足「绝不覆盖」。
            import secrets as _secrets
            tmp_path = os.path.join(
                parent, f".tgb-case-{os.getpid()}-{_secrets.token_hex(4)}.tmp")
            os.rename(old_path, tmp_path)
            try:
                os.rename(tmp_path, new_path)
            except OSError:
                os.rename(tmp_path, old_path)  # 回滚，源文件复位
                raise
        else:
            # POSIX 上 os.rename 会覆盖已存在目标：落位前再复查一次目标不存在
            # （预检到执行之间的 TOCTOU 收窄到最后时刻；极端竞态仍属残余风险）。
            if os.path.lexists(new_path):
                return {"ok": False, "message": f"同目录已有「{clean}」，请换名"}
            os.rename(old_path, new_path)
    except OSError as e:
        return {"ok": False, "message": f"改名失败: {e}"}
    jobs, index = sync_ledger(old_path, new_path, clean, "local")
    item.update(path=new_path, name=clean, suggested="", status="done",
                error="", updated=int(time.time()))
    _save_items()
    return {"ok": True, "source": "local", "newPath": new_path,
            "updatedJobs": jobs, "updatedIndex": index,
            "message": f"已改名「{clean}」"}


# ---------------- 批量执行 / 撤销（结果页底部操作条） ----------------

_UNDO_FILE = ".rename_undo.json"
_UNDO_KEYS = ("path", "name", "suggested", "status", "error", "updated")


def _undo_file() -> str:
    return paths.state(_UNDO_FILE)


def load_undo() -> Dict[str, Any]:
    d = load_json_or(_undo_file(), {})
    return d if isinstance(d, dict) else {}


def undo_info() -> Dict[str, Any]:
    """结果页「撤销上一次」按钮状态：只保留最近一批撤销记录。"""
    d = load_undo()
    entries = d.get("entries") or []
    return {"available": bool(entries), "count": len(entries),
            "ts": int(d.get("ts") or 0)}


def _save_undo(entries: List[Dict[str, Any]]) -> None:
    save_json(_undo_file(), {"ts": int(time.time()), "entries": list(entries)})


async def apply_batch(entries: List[Dict[str, Any]]) -> Dict[str, Any]:
    """结果页「执行重命名」：逐条走 confirm_rename（冲突预检照旧），
    把本次改成功的条目记成一份撤销快照（只保留最近一批）。绝不删除文件。"""
    if not isinstance(entries, list) or not entries:
        return {"ok": False, "message": "没有要重命名的条目"}
    renamed, failed, undo_entries = 0, [], []
    for e in entries:
        if not isinstance(e, dict):
            continue
        item_id = str(e.get("id") or "")
        new_name = str(e.get("newName") or "").strip()
        item = next((r for r in load_items() if r["id"] == item_id), None)
        if not item:
            failed.append({"id": item_id, "name": "",
                           "message": "条目不存在，请重新扫描"})
            continue
        if item.get("status") == "done":
            failed.append({"id": item_id, "name": item.get("name") or "",
                           "message": "该条目已改过名"})
            continue
        before = {k: item.get(k) for k in _UNDO_KEYS}
        res = await confirm_rename(item_id, new_name)
        if res.get("ok"):
            renamed += 1
            undo_entries.append({
                "id": item_id, "source": _norm_source(item.get("source")),
                "before": before, "afterPath": item.get("path"),
                "afterName": item.get("name")})
        else:
            failed.append({"id": item_id, "name": before.get("name") or "",
                           "message": res.get("message") or "改名失败"})
    if undo_entries:
        _save_undo(undo_entries)
    conflict = sum(1 for f in failed if "已有" in str(f.get("message") or ""))
    msg = f"已重命名 {renamed} 项"
    if failed:
        msg += f"，{len(failed)} 项未执行"
    if renamed:
        msg += "，可撤销一次"
    return {"ok": True, "renamed": renamed, "failed": failed,
            "skipped_conflict": conflict, "undo": undo_info(), "message": msg}


def _undo_local(cur_path: str, old_path: str, old_name: str) -> Tuple[bool, str]:
    if not os.path.isfile(cur_path):
        return False, "现文件不存在（可能已被移动），无法撤销"
    if os.path.normcase(cur_path) == os.path.normcase(old_path):
        return True, ""
    if os.path.exists(old_path):
        return False, f"原名已被占用：{old_name}"
    try:
        os.rename(cur_path, old_path)
    except OSError as e:
        return False, f"撤销改名失败: {e}"
    sync_ledger(cur_path, old_path, old_name, "local")
    return True, ""


async def _undo_cloud(cur_path: str, old_path: str,
                      old_name: str) -> Tuple[bool, str]:
    parent = posixpath.dirname(cur_path)
    import importlib
    ol = importlib.import_module("services.openlist_service")
    token = await ol._openlist_token()
    code, content, _ = await ol._openlist_list_all(token, parent)
    names = {str(c.get("name") or "").lower() for c in (content or [])}
    if old_name.lower() in names:
        return False, f"原名已被占用：{old_name}"
    resp = await ol._openlist_client.post(
        "/api/fs/rename", json={"path": cur_path, "name": old_name},
        headers={"Authorization": token})
    code, _data, msg = ol._openlist_env(resp)
    if resp.status_code != 200 or code != 200:
        return False, f"撤销改名失败: {msg or code}"
    sync_ledger(cur_path, old_path, old_name, "cloud")
    return True, ""


async def undo_last() -> Dict[str, Any]:
    """撤销最近一批重命名：文件改回原名、台账同步、条目状态还原。"""
    d = load_undo()
    entries = [e for e in (d.get("entries") or []) if isinstance(e, dict)]
    if not entries:
        return {"ok": False, "undone": 0, "failed": [],
                "undo": undo_info(), "message": "没有可撤销的重命名记录"}
    undone, failed, remain = 0, [], []
    for ent in reversed(entries):
        item_id = str(ent.get("id") or "")
        before = ent.get("before") or {}
        old_path = str(before.get("path") or "")
        old_name = str(before.get("name") or "")
        item = next((r for r in load_items() if r["id"] == item_id), None)
        if not item or not old_path or not old_name:
            failed.append({"id": item_id, "name": old_name,
                           "message": "条目已不在清单里，无法撤销"})
            remain.append(ent)
            continue
        cur_path = str(item.get("path") or ent.get("afterPath") or "")
        if _norm_source(ent.get("source")) == "local":
            ok, msg = _undo_local(cur_path, old_path, old_name)
        else:
            ok, msg = await _undo_cloud(cur_path, old_path, old_name)
        if not ok:
            failed.append({"id": item_id, "name": old_name, "message": msg})
            remain.append(ent)
            continue
        item.update(path=old_path, name=old_name,
                    suggested=before.get("suggested") or "",
                    status=before.get("status") or "pending",
                    error=before.get("error") or "",
                    updated=int(time.time()))
        _save_items()
        undone += 1
    _save_undo(list(reversed(remain)))
    msg = f"已撤销 {undone} 项，恢复原名"
    if failed:
        msg += f"，{len(failed)} 项失败：" + "；".join(
            f"{f['name'] or f['id']}（{f['message']}）" for f in failed[:3])
    return {"ok": undone > 0, "undone": undone, "failed": failed,
            "undo": undo_info(), "message": msg}


# ---------------- 命名规格实时预览 ----------------

def spec_preview(template: str, samples: Optional[List[str]] = None,
                 name: Optional[str] = None) -> Dict[str, Any]:
    """设置页「命名规格」实时示例：校验模板 + 用最近一次扫描的真实文件名判定。

    samples 不传时自动取最近扫描样本（recent_scan_names()）。判定统一
    classify_name(name, template) is None；去重取 3 条，若既有命中又有不命中，
    两种都展示（先各取 1 条再补足到 3 条）。模板非法 → ok=false、samples 空。

    name（可选，规则测试）：给定时对单个测试文本跑完整判定（内置优先于模板，
    必须走 classify_name，不许只看模板匹配）并回 test 字段；
    不传 name 时返回与旧版逐字一致（设置页老调用不变）。
    """
    tpl = str(template or "")
    err, err_row = _spec_error_detail(tpl)
    if err:
        out_err = {"ok": False, "valid": False, "active": False, "error": err,
                   "samples": [], "errorRow": err_row}
        if name is not None:  # 带 name 的请求才回 test（非法模板 test=null）
            out_err["test"] = None
        return out_err
    active = bool(tpl.strip())
    if samples is None:
        samples = recent_scan_names()
    rows: List[Dict[str, Any]] = []
    seen = set()
    _n_match = _n_miss = 0
    for _sname in samples:  # 不能用 name：会覆盖下面规则测试入参 name（DirPicker 污染样本即触发）
        nm = str(_sname or "").strip()
        if not nm or nm in seen:
            continue
        seen.add(nm)
        _m = classify_name(nm, tpl) is None
        rows.append({"name": nm, "match": _m})
        if _m:
            _n_match += 1
        else:
            _n_miss += 1
        # 提前终止（P0 性能）：_pick_samples 只需要首 3 条、以及「首 3 条全同类时
        # 第一个异类」——两者凑齐即停，不必再对剩余样本全量 classify_name。
        # 语义与全量扫描完全一致：首 3 条已混合时它原样返回首 3 条；全同类时
        # 找第一个异类替换第 3 条；一直没有异类则扫到尾（全同类情形不可避免）。
        if len(rows) >= 3 and _n_match and _n_miss:
            break
    test_obj = None
    if name is not None and str(name).strip():
        nm = str(name).strip()
        tpls = spec_templates(tpl)
        cat = classify_name(nm, tpl)
        # 命中模板的选择（spec §5.2 示例与 §10 清单一致口径）：多条都命中时取
        # 「最具体」的一条（字面量字符最长，如 优优-{描述} 胜过 {作者}-{描述}），
        # 平手取最早一条。注意 spec §5.2 行文写「第一条命中」，但其两个具体示例
        # （index=2 / 符合模板 2）只有按最具体才成立，已在交付报告里向 designer 报备。
        idx = None
        tpl_text = ""
        _best_lit = -1
        for i, t in enumerate(tpls, 1):
            if not _spec_matches_one(nm, t):
                continue
            _lit = len(_SPEC_TOKEN_RE.sub("", t).strip())
            if _lit > _best_lit:
                _best_lit = _lit
                idx = i
                tpl_text = t
        if cat is None:
            result = "match" if tpls else "builtin_clean"
        elif cat == "spec":
            result = "spec_miss"
        else:
            result = "builtin_hit"
        test_obj = {"name": nm, "result": result, "matchedIndex": idx,
                    "matchedTemplate": tpl_text, "category": cat or ""}
    out = {"ok": True, "valid": True, "active": active, "error": "",
           "samples": _pick_samples(rows), "errorRow": None}
    if name is not None:
        out["test"] = test_obj
    return out


def _pick_samples(rows: List[Dict[str, Any]], limit: int = 3) -> List[Dict[str, Any]]:
    """去重取 limit 条示例：按原顺序取前 limit 条；若它们里既有命中又有不命中
    就直接用（两种结果都展示，方便一眼对比）；全是同一种结果而清单里另一种存在，
    则用另一种结果的 1 条替换最后一条。"""
    picked = rows[:limit]
    if len(picked) < 2:
        return picked
    has_match = any(r["match"] for r in picked)
    has_miss = any(not r["match"] for r in picked)
    if has_match and has_miss:
        return picked
    other = next((r for r in rows[limit:]
                  if r["match"] != picked[0]["match"]), None)
    if other is not None:
        picked[-1] = other
    return picked


def recent_scan_names() -> List[str]:
    """最近一次扫描的真实文件名（去重）：items 的 name + state 下
    .rename_skipped.json（未识别缓存，可能不存在，容错）的 name。只读不写。"""
    names: List[str] = []
    seen = set()

    def _add(n: Any) -> None:
        nm = str(n or "").strip()
        if nm and nm not in seen:
            seen.add(nm)
            names.append(nm)

    try:
        for r in load_items():
            if isinstance(r, dict):
                _add(r.get("name"))
    except Exception:
        pass
    sk_file = _skipped_file()
    if os.path.isfile(sk_file):
        raw = load_json_or(sk_file, {})
        if isinstance(raw, dict):
            for src in SOURCES:
                for r in raw.get(src) or []:
                    if isinstance(r, dict):
                        _add(r.get("name"))
                    elif isinstance(r, str):
                        _add(r)
    return names
