# -*- coding: utf-8 -*-
"""
bridge_server.py — Telegram Files Bridge 极简主入口与向后兼容装配层
=====================================================================
符合 P3 架构治理规范，将单体解构为 core/、services/、routers/ 三层架构。
本文件作为微内核入口 (< 300 行)，负责：
1. 100% 兼容符号重导出 (Symbol Re-exporting) 与 Mock 自动同步
2. 全局中间件挂载 (安全头、防暴力破解、CSRF 门禁)
3. 9 大领域子路由装配挂载
4. 静态资源托管与 Cache-Control 优化
5. 应用全局生命周期管理 (WS Relay、自动归档巡检、FloodWait 保护)
"""
from core import *
from services import *
import os
import sys
import types
import asyncio
from typing import Any, List, Optional
from fastapi import FastAPI, Request
from core.templates import CachedStaticFiles

# ---------------------------------------------------------------------
# 1. 核心层与业务服务层 100% 兼容导出
# ---------------------------------------------------------------------
from routers import (
    auth_router,
    dashboard_router,
    tasks_router,
    browse_router,
    library_router,
    archive_router,
    subscriptions_router,
    system_router,
    api_router,
    ext_m3u8_router,
    media_router,
    bt_router,
    rename_router,
)


# pm-006：云端归档页整条模板链（含 include/import 到的子模板），首次编译 ~190ms。
# 以前放在导入期同步做：既推迟端口就绪，又和首个请求抢同一个事件循环。现在改成
# startup 里用 asyncio.to_thread 在**线程**里预编译（不占事件循环）：预编译在开始
# 接受请求前完成，第一个请求进来时缓存已命中，事件循环也没被这段同步活儿堵住。
_WARM_TPL_NAMES = (
    "library_cloud.html", "partials/_cloud_cards.html", "partials/_cloud_more.html",
    "partials/_cloud_groups.html", "partials/_cloud_cards_batch.html",
    "partials/_macros.html", "base.html",
    # base.html 里还 include 了这几个弹窗/抽屉模板，首次 render 一并会编译
    "partials/_submit_modal.html", "partials/_archive_modal.html",
    "partials/_spotlight_modal.html", "partials/_asset_drawer.html",
    "partials/_disk_breakdown_modal.html",
)


# pm-006：/library/cloud 首请求里还会懒导入这几个模块（实测 ~100ms 且同步占事件循环），
# 同样挪到 serving 之前 —— 端口就绪只多几十毫秒，仍在「增量 ≤300ms」预算内。
try:
    # task_service 不在此列：它一导入要 1.1s（端口就绪直接超标），留到后台预热里。
    import services.storage_provider  # noqa: F401
    import services.derivative_queue  # noqa: F401
    import services.thumb_frame_service  # noqa: F401
except Exception:  # noqa: BLE001  # intentional-silent: 只是提前 import 暖模块，导不进来就退回首个请求时懒导入，功能不受影响（此处在模块导入期，logger 与配置可能还没就位，不能在这里打日志）
    pass


# ---------------------------------------------------------------------
# 2. 静态资源托管类
# ---------------------------------------------------------------------
# ---------------------------------------------------------------------
# 3. FastAPI 应用实例初始化与全局中间件
# ---------------------------------------------------------------------
app = FastAPI(title="Telegram Files Bridge", docs_url=None, redoc_url=None)

# 开启智能 GZip 传输压缩（页面、JS、CSS 与 JSON 传输体积骤降 75%+，排除流媒体以保护 HTTP 206 Range 契约）
from starlette.middleware.gzip import GZipMiddleware

class SelectiveGZipMiddleware:
    def __init__(self, app, minimum_size: int = 500):
        self.app = app
        self.gzip = GZipMiddleware(app, minimum_size=minimum_size)

    async def __call__(self, scope, receive, send):
        if scope.get("type") == "http":
            path = scope.get("path", "")
            # /preview 返回 JPEG 二进制，不压缩（原 /api/media/stream 已随本地播放器移除）
            if path.startswith("/preview/"):
                await self.app(scope, receive, send)
                return
        await self.gzip(scope, receive, send)

app.add_middleware(SelectiveGZipMiddleware, minimum_size=500)

# 静态目录挂载
if os.path.isdir(STATIC_DIR):
    app.mount("/static", CachedStaticFiles(directory=STATIC_DIR), name="static")

# 全局安全与门禁中间件
# Starlette 中间件是「后注册者在外层」：最后注册的最先执行、最后处理响应。
# 因此要让 security_headers 包裹住 portal_auth_gate（这样门禁直接返回的
# 302/403/401 响应也会带上 CSP 等安全头），必须先注册 portal_auth_gate。
async def _app_auth_gate(request: Request, call_next):
    if request.url.path.startswith("/api/ext/m3u8"):
        return await call_next(request)
    return await portal_auth_gate(request, call_next)

app.middleware("http")(_app_auth_gate)
app.middleware("http")(security_headers)

# 验收调试入口：?__simulate_error=1 返回 500 + X-Error-Message（前端 toast 联调用）。
# 默认关闭，只有环境变量 TGB_DEBUG_SIMULATE_ERROR=1 时才生效；未开启时等同普通参数，被各路由忽略。
@app.middleware("http")
async def _debug_simulate_error(request: Request, call_next):
    if (os.environ.get("TGB_DEBUG_SIMULATE_ERROR") == "1"
            and request.query_params.get("__simulate_error") == "1"):
        from fastapi.responses import JSONResponse
        from urllib.parse import quote
        # HTTP 头只能放 latin-1：中文文案按 UTF-8 百分号编码，前端 decodeURIComponent 还原
        return JSONResponse(
            {"ok": False, "message": "模拟的服务端错误"},
            status_code=500,
            headers={"X-Error-Message": quote("服务端开小差了，稍后再试一次", safe=""),
                     "Cache-Control": "no-store"},
        )
    return await call_next(request)


# ---------------------------------------------------------------------
# 4. 挂载领域子路由
# ---------------------------------------------------------------------
app.include_router(dashboard_router)
app.include_router(auth_router)
app.include_router(tasks_router)
app.include_router(browse_router)
app.include_router(library_router)
app.include_router(archive_router)
app.include_router(subscriptions_router)
app.include_router(system_router)
app.include_router(api_router)
app.include_router(ext_m3u8_router)
# 签名媒体出口（/m/*）
app.include_router(media_router)
# 种子下载（rqbit）：提交页第三种模式与 /api/bt/* 接口
app.include_router(bt_router)
app.include_router(rename_router)

# ---------------------------------------------------------------------
# 5. 应用全局生命周期管理
# ---------------------------------------------------------------------
_relay_task: Optional[asyncio.Task] = None
_auto_archive_task: Optional[asyncio.Task] = None
_flood_wait_timer_task: Optional[asyncio.Task] = None
_watch_task: Optional[asyncio.Task] = None
_prewarm_task: Optional[asyncio.Task] = None
_tasks_warm_task: Optional[asyncio.Task] = None


async def _warm_tasks_cache() -> None:
    """启动即回源一次任务列表，把缓存垫热（失败无所谓，首个请求再走阻塞路径）。"""
    try:
        await tasks_all(force=True)
    except Exception as e:  # noqa: BLE001
        log.debug("任务缓存预热失败: %s", e)


async def _bind_backend_telegram() -> None:
    """把 bridge 会话绑到 telegram 账号（启动时补一次，失败退避重试）。

    后端 /telegram/api/:method 要求 session 已链接 telegram，未绑定直接 400
    「Your session not link any telegram!」。缩略图补图（GetMessage）正是这一族
    接口 —— 不绑定，云端归档里 TDLib 没缓存的缩略图全部 404，而且静默无声。

    绑定状态**不落库**（后端 admin_session 表里没有 telegram 字段，是内存态），
    所以后端容器一重启就得重绑。放在启动钩子里，覆盖「机器重启 / 容器重启 /
    bridge 重启」三种情况；等不到后端就一直退避重试，不阻塞启动。
    """
    for attempt in range(20):
        try:
            tid = await BACKEND.link_telegram(force=True)
            if tid:
                return
        except Exception as e:  # noqa: BLE001
            log.debug("绑定 telegram 第 %d 轮失败: %s", attempt + 1, e)
        await asyncio.sleep(6)
    log.warning("绑定 telegram：20 轮仍失败（后端不可达或无已授权账号），缩略图补图将不可用")



# pm-006：端口一打开，事件循环必须先留给第一个请求。以前这里十来个
# create_task 会在 serving 的第一个 tick 里同步跑完各自的前缀（归档续跑遍历
# 800+ 条任务、任务缓存预热、浏览预热、衍生品队列载入……），实测把重启后
# 第一下 /library/cloud 的 TTFB 从 ~250ms 顶到 ~550-700ms，handler 内部计时
# 也跟着虚高。统一改成「端口就绪后再起、彼此错开」，让首请求拿到干净的循环。
_SERVE_GRACE_DELAY = 1.0
_bg_tasks: List[asyncio.Task] = []


async def _deferred(delay: float, factory):
    """先让出事件循环 delay 秒，再执行 factory() 返回的协程。"""
    if delay and delay > 0:
        await asyncio.sleep(delay)
    return await factory()


def _spawn_bg(name: str, factory, delay: float = _SERVE_GRACE_DELAY):
    """启动后台任务：延后 delay 秒再进入任务体，异常内部消化。"""
    async def _runner():
        try:
            await _deferred(delay, factory)
        except asyncio.CancelledError:
            raise
        except Exception as e:  # noqa: BLE001
            log.debug("后台任务 %s 异常: %s", name, e)
    t = asyncio.create_task(_runner(), name="bg:" + name)
    _bg_tasks.append(t)
    return t


@app.on_event("startup")
async def _startup():
    global _relay_task, _auto_archive_task, _watch_task, _prewarm_task
    # 状态持久化文件的加载已在 core.state 模块装载时完成（state.py 末尾的
    # _flood_wait_load/_archive_load/_subs_load/... 七连调用），此处不再重复执行。
    # 旧代码在这里又跑了一遍同样的 7 次加载：既产生重复的「已恢复…」日志行，
    # 也是 FloodWait 双定时器竞态的源头之一。
    #
    # 但有一个必须补的动作：_flood_wait_load() 在导入期运行时还没有事件循环，
    # 里面的 _ensure_flood_wait_timer() 会因 get_running_loop() 抛 RuntimeError
    # 而被静默跳过。若进程是在冷却期内被重启的，active=True 却没有任何定时器在跑
    # → 调度永久挂起，直到下次显式触发 FloodWait 才恢复。这里拿到运行循环后补启动。
    _ensure_flood_wait_timer()

    # pm-006：模板预编译挪出事件循环（线程里编译，不阻塞循环、也不和首个请求抢）。
    try:
        await asyncio.to_thread(warm_templates, _WARM_TPL_NAMES)
    except Exception as _wte:  # noqa: BLE001
        log.debug("模板预编译跳过: %s", _wte)

    # 部署备份轮转：app-pre-*.tar.gz 只留最新一份，旧的自动清除（用户要求）。
    try:
        from services.backup_service import rotate_deploy_backups
        rotate_deploy_backups()
    except Exception as _bre:  # noqa: BLE001
        log.warning("部署备份轮转失败: %s", _bre)

    # 后端启动：kurigram 模式拉起内嵌 Client/恢复下载；tdlib 无动作。
    # 不阻塞启动（连接可能慢），业务调用会等 _ensure_started。
    asyncio.create_task(BACKEND.start())   # 启动即拉起（ping 等接口依赖它，不能延后）
    # 启动后台异步中继与循环任务
    _relay_task = _spawn_bg("ws-relay", ws_relay_loop)
    _spawn_bg("bootstrap-status", BACKEND.refresh_bootstrap_status)
    _prewarm_task = _spawn_bg("browse-prewarm", prewarm_browse_cache)
    # 任务列表缓存预热：否则重启后第一次切页要白等一次 1s+ 的回源（tasks_all 陈旧返回的前置条件）
    _tasks_warm_task = _spawn_bg("tasks-warm", _warm_tasks_cache)
    _auto_archive_task = _spawn_bg("auto-archive", _auto_archive_loop)    # 频道监听：按订阅规则上的 watch 开关盯住会话，新消息自动入队下载
    _watch_task = _spawn_bg("watch", watch_loop)
    # TG 请求节流调度：按随机节奏放行 .throttle_queue.json 里的排队任务。
    # 与 FloodWait 同理——模块导入期没有事件循环，_ensure_loop() 被静默跳过；
    # 若进程在"预算耗尽挂起"状态下重启，必须在这里补启动，否则队列永不续跑。
    throttle_startup()

    # m3u8 分片暂存目录清扫：合并成功的目录由 worker 自己 rmtree，这里兜住
    # 「进程被 kill / 崩溃」和旧版本遗留的 .m3u8_tmp_*，避免重启后一直占着盘。
    try:
        sweep_m3u8_tmp_dirs()
    except Exception as _swe:  # noqa: BLE001
        log.debug("m3u8 分片目录清扫失败: %s", _swe)

    # 归档续跑：重启时仍在排队的任务原样保留（不再一律判失败），
    # 拿到事件循环后在这里重新入队；「待核验」的任务同样在这一步重新核验。
    # 与 throttle_startup 同理 —— 模块导入期没有事件循环，create_task 会失败。
    _spawn_bg("archive-resume", _archive_resume_pending)

    # 后端 telegram 会话绑定：不绑定则 /telegram/api/* 全 400，缩略图补图失效
    _spawn_bg("bind-telegram", _bind_backend_telegram)

    # 部署形态裁剪（ui-nas-01 §1）：NAS 形态以本地存储为主、云端归档降级为可选，
    # 不配 OpenList 时云端预热纯属空转 —— 直接跳过这两个后台任务。
    if deployment_mode() != "nas":
        # 云端目录快照预热：重启后快照为空，不预热则头几页卡片只能回落 TG 取图。
        # 预热完「已下载好的视频」缩略图就能直接走网盘原生 thumb。
        _spawn_bg("cloud-thumbs", _prewarm_cloud_thumbs)

        # pm-006：云端归档页冷路径预热（原始文件快照 + OpenList 递归树索引）。重启后
        # 第一下点「云端归档」以前要等两秒，就是这两块在请求里现拉；启动即后台拉，
        # 请求路径不再等待（见 _raw_files_map / _merge_openlist_only_rows）。
        _spawn_bg("cloud-archive", prewarm_cloud_archive, 0.0)
    else:
        log.info("部署形态=nas：跳过云端预热（cloud-thumbs / cloud-archive）")

    # pm-006：首请求的一次性开销（_cloud_archive_rows 首次 150-250ms、openlist_mounts 首次
    # 90-530ms）不放在 startup 里等（会推迟端口就绪），改由 prewarm_cloud_archive 后台任务
    # 在端口打开后并发预热；请求路径自身全部非阻塞。

    # 跨盘迁移崩溃自愈（spec-storage-mode §7.5.4）：清残留 *.tgb-migrating + 按迁移日志对账
    # 台账与磁盘实际（删多出来的那份 / 台账退回旧路径 / 两边都没了就挂「文件丢失」）
    try:
        from services import multidisk as _md
        _rep = _md.recover_migrations()
        if any(_rep.values()):
            log.info("启动自愈：迁移恢复 %s", _rep)
    except Exception as _e:  # noqa: BLE001
        log.debug("迁移残留清理异常: %s", _e)

    # 封面候选过期清理：抽好 1 小时没选封面删候选图（已选的不删）
    try:
        from services.thumb_frame_service import cover_cleanup_loop
        _spawn_bg("cover-cleanup", cover_cleanup_loop)
    except Exception as _cce:  # noqa: BLE001
        log.warning("封面候选清理启动失败: %s", _cce)

    # 种子下载轮询：每 3s 刷进度，完成即入队归档，到期/磁盘告急清本地。
    # 引擎（rqbit）不可达时循环内部自己跳过，不影响其它后台任务。
    try:
        from services.bt_service import bt_loop
        _spawn_bg("bt-loop", bt_loop)
    except Exception as _bte:  # noqa: BLE001
        log.warning("BT 轮询启动失败: %s", _bte)

    # 衍生品队列（缩略图/预览）：入库即做、做完存着、重复不做。
    # 状态落盘到 app-data/derivatives.json，重启后 processing 自动重置回 queued
    # 续跑；同一 uid 抢占式领取，天然不会并发做两遍。
    # 稳定 ID 索引同时载入：重启后按 unique_id 取网盘缩略图不再有空白窗口。
    from services.derivative_queue import derivative_queue
    from services.storage_provider import storage_index
    storage_index.load()
    from core.task_registry import registry as _task_registry
    _task_registry.spawn("derivatives:worker",
                         lambda: _deferred(_SERVE_GRACE_DELAY, derivative_queue.worker_loop),
                         label="衍生品队列")

    # 索引初始化：把历史归档记录（几百条）灌进 uid -> 路径/缩略图 的持久索引。
    # 索引是这次新引入的，历史记录不在里面，不补的话第一次打开云端页会看到
    # 「有文件、没缩略图」。按目录分组刷新，595 条记录只发十几次列表请求。
    async def _index_bootstrap_later():
        await asyncio.sleep(20)   # 等后端会话/OpenList 登录态就绪
        try:
            from services.derivative_queue import bootstrap_from_archive_jobs
            await bootstrap_from_archive_jobs()
        except Exception as _be:  # noqa: BLE001
            log.debug("存储索引初始化失败: %s", _be)

    _spawn_bg("index-bootstrap", _index_bootstrap_later, 0.0)


@app.on_event("shutdown")
async def _shutdown():
    global _relay_task, _auto_archive_task, _flood_wait_timer_task, _watch_task, _prewarm_task
    if _tasks_warm_task is not None and not _tasks_warm_task.done():
        _tasks_warm_task.cancel()
    if _prewarm_task is not None and not _prewarm_task.done():
        _prewarm_task.cancel()
        try:
            await _prewarm_task
        except asyncio.CancelledError:
            pass
    if _relay_task is not None and not _relay_task.done():
        _relay_task.cancel()
        try:
            await _relay_task
        except asyncio.CancelledError:
            pass
    if _auto_archive_task is not None and not _auto_archive_task.done():
        _auto_archive_task.cancel()
        try:
            await _auto_archive_task
        except asyncio.CancelledError:
            pass
    if _flood_wait_timer_task is not None and not _flood_wait_timer_task.done():
        _flood_wait_timer_task.cancel()
        try:
            await _flood_wait_timer_task
        except asyncio.CancelledError:
            pass
    if _watch_task is not None and not _watch_task.done():
        _watch_task.cancel()
        try:
            await _watch_task
        except asyncio.CancelledError:
            pass

    throttle_shutdown()

    # 统一收尾（第 3 项）：后台任务只管登记，不各自手写 cancel。
    # 两个落盘状态强制 flush 一次，避免节流窗口里丢掉最后几秒的变更。
    try:
        from core.task_registry import registry as _task_registry
        _task_registry.cancel_all()
    except Exception:  # noqa: BLE001
        pass
    try:
        from services.derivative_queue import derivative_queue as _dq
        _dq.save(force=True)
    except Exception:  # noqa: BLE001
        pass
    try:
        from services.storage_provider import storage_index as _si
        _si.save(force=True)
    except Exception:  # noqa: BLE001
        pass

    await BACKEND.close()
    for t in list(_ARCHIVE_TASKS.values()):
        t.cancel()
    for c in (_openlist_client, _openlist_upload_client):
        try:
            await c.aclose()
        except Exception:
            pass


# ---------------------------------------------------------------------
# 6. 单测 Mock 深度透传兼容模块
# ---------------------------------------------------------------------
import routers.auth as _r_auth
import routers.dashboard as _r_dashboard
import routers.tasks as _r_tasks
import routers.browse as _r_browse
import routers.library as _r_library
import routers.archive as _r_archive
import routers.subscriptions as _r_subscriptions
import routers.system as _r_system
import routers.api as _r_api
import services.openlist_service as _s_openlist
import services.watermark_service as _s_watermark
import services.throttle_service as _s_throttle
import services.notification_service as _s_notification
import services.backup_service as _s_backup
import services.doctor_service as _s_doctor
import services.retrieve_service as _s_retrieve
import services.archive_service as _s_archive
import services.subscription_service as _s_subscription
import services.media_service as _s_media
import services.task_service as _s_task
import services.browse_service as _s_browse
import core.config as _c_config
import core.state as _c_state
import core.logging as _c_logging
import core.auth as _c_auth
import core.backend as _c_backend
import core.templates as _c_templates

_ALL_DEPENDENT_MODULES = [
    _r_auth, _r_dashboard, _r_tasks, _r_browse, _r_library,
    _r_archive, _r_subscriptions, _r_system, _r_api,
    _s_openlist, _s_watermark, _s_throttle, _s_notification, _s_backup,
    _s_doctor, _s_retrieve, _s_archive, _s_subscription,
    _s_media, _s_task, _s_browse,
    _c_config, _c_state, _c_logging, _c_auth, _c_backend, _c_templates
]


class _BridgeCompatibilityModule(types.ModuleType):
    """透传 patch 到依赖模块并实时代理单例状态的动态兼容模块"""
    def __getattribute__(self, key: str) -> Any:
        if key.startswith("__"):
            return super().__getattribute__(key)
        if key in _c_state.__dict__:
            return getattr(_c_state, key)
        return super().__getattribute__(key)

    def __setattr__(self, key: str, value: Any) -> None:
        super().__setattr__(key, value)
        for mod in _ALL_DEPENDENT_MODULES:
            if hasattr(mod, key):
                try:
                    setattr(mod, key, value)
                except Exception:
                    pass



sys.modules[__name__].__class__ = _BridgeCompatibilityModule


if __name__ == "__main__":
    import sys
    import uvicorn
    uvicorn.run("bridge_server:app", host=BRIDGE_HOST, port=BRIDGE_PORT, reload=False)

