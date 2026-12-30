# NAS 验收五条规格（2026-12-31 owner 实机验收）

性质：交互/视觉规格，给 developer 照做。总原则：**只改 NAS 形态，VPS 形态行为/文案/显隐一律不动**（除非条目明确写两边统一）。所有判定用现成模板全局 `deployment_mode()`（`core/templates.py`），不新增配置项、不改接口字段名。

现状锚点（验收时代码）：

| # | 现状位置 |
|---|---|
| ① | `core/templates.py:_nav_groups_for()` NAS 分支给 cloud 项设 `badge_key="cloud_unconfigured"`；`templates/base.html:96` 渲染 `<span class="badge">未配置</span>` |
| ② | `templates/base.html:103-122` `.foot` 里 `.session-status`（TG 状态行）+ `.session-admin`（后端/管理员/已登录/时间两行，行内样式） |
| ③ | 提交页 `templates/submit.html:245-255` `<select class="input sm">`；本地页 `templates/library_local.html:366-375` 裸 `<select>` 无 class；全局 `.select` 样式在 `static/css/main.css:970` |
| ④ | 设置页 OpenList 卡 `templates/settings.html:697`（storage 分区，开在数据目录卡之后）；开关「上传到网盘」`uploadToCloud` 在归档卡 `settings.html:982-997`，状态在 `static/js/app.js:2891 archiveSettingsCard`，GET/POST `/archive/config`；网盘页未配置空态 `templates/library_cloud.html:837-842` 无配置入口 |
| ⑤ | 重命名页 `templates/rename.html:171-207` 规则配置区；后端自定义命名规格已存在：`services/rename_service.py:186-410`（多行模板 `{作者}/{描述}`、`spec_matches/spec_error/spec_instruction`）、接口在 `routers/rename.py:32-55`、设置页命名卡 `settings.html:1531-1583`。**缺的是重命名页上的入口与状态可见性，不是后端** |

---

## ① 侧栏「网盘备份 未配置」徽标 → NAS 直接去掉（不是弱化）

口径：未配置是 NAS 本地优先下的**正常状态**，不是故障/待办。保留一个小灰点也仍在抢注意力，且侧栏每页都在，所以不做“弱化版”，直接不渲染。网盘是否配置，用户点进「网盘备份」页看空态（见 ④），或在设置页看状态胶囊，都能得到，不靠侧栏常驻提醒。

照做：

1. `core/templates.py` `_nav_groups_for()` NAS 分支：cloud 项 `badge_key` 恒为 `""`（删 `openlist_ok` 三元）；`_tpl_openlist_configured()` 全局函数保留（④ 还在用），`_nav_groups_for(mode, openlist_ok)` 的 `openlist_ok` 参数可保留签名只忽略，或连同 `_tpl_nav_groups()` 调用一起简化——二选一，别留半截。
2. `templates/base.html:96` 删除 `cloud_unconfigured` 渲染分支（死分支留着下次必然有人误用 VPS）。
3. VPS 分支不动：`isolated_count` danger 徽标照旧。
4. 入口本身保留可点（不置灰、不禁用）。

验收点：NAS + 未配置 OpenList 时，侧栏「网盘备份」右侧无任何徽标/圆点；NAS + 已配置同样无徽标；VPS 隔离计数徽标不受影响。

## ② 侧栏底部两行信息 → NAS 去掉整块 `.session-admin`（待 owner 最终确认所指）

所指判定（designer 推定，请 owner 在验收时一票确认）：图二那两窄行对应 `base.html` 的 `.session-admin` div（`后端：{{session_label}} · 管理员` + `{{running_count}} 运行中`；`管理台：已登录` + `{{now_fmt}}`），行内 style 写死。它和已有信息重复：运行中数在「任务队列」导航徽标、后端可达性在顶栏延迟胶囊、管理员身份在顶栏用户菜单。所以整块删，不精简（精简后还是占两行高）。

保留与删除边界（照做）：

1. **删**：NAS 时不渲染 `.session-admin` 整块（`{% if deployment_mode() != 'nas' %}…{% endif %}` 包住；VPS 保持现状，含行内样式原样）。
2. **留**：上面的 `.session-status`（状态点 + `tg_label/tg_sub`，整行是可点的账号健康入口，跳 `/account` 或 `/tg-login`）——这是真功能不是装饰文案，NAS 也留。若 owner 截图所指其实是这行，再走一轮，不在本轮删。
3. 连带清理：`static/css/skin.css` 的 `.sidebar .foot .session-admin` 规则、`static/css/main.css:3800` 768–1199px 折叠侧栏隐藏 `.session-admin` 的媒体规则，删块后成死规则可一并删（删前 grep 确认无其它引用）。上下文 `session_label/now_fmt` 在 `services/task_service.py` 仍由别的模板用不用 developer 自行确认；不准的不要删后端字段（删了炸别处）。
4. 退出登录按钮、`.foot` 边框/间距不动。

验收点：NAS 全页侧栏底部只剩 TG 状态行 + 退出登录；VPS 侧栏底部两行与现在完全一致；768–1199 窗宽折叠态无残留空隙（`.foot` gap 不塌陷出怪边距）。

## ③ 选盘下拉生硬 → 统一成一个 `.disk-pick` 组件（原生 select 修样式，不自绘）

根因不在原生件本身，在两处写法各错一种：提交页用了 `class="input sm"`（`.input` 是文本框样式，无箭头、无原生面板配色，宽度还靠内联 240px 凑），本地页是裸 `<select>`（连主题底色都没有，UA 白面板）。站里已有合格范式 `.select`（`main.css:970`：`appearance:none` + 自绘箭头 + option 配色 + `color-scheme` 跟随主题）。

口径：**沿用原生 `<select class="select">`**（键盘/读屏/移动端都白送），不新造自绘下拉面板——选盘是“记住偏好”低频控件，值就是 `""`=自动或盘路径，POST `/api/storage/disk-choice` 原样不动。生硬感靠样式统一 + 文案/布局收拾掉。

照做（两处必须一致）：

1. 结构统一（`submit.html:245-255` 与 `library_local.html:366-375` 同款，无内联 style 的留给 CSS 类）：
   ```html
   <div class="disk-pick">
     <label for="…">新文件下载目标：</label>
     <select class="select disk-pick-select" id="submitDiskPick|diskChoiceSelect">
       <option value="">自动（剩余最多的盘）</option>
       <option value="{{d.path}}" data-name="{{d.name}}" …>{{d.name}} · 剩 {{freeGB}} GB{{' · 已满' if full}}</option>
     </select>
     <span class="hint" id="…Hint" aria-live="polite"></span>
   </div>
   ```
2. 文案统一：自动项两处都写「自动（剩余最多的盘）」（提交页现写法），本地页的「自动（剩余最多）」改掉。盘项一律 `盘名 · 剩 X GB`，满盘加 `· 已满`，预警可加 `· 预警`；**删掉本地页现有的 `（完整路径）`**——路径太长是这条最硌眼的原因之一，选中后路径在提交页已有「保存位置」行显示，本地页可在 hint 里补，不进 option。
3. CSS 新增（`main.css`，放 `.dc-choice` 附近，取代本地页内联 `.dc-choice` 及提交页内联样式）：
   ```css
   .disk-pick { display:flex; align-items:center; gap:8px; flex-wrap:wrap; margin-bottom:12px; font-size:13px; }
   .disk-pick-select { flex:0 1 320px; width:auto; min-width:210px; max-width:100%; height:38px; padding:8px 36px 8px 12px; }
   ```
   （`.select` 已有 `padding-right:36px` 留箭头位，不要覆盖掉。）
4. 满盘盘项：保持可选（现行为：记住偏好、满了自动换盘，hint 已说明），只加「· 已满」字样，**不 disabled**。未挂载盘仍不出现在选项里（两边现状）。
5. 交互/hint 文案统一：选中盘 → `已记住：新文件优先落到「{盘名}」（满了会自动换盘）`（盘名取 `data-name`，本地页现 hint 没带名字，补上）；切回自动 → `已切回自动：新文件落到剩余最多的盘`。两处 JS 逻辑不动，只换文案来源；提交页 `updSaveLoc()` 保存位置行同步逻辑保留。
6. 本地页 option 补齐提交页已有的 `data-free-gb/data-state/data-total/data-used-pct`（为以后一致维护，当前同步逻辑不需要也可）。

验收点：两处下拉在深/浅主题下底色、边框、箭头一致，展开面板不发白；本地页长路径不再撑破卡片；切换后 hint 与保存行为与原来一致（重启页面仍预选上次盘）；单盘/未配置盘池时两处控件仍不出现。

## ④ NAS 网盘配置入口 → 补齐链路：设置页开关键 + 网盘页空态去配置（配置表单本体不动）

现状事实：OpenList 配置表单**已经在**设置页 storage 分区（`settings.html:697`），但排在「数据目录」大卡（带文件夹浏览器）之后、标题还是 VPS 口吻「OpenList 云端存储」，NAS 用户找不到、网盘页未配置时也没有任何去配置的入口，所以体感是「不显示」。本轮不搬后端、不新造表单，补三处：

照做：

1. **开关进 OpenList 卡，单点控制**（NAS 才有，VPS 无此行）：
   - 在 OpenList 卡 `.set-list` 第一行加（`x-show="cfg.deploymentMode === 'nas'"` 同款，`cfg` 指归档卡——见下条数据来源说明）：
     `sr-label`「启用网盘备份」/ `sr-desc`「开：本地文件同时备份到 OpenList 网盘；关：只存本地（NAS 默认）」/ 右侧 `.set-switch` 绑 `uploadToCloud`。
   - **删掉归档卡里现有的那只开关**（`settings.html:982-997`），原位留一行静态 hint：「网盘备份开关在上方「网盘备份（OpenList）」卡里」+ 状态文本，避免双开关各存一份、互相覆盖。自动归档/归档后删本地等行在关状态下整组收起的现逻辑（`x-show="…||cfg.uploadToCloud"`）不动。
   - 数据接线（硬要求，防覆盖）：`uploadToCloud` 现归 `archiveSettingsCard`（GET/POST `/archive/config` 整份 cfg）。开发二选一并在提交说明里写明选了哪条：(a) Alpine 层把 OpenList 卡开关与归档卡同源（同页两个 `x-data` 组件订阅同一事件/或把开关渲染进归档卡组件作用域的卡头）；(b) OpenList 卡自己 load 时 GET `/archive/config` 取 `uploadToCloud`，save 前先重新 GET 最新 cfg、只合并 `uploadToCloud` 再 POST。**禁止**拿挂载时旧 cfg 整份回写。保存成功 toast 复用现有口径（`app.js:3008`）。
2. **关时收起表单，留状态在卡头**：NAS 且 `!uploadToCloud` 时，OpenList 卡表单行组（地址/账号密码/域名/登录按钮组）`x-show` 收起，卡头状态胶囊文案显示「未启用」（`.pill` 中性 pending 色，不要用 failed 红）；卡内留一行 hint「未启用网盘备份，本地文件不受影响」。开时表单全显，开关最上面、用户不用滚过数据目录卡就找到。
3. **NAS 标题/副标题**：`deployment_mode()=='nas'` 时标题「网盘备份（OpenList）」、副标题「可选：把本地文件再备份一份到网盘。不配置也不影响本地使用」；VPS 保持「OpenList 云端存储」现文案。另给 OpenList 卡加锚点 `id="openlist-settings"` 供 ④.4 跳转落点。
4. **网盘页空态补入口**（`library_cloud.html:837-843` 的 else 空态 + `826-835` 筛选空态不用动）：服务端 `deployment_mode()=='nas' and not openlist_configured()` 时，空态换成：标题「网盘备份还没配置」、正文「本地文件在「本地文件」页照常使用，不受影响。想再备份一份到网盘，去设置里打开开关并填写 OpenList。」、主按钮「去设置配置网盘」→ `/settings`（storage tab hash 按设置页现有 tab 机制取，developer 照页面现行 hash 约定写，别新发明参数）。NAS 且已配置但无文件 → 保持现有「到本地在存点击立即归档」文案。VPS 空态一字不动。
5. onboarding 页的 OpenList 卡（`onboarding.html:112`）不在本轮改动范围。

验收点：NAS 设置 → 存储分区，第一眼能找到「启用网盘备份」开关，关→表单收起且胶囊为「未启用」、开→表单展开且与归档卡联动状态一致（刷新页面后开关状态不回跳）；NAS 未配置时进网盘备份页，空态有明确的去配置按钮且点得到、落点正确；VPS 设置与网盘页与现在无任何差异（grep 证明改动都被 `nas` 条件包住）；已配置 NAS 用户开关默认开时行为与改造前一致。

## ⑤ 重命名：自定义规则入口上页 + NAS 藏全部云端入口

### 5A. 自定义命名规则（后端已具备，本轮补 UI）

要给用户的口径：**固定规则（内置乱码判定）管“哪些算异类”，自定义规则管“改成什么样”**。用户在重命名页即可写自己的命名模板（`{作者}`/`{描述}` 占位符 + 任意字面文字/前缀/分隔符，一行一个模板，符合任意一个跳过），不再只有系统固定规则可选、也不用跳设置页深处找。

照做（全部复用现成接口，`POST /api/rename/config {name_spec}` 在 `routers/rename.py:32-42` 已支持只传该字段、None 不覆盖其它项；预览 `POST /api/rename/spec/preview`）：

1. 在 `rename.html` 规则配置卡内、模式行（`.rn-mode-row`）下方、扫描来源行上方，加「命名规则」区块：
   - 状态行：`<span class="chip" id="rn-spec-pill">`，文案二态——未启用「内置规则 · 未自定义」，已启用「自定义规格已启用」。数据来自新读的 `config.name_spec`（`rnLoadCfg()` 已 GET `/api/rename/config`，现忽略该字段，补读即可；模式行的静态 chip 不动）。
   - `<textarea class="input" id="rn-spec" rows="3">` 预填已存 `name_spec`；下方 hint 固定文案：「一行一个模板，可写多个，符合任意一个就跳过；留空 = 使用内置乱码判定。可用占位符 {作者} {描述}，其余字符（含固定前缀、分隔符）原样匹配。」；占位 placeholder 举例 `优优-{描述}` 可沿用设置页现例。
   - 校验：输入防抖 250ms 调预览接口（照抄设置页 `nameSpecCard` 的 seq 防乱序写法，简单移植即可）；错误用 `.rn-err` 样式红字行内报（后端 `spec_error` 文案，含多行行号时原样显示），合法时隐藏错误行；非法时「保存命名规则」按钮 disabled。
   - 预置示例 chips（只填入不自动保存，点了触发一次预览）：`{作者}-{描述}`、`{作者} {描述}`、`{描述}`。**不要**放 `{日期}` 之类后端不支持的占位符（会直接报错），本轮不扩占位符词表。
   - 按钮行：「保存命名规则」（primary sm）+「还原内置规则」（ghost sm，点后 textarea 清空并直接按空模板保存）。保存成功：pill 更新为已启用、toast「命名规格已更新，重新扫描后生效」、`rnMsg()` 同步一句；**不自动重新扫描**（与设置页现口径一致，防误触发）。
2. 规则区在 NAS / VPS 都出现（本条两边一致）；设置页命名卡保留，两边靠各自 GET 读同一份后端配置，不做跨页实时同步。
3. 本轮明确不做（写进提交说明，避免顺手扩散）：正则替换、查找替换、前缀增删等模板之外的规则引擎——如 owner 要，再单开一轮规格。逐行手改新文件名（现有 `.rn-new-input`）保留不变。

流程（验收时按此走一遍）：改模板 → 红字/合法反馈 → 保存 → pill 变已启用 → 点「重新扫描」→ 清单命中原因出现「spec 不符合规格」类条目、拟名按规格（后端 `spec_instruction` 已注入）。

### 5B. NAS 隐藏全部云端入口（图四，UI 藏、接口兜底强制本地）

照做（`rename.html` 服务端用 `{% set _nas = deployment_mode() == 'nas' %}`，JS 侧用 `var RN_FORCE_LOCAL = {{ 'true' if _nas else 'false' }};`）：

1. **扫描来源行**：NAS 时整行分段控件不渲染，只留静态文案「扫描来源：本地下载目录」+ hint「扫描本地下载落地目录（含子目录，限定在下载目录范围内）」（hint 现文案在 JS `rnModeTag()` 里，NAS 时服务端直出、JS 跳过云端分支）。
2. **目录字段**：NAS 时只渲染「本地扫描目录」一个字段（`rn-local-root`），占整行宽（`.rn-dirs` 网格 NAS 时一列）；「云端扫描目录」字段、`#rn-root` input、其「选择目录」按钮和「云端来源用」chip 全部不渲染。
3. **JS 强制本地**：`RN_FORCE_LOCAL` 为真时——`rnSource()` 恒返回 `'local'`；`rnLoadCfg()` 忽略已存的 cloud 来源不勾云端 radio（radio 已不存在，代码要防空）；`rnPick('cloud')` 直接 return；目录弹窗标题 NAS 恒为「选择本地扫描目录」（`rnPick` 现有三元已覆盖）；`rnScan()` 结果文案的云端分支走不到（保留 VPS 文案）。
4. **结果表来源 chip**：NAS 时 `rnItemRow/rnSkippedRow` 不渲染「本地/云端」来源 chip（只有本地来源，chip 是噪音），VPS 保持现「本地/云端」chip（含 brand 色）不变。实现：JS 读 `RN_FORCE_LOCAL` 跳过该 span。
5. **接口兜底（防绕过/防旧配置）**：`routers/rename.py` 的 scan/dirs/config 端点在 `deployment_mode()=='nas'` 时把入参 `source` 强制为 `'local'`（不回写已存的 cloud 来源值，VPS 切回来仍可用旧配置）。后端 `services/rename_service.py` 的 `_norm_source` 不动（无形态知识，别往里塞）。
6. 云端归档目录相关的页面副标题/卡片副文案如出现「来源目录」中性词即可，不逐句改；模式行三枚 chip（乱码编码修复/抽 4 帧拼图拟名/逐个确认）是真管线，两边保留。

验收点：NAS 打开批量重命名页，页面上搜不到「云端」二字（标题、来源、字段、弹窗、结果 chip 全无）；扫描/选目录/重命名全流程走本地目录可用；手动构造 `source:"cloud"` 调接口在 NAS 下被强制本地、响应来源为 local；VPS 页面所有云端入口与改造前一致。

---

## 改动文件清单（预估，developer 可增补但别越界）

| 文件 | 改什么 |
|---|---|
| `core/templates.py` | ① NAS cloud 项去 badge |
| `templates/base.html` | ① 删 `cloud_unconfigured` 分支；② NAS 包裹 `.session-admin` |
| `static/css/main.css` | ③ `.disk-pick` 类；② 死规则清理（可选） |
| `static/css/skin.css` | ② `.session-admin` 死规则清理（可选，与 main.css 二选一删干净即可） |
| `templates/submit.html` | ③ 选盘换类/文案/hint |
| `templates/library_local.html` | ③ 选盘换类/文案（删路径）/hint；移除内联 `.dc-choice` 样式 |
| `templates/settings.html` | ④ 开关进 OpenList 卡 + 归档卡原开关改 hint + NAS 标题/收起逻辑 + 卡锚点；⑤ 不动 |
| `static/js/app.js` | ④ 仅当选接线方案 (b) 时动 `openlistCard`；选 (a) 时不动 |
| `templates/library_cloud.html` | ④ NAS 未配置空态换文案+按钮 |
| `templates/rename.html` | ⑤A 命名规则区块；⑤B NAS 藏云端 + `RN_FORCE_LOCAL` |
| `routers/rename.py` | ⑤B NAS 强制 `source=local`（scan/dirs/config） |

## 测试指引（给 developer/evaluator）

- 更新/新增：`tests/test_ui_dual_version.py` 中 NAS 导航断言（cloud 项无 badge）、侧栏底部 NAS/VPS 差异断言；`tests/test_rename.py`（注意 `test_settings_has_name_spec_card_and_rename_has_spec_label` 一带断言，重命名页新增规则区块后按新口径更新、别删覆盖）；选盘两模板用 `.select` 的断言可加字符串检查。
- 手工双形态回归走一遍：两形态各开 基座侧栏 / 提交页选盘 / 本地页盘池 / 设置存储分区与归档卡 / 网盘页空态 / 重命名页全流程（扫描→改规则→保存→重扫→拟名→执行），深浅主题各看一次下拉。
- ② 的“所指确认”：evaluator 报告里单列一句，让 owner 一票确认删的是 `.session-admin` 两行；若 owner 指 `.session-status` 那行，② 需返工（本规格已在 ②.2 写明保留边界，返工只动这一处）。

## 验收勾选清单（evaluator 逐条勾，一项一行）

- [ ] ① NAS（OpenList 未配置）侧栏「网盘备份」右侧**无任何**徽标 / 圆点（不是换成灰点）；NAS+已配置同样无；VPS 的 `isolated_count` danger 徽标照旧。
- [ ] ② NAS 侧栏底部只剩 TG 状态行 + 退出登录，`后端：… · 管理员` / `管理台：已登录` / 时间 三处文案在 NAS 页面 HTML 里搜不到；VPS 页面这两行与改造前逐字一致。
- [ ] ② 768–1199px 折叠侧栏 NAS 无残留空隙（`.foot` 间距不塌）。
- [ ] ③ 提交页与本地文件页的选盘控件都是 `<select class="select">`（原生 + 站内样式，**不自绘下拉**），深/浅主题底色、边框、下拉面板配色一致，无白底。
- [ ] ③ 两处 option 文案一致：自动项=`自动（剩余最多的盘）`；盘项=`盘名 · 剩 X GB`（满盘加 `· 已满`，不 disabled）；option 里**不出现**路径。
- [ ] ③ 容量信息仍在：盘池卡的容量条 / 已用百分比照常显示；选中后 hint 带盘名（`已记住：新文件优先落到「{盘名}」…`），切回自动=`已切回自动：新文件落到剩余最多的盘`；刷新后仍预选上次盘；单盘或未配盘池时控件不出现。
- [ ] ④ 设置 → 存储与 OpenList 页签 → 「网盘备份（OpenList）」卡首行是「启用网盘备份」开关（NAS 才有，VPS 无此行）；关→表单（地址/账号密码/域名/登录）收起、状态胶囊=`未启用`（中性色，非红）；开→表单展开。
- [ ] ④ 归档卡里原来那只「上传到网盘」开关**已删**（原位一行 hint），全页只有一个网盘开关；切换开/关后刷新页面状态不回跳，`GET /archive/config` 与另一处状态一致。
- [ ] ④ 网盘备份**导航入口保留**（不隐藏、不禁用）；NAS 未配置时进 `/library/cloud` 看到空态「网盘备份还没配置」+ 主按钮「去设置配置网盘」，点击落在 `/settings` 存储页签的 OpenList 卡（`#openlist-settings`）；VPS 空态不变。
- [ ] ⑤A 重命名页规则卡有「命名规则」区块：状态 chip（`内置规则 · 未自定义` / `自定义规格已启用`）、`#rn-spec` 多行输入、占位符说明（`{作者}` `{描述}`，一行一个）、3 个示例 chip 只填入不保存、保存/还原内置两个按钮。
- [ ] ⑤A 非法模板输入时行内红字报后端 `spec_error` 原文且保存按钮 disabled；合法时保存成功 → chip 变已启用、提示「重新扫描后生效」、**不自动重扫**；手动重扫后命中原因出现规格判定。
- [ ] ⑤B NAS 重命名页 HTML 中搜不到「云端」二字（来源分段、云端扫描目录字段与按钮、结果来源 chip、目录弹窗标题全无）；只剩「本地扫描目录」占满一行。
- [ ] ⑤B NAS 下手动 POST `/api/rename/scan`、`/api/rename/dirs` 带 `source:"cloud"` → 实际按 `local` 执行（响应来源为 local）；切回 VPS 后旧 cloud 配置仍可用。
- [ ] VPS 回归：以上所有页面 VPS 版与改造前一致（`git diff` 里新增条件均被 `deployment_mode()=='nas'` 包住）。

## 一句话给 owner

五条都只动 NAS：侧栏未配置徽标和底部两行装饰信息去掉、选盘下拉两处统一成站内标准样式、网盘开关与配置入口收进设置页并在网盘页补“去配置”按钮、重命名页直接能写自己的命名模板（后端本就支持、之前只藏在设置页）、NAS 下重命名页云端入口全部隐藏；VPS 维持原样。唯一待 owner 拍板的是 ② 删的到底是哪两行（规格按最合理的 `.session-admin` 写，§②.2 留了返工口）。
