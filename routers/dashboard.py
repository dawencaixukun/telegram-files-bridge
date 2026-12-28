# -*- coding: utf-8 -*-

"""
routers/dashboard.py — 表现层路由模块：仪表盘主页与健康探针
"""
from core import *
from services import *
import os
from fastapi import APIRouter, Request, Response
from fastapi.responses import FileResponse, HTMLResponse



router = APIRouter()

@router.get("/", response_class=HTMLResponse)
async def dashboard(request: Request):
    ctx = await _ctx(request, "dashboard", "dashboard")
    return templates.TemplateResponse("dashboard.html", ctx)


@router.get("/favicon.ico")
async def favicon():
    """根路径图标。

    head 里引用的是 /static/favicon.ico（带内容哈希版本戳），但浏览器与部分
    抓取器仍会直接探根路径。这条路由与 PUBLIC_PATHS 里的 "/favicon.ico" 配套，
    否则未登录状态下会被门禁 302 到 /login，图标退化成默认地球。
    """
    path = os.path.join(STATIC_DIR, "favicon.ico")
    if not os.path.isfile(path):
        return Response(status_code=404)
    return FileResponse(path, media_type="image/x-icon",
                        headers={"Cache-Control": "public, max-age=86400"})


@router.get("/health")
async def health():
    """存活探针。

    ok 只代表 **bridge 自身**在跑。缩略图、文件列表、下载提交全部依赖 Java
    后端 :8123；后端整挂时 bridge 依然回 200 —— 这正是本次「云端归档缩略图
    全空白」排障里最误导人的一环：服务看着是健康的，只有图片默默 404。

    这里把后端可达性一并带出来，但**不改 ok 的语义**（既有探活与监控依赖
    它），另开 backend 字段。ping 自带 TTL 缓存，频繁探测不会打穿后端。
    """
    backend_ok, backend_msg = await BACKEND.ping()
    # rqbit 版本：rqbit 的 HTTP API 没有版本端点，由 compose 注入 RQBIT_VERSION
    # 环境变量（与 rqbit 镜像标签同源）；体检卡直接显示，镜像装错当场现形。
    rqbit_ver = os.environ.get("RQBIT_VERSION", "").strip()
    return {
        "ok": True,
        "backend": {"ok": backend_ok, "message": backend_msg},
        "rqbit": {"version": rqbit_ver},
    }

