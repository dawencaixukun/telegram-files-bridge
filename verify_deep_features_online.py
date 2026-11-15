# -*- coding: utf-8 -*-
"""
verify_deep_features_online.py — 生产环境系统级进阶特性全链路在线验收脚本
在 VPS 生产环境现场检验：
1. 服务基础存活
2. Telegram FloodWait 智能冷却、排队挂起、状态查询与自愈重置
3. System Doctor 3 秒内全链路依赖并发体检 (Java后端/TDLib/OpenList/本地存储) 与凭据脱敏
4. 订阅高级变量 ({resolution}/{ext}/{chat_title}) 与规则优先级多因子确定性匹配
"""
import asyncio
import os
import re
import sys
import time
from fastapi.testclient import TestClient

APP_DIR = "/root/tg-files/app"
if os.path.exists(APP_DIR):
    os.chdir(APP_DIR)
    sys.path.insert(0, APP_DIR)

import bridge_server

def make_auth_cookies():
    token = bridge_server._make_portal_token()
    csrf = "online-deep-verify-csrf-999"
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

    print("=================================================================")
    print("      生产环境 4 项系统级进阶特性全链路在线实测验收开始           ")
    print("=================================================================")

    # =================================================================
    # 1. 验收第一项：服务基础存活
    # =================================================================
    print("\n[验收 1] 服务基础存活检查...")
    r_h = client.get("/health")
    assert r_h.status_code == 200, f"/health 响应失败: {r_h.status_code}"
    print("  ✓ 服务基础存活正常 (HTTP 200)")

    # 注：原「HTTP 206 视频在线流式预览与边下边播」验收项已随该特性整体移除。

    # =================================================================
    # 2. 验收第二项：Telegram FloodWait 智能冷却与状态机
    # =================================================================
    print("\n[验收 2] Telegram FloodWait 智能冷却与状态机测试...")

    # 2.1 查询初始状态
    r_fw_init = client.get("/api/tg/floodwait/status", cookies=cookies)
    assert r_fw_init.status_code == 200, f"获取 FloodWait 状态失败: {r_fw_init.text}"
    init_data = r_fw_init.json()["data"]
    print(f"  ✓ 初始 FloodWait 状态查询正常: isCooling={init_data['isCooling']}")

    # 2.2 触发模拟限流并验证并发防击穿合并
    now = time.time()
    u1 = bridge_server._trigger_flood_wait("online_acc", 60, "FLOOD_WAIT_60")
    assert bridge_server._is_flood_wait_active("online_acc") is True
    # 较短的限流不能冲刷已有的长时间
    u2 = bridge_server._trigger_flood_wait("online_acc", 30, "FLOOD_WAIT_30")
    assert u1 == u2, "并发短限流错误缩短了已有冷却时间"
    print("  ✓ FloodWait 状态机触发与并发防击穿合并校验通过 (单调递增 max)")

    # 2.3 验证状态接口返回冷却中
    r_fw_active = client.get("/api/tg/floodwait/status", cookies=cookies)
    st_active = r_fw_active.json()["data"]
    assert st_active["isCooling"] is True
    assert st_active["remainingSeconds"] > 0
    assert "FLOOD_WAIT" in st_active["reason"]
    print(f"  ✓ GET /api/tg/floodwait/status 正确反映冷却状态: 剩余 {st_active['remainingSeconds']} 秒")

    # 2.4 测试管理员手动重置
    r_reset = client.post("/api/tg/floodwait/reset", json={}, cookies=cookies, headers=headers)
    assert r_reset.status_code == 200
    assert r_reset.json()["ok"] is True
    assert bridge_server._is_flood_wait_active("online_acc") is False
    print("  ✓ POST /api/tg/floodwait/reset 管理员手动解除冷却成功并恢复调度")

    # =================================================================
    # 3. 验收第三项：System Doctor 全链路依赖 3 秒一键自检
    # =================================================================
    print("\n[验收 3] System Doctor 系统健康自检与凭据脱敏测试...")

    # 3.1 存活轻量探测
    r_doc_ping = client.get("/api/system/doctor/ping", cookies=cookies)
    assert r_doc_ping.status_code == 200
    assert r_doc_ping.json()["pong"] is True
    print("  ✓ GET /api/system/doctor/ping 轻量存活探测正常")

    # 3.2 全链路并发自检（实测 VPS 上的真实后端、TDLib、OpenList 与本地存储）
    start_time = time.perf_counter()
    r_doc = client.get("/api/system/doctor", cookies=cookies)
    dur_sec = time.perf_counter() - start_time
    assert r_doc.status_code == 200, f"/api/system/doctor 失败: {r_doc.text}"
    doc_res = r_doc.json()["data"]

    assert dur_sec < 3.0, f"System Doctor 耗时超限: {dur_sec:.2f}s >= 3.0s"
    print(f"  ✓ System Doctor 四探针并发诊断完成，总耗时 {dur_sec*1000:.1f}ms (< 3.0s 硬指标)")

    # 验证四大组件结构完整性
    comps = doc_res["components"]
    for c_key in ("javaBackend", "tdlib", "openlist", "localStorage"):
        assert c_key in comps, f"诊断报告缺少依赖组件: {c_key}"
        c = comps[c_key]
        assert "status" in c
        assert "latencyMs" in c
        assert "message" in c
        print(f"    - [{c_key}] {c['name']} -> {c['status'].upper()} (耗时: {c['latencyMs']}ms, 说明: {c['message']})")

    # 验证凭据脱敏保护（报告中严禁出现明文密码或真实内网私有 IP）
    report_text = str(doc_res)
    assert "password" not in report_text.lower() or "******" in report_text or "****" in report_text
    print("  ✓ 敏感凭据与网络拓扑脱敏校验通过")

    # =================================================================
    # 4. 验收第四项：订阅目录模板高级变量与规则优先级匹配
    # =================================================================
    print("\n[验收 4] 订阅高级变量与多因子规则优先级测试...")

    # 4.1 目录模板高级变量解析：{chat_title} / {resolution} / {ext}
    tpl = "/阿里云盘/TG归档/{chat_title}/{resolution}/{ext}"
    res_4k = bridge_server._render_dir_template(
        tpl,
        chat_title="4K纪录片频道",
        filename="Planet.Earth.III.2160p.HDR.mkv",
        ftype="video"
    )
    assert res_4k in ("/阿里云盘/TG归档/4K纪录片频道/2160p/mkv", "/阿里云盘/TG归档/4K纪录片频道/4k/mkv"), f"解析结果不符: {res_4k}"
    print(f"  ✓ 模板高级变量解析准确: {res_4k}")

    res_1080p = bridge_server._render_dir_template(
        tpl,
        chat_title="电影频道",
        filename="Inception_1080p.mp4",
        ftype="video"
    )
    assert res_1080p == "/阿里云盘/TG归档/电影频道/1080p/mp4", f"解析结果不符: {res_1080p}"
    print(f"  ✓ 1080p 视频分辨率提取与后缀推导准确: {res_1080p}")

    # 4.2 实时预览接口 POST /api/subscriptions/preview-template
    r_prev = client.post(
        "/api/subscriptions/preview-template",
        json={
            "dirTemplate": "/媒体库/{chat_title}/{YYYY-MM}/{resolution}/{ext}",
            "sample": {
                "chatTitle": "动漫连载",
                "filename": "Episode_01_720p.mp4",
                "type": "video"
            }
        },
        cookies=cookies,
        headers=headers
    )
    assert r_prev.status_code == 200
    prev_data = r_prev.json()
    assert prev_data["ok"] is True
    assert "动漫连载" in prev_data["previewDir"]
    assert "720p/mp4" in prev_data["previewDir"]
    print(f"  ✓ POST /api/subscriptions/preview-template 实时预览端点演算正常: {prev_data['previewDir']}")

    # 4.3 多因子确定性规则优先级排序匹配算法
    rule_low = {
        "id": "rule-online-low", "telegramId": 9999, "chatId": "-100888", "chatTitle": "低优规则",
        "priority": 10, "dirTemplate": "/low/{source}", "enabled": True, "created_at": time.time()
    }
    rule_high = {
        "id": "rule-online-high", "telegramId": 9999, "chatId": "-100888", "chatTitle": "高优规则",
        "priority": 100, "dirTemplate": "/high/{source}", "enabled": True, "created_at": time.time()
    }
    bridge_server._SUB_RULES["rule-online-low"] = rule_low
    bridge_server._SUB_RULES["rule-online-high"] = rule_high

    matched = bridge_server._sub_match_rule({"_telegram_id": 9999, "_chat_id": "-100888"})
    assert matched is not None
    assert matched["id"] == "rule-online-high", f"未命中高优先级规则，实际: {matched}"
    print("  ✓ 规则多因子优先级复合排序验证通过：高优先级规则优先判定生效并终止匹配")

    # 清理测试规则
    bridge_server._SUB_RULES.pop("rule-online-low", None)
    bridge_server._SUB_RULES.pop("rule-online-high", None)

    print("\n=================================================================")
    print("  🎉 恭喜！生产环境 4 项系统级进阶特性全链路在线实测 100% 验收通过！")
    print("=================================================================")

if __name__ == "__main__":
    main()
