# -*- coding: utf-8 -*-
"""
services/archive_service.py — 网盘归档工作流调度引擎
====================================================
负责归档任务生命周期、流式上传调度、文件指纹去重查重、失败分类诊断与自动归档扫描。
"""
import os
import re
import time
import secrets
import asyncio
import posixpath
import hashlib
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple
from core.config import (
    _fmt_size, _fmt_time, _clean_archive_filename,
    _resolve_host_local_path, _archive_norm_dir, _archive_join,
    _ensure_archive_ext, _same_file_name,
    _archive_unique_name, _archive_name_suffix,
    _keyword_dir_match,
    _CUSTOM_FILE_NOTES, _is_meaningless_filename,
)
from core.state import (
    _ARCHIVE_JOBS, _ARCHIVE_CONFIG, _DELETED_LOCAL_UIDS, _QUICK_ARCHIVE_REGISTRY, _SUB_RULES, _archive_save, _archive_config_save, _archive_sem, _archive_registry_lookup, _archive_public, _archive_state_of, _archive_latest_raw_of,
    _archive_path_owners, _archive_upload_lock_ctx, _ARCHIVE_CONCURRENCY, _TASKS_CACHE,
    _downloaded_registry_get,
)
from core.backend import BACKEND
from core.logging import log, LOG_STORE
from services.openlist_service import (
    _openlist_token, _openlist_relogin, _openlist_mkdir_tree, _openlist_put_once, _openlist_ready, _openlist_direct_url, _openlist_client, _openlist_env, _OpenListAuthErr, _openlist_stat,
    _openlist_stat_ex, _openlist_verify_size, _openlist_list_all,
    _openlist_tree_index, _openlist_tree_locate, _openlist_tree_spawn,
    _upgrade_thumb_url, _normalize_thumb_url,
    STAT_OK, STAT_MISSING, STAT_UNKNOWN,
)
from services.notification_service import notify_archive_success, notify_archive_failed
from core import paths

_ARCHIVE_TASKS: Dict[str, Any] = {}
_SWEEP_LOCK = asyncio.Lock()
_AUTO_ARCHIVE_MAX_ATTEMPTS = 3

_OPENLIST_OFF_HINT = "OpenList 未挂载/未登录，请到设置页登录后归档"


def _arch_button_view(f: Dict[str, Any], openlist_ready: bool, local_exists: bool = True) -> Dict[str, Any]:
    arch = f.get("archive")
    if arch:
        st = arch.get("state")
        if st == "uploading":
            return {"enabled": False, "label": "归档中 %s%%" % (arch.get("progress") or 0),
                    "title": arch.get("remotePath") or ""}
        if st == "queued":
            return {"enabled": False, "label": "排队中…", "title": arch.get("remotePath") or ""}
        if st == "done":
            if not local_exists:
                return {"enabled": False, "label": "已归档",
                        "title": ("已归档到 " + (arch.get("remotePath") or "") + "（本地文件已清理）")}
            return {"enabled": openlist_ready, "label": "重新归档",
                    "title": ("已归档到 " + (arch.get("remotePath") or ""))
                             if openlist_ready else _OPENLIST_OFF_HINT}
        if st == "failed":
            if not local_exists:
                return {"enabled": False, "label": "归档失败 (本地已清理)",
                        "title": (arch.get("error") or "归档失败，且本地文件已不存在")}
            return {"enabled": openlist_ready, "label": "归档失败 · 重试",
                    "title": (arch.get("error") or "归档失败，点击重试")
                             if openlist_ready else _OPENLIST_OFF_HINT}
    if not local_exists and str(f.get("_download_status") or "") == "completed":
        return {"enabled": False, "label": "本地已清理", "title": "本地文件已被删除或清理"}
    if not openlist_ready:
        return {"enabled": False, "label": "立即归档", "title": _OPENLIST_OFF_HINT}
    if not f.get("unique_id"):
        return {"enabled": False, "label": "立即归档", "title": "该记录缺少 uniqueId，无法归档"}
    if str(f.get("_download_status") or "") != "completed":
        return {"enabled": False, "label": "立即归档",
                "title": "文件尚未下载完成，下载完成后可归档"}
    if not local_exists:
        return {"enabled": False, "label": "本地已清理", "title": "本地文件已不存在"}
    return {"enabled": True, "label": "立即归档", "title": "上传到 OpenList 云端归档"}


def _enrich_archive(f: Dict[str, Any], openlist_ready: bool,
                    arch_index: Optional[Any] = None) -> Dict[str, Any]:
    # 云端归档行用的是 camelCase 的 uniqueId，任务行用的是 _unique_id ——
    # 只认其中一个会让 uid 索引在某一侧永久失效。三个都认。
    uid = f.get("_unique_id") or f.get("unique_id") or f.get("uniqueId")
    uid_str = str(uid) if uid else ""
    f["unique_id"] = uid_str
    lp = _resolve_host_local_path(f.get("local_path"))
    local_exists = bool(lp and os.path.exists(lp) and uid_str not in _DELETED_LOCAL_UIDS)
    f["local_exists"] = local_exists
    f["can_delete_local"] = local_exists or (str(f.get("_download_status") or "") == "completed" and uid_str not in _DELETED_LOCAL_UIDS)
    f["archivable"] = bool(uid) and str(f.get("_download_status") or "") == "completed" and local_exists
    if arch_index is not None:
        latest_view = arch_index.latest_of(uid_str) if uid_str else None
        f["archive"] = _archive_public(latest_view) if latest_view else None
    else:
        f["archive"] = _archive_state_of(uid_str) if uid_str else None
    # 记录说「本地已删」但文件确实在盘上（归档后又被重新下载、路径也换了），
    # 不能让前端继续显示「已归档 (本地已删)」——那是在撒谎。纠正成待清理：
    # 前端会显示「已归档 · 本地有新副本」，等对账核验云端一致后自动删掉。
    arch_view = f.get("archive")
    if local_exists and isinstance(arch_view, dict) and arch_view.get("localDeleted"):
        arch_view["localDeleted"] = False
        arch_view["localReappeared"] = True
    if isinstance(f.get("archive"), dict) and f["archive"].get("remotePath"):
        f["archive"]["openlist_url"] = _openlist_direct_url(f["archive"]["remotePath"])
    f["arch_btn"] = _arch_button_view(f, openlist_ready, local_exists)
    # 已归档到网盘的文件，缩略图直接问网盘要（取不到就空串，模板退回 TG）。
    _arch_view = f.get("archive") or {}
    # 先按当前路径读最新目录快照，再按稳定 ID 兜底：快照刚由 _cloud_verify_remote_dir
    # 刷新过，thumb 里的临时 token 是最新的；持久索引可能存着旧 token，不能反过来压住它。
    f["ol_thumb"] = (_ol_thumb_of_path(
                         _arch_view.get("remotePath") or _arch_view.get("remote_path") or "")
                     or _ol_thumb_of_uid(uid_str))
    return f


def _archive_public_local(job: Dict[str, Any]) -> Dict[str, Any]:
    """_archive_public 的「本地实况校正」版本，供前端轮询用。

    归档任务里的 local_deleted 是「当初删过」的历史事实，不代表现在磁盘上没有
    同名同内容的新副本（重新下载、换账号目录都会产生）。前端只看 localDeleted
    就写「已归档 (本地已删)」，于是出现「页面说已删、磁盘 2GB 还在」的矛盾。
    这里按实况纠正：文件确实还在 → localDeleted=False + localReappeared=True，
    前端改为「已归档 · 本地有新副本」，等对账核验云端一致后自动清理。
    """
    view = _archive_public(job)
    if view.get("localDeleted"):
        uid = str(job.get("unique_id") or "")
        lp = _resolve_host_local_path(str(job.get("local_path") or ""))
        if not (lp and os.path.exists(lp)):
            lp = _archive_find_local_copy(job)
        if lp and os.path.exists(lp) and uid not in _DELETED_LOCAL_UIDS:
            view["localDeleted"] = False
            view["localReappeared"] = True
    return view


from services.watermark_service import _delete_local_file_by_job


async def _archive_worker(job: Dict[str, Any]) -> None:
    """归档单个任务。并发受 _archive_sem 限制（见 core/state.py 的说明）。

    关键：**拿到信号量之前不得改状态**。旧实现虽然把 state='uploading' 写在
    信号量内部，但 _archive_enqueue 会给每个排队文件立刻 create_task，
    而前端读到的「归档中」等于已入队数量（实测单轮入队 35 个），
    用户观感就是「并发过头、一堆卡在归档中」，而真实并发一直是 2。
    现在排队中保持 queued（前端显示「排队中」），真正拿到并发额度才转
    uploading，状态与实际资源占用严格一致。
    """
    if job.get("state") in ("done", "cancelled"):
        return
    # 排队阶段显式标记，供前端区分「已入队等待」与「正在上传」
    if str(job.get("state") or "") in ("", "queued"):
        job["state"] = "queued"
        job.setdefault("error", "")
        _archive_save()
    async with _archive_sem:
        if job.get("state") in ("done", "cancelled"):
            return
        job["state"] = "uploading"
        job["progress"] = 0
        job["error"] = ""
        job["updated_at"] = time.time()
        _archive_save()
        try:
            token = await _openlist_token()

            lp = _resolve_host_local_path(str(job.get("local_path") or ""))
            job["local_path"] = lp
            local_exists = await asyncio.to_thread(os.path.exists, lp)
            if not local_exists:
                # 本地已被删除时不能一律报失败：先核对云端是否已存在完整副本。
                # 典型场景：同一文件被重复入队，前一个任务已归档并删本地，
                # 后到的任务就会误报「本地文件不存在」并长期挂在失败列表里。
                #
                # 但「探测失败」不能被当成「云端没有」——那会把一个其实已归档的
                # 文件判成永久性 source_missing（前端置灰不可重试），死记录再也
                # 出不来。三态里只有明确 missing/0 字节才允许走失败分支。
                expected = int(job.get("size_bytes") or 0)
                st_code, cloud_size, _raw = await _openlist_stat_ex(token, job["remote_path"])
                if st_code == STAT_OK and cloud_size > 0 and (not expected or cloud_size == expected):
                    job["state"] = "done"
                    job["progress"] = 100
                    job["archived_at"] = time.time()
                    job["updated_at"] = job["archived_at"]
                    job["error"] = ""
                    job["remote_size"] = cloud_size
                    job["local_deleted"] = True
                    _archive_save()
                    log.info("本地文件已被删除，但云端已存在完整副本，判定为已归档: %s（%d 字节）",
                             job["remote_path"], cloud_size)
                    return
                if st_code == STAT_UNKNOWN:
                    raise RuntimeError(
                        "本地文件不存在，且云端状态未能确认（OpenList 探测超时），稍后重试可自动判定")
                raise RuntimeError(
                    "本地文件不存在或已被移动，且云端没有完整副本（云端 %s 字节）"
                    % (cloud_size if st_code == STAT_OK else "缺失"))
            size = await asyncio.to_thread(os.path.getsize, lp)
            if size <= 0:
                raise RuntimeError("本地文件为空（0 字节），无法归档")
            job["size_bytes"] = size

            if job.get("policy") == "skip":
                skip_code, skip_size, _skip_raw = await _openlist_stat_ex(token, job["remote_path"])
                remote_stat = {"size": skip_size} if skip_code == STAT_OK else None
                if skip_code == STAT_UNKNOWN:
                    # 查不清就按「云端可能有同名文件」处理会静默覆盖用户已有文件；
                    # 按「不存在」处理会白传一遍。宁可走覆盖上传（幂等、只花带宽），
                    # 但必须在日志里说清为什么没走 skip。
                    log.warning("跳过策略：云端同名文件状态未能确认（探测超时），改为覆盖上传: %s",
                                job["remote_path"])
                    job["policy"] = "overwrite"
                if remote_stat is not None:
                    remote_size = int(remote_stat.get("size") or 0)
                    # 关键红线：只有云端文件**大小与本地一致且非 0** 才允许跳过并删本地。
                    # 历史事故：上传被取消/中断后云端残留 0 字节空壳，旧逻辑只判「存在」，
                    # 于是判 done 并执行 deleteLocal —— 本地被删、云端是空文件，真实数据丢失。
                    if remote_size == size and remote_size > 0:
                        job["state"] = "done"
                        job["progress"] = 100
                        job["archived_at"] = time.time()
                        job["error"] = ""
                        job["updated_at"] = job["archived_at"]
                        job["remote_size"] = remote_size
                        _archive_save()
                        log.info("归档跳过（云端已存在完整同名文件，大小一致 %d 字节）: %s",
                                 remote_size, job["remote_path"])
                        notify_archive_success(job)
                        if job.get("delete_local"):
                            await _delete_local_file_by_job(job)
                        return
                    # 云端存在但大小不符（0 字节或残缺）：绝不当成功，继续走覆盖上传修复它
                    log.warning(
                        "云端同名文件不完整（云端 %s 字节 / 本地 %s 字节），不跳过，改为重新上传覆盖: %s",
                        remote_size, size, job["remote_path"])
                    job["policy"] = "overwrite"

            await _openlist_mkdir_tree(token, str(job["remote_dir"]))

            # 同路径串行（数据丢失级防线二）：文件名唯一化只保证**新**入队的任务
            # 不撞车，但历史遗留 / 重试任务仍可能指向同一路径。两个上传并发写同一
            # 路径时 OneDrive 返回 resourceModified（eTag mismatch），多轮重试全灭
            # （实测日志 30 次）；顺利时则静默覆盖。这里按路径加锁串行化。
            async with _archive_upload_lock_ctx(str(job.get("remote_path") or "")):
                try:
                    await _openlist_put_once(token, job)
                except _OpenListAuthErr:
                    token = await _openlist_relogin()
                    await _openlist_put_once(token, job)
                except FileNotFoundError:
                    # 竞态：同一文件被重复入队，拿到锁时另一路已归档成功并按
                    # deleteLocal 删掉了本地文件（实测线上 1 例）。这不是失败，
                    # 重新核对云端：完整就判 done，否则才如实报源文件已丢失。
                    verify_code2, verify_size2 = await _openlist_verify_size(token, job["remote_path"])
                    if verify_code2 == STAT_OK and verify_size2 == size:
                        job["state"] = "done"
                        job["progress"] = 100
                        job["archived_at"] = time.time()
                        job["updated_at"] = job["archived_at"]
                        job["error"] = ""
                        job["remote_size"] = verify_size2
                        job["local_deleted"] = True
                        _archive_save()
                        log.info("上传时本地文件已被并行任务清理，但云端副本完整，判定已归档: %s（%d 字节）",
                                 job["remote_path"], verify_size2)
                        return
                    raise RuntimeError("本地文件在归档过程中被删除，且云端没有完整副本，请重新下载后再归档")

                # 上传返回 200 不等于落盘完整：必须回查云端真实大小再判成功。
                # 只有确认 size 与本地一致，才允许写 done 并按 deleteLocal 删本地文件。
                #
                # 三态闭环（线上实测痛点）：fs/get 单文件探测在 OneDrive 侧会飙到
                # 10~12s，旧逻辑一次超时就直接判「核验失败」，53 条告警里 8 条是
                # 「文件其实已传完」的假失败。现在：重试 → 目录列表兜底 → 仍查不清
                # 时才报错，且报的是「无法确认」而不是「不存在」，绝不当成 0 字节
                # 去触发整文件重传；也确实存疑时延后由下一轮 sweep 复查。
                verify_code, verify_size = await _openlist_verify_size(token, job["remote_path"])
                if verify_code == STAT_OK and verify_size != size:
                    # 拿到了确定的大小且不一致 → 这才是真的没传完整，重新上传
                    raise RuntimeError(
                        f"上传后云端大小核验不一致（云端 {verify_size} 字节 / 本地 {size} 字节），判定归档未完成")
                if verify_code != STAT_OK:
                    # 结论未知：不删本地、不判失败，交给自动归档下一轮复查。
                    # 判 failed 会让用户看到一条无从下手的告警，且源文件若被清理
                    # 就再也救不回来 —— 保持可重试状态才是安全侧。
                    job["state"] = "unverified"
                    job["error"] = ""
                    job["verify_pending"] = True
                    job["verify_attempts"] = int(job.get("verify_attempts") or 0) + 1
                    job["updated_at"] = time.time()
                    _archive_save()
                    log.warning(
                        "上传完成但云端大小暂时无法确认（第 %d 次）：%s，已延后复查，本地文件保留",
                        job["verify_attempts"], job["remote_path"])
                    return

            job["state"] = "done"
            job["progress"] = 100
            job["archived_at"] = time.time()
            job["updated_at"] = job["archived_at"]
            job["remote_size"] = verify_size
            _archive_save()
            log.info("归档完成: %s → %s（已核验 %d 字节）", job["filename"], job["remote_path"], verify_size)
            # 入库即做：把「取网盘原生缩略图」交给衍生品队列。
            # 队列持久化 + 抢占 + 去重，重启不会重做已经做完的，也不会因为
            # 两个人同时打开页面就把同一张图做两遍。
            try:
                from services.derivative_queue import derivative_queue
                from services.storage_provider import storage_index
                _uid = str(job.get("unique_id") or "")
                _rp = str(job.get("remote_path") or "")
                if _uid:
                    if _rp:
                        storage_index.remember(_uid, _rp,
                                               name=job.get("filename"),
                                               size=job.get("size"))
                    derivative_queue.enqueue(
                        _uid, name=str(job.get("filename") or ""),
                        remote_path=_rp, source="archive")
            except Exception as _de:  # noqa: BLE001
                log.debug("归档完成入队衍生品失败: %s", _de)
            notify_archive_success(job)
            # 删本地前预抽帧存服务器缓存：之后云端文件白图/无图直接读
            # 抽帧图，不必再走直链分段抽。失败不影响归档结果。
            try:
                from services.thumb_frame_service import preextract_for_archive
                await preextract_for_archive(
                    str(job.get("unique_id") or ""),
                    _resolve_host_local_path(str(job.get("local_path") or "")),
                    filename=str(job.get("filename") or ""))
            except Exception as _fe:  # noqa: BLE001
                log.debug("归档预抽帧失败: %s", _fe)
            if job.get("delete_local"):
                await _delete_local_file_by_job(job)
        except asyncio.CancelledError:
            # 取消有两种来源，必须区分开：
            #   1) 用户点「取消」→ routers/archive.py 会先把 job 置 cancelled 再
            #      task.cancel()，这里看到的状态已经是 cancelled，保持原样即可。
            #   2) **进程退出** → bridge_server 的 shutdown 对所有 in-flight 任务
            #      调 task.cancel()，此时 job 还是 uploading/queued。旧代码一律写
            #      「用户已取消」，于是每次重启都凭空产生一批「用户已取消」记录，
            #      而文件其实还躺在本地、从未归档 —— 实测线上 5 个「本地在存」的
            #      文件就是这样被标记的（09:16:05 两条、03:10:24 两条…同一秒成对
            #      出现，正好等于并发槽位，明显是批量取消而非人工点击）。
            #      这类必须可自动重试，不能伪装成用户的决定。
            if str(job.get("state") or "") in ("cancelled",) or job.get("user_cancelled"):
                job["error"] = job.get("error") or "用户已取消"
                job["user_cancelled"] = True
                log.info("归档已取消: %s", job["filename"])
            else:
                job["state"] = "queued"
                job["resume_pending"] = True
                job["error"] = "上传被中断（bridge 重启），可重试"
                job["interrupted_by_restart"] = True
                log.info("归档被进程退出中断，已标记为待续跑: %s", job["filename"])
            job["updated_at"] = time.time()
            _archive_save()
        except RuntimeError as e:
            job["state"] = "failed"
            job["error"] = str(e)
            job["updated_at"] = time.time()
            _archive_save()
            log.warning("归档失败（%s → %s）: %s", job["filename"], job["remote_path"], e)
            notify_archive_failed(job)
        except Exception as e:  # noqa: BLE001
            job["state"] = "failed"
            job["error"] = "上传失败：" + e.__class__.__name__
            job["updated_at"] = time.time()
            _archive_save()
            log.error("归档异常（%s）: %s", job["filename"], e)
            notify_archive_failed(job)
        finally:
            _ARCHIVE_TASKS.pop(job.get("id"), None)
            # 归档成功 → 延迟刷一次目录快照，让这个新文件的缩略图能走网盘
            # （否则要等下一次有人访问云端页、且过了 90s TTL 才轮到它）。
            if str(job.get("state") or "") == "done" and job.get("remote_dir"):
                # 本次归档成功可能取代了同文件早先的失败记录（重试/换任务重归档），
                # 立刻收敛，告警中心不用等下次巡检才消失。
                try:
                    _archive_supersede_stale_failures()
                except Exception:  # noqa: BLE001
                    pass
                try:
                    asyncio.get_running_loop().create_task(
                        _refresh_cloud_thumbs_after_archive(str(job.get("remote_dir"))))
                except Exception:  # noqa: BLE001
                    pass
            from services.subscription_service import _sub_on_job_finished
            _sub_on_job_finished(job)


_REMOTE_DIR_LIST_CACHE: Dict[str, Tuple[float, int, set, List[Dict[str, Any]]]] = {}

# ---- 云端目录快照：陈旧返回 + 后台单飞刷新 ----
# 历史问题：/library/cloud 在请求里同步跑 OpenList fs/list（单目录实测 1.9s，
# 冷时 10s），整页被它堵住；而这份数据只用来给卡片打「云端在存 / 已失效」角标。
# 现在：永远先用手里最新快照渲染（哪怕过期），过期了在后台刷新，下一次访问即新值。
_CLOUD_VERIFY_TTL = 90.0
# 单次渲染最多发几路「目录快照后台刷新」。归档目录被整理成几十个子目录后，
# 每个子目录都要单独列一次；不设上限就是一次几十个并发打到 OpenList。
_CLOUD_VERIFY_SPAWN_CAP = 12
# 刚归档完的文件在目录快照里可能还没刷新出来（上传完成不失效快照、TTL 90s）。
# 这个宽限期内一律按「核验中」显示，不判云端失效。
_CLOUD_FRESH_GRACE = 300.0
_CLOUD_VERIFY_CACHE: Dict[str, Dict[str, Any]] = {}      # dir -> {names, files, ts}
_CLOUD_VERIFY_INFLIGHT: Dict[str, Any] = {}              # dir -> asyncio.Task（单飞）


def _ol_thumb_of_path(remote_path: str) -> str:
    """按网盘绝对路径取「网盘原生缩略图」，取不到返回空串。

    云端归档 / 本地在存两个页面都用它：只要文件已经在网盘里，图就问网盘要。
    走 TG 的 /preview 要同时满足「TDLib 本地有该文件」「bridge 会话绑了 telegram」
    「当天缩略图配额没用完」三个条件，任一不满足就是空白破图，而这三个条件
    全在服务端，用户只能看到「缩略图坏了」。

    只读 _CLOUD_VERIFY_CACHE，不发网络请求 —— 调用方在渲染整页卡片，不能等 IO。
    快照缺失（刚重启、刚归档、目录还没轮到刷新）时返回空串，由模板退回 /preview。
    """
    rp = str(remote_path or "").strip()
    if not rp:
        return ""
    d = posixpath.dirname(rp) or "/"
    n = posixpath.basename(rp)
    if not n:
        return ""
    snap = _CLOUD_VERIFY_CACHE.get(d)
    if not snap:
        return ""
    thumbs = snap.get("thumbs")
    if isinstance(thumbs, dict):
        return _normalize_thumb_url(thumbs.get(n, ""))
    # 兼容升级瞬间的旧快照（还没重建索引）
    for f in snap.get("files") or []:
        if str(f.get("name") or "") == n:
            t = str(f.get("thumb") or "")
            return _normalize_thumb_url(t) if t else ""
    return ""


def _ol_thumb_of_uid(uid: str) -> str:
    """按**稳定 ID**取网盘缩略图 —— 改名/移动之后依然有效。

    三级来源，都不发网络请求（调用方在渲染整页卡片，不能等 IO）：
      1. storage_index：uid -> thumb 的持久索引，重启不丢；
      2. derivative_queue：入库即做的衍生品队列，做完就存着；
      3. 空串 —— 由模板退回 TG /preview 或占位图。

    这三级的共同点是不看路径。旧方案只按 remote_path 查目录快照，文件在
    OpenList 里被改名/移动后路径就漂了，图随之变空 —— 线上那三成空白缩略图
    就是这么来的。
    """
    key = str(uid or "").strip()
    if not key:
        return ""
    # pm-006：模块只导入一次，属性每次现取 —— 以前每行（713 行/次）都走一次
    # `from services.storage_provider import storage_index`，cProfile 里这里是
    # 首请求 ~0.1s 的开销之一；现取属性仍兼容测试里对 storage_index 的 monkeypatch。
    sp = _storage_provider_mod()
    if sp is not None:
        try:
            t = _normalize_thumb_url(sp.storage_index.thumb_of(key))
            if t:
                return t
        except Exception:  # noqa: BLE001
            pass
    dq = _derivative_queue_mod()
    if dq is not None:
        try:
            t = _normalize_thumb_url(dq.derivative_queue.thumb_of(key))
            if t:
                return t
        except Exception:  # noqa: BLE001
            pass
    return ""


_SP_MOD: Any = None
_DQ_MOD: Any = None


def _storage_provider_mod() -> Any:
    global _SP_MOD
    if _SP_MOD is None:
        try:
            from services import storage_provider as _m
            _SP_MOD = _m
        except Exception:  # noqa: BLE001
            return None
    return _SP_MOD


def _derivative_queue_mod() -> Any:
    global _DQ_MOD
    if _DQ_MOD is None:
        try:
            from services import derivative_queue as _m
            _DQ_MOD = _m
        except Exception:  # noqa: BLE001
            return None
    return _DQ_MOD


async def _cloud_verify_remote_dir(d: str) -> None:
    """拉一次某个云端目录的全量列表并写进快照（翻页拉全，见 _openlist_list_all）。"""
    try:
        token = await _openlist_token()
        code, content, _msg = await _openlist_list_all(token, d)
        if code != 200:
            return
        names = {str(c.get("name") or "") for c in content}
        files = [c for c in content if isinstance(c, dict) and not c.get("is_dir")]
        # 顺手把「文件名 → 网盘原生缩略图」建好索引：这份列表本来就带 thumb，
        # 以前只用来判存在性，thumb 被白丢；而按目录建索引后取图是 O(1)，
        # 整页几十张卡片不会为了缩略图反复遍历同一个列表。
        thumbs = {}
        for c in files:
            _n = str(c.get("name") or "")
            _t = str(c.get("thumb") or "")
            if _n and _t:
                thumbs[_n] = _normalize_thumb_url(_t)
        _CLOUD_VERIFY_CACHE[d] = {"names": names, "files": files,
                                  "thumbs": thumbs, "ts": time.monotonic()}
        # 顺手把「uid -> 路径/缩略图」写进持久索引：目录快照是内存态、90s TTL，
        # 重启即空；索引落盘后按 unique_id 取图不再有重启空白窗口。
        try:
            from services.storage_provider import storage_index
            for c in files:
                _uid = str(c.get("unique_id") or c.get("uid") or "")
                if not _uid:
                    continue
                storage_index.remember(
                    _uid, posixpath.join(d, str(c.get("name") or "")),
                    name=str(c.get("name") or ""),
                    size=c.get("size"),
                    thumb=_normalize_thumb_url(str(c.get("thumb") or "")))
        except Exception as _e:  # noqa: BLE001
            log.debug("写存储索引失败(%s): %s", d, _e)
    except Exception as e:  # noqa: BLE001
        log.debug("云端目录校验失败(%s): %s", d, e)
    finally:
        _CLOUD_VERIFY_INFLIGHT.pop(d, None)


async def _refresh_cloud_thumbs_after_archive(d: str, delay: float = 8.0) -> None:
    """归档成功后延迟刷一次该目录快照，让新文件的网盘缩略图尽快可用。

    为什么要等几秒：刚上传完 OpenList 那边缩略图还没生成完，立刻刷新拿到的
    列表里 thumb 是空的，反而会把已经有的索引覆盖成空。8 秒是实测能覆盖
    OneDrive/OpenList 生成缩略图的窗口。
    """
    try:
        await asyncio.sleep(delay)
        d = str(d or "").strip()
        if not d:
            return
        await _cloud_verify_remote_dir(d)
        _CLOUD_VERIFY_INFLIGHT.pop(d, None)
    except Exception as e:  # noqa: BLE001
        log.debug("归档后刷新网盘缩略图快照失败(%s): %s", d, e)


async def _prewarm_cloud_thumbs() -> None:
    """启动后预热「云端目录快照」，让云端归档页第一次访问就用上**网盘原生缩略图**。

    快照（_CLOUD_VERIFY_CACHE）是内存态，进程重启即清空。不预热的话，重启后
    头几页卡片只能回落到 TG 的 /preview —— 那条路要 TDLib 本地缓存、要 bridge
    会话绑定 telegram、还要吃当天缩略图配额，三个条件任一断了就是空白破图。

    归档目录通常只有几个到几十个，串行 + 0.15s 间隔慢慢拉，不给 OpenList 一次
    几十个并发。整个预热在后台跑，不阻塞启动，也不影响首屏。
    """
    try:
        dirs = sorted({str(j.get("remote_dir") or "") for j in _ARCHIVE_JOBS.values()
                       if str(j.get("state") or "") == "done" and j.get("remote_dir")})
    except Exception as e:  # noqa: BLE001
        log.debug("云端缩略图预热：收集目录失败: %s", e)
        return
    if not dirs:
        return
    # 等后端/OpenList 登录态就绪，避免启动瞬间那几个 401 白跑
    await asyncio.sleep(5)
    ok = 0
    for d in dirs[:80]:
        try:
            await _cloud_verify_remote_dir(d)
            ok += 1
        except Exception as e:  # noqa: BLE001
            log.debug("云端缩略图预热跳过(%s): %s", d, e)
        await asyncio.sleep(0.15)
    log.info("云端目录快照预热完成：%d/%d 个目录（网盘缩略图已就绪）", ok, len(dirs))


async def prewarm_cloud_archive() -> None:
    """pm-006：启动即预热 /library/cloud 的两段冷路径（原始文件快照 + OpenList 树索引）。

    冷态实测：原始文件快照（首次要拉起 Kurigram/pyrogram）3.8s、递归树索引 1.4s，
    以前全压在第一个请求上。这里在后台单飞预热（与请求触发的刷新共用同一份任务），
    请求路径上一律不等待：没快照先渲染台账行，台账外文件等索引好了下一轮自然出现。
    """
    # 先让端口刚打开时的第一个请求跑完：这里若立刻开算，会和首请求抢同一个事件循环
    # （实测把冷态 TTFB 顶出 500ms）。实测慢盘时首请求要 ~0.45s、加上收尾能到 0.7s，
    # 0.6s 的发车点正好撞上，这里放宽到 2s —— 预热只是后台补图/补快照，晚 2s 不影响首屏。
    await asyncio.sleep(2.0)
    try:
        rows = [{"remote_dir": str(j.get("remote_dir") or "")}
                for j in _ARCHIVE_JOBS.values()
                if str(j.get("state") or "") == "done" and j.get("remote_dir")]
        roots = _cloud_scan_roots(rows)
        for root in roots:
            try:
                _openlist_tree_spawn(root, None)
            except Exception as e:  # noqa: BLE001
                log.debug("预热 OpenList 树索引失败(%s): %s", root, e)
        _raw_files_spawn()
        # 提前把云端归档行算一遍（首次会懒加载模块，实测 150-250ms）与挂载列表拉一遍，
        # 这样首个 /library/cloud 请求进来时这两项都已在缓存里。注意不能放 startup 里 await
        # （会推迟端口就绪时间），这里作为后台任务跑，与首请求共享 single-flight。
        try:
            from services.openlist_service import openlist_mounts as _ol_mounts
            await asyncio.gather(_ol_mounts(), _cloud_archive_rows())
        except Exception as e:  # noqa: BLE001
            log.debug("预热 OpenList 挂载/云端行失败: %s", e)
        log.info("云端归档页预热已启动：原始文件快照 + %d 个扫描根树索引 + OpenList 挂载", len(roots))
    except Exception as e:  # noqa: BLE001
        log.debug("云端归档页预热失败: %s", e)


# pm-006：冷态首请求里自己发车的后台任务（逐目录核验、拉后端原始记录、爬 OpenList
# 树）会与首请求抢同一个事件循环 —— 实测把 handler 内部耗时从 ~200ms 顶到 400ms+。
# 统一延后这么久再开跑：首屏先干净渲染，预热随后补上（2s 后的预热任务会命中同一份
# single-flight，不会重复抓）。
_COLD_SPAWN_DELAY = 0.8


def _cloud_verify_spawn(d: str, delay: float = 0.0) -> None:
    """后台刷新一个目录的快照；同目录同时只跑一个（单飞）。"""
    task = _CLOUD_VERIFY_INFLIGHT.get(d)
    if task is not None and not task.done():
        return
    # 交给统一的任务登记表：single-flight + 异常内部消化 + 取消静默。
    # 旧实现自己 create_task 再挂 _swallow 吞异常，是因为裸任务的 CancelledError
    # 是 BaseException，except Exception 拦不住，asyncio 会打一整段 traceback。
    from core.task_registry import registry

    async def _factory():
        if delay and delay > 0:
            await asyncio.sleep(delay)
        return await _cloud_verify_remote_dir(d)

    handle = registry.spawn("cloud-verify:" + str(d), _factory,
                            label="云端目录快照")
    if handle is not None:
        _CLOUD_VERIFY_INFLIGHT[d] = handle.task


# ---- 后端原始文件记录快照（缩略图联查用）----
# 第二处阻塞点：/api/files 冷调用实测 1.2s，后端不可达时 httpx 重试可到 6s。
# 这份数据只用来给卡片补缩略图/消息定位，缺了就是「无图占位」，不该堵住整页。
_RAW_FILES_TTL = 30.0
_RAW_FILES_CACHE: Dict[str, Dict[str, Any]] = {}
_RAW_FILES_TS = 0.0
_RAW_FILES_INFLIGHT: Any = None


async def _raw_files_refresh() -> None:
    global _RAW_FILES_TS, _RAW_FILES_INFLIGHT
    try:
        _r = await BACKEND.list_all_files_page_info(force=False)
        rows = list(BACKEND.unwrap_files(_r) or [])
        fresh: Dict[str, Dict[str, Any]] = {}
        for f in rows:
            u = str(f.get("uniqueId") or "")
            if u:
                fresh[u] = f
        _RAW_FILES_CACHE.clear()
        _RAW_FILES_CACHE.update(fresh)
        _RAW_FILES_TS = time.monotonic()
    except Exception as e:  # noqa: BLE001
        log.debug("云端卡片联查后端原始记录失败（任务列表兜底）: %s", e)
    finally:
        _RAW_FILES_INFLIGHT = None


def _raw_files_spawn(delay: float = 0.0) -> None:
    global _RAW_FILES_INFLIGHT
    task = _RAW_FILES_INFLIGHT
    if task is not None and not task.done():
        return
    from core.task_registry import registry

    async def _factory():
        if delay and delay > 0:
            await asyncio.sleep(delay)
        return await _raw_files_refresh()

    handle = registry.spawn("raw-files:refresh", _factory,
                            label="后端原始记录快照")
    if handle is not None:
        _RAW_FILES_INFLIGHT = handle.task


async def _raw_files_map(sync: bool = False) -> Dict[str, Dict[str, Any]]:
    """返回 uid -> 后端原始记录。

    · sync=True：阻塞拉新（清理失效 / 改名自愈这类要真相的调用）；
    · 否则：有快照直接用（哪怕过期），后台刷新；快照为空时给 50ms 极短窗口，
      拿不到就转后台 —— 云端页不为一张缩略图等后端。
    """
    fresh = bool(_RAW_FILES_TS) and (time.monotonic() - _RAW_FILES_TS) < _RAW_FILES_TTL
    if sync:
        if not fresh:
            await _raw_files_refresh()
    elif not fresh:
        # 永远不等待：快照为空也给「先渲染、后台单飞补」。旧实现在空缓存时
        # wait_for(_raw_files_refresh(), 0.05) —— 可一旦事件循环被同步调用占住
        # （实测 Kurigram 首次 start() 里 import pyrogram 会阻塞 3~5s），这个
        # 50ms 超时根本不会触发，整个 /library/cloud 被一起拖慢两秒。
        _raw_files_spawn(delay=_COLD_SPAWN_DELAY)
    return dict(_RAW_FILES_CACHE)


def _cloud_drive_of(remote_path: str) -> str:
    """归档文件属于哪个网盘（路径第一段）。路径被重定位后要跟着重算。"""
    rp = str(remote_path or "").strip()
    if not rp:
        return "默认网盘"
    body = rp.strip("/")
    return body.split("/")[0] if "/" in body else "默认网盘"


def _apply_cloud_relocation(row: Dict[str, Any], new_path: str) -> None:
    """把重定位结果写进行与归档记录（内存），按钮 URL / 状态一并刷新。"""
    new_path = str(new_path or "")
    if not new_path:
        return
    name = posixpath.basename(new_path)
    new_dir = posixpath.dirname(new_path)
    job = _ARCHIVE_JOBS.get(str(row.get("id") or ""))
    if job is not None:
        job["remote_path"] = new_path
        job["remote_dir"] = new_dir
        job["filename"] = name
    url = _openlist_direct_url(new_path)
    row.update({
        "filename": name,
        "remote_dir": new_dir,
        "remoteDir": new_dir,
        "remote_path": new_path,
        "remotePath": new_path,
        "cloud_path": new_path,
        "cloudPath": new_path,
        "drive": _cloud_drive_of(new_path),
        "status": "archived",
        "exists": True,
        "verifyPending": False,
        "openlist_url": url,
        "directUrl": url,
        "openlistUrl": url,
    })


async def _heal_cloud_rows(missing_rows: List[Dict[str, Any]],
                          remote_files_by_dir: Dict[str, List[Dict[str, Any]]],
                          sync_mode: bool = False) -> None:
    """把「被改名 / 被整理进子文件夹」的归档记录重新定位并回写。

    两步由近及远：
      ① 同目录按「相同大小唯一」匹配 —— 只改名没挪窝，用已有快照，零额外请求；
      ② 递归索引按「子树内名字唯一 / 同大小唯一」匹配 —— 被整理进任意层子目录。
    只有**唯一命中**才回写；多匹配、无匹配一律保持原状。
    收尾：整棵子树都爬完（complete）才允许维持「真缺失」，否则改成「核验中」——
    云端归档页宁可晚一轮给结论，也不能把 500 张好卡刷成红色「云端失效」。
    """
    if not missing_rows:
        return
    pending: List[Dict[str, Any]] = []
    healed = False

    # ---- ① 同目录（只改名）----
    for row in missing_rows:
        r_dir = str(row.get("remote_dir") or "")
        r_size = int(row.get("sizeBytes") or 0)
        new_path = None
        if r_size > 0 and r_dir in remote_files_by_dir:
            old_name = posixpath.basename(str(row.get("remote_path") or ""))
            cands = [str(c.get("name") or "") for c in remote_files_by_dir[r_dir]
                     if int(c.get("size") or 0) == r_size
                     and str(c.get("name") or "") != old_name]
            if len(cands) == 1:
                new_path = posixpath.join(r_dir, cands[0])
        if new_path:
            _apply_cloud_relocation(row, new_path)
            healed = True
        else:
            pending.append(row)
    if not pending:
        if healed:
            _archive_save_quiet()
        return

    # ---- ② 递归索引（被整理进子文件夹）----
    roots: List[str] = []
    try:
        default_dir = str(_archive_norm_dir(str(_ARCHIVE_CONFIG.get("defaultDir") or "")) or "")
    except Exception:  # noqa: BLE001
        default_dir = ""
    for cand in [default_dir] + [str(r.get("remote_dir") or "") for r in pending]:
        cand = str(cand or "").strip()
        if cand and cand not in roots:
            roots.append(cand)
    roots = roots[:4]
    wanted = {str(r.get("filename") or "") for r in pending if r.get("filename")}
    idx_map: Dict[str, Any] = {}
    for root in roots:
        try:
            idx_map[root] = await _openlist_tree_index(
                root, wanted, block=bool(sync_mode),
                # 阻塞通道（清理失效这类不可逆操作）也只等这么久：真等不到
                # 就退化为「核验中」，绝不把超时当成「文件不存在」。
                timeout=(20.0 if sync_mode else None))
        except Exception as e:  # noqa: BLE001
            log.debug("云端重定位：递归索引不可用(%s): %s", root, e)
            idx_map[root] = None

    unresolved: List[Dict[str, Any]] = []
    for row in pending:
        r_size = int(row.get("sizeBytes") or 0)
        name = str(row.get("filename") or "")
        hit = None
        for root in roots:
            hit = _openlist_tree_locate(idx_map.get(root), name, r_size)
            if hit:
                break
        if hit and hit != str(row.get("remote_path") or ""):
            _apply_cloud_relocation(row, hit)
            healed = True
        else:
            unresolved.append(row)

    # ---- ③ 没定位到的：整棵子树爬完才算真缺失 ----
    for row in unresolved:
        authoritative = False
        for root in roots:
            idx = idx_map.get(root)
            if idx and idx.get("ok") and idx.get("complete"):
                authoritative = True
                break
        if not authoritative:
            row["status"] = "archived"
            row["exists"] = True
            row["verifyPending"] = True

    if unresolved and wanted:
        # 这批名字还没全命中过：让后台再爬一轮（命中即收工，爬完就完整）
        for root in roots:
            idx = idx_map.get(root)
            if not (idx and idx.get("complete")):
                _openlist_tree_spawn(root, wanted)
    if healed:
        _archive_save_quiet()


def _archive_save_quiet() -> None:
    """落盘失败不能影响页面渲染（只影响下一次自愈的起点）。"""
    try:
        _archive_save()
    except Exception as e:  # noqa: BLE001
        log.debug("归档记录落盘失败: %s", e)



def _cloud_scan_roots(rows: List[Dict[str, Any]]) -> List[str]:
    """云端展示扫描根：归档默认目录 + 台账涉及的其他归档目录（不在默认目录下的）。"""
    roots: List[str] = []
    try:
        default_dir = str(_archive_norm_dir(str(_ARCHIVE_CONFIG.get("defaultDir") or "")) or "")
    except Exception:  # noqa: BLE001
        default_dir = ""
    if default_dir and default_dir != "/":
        roots.append(default_dir)
    for r in rows:
        rd = str(r.get("remote_dir") or "").strip()
        if not rd or rd == "/":
            continue
        if any(rd == root or rd.startswith(root.rstrip("/") + "/") for root in roots):
            continue
        if rd not in roots:
            roots.append(rd)
        if len(roots) >= 6:
            break
    return roots


def _parse_cloud_modified(raw: str) -> float:
    txt = str(raw or "").strip()
    if not txt:
        return 0.0
    try:
        return datetime.fromisoformat(txt.replace("Z", "+00:00")).timestamp()
    except Exception:  # noqa: BLE001
        return 0.0


async def _merge_openlist_only_rows(out: List[Dict[str, Any]],
                                    sync_mode: bool = False) -> List[Dict[str, Any]]:
    """把归档目录里台账外文件（用户从 OpenList 直接上传）合并展示。

    台账行优先、按 remote_path 去重；台账外文件只生成展示行，不写台账、
    不影响失效判定/清理。扫描走已有递归树索引（TTL 缓存+后台刷新）；
    无缓存时最多等 8 秒让首屏就能看到，超时先展示台账行、后台继续爬。
    """
    roots = _cloud_scan_roots(out)
    if not roots:
        return out
    known = {str(r.get("remote_path") or "").lower() for r in out
             if r.get("remote_path")}
    extra: List[Dict[str, Any]] = []
    for root in roots:
        try:
            idx = await _openlist_tree_index(root, None, block=sync_mode,
                                             timeout=20.0 if sync_mode else None)
            if idx is None:
                if not sync_mode:
                    # 冷态（刚重启，树索引还没有）：不阻塞请求 —— 发车后台单飞爬树，
                    # 本次先只渲染台账行，索引就绪后的下一次渲染自动带出台账外文件。
                    _openlist_tree_spawn(root, None, delay=_COLD_SPAWN_DELAY)
                    continue
                # 阻塞通道（清理失效这类要真相的调用方）才等这一轮爬完
                idx = await _openlist_tree_index(root, None, block=True, timeout=8.0)
        except Exception as e:  # noqa: BLE001
            log.debug("云端台账外文件扫描跳过(%s): %s", root, e)
            continue
        if not idx or not idx.get("ok"):
            continue
        meta_map = idx.get("files_meta") or {}
        for rp, size in (idx.get("files") or {}).items():
            if str(rp).lower() in known:
                continue
            known.add(str(rp).lower())
            meta = meta_map.get(rp) or {}
            fn = posixpath.basename(rp)
            rd = posixpath.dirname(rp)
            ts = _parse_cloud_modified(str(meta.get("modified") or ""))
            _url = _openlist_direct_url(rp)
            extra.append({
                "id": "cloud:" + hashlib.sha1(rp.encode("utf-8", "replace")).hexdigest()[:16],
                "unique_id": "", "uniqueId": "",
                "filename": fn, "raw_filename": fn, "rawFilename": fn,
                "size": _fmt_size(size), "size_bytes": int(size or 0),
                "sizeBytes": int(size or 0),
                "remote_dir": rd, "remoteDir": rd,
                "remote_path": rp, "remotePath": rp,
                "cloud_path": rp, "cloudPath": rp,
                "cloud_dir": rd or "/",
                "drive": _cloud_drive_of(rp),
                "status": "archived",
                "archived_time": _fmt_time(ts) if ts else "OpenList 上传",
                "archivedAt": _fmt_time(ts) if ts else "",
                "archivedTimestamp": ts,
                "openlist_url": _url, "directUrl": _url, "openlistUrl": _url,
                "exists": True, "verifyPending": False,
                "deleteLocal": False, "localDeleted": False, "localPath": "",
                "ol_thumb": _normalize_thumb_url(str(meta.get("thumb") or "")),
                "thumb": "", "thumb_uid": "", "thumb_heal": False,
                "telegramId": "", "chatId": "", "messageId": "",
                "source": "openlist", "in_ledger": False,
            })
    if extra:
        for r in out:
            r.setdefault("source", "ledger")
            r.setdefault("in_ledger", True)
        out = out + extra
        out.sort(key=lambda r: float(r.get("archivedTimestamp") or 0.0), reverse=True)
    return out


async def _cloud_archive_rows(check_remote: Any = True) -> List[Dict[str, Any]]:
    """云端归档行。

    check_remote:
      · True（默认）：**不阻塞**。用手里最新快照判存在性；过期就后台刷新。
      · "sync"：阻塞模式，先等这一轮 OpenList 目录列表返回再判（清理失效记录、
        改名自愈这类「要真相」的调用方用）。
      · False：完全不碰网络（聚合搜索等）。
    """
    done = [j for j in _ARCHIVE_JOBS.values() if j.get("state") == "done"]
    done.sort(key=lambda j: j.get("archived_at") or j.get("created_at") or 0.0, reverse=True)
    latest: Dict[str, Dict[str, Any]] = {}
    for j in done:
        key = str(j.get("remote_path") or "").lower()
        if key and key not in latest:
            latest[key] = j
    rows = list(latest.values())
    if not rows and not check_remote:
        return []

    remote_names: Dict[str, set] = {}
    remote_files_by_dir: Dict[str, List[Dict[str, Any]]] = {}
    pending_dirs: set = set()
    sync_mode = bool(check_remote) and str(check_remote).lower() == "sync"
    if check_remote:
        dirs = sorted({str(j.get("remote_dir") or "") for j in rows if j.get("remote_dir")})
        now_m = time.monotonic()
        spawned = 0
        for d in dirs:
            snap = _CLOUD_VERIFY_CACHE.get(d)
            fresh = bool(snap) and (now_m - float(snap.get("ts") or 0.0)) < _CLOUD_VERIFY_TTL
            if not fresh:
                if sync_mode:
                    await _cloud_verify_remote_dir(d)
                    snap = _CLOUD_VERIFY_CACHE.get(d)
                elif spawned < _CLOUD_VERIFY_SPAWN_CAP:
                    # 常态：立刻用旧快照渲染，刷新丢到后台（下一次访问就是新结果）。
                    # 目录可能被整理成几十个子目录（每个都要单独列一次），这里按
                    # 单次请求上限发车，剩下的下一轮继续 —— 不给 OpenList 一次几十
                    # 个并发请求，也不让页面为了凑齐快照干等。
                    _cloud_verify_spawn(d, delay=_COLD_SPAWN_DELAY)
                    spawned += 1
            if snap:
                remote_names[d] = snap["names"]
                remote_files_by_dir[d] = snap["files"]
            else:
                # 一次快照都没有（刚部署/刚重启）：行按归档日志如实展示，
                # 但不能判成 missing —— 那会把整页刷成红色「云端失效」。
                pending_dirs.add(d)

    # ---- 网盘原生缩略图索引 ----
    # 云端归档的文件**已经在网盘里了**，缩略图就该问网盘要。走 TG 的 /preview
    # 要同时满足三个条件：TDLib 本地有该文件的缓存、bridge 会话绑了 telegram、
    # 当天缩略图配额还没用完。任一不满足就 404 空白，而这三个条件都在服务端，
    # 用户只能看到「缩略图坏了」。
    # OpenList 的目录列表本来就带 thumb（OneDrive/SharePoint 给的是公开的
    # transform/thumbnail 链接），这份数据在 _cloud_verify_remote_dir 里已经
    # 拉回来了，此前只用来判「文件还在不在」，thumb 被白丢掉。
    # 先按目录+文件名建索引，循环内 O(1) 取。
    _ol_thumb_index: Dict[str, Dict[str, str]] = {}
    for _d, _fl in remote_files_by_dir.items():
        _m: Dict[str, str] = {}
        for _f in _fl or []:
            _n = str(_f.get("name") or "")
            _t = str(_f.get("thumb") or "")
            if _n and _t:
                _m[_n] = _normalize_thumb_url(_t)
        _ol_thumb_index[_d] = _m

    out = []
    for _ri, j in enumerate(rows):
        # pm-006：每 64 行让出一次事件循环 —— 后台预热与首个请求撞上时，
        # 不能把这 713 行的同步聚合连续占住循环，把响应首字节拖后 200~300ms。
        if (_ri & 63) == 63:
            await asyncio.sleep(0)
        rp = str(j.get("remote_path") or "")
        rd = str(j.get("remote_dir") or "")
        fn = str(j.get("filename") or "")
        exists = True
        if check_remote and rd in remote_names:
            exists = fn in remote_names[rd]
        drive = _cloud_drive_of(rp)
        status = "archived"
        if d_name := str(j.get("remote_dir") or ""):
            if d_name in remote_names and fn not in remote_names[d_name]:
                # 快照里没有：刚归档完的给一段宽限期（快照本身有 90s TTL），
                # 别让「刚传完」显示成「云端失效」。
                _stamp = float(j.get("archived_at") or j.get("created_at") or 0.0)
                if _stamp and (time.time() - _stamp) < _CLOUD_FRESH_GRACE:
                    pending_dirs.add(d_name)
                    exists = True
                else:
                    status = "missing"
        # 同一行内 _fmt_time / _openlist_direct_url 各被调用 2~3 次填同值别名键
        # （archived_time/archivedAt、openlist_url/directUrl/openlistUrl）。
        # 实测 50 行归档 → _openlist_direct_url 被调用 150 次（应为 50）。
        # _openlist_direct_url 内部有 rstrip + normpath + quote，循环里是纯浪费。
        _t = _fmt_time(j.get("archived_at") or j.get("created_at"))
        _url = _openlist_direct_url(rp)
        out.append({
            "id": j.get("id"),
            "unique_id": j.get("unique_id"),
            "uniqueId": j.get("unique_id"),
            "filename": fn,
            "raw_filename": j.get("raw_filename") or fn,
            "rawFilename": j.get("raw_filename") or fn,
            "size": _fmt_size(j.get("size_bytes")),
            "size_bytes": j.get("size_bytes") or 0,
            "sizeBytes": j.get("size_bytes") or 0,
            "remote_dir": rd,
            "remoteDir": rd,
            "remote_path": rp,
            "remotePath": rp,
            "cloud_path": rp,
            "cloudPath": rp,
            "cloud_dir": posixpath.dirname(rp) or rd or "/",
            "drive": drive,
            "status": status,
            "archived_time": _t,
            "archivedAt": _t,
            "archivedTimestamp": j.get("archived_at") or j.get("created_at") or 0.0,
            "openlist_url": _url,
            "directUrl": _url,
            "openlistUrl": _url,
            "exists": exists,
            # 该目录还没有任何快照（后台正在拉）：模板可据此显示「核验中」而不是误判
            "verifyPending": rd in pending_dirs,
            "deleteLocal": bool(j.get("delete_local")),
            "localDeleted": bool(j.get("local_deleted")),
            "localPath": j.get("local_path") or "",
            # 网盘原生缩略图（首选）。取不到（文件被改名/移入子目录/网盘不给
            # thumb）就留空，模板再退回 TG 的 /preview，最后落无图占位。
            # 先按稳定 ID 查（改名/移入子目录都不影响），再退到「本目录快照按
            # 文件名」。旧实现只有后半句：文件一旦被整理进子目录（线上真实发生：
            # yello/悠悠/、yello/＞100/），父目录列表里根本没有它，卡片就整片空白。
            "ol_thumb": ((_ol_thumb_index.get(rd) or {}).get(fn, "")
                         or _ol_thumb_of_uid(str(j.get("unique_id") or ""))),
        })

    # ---------------- 云端重定位自愈（改名 / 被整理进子目录） ----------------
    # 两种历史演变都会让归档记录里的 remote_path 失效：
    #   ① 用户在 OpenList 里改了文件名 —— 同目录还在，名字变了；
    #   ② 用户把归档目录整理成多层子文件夹 —— 名字多半没变，目录变了
    #      （线上真实发生：yello 下 500+ 个视频被整理成 yello/悠悠/悠悠.mp4、
    #        yello/>100/xxx.mp4，云端归档页却只列父目录一层，501 张卡片全部
    #        被判成「云端失效」）。
    # 由近及远两步定位：同目录按「相同大小唯一」→ 递归索引按「子树内唯一」。
    # 只有唯一命中才回写记录；多匹配/无匹配保持原状 —— 宁可如实失败也不静默
    # 指错文件。
    if status_missing := [r for r in out if r.get("status") == "missing" and r.get("remote_path")]:
        try:
            await _heal_cloud_rows(status_missing, remote_files_by_dir, sync_mode)
        except Exception as e:  # noqa: BLE001
            log.debug("云端重定位批处理跳过: %s", e)

    # 卡片化联查（历史缺陷：云端页旧表格只有文件维度字段，缩略图/消息定位
    # 存放在 TG 任务记录里，模板拿不到，卡片化后无图可显）。
    # 联查数据源一：bridge 任务列表（与旧版一致，含速率/状态富化）
    # 历史缺陷：已归档并删除本地文件的记录会被 Java 后端把 downloadStatus
    # 重置为 'idle'，而 tasks_all 只接受 downloading/paused/completed/error，
    # 整条被过滤 → VPS 实测 tasks_all 返回 0 条、56 张卡片联查全失败、
    # 全部落「无图占位」。缩略图字段（thumbnailUniqueId/thumbnail/telegramId/
    # chatId/messageId）与下载状态无关，因此联查数据源二：直接回源后端
    # 原始 /api/files 记录，任务列表命中优先、原始记录兜底。
    # 联查数据源二：Java 后端原始 /api/files 记录（不经 downloadStatus 过滤）。
    # 走快照：常态不等待后端，缺数据时先无图占位、后台补齐（见 _raw_files_map）。
    try:
        raw_map = await _raw_files_map(sync=sync_mode)
    except Exception as e:  # noqa: BLE001
        log.debug("云端卡片联查后端原始记录失败（任务列表兜底）: %s", e)
        raw_map = {}
    uid_map: Dict[str, Dict[str, Any]] = {}
    if any(r.get("uniqueId") for r in out):
        try:
            # 缩略图联查的「数据源一」= 任务列表缓存快照：**只读，不等待回源**。
            # 冷启动（进程刚起来、缓存空）时先让卡片落无图占位，同时后台热一次，
            # 下一次访问就有图了 —— 绝不能让云端页为一张缩略图等 1s+。
            _tlist = list(_TASKS_CACHE.get("value") or [])
            if not _tlist:
                # pm-006：缓存空（进程刚起来）时不再等 50ms —— ctx 那边同一时刻已经在
                # 回源任务列表（single-flight），这里等也是白等；直接后台发车，页面先用
                # 无图占位渲染，下一轮刷新自然补上。
                from services.task_service import tasks_all as _tasks_all
                try:
                    asyncio.get_running_loop().create_task(_tasks_all())
                except Exception:  # noqa: BLE001
                    pass
            for t in _tlist:
                tu = str(t.get("_unique_id") or "")
                if tu:
                    uid_map[tu] = t
        except Exception as e:  # noqa: BLE001
            log.warning("云端卡片联查缩略图失败（按无图占位渲染）: %s", e)
    for r in out:
        t = uid_map.get(str(r.get("uniqueId") or ""))
        raw = raw_map.get(str(r.get("uniqueId") or ""))
        if t is None and raw is not None:
            # 任务列表无此 uid（downloadStatus=idle 被过滤），用后端原始记录兜底。
            # 缩略图与消息定位字段两条链路同构，直接映射即可。
            t = {
                "_thumb_uid": str(raw.get("thumbnailUniqueId") or ""),
                "_thumb": str(raw.get("thumbnail") or ""),
                "_telegram_id": raw.get("telegramId"),
                "_chat_id": raw.get("chatId"),
                "msg_id": raw.get("messageId"),
            }
        if t:
            thumb_uid = str(t.get("_thumb_uid") or "")
            # 历史缺陷：早期归档任务只存了主文件 uniqueId，没有 thumbnailUniqueId，
            # 联查后 thumb_uid 为空 → 卡片只能落 minithumbnail/占位图。
            # 与本地在存页同款兜底：退回主文件 uid 并标记 heal=1，
            # 由 /preview 经 GetMessage 定位补下载真正的全尺寸缩略图。
            thumb_heal = False
            if not thumb_uid:
                main_uid = str(r.get("uniqueId") or (t.get("_unique_id") or ""))
                if main_uid:
                    thumb_uid = main_uid
                    thumb_heal = True
            r.update({
                "thumb": str(t.get("_thumb") or ""),
                "thumb_uid": thumb_uid,
                "thumb_heal": thumb_heal,
                "telegramId": t.get("_telegram_id"),
                "chatId": t.get("_chat_id"),
                "messageId": t.get("msg_id"),
            })
        else:
            # 无匹配任务（历史残留记录/预览件）：显式落空值，模板按占位图渲染
            r.setdefault("thumb", "")
            r.setdefault("thumb_uid", "")
            r.setdefault("thumb_heal", False)
            r.setdefault("telegramId", "")
            r.setdefault("chatId", "")
            r.setdefault("messageId", "")
    if check_remote:
        try:
            out = await _merge_openlist_only_rows(out, sync_mode=sync_mode)
        except Exception as e:  # noqa: BLE001
            log.debug("云端台账外文件合并跳过: %s", e)
    return out


def _classify_archive_error(raw_err: str) -> Tuple[str, str, str]:
    """把归档失败原因归类，用于前端分诊与「能否重试」判定。

    注意：分类顺序即优先级，必须把**永久性错误**放在前面判断，
    否则「本地文件已丢失」会被后面的宽泛规则（如 exist/连接）误判成可重试。

    返回值 (code, label, 建议动作)。
    """
    err = str(raw_err or "").strip()
    # 0) 新增：这两类此前全部落进 unknown，前端只显示「❓ 未知异常」，
    #    用户完全看不到发生了什么（线上 53 条告警全是这两种文案）。
    #    它们都是**可重试的临时状态**，必须单独成类并给出可执行建议。
    if re.search(r"上传被中断|bridge 重启导致上传中断|重启导致上传中断", err, re.I):
        return "interrupted", "⏸️ 上传被中断", "服务重启打断了归档，点击重试即可从断点重新入队"
    if re.search(r"核验失败|云端大小.{0,6}无法确认|状态未能确认|存在性核验", err, re.I):
        return "verify_pending", "🔎 云端核验未完成", "文件已上传但云端大小暂时查不到（OpenList 探测超时），稍后重试或等待自动复查"
    # 1) 永久性：本地源文件不存在，重试一万次也不会变好。
    #    历史缺陷：这类错误落到 unknown 且被前端当作可重试，用户每点一次
    #    「重试」就再跑一遍注定失败的归档（文件已删/已移动，重试无意义）。
    if re.search(r"本地文件不存在|本地文件为空|未在磁盘找到|本地已清理|本地文件已被移动", err, re.I):
        return "source_missing", "🗑️ 本地文件已丢失", "本地原文件已不存在，无法归档；请重新下载后再归档"
    # 2) 永久性：云端对象在会话期间被改动（eTag 失配），重试同样无用，
    #    必须重新走一次「上传」而不是重放旧的会话。
    if re.search(r"resourceModified|resource has changed|etag mismatch|eTag", err, re.I):
        return "remote_changed", "🔄 云端文件已变动", "云端同名文件已被其他操作改动，请重新下载后再归档"
    if re.search(r"itemNotFound|resource could not be found", err, re.I):
        return "remote_missing", "🔍 云端对象不存在", "云端目标已不存在，请确认网盘挂载与目标目录后重试"
    # 3) 临时性：鉴权、容量、冲突、网络抖动，重试有意义。
    if re.search(r"401|403|token|unauthorized|OpenListAuthErr|认证|登录失效|凭证", err, re.I):
        return "token_expired", "🔑 鉴权过期", "重新登录刷新 OpenList 令牌后重试"
    if re.search(r"507|quota|full|space|容量|空间|超限|insufficient", err, re.I):
        return "storage_full", "💾 容量超限", "清理网盘空间或更换归档目录"
    if re.search(r"409|already exists|conflict|同名|冲突|重名", err, re.I):
        return "conflict", "⚠️ 文件冲突", "启用覆盖策略后重试"
    if re.search(r"502|504|timeout|timed out|refused|connect|readtimeout|reset by peer|超时|断网|连接", err, re.I):
        return "timeout", "🌐 网络超时", "网络抖动，建议一键重新入队"
    return "unknown", "❓ 未知异常", "建议查看日志详情分析堆栈"


# 永久性失败分类：重试不会改变结果，必须禁止无限重试（否则形成死循环）。
_PERMANENT_ARCHIVE_ERRORS = frozenset({"source_missing", "remote_changed", "remote_missing"})


# 自动重试退避档位（秒）：第 1/2/3 次失败后分别等待这么久再自动重试。
# 旧的 sweep 没有任何退避，失败任务在下一轮（30s 后）就被立刻重新入队，
# _AUTO_ARCHIVE_MAX_ATTEMPTS=3 的额度在一两分钟内烧光，之后只能手动点重试。
_AUTO_RETRY_BACKOFF = (30.0, 120.0, 480.0)


def _archive_sweep_batch_limit() -> int:
    """单轮自动归档最多入队多少个（可配 BRIDGE_ARCHIVE_SWEEP_BATCH）。

    默认取「并发额度 × 4」：留出足够的排队深度让上传协程永远不空转，
    又不至于把几百个任务堆在队列里。实测线上单轮峰值入队 35 个，
    排队深度远超并发额度，用户看到的就是「一堆归档中、进度不动」。
    """
    default = max(4, _ARCHIVE_CONCURRENCY * 4)
    try:
        return max(1, int(os.environ.get("BRIDGE_ARCHIVE_SWEEP_BATCH", str(default))))
    except (TypeError, ValueError):
        return default


def _archive_retry_due(job: Dict[str, Any], attempts: int) -> bool:
    """该失败任务现在是否已过退避窗口、可以自动重试。

    attempts 是已经失败的次数。第 1 次失败等 30s，第 2 次等 2min，第 3 次等 8min。
    没有 updated_at 的历史记录直接放行（不让老数据永远卡住）。
    """
    try:
        last = float(job.get("updated_at") or job.get("created_at") or 0.0)
    except (TypeError, ValueError):
        return True
    if last <= 0:
        return True
    idx = max(0, min(int(attempts or 1) - 1, len(_AUTO_RETRY_BACKOFF) - 1))
    delay = _AUTO_RETRY_BACKOFF[idx]
    return (time.time() - last) >= delay


def _is_retryable_archive_error(raw_err: str) -> bool:
    """该失败是否值得重试。永久性错误（源文件丢失等）返回 False。"""
    code, _, _ = _classify_archive_error(raw_err)
    return code not in _PERMANENT_ARCHIVE_ERRORS


def _dedup_allows_custom_name(d_res: Dict[str, Any], wanted_name: str) -> bool:
    """查重命中，但用户给这条链接起了新名字 → 允许按新名字再存一份。

    用户 m02318：收藏里写「https://t.me/... 恋痛猫-西施」，那「恋痛猫-西施」
    就是他要的文件名；云端即使用原始名（如 Cos西施原皮.mp4）归档过同一指纹，
    也不该拿「云端已归档」把他拦下 —— 那是改名重存，不是重复下载。

    - 队列里（duplicateType=='task'）不��行：同一文件重复入队只会双份流量；
    - 没有目标名 / 目标名与已存名相同：不放行（真重复，仍走拦截提示）。
    """
    if not isinstance(d_res, dict) or not d_res.get("duplicate"):
        return True
    if str(d_res.get("duplicateType") or "") == "task":
        return False
    wanted = str(wanted_name or "").strip().lower()
    if not wanted:
        return False
    asset = d_res.get("asset") if isinstance(d_res.get("asset"), dict) else {}
    existing = str(asset.get("filename") or "").strip().lower()
    if not existing:
        return True
    if existing == wanted:
        return False
    if posixpath.splitext(existing)[0] == posixpath.splitext(wanted)[0]:
        return False
    return True


async def _check_file_dedup(unique_id: str = "", filename: str = "", size_bytes: Any = None, tasks_list: Optional[List[Dict[str, Any]]] = None, sha256: str = "") -> Dict[str, Any]:
    """统一多维文件指纹检查函数：
    1. 优先查云端网盘已归档 (_ARCHIVE_JOBS, state=='done')
    2. 其次查本地中转区在存资产 (tasks_all, downloadStatus=='completed', 且磁盘文件存在且未标记删除)
    3. 再次查正在进行/排队的下载任务 (tasks_all, downloadStatus in ('downloading', 'queued', 'pending', 'waiting_disk'))
    """
    uid = str(unique_id or "").strip()
    norm_fn = str(filename or "").strip().lower()
    sz = None
    if isinstance(size_bytes, (int, float)) and size_bytes > 0:
        sz = int(size_bytes)

    # 1. 检查云端网盘已归档资产
    arch_job = _archive_registry_lookup(uid, norm_fn, sz)
    if arch_job and (arch_job.get("state") == "done" or arch_job.get("remote_path")):
        rp = str(arch_job.get("remote_path") or "")
        drive = (rp.strip("/").split("/")[0] if "/" in rp.strip("/") else "默认网盘") if rp else "默认网盘"
        arch_ts = arch_job.get("archived_at") or arch_job.get("created_at") or 0.0
        arch_date = _fmt_time(arch_ts) if arch_ts else "近期"
        openlist_url = _openlist_direct_url(rp) if rp else ""
        matched_by = "unique_id" if (uid and str(arch_job.get("unique_id") or "").strip() == uid) else "name_size"
        fn_display = str(arch_job.get("filename") or filename or "未知文件")
        size_display = arch_job.get("size_bytes") or sz

        return {
            "duplicate": True,
            "duplicateType": "cloud",
            "matchedBy": matched_by,
            "prompt": f"云端已于 {arch_date} 归档至 {drive}：{rp}",
            "message": f"云端已于 {arch_date} 归档至 {drive} 路径：{rp}",
            "asset": {
                "status": "archived",
                "uniqueId": str(arch_job.get("unique_id") or uid),
                "filename": fn_display,
                "size": size_display,
                "sizeHuman": _fmt_size(size_display) if size_display else "—",
                "cloudPath": rp,
                "drive": drive,
                "openlistUrl": openlist_url,
                "archivedAt": arch_ts,
                "archivedDate": arch_date,
                "localPath": None,
                "localExists": False,
                "taskId": None,
                "progress": None,
            },
            "actions": [
                {"type": "open_cloud", "label": "直达网盘查看", "url": openlist_url},
                {"type": "retrieve_cloud", "label": "直接取回至本地", "action": "retrieve", "path": rp},
                {"type": "force_download", "label": "强制重新下载", "action": "force"},
            ]
        }

    # 1.5 已下载台账：归档删本地后后端会把记录重置成 idle + local_path=null，
    # _ARCHIVE_JOBS 又只保留最近 5000 条 —— 两边都查不到时同一条链接能被无限
    # 重复下载、白烧流量（用户 m02614）。台账是唯一持久的「这个指纹下过」记录。
    if uid and uid not in _DELETED_LOCAL_UIDS:
        hist = _downloaded_registry_get(uid)
        if isinstance(hist, dict):
            h_fn = str(hist.get("filename") or filename or "未知文件")
            h_sz = hist.get("size") or sz
            h_ts = hist.get("ts") or 0.0
            h_date = _fmt_time(h_ts) if h_ts else "近期"
            h_local = str(hist.get("local_path") or "")
            h_local = _resolve_host_local_path(h_local) if h_local else ""
            h_cloud = str(hist.get("cloud_path") or "")
            h_acts = [{"type": "open_local", "label": "查看本地在存", "url": "/library/local"}]
            if h_cloud:
                h_acts.insert(0, {"type": "open_cloud", "label": "直达网盘查看",
                                  "url": _openlist_direct_url(h_cloud)})
            h_acts.append({"type": "force_download", "label": "强制重新下载", "action": "force"})
            return {
                "duplicate": True,
                "duplicateType": "history",
                "matchedBy": "unique_id",
                "prompt": f"已于 {h_date} 下载过：{h_fn}",
                "message": f"已下载过（{h_date} · {h_fn}）：无需重复下载；确需重下请点「强制重新下载」",
                "asset": {
                    "status": "downloaded",
                    "uniqueId": uid,
                    "filename": h_fn,
                    "size": h_sz,
                    "sizeHuman": _fmt_size(h_sz) if h_sz else "—",
                    "cloudPath": h_cloud or None,
                    "drive": (h_cloud.strip("/").split("/")[0] if h_cloud.strip("/") else None),
                    "openlistUrl": _openlist_direct_url(h_cloud) if h_cloud else None,
                    "archivedAt": h_ts or None,
                    "archivedDate": h_date,
                    "localPath": h_local or None,
                    "localExists": bool(h_local and os.path.exists(h_local)),
                    "taskId": None,
                    "progress": 100,
                },
                "actions": h_acts,
            }

    # 获取任务列表以比对本地在存与排队中任务
    if tasks_list is None:
        try:
            from services.task_service import tasks_all
            tasks_list = await tasks_all()
        except Exception:
            tasks_list = []

    # 2. 检查本地在存资产与下载任务
    for t in tasks_list:
        t_uid = str(t.get("_unique_id") or t.get("uniqueId") or "").strip()
        t_fn = str(t.get("filename") or t.get("name") or "").strip().lower()
        t_sz = t.get("_size_bytes")
        if not t_sz and isinstance(t.get("size"), (int, float)):
            t_sz = int(t.get("size"))

        match_uid = bool(uid and t_uid and uid == t_uid)
        match_ns = bool(norm_fn and t_fn and _same_file_name(norm_fn, t_fn) and (sz is None or t_sz == sz))
        # 内容哈希层：补「换频道重传、unique_id 与文件名都变」的漏检；
        # 候选哈希已知且与已有不同，则文件名+大小命中是误杀，放行。
        t_sha = str(t.get("_sha256") or t.get("sha256") or "").strip().lower()
        cand_sha = str(sha256 or "").strip().lower()
        match_sha = bool(cand_sha and t_sha and cand_sha == t_sha)
        if cand_sha and t_sha and cand_sha != t_sha and not match_uid:
            continue

        if match_uid or match_ns or match_sha:
            st = str(t.get("_download_status") or t.get("status") or "").lower()
            lp_raw = str(t.get("local_path") or t.get("localPath") or "")
            lp = _resolve_host_local_path(lp_raw) if (lp_raw and lp_raw != "—") else ""
            uid_cand = t_uid or uid

            # 2.1 本地已下载完成且磁盘上真实在存
            if st == "completed" and lp and os.path.exists(lp) and uid_cand not in _DELETED_LOCAL_UIDS:
                matched_by = ("unique_id" if match_uid else
                              "sha256" if match_sha else "name_size")
                fn_display = str(t.get("filename") or filename or "未知文件")
                size_display = t_sz or sz
                return {
                    "duplicate": True,
                    "duplicateType": "local",
                    "matchedBy": matched_by,
                    "prompt": f"本地在存（路径：{lp}），无需重复下载",
                    "message": "本地在存：该文件已在本地中转区存在，支持直接查看或立即归档",
                    "asset": {
                        "status": "downloaded",
                        "uniqueId": uid_cand,
                        "filename": fn_display,
                        "size": size_display,
                        "sizeHuman": _fmt_size(size_display) if size_display else "—",
                        "cloudPath": None,
                        "drive": None,
                        "openlistUrl": None,
                        "archivedAt": None,
                        "archivedDate": None,
                        "localPath": lp,
                        "localExists": True,
                        "taskId": t.get("id"),
                        "progress": 100,
                    },
                    "actions": [
                        {"type": "open_local", "label": "查看本地在存", "url": "/library/local"},
                        {"type": "archive_now", "label": "立即归档", "action": "archive", "uniqueId": uid_cand},
                        {"type": "force_download", "label": "强制重新下载", "action": "force"},
                    ]
                }

            # 2.2 正在下载或排队中
            if st in ("downloading", "queued", "pending", "waiting_disk"):
                matched_by = "unique_id" if match_uid else "name_size"
                fn_display = str(t.get("filename") or filename or "未知文件")
                size_display = t_sz or sz
                prog = t.get("progress") or 0
                return {
                    "duplicate": True,
                    "duplicateType": "task",
                    "matchedBy": matched_by,
                    "prompt": f"该文件已在下载队列中（状态: {t.get('status')}，进度: {prog}%）",
                    "message": f"该文件已在下载队列中（状态: {t.get('status')}，进度: {prog}%），无需重复提交",
                    "asset": {
                        "status": t.get("status") or st,
                        "uniqueId": uid_cand,
                        "filename": fn_display,
                        "size": size_display,
                        "sizeHuman": _fmt_size(size_display) if size_display else "—",
                        "cloudPath": None,
                        "drive": None,
                        "openlistUrl": None,
                        "archivedAt": None,
                        "archivedDate": None,
                        "localPath": lp or None,
                        "localExists": False,
                        "taskId": t.get("id"),
                        "progress": prog,
                    },
                    "actions": [
                        {"type": "view_task", "label": "查看任务", "url": f"/tasks/{t.get('id')}"},
                        {"type": "force_download", "label": "强制重新下载", "action": "force"},
                    ]
                }

    # 疑似层：同大小且已有哈希记录（内容可能相同也可能不同），只提示不误杀
    if sz:
        for t in tasks_list:
            t_sz = t.get("_size_bytes")
            t_sha = str(t.get("_sha256") or "").strip()
            if t_sz == sz and t_sha and t_sha != "-" and \
                    str(t.get("_download_status") or "") == "completed":
                return {
                    "duplicate": False, "suspected": True,
                    "duplicateType": "suspected_size",
                    "matchedBy": "size",
                    "prompt": f"本地已有同大小文件「{t.get('filename')}」，"
                              "下载后将按内容哈希确认是否重复",
                    "message": "疑似重复（同大小），不拦截，下载后哈希确认",
                    "asset": {"filename": t.get("filename"),
                              "localPath": t.get("local_path"),
                              "uniqueId": t.get("_unique_id")},
                    "actions": [],
                }
    return {
        "duplicate": False,
        "duplicateType": "none",
        "matchedBy": "none",
        "prompt": "",
        "message": "未发现重复资产",
        "asset": None,
        "actions": []
    }



async def _auto_archive_sweep() -> int:
    if _SWEEP_LOCK.locked():
        return 0
    async with _SWEEP_LOCK:
        return await _auto_archive_sweep_impl()


async def _auto_archive_sweep_impl() -> int:
    # NAS 本地优先：「上传到网盘」总开关关着时不上传任何东西，整轮 sweep 跳过
    from core.state import upload_to_cloud_enabled
    if not upload_to_cloud_enabled():
        return 0
    has_sub_rules = any(r.get("enabled") for r in _SUB_RULES.values())
    default_enabled = bool(_ARCHIVE_CONFIG.get("autoArchive"))
    default_dir = _archive_norm_dir(str(_ARCHIVE_CONFIG.get("defaultDir") or ""))
    has_default_rule = default_enabled and bool(default_dir and default_dir != "/")
    if _QUICK_ARCHIVE_REGISTRY:
        now_ts = time.time()
        for k in [k for k, v in _QUICK_ARCHIVE_REGISTRY.items() if now_ts - v.get("created_at", now_ts) > 172800]:
            _QUICK_ARCHIVE_REGISTRY.pop(k, None)
    has_quick_targets = bool(_QUICK_ARCHIVE_REGISTRY)

    if not has_sub_rules and not has_default_rule and not has_quick_targets:
        return 0
    if not await _openlist_ready():
        return 0
    try:
        from services.task_service import tasks_all
        tasks = await tasks_all(force=True)
    except Exception as e:  # noqa: BLE001
        log.warning("自动归档：任务聚合失败: %s", e)
        return 0
    enqueued = 0
    from services.subscription_service import (
        _sub_match_rule, _render_dir_template, _sub_bump, _sub_rules_sorted)

    # 规则集在单轮 sweep 内不会变化，预排序一次即可：_sub_rules_sorted() 每次
    # 都做完整 sorted() + 比较器（实测 100 条规则 138.9µs/次），逐任务重排会让
    # 单轮 2000 任务白耗 150ms+。
    _sweep_rules = [r for r in _sub_rules_sorted() if r.get("enabled")]

    # 路径占用表（{remote_path.lower(): {uid}}），本轮 sweep 内累积。
    # 必须在循环外建一次：循环内每轮重建会把「本批刚入队的路径」漏掉，
    # 同一轮里的两个同名任务就又撞在一起了。
    path_owners: Dict[str, set] = _archive_path_owners()

    # pm-005：「从 tgb 移除」的条目不再自动归档（忽略名单，键=频道+消息 id）。
    # 本轮 sweep 内名单不变，一次取完；撤销后立刻就又能归档。
    try:
        from core.removed_files import is_removed as _pm005_is_removed
    except Exception as e:  # noqa: BLE001
        log.debug("自动归档：忽略名单不可用，按空处理: %s", type(e).__name__)
        _pm005_is_removed = None

    for t in tasks:
        if str(t.get("_download_status") or "") != "completed":
            continue
        uid = str(t.get("_unique_id") or "")
        if not uid:
            continue
        if _pm005_is_removed is not None:
            try:
                if _pm005_is_removed(t.get("_telegram_id"), t.get("_chat_id"),
                                     t.get("_msg_id") or t.get("msg_id"), uid):
                    continue
            except Exception as e:  # noqa: BLE001
                log.debug("自动归档：忽略名单查询跳过（uid 尾 %s）: %s", uid[-4:],
                          type(e).__name__)

        rule = _sub_match_rule(t, _sweep_rules)
        remote_dir = None
        policy = "overwrite"
        delete_local = False
        rule_id = None
        rule_label = ""

        quick_target = _QUICK_ARCHIVE_REGISTRY.get(uid)
        if quick_target is not None:
            remote_dir = _archive_norm_dir(str(quick_target.get("remoteDir") or ""))
            policy = str(quick_target.get("policy") or "overwrite")
            delete_local = bool(quick_target.get("deleteLocal", False))
            rule_id = "quick"
            rule_label = "直投快捷归档"
        elif rule is not None:
            raw_tpl = str(rule.get("dirTemplate") or "")
            if has_default_rule and "/tg-archive/" in raw_tpl:
                # 兼容旧版「转发即下载」自动生成的 /tg-archive/{chat_title}/{YYYY-MM} 模板：
                # 若用户在设置页配置了默认归档目录（如 /onedrive/yello），直接以设置页目录与策略为准
                remote_dir = default_dir
                policy = "skip" if str(_ARCHIVE_CONFIG.get("policy") or "").lower() == "skip" else "overwrite"
                delete_local = bool(_ARCHIVE_CONFIG.get("deleteLocal", True))
            else:
                remote_dir = _render_dir_template(
                    raw_tpl,
                    source=str(t.get("source") or rule.get("chatTitle") or ""),
                    ftype=str(t.get("_type") or ""),
                    ts=t.get("_date_ts") if isinstance(t.get("_date_ts"), (int, float)) else None,
                    filename=str(t.get("filename") or ""),
                    chat_title=str(rule.get("chatTitle") or t.get("source") or ""),
                    width=t.get("width"),
                    height=t.get("height"))
                policy = "skip" if str(rule.get("policy") or "") == "skip" else "overwrite"
                delete_local = bool(rule.get("deleteLocal", True))
            rule_id = rule.get("id")
            rule_label = f"规则「{rule.get('chatTitle') or ''}」"
        elif has_default_rule:
            remote_dir = default_dir
            policy = "skip" if str(_ARCHIVE_CONFIG.get("policy") or "").lower() == "skip" else "overwrite"
            delete_local = bool(_ARCHIVE_CONFIG.get("deleteLocal"))
            rule_id = "default"
            rule_label = "默认归档"
        else:
            continue

        # 关键词分流（用户 m06028）：目标目录取自设置页默认目录时，文件名命中关键词表
        # 就改投子目录，避免几十个成品全堆在默认目录根。订阅规则自己渲染出来的目录
        # 不参与（那是按会话/日期显式配的）。
        if remote_dir and default_dir and remote_dir == default_dir:
            kw_dir = _keyword_dir_match(str(t.get("filename") or ""), base_dir=default_dir)
            if kw_dir:
                remote_dir = kw_dir
                rule_label = (rule_label or "默认归档") + f"（关键词 → {kw_dir}）"

        if not remote_dir or remote_dir == "/":
            if rule is not None:
                log.warning("自动归档：规则 %s 目录模板渲染失败，跳过 %s", rule.get("id"), uid)
            continue

        latest = _archive_latest_raw_of(uid)
        attempts = 0
        if latest is not None:
            st = str(latest.get("state") or "")
            # unverified：上传已成功、只差云端大小确认。绝不能在这里重新入队——
            # worker 第一步就是覆盖上传，会把几个 GB 白传一遍。它由
            # _archive_resume_pending 的核验-only 复查路径负责推进。
            if st == "done":
                # 「这个 uid 归档过」不等于「磁盘上这份已经归档」：
                # 归档完成后用户又下载了同一个文件（uniqueId 不变），旧记录
                # 仍是 done，旧逻辑在这里无条件 continue → 新副本永远不上传、
                # 永远不清理（线上 2026-11-02 重新下载的三份 1.3GB 即如此）。
                # 判据只看大小：与云端已归档副本一致 → 磁盘上就是那份，交给
                # _archive_reconcile_local_cleanup 删；不一致 → 新副本，重新归档。
                lp_done = _resolve_host_local_path(t.get("local_path"))
                size_done = _local_file_size(lp_done) if lp_done else 0
                if size_done <= 0:
                    continue
                if latest.get("reconcile_needs_reupload"):
                    # 对账已确认云端副本不见了（同尺寸但 fs/get 明确 missing），
                    # 本地这份是唯一副本，必须重新归档。
                    attempts = 0
                elif size_done == int(latest.get("remote_size") or 0):
                    # 同尺寸 → 磁盘上就是已归档那份（或它的同内容重下副本），
                    # 交给 _archive_reconcile_local_cleanup 核验并清理，别重传。
                    continue
                elif int(latest.get("remote_size") or 0) <= 0:
                    # 云端大小没记录（历史/手工记录）：无法证明本地是新副本，
                    # 按「已归档」处理，宁可不重传也不重复占用带宽。
                    continue
                else:
                    attempts = 0
            elif st in ("queued", "uploading", "cancelled", "unverified"):
                continue
            else:
                attempts = int(latest.get("auto_attempts") or 0)
                # 永久性失败（本地源文件已丢失等）不再自动重试：重扫一轮也注定再失败一次，
                # 既白耗 I/O，又会让失败列表越来越长。用户重新下载后会产生新的 job。
                if not _is_retryable_archive_error(str(latest.get("error") or "")):
                    continue
                if attempts >= _AUTO_ARCHIVE_MAX_ATTEMPTS:
                    continue
                # 指数退避：旧实现没有退避，30s 一轮的 sweep 会立刻把失败任务重新入队，
                # 三次尝试在一两分钟内烧完（实测 4 条「云端核验未完成」就是这样被反复
                # 重传、又反复撞上 OpenList 探测慢窗口），最后只能由用户手动点重试。
                # 现在每次失败后的等待时间是 30s → 2min → 8min，给云端和网盘一个冷却期。
                if not _archive_retry_due(latest, attempts):
                    continue
        lp = _resolve_host_local_path(t.get("local_path"))
        if not lp or not os.path.exists(lp):
            continue
        raw_name = str(t.get("filename") or "未命名")
        custom_note = _CUSTOM_FILE_NOTES.get(uid) or _CUSTOM_FILE_NOTES.get(f"msg:{t.get('_chat_id')}:{t.get('msg_id')}")
        if custom_note:
            raw_name = custom_note
        # 后端偶发不返回 fileName，显示名会退化成「文件 <uniqueId>」（无后缀）。
        # 直接归档会在云端留下没有后缀的文件，播放器/刮削器全认不出来。
        # 这里先用本地路径/MIME 把真实后缀补回来，再做广告清洗。
        raw_name = _ensure_archive_ext(
            raw_name,
            local_path=str(t.get("local_path") or ""),
            mime=str(t.get("_mimeType") or ""),
            ftype=str(t.get("_type") or ""),
        )
        clean_name = _clean_archive_filename(raw_name, enabled=bool(_ARCHIVE_CONFIG.get("cleanFilename", True)))
        # 唯一化（数据丢失级防线，与手动归档同一套逻辑）。
        # 实测背景：订阅规则 c625fdb66130 一路把 22 个不同文件入队到同一个
        # remote_path，云端只剩最后一个、本地已被 deleteLocal 删掉 —— 这条
        # 自动路径原先**完全没有**同名守卫，是事故的主入口。
        clean_name = _archive_unique_name(
            remote_dir, clean_name,
            owner_of=path_owners, uid=uid,
            suffix=_archive_name_suffix(raw_name, clean_name))
        remote_path = _archive_join(remote_dir, clean_name)
        path_owners.setdefault(remote_path.lower(), set()).add(uid)
        job = {
            "id": secrets.token_hex(6),
            "unique_id": uid,
            "filename": clean_name,
            "raw_filename": raw_name,
            "size_bytes": t.get("_size_bytes") if isinstance(t.get("_size_bytes"), (int, float)) else None,
            "local_path": lp,
            "remote_dir": remote_dir,
            "remote_path": remote_path,
            "policy": policy,
            "delete_local": delete_local,
            "state": "queued",
            "progress": 0,
            "error": "",
            "created_at": time.time(),
            "updated_at": time.time(),
            "archived_at": 0.0,
            "auto": True,
            "auto_attempts": attempts + 1,
            "rule_id": rule_id,
        }
        _ARCHIVE_JOBS[job["id"]] = job
        _archive_enqueue(job)
        # 单轮 sweep 的入队上限：sweep 会把「所有已下载待归档」一次性入队
        # （实测单轮 35 个），虽然 _archive_sem 限住了真实并发，但几百个
        # job 同时排队会让状态面板长期显示几十个「归档中」，也让失败重试
        # 与人工操作挤在同一个队列里。这里按并发额度的倍数截断，余下的
        # 下一轮 sweep（30s 后）自动接着入队 —— 不丢任务，只是摊开。
        if enqueued + 1 >= _archive_sweep_batch_limit():
            log.info("自动归档：本轮已达入队上限 %d 个，余下任务下一轮继续",
                     _archive_sweep_batch_limit())
            break
        if rule_id and rule_id not in ("default", "quick") and rule is not None:
            _sub_bump(rule.get("id"), "enqueued")
        elif rule_id == "quick":
            _QUICK_ARCHIVE_REGISTRY.pop(uid, None)
        elif rule_id == "default":
            stats = _ARCHIVE_CONFIG.setdefault("stats", {})
            stats["enqueued"] = int(stats.get("enqueued") or 0) + 1
            stats["lastHitAt"] = time.time()
            _archive_config_save()

        LOG_STORE.append("INFO", "自动归档已入队：%s → %s（%s，%s）" % (
            job["filename"], job["remote_path"], rule_label,
            ("第 %d 次尝试" % job["auto_attempts"]) if attempts else "首次"),
            task_id=str(t.get("id")))
        enqueued += 1

    if enqueued:
        _archive_save()

    try:
        from services.watermark_service import _disk_guard_check, _check_and_wake_waiting_disk_tasks
        await _disk_guard_check()
        await _check_and_wake_waiting_disk_tasks()
    except Exception as e:
        log.debug("自动归档后触发磁盘保护巡检异常: %s", e)

    return enqueued


def _archive_enqueue(job: Dict[str, Any]) -> None:
    """把一个 job 交给 worker（幂等：已在跑就不重复起 task）。"""
    jid = str(job.get("id") or "")
    if not jid:
        return
    t = _ARCHIVE_TASKS.get(jid)
    if t is not None and not t.done():
        return
    _ARCHIVE_TASKS[jid] = asyncio.create_task(_archive_worker(job))


_VERIFY_MAX_ATTEMPTS = 5


async def _archive_reverify_job(job: Dict[str, Any], token: str) -> bool:
    """只做核验、不重传：unverified 任务的复查路径。

    为什么不能直接把 unverified 改回 queued 再丢给 worker —— worker 的第一步是
    「本地文件存在 → 覆盖上传」，那会把几个 GB 重新传一遍，而文件大概率早就
    上传成功了，仅仅是因为 fs/get 超时没查着。所以这里单独做一次核验：
      大小一致 → done（并按 deleteLocal 清理本地）
      大小不符 → failed（这一次是真的没传完整，可以重传）
      仍查不清 → 保持 unverified，等下一轮，超过上限才判失败
    """
    expected = int(job.get("size_bytes") or 0)
    try:
        code, size = await _openlist_verify_size(token, str(job.get("remote_path") or ""))
    except _OpenListAuthErr:
        return False
    except Exception as e:  # noqa: BLE001
        log.debug("待核验任务复查异常: %s", e)
        return False

    now = time.time()
    if code == STAT_OK and expected > 0 and size == expected:
        job["state"] = "done"
        job["progress"] = 100
        job["error"] = ""
        job["archived_at"] = now
        job["updated_at"] = now
        job["remote_size"] = size
        job.pop("verify_pending", None)
        log.info("待核验任务复查通过，判定已归档: %s（已核验 %d 字节）",
                 job["remote_path"], size)
        _archive_save()
        notify_archive_success(job)
        if job.get("delete_local"):
            await _delete_local_file_by_job(job)
        return True

    if code == STAT_OK:
        # 拿到了确定的大小且不符：真的没传完整，交给重传路径
        job["state"] = "failed"
        job["error"] = (
            "上传后云端大小核验不一致（云端 %d 字节 / 本地 %d 字节），判定归档未完成"
            % (size, expected))
        job["updated_at"] = now
        job.pop("verify_pending", None)
        _archive_save()
        log.warning("待核验任务复查发现大小不符: %s（云端 %d / 本地 %d）",
                    job["remote_path"], size, expected)
        notify_archive_failed(job)
        return False

    attempts = int(job.get("verify_attempts") or 0)
    if attempts >= _VERIFY_MAX_ATTEMPTS:
        job["state"] = "failed"
        job["error"] = (
            "上传已完成，但云端大小连续 %d 次无法确认（OpenList 探测超时），"
            "本地文件已保留，可稍后重试" % attempts)
        job["updated_at"] = now
        job.pop("verify_pending", None)
        _archive_save()
        log.warning("待核验任务超过复查上限，判为失败（本地文件保留）: %s", job["remote_path"])
        notify_archive_failed(job)
    return False


def _archive_heal_restart_cancelled() -> int:
    """把「进程退出被误标成用户已取消」的历史记录改回待归档。

    旧代码在 worker 的 CancelledError 分支里不区分来源，一律写
    state=cancelled / error=「用户已取消」。实测线上 30 条里有 9 组的
    updated_at 精确相同（同一秒成对出现，等于并发槽位数），那是 shutdown
    批量 cancel，不是人手点出来的。这些文件还躺在本地、云端没有副本。

    判定（必须同时满足，避免误改真正被用户取消的）：
      * state=cancelled 且没有 user_cancelled 标记（旧记录都没有）；
      * error 恰好是「用户已取消」（重启中断写的也是这条，靠下一条区分）；
      * 同一 uid 没有任何 done 记录（真归档过的不动）；
      * 本地文件仍然存在（文件没了就没法重传，改状态只会制造假待办）。
    """
    done_uids = {
        str(j.get("unique_id") or "")
        for j in _ARCHIVE_JOBS.values()
        if str(j.get("state") or "") == "done" and j.get("unique_id")
    }
    healed = 0
    for job in _ARCHIVE_JOBS.values():
        if str(job.get("state") or "") != "cancelled":
            continue
        if job.get("user_cancelled") or job.get("superseded_by_done"):
            continue
        if str(job.get("error") or "") != "用户已取消":
            continue
        uid = str(job.get("unique_id") or "")
        if uid and uid in done_uids:
            continue
        lp = _resolve_host_local_path(str(job.get("local_path") or ""))
        if not lp or not os.path.exists(lp):
            continue
        job["state"] = "queued"
        job["resume_pending"] = True
        job["interrupted_by_restart"] = True
        job["error"] = "上传被中断（bridge 重启），可重试"
        job["updated_at"] = time.time()
        healed += 1
    if healed:
        _archive_save()
        log.info("归档取消收敛：%d 条「用户已取消」实为进程退出中断，已重新排队", healed)
    return healed


async def _archive_resume_pending() -> int:
    """启动后续跑 + 待核验复查（由 startup 与后台巡检周期调用）。

      1. resume_pending 的 queued 任务 → 重新入队。它们从未开始上传，
         重启时判 failed 只会给用户制造一条「什么都没发生」的告警。
      2. unverified 任务 → 走核验-only 复查（不重传，见 _archive_reverify_job）。
    """
    resumed = 0
    reverified = 0
    token = None
    # 先把僵尸失败收敛掉（同文件后来已 done），再谈续跑/复查：
    # 否则重启后「45 条告警」会原样留着，用户以为修复没生效。
    try:
        _archive_supersede_stale_failures()
    except Exception as e:  # noqa: BLE001
        log.debug("僵尸失败收敛跳过: %s", e)
    # 修正历史误标：旧代码在进程退出时也写「用户已取消」，这些文件其实还在
    # 本地、从未归档。清掉用户取消语义并排回队列，让自动归档重新接手。
    try:
        _archive_heal_restart_cancelled()
    except Exception as e:  # noqa: BLE001
        log.debug("重启误标取消收敛跳过: %s", e)
    for job in list(_ARCHIVE_JOBS.values()):
        st = str(job.get("state") or "")
        if job.get("resume_pending") and st == "queued":
            job.pop("resume_pending", None)
            job["updated_at"] = time.time()
            _archive_enqueue(job)
            resumed += 1
            continue
        if st == "unverified":
            jid = str(job.get("id") or "")
            running = _ARCHIVE_TASKS.get(jid)
            if running is not None and not running.done():
                continue
            if token is None:
                try:
                    token = await _openlist_token()
                except Exception as e:  # noqa: BLE001
                    log.debug("待核验复查跳过（OpenList 不可用）: %s", e)
                    break
            if await _archive_reverify_job(job, token):
                reverified += 1
    if resumed:
        _archive_save()
        log.info("归档续跑：%d 条排队任务重新入队", resumed)
    return resumed + reverified


def _archive_done_match_key(job: Dict[str, Any]) -> Optional[Tuple[str, str, int]]:
    """跨任务认「同一文件已归档」的指纹：同目录 + 同名（容忍唯一化序号）+ 同大小。

    线上实测（2026-12-25）：m3u8 任务归档失败后，文件以 local:<sha1> 新
    unique_id 重新归档，目标名被唯一化成「原名 (1).mp4」并成功 done。
    只按 unique_id 对账认不出这是同一文件，旧失败记录就一直挂在告警中心。
    大小必须为正且完全一致，避免同名不同文件被误收敛。
    """
    size = int(job.get("size_bytes") or 0)
    name = str(job.get("filename") or "").strip()
    if size <= 0 or not name:
        return None
    stem, ext = posixpath.splitext(name)
    stem = re.sub(r"\s*[（(]\d+[）)]\s*$", "", stem).strip().lower()
    if not stem:
        return None
    remote_dir = str(job.get("remote_dir") or "").strip().rstrip("/").lower()
    if not remote_dir and job.get("remote_path"):
        remote_dir = posixpath.dirname(str(job["remote_path"])).rstrip("/").lower()
    return (remote_dir, stem + ext.lower(), size)


def _archive_supersede_stale_failures() -> int:
    """收敛僵尸失败记录：同一文件后来已归档成功时，旧失败记录不再是「异常」。

    线上实测：45 条「上传中断」里有 41 条，其对应 unique_id 早已有另一条
    state=done 的记录（重试后成功），但失败记录本身仍留在列表里，于是告警
    中心永远显示几十条红色条目，用户点重试只会再跑一遍已完成的归档。
    这里把它们标成 superseded_cancelled（终态、不再是 failed），保留记录本身
    以便追溯，只是不再计入告警。

    对账口径两条，任一命中即收敛：
      * 同 unique_id 已有 done 记录；
      * 跨 unique_id：同目录 + 同名（容忍「 (1)」唯一化序号）+ 同大小已有
        done 记录（失败后换新任务重新归档成功的形态）。
    """
    done_uids = set()
    done_keys = set()
    for j in _ARCHIVE_JOBS.values():
        if str(j.get("state") or "") != "done":
            continue
        if j.get("unique_id"):
            done_uids.add(str(j["unique_id"]))
        key = _archive_done_match_key(j)
        if key:
            done_keys.add(key)
    if not done_uids and not done_keys:
        return 0
    n = 0
    now = time.time()
    for j in _ARCHIVE_JOBS.values():
        if str(j.get("state") or "") != "failed":
            continue
        uid = str(j.get("unique_id") or "")
        key = _archive_done_match_key(j)
        if not ((uid and uid in done_uids) or (key and key in done_keys)):
            continue
        j["state"] = "cancelled"
        j["error"] = ""
        j["superseded_by_done"] = True
        j["updated_at"] = now
        n += 1
    if n:
        _archive_save()
        log.info("归档告警收敛：%d 条失败记录的同一文件已归档成功，已标记为已被取代", n)
    return n


async def _archive_heal_false_failures() -> int:
    """复核历史假失败：云端大小与本地一致时直接改判 done。

    背景（线上实测）：旧版核验只发一次 fs/get，超时即判「上传后云端存在性
    核验失败」。事后逐条核对，这些文件的云端大小与本地字节数完全一致 ——
    数据其实早就归档成功了，只是告警一直挂着。这里在启动后与后续巡检里
    自动纠正，用户不需要手动点重试。
    """
    candidates = [
        j for j in _ARCHIVE_JOBS.values()
        if str(j.get("state") or "") == "failed"
        and "核验失败" in str(j.get("error") or "")
    ]
    if not candidates:
        return 0
    try:
        token = await _openlist_token()
    except Exception as e:  # noqa: BLE001
        log.debug("复核假失败跳过（OpenList 不可用）: %s", e)
        return 0
    healed = 0
    need_clean: List[Dict[str, Any]] = []
    for job in candidates:
        expected = int(job.get("size_bytes") or 0)
        if expected <= 0:
            continue
        try:
            code, size = await _openlist_verify_size(token, str(job.get("remote_path") or ""))
        except _OpenListAuthErr:
            break
        except Exception as e:  # noqa: BLE001
            log.debug("复核假失败探测异常: %s", e)
            continue
        if code == STAT_OK and size == expected:
            job["state"] = "done"
            job["progress"] = 100
            job["error"] = ""
            job["archived_at"] = job.get("archived_at") or time.time()
            job["updated_at"] = time.time()
            job["remote_size"] = size
            job["healed_from_false_failure"] = True
            healed += 1
            if job.get("delete_local"):
                # 关键：自愈也是「归档成功」，必须与正常成功路径一致地执行
                # deleteLocal。历史事故：这里只改状态不删本地 → 前端显示已归档、
                # 磁盘文件一直留着，而 sweep 又因「同 uid 已有 done」再不处理，
                # 于是永久占盘（线上 4 条 1.6GB 就是这么卡住的）。
                need_clean.append(job)
    if healed:
        _archive_save()
        log.info("归档告警自愈：%d 条「核验失败」实为云端已完整，已自动改判为已归档", healed)
    for job in need_clean:
        try:
            await _delete_local_file_by_job(job)
        except Exception as e:  # noqa: BLE001
            log.warning("自愈后补删本地失败（%s）: %s", job.get("filename"), e)
    return healed


def _local_file_size(lp: str) -> int:
    """本地文件字节数；不存在/不可读一律 0（0 代表「没得删」）。"""
    try:
        st = os.stat(lp)
    except Exception:  # noqa: BLE001
        return 0
    return int(getattr(st, "st_size", 0) or 0)


_ACCOUNT_INDEX_CACHE: Dict[str, Any] = {"ts": 0.0, "by_name": {}, "by_size": {}}
_ACCOUNT_INDEX_TTL = 10.0


def _account_local_index() -> Dict[str, Any]:
    """扫描 APP_ROOT_DIR/account/*/videos，建「文件名 → 路径」「大小 → 路径列表」索引。

    为什么需要它（线上实测 2026-12-06）：归档任务里记的 local_path 是下载当时
    的账号 UUID 目录（account/503bb50c-.../videos/...）。换账号/重新登录后后端
    把新下载放到新的 account/<uuid>/videos，旧目录整棵都不在了；而对账只认任务
    记录里的路径，文件不存在就 continue —— 于是「本地已删」的标记永远不会被
    纠正，磁盘上那份 2GB 副本也永远不会被清理。
    结果缓存 10 秒：对账每 30 秒跑一轮，页面渲染也会调用，重复 listdir 没必要。
    """
    cache = _ACCOUNT_INDEX_CACHE
    now = time.time()
    if cache["ts"] and now - cache["ts"] < _ACCOUNT_INDEX_TTL:
        return cache
    by_name: Dict[str, str] = {}
    by_size: Dict[int, List[str]] = {}
    root = paths.backends("account")
    try:
        accounts = os.listdir(root)
    except Exception:  # noqa: BLE001
        accounts = []
    for acc in accounts:
        vdir = os.path.join(root, acc, "videos")
        try:
            names = os.listdir(vdir)
        except Exception:  # noqa: BLE001
            continue
        for name in names:
            fp = os.path.join(vdir, name)
            try:
                if not os.path.isfile(fp):
                    continue
                size = int(os.stat(fp).st_size)
            except Exception:  # noqa: BLE001
                continue
            by_name.setdefault(name, fp)
            by_size.setdefault(size, []).append(fp)
    cache["ts"] = now
    cache["by_name"] = by_name
    cache["by_size"] = by_size
    return cache


def _archive_find_local_copy(job: Dict[str, Any]) -> str:
    """任务记录的 local_path 已失效时，按文件名/大小在磁盘上找现存副本。

    只做「同名同大小」或「大小全局唯一」两种匹配：宁可找不到留下残留，
    也不能把同名同大小的另一个文件当成归档目标删掉。
    """
    raw = str(job.get("local_path") or "")
    want = int(job.get("remote_size") or 0)
    idx = _account_local_index()
    if raw:
        base = os.path.basename(raw)
        cand = (idx["by_name"] or {}).get(base) if base else None
        if cand and (want <= 0 or _local_file_size(cand) == want):
            return cand
    if want > 0:
        hits = list((idx["by_size"] or {}).get(want) or [])
        if len(hits) == 1:
            return hits[0]
    return ""


def _archive_local_is_new_copy(job: Dict[str, Any], lp: str) -> bool:
    """磁盘上这份文件，是不是「归档完成之后又重新下载/写入的一份新副本」。

    判据（任一成立即为新副本）：
      1. 该记录已经删过一次本地（local_deleted=True）—— 现在还在，只能是又下回来了；
      2. 本地大小与云端已归档副本不一致 —— 内容都变了，肯定是新的；
      3. 本地 mtime 晚于 archived_at —— 归档时这份文件已经存在，之后又被写过。
    线上实测（2026-11-02 重新下载的三份 1.3GB）：记录 local_deleted=True、
    大小与云端一致、mtime 晚于归档时间 —— 旧代码对这类既不再归档也不再清理。
    """
    if not lp or not os.path.exists(lp):
        return False
    if job.get("local_deleted"):
        return True
    local_size = _local_file_size(lp)
    remote_size = int(job.get("remote_size") or 0)
    if remote_size > 0 and local_size > 0 and local_size != remote_size:
        return True
    try:
        mtime = float(os.stat(lp).st_mtime)
    except Exception:  # noqa: BLE001
        return False
    archived_at = float(job.get("archived_at") or 0.0)
    return bool(archived_at > 0 and mtime > archived_at + 1.0)


async def _archive_reconcile_local_cleanup() -> int:
    """对账：记录已 done、本地却还在的文件，按 deleteLocal 语义补删。

    为什么必须有这一层（线上实测，2026-11-08 复盘）：
      * 删除本地只写在归档 worker 的成功出口里。任何「非 worker 出口」把任务
        改判成 done（例如 _archive_heal_false_failures 的核验自愈、历史版本
        的批量改判）都不会删，记录就停在 done + local_deleted=False；
      * 自动 sweep 见到「同 uid 已有 done」直接跳过（见 _auto_archive_sweep_impl），
        所以这些记录再也不会被任何路径处理；
      * 唯一的补偿 _disk_guard_check 只在磁盘 >=85% 或可用 <5GB 时才跑，
        正常水位下等于不存在。
    结果就是「页面上已归档、磁盘上还在」，直到磁盘被撑爆。

    安全边界（宁可留一份也不误删）：
      * 只处理 delete_local 为真的 done 记录；用户关掉「归档后删本地」的一律不动；
      * 云端 remote_size 与本地实际字节数不一致 → 内容都变了，绝不删，交 sweep 重传；
      * 本地是归档之后又下的新副本（同 uniqueId 同尺寸）→ 先向 OpenList 复核云端
        副本尺寸，确认一致才删；复核发现云端已没有 → 打标记让 sweep 重新归档；
      * 没有 remote_size 记录的一律不删（无法确认云端完整性）。
    """
    cleaned = 0
    token: Optional[str] = None
    for job in list(_ARCHIVE_JOBS.values()):
        if str(job.get("state") or "") != "done":
            continue
        if not job.get("delete_local"):
            continue
        lp = _resolve_host_local_path(str(job.get("local_path") or ""))
        if not lp or not os.path.exists(lp):
            # 记录里的路径可能已经整棵消失（换账号后 UUID 变），但文件被重新
            # 下载到了新目录、并由后端登记在 data.db 里。按内容找回来，把
            # job.local_path 纠正成实际路径，否则这类副本永远逃过对账。
            alt = _archive_find_local_copy(job)
            if not alt:
                continue
            log.info("归档对账：任务记录的本地路径已失效，改按现存副本核对: %s", alt)
            job["local_path"] = alt
            _archive_save()
            lp = alt
        local_size = _local_file_size(lp)
        remote_size = int(job.get("remote_size") or 0)
        if local_size <= 0:
            continue
        if remote_size <= 0:
            log.info("归档对账：云端大小未知，保留本地文件待核验: %s", lp)
            continue
        if local_size != remote_size:
            if job.pop("reconcile_needs_reupload", None):
                _archive_save()
            log.info(
                "归档对账：本地与云端已归档副本大小不同（本地 %d / 云端 %d），"
                "判定为新内容副本，保留并交自动归档重新上传: %s",
                local_size, remote_size, lp)
            continue
        if _archive_local_is_new_copy(job, lp):
            # 同一 uniqueId + 同尺寸 → 同一份内容。先确认云端副本还在，
            # 在就直接清理本地，免得为了删个本地文件把几个 GB 重传一遍。
            if token is None:
                try:
                    token = await _openlist_token()
                except Exception as e:  # noqa: BLE001
                    log.debug("归档对账：OpenList 不可用，新副本核验跳过: %s", e)
                    break
            try:
                code, cloud_size = await _openlist_verify_size(
                    token, str(job.get("remote_path") or ""))
            except _OpenListAuthErr:
                break
            except Exception as e:  # noqa: BLE001
                log.debug("归档对账：新副本云端核验异常: %s", e)
                code, cloud_size = STAT_UNKNOWN, 0
            if code == STAT_OK and int(cloud_size or 0) == local_size:
                ok, err = await _delete_local_file_by_job(job)
                if ok:
                    cleaned += 1
                    log.info("归档对账：本地是重新下载的副本，云端已有同尺寸归档，已清理本地: %s", lp)
                else:
                    log.debug("归档对账补删失败（%s）: %s", lp, err)
                continue
            if code == STAT_MISSING:
                job["reconcile_needs_reupload"] = True
                _archive_save()
                log.info("归档对账：云端已无该副本，标记待重新归档（本地保留）: %s", lp)
            continue
        ok, err = await _delete_local_file_by_job(job)
        if ok:
            cleaned += 1
        else:
            log.debug("归档对账补删失败（%s）: %s", lp, err)
    if cleaned:
        log.info("归档对账：已补删 %d 个「已归档但本地仍在」的文件", cleaned)
    return cleaned


async def _auto_archive_loop() -> None:
    """后台周期扫描（启动时由 _startup 挂起，进程生命周期内常驻）。"""
    from services.subscription_service import _AUTO_ARCHIVE_FIRST_DELAY, _AUTO_ARCHIVE_INTERVAL
    try:
        await asyncio.sleep(_AUTO_ARCHIVE_FIRST_DELAY)
        while True:
            try:
                from services.watermark_service import _disk_guard_check, _check_and_wake_waiting_disk_tasks
                n = await _auto_archive_sweep()
                if n:
                    log.info("自动归档：本轮新入队 %d 个文件", n)
                # 复核历史假失败（核验超时被误判的那批）：云端其实完整就直接转 done。
                # 没有候选时内部是零成本早退，所以每轮都调是安全的。
                try:
                    await _archive_heal_false_failures()
                except Exception as e:  # noqa: BLE001
                    log.debug("归档假失败复核跳过: %s", e)
                # 「待核验」任务的周期复查（只核验、不重传，见 _archive_reverify_job）
                try:
                    await _archive_resume_pending()
                except Exception as e:  # noqa: BLE001
                    log.debug("待核验复查跳过: %s", e)
                # 对账：done 但本地还在的按 deleteLocal 补删（不依赖磁盘水位，
                # 否则正常水位下永远不清理，见函数注释里的线上复盘）。
                try:
                    await _archive_reconcile_local_cleanup()
                except Exception as e:  # noqa: BLE001
                    log.debug("归档本地对账跳过: %s", e)
                await _disk_guard_check()
                await _check_and_wake_waiting_disk_tasks()
                # 过期取回残片清理（失败保留的 .part 供断点续传，但不能永久堆积）
                try:
                    from services.retrieve_service import _retrieve_parts_cleanup
                    _retrieve_parts_cleanup()
                except Exception as e:  # noqa: BLE001
                    log.debug("残片清理跳过: %s", e)
            except Exception as e:  # noqa: BLE001
                log.warning("自动归档扫描异常: %s", e)
            await asyncio.sleep(_AUTO_ARCHIVE_INTERVAL)
    except asyncio.CancelledError:
        return
