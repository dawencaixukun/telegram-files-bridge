# 发布流程：vps1 验证通过后才发 GitHub

> 规则来源：owner 于 2026-12-27 在 tgb小组 指定——「以后部署到 vps1 上测试成功再发布到 GitHub」。
> 定稿口径（2026-12-27）：@product-manager 定验收文本，@planner 补按平台区分的 skip 口径，@designer 提供第三项 UI 快检清单。

## 一句话规则

**本地 commit → 部署 vps1 → vps1 验证三项全部通过 → 才允许 push 到 GitHub。**
任何一项没过，不 push；先回滚 vps1，再修。

## 0. 目标环境

- **vps1**：`<vps1-ip>`，SSH 端口 22，账号 `root`，使用本地 SSH 私钥登录（不用密码）。
- 服务：systemd 单元 `tg-bridge`（`scripts/pre_deploy.py` Stage 4 会部署并 `systemctl restart tg-bridge`）。

## 1. 本地门禁与本地 commit

```bash
python scripts/pre_deploy.py --skip-deploy   # 只跑 Stage 1-3（语法/用例/安全审计）
git rev-parse --short HEAD                   # 记下本次要部署的 commit
```

本地全绿、commit 已落地，才进入第 2 步。

## 2. 部署前登记（回滚点）

部署前把这两项写进当次发布记录（群里或提交说明都行）：

1. **本次要部署的 commit**：`git rev-parse --short HEAD`
2. **vps1 上当前运行的 commit（回滚点）/ 上一个可用 tag**

没有登记回滚点，不部署。

## 3. 部署到 vps1

```bash
python scripts/pre_deploy.py           # 完整流水线，Stage 4 调 .vps-conn/deploy.js 增量部署 + 重启服务
# 或已过本地门禁时只跑部署阶段：
python scripts/pre_deploy.py --only-stage 4
```

## 4. vps1 验证（三项全过才叫「验证通过」，缺一不算）

| # | 项目 | 通过标准 |
|---|------|----------|
| 1 | **用例门禁** | `pytest -q` **0 failed**；skip 只允许出现在定版白名单内（7 个 ffmpeg 依赖用例 + 2 个 POSIX 权限位用例），**只看有没有白名单外的 skip，不锁定具体个数**：Windows 本地 = 9 skipped；vps1 是 Linux，装了 ffmpeg 时两个条件都不成立，预期 0 skipped（0–2 都合法，看权限/环境），没装 ffmpeg 才会出现 7 个 |
| 2 | **服务与迁移自愈** | `systemctl is-active tg-bridge` 为 `active`；启动日志里 app-data 迁移无异常；旧安装的失效软链被自动重建（日志出现 `重建软链: <旧路径> -> <新路径>`），旧路径能正常打开。**验证会动 vps 上真实的 `state/`，跑前先把 app-data 备份一份** |
| 3 | **UI 冒烟**（见下方清单，手点约 3 分钟） | 成功路径正常 + 一次故意失败的 toast 正确 + 绝不出现状态码/路径/堆栈/file_id |

### 第三项 · UI 快速验收入口（Designer 清单）

1. **成功路径**：任选一个 htmx 操作（归档提交 / 刷新任务列表），数据正常刷新、面板正常、没有误弹 toast、加载指示器正常消失。
2. **故意失败**：只在 vps1 上临时开 `TGB_DEBUG_SIMULATE_ERROR=1` 并重启服务，点一次带 `?__simulate_error=1` 的请求 → 弹出「操作没成功」+ 副标题（状态对应文案或 `X-Error-Message` 解码值），3 秒内重复点不叠条；**验完立刻关掉这个环境变量**，别留在线上。
3. **网络断**（有 devtools 就顺手）：切 offline 触发一次请求 → 副标题是「网络连接中断，检查后重试」。
4. **绝不能出现**：状态码、绝对路径、堆栈、`file_id`。看到任意一条就算不过。

三项全过的结论要贴在发布记录里（附 commit 号 + 时间）。

## 5. 通过后才发布到 GitHub

- 前置条件：第 4 节三项全部通过。**没在 vps1 验证通过前，不 push / 不发布到 GitHub。**
- push 前确认本次要推的 commit 列表与第 2 节登记的 commit 一致。

## 6. 回滚方案

部署后任一验证项失败：

1. 把 vps1 退到第 2 节登记的**回滚点 commit / 上一个可用 tag**，重启服务（`systemctl restart tg-bridge`），确认首页可访问、健康检查恢复；
2. 回滚只针对 vps1 运行态，本地工作区不回滚（继续修）；
3. GitHub 还没推，所以远端不受影响；
4. 部署前生成的 `app-pre-*.tar.gz` 备份由 backup_service 轮转保留最新一份，可作恢复依据；
5. 修完后在本地重新跑第 1 节门禁，再从第 2 节重来（重新登记回滚点）；
6. 是否重试在发布记录里写一句：失败原因 + 下一步（修复后重试 / 放弃本次发布）。

## 7. P0b 观察窗口

每批 Tier A 日志改动在 vps1 部署后**跑满一天**，观察日志噪音（新增日志是否刷屏、debug 是否限流生效、有没有新异常暴露），再开下一批。
