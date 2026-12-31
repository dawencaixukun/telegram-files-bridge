# 阶段B 前端减码 · UI 不回归审计清单（designer）

- 日期：2027-01-01 ｜ 任务：`gtask_6539944714` ｜ 依据：阶段A 审计
  `docs/quality-audit-2027-01-01.md`（9875bf8）、`docs/bug-hunt-2027-01-01.md`
- 范围：阶段B 合并/去重 CSS、模板死样式、JS 重复实现（DirPicker/toast/fmtBytes/esc）时，
  逐页保证视觉与交互不回归。本清单只出标准+勾选，不改代码；developer 改、evaluator 勾。
- 硬底线：功能一个不少；任何「合并」导致的走样按回归处理（§7 定义），不以「差不多」放行。

## 0. 合并口径（本清单的核心，先读）

1. **按 token 合并，不按类名合并。** 同名类在不同页/不同层行为不同是常态（实测见 §2.3）。
   允许合并的只有：选择器+规则体**逐字相同**、且加载层级关系不变的规则。
   规则体只要差一个属性（如 `.btn` 在 skin 浅色多一行背景），就不是重复，是覆盖，不得合并。
2. **加载顺序不可变**：`tokens.css → main.css → skin.css → 页内 <style>`（`base.html`、
   `login.html`、`onboarding.html` 均为此序）。去重时删**靠前那份**完全相同的规则、
   留靠后那份；禁止把页内样式上移进 main.css（会扩大作用域、改变特异性）。
3. **skin.css 是覆盖层不是主题副本**：实测与 main.css 同名选择器 245 组中，仅 22 组
   规则体逐字相同（审计口径 26 组，含组合选择器拆分差异），其余 223 组是**有意覆盖**
   （如浅色 `.btn{背景:#FFFFFF}`、`.pill.*` 浅色配色）。覆盖层只许删逐字相同的部分。
4. **浅色值不许顺手 token 化**：`[data-theme="light"]` 硬编码色值散落在 tokens/main/skin
   与 browse、library_local、rename、submit、tasks 页内。改 token 时浅色映射必须原值保留，
   否则浅色走样（见 §5-C）。
5. **断点不统一，不许「统一化」**：全仓断点 400/480/520/560/640/720/760/767/860/900/
   960/1080/1100/1199/1220/1279 混用是现状。阶段B 不做断点归一；回归截图须卡在各页
   **自有断点 ±1px** 两侧（见 §5-D）。
6. JS 去重同理：合并的是实现，不是行为。DirPicker 两页（login/settings）DOM 容器、
   回调名、卡片/列表呈现须逐页保留（见 §4-B4）。

## 1. 改前基线（2027-01-01 实测，HEAD 3bab5d9 + 阶段A 后）

### 1.1 文件体量

| 文件 | 行数 | 页内 `<style>` | 页内 `<script>` |
|---|---:|---:|---:|
| `static/js/app.js` | 4,957 | — | — |
| `static/css/main.css` | 4,153 | — | — |
| `static/css/skin.css` | 1,278 | — | — |
| `static/css/tokens.css` | 206（token ~190 处） | — | — |
| `templates/settings.html` | 2,904 | 241 | 1,152 |
| `templates/browse.html` | 2,129 | 204 | 1,696 |
| `templates/library_cloud.html` | 1,327 | 151 | 849 |
| `templates/submit.html` | 1,307 | 198 | 638 |
| `templates/library_local.html` | 853 | 307 | 246 |
| `templates/rename.html` | 770 | 131 | 481 |
| `templates/account.html` | 707 | 28 | 361 |
| `templates/login.html` | 615 | 0 | 425 |
| `templates/tasks.html` | 578 | 166 | 171 |
| `templates/logs.html` | 460 | 36 | 230 |
| `templates/dashboard.html` | 420 | 30 | 147 |
| `templates/base.html` | 397 | 0 | 112 |
| `templates/tg_login.html` | 378 | 0 | 226 |
| `templates/subscriptions.html` | 272 | 0 | 110 |
| `templates/onboarding.html` | 246 | 13 | 96 |
| `templates/task_detail.html` | 90 | 0 | 13 |

无页内样式页（login/subscriptions/task_detail/tg_login/base）全部走三层 CSS，
一次全局改动影响全部页面——§5-A 全局勾选对无页内样式页尤其要逐页过。

### 1.2 主题机制（截图须覆盖的两个状态）

- 默认深色；浅色靠 `<html data-theme="light">`（`base.html` 内联脚本 + `localStorage
  tg-archive-theme`），切换按钮 `#themeBtn`，切换走 View Transition 或 `.theme-anim` 淡变。
- 浅色 token 定义在 `tokens.css:137` 与 `main.css:3968` 双处；浅色规则另见 skin.css
  约 25 处。**深浅两套都要截，不能只截深色。**

### 1.3 同名类冲突实测（「不许按类名合并」的证据）

- `main.css ∩ skin.css`：同名异体 223 组（有意覆盖，禁碰）；逐字相同仅 22 组
  （如 `::-webkit-scrollbar`、`.btn:active`、`.switch input`、`.nav-item:hover`）——
  只有这批可删靠前份。审计称 26 组，差异在组合选择器拆分，合并以「逐字相同」复核为准。
- 页内 `<style>` 与 main/skin 同名：browse 21 个（`.browse-layout/.browse-side/
  .chat-item/.lk-*` 等）、rename 10 个（`.rn-config-head/.rn-collapse/.rn-dir-*`）、
  library_local 4 个（`.local-view-seg/.disk-card`）、settings 1 个（`.settings-wrap`
  且其下大量 `.settings-wrap .set-*` 作用域覆盖）、logs 1 个（`.log-list .lrow`）。
  这些页内规则是**本页覆盖**，删了即走样，逐条保留。
- 每页自有 pill/chip 变体：`.fpill` 在 dashboard/library_cloud/logs 各一份页内定义；
  `.chip` 在 rename 有 `a.chip` 专属写法；`.seg` 在 rename、`.pill-group .seg`、
  library_local `.local-view-seg` 各不相同 —— 同款不同版正是现状，阶段B 不得借
  去重之名把它们合并成一个版本。**外观以改前截图为准，不以「统一更好看」为准。**
- 硬编码色值（页内样式）：library_local 70、rename 37、browse 31、submit 19、
  tasks 17、library_cloud 13 处 —— 多数成对出现在浅色块里，token 化时须双主题同值。

### 1.4 各页自有断点（窄屏回归点）

browse 1199/1200、640｜library_cloud 720、560、760｜library_local 900、640｜
settings 1100、767（+hover:none）｜submit 1080、520｜tasks 960、640｜
rename 767｜account/logs 760｜全局 400/480/640/767/860/900/960/1199。

## 2. 阶段B 变更面清单（developer 动工前逐项对表）

| # | 变更 | 允许范围 | 本清单对应勾选 |
|---|---|---|---|
| B1 | CSS 删同名同体重复（审计 P1，约 100 行级） | 仅 §1.3 的 22 组逐字相同，删靠前份、留 skin 份 | §5-A、§5-C |
| B2 | 页内死样式清理 | 仅全仓无引用且改前截图无对应元素的选择器 | §5-B 对应页 |
| B3 | JS 去重 `toast/fmtBytes/esc`（各 3 处） | 单一实现进 app.js，3 处调用点行为/文案/时长不变 | §5-F、§5-A10 |
| B4 | DirPicker 抽共享（login/settings 各一套） | 抽实现不抽 DOM：两页容器 id、回调、卡片呈现原样 | §5-B login/settings |
| B5 | 未用导入/死代码（Python） | 无 UI 影响，但须全量 pytest 兜底（审计 §3.4 白名单） | §3 |

不在阶段B 范围（发现请报备、不要顺手做）：断点归一、pill/chip 视觉统一、skin 分层
重构、`app.js` 拆文件（审计 P2）。

## 3. 改前动作（developer，未做完不许开删）

- [ ] **基线截图**：按 §6 命名规则，对 §5-B 每页拍深/浅 × 桌面/窄屏基线图，存
      `docs/reports/ui-baseline-2027-01-01/`，文件名与 §6 一致。
- [ ] **同体重复复核表**：B1 每组给出「选择器 / main 行 / skin 行 / 是否逐字相同」，
      逐字不相同的一律从删除名单划掉（审计 26 组里凑不齐逐字的就近删减，不硬凑数）。
- [ ] **死样式举证**：B2 每条给出全仓 grep 无引用证据（含 partials/extension）；
      动态 class（JS 拼装、`themechange`、状态类如 `.active/.show/.is-err`）一律保留。
- [ ] 基线图与 `3bab5d9` 时点对齐注明（§12 去重后的 settings/rename 不得用更早截图比对）。

## 4. 使用方式

evaluator 按 §5 逐项勾：桌面宽 1440、窄屏取该页断点下值（§1.4，无页内断点的页用 640）；
每项判定只有三档 —— ✅ 与基线一致 / ⚠️ 有意变更（须在图注写明改了什么、谁批的）/
❌ 回归（走样对象+基线图名）。深色基线（默认）全勾、浅色全勾后才算该页通过。

## 5. 勾选清单

### A. 全局外壳（base.html + 三层 CSS，16 页共用，勾一次但每页抽查）

- [ ] A1 侧边栏：品牌/logo/版本、导航分组与当前项高亮（`.nav-item.active` 左条+底色）、
      会话状态点 `.dot.ok/.warn/.err/.none` 四态色不变
- [ ] A2 顶栏：页标题/副标题、搜索框、通知下拉（`.dd-item:hover` 底色）、主题按钮图标
      深浅切换正确（moon/sun）、切换动画无整页白闪/错位
- [ ] A3 按钮体系：`.btn` 默认/primary/amber/danger、`:active`、`:disabled`、图标钮
      `.icon-btn(.xs)` —— B1 删除组在此（`.btn:active` 留 skin 份后按下态不变）
- [ ] A4 表单控件：`.input/.select/.textarea` 默认/hover/focus/占位符、`.switch` 开关
      拨动与焦点环（`.switch input:focus-visible + .track` 不可丢）、复选框 `.check`
      阴影/圆角沿用 token（`--radius-*` 不变样）
- [ ] A5 卡片/徽章：`.card` 圆角、边框、阴影（深色玻璃影 vs 浅色轻影两套都对）、
      `.badge.ok/.accent/.danger` 浅色字色（skin/main 浅色规则未被误删，B1 高发区）
- [ ] A6 pill 状态色全谱：download/downloaded/verify（蓝）、upload/warn/paused（黄）、
      archived/ok/done（绿）、err/failed/isolated（红）四组深浅两套色值与改前一致
- [ ] A7 滚动条：`::-webkit-scrollbar` 宽/色（B1 删除组，留一份后外观须不变）
- [ ] A8 弹窗层：modal 遮罩深/浅色、圆角、阴影、关闭钮位置；下拉/抽屉层级不被
      toast 误盖（z 序与基线一致）
- [ ] A9 侧边栏窄屏：≤767 抽屉形态、遮罩、burger 按钮；≤1199/900 既有折叠点不漂移
- [ ] A10 toast：位置、图标、自动消失时长、类型色（B3 合并后三处调用点逐一触发验证）
- [ ] A11 骨架/空态/加载：skeleton 闪烁、empty 图标与文案间距不走样
- [ ] A12 减少动态偏好：`prefers-reduced-motion` 下动画降级仍生效（main/skin 各一处别误删）

### B. 逐页关键组件（只列各页独有/高风险项；A 组在每页抽查默认/hover/disabled 三态）

- [ ] **dashboard**：KPI 卡 `.kpi-dual` 双列标签（含 B1 删除组 `.kpi-dual .k-dual-*`）、
      速度图图例 `.speed-legend`、闲置徽标 `.idle-badge` 显示/隐藏、任务筛选 `.fpill`
      与表格行 hover、文件单元格截断
- [ ] **browse**：左侧聊天列表 `.chat-item.active`（含浅色 `#0369A1` 块）、筛选栏
      `.browse-filterbar/.type-chip`、缩略图网格、批量条（浅色白底阴影块）、
      链接弹窗 `.lk-*`、管理遮罩 `.manage-tag` 浅色；1199 断点侧栏收起为切换钮、
      1200 以上常驻，两侧各截一图
- [ ] **library_cloud**：工具栏（盘选择/搜索/排序/视图切换 `.cloud-view-btn`）、
      格式 pills `.cloud-fmt-pills .fpill`、卡片网格列宽（skin `auto-fill minmax(300px,1fr)`
      不许页内再覆盖）、搜索高亮 `<mark>` 样式（与 bug-hunt 高亮错位项联动复核）、
      分组/加载更多；720/560/760 三断点
- [ ] **library_local**：存储卡大数字 `.local-storage-*`、分布条 `.local-dist-bar/seg`
      三段色（含浅色整组渐变 `#1D4ED8/#7C3AED/#0E7490`，本页硬编码最多，原样保留）、
      扩展名 chip 浅色、`.local-view-seg`、`.disk-card`（页内覆盖项保留）；900/640
- [ ] **submit**：主卡标题区 `.sl-hero/.sl-head`、行编辑器 `.sl-editor:focus-within`
      边框高亮、工具栏按钮、浅色 `.sl-input` 透明边；1080/520 两断点单列变一列
- [ ] **tasks**：统计卡四色数字 `.stat-card.blue/gray/green/red .s-value`（页内定义，
      别被全局 stat-card 合并吞掉）、筛选 tabs `.tasks-tabs` + 计数徽标、任务行状态
      pill、行内操作钮 `.task-act` 浅色白底/hover 灰、表格横滚；960/640
- [ ] **task_detail**：仅全局组件（A 组全量勾）、无页内样式不等于无风险
- [ ] **rename**：处理流程/模式行 `.rn-mode-row .chip`（含 `a.chip` 链接态）、
      `.rn-seg` 分段、冲突行 `.rn-row.conflict` 红底（浅色 `#FEF2F2`）、差异色
      `.diff-old/.rn-new-input` 深浅两套、错误文案 `.rn-err`、摘要条 `.rn-summary`、
      撤销按钮 `#rn-undo-btn` 防误触隔离区（复核 224d862 不回归）、目录弹窗 `.rn-dir-*`、
      折叠头 `.rn-collapse` 图标旋转；767 单列
- [ ] **settings**：左导航 `.set-nav-item.active` + chevron、分组卡头、行内开关、
      命名规格卡全套（状态 pill、`#ns-*` 模板行、添加/删除行、格式提示、`hover:none`
      时删除钮常显）、页-actions 按钮组 `.page-actions .btn`；1100/767 两断点 ——
      本页 241 行页内样式多为 `.settings-wrap` 作用域覆盖，B2 清理时整段保留优先
- [ ] **account**：图例 `.acc-chart-legend`、健康卡 `.health-card .h-pill`、健康表
      行末分隔、节点名/消息/修复提示三列截断；760 断点
- [ ] **logs**：日志区深色块在浅色主题下仍为深底（skin 浅色例外规则 `.log-list`
      不许删）、级别 pills `.log-level-pills` warn/error 激活色、搜索框清除钮、
      实时滚动区高度；760 断点
- [ ] **subscriptions**：只用全局组件；订阅表空态、开关列对齐
- [ ] **login**：卡片居中、字段间距、DirPicker 弹窗内盘卡片/面包屑/新建目录表单
      （B4 高发区，两页抽同一目录对比外观）、按钮加载态
- [ ] **tg_login**：验证码/二维码区布局、卡片留白、错误提示位
- [ ] **onboarding**：步骤头 `.ob-num.ok` 完成态、描述 code 样式、底部动作区
- [ ] **partials 抽查**：云端卡片组、本地文件组、任务行模板在对应页注入后外观与
      基线一致（动态片段区尤其防 B2 误杀）

### C. 深浅双主题（每页各一轮，不与 B 合并勾）

- [ ] C1 浅色背景非纯白刺眼（bg-canvas 系）、卡片白底+弱阴影、边框可见
- [ ] C2 浅色输入框白底无阴影（main+skin 双处浅色 .input 规则齐全）
- [ ] C3 浅色 pill 四组色（A6）、badge ok 字色、switch 轨色
- [ ] C4 浅色页内例外块逐页在册：browse 4 处、library_local 8 处、rename 8 处、
      submit 1 处、tasks 4 处 —— 基线截图齐全且改后一致
- [ ] C5 浅色侧边栏品牌版本字、导航激活态蓝字（skin 浅色块，未丢）
- [ ] C6 主题切换往返（深→浅→深）无残影、无长白屏、刷新后保持存档主题

### D. 窄屏与断点（各页在自有断点上下双截，见 1.4）

- [ ] D1 无横向滚动溢出（表格/工具栏/长文件名三高发区）
- [ ] D2 工具栏折行后按钮不挤压截断；筛选 pills 可横滑或折行（与基线同形态）
- [ ] D3 弹窗在小屏居中不超宽；抽屉全高不露边
- [ ] D4 触控目标不小于基线（删样式勿顺带删 padding）；hover:none 处删除钮常显
- [ ] D5 480/400 全局小断点仍生效（大数字卡单列、mode-cards 单列）

### E. 状态与动效

- [ ] E1 hover/active/disabled 四态在 .btn/.nav-item/.card-link/chip 上与基线一致
      （B1 的 .btn:active、.nav-item:hover、.seg hover 正在此列）
- [ ] E2 loading 转圈/骨架不跳动布局；disabled 置灰+不可点
- [ ] E3 空态、错误态、离线/无数据插图与文案不丢
- [ ] E4 展开/折叠动画方向与时长（.rn-collapse、抽屉、弹窗进入）与基线同

### F. 交互回归（JS 去重须实际点一遍）

- [ ] F1 DirPicker：login 与 settings 两页各走进目录→面包屑回退→新建目录→选定回填
      全路径，呈现与基线一致（含卡片选中态）
- [ ] F2 toast 三个旧调用点（app.js 全局、onboarding、tasks）各触发一次，样式/时长一致
- [ ] F3 esc/fmtBytes 结果：含特殊字符文件名转义显示正常、大小数字单位格式不变
- [ ] F4 主题按钮、通知下拉、用户菜单、移动端 burger 全部可正常开合（app.js 改动面）
- [ ] F5 归档/提交弹窗打开路径、目录弹窗焦点与 Esc 关闭不回归

## 6. 截图证据协议（evaluator 照此收图/对图）

- 目录：基线 docs/reports/ui-baseline-2027-01-01/，改后 docs/reports/ui-after-2027-01-01/
- 命名：`page_theme_width_state.png`，例 `settings_light_760_default.png`、
  `browse_dark_1199_sidecollapsed.png`；无特殊状态用 default
- 最小集：每页 深1440 + 浅1440 + 深(页断点下) 三张必备；多断点页加断点上侧一张；
  有弹窗/抽屉/DirPicker 的状态各加一张
- 对图方法：同名文件叠比，差异处标注组件名回填 §5 对应勾选号；纯抗锯齿噪声不计
- 同批基线与改后须同一浏览器/缩放（100%）

## 7. 回归判定（什么算走样、什么不算）

算回归（打回）：颜色/阴影/圆角与基线肉眼可辨差异；组件合并后多页串味；
浅色某块沿用深色值；窄屏溢出/挤压；状态类样式丢失；层级变化导致遮挡。
不许以「统一化更好」为由标记 ⚠️——阶段B 范围外的一律打回。

不算回归（须图注备案+对图证据）：逐字相同规则删除后像素级一致；
CSS 体积/hash 变化本身；无可见影响的规则移动。

## 8. 交接

- 给 @developer：§2 是准改范围，§3 未完成不许开删；改完按 §6 交改后截图。
- 给 @evaluator：§5 全量勾选并入阶段C 回归，§6 收图，回归项回填 §9。
- designer 后续只复核 evaluator 的打回项与备案项，不重复勾全表。

## 9. 勾选记录（evaluator 回填）

| 页/组 | 深1440 | 浅1440 | 窄屏 | 备注 |
|---|---|---|---|---|
| A 全局外壳 | | | | |
| dashboard | | | | |
| browse | | | | |
| library_cloud | | | | |
| library_local | | | | |
| submit | | | | |
| tasks / task_detail | | | | |
| rename | | | | |
| settings | | | | |
| account | | | | |
| logs | | | | |
| subscriptions | | | | |
| login / tg_login / onboarding | | | | |
| F 交互回归 | | — | | |
