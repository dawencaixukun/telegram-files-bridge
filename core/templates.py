# -*- coding: utf-8 -*-
"""
core/templates.py — Jinja2 模板渲染配置、状态映射与过滤器
=========================================================
提供 Jinja2Templates 实例、静态资源处理与全局模板过滤器。
"""
from typing import Any, Dict, List, Optional, Tuple
import os
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from core.config import (
    TEMPLATES_DIR, STATIC_DIR, _fmt_size, _fmt_time, _fmt_dur
)
from core.logging import log


class CachedStaticFiles(StaticFiles):
    """带 Cache-Control 的静态文件（指纹不变的本地 vendor 脚本可长缓存）。"""

    async def get_response(self, path: str, scope):
        resp = await super().get_response(path, scope)
        if 200 <= getattr(resp, "status_code", 500) < 300:
            resp.headers.setdefault("Cache-Control", "public, max-age=86400")
        return resp


templates = Jinja2Templates(directory=TEMPLATES_DIR)
templates.env.filters["fmt_size"] = _fmt_size
templates.env.filters["fmt_time"] = _fmt_time
templates.env.filters["fmt_dur"] = _fmt_dur

# 部署形态（vps/nas）：模板全局以函数形式注入，渲染时读实时值（切换即时生效）。
def _tpl_deployment_mode() -> str:
    try:
        from core.state import deployment_mode as _m
        return _m()
    except Exception:
        return "vps"


def _tpl_openlist_configured() -> bool:
    """OpenList（网盘）是否已配置：未配置时 NAS 版只显示中性「未配置」，不算故障。"""
    try:
        from core.state import _OPENLIST
        return bool(_OPENLIST.get("baseUrl") or _OPENLIST.get("username"))
    except Exception:
        return False


def _tpl_nas_data_dir() -> str:
    try:
        from core.state import nas_data_dir as _d
        return _d()
    except Exception:
        return ""


# ---------------------------------------------------------------------
# 侧边栏导航清单（spec-storage-mode §3.1 / §3.3，designer ui-nas-01 §2）
# 两个专版各一份配置，base.html 只跑一个 {% for g in nav_groups() %} 循环，
# 不复制页面模板；图标只复用现有 #ic-*，NAS 版不新增图标。
# 两边「资产」组内项数一致（3 项），只差顺序与措辞，侧栏不跳位：
#   VPS：云端归档在前、本地缓存第二，隔离计数亮 badge danger；
#   NAS：本地文件在前、云端降级为「网盘备份」，不亮隔离红点；
#        未配网盘时显示中性「未配置」徽标。
# ---------------------------------------------------------------------
def _nav_item(key: str, label: str, href: str, icon: str, match: str,
              badge_key: str = "", badge_class: str = "accent") -> Dict[str, Any]:
    return {"key": key, "label": label, "href": href, "icon": icon,
            "match": match,          # 'page' 比 active_page / 'nav' 比 active_nav
            "badge_key": badge_key, "badge_class": badge_class}


def _nav_groups_for(mode: str, openlist_ok: bool) -> List[Dict[str, Any]]:
    ops = [
        _nav_item("dashboard", "总览", "/", "ic-grid", "nav"),
        _nav_item("submit", "提交下载", "/submit", "ic-download", "nav"),
        _nav_item("browse", "浏览下载", "/browse", "ic-search", "nav"),
        _nav_item("tasks", "任务队列", "/tasks", "ic-list", "nav",
                  "running_count", "accent"),
    ]
    if mode == "nas":
        local_item = _nav_item("local", "本地文件", "/library/local", "ic-hdd",
                               "page", "local_unarchived", "accent")
        cloud_item = _nav_item("cloud", "网盘备份", "/library/cloud", "ic-cloud",
                               "page", "" if openlist_ok else "cloud_unconfigured", "")
        asset_items = [local_item, cloud_item]
    else:
        cloud_item = _nav_item("cloud", "云端归档", "/library/cloud", "ic-cloud",
                               "page", "isolated_count", "danger")
        local_item = _nav_item("local", "本地缓存", "/library/local", "ic-hdd",
                               "page", "local_unarchived", "accent")
        asset_items = [cloud_item, local_item]
    asset_items.append(_nav_item("rename", "批量重命名", "/rename", "ic-edit", "nav"))
    return [
        {"label": "操作", "items": ops},
        {"label": "资产", "items": asset_items},
        {"label": "监控", "items": [
            _nav_item("account", "账号健康", "/account", "ic-activity", "nav"),
            _nav_item("logs", "日志中心", "/logs", "ic-terminal", "nav"),
        ]},
        {"label": "系统", "items": [
            _nav_item("settings", "系统设置", "/settings", "ic-cog", "nav"),
        ]},
    ]


def _tpl_nav_groups() -> List[Dict[str, Any]]:
    try:
        mode = _tpl_deployment_mode()
        return _nav_groups_for(mode, _tpl_openlist_configured())
    except Exception:
        return _nav_groups_for("vps", True)


templates.env.globals["deployment_mode"] = _tpl_deployment_mode
templates.env.globals["openlist_configured"] = _tpl_openlist_configured
templates.env.globals["nav_groups"] = _tpl_nav_groups
templates.env.globals["nas_data_dir"] = _tpl_nas_data_dir


def _tpl_nas_storage():
    """NAS 首屏容量横条数据（合计 + 逐盘）；任何异常回退 None 不炸首页。"""
    try:
        from services import multidisk
        return multidisk.disk_summary()
    except Exception:
        return None


templates.env.globals["nas_storage"] = _tpl_nas_storage


def _tpl_last_disk_choice() -> str:
    try:
        from services import multidisk
        return multidisk.load_last_choice()
    except Exception:
        return ""


templates.env.globals["last_disk_choice"] = _tpl_last_disk_choice


def _tpl_init_storage() -> Dict[str, Any]:
    """初始化页「本地数据目录」：容器可见挂载卷 + 默认卷/默认目录；探测失败回退空列表不炸页。"""
    try:
        from services.volumes import probe_volumes
        return probe_volumes()
    except Exception:
        return {"volumes": [], "defaultMount": "", "defaultDir": "/vol1/docker/tgb",
                "nearFullPct": 0.85}


templates.env.globals["init_storage"] = _tpl_init_storage


# ---------------------------------------------------------------------
# 静态资源版本戳：按文件内容哈希自动生成
# ---------------------------------------------------------------------
# 历史缺陷（用户可见）：base.html 里把版本写成手写的固定字符串
# （main.css?v=20260910_v4 / app.js?v=20260910_v4）。改了 CSS/JS 后忘了改这个
# 字符串，浏览器就继续用本地缓存里的旧文件（Cache-Control: max-age=86400，
# 一天内不会回源）——用户刷新也看不到改动，报「改了没生效」。
# 实测：main.css 加了 .cap-btn 胶囊样式并重启服务，服务端返回的 CSS 已含新样式，
# 但 URL 仍是 ?v=20260910_v4，浏览器拿的是这条 URL 的旧缓存 → 页面毫无变化。
# 现在改成读文件内容算哈希：内容一变 URL 就变，缓存自动失效，无需人工维护。
import hashlib as _hashlib  # noqa: E402


_ASSET_HASH_CACHE: Dict[str, Tuple[int, int, str]] = {}


def _asset_version(rel_path: str) -> str:
    """返回静态资源的内容哈希前 10 位（按 mtime_ns + size 缓存，避免每请求重复读盘算哈希）。"""
    try:
        full = os.path.join(STATIC_DIR, rel_path)
        st = os.stat(full)
        cached = _ASSET_HASH_CACHE.get(rel_path)
        if cached and cached[0] == st.st_mtime_ns and cached[1] == st.st_size:
            return cached[2]
        with open(full, "rb") as fh:
            digest = _hashlib.sha256(fh.read()).hexdigest()[:10]
        _ASSET_HASH_CACHE[rel_path] = (st.st_mtime_ns, st.st_size, digest)
        return digest
    except OSError:
        return "0"


def _asset_versions() -> Dict[str, str]:
    """一次算好模板用到的全部版本戳（每请求调用，文件小、开销可忽略）。"""
    return {
        "tokens_css": _asset_version("css/tokens.css"),
        "main_css": _asset_version("css/main.css"),
        "skin_css": _asset_version("css/skin.css"),
        "app_js": _asset_version("js/app.js"),
        "ui_confirm_js": _asset_version("js/ui_confirm.js"),
        # 图标同样带内容哈希：换了 favicon.ico 不换文件名也不会被浏览器旧图钉住
        "favicon_ico": _asset_version("favicon.ico"),
        "favicon_png": _asset_version("favicon.png"),
    }


templates.env.globals["asset_v"] = _asset_versions


def _quiet_mask_flag() -> bool:
    """模板用：服务端记录的安静模式状态（Jinja 全局 quiet_mask()）。"""
    try:
        from core import state as _state
        return bool(_state.quiet_mask_enabled())
    except Exception as e:  # noqa: BLE001
        print("[templates] quiet_mask 读取失败，按未遮蔽处理:", e)
        return False


templates.env.globals["quiet_mask"] = _quiet_mask_flag


def _stages(status: str, rec: Optional[Dict[str, Any]] = None, arch_job: Optional[Dict[str, Any]] = None) -> List[Dict[str, Any]]:
    """阶段时间线：用 FileRecord 真实时间戳与归档 job 填充。

    每个阶段是三态，而不是「完成 / 未完成」两态：
      done   — 已完成（实心圆点）
      active — 正在进行（实心圆点 + 呼吸动画，dur 显示当前百分比）
      idle   — 尚未开始（空心圆点）

    历史缺陷（用户可见）：下载/上传「进行中」也被标成 done，用户看到的是
    「上传已经是已完成状态」；更糟的是把上传的 6% 贴在下载阶段旁边，
    看起来像下载卡在 6%。所以进行中必须与已完成区分开。
    """
    rec = rec or {}
    date_v, start_v, comp_v = rec.get("date"), rec.get("startDate"), rec.get("completionDate")
    dl_status = str(rec.get("downloadStatus") or "").strip().lower()
    dl_dur = "—"
    if start_v and comp_v:
        try:
            dl_dur = _fmt_dur(float(comp_v) - float(start_v))
        except (TypeError, ValueError):
            dl_dur = "—"

    def _pct(done_bytes: Any, total_bytes: Any) -> Optional[int]:
        try:
            if total_bytes and done_bytes is not None:
                return max(0, min(100, int(float(done_bytes) / float(total_bytes) * 100)))
        except (TypeError, ValueError, ZeroDivisionError):
            pass
        return None

    dl_pct = _pct(rec.get("downloadedSize"), rec.get("size"))

    arch_state = str(arch_job.get("state") or "") if arch_job else ""
    arch_pct = int(arch_job.get("progress") or 0) if arch_job else 0
    arch_done = arch_state == "done" or status == "archived"
    arch_time = _fmt_time(arch_job.get("archived_at")) if (arch_job and arch_job.get("archived_at")) else ("—" if not arch_done else _fmt_time(comp_v))
    dl_done = dl_status == "completed" or status in ("downloaded", "upload", "archived")
    dl_active = (not dl_done) and (dl_status == "downloading" or status == "download" or (dl_pct is not None and dl_pct > 0))
    up_active = (not arch_done) and arch_state == "uploading"
    up_queued = (not arch_done) and arch_state == "queued"

    def _mk(name: str, kind: str, time_s: str, dur_s: str, pct: Optional[int] = None) -> Dict[str, Any]:
        return {"name": name, "done": "yes" if kind == "done" else "no",
                "state": kind, "time": time_s, "dur": dur_s, "pct": pct}

    base = [
        _mk("入队", "done", _fmt_time(date_v), "—"),
        _mk("下载", "done" if dl_done else ("active" if dl_active else "idle"),
            _fmt_time(start_v),
            dl_dur if dl_done else (("%d%%" % dl_pct) if (dl_active and dl_pct is not None) else "—"),
            dl_pct),
        _mk("校验", "done" if dl_done else "idle", "—", "—"),
        _mk("上传", "done" if arch_done else ("active" if (up_active or up_queued) else "idle"),
            "—",
            "排队中" if up_queued else (("%d%%" % arch_pct) if up_active else "—"),
            arch_pct if (up_active or up_queued) else None),
        _mk("归档", "done" if arch_done else "idle", arch_time, "—"),
    ]
    return base


templates.env.filters["stages"] = _stages


def _spark_points(values: List[int]) -> str:
    """把序列压成 90x30 sparkline 的 polyline points（归一化，全 0 时平线）。"""
    if not values:
        return "2,28 90,28"
    mx = max(values) or 1
    step = 88.0 / max(len(values) - 1, 1)
    pts = []
    for i, v in enumerate(values):
        x = 2 + i * step
        y = 28 - (v / mx) * 24
        pts.append(f"{x:.0f},{y:.0f}")
    return " ".join(pts)

def _speed_chart_smooth_path(values: List[float],
                             width: float = 460.0, height: float = 120.0,
                             pad_x: float = 8.0, pad_y: float = 14.0) -> str:
    """把归一化后的坐标序列转成 Catmull-Rom 平滑贝塞尔 path。

    历史缺陷：polyline 直连折点，速率突增/骤降时呈现生硬的尖角折线。
    Catmull-Rom 样条经过每个数据点且相邻段斜率连续，过渡自然。
    空闲（全 0 平线）时输出水平直线段，视觉完全静止。
    """
    if len(values) < 2:
        return ""
    pts = list(values)
    d = [f"M {pts[0][0]:.1f} {pts[0][1]:.1f}"]
    n = len(pts)
    for i in range(n - 1):
        p0 = pts[i - 1] if i > 0 else pts[i]
        p1 = pts[i]
        p2 = pts[i + 1]
        p3 = pts[i + 2] if i + 2 < n else p2
        # Catmull-Rom → Bezier 控制点（张力 1/6）
        c1x = p1[0] + (p2[0] - p0[0]) / 6.0
        c1y = p1[1] + (p2[1] - p0[1]) / 6.0
        c2x = p2[0] - (p3[0] - p1[0]) / 6.0
        c2y = p2[1] - (p3[1] - p1[1]) / 6.0
        d.append(f"C {c1x:.1f} {c1y:.1f} {c2x:.1f} {c2y:.1f} {p2[0]:.1f} {p2[1]:.1f}")
    return " ".join(d)


def _speed_chart_points(values: Optional[List[float]] = None,
                        width: float = 460.0, height: float = 120.0,
                        count: int = 14) -> Tuple[str, List[float], str]:
    """生成速率曲线的归一化坐标、原始值序列与平滑 path。

    历史缺陷：空闲时曾用「假正弦波」填充曲线（两条线反向起伏假装有流量），
    用户看到没下载/上传时折线还在动，已按需求移除 —— 空闲时曲线必须
    静止贴底（全 0 平线），只有真实流量才让曲线起伏。

    返回 (points, raw_values, smooth_path)：
    - points：460x120 视区坐标串（pad_x=8, pad_y=14），峰值归一化，
      不足 count 补 0 到满窗；全 0/空序列为贴底平线；
    - raw_values：与 points 一一对应的原始 bps 序列（满窗 14 点，前补 0），
      供前端 data-raw 初始化 —— 服务端首屏几何与 JS 重绘共用同一套
      归一化，避免坐标系切换导致的跳变；
    - smooth_path：Catmull-Rom 平滑贝塞尔 path（polyline 尖角的替代）。
    """
    pad_x = 8.0
    pad_y = 14.0
    usable_w = width - 2 * pad_x
    usable_h = height - 2 * pad_y
    step = usable_w / max(count - 1, 1)

    vals = [float(v) for v in (values or [])]
    if len(vals) < count:
        vals = [0.0] * (count - len(vals)) + vals
    else:
        vals = vals[-count:]
    mx = max(vals) or 1.0

    coords = []
    for i, v in enumerate(vals):
        x = pad_x + i * step
        y = (height - pad_y) - (v / mx) * usable_h
        coords.append((x, y))
    points = " ".join(f"{x:.1f},{y:.1f}" for x, y in coords)
    return points, vals, _speed_chart_smooth_path(coords, width, height, pad_x, pad_y)

def warm_templates(names) -> int:
    """把一组模板提前编译进 Jinja 缓存，返回成功个数（pm-006）。

    首次编译「云端归档」整条模板链实测 ~190ms。这活必须在 serving 开始前做
    （bridge_server 导入期调用）：放进启动后的后台任务里做同步编译，会和第一个
    请求抢同一个事件循环，把冷态 /library/cloud 的 TTFB 从 ~350ms 顶到 ~600ms。
    """
    ok = 0
    for name in names or ():
        try:
            templates.env.get_template(name)
            ok += 1
        except Exception as _e:  # noqa: BLE001
            # 预热只是提前编译，个别模板编不出来不该打断启动，退回首请求时现编译
            log.debug("模板预编译跳过 %s: %s", name, _e)
    return ok
