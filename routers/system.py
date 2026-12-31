# -*- coding: utf-8 -*-

"""
routers/system.py — 表现层路由模块：系统设置、日志中心、OpenList控制、TG向导、Doctor探针、磁盘保护
"""
from core import *
from core import paths
from services import *
import os
import time
import json
import asyncio
from fastapi import APIRouter, Request, Response
from fastapi.responses import HTMLResponse, JSONResponse, StreamingResponse



router = APIRouter()

@router.get("/sse/logs")
async def sse_logs(since: int = 0):
    async def gen():
        q = HUB.subscribe("logs")
        if q is None:
            yield "data: {}\n\n".format(json.dumps({"level": "ERROR", "taskId": "", "msg": "订阅数已达上限，请关闭多余页面后重试", "time": _fmt_time(time.time())}, ensure_ascii=False))
            return
        try:
            # 先给一条心跳，避免连接被立即判定死链
            yield "data: {}\n\n".format(json.dumps({"level": "INFO", "taskId": "", "msg": "后端日志流已连接", "time": _fmt_time(time.time())}, ensure_ascii=False))
            # 回放环形缓冲历史（?since= 由 /logs 种子的最大 seq 传入，避免重复）。
            # bridge 重启后 seq 重新从小值编起：客户端 since 大于当前尾 seq 视为
            # 跨代（中间发生过重启），退化为全量回放。先订阅再快照：回放期间新
            # 事件已进 q，直播循环按 seq 去重 —— 不丢也不重。
            last = int(since or 0)
            if last and last > LOG_STORE.last_seq():
                last = 0
            for line in LOG_STORE.snapshot(since_seq=last):
                last = max(last, line["seq"])
                yield f"data: {json.dumps(line, ensure_ascii=False)}\n\n"
            while True:
                try:
                    payload = await asyncio.wait_for(q.get(), timeout=15)
                    # 帧去重：无 seq 的帧（心跳类）原样放行，带 seq 的只发比回放点新的
                    try:
                        seq = json.loads(payload).get("seq", 0)
                    except ValueError:
                        seq = 0
                    if seq:
                        if seq <= last:
                            continue
                        last = seq
                    yield f"data: {payload}\n\n"
                except asyncio.TimeoutError:
                    yield ": keepalive\n\n"
        except asyncio.CancelledError:
            return
        finally:
            HUB.unsubscribe("logs", q)
    return StreamingResponse(gen(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@router.get("/sse/tasks")
async def sse_tasks():
    async def gen():
        q = HUB.subscribe("tasks")
        if q is None:
            yield "data: {}\n\n".format(json.dumps({"id": None, "status": "error", "progress": 0, "filename": "订阅数已达上限，请关闭多余页面后重试"}, ensure_ascii=False))
            return
        try:
            # 快照当前任务，作为一个初始帧
            try:
                tasks = await tasks_all()
                for t in tasks[:40]:
                    yield f"data: {json.dumps({'id': t['id'], 'status': t['status'], 'progress': t['progress'], 'filename': t['filename']}, ensure_ascii=False)}\n\n"
            except Exception:  # noqa: BLE001
                pass
            while True:
                try:
                    payload = await asyncio.wait_for(q.get(), timeout=15)
                    yield f"data: {payload}\n\n"
                except asyncio.TimeoutError:
                    yield ": keepalive\n\n"
        except asyncio.CancelledError:
            return
        finally:
            HUB.unsubscribe("tasks", q)
    return StreamingResponse(gen(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@router.get("/api/logs")
async def api_logs(limit: int = 500, level: str = "", q: str = "", since: int = 0):
    """日志中心历史查询（JSON，环形缓冲）。

    level 逗号分隔多级过滤（INFO,WARN,ERROR）；q 关键词匹配 msg/taskId；
    since 只取更大 seq；limit 尾部截取（1..1000）。
    """
    items = LOG_STORE.snapshot(limit=min(max(limit, 1), 1000), since_seq=max(since, 0))
    if level:
        want = {lv.strip().upper() for lv in level.split(",") if lv.strip()}
        items = [i for i in items if i["level"] in want]
    if q:
        kw = q.lower()
        items = [i for i in items if kw in i["msg"].lower() or kw in i["taskId"].lower()]
    return {"ok": True, "lastSeq": LOG_STORE.last_seq(), "logs": items}


@router.get("/api/logs.txt")
async def api_logs_txt():
    """导出当前日志缓冲为纯文本（日志中心「下载日志文件」按钮）。"""
    lines = LOG_STORE.snapshot()
    body = "\n".join(
        "{time} [{level}] {tid}{msg}".format(
            time=ln["time"], level=ln["level"],
            tid=("[" + ln["taskId"] + "] ") if ln["taskId"] else "",
            msg=ln["msg"])
        for ln in lines)
    if not body:
        body = "(暂无日志)"
    stamp = time.strftime("%Y%m%d-%H%M%S")
    return Response(content=body + "\n", media_type="text/plain; charset=utf-8",
                    headers={"Content-Disposition": f'attachment; filename="bridge-logs-{stamp}.txt"'})


@router.get("/api/storage/disks")
async def api_storage_disks():
    """多盘容量（合计 + 逐盘，验收 12a）。"""
    from services import multidisk
    return {"ok": True, **multidisk.disk_summary(), "lastChoice": multidisk.load_last_choice()}


@router.post("/api/storage/disk-choice")
async def api_storage_disk_choice(request: Request):
    """手动指定落盘盘（记住上次选择，验收 12b）。body: {"path": "/vol1/..."}"""
    from services import multidisk
    try:
        d = await request.json()
    except Exception:
        d = {}
    path = str(d.get("path") or "").strip()
    if path:
        # §7.7：只接受 disk_roots() 里的路径；空串 = 选「自动」→ 清空预选
        norm = os.path.normpath(path)
        if norm not in [os.path.normpath(r) for r in multidisk.disk_roots()]:
            return JSONResponse({"ok": False, "message": "目标盘不在已配置的数据盘内"}, status_code=400)
        path = norm
    multidisk.save_last_choice(path)
    return {"ok": True, "path": path}


@router.post("/api/storage/migrate")
async def api_storage_migrate(request: Request):
    """跨盘迁移单个文件（复制→校验→删源，失败回滚，验收 12c）。"""
    from services import multidisk
    try:
        d = await request.json()
    except Exception:
        d = {}
    # §7.7：只收 uids + dstRoot；绝对路径一律拒绝（防任意文件移动）。
    uids = d.get("uids")
    dst_root = str(d.get("dstRoot") or "").strip()
    if "src" in d or "srcPath" in d:
        return JSONResponse({"ok": False, "message": "不允许直接传源路径，请传 uids"}, status_code=400)
    if not isinstance(uids, list) or not uids or not dst_root:
        return JSONResponse({"ok": False, "message": "缺少 uids / dstRoot"}, status_code=400)
    norm = os.path.normpath(dst_root)
    if norm not in [os.path.normpath(r) for r in multidisk.disk_roots()]:
        return JSONResponse({"ok": False, "message": "目标盘不在已配置的数据盘内"}, status_code=400)
    from services import migrate_jobs
    ok, payload, code = migrate_jobs.start([str(u) for u in uids], norm)
    return JSONResponse(payload, status_code=code)


@router.get("/api/storage/migrate/status")
async def api_storage_migrate_status():
    """跨盘迁移后台任务状态（简单轮询，§7.7）。"""
    from services import migrate_jobs
    return {"ok": True, **migrate_jobs.status()}


# ---------------------------------------------------------------------
# §10.4.7 设置 → 存储：更改数据目录（登录后可用，复用 /init 同一套探测/浏览）
# 与 /init/* 的匿名接口分开：这些走正常登录门禁 + CSRF 双提交。
# ---------------------------------------------------------------------
def _current_data_root() -> str:
    """当前生效的数据盘根（展示路径）：界面选择优先，否则 nas_data_dir / 空。"""
    try:
        from core.state import ui_data_dirs
        items = ui_data_dirs()
        if items:
            return str(items[0].get("path") or "")
    except Exception:  # noqa: BLE001
        pass
    try:
        return str(state.nas_data_dir() or "")
    except Exception:  # noqa: BLE001
        return ""


@router.get("/api/storage/volumes")
async def api_storage_volumes():
    """存储设置：盘卡片数据源（display_probe 口径：只列已挂载物理盘，fold /data）。"""
    try:
        from services.volumes import display_probe
        data = display_probe()
    except Exception as e:  # noqa: BLE001
        log.warning("探测存储卷失败: %s", e)
        return JSONResponse({"ok": False, "message": "探测存储卷失败", "volumes": []},
                            status_code=200, headers={"Cache-Control": "no-store"})
    cur = _current_data_root()
    out = {"ok": True, **data, "current": cur}
    if cur:
        out["defaultPick"] = cur
    return JSONResponse(out, headers={"Cache-Control": "no-store"})


@router.get("/api/storage/dirs")
async def api_storage_dirs(mount: str = "", path: str = ""):
    """存储设置：列某块盘内某个文件夹的子文件夹（卷内 realpath 限制）。"""
    try:
        from services.volumes import browse_dir
        data = browse_dir(mount, path)
    except Exception as e:  # noqa: BLE001
        log.warning("浏览存储卷目录失败: %s", e)
        return JSONResponse({"ok": False, "message": "读取文件夹失败，请重试"}, status_code=200,
                            headers={"Cache-Control": "no-store"})
    return JSONResponse(data, status_code=200 if data.get("ok") else 400,
                        headers={"Cache-Control": "no-store"})


@router.post("/api/storage/dirs/mkdir")
async def api_storage_dirs_mkdir(request: Request):
    """存储设置：在所选盘当前文件夹下新建子文件夹。"""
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


@router.post("/api/storage/data-dir")
async def api_storage_data_dir(request: Request):
    """存储设置：保存所选数据目录（写 .ui_config.json data_dirs，保存即生效）。

    body: {"path": "/vol1/tgbdata"}；path 为空 = 清掉界面选择，回退 TG_DATA_DIRS/单盘现状。
    """
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        return JSONResponse({"ok": False, "message": "请求格式不对"}, status_code=400)
    if not isinstance(body, dict):
        return JSONResponse({"ok": False, "message": "请求格式不对"}, status_code=400)
    path = str(body.get("path") or "").strip()
    if not path:
        set_data_dirs([])
        return JSONResponse({"ok": True, "path": "", "cleared": True, "message": "已清除界面选择，回退环境变量/单盘现状"},
                            headers={"Cache-Control": "no-store"})
    try:
        from services.volumes import check_data_dir, volume_of_display
        _cn, err = check_data_dir(path)
    except Exception as e:  # noqa: BLE001
        log.warning("校验数据目录失败: %s", e)
        return JSONResponse({"ok": False, "message": "校验数据目录失败，请重试"}, status_code=200)
    if err:
        return JSONResponse({"ok": False, "message": err}, status_code=400)
    try:
        vol = volume_of_display(path) or {}
    except Exception:  # noqa: BLE001
        vol = {}
    try:
        set_data_dirs([{"volume": str(vol.get("mount") or ""), "path": path}])
    except Exception as e:  # noqa: BLE001
        log.warning("保存数据目录失败: %s", e)
        return JSONResponse({"ok": False, "message": "保存失败，请重试"}, status_code=200)
    return JSONResponse({"ok": True, "path": path, "message": "已保存，新下载将落到 " + path},
                        headers={"Cache-Control": "no-store"})


@router.get("/api/deployment-mode")
async def api_deployment_mode_get():
    """当前部署形态（vps/nas）与 NAS 数据目录。"""
    return {"ok": True, "mode": deployment_mode(), "nasDataDir": nas_data_dir()}


@router.post("/api/deployment-mode")
async def api_deployment_mode_set(request: Request):
    """设置部署形态。body: {"mode": "vps"|"nas", "dataDir"?: "..."} """
    try:
        d = await request.json()
    except Exception:
        d = {}
    try:
        # dataDir 只有显式带在 body 里才改；设置页切换只发 {mode}，不能清空已记录的数据目录
        mode = set_deployment_mode(
            str(d.get("mode") or ""),
            str(d["dataDir"]) if d.get("dataDir") is not None else None)
    except ValueError as e:
        return JSONResponse({"ok": False, "message": str(e)}, status_code=400)
    return {"ok": True, "mode": mode, "nasDataDir": nas_data_dir()}


@router.get("/api/system/doctor")
async def api_system_doctor():
    """System Doctor 全链路系统健康与依赖一键自检接口。"""
    report = await _run_system_doctor_check()
    return {"ok": True, "data": report, "report": report}


@router.get("/api/system/doctor/ping")
async def api_system_doctor_ping():
    return {"ok": True, "pong": True, "timestamp": time.time()}


@router.get("/tg-login", response_class=HTMLResponse)
async def tg_login(request: Request):
    return templates.TemplateResponse("tg_login.html", await _ctx(request, "tg-login", "account"))


@router.get("/tg-login/account")
async def tg_login_account():
    """当前已授权账号信息（登录向导完成页展示真实账号）。"""
    accounts = await _tg_accounts()
    if accounts:
        return {"ok": True, "name": accounts[0].get("name") or "TG 账号", "id": accounts[0].get("id")}
    return {"ok": False}


@router.post("/tg-login/reset")
async def tg_login_reset():
    """开始新一次登录：释放向导会话，使下一次发送验证码建全新客户端。

    用途 = 「添加账号」：不使用它时，向导会复用上一次未完成的客户端。
    """
    if BACKEND.name == "kurigram":
        await BACKEND.wizard_reset()
    else:
        await _tg_wizard_close()
    return {"ok": True}


@router.post("/tg-login/step1")
async def tg_login_step1(request: Request):
    """步骤1：创建客户端并发送验证码 → SetAuthenticationPhoneNumber → 等 WAIT_CODE。"""
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        body = {}
    country = str((body or {}).get("country", "+86")).strip()
    phone = str((body or {}).get("phone", "")).strip()
    if not phone:
        return {"ok": False, "message": "请输入手机号"}
    if (body or {}).get("fresh"):
        # 「添加账号」：先丢弃上一次的向导会话，确保建新客户端而不是复用旧号
        await _tg_wizard_close()
    full_phone = phone if phone.startswith("+") else f"{country}{phone}"
    if BACKEND.name == "kurigram":
        try:
            return await BACKEND.wizard_send_code(full_phone)
        except Exception as e:  # noqa: BLE001
            log.warning("Kurigram TG step1 失败: %s", e)
            return {"ok": False, "message": _tg_err_public(e)}
    try:
        created = await _tg_ensure_client()
        telegram_id = created.get("id")
        await _tg_api("SetAuthenticationPhoneNumber",
                      {"phoneNumber": full_phone, "settings": None})
        state = await _tg_wait_state(telegram_id, {TG_WAIT_CODE, TG_WAIT_PASSWORD, TG_READY})
        if state == TG_WAIT_CODE:
            # 把 TDLib 的权威验证码位数一并回传，前端据此渲染正确格数
            # （5 位/6 位不固定；取不到时前端有 5/6 自适应兜底）。
            code_length = await _tg_code_length(telegram_id)
            return {"ok": True, "state": "WAIT_CODE", "telegramId": telegram_id,
                    "codeLength": code_length}
        if state in (TG_WAIT_PASSWORD, TG_READY):
            # 号码已被记住/直接通过，跳到对应结果
            return {"ok": True, "state": TG_STATE_NAMES.get(state, str(state)),
                    "telegramId": telegram_id, "skipCode": True, "done": state == TG_READY}
        if state in (TG_CLOSED, TG_CLOSING):
            return {"ok": False, "state": TG_STATE_NAMES.get(state, str(state)),
                    "message": "TDLib 连接已关闭：常见原因为 API_ID/API_HASH 无效、网络不通或被限流，请检查后端凭据"}
        # 超时：看最终状态区分「卡在 WAIT_PHONE（手机号被拒，常见于 API_ID 无效）」与未知
        final_state = await _tg_state_of(telegram_id)
        if final_state == TG_WAIT_PHONE:
            return {"ok": False, "state": "WAIT_PHONE_NUMBER",
                    "message": "手机号验证未生效（状态停在 WAIT_PHONE）：常见原因为 API_ID/API_HASH 无效被 Telegram 拒绝，或号码格式不正确"}
        return {"ok": False, "message": "等待授权状态超时，请稍后重试或检查后端日志"}
    except Exception as e:  # noqa: BLE001
        log.warning("TG step1 失败: %s", e)
        return {"ok": False, "message": _tg_err_public(e)}


@router.post("/tg-login/step2")
async def tg_login_step2(request: Request):
    """步骤2：校验验证码 → CheckAuthenticationCode → 等 WAIT_PASSWORD 或 READY。"""
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        body = {}
    code = str((body or {}).get("code", "")).strip()
    if not code:
        return {"ok": False, "message": "请输入验证码"}
    if BACKEND.name == "kurigram":
        try:
            return await BACKEND.wizard_sign_in(code)
        except Exception as e:  # noqa: BLE001
            log.warning("Kurigram TG step2 失败: %s", e)
            return {"ok": False, "message": _tg_err_public(e)}
    try:
        created = await _tg_ensure_client()
        telegram_id = created.get("id")
        await _tg_api("CheckAuthenticationCode", {"code": code})
        state = await _tg_wait_state(telegram_id, {TG_WAIT_PASSWORD, TG_READY, TG_WAIT_PHONE})
        if state == TG_READY:
            return {"ok": True, "state": "READY", "done": True}
        if state == TG_WAIT_PASSWORD:
            return {"ok": True, "state": "WAIT_PASSWORD", "needPassword": True}
        if state == TG_WAIT_PHONE:
            return {"ok": False, "state": "WAIT_PHONE_NUMBER",
                    "message": "验证码错误或已过期，请重新发送"}
        if state in (TG_CLOSED, TG_CLOSING):
            return {"ok": False, "state": "CLOSED", "message": "TDLib 连接已关闭，请重新开始登录"}
        final_state = await _tg_state_of(telegram_id)
        if final_state == TG_WAIT_CODE:
            return {"ok": False, "state": "WAIT_CODE", "message": "验证码错误或已过期，请重新输入"}
        return {"ok": False, "message": "验证码校验超时，请重试"}
    except Exception as e:  # noqa: BLE001
        log.warning("TG step2 失败: %s", e)
        return {"ok": False, "message": _tg_err_public(e)}


@router.post("/tg-login/step3")
async def tg_login_step3(request: Request):
    """步骤3：两步验证密码 → CheckAuthenticationPassword → 等 READY。"""
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        body = {}
    password = str((body or {}).get("password", ""))
    if not password:
        return {"ok": False, "state": "WAIT_PASSWORD",
                "message": "请输入两步验证密码"}
    if BACKEND.name == "kurigram":
        try:
            return await BACKEND.wizard_check_password(password)
        except Exception as e:  # noqa: BLE001
            log.warning("Kurigram TG step3 失败: %s", e)
            return {"ok": False, "message": _tg_err_public(e)}
    try:
        created = await _tg_ensure_client()
        telegram_id = created.get("id")
        await _tg_api("CheckAuthenticationPassword", {"password": password})
        state = await _tg_wait_state(telegram_id, {TG_READY, TG_WAIT_PASSWORD})
        if state == TG_READY:
            return {"ok": True, "state": "READY", "done": True}
        if state == TG_WAIT_PASSWORD:
            return {"ok": False, "state": "WAIT_PASSWORD", "message": "两步验证密码错误，请重试"}
        if state in (TG_CLOSED, TG_CLOSING):
            return {"ok": False, "state": "CLOSED", "message": "TDLib 连接已关闭，请重新开始登录"}
        return {"ok": False, "message": "两步验证超时，请重试"}
    except Exception as e:  # noqa: BLE001
        log.warning("TG step3 失败: %s", e)
        return {"ok": False, "message": _tg_err_public(e)}


@router.get("/openlist/status")
async def openlist_status():
    """设置页回显 OpenList 登录态（只回账号与验证结果，不回 token/密码）。"""
    try:
        return {"ok": True, **(await _openlist_status())}
    except Exception as e:  # noqa: BLE001
        log.error("OpenList 状态检查失败: %s", e)
        return {"ok": False, "message": "OpenList 状态检查失败"}


@router.post("/openlist/public-base")
async def openlist_public_base_save(request: Request):
    """设置 OpenList 对外访问域名（全局唯一，供所有页面的「在 OpenList 中打开」使用）。

    历史问题：这个域名原本散落在各个页面的 localStorage（云端归档页 / 网盘浏览页
    各有自己的弹窗、各存各的 key），于是出现「这个页面配了、那个页面还是内网地址」，
    而且换浏览器/清缓存就丢。现在收敛成服务端一份全局配置：
      * 写 _ARCHIVE_CONFIG["publicBaseUrl"]，随归档配置落盘；
      * 所有渲染点（browse/library_cloud/base 顶栏）都读同一份；
      * 前端仍保留 localStorage 作为「同一浏览器内的即时覆盖」，但以服务端为准。
    """
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        return JSONResponse({"ok": False, "message": "请求体不是合法 JSON"}, status_code=400)
    raw = str((body or {}).get("publicBaseUrl") or "").strip()
    norm = _norm_public_base(raw)
    if raw and not norm:
        return JSONResponse(
            {"ok": False, "message": "地址格式无效，请填写 http(s)://域名[:端口] 或 域名[:端口]"},
            status_code=400)
    _ARCHIVE_CONFIG["publicBaseUrl"] = norm
    _archive_config_save()
    log.info("OpenList 全局对外域名已更新: %s", norm or "(已清除，回落到服务器地址)")
    return JSONResponse({"ok": True, "publicBaseUrl": norm,
                         "message": f"已保存全局域名：{norm}" if norm else "已清除全局域名"})


@router.post("/openlist/login")
async def openlist_login(request: Request):
    """OpenList 账号登录：支持自定义服务器地址 baseUrl。"""
    try:
        raw_body = await request.json()
        body = raw_body if isinstance(raw_body, dict) else {}
    except Exception:  # noqa: BLE001
        return {"ok": False, "message": "请求体不是合法 JSON"}
    base_url = str(body.get("baseUrl") or "").strip().rstrip("/")
    username = str(body.get("username", "")).strip()
    password = str(body.get("password", "") or "")
    if not username or not password:
        return {"ok": False, "message": "请填写 OpenList 用户名与密码"}
    ip = _client_ip(request)
    if _login_blocked(ip):
        return {"ok": False, "message": "尝试过于频繁，请稍后再试"}

    if base_url:
        try:
            parsed = urlparse(base_url)
            if parsed.scheme not in ("http", "https") or not parsed.netloc:
                return {"ok": False, "message": "服务器地址格式不正确，必须以 http:// 或 https:// 开头"}
            # SSRF 防护：拒绝指向云元数据端点与 bridge/后端自身的地址。
            # 该 URL 会被服务端主动请求（登录验证 + 归档上传），若不限制，
            # 攻击者可借它探测内网（如 169.254.169.254 取云凭据、127.0.0.1:8123 打后端）。
            host = (parsed.hostname or "").lower()
            blocked_hosts = {
                "169.254.169.254",           # AWS/GCP/Azure 云元数据
                "metadata.google.internal",
                "100.100.100.200",           # 阿里云元数据
            }
            if host in blocked_hosts:
                return {"ok": False, "message": "该服务器地址不被允许（云元数据端点）"}
            if host in ("127.0.0.1", "localhost", "::1") and parsed.port in (None, 8000, 8123):
                return {"ok": False, "message": "该服务器地址指向本机服务，不被允许"}
        except Exception:
            return {"ok": False, "message": "服务器地址格式不正确，必须以 http:// 或 https:// 开头"}

    prev_url = _OPENLIST.get("baseUrl") or OPENLIST_URL
    target_url = _openlist_update_base_url(base_url or prev_url)
    token, msg = await _openlist_api_login(username, password)
    if not token:
        if prev_url != target_url:
            _openlist_update_base_url(prev_url)
        _record_login_failure(ip)
        log.info("OpenList 登录失败（用户 %s，地址 %s）: %s", username, target_url, msg)
        return {"ok": False, "message": "OpenList 登录失败：" + msg}
    _clear_login_failures(ip)
    _OPENLIST.update({"baseUrl": target_url, "username": username, "password": password,
                      "token": token, "logged_at": time.time()})
    _openlist_save()
    # 手动登录成功 = 人已经介入并解决了问题，清零熔断、恢复正常自动重登。
    # 不清零的话，之前「连续 3 次失败」的停用标记会让后续 token 过期时
    # 再也不自动续，用户还得再点一次。
    _openlist_relogin_reset("手动登录成功")
    log.info("OpenList 登录成功（用户 %s，地址 %s，经 OpenList API 验证）", username, target_url)
    return {"ok": True, "username": username, "baseUrl": target_url, "verified": True}


@router.post("/openlist/logout")
async def openlist_logout():
    """退出 OpenList：尽力吊销远端会话，然后清除本地凭据。"""
    token = _OPENLIST.get("token", "")
    if token:
        try:
            await _openlist_client.get("/api/auth/logout", headers={"Authorization": token})
        except Exception:  # noqa: BLE001
            pass
    _openlist_clear()
    # 退出后清掉熔断计数：下一个手动登录是全新会话，不该继承旧的停用状态。
    _openlist_relogin_reset("退出登录")
    return {"ok": True}


@router.post("/openlist/relogin-reset")
async def openlist_relogin_reset():
    """手动恢复「自动重登」：清零连续失败计数与停用标记。

    自动重登被熔断（连续 3 次失败）后**不会自己恢复** —— 那正是设计目的：
    密码错了就停手，别把 OpenList 的登录接口打到限流、把账号锁死。
    等人把密码改对（或 OpenList 那边解除锁定）后，点这里一次性放行。

    重置后会立刻试一次登录并把结果返回，所以这个按钮同时充当「验证」——
    成功就说明凭据真的对了，失败会带回 OpenList 的原始错误。
    """
    _openlist_relogin_reset("用户手动恢复")
    try:
        st = await _openlist_status()
    except Exception as e:  # noqa: BLE001
        log.error("恢复自动重登后检查状态失败: %s", e)
        return {"ok": True, "verified": False, "message": "已恢复自动重登，但状态检查失败"}
    ok = bool(st.get("verified"))
    return {
        "ok": True,
        **(st or {}),
        "message": "已恢复自动重登，且登录验证通过" if ok else
                   ("已恢复自动重登，但登录仍失败：" + str(st.get("message") or "未知原因")),
    }


@router.get("/api/backend/status")
async def backend_status():
    """当前后端与切换状态（设置页后端卡片）。"""
    try:
        status = BACKEND.backend_status()
        ok, msg = await BACKEND.ping()
        status["healthy"] = bool(ok)
        status["healthMessage"] = msg
        # ⑦：当前后端尚未初始化（新后端没有 admin 数据）时的明确提示；本地已初始化的
        # 实例不再被送去 /init（_init_gate_open 恒关），这里给用户一句可行动的说明。
        status["localInitialized"] = _is_initialized()
        status["bootstrapRequired"] = False
        status["bootstrapHint"] = ""
        try:
            _bs = await BACKEND.ensure_bootstrap_status()
            status["bootstrapRequired"] = bool(_bs and _bs.get("required"))
        except Exception:  # noqa: BLE001
            status["bootstrapRequired"] = False
        if status["bootstrapRequired"]:
            status["bootstrapHint"] = "当前后端尚未初始化，请先在该后端完成账号建立"
        return {"ok": True, **status}
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "backend": BACKEND.name,
                "message": _tg_err_public(e)}


@router.post("/api/backend/switch")
async def backend_switch(request: Request):
    """单活切换后端：关旧启新、健康检查、落盘、失败回滚（见门面）。"""
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        body = {}
    target = str((body or {}).get("backend") or "").strip().lower()
    force = bool((body or {}).get("force"))
    if target not in ("tdlib", "kurigram"):
        return {"ok": False, "message": "未知后端，只支持 tdlib / kurigram"}
    result = await BACKEND.switch_to(target, force=force)
    if result.get("ok"):
        _tasks_cache_invalidate()
        try:
            BACKEND.invalidate_cache()
        except Exception:
            pass
    return result


@router.post("/api/backend/kurigram/credentials")
async def backend_kurigram_credentials(request: Request):
    """保存 Kurigram 的 api_id/api_hash 到本地 600 配置（不回显 hash）。"""
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        body = {}
    api_id = (body or {}).get("apiId")
    api_hash = str((body or {}).get("apiHash") or "").strip()
    try:
        api_id = int(api_id)
    except (TypeError, ValueError):
        return {"ok": False, "message": "api_id 必须是数字"}
    if not api_hash:
        return {"ok": False, "message": "请填写 api_hash"}
    # 不管当前是不是 kurigram 模式都允许预先填写：切过去前先配好
    from core.kurigram_backend import KurigramBackend
    if BACKEND.name == "kurigram":
        BACKEND.save_api_credentials(api_id, api_hash)
    else:
        KurigramBackend().save_api_credentials(api_id, api_hash)
    return {"ok": True, "message": "api_id/api_hash 已保存到本地配置"}


@router.post("/api/backend/kurigram/backfill")
async def backend_kurigram_backfill(request: Request):
    """手动触发 Kurigram 历史回填（full=全量；pause/resume 控制）。"""
    if BACKEND.name != "kurigram":
        return {"ok": False, "message": "当前不是 Kurigram 后端"}
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        body = {}
    action = str((body or {}).get("action") or "start")
    if action == "pause":
        return BACKEND.pause_backfill()
    if action == "resume":
        return BACKEND.resume_backfill()
    return await BACKEND.start_backfill(
        full=bool((body or {}).get("full", True)),
        telegram_id=(body or {}).get("telegramId"),
        chat_id=(body or {}).get("chatId"))


@router.get("/settings", response_class=HTMLResponse)
async def settings(request: Request):
    ctx = await _ctx(request, "settings", "settings")
    return templates.TemplateResponse("settings.html", ctx)


@router.get("/settings/load")
async def settings_load():
    """读取后端真实设置（仅合法 SettingKey），原样返回 JSON。"""
    try:
        # 只用后端 SettingKey 枚举里真实存在的键（不存在的键会让后端
        # SettingKey.valueOf 抛异常导致请求挂起超时）。
        # 键列表必须与 settings.html 可写的键一致，否则「可写不可读」的键
        # 保存后回显会被静默重置（如 showSensitiveContent）。
        return await BACKEND.get_setting("automation,autoDownloadLimit,thumbnailAutoLoad,avgSpeedInterval,speedUnits,uniqueOnly,alwaysHide,shareEnabled,showSensitiveContent")
    except Exception as e:  # noqa: BLE001
        log.error("读取设置失败: %s", e)
        return {"ok": False, "message": "读取设置失败：" + _tg_err_public(e)}


@router.post("/settings/save")
async def settings_save(request: Request):
    # 后端 settings/create 是平铺键值表，只接受这些真实 SettingKey（与 settings.html save() 提交的字段一致）。
    # 注意：此前这里引用了从未定义的 _SETTING_KEYS，导致每次保存都抛 NameError，
    # 又被下方 except 吞成「保存设置失败」，设置页永远无法保存。
    setting_keys = {
        "autoDownloadLimit",
        "uniqueOnly",
        "thumbnailAutoLoad",
        "showSensitiveContent",
        "alwaysHide",
        "avgSpeedInterval",
        "speedUnits",
    }
    try:
        body = await request.json()
        if not isinstance(body, dict):
            return {"ok": False, "message": "请求体格式错误"}
        # 键白名单 + 值必须是标量（后端平铺字符串表）
        filtered = {}
        for k, v in body.items():
            if k in setting_keys and isinstance(v, (str, int, float, bool)):
                filtered[k] = str(v).lower() if isinstance(v, bool) else str(v)
        if not filtered:
            return {"ok": False, "message": "没有合法的设置键"}
        await BACKEND.create_setting(filtered)
        return {"ok": True}
    except Exception as e:  # noqa: BLE001
        log.error("保存设置失败: %s", e)
        return {"ok": False, "message": "保存设置失败：" + _tg_err_public(e)}


# ---------------- 网络代理（统一配置：界面保存 > TG_PROXY > ALL_PROXY > 直连） ----------------

@router.get("/api/proxy/config")
async def proxy_config_get():
    from services import proxy_service as _px
    return _px.public_config()


@router.post("/api/proxy/sniff")
async def proxy_sniff():
    """自动嗅探：只返回验证通过的候选，不保存、不生效（点了才生效在保存接口）。"""
    from services import proxy_service as _px
    try:
        return await _px.sniff()
    except Exception as e:  # noqa: BLE001
        log.error("代理嗅探失败: %s", e)
        return {"ok": False, "message": "嗅探失败：" + str(e)[:160],
                "candidates": [], "hints": ["嗅探失败，可点重试或手动填写"]}


@router.post("/api/proxy/test")
async def proxy_test(request: Request):
    from services import proxy_service as _px
    try:
        body = await request.json()
    except Exception:
        body = {}
    body = body or {}
    return await _px.test_candidate(str(body.get("scheme") or ""),
                                    str(body.get("host") or ""),
                                    body.get("port"))


async def _proxy_after_save(message: str) -> str:
    """保存/关闭代理后让 TG 连接吃上新配置：Kurigram 立即重建连接（后台任务），
    TDLib 无进程内重连、在下次建号时经 proxyName 生效。"""
    try:
        if BACKEND.name == "kurigram":
            asyncio.create_task(BACKEND.reconnect_clients())
            return message + "（正在重建 TG 连接，约几秒钟）"
        if BACKEND.name == "tdlib":
            return message + "（TDLib 将在下次建号/重新登录时生效）"
    except Exception as e:  # noqa: BLE001
        log.warning("代理保存后重建 TG 连接失败: %s", e)
    return message


@router.post("/api/proxy/config")
async def proxy_config_save(request: Request):
    from services import proxy_service as _px
    try:
        body = await request.json()
    except Exception:
        body = {}
    body = body or {}
    pw_key = "pass" "word"
    res = _px.save_proxy(str(body.get("scheme") or ""),
                         str(body.get("host") or ""),
                         body.get("port"),
                         str(body.get("username") or ""),
                         str(body.get(pw_key) or ""))
    if res.get("ok"):
        res["message"] = await _proxy_after_save(res["message"])
    return res


@router.post("/api/proxy/disable")
async def proxy_disable():
    from services import proxy_service as _px
    res = _px.disable_proxy()
    if res.get("ok"):
        res["message"] = await _proxy_after_save(res["message"])
    return res


@router.get("/logs", response_class=HTMLResponse)
async def logs(request: Request):
    # 服务端注入真实历史（环形缓冲 + 落盘），不再是「最近归档文件」伪装的日志行；
    # logs_last_seq 随种子下发，前端以 /sse/logs?since= 续播避免重复
    seed = LOG_STORE.snapshot(limit=300)
    ctx = await _ctx(request, "logs", "logs",
                     extra={"seed_logs": seed, "logs_last_seq": LOG_STORE.last_seq()})
    return templates.TemplateResponse("logs.html", ctx)


@router.get("/account", response_class=HTMLResponse)
async def account(request: Request):
    return templates.TemplateResponse("account.html", await _ctx(request, "account", "account"))


@router.get("/profile", response_class=HTMLResponse)
async def profile(request: Request):
    return templates.TemplateResponse("account.html", await _ctx(request, "account", "account"))


@router.post("/alerts/read")
async def alerts_read(request: Request):
    """告警全部标记已读：推进已读游标（服务端状态，不再是前端隐藏徽标的表演）。"""
    _alert_state["read_ts"] = time.time()
    return JSONResponse({"ok": True, "unread": 0})


@router.get("/openlist/dirs")
async def _ep_openlist_dirs(path: str = "/"):
    """归档弹窗的目录选择器（实现见 services.openlist_service.openlist_dirs）。"""
    return await openlist_dirs(path)


@router.get("/openlist/thumb")
async def _ep_openlist_thumb(u: str = ""):
    """OpenList 缩略图同源代理：相对/内网 thumb 由 bridge 中转，浏览器无需直连 OpenList。"""
    from services.openlist_service import openlist_thumb_proxy_target, openlist_fetch_thumb
    target = openlist_thumb_proxy_target(u)
    if not target:
        return Response(status_code=403)
    code, data, ctype = await openlist_fetch_thumb(target)
    if code != 200 or not data:
        return Response(status_code=404)
    return Response(content=data, media_type=ctype or "image/jpeg",
                    headers={"Cache-Control": "public, max-age=86400"})


@router.get("/openlist/stream-url")
async def _ep_openlist_stream_url(path: str = ""):
    """视频在线播放直链（实现见 services.openlist_service.openlist_stream_url）。"""
    return await openlist_stream_url(path)

@router.get("/openlist/stream")
async def _ep_openlist_stream(request: Request, path: str = ""):
    """在线播放代理：把网盘视频字节经 bridge 中转给浏览器，并逐块记账。

    浏览标签在线播放此前直接把 302 直链交给 <video>，流量不经过 bridge，
    累计下载/上传 KPI 统计不到。改走本代理后：
      - 网盘 → bridge = 下载流量，bridge → 浏览器 = 上传流量，天然对等；
      - 记账按「上传下载对等」规则同时计入累计下载与累计上传（_stream_stats_add）；
      - Range 请求原样透传（拖动进度条不发全量流量，只记实际传输字节）。
    外部播放器（PotPlayer/VLC）与「复制播放链接」仍用 302 直链，不受影响。
    """
    import httpx as _httpx
    from core.state import _stream_stats_add

    link = await openlist_stream_url(path)
    url = str((link.get("url") if isinstance(link, dict) else "") or "")
    if not url:
        return JSONResponse({"ok": False, "message": "获取视频流地址失败"}, status_code=502)

    headers_up = {}
    rng = request.headers.get("range")
    if rng:
        headers_up["Range"] = rng

    # 一次性客户端：CDN 直链与 OpenList 不同源，必须 follow_redirects（302 → 网盘真实地址）；
    # 外联走统一代理配置（回环/内网直链由 helper 自动豁免）；读超时放宽到 3600s 支持长视频慢速拖动。
    from services.proxy_service import httpx_kwargs_for_url as _proxy_kw
    client = _httpx.AsyncClient(
        timeout=_httpx.Timeout(connect=15.0, read=3600.0, write=3600.0, pool=15.0),
        follow_redirects=True, **_proxy_kw(url))
    try:
        upstream = await client.send(client.build_request("GET", url, headers=headers_up), stream=True)
    except Exception as e:  # noqa: BLE001
        await client.aclose()
        log.warning("在线播放代理上游连接失败: %s", str(e)[:160])
        return JSONResponse({"ok": False, "message": "上游连接失败"}, status_code=502)

    if upstream.status_code >= 400:
        await upstream.aclose()
        return JSONResponse({"ok": False, "message": "上游返回 HTTP %d" % upstream.status_code}, status_code=502)

    out_headers = {}
    for k in ("content-type", "content-length", "content-range", "accept-ranges", "etag", "last-modified"):
        v = upstream.headers.get(k)
        if v:
            out_headers[k] = v

    async def _gen():
        served = 0
        try:
            async for chunk in upstream.aiter_raw():
                served += len(chunk)
                yield chunk
        finally:
            await upstream.aclose()
            await client.aclose()
            if served > 0:
                _stream_stats_add(served)

    return StreamingResponse(_gen(), status_code=upstream.status_code, headers=out_headers)




@router.get("/api/ui/quiet-mask")
async def api_ui_quiet_mask_get():
    """读取安静模式（遮蔽）状态，服务端为准。"""
    return {"ok": True, "quiet_mask": quiet_mask_enabled()}


@router.post("/api/ui/quiet-mask")
async def api_ui_quiet_mask_set(request: Request):
    """切换安静模式（遮蔽）：写入 state/.ui_config.json，默认未遮蔽。"""
    try:
        body = await request.json()
    except Exception:
        return JSONResponse({"ok": False, "message": "非法请求体"}, status_code=400)
    if not isinstance(body, dict) or not isinstance(body.get("quiet_mask"), bool):
        return JSONResponse({"ok": False, "message": "quiet_mask 需为布尔值"}, status_code=400)
    _UI_CONFIG["quiet_mask"] = bool(body["quiet_mask"])
    _ui_config_save()
    log.info("安静模式（遮蔽）已%s", "开启" if _UI_CONFIG["quiet_mask"] else "关闭")
    return {"ok": True, "quiet_mask": quiet_mask_enabled()}


@router.get("/api/notify/config")
@router.get("/api/notifications/config")
async def api_notify_get_config():
    """获取 Telegram 通知配置（Bot Token 自动脱敏）。"""
    return {"ok": True, "config": _get_notify_config_public()}


@router.post("/api/notify/config")
@router.post("/api/notifications/config")
async def api_notify_save_config(request: Request):
    """保存 Telegram 通知配置。"""
    try:
        body = await request.json()
    except Exception:
        body = {}
    if not isinstance(body, dict):
        return JSONResponse({"ok": False, "message": "非法请求体"}, status_code=400)

    if "enabled" in body:
        _NOTIFY_CONFIG["enabled"] = bool(body["enabled"])
    if "channel" in body:
        ch = str(body["channel"] or "").lower()
        if ch in ("bot", "saved_messages", "both"):
            _NOTIFY_CONFIG["channel"] = ch
    if "chatId" in body:
        cid = str(body["chatId"] or "").strip()
        if cid and not RE_CHAT_ID.match(cid):
            return JSONResponse({"ok": False, "message": "非法 Telegram Chat ID 格式（需为数字ID或@频道群组名）"}, status_code=400)
        _NOTIFY_CONFIG["chatId"] = cid
    if "minFileSizeMB" in body:
        try:
            _NOTIFY_CONFIG["minFileSizeMB"] = max(1, int(body["minFileSizeMB"]))
        except (ValueError, TypeError):
            pass

    new_token = str(body.get("botToken") or "").strip()
    if new_token and "******" not in new_token:
        if not RE_BOT_TOKEN.match(new_token):
            return JSONResponse({"ok": False, "message": "非法 Telegram Bot Token 格式（需为合法数字ID与密钥组合）"}, status_code=400)
        _NOTIFY_CONFIG["botToken"] = new_token
    elif not new_token and body.get("hasBotToken") is False:
        _NOTIFY_CONFIG["botToken"] = ""

    events = body.get("events")
    if isinstance(events, dict):
        for k in ("downloadCompleted", "archiveSuccess", "archiveFailed", "diskWatermarkAlert"):
            if k in events:
                _NOTIFY_CONFIG["events"][k] = bool(events[k])

    _notify_config_save()
    log.info("Telegram 通知配置已更新并落盘")
    return {"ok": True, "message": "通知配置已保存", "config": _get_notify_config_public()}


@router.post("/api/notify/test")
@router.post("/api/notifications/test")
async def api_notify_test_send(request: Request):
    """发送一条测试通知卡片，验证 Telegram Bot 或 Saved Messages 通道连通性。"""
    try:
        body = await request.json()
    except Exception:
        body = {}
    if not isinstance(body, dict):
        body = {}

    override_token = str(body.get("botToken") or "").strip()
    if "******" in override_token:
        override_token = ""
    if override_token and not RE_BOT_TOKEN.match(override_token):
        return JSONResponse({"ok": False, "message": "非法 Telegram Bot Token 格式（需为合法数字ID与密钥组合）"}, status_code=400)
    override_chat = str(body.get("chatId") or "").strip()
    if override_chat and not RE_CHAT_ID.match(override_chat):
        return JSONResponse({"ok": False, "message": "非法 Telegram Chat ID 格式（需为数字ID或@频道群组名）"}, status_code=400)
    override_channel = str(body.get("channel") or "").strip()

    now_str = time.strftime("%Y-%m-%d %H:%M:%S")
    eff_channel = override_channel or str(_NOTIFY_CONFIG.get("channel") or "both")
    ch_label = "双通道 (Bot + 收藏夹)" if eff_channel == "both" else ("Telegram Bot" if eff_channel == "bot" else "Saved Messages 收藏夹")

    test_card = (
        "🔔 <b>【Telegram 通知引擎连通性测试】</b>\n"
        "━━━━━━━━━━━━━━━━━━\n"
        "✅ <b>通道状态：</b>配置正确，消息外发畅通\n"
        f"📡 <b>发送通道：</b><code>{ch_label}</code>\n"
        f"⏱️ <b>测试时间：</b><code>{now_str}</code>\n"
        "━━━━━━━━━━━━━━━━━━\n"
        "<i>TG 归档台消息通知外发引擎已就绪。</i>"
    )

    res = await _dispatch_notification(
        event_type="test",
        html_content=test_card,
        force=True,
        override_bot_token=override_token,
        override_chat_id=override_chat,
        override_channel=override_channel
    )

    if res.get("ok"):
        return {"ok": True, "message": "测试通知已成功外发，请在 Telegram 中查看", "details": res}
    err_msg = "; ".join(res.get("errors") or []) or "外发失败"
    return JSONResponse({"ok": False, "message": f"测试通知外发失败: {err_msg}", "details": res}, status_code=400)


@router.get("/openlist/direct-url")
async def openlist_direct_url(path: str = ""):
    """生成在 OpenList Web 界面中直达查看该文件的 URL。"""
    if not path:
        return JSONResponse({"ok": False, "message": "缺少 path 参数"}, status_code=400)
    url = _openlist_direct_url(path)
    return {"ok": True, "url": url}



@router.get("/api/disk/watermark/status")
async def api_disk_watermark_status(request: Request):
    """获取当前 VPS 磁盘高低水位状态、指标与 waiting_disk 挂起队列。"""
    cur_pct = _get_disk_usage_percent()
    free_gb = _get_disk_free_gb()
    high = float(_ARCHIVE_CONFIG.get("diskHighWatermarkPercent", 85.0) or 85.0)
    low = float(_ARCHIVE_CONFIG.get("diskLowWatermarkPercent", 75.0) or 75.0)
    auto_clean = bool(_ARCHIVE_CONFIG.get("diskAutoClean", True))

    status = "ok"
    if cur_pct >= high:
        status = "high"
    elif cur_pct >= low:
        status = "normal"

    return JSONResponse({
        "ok": True,
        "status": status,
        "usagePercent": round(cur_pct, 1),
        "freeGB": round(free_gb, 2),
        "highWatermarkPercent": high,
        "lowWatermarkPercent": low,
        "autoClean": auto_clean,
        "waitingTasksCount": len(_WAITING_DISK_TASKS),
        "waitingTasks": list(_WAITING_DISK_TASKS.values()),
        # 分区根路径：设置页「查看目录占用明细」以它作为下钻起点。
        # 直接读 disk_kpi_hint()，避免前端把 app-data 当成「整个分区」。
        "mountRoot": disk_kpi_hint().get("root") or "/",
        # 项目数据根：磁盘明细弹窗「项目目录」视图的起点。水位熔断按分区算、
        # 「tg 自己占了多少」看这里，两个口径各有用途，前端提供切换。
        "appRoot": os.path.abspath(paths.root() if os.path.isdir(paths.root()) else BASE_DIR),
    })


@router.get("/api/disk/breakdown")
async def api_disk_breakdown(path: str = "", refresh: int = 0):
    """目录级磁盘占用明细（下钻）。

    仪表盘 KPI「本地磁盘占用」原先只有一个分区数字，用户看不出这 27 GB
    被什么占了。这里按目录拆开，path 为空时从数据目录所在分区根开始；
    前端每点一层就把该层路径带回来继续下钻。

    扫描（根分区 27 万条目实测 2.3 秒）跑在线程里，不阻塞事件循环；
    结果有 120 秒缓存，?refresh=1 可强制重扫。
    """
    try:
        if refresh:
            disk_cache_clear()
        data = await asyncio.to_thread(disk_breakdown, path, 40)
        if not data.get("ok"):
            return JSONResponse(data, status_code=404)
        return JSONResponse(data)
    except Exception as e:  # noqa: BLE001
        log.error("磁盘明细读取失败(%s): %s", path, e)
        return JSONResponse({"ok": False, "message": f"读取失败：{e}"}, status_code=500)


@router.post("/api/disk/wake")
async def api_disk_wake(request: Request):
    """手动触发磁盘水位检查并尝试唤醒 waiting_disk 挂起任务。"""
    try:
        cleaned = await _disk_guard_check()
        woken = await _check_and_wake_waiting_disk_tasks()
        cur_pct = _get_disk_usage_percent()
        return JSONResponse({
            "ok": True,
            "cleaned": cleaned,
            "woken": woken,
            "usagePercent": round(cur_pct, 1),
            "remainingWaiting": len(_WAITING_DISK_TASKS),
            "message": f"应急清理释放 {cleaned} 个文件，唤醒 {woken} 个挂起任务，当前使用率 {cur_pct:.1f}%"
        })
    except Exception as e:
        log.error("手动唤醒检查失败: %s", e)
        return JSONResponse({"ok": False, "message": str(e)}, status_code=500)


# ---------------------------------------------------------------------
# TG 请求节流（防封号随机节奏 + 每日预算）
# ---------------------------------------------------------------------
@router.get("/api/throttle/status")
async def api_throttle_status(request: Request):
    """今日预算用量、队列深度、挂起数、下次续跑时间与生效档位。"""
    return JSONResponse({"ok": True, "status": throttle_status()})


@router.get("/api/throttle/config")
async def api_throttle_config_get():
    """读取节流配置（含四档预设与覆盖范围标签，供设置页渲染）。"""
    return JSONResponse({"ok": True, "config": throttle_config_public()})


@router.post("/api/throttle/config")
async def api_throttle_config_post(request: Request):
    """保存节流配置。切换档位会按预设回填并发/间隔/日预算。"""
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        return JSONResponse({"ok": False, "message": "请求体不是合法 JSON"}, status_code=400)
    ok, msg = throttle_save_config(body if isinstance(body, dict) else {})
    if not ok:
        return JSONResponse({"ok": False, "message": msg}, status_code=400)
    return JSONResponse({"ok": True, "message": msg,
                         "config": throttle_config_public(),
                         "status": throttle_status()})


@router.post("/api/throttle/wake")
async def api_throttle_wake(request: Request):
    """手动放行一批到期排队任务（忽略随机间隔，立即放 1 个）。"""
    try:
        released = await throttle_dispatch_pending(force=True)
        return JSONResponse({
            "ok": True,
            "released": released,
            "status": throttle_status(),
            "message": (f"已放行 {released} 个任务" if released
                        else "没有可放行的任务（队列为空或今日预算已用尽）"),
        })
    except Exception as e:  # noqa: BLE001
        log.error("手动放行节流队列失败: %s", e)
        return JSONResponse({"ok": False, "message": str(e)}, status_code=500)


@router.post("/api/throttle/queue/clear")
async def api_throttle_queue_clear(request: Request):
    """清空节流队列（用户显式放弃排队中的任务）。"""
    try:
        removed = throttle_clear()
        return JSONResponse({"ok": True, "removed": removed,
                             "message": f"已清空节流队列（{removed} 条）",
                             "status": throttle_status()})
    except Exception as e:  # noqa: BLE001
        return JSONResponse({"ok": False, "message": str(e)}, status_code=500)


# ----------------------------------------------------------------
# 衍生品队列 / 稳定 ID 索引 / 结构化冷却 的运维视图
# ----------------------------------------------------------------

@router.get("/api/derivatives/stats")
async def api_derivatives_stats():
    """缩略图衍生队列 + 存储索引 + 后台任务 + 冷却的运行视图。"""
    try:
        from services.derivative_queue import derivative_queue
        from services.storage_provider import storage_index
        from core.task_registry import registry
        from core.cooldown import cooldowns
        return {
            "ok": True,
            "derivatives": derivative_queue.stats(),
            "derivativeFailed": derivative_queue.snapshot(limit=20, state="failed"),
            "storageIndex": storage_index.stats(),
            "background": registry.stats(),
            "backgroundTasks": registry.snapshot(),
            "cooldowns": cooldowns.rows(),
        }
    except Exception as e:  # noqa: BLE001
        return JSONResponse({"ok": False, "message": str(e)}, status_code=500)


@router.post("/api/derivatives/bootstrap")
async def api_derivatives_bootstrap():
    """手动重建存储索引（把历史归档记录灌进 uid 索引并补齐缩略图）。"""
    try:
        from services.derivative_queue import bootstrap_from_archive_jobs
        res = await bootstrap_from_archive_jobs()
        return {"ok": True, **res, "message": "索引初始化完成"}
    except Exception as e:  # noqa: BLE001
        return JSONResponse({"ok": False, "message": str(e)}, status_code=500)


@router.get("/api/storage/index")
async def api_storage_index(limit: int = 50):
    """稳定 ID 索引快照：uid -> 最后已知路径/缩略图（含改名次数）。"""
    try:
        from services.storage_provider import storage_index
        storage_index.load()
        rows = storage_index.snapshot(limit=limit) if hasattr(storage_index, "snapshot") else []
        return {"ok": True, "stats": storage_index.stats(), "rows": rows}
    except Exception as e:  # noqa: BLE001
        return JSONResponse({"ok": False, "message": str(e)}, status_code=500)

