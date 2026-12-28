# -*- coding: utf-8 -*-

"""
routers/auth.py — 表现层路由模块：身份认证、登录表单、初始化向导与改密登出
"""
from core import *
from services import *
import os
import re
import asyncio
from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse



router = APIRouter()

@router.get("/login", response_class=HTMLResponse)
async def login(request: Request, error: str = ""):
    return templates.TemplateResponse("login.html", {
        "request": request, "variant": "login", "error": error,
        "initialized": _is_initialized(),
    })


@router.post("/login", response_class=HTMLResponse)
async def login_submit(request: Request):
    ip = _client_ip(request)
    if _login_blocked(ip):
        return templates.TemplateResponse("login.html", {"request": request, "variant": "login", "error": "尝试过于频繁，请稍后再试"})
    form = await request.form()
    username = str(form.get("username", ""))
    password = str(form.get("password", ""))
    try:
        await BACKEND.auth_login(username, password)
        # 记住凭据供 401 自愈重登；登录成功后清空上一会话的缓存
        BACKEND.set_credentials(username, password)
        _save_backend_credentials(username, password)
        BACKEND.invalidate_cache()
        _tasks_cache_invalidate()
        CHAT_SOURCE_CACHE["key"] = None
        CHAT_SOURCE_CACHE["value"] = None
        _clear_login_failures(ip)
        # 登录成功后立即在后台异步预热任务数据，当客户端完成 303 跳转发起 GET / 时，数据已就绪（耗时降至毫秒级）
        try:
            asyncio.create_task(tasks_all(force=True))
        except Exception:
            pass
        # 首次登录先走初始化引导（TG 后端/网盘配置引导）；走完过就直达首页
        resp = RedirectResponse(url="/" if onboarding_done() else "/onboarding", status_code=303)
        # 浏览器会话与后端会话分离：签发 bridge 自身的门禁 cookie
        _set_portal_cookie(resp)
        return resp
    except Exception as e:  # noqa: BLE001
        _record_login_failure(ip)
        log.error("登录失败: %s", e)
        # 区分限流（429）与凭据错误，避免诱导被限流者继续试密码
        status = getattr(getattr(e, "response", None), "status_code", None)
        if status == 429:
            return templates.TemplateResponse("login.html", {"request": request, "variant": "login", "error": "尝试过于频繁，请稍后再试"})
        # 固定文案：避免把后端内网 URL 回显到登录页
        return templates.TemplateResponse("login.html", {"request": request, "variant": "login", "error": "用户名或密码错误，或后端不可达"})


import secrets as _secrets

_INIT_CODE_FILE = paths.secrets(".bootstrap_code")


def _init_bootstrap_code() -> str:
    """初始化一次性码（owner 16:21 第 2 条）：优先 env TG_BOOTSTRAP_CODE，否则生成
    随机码 XXXX-XXXX-XXXX 并持久化到 secrets/.bootstrap_code（600），页面直接展示可复制。"""
    env = os.environ.get("TG_BOOTSTRAP_CODE", "").strip()
    if env:
        return env
    try:
        if os.path.isfile(_INIT_CODE_FILE):
            with open(_INIT_CODE_FILE, encoding="utf-8") as f:
                code = f.read().strip()
            if code:
                return code
    except Exception:  # noqa: BLE001
        pass
    raw = _secrets.token_hex(6).upper()
    code = f"{raw[0:4]}-{raw[4:8]}-{raw[8:12]}"
    try:
        os.makedirs(os.path.dirname(_INIT_CODE_FILE), exist_ok=True)
        with open(_INIT_CODE_FILE, "w", encoding="utf-8") as f:
            f.write(code)
        try:
            os.chmod(_INIT_CODE_FILE, 0o600)
        except OSError:
            pass
    except Exception as e:  # noqa: BLE001
        log.warning("写入一次性码失败: %s", e)
    return code


@router.get("/init", response_class=HTMLResponse)
async def init(request: Request):
    if not await _init_gate_open():
        # 初始化是一次性动作：已完成时不再向全网开放表单
        return RedirectResponse(url="/login", status_code=302)
    return templates.TemplateResponse("login.html", {
        "request": request, "variant": "init", "error": "",
        "bootstrap_code": _init_bootstrap_code(),
    })


@router.get("/init/volumes")
async def init_volumes():
    """初始化页存储位置探测：列出容器可见挂载卷（挂载点/总容量/已用/可用/是否可写）+ 默认卷。

    仅在 /init 开放期间（尚未初始化）可匿名访问；初始化完成后返回 403。
    """
    if not await _init_gate_open():
        return JSONResponse({"ok": False, "message": "初始化已完成，卷探测接口已关闭", "volumes": []},
                            status_code=403)
    try:
        from services.volumes import display_probe
        data = display_probe()
    except Exception as e:  # noqa: BLE001
        log.warning("探测存储卷失败: %s", e)
        return JSONResponse({"ok": False, "message": "探测存储卷失败", "volumes": [], "defaultMount": "",
                             "defaultDir": "/vol1/docker/tgb"}, status_code=200)
    return JSONResponse({"ok": True, **data}, headers={"Cache-Control": "no-store"})


@router.get("/init/dirs")
async def init_dirs(mount: str = "", path: str = ""):
    """初始化页数据文件夹选择器：列出某卷内当前文件夹下的子文件夹（只读，卷内 realpath 限制）。

    仅在 /init 开放期间（尚未初始化）可匿名访问；初始化完成后返回 403。
    path 省略时用该卷默认目录（<卷>/docker/tgb）；目录不存在则回退到最近的已存在上级，exists=False。
    """
    if not await _init_gate_open():
        return JSONResponse({"ok": False, "message": "初始化已完成，目录浏览接口已关闭"}, status_code=403)
    try:
        from services.volumes import browse_dir
        data = browse_dir(mount, path)
    except Exception as e:  # noqa: BLE001
        log.warning("浏览存储卷目录失败: %s", e)
        return JSONResponse({"ok": False, "message": "读取文件夹失败，请重试"}, status_code=200,
                            headers={"Cache-Control": "no-store"})
    return JSONResponse(data, status_code=200 if data.get("ok") else 400,
                        headers={"Cache-Control": "no-store"})


@router.post("/init/dirs/mkdir")
async def init_dirs_mkdir(request: Request):
    """初始化页数据文件夹选择器：在某卷当前文件夹下新建子文件夹（只允许卷内真实路径）。"""
    if not await _init_gate_open():
        return JSONResponse({"ok": False, "message": "初始化已完成，目录浏览接口已关闭"}, status_code=403)
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        return JSONResponse({"ok": False, "message": "请求格式不对"}, status_code=400)
    if not isinstance(body, dict):
        return JSONResponse({"ok": False, "message": "请求格式不对"}, status_code=400)
    try:
        from services.volumes import create_subdir
        data = create_subdir(str(body.get("mount") or ""), str(body.get("parent") or ""),
                             str(body.get("name") or ""))
    except Exception as e:  # noqa: BLE001
        log.warning("新建文件夹失败: %s", e)
        return JSONResponse({"ok": False, "message": "新建文件夹失败，请重试"}, status_code=200,
                            headers={"Cache-Control": "no-store"})
    return JSONResponse(data, status_code=200 if data.get("ok") else 400,
                        headers={"Cache-Control": "no-store"})


@router.post("/init", response_class=HTMLResponse)
async def init_submit(request: Request):
    """首启初始化：把一次性码/账号透传给后端 bootstrap。"""
    ip = _client_ip(request)
    if _login_blocked(ip):
        return templates.TemplateResponse("login.html", {"request": request, "variant": "init", "error": "尝试过于频繁，请稍后再试"})
    if not await _init_gate_open():
        return RedirectResponse(url="/login", status_code=303)
    form = await request.form()
    otp = str(form.get("otp", "")).strip()
    # 引导第一问：部署形态（VPS/NAS），初始化成功后落库（ui-nas-01 §1）
    dep_mode = str(form.get("deployment_mode", "vps")).strip().lower()
    if dep_mode not in ("vps", "nas"):
        dep_mode = "vps"
    nas_dir = str(form.get("nas_data_dir", "")).strip()
    username = str(form.get("username", "")).strip().lower()
    password = str(form.get("password", ""))
    password2 = str(form.get("password2", ""))
    if password != password2:
        return templates.TemplateResponse("login.html", {"request": request, "variant": "init", "error": "两次输入的密码不一致"})
    if len(password) < 6 or len(password) > 256:
        return templates.TemplateResponse("login.html", {"request": request, "variant": "init", "error": "密码长度必须在 6 到 256 位之间"})
    if not otp:
        return templates.TemplateResponse("login.html", {"request": request, "variant": "init", "error": "请输入初始化一次性码"})
    # 后端用户名规则：[a-z0-9][a-z0-9._-]{2,63}
    if not re.fullmatch(r"[a-z0-9][a-z0-9._-]{2,63}", username):
        return templates.TemplateResponse("login.html", {"request": request, "variant": "init", "error": "用户名需 3-64 位小写字母/数字/._- 开头为字母或数字"})
    # NAS 形态：先把界面选的数据文件夹校验/探针做完再创建管理员（spec §10.5 保存即生效）；
    # 不可写就当场拒绝，不留一个「初始化成功但数据目录用不了」的半成品。
    nas_dir_final = ""
    if dep_mode == "nas":
        try:
            from services.volumes import prepare_data_dir, check_data_dir
            nas_dir_final = prepare_data_dir(nas_dir)
            _cn, _err = check_data_dir(nas_dir_final)
        except Exception as e:  # noqa: BLE001
            log.warning("数据目录校验异常（按原值继续）: %s", e)
            _err, nas_dir_final = "", (nas_dir_final or nas_dir)
        if _err:
            return templates.TemplateResponse("login.html", {"request": request, "variant": "init", "error": _err})
    try:
        await BACKEND.auth_bootstrap(otp, username, password)
        # 初始化成功 = 管理员已创建；bridge 记住该凭据用于会话过期自愈，
        # 并落盘一次性标志防止 /init 被重放
        BACKEND.set_credentials(username, password)
        _save_backend_credentials(username, password)
        _mark_initialized()
        try:
            BACKEND.invalidate_bootstrap_status()
        except Exception:  # noqa: BLE001
            pass
        dir_to_store = nas_dir_final if dep_mode == "nas" else ""
        try:
            set_deployment_mode(dep_mode, dir_to_store)
        except Exception as e:  # noqa: BLE001
            log.warning("写入部署形态失败（按默认 VPS 继续）: %s", e)
        if dep_mode == "nas" and dir_to_store:
            # 界面选的盘根落 .ui_config.json data_dirs（spec §10.5：优先级高于 TG_DATA_DIRS）
            try:
                from services.volumes import volume_of_display
                _vol = volume_of_display(dir_to_store) or {}
                set_data_dirs([{"volume": str(_vol.get("mount") or ""), "path": dir_to_store}])
            except Exception as e:  # noqa: BLE001
                log.warning("保存界面选定的数据盘根失败: %s", e)
        _clear_login_failures(ip)
        # 初始化第一段完成 → 进引导页第二段：TG 后端凭据 + 网盘（可跳过）
        resp = RedirectResponse(url="/onboarding", status_code=303)
        _set_portal_cookie(resp)
        return resp
    except Exception as e:  # noqa: BLE001
        _record_login_failure(ip)
        log.error("bootstrap 失败: %s", e)
        # 只透出可操作的文案；区分码无效/过期 vs 其他
        detail = _tg_err(e)
        if "TOKEN" in detail.upper() or "码" in detail:
            friendly = "初始化码无效或已过期（一次性码 15 分钟有效），请重新获取"
        elif "NETWORK" in detail.upper() or "LOCAL" in detail.upper():
            friendly = "初始化请求来源受限：bootstrap 仅允许本机/内网发起"
        else:
            friendly = "初始化失败：" + _tg_err_public(e)
        return templates.TemplateResponse("login.html", {"request": request, "variant": "init", "error": friendly})


# ---------------------------------------------------------------------
# 初始化引导 · 第二段（gtask_aa38a05a56）
# 第一段 /init 已选好部署形态并建好管理员；这一段引导用户填 TG 后端
# （api_id/api_hash，必填）和网盘 OpenList（可跳过），走完才进首页。
# ---------------------------------------------------------------------
def _onboarding_tg_creds_saved() -> bool:
    """TG API 凭据是否已配置（后端不支持该查询时按未配置处理，不炸页面）。"""
    try:
        return bool(BACKEND.has_api_credentials())
    except Exception:
        return False


@router.get("/onboarding", response_class=HTMLResponse)
async def onboarding(request: Request):
    """初始化引导页：展示已选部署形态 + TG 后端/网盘配置引导。

    · /init 成功后直接落到这里；已有安装下一次登录也会补走一次；
    · 完成或跳过都会写入 onboarding_done，之后登录直达首页；
    · 已配置过的项会显示「已配置」，可只补缺的那项。
    """
    nas_dir = nas_data_dir()
    nas_vol = None
    if nas_dir:
        try:
            from services.volumes import volume_for_dir
            nas_vol = volume_for_dir(nas_dir)
        except Exception:  # noqa: BLE001
            nas_vol = None
    return templates.TemplateResponse("onboarding.html", {
        "request": request,
        "mode": deployment_mode(),
        "nas_dir": nas_dir,
        "nas_vol": nas_vol,
        "tg_creds_saved": _onboarding_tg_creds_saved(),
        "openlist_saved": bool(_OPENLIST.get("baseUrl") or _OPENLIST.get("username")),
        "done": onboarding_done(),
    })


@router.post("/onboarding/complete")
async def onboarding_complete():
    """结束初始化引导（完成或跳过）→ 之后登录直达首页。"""
    try:
        set_onboarding_done(True)
    except Exception as e:  # noqa: BLE001
        log.warning("写入 onboarding_done 失败: %s", e)
        return {"ok": False, "message": "保存引导状态失败，请重试"}
    return {"ok": True}


@router.post("/auth/password")
async def auth_password(request: Request):
    """修改管理台密码（透传后端 /auth/password）。

    后端契约：成功=204 且**立即吊销该账号全部会话**并清空 tf_admin/tf_csrf。
    bridge 必须：更新自愈凭据 → 清空 cookie jar → 立即用新密码重登，
    否则改密成功后全站数据请求 401 且自愈必然失败。
    """
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        return {"ok": False, "message": "请求体不是合法 JSON"}
    old_password = str((body or {}).get("oldPassword", "") or (body or {}).get("currentPassword", "") or (body or {}).get("old", ""))
    new_password = str((body or {}).get("newPassword", "") or (body or {}).get("new", ""))
    if not old_password or not new_password:
        return {"ok": False, "message": "请填写旧密码与新密码"}
    if len(new_password) < 6 or len(new_password) > 256:
        return {"ok": False, "message": "新密码长度必须在 6 到 256 位之间"}
    try:
        await BACKEND.auth_password(old_password, new_password)
        # 凭据先更新，再清失效会话，再自愈重登（顺序不可颠倒）
        BACKEND.set_credentials(username=BACKEND.username, password=new_password)
        _save_backend_credentials(BACKEND.username, new_password)
        try:
            BACKEND.clear_cookies()
        except Exception:  # noqa: BLE001
            pass
        relog = await BACKEND.relogin()
        # 轮换门禁密钥：所有已签发的 portal token / CSRF token 立即失效
        try:
            global _PORTAL_SECRET
            data = secrets.token_bytes(32)
            os.makedirs(os.path.dirname(_SECRET_FILE), exist_ok=True)
            fd = os.open(_SECRET_FILE, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "wb") as f:
                f.write(data)
            _PORTAL_SECRET = data
        except Exception as e:  # noqa: BLE001
            log.error("轮换 portal 密钥失败: %s", e)
        return {"ok": True, "relogin": relog}
    except Exception as e:  # noqa: BLE001
        log.error("修改密码失败: %s", e)
        return {"ok": False, "message": "修改密码失败：" + _tg_err_public(e)}


@router.post("/auth/logout")
async def logout(request: Request):
    # 后端会话是 bridge 进程内共享的（自愈重登依赖它），浏览器登出
    # 只删自身门禁 cookie，不调用 /auth/logout（否则会杀掉共享后端
    # 会话、断开 WS 中继，影响所有在线访客）。
    resp = RedirectResponse(url="/login", status_code=303)
    resp.delete_cookie(PORTAL_COOKIE, path="/")
    resp.delete_cookie(CSRF_COOKIE, path="/")
    return resp

