# 发布流程：vps1 验证通过后才发 GitHub

> 规则来源：owner 于 2026-12-27 在 tgb小组 指定——「以后部署到 vps1 上测试成功再发布到 GitHub」。
> 验收口径由 @product-manager 补充（2026-12-27）：vps1 上「跑通」必须可判定、写进文档、带回滚方案。

## 一句话规则

**本地门禁 → 部署到 vps1 → 完成下面第 4 节的「vps1 验证」三项 → 全部通过后才 push 到 GitHub。**
任何一项没过，不 push；先回滚 vps1，再修。

## 0. 目标环境

- **vps1**：`<vps1-ip>`，SSH 端口 22，账号 `root`，使用本地 SSH 私钥登录（不用密码）。
- 服务：systemd 单元 `tg-bridge`（`scripts/pre_deploy.py` Stage 4 会部署并 `systemctl restart tg-bridge`）。

## 1. 本地门禁

```bash
python scripts/pre_deploy.py --skip-deploy   # 只跑 Stage 1-3（语法/用例/安全审计）
```

本地全绿才进入第 2 步。

## 2. 部署前登记（回滚点）

部署前把这两项写进当次发布记录（群里或提交说明都行）：

1. **本次要部署的 commit**：`git rev-parse --short HEAD`
2. **vps1 上当前运行的 commit（回滚点）/ 上一个可用 tag**：在 vps1 上 `git -C <部署目录> rev-parse --short HEAD` 或看上次发布记录

没有登记回滚点，不部署。

## 3. 部署到 vps1

```bash
python scripts/pre_deploy.py           # 完整流水线，Stage 4 调 .vps-conn/deploy.js 增量部署 + 重启服务
# 或已过本地门禁时只跑部署阶段：
python scripts/pre_deploy.py --only-stage 4
```

## 4. vps1 验证（三项全部通过才叫「验证通过」）

| # | 项目 | 通过标准 |
|---|------|----------|
| 1 | **用例门禁** | 在 vps1 上 `pytest -q` → **0 failed，9 skipped**（只允许 7 个 ffmpeg 依赖用例 + 2 个 POSIX 权限位用例被 skip；不允许新增 skip） |
| 2 | **服务与迁移自愈** | `systemctl is-active tg-bridge` 为 `active`；启动日志里 app-data 迁移无异常；旧安装的失效软链被自动重建（日志出现 `重建软链: <旧路径> -> <新路径>`），旧路径能正常打开 |
| 3 | **UI 冒烟** | 成功路径正常（浏览/任务/归档页面能出内容）；再故意制造一次失败：打开调试开关 `TGB_DEBUG_SIMULATE_ERROR=1` 后请求带 `?__simulate_error=1` → 返回 500，页面弹出「操作没成功」+ 状态对应的下一步文案（`X-Error-Message` 有值时用其解码后的值，含堆栈/路径/token 的内容被丢弃走兜底）；关掉开关后该参数被当作普通参数忽略 |

三项全过的结论要贴在发布记录里（附 commit 号 + 时间）。

## 5. 通过后才发布到 GitHub

- 前置条件：第 3 节部署完成且第 4 节三项全部通过。**没在 vps1 验证通过前，不 push / 不发布到 GitHub。**
- push 前确认本次要推的 commit 列表与第 2 节登记的 commit 一致。

## 6. 回滚方案

部署后任一验证项失败：

1. 把 vps1 退到第 2 节登记的**回滚点 commit / 上一个可用 tag**，重启服务（`systemctl restart tg-bridge`），确认首页可访问、健康检查恢复；
2. 回滚只针对 vps1 运行态，本地工作区不回滚（继续修）；
3. GitHub 还没推，所以远端不受影响；
4. 部署前生成的 `app-pre-*.tar.gz` 备份由 backup_service 轮转保留最新一份，可作恢复依据；
5. 修完后在本地重新跑第 1 节门禁，再从第 2 节重来（重新登记回滚点）。
6. 是否重试在发布记录里写一句：失败原因 + 下一步（修复后重试 / 放弃本次发布）。

## 7. P0b 观察窗口

每批 Tier A 日志改动在 vps1 部署后**跑满一天**，观察日志噪音（新增日志是否刷屏、debug 是否限流生效、有没有新异常暴露），再开下一批。
