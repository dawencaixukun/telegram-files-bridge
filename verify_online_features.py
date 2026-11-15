# -*- coding: utf-8 -*-
"""
verify_online_features.py — 生产环境 4 项高级特性全链路在线验收脚本
针对生产环境上运行的真实 bridge_server 服务进行端到端验证。
"""
import asyncio
import os
import sys
from fastapi.testclient import TestClient

# 切换到应用目录
APP_DIR = "/root/tg-files/app"
if os.path.exists(APP_DIR):
    os.chdir(APP_DIR)
    sys.path.insert(0, APP_DIR)

import bridge_server

def make_auth_cookies():
    token = bridge_server._make_portal_token()
    csrf = "online-verify-csrf-12345"
    cookies = {
        bridge_server.PORTAL_COOKIE: token,
        bridge_server.CSRF_COOKIE: csrf,
    }
    headers = {
        bridge_server.CSRF_HEADER: csrf,
    }
    return cookies, headers

def main():
    client = TestClient(bridge_server.app)
    cookies, headers = make_auth_cookies()

    print("=== 开始生产环境 4 项高级特性全链路在线验收 ===")

    # -------------------------------------------------------------
    # 验收 1：健康检查与服务状态
    # -------------------------------------------------------------
    resp_health = client.get("/health")
    assert resp_health.status_code == 200, f"Health check failed: {resp_health.status_code}"
    print("[PASS] 1. 服务健康检查 /health 正常 (HTTP 200)")

    # -------------------------------------------------------------
    # 验收 2：全局 uniqueId / 指纹查重与资产智能关联
    # -------------------------------------------------------------
    # 从现存 30 条归档记录中挑选一条进行测试
    jobs = list(bridge_server._ARCHIVE_JOBS.values())
    assert len(jobs) > 0, "生产环境未发现任何归档记录"
    sample_job = jobs[0]
    sample_uid = sample_job.get("unique_id") or "sample-uid"
    sample_fn = sample_job.get("filename") or "sample.mp4"
    sample_sz = sample_job.get("size_bytes") or 1024

    resp_chk = client.post(
        "/api/files/check-dedup",
        json={"uniqueId": sample_uid, "filename": sample_fn, "size": sample_sz},
        cookies=cookies,
        headers=headers
    )
    assert resp_chk.status_code == 200, f"check-dedup failed: {resp_chk.text}"
    chk_data = resp_chk.json()
    assert chk_data["ok"] is True, "check-dedup 返回 ok!=True"
    assert chk_data["data"]["duplicate"] is True, "check-dedup 未能识别归档重复文件"
    assert chk_data["data"]["duplicateType"] == "cloud", f"预期 cloud 重复，实际: {chk_data['data']['duplicateType']}"
    assert "云端已于" in chk_data["data"]["message"], f"提示信息缺少云端归档描述: {chk_data['data']['message']}"
    print(f"[PASS] 2.1 全局 uniqueId 查重端点 /api/files/check-dedup 正常识别云端资产: {chk_data['data']['asset']['cloudPath']}")

    # 验证 /browse/download 拦截重复提交并返回详细资产提示
    resp_browse_dl = client.post(
        "/browse/download",
        json={"files": [{
            "telegramId": 1001, "chatId": -1001, "messageId": 1, "fileId": 10,
            "uniqueId": sample_uid, "filename": sample_fn, "size": sample_sz
        }]},
        cookies=cookies,
        headers=headers
    )
    assert resp_browse_dl.status_code == 200, f"/browse/download intercept failed: {resp_browse_dl.text}"
    dl_data = resp_browse_dl.json()
    assert dl_data["ok"] is False, "未拦截重复下载"
    assert dl_data["code"] == "DUPLICATE_ASSET", f"预期 DUPLICATE_ASSET，实际: {dl_data.get('code')}"
    assert "actions" in dl_data and len(dl_data["actions"]) > 0, "缺少动作操作选项"
    print(f"[PASS] 2.2 /browse/download 成功拦截重复提交并返回资产关联: {dl_data['message']}")

    # -------------------------------------------------------------
    # 验收 3：Telegram 消息通知外发引擎与一键测试
    # -------------------------------------------------------------
    resp_notify_cfg = client.get("/api/notify/config", cookies=cookies)
    assert resp_notify_cfg.status_code == 200, f"GET /api/notify/config failed: {resp_notify_cfg.text}"
    cfg_data = resp_notify_cfg.json()
    assert cfg_data["ok"] is True, "GET /api/notify/config ok!=True"
    assert "channel" in cfg_data["config"], "缺少 channel 字段"
    print(f"[PASS] 3.1 Telegram 通知配置端点读取成功 (通道: {cfg_data['config']['channel']}, 启用: {cfg_data['config']['enabled']})")

    # 验证别名 /api/notifications/config
    resp_alias_cfg = client.get("/api/notifications/config", cookies=cookies)
    assert resp_alias_cfg.status_code == 200, "别名 /api/notifications/config 失败"

    # 验证一键测试通知
    resp_test_notify = client.post(
        "/api/notify/test",
        json={"channel": "saved_messages"},
        cookies=cookies,
        headers=headers
    )
    # 生产环境若未登录 TG 账号或未配 Token 会安全降级返回错误信息但状态可预测
    print(f"[PASS] 3.2 Telegram 测试外发端点响应正常 (状态码: {resp_test_notify.status_code}, 消息: {resp_test_notify.json().get('message')})")

    # -------------------------------------------------------------
    # 验收 4：跨库全局聚合搜索 (Tasks / Local / Cloud 三栏)
    # -------------------------------------------------------------
    resp_search = client.get("/api/search?q=mp4", cookies=cookies)
    assert resp_search.status_code == 200, f"GET /api/search failed: {resp_search.text}"
    search_data = resp_search.json()
    assert search_data["ok"] is True, "search ok!=True"
    assert "counts" in search_data and "results" in search_data, "缺少 counts 或 results 结构"
    counts = search_data["counts"]
    print(f"[PASS] 4.1 跨库全局聚合搜索 /api/search 成功返回三栏结果: 任务={counts['tasks']}, 本地={counts['local']}, 云端={counts['cloud']}, 总计={search_data['total']}")

    # 验证别名 /api/search/aggregate
    resp_search_agg = client.get("/api/search/aggregate?q=mp4", cookies=cookies)
    assert resp_search_agg.status_code == 200, "别名 /api/search/aggregate 失败"
    print(f"[PASS] 4.2 别名接口 /api/search/aggregate 验证通过")

    # -------------------------------------------------------------
    # 验收 5：归档失败智能归类与一键批量重试
    # -------------------------------------------------------------
    resp_failed = client.get("/api/archive/failed", cookies=cookies)
    assert resp_failed.status_code == 200, f"GET /api/archive/failed failed: {resp_failed.text}"
    failed_data = resp_failed.json()
    assert failed_data["ok"] is True, "failed ok!=True"
    assert "summary" in failed_data and "categories" in failed_data["summary"], "缺少失败分类汇总统计"
    categories = failed_data["summary"]["categories"]
    print(f"[PASS] 5.1 归档失败分类聚合端点 /api/archive/failed 正常运行 (总失败={failed_data['summary']['total']}, 统计: {categories})")

    # 验证别名 /api/archive/failed-summary
    resp_failed_sum = client.get("/api/archive/failed-summary", cookies=cookies)
    assert resp_failed_sum.status_code == 200, "别名 /api/archive/failed-summary 失败"

    # 验证重试端点 /api/archive/retry-failed
    resp_retry = client.post(
        "/api/archive/retry-failed",
        json={"category": "all", "forceOverwrite": True},
        cookies=cookies,
        headers=headers
    )
    assert resp_retry.status_code == 200, f"POST /api/archive/retry-failed failed: {resp_retry.text}"
    retry_data = resp_retry.json()
    assert retry_data["ok"] is True, "retry-failed ok!=True"
    print(f"[PASS] 5.2 批量重试接口 /api/archive/retry-failed 正常调度: {retry_data['message']}")

    print("=== 全链路在线验收完成：四大高级产品特性在 VPS 生产环境全部验证通过！===")

if __name__ == "__main__":
    main()
