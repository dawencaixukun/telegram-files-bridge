# 初始化引导页（gtask_aa38a05a56）规格 · 2026-12-28

## 做什么
首次初始化把「用户要自己找设置」的三件事挪到引导里，选完部署形态后一次走完：
部署形态（/init 第一问）→ Telegram 后端（必填）→ 网盘 OpenList（可跳过）→ 完成进首页。

## 流程
1. **/init（第一段，已有）**：管理员账号 + 部署形态两张大卡（VPS 服务器版 / NAS 本地版）+ 选 NAS 追问「本地数据目录」。落库：.ui_config.json 的 deployment_mode / nas_data_dir。
2. **/onboarding（第二段，本页）**：/init 成功、或登录时还没走完引导 → 303 到本页。
   - ① 确认部署形态：只读展示（NAS 本地版 / VPS 服务器版 + NAS 数据目录），并说明可随时在「设置 → 存储 → 存储模式」切换
   - ② TG 后端（必填）：API ID / API Hash → POST /api/backend/kurigram/credentials（已有保存接口）；按钮「去登录 Telegram 账号 →」跳 /tg-login
   - ③ 网盘归档 OpenList（可选，可跳过）：地址 / 用户名 / 密码 → POST /openlist/login；「跳过，之后在设置里配置」只收起表单、不报错
   - 底部「完成，进入首页」→ POST /onboarding/complete → 写 onboarding_done=true → 跳 /
3. 之后登录（POST /login）：onboarding_done 为真直达 /；为假先去 /onboarding（老安装补走一次，完成或跳过都算走完）。
4. 已配置过的项（api 凭据已存、_OPENLIST 有 baseUrl/username）显示「已配置」徽标，只补缺的项即可。

## 随部署形态裁剪（读同一个 deployment_mode）
- 默认 UI：nas → 导航/首屏按 NAS 版（本地文件在前、云端归档降为可选网盘备份）；vps → 现状不变。
- 云端预热/后台扫描：NAS 形态跳过（bridge_server.py，a63d048）。
- 体检项：owner 2026-12-28 12:11 已砍掉一键体检，本条不再需要裁剪。

## 状态与接口
| 项 | 位置 |
|---|---|
| onboarding_done（bool） | core/state.py：_UI_CONFIG 第 4 个键，随 .ui_config.json 落盘；onboarding_done() / set_onboarding_done() |
| GET /onboarding | routers/auth.py：渲染 templates/onboarding.html |
| POST /onboarding/complete | routers/auth.py：写 onboarding_done=true，返回 {ok:true}（走 CSRF 双提交） |
| 模板 | templates/onboarding.html（独立 head，同 login.html） |
| 测试 | tests/test_onboarding.py（状态/渲染/路由 3 组）、tests/test_ui_config.py（字典断言补 onboarding_done） |

## 验收口径（evaluator 手点）
1. 全新部署首次访问 → /init 选 NAS → 填管理员 → 自动进 /onboarding，顶部徽标显示「NAS 本地版」+ 本地数据目录
2. 填 api_id/api_hash 保存 → 徽标变「已配置」；点「去登录 Telegram 账号 →」能开 /tg-login
3. 网盘点「跳过」→ 表单收起不报错；点「完成，进入首页」→ 进首页；再登录不再出现 /onboarding
4. 选 VPS 走一遍同上，/init 选 VPS → 默认界面仍是现有 VPS 版
5. 未配置网盘的 NAS 首页无 500/报错（未配网盘是正常态）
