# 设置页「命名规格」卡图二重做规格（2026-12-31，templates/settings.html）

> **⚠ 2026-12-31 20:01 owner 合并裁决（覆盖本文件任何旧口径）**
>
> 「两边内容重复，把图一功能全部放到设置里，把设置里原有的都换成图 1 功能」→ **命名规则配置只留设置页这一份**：
> 1. 设置页本卡 = 图一那套**命名规格编辑器整块**（§12.2 九项：逐行模板 / 插入占位符 / 内置开关 / 模板匹配规则与示例 / 规则测试 / 取消·保存配置）。**处理流程行不搬**（§12.5：它只在 rename 页原位保留，行尾「视觉模型在设置页配置」chip 在设置页会自指）。
> 2. 设置页原有的**样例区删除**（`.ns-samples` / `.ns-empty` 及 §6.2 的「样例区保留」裁决一并作废）——图一里没有它，试跑交给规则测试框；`samples` 字段后端照回、前端不再渲染。
> 3. **重命名页只删 `#rnSpecBlock`（命名规格整块）**，处理流程行 `.rn-mode-row`、卡标题/副行、卡脚「保存目录」全留原位，**不加摘要行、不加跳转链接**（§12.4「入口缺口 明示接受」——单独立项再加）。rename 规格 §14 已作废，以本节 §12.4/§12.5 为准。
> 4. 深链 `#name-spec` 本轮**不做**（§12.4 已明示「后续可选小步，不许 developer 本轮顺手做」）；主验收按 §12.8，其余照 §9。
> 5. 其余（Alpine 状态模型、DOM id 前缀 `ns-`、preview 一次请求三用、保存只发 `{name_spec}`、判定只认后端 `errorRow`、VPS>NAS>Windows 顺序）全部照旧。


**补做背景**：owner 2026-12-31 19:58 指出图二未落地——图二就是设置页命名规格卡，之前
`e3abfdd`/`16777f5` 只把同款设计做到了 `templates/rename.html`。本规格把
`docs/spec-rename-template-redesign.md`（下称「rename 规格」）的全部口径移植到设置页卡；
`rename.html` 本轮**不动**（其 §11 撤销钮已另行验收），两页从此同构、共用同一套文案与判定口径。

**落点选择（二选一，已选）**：新开本文件，不往 rename 规格追加 §12。理由：rename 规格 §1~§10
通篇以 rename 页 DOM/JS 函数名为锚，设置页是 Alpine 组件、锚点完全不同，追加 §12 会逼
developer 在两套锚点间跳转；独立文件可自包含、验收清单可整页勾选。rename 规格各节用
「rename §N」引用，本文件 conflict 时以本文件为准（仅限设置页）。

不动项速查（与 rename §0 同）：存储仍只有 `name_spec` 一行一模板多行串；判定仍走后端
`classify_name`（内置明确乱名优先判异类）；保存仍 `POST /api/rename/config {name_spec}`；
**后端零改动**——`/api/rename/spec/preview` 已支持可选 `name` → `test` 字段、非法时 `errorRow`、
恒返回 `samples`（`services/rename_service.py:spec_preview`），设置页只是前端没用全。前端判定
只认后端 `valid/error/errorRow/test/samples`，**不许在前端复刻任何模板匹配逻辑**（rename §5.1）。

## 1. 现状与差异锚点（developer 先认清再动手）

| 项 | 现状（改前） | 改后 |
|---|---|---|
| 组件 | `<div class="card" x-data="nameSpecCard()" x-init="init()">`（settings.html:1599），JS 在 `:2193-2257` | 保留组件与 `x-init`，内部状态按 §2 扩充；`template` 单串字段删除，由 `rows[]` 取代 |
| 模板编辑 | `<textarea id="vm-name-spec" x-model="template">` + 下方重复 hint | 逐行 `<input>` 列表（§3），`#vm-name-spec` 与旧 hint 删净 |
| 状态 pill | 头部 `.st-aside` 内 `.pill`，文案/样式绑**服务端已存态** `active`（`已启用自定义规格`/`使用内置乱码判定规则`） | 标题行内编辑态 pill（§3.1），绑编辑态三态；`active` 字段不再读、不再绑 |
| 样例区 | `.ns-samples`：最近扫描真实文件名 + `✓符合规格，跳过`/`✗异类，交给AI` chip（绑 `samples[].match`） | **保留**，移位 + 可点填入测试框（§6.3，含取舍理由） |
| 底部钮 | 仅 `保存命名规格`（`btn primary`）+ `保存后不自动重新扫描…` 副文 | `取消`+`保存配置` 两钮（§5）；副文保留 |
| 规则测试 | 无（设置页只有被动样例） | 新增测试输入+结果位（§4），与 rename 页同口径 |

## 2. Alpine 状态模型（`nameSpecCard()` 内，唯一口径）

```js
rows: [''],          // 编辑态行数组：每行一个模板的原始值（不 trim，出口统一 trim），与 rename rnSpecRows 同义
savedTpl: '',        // 已保存快照（序列化串），init 加载成功与保存成功时更新；取消还原到它
builtin: true,       // 开关状态（与 rows 派生同步，见 §3.4）：true=使用内置（有效模板为空且未手动拨关）
allowEmptyOff: false,// 手动拨关后的空窗口，避免派生逻辑立刻把开关拨回去（同 rename rnSpecAllowEmptyOff）
focusedIdx: -1,      // 最近聚焦编辑行下标（插入占位符落点回退，见 §3.5）
errRow: 0,           // 服务端报错有效序行号（响应 errorRow），0=无；禁止解析 error 文案
testName: '',        // 规则测试输入
test: null,          // preview 响应 test 对象或 null
valid: true, error: '', saving: false, samples: [], _seq: 0, _timer: null,   // 沿用现字段
```
删除 `template`、`active` 两字段及其全部绑定。方法（驼峰，Alpine 对象字面量内）：
`serialize()`（`rows.map(trim).filter(非空).join('\n')`，校验/测试/保存三处共用，禁各写一份）、
`effectiveRows()`（`[{idx, text}]`，idx 为视觉下标）、`effectiveCount()`、`errVisualIdx()`
（`errRow` 有效序 → `effectiveRows()[errRow-1].idx`，越界回 -1）、`statusText()/statusClass()`、
`formatText()/formatClass()`、`testText()/testClass()`、`highlightHtml(v)`、`preview()`、`onInput()`、
`onRowInput(idx)`、`addRow()/addRowAfter(idx)`、`deleteRow(idx)`、`insertToken(tok)`、
`onSwitchToggle()`、`cancel()`、`save()`、`fillTest(name)`。计数/状态在模板里以方法调用读
（`x-text="effectiveCount()"` 等），rows 变化时 Alpine 自动重算，**不另存一份派生态字段抄 rows**。

**Alpine 实现红线（验收重点，逐条照做）**：
1. 每行 input：`<template x-for="(row, idx) in rows" :key="idx">` 内
   `<input class="input ns-tpl-input" x-model="rows[idx]" @input="onRowInput(idx)" @focus="focusedIdx = idx" :disabled="builtin">`。
   打字只经 `x-model` 改 `rows[idx]`，`onRowInput` **禁重赋值整个 rows 数组**（丢光标）；它只做
   `afterEdit()` 派生同步（§3.4）+ 防抖 `preview()`。
2. **聚焦/光标恢复一律走容器 ref**：列表容器加 `x-ref="nsTplList"`；找第 idx 行 input 用
   `this.$refs.nsTplList.querySelectorAll('.ns-tpl-input')[idx]`（组件 `$el` 即卡片根 div，
   同理可查）。**不许用逐行动态 `x-ref`**（`x-ref` 不是绑定指令，拼名取 ref 不可靠）。
   增删行/插入/取消/开关后用 `$nextTick(() => { …focus(); input.setSelectionRange(…); })` 恢复焦点。
3. 插入占位符的 chip 用 **`@mousedown.prevent`** 不用 `@click`：先阻止 chip 抢焦点，当前行
   input 的 `selectionStart/selectionEnd` 才不丢；点击失焦后焦点已在 chip 上，blur 在部分浏览器
   会清选区，必须在 mousedown 时先读选区（§3.5 步骤）。
4. 镜面高亮：行内 `<code class="ns-tpl-mirror" aria-hidden="true" x-html="highlightHtml(row) + ' '"></code>`
   置于 input 之后（同 rename 层叠法），input `@scroll` 时把 `scrollLeft` 同步到同行镜面
   （经 `$refs` 容器定位或 `$event.target` 的父 span 查询，二选一写死在代码里，不许两处各一份）。
   `highlightHtml` 只做转义后给成对 `{作者}`/`{描述}` 包 span（`tok-author`/`tok-desc`），
   纯渲染、不参与判定。text 透明、caret 用 `--text-1`，字体字号 padding 与 input 完全一致防错位。

## 3. DOM 结构（替换现 `:1612-1651` 的 set-list/textarea 块，自上而下）

卡片外壳不动：`<div class="card" x-data="nameSpecCard()" x-init="init()">`、`.set-card-head`
（icon-orb amber `#ic-check`、`st-title`、`st-sub` 现文案「内置明确乱名优先判为异类；…」
**一字保留**，不改成 rename 页的「列为」版）。

### 3.1 标题行：状态 pill 进标题、开关进 st-aside
- `st-text` 内：标题行包一层 flex：`<div class="st-title">命名规格</div>` + 状态 pill
  `<span class="pill ns-status" id="ns-spec-status" :class="statusClass()" x-text="statusText()"></span>`
  （pill 紧跟标题，图二位置）。**不再用现 `.pill.archived/.pending` 绑 `active`**——那是已存态，
  会与下述编辑态打架。**pill 只跟开关 `builtin` 走，不跟有效模板数走**（2026-12-31 20:04 裁决，修「拨关空态」开关关而 pill 说使用内置的撞车）：
  `!valid` → `格式有误`（`st-error`：`--err` 字/`--err-bg` 底）；
  `valid && !builtin`（开关关）→ `配置中`（`st-configuring`：`--amber` 字/`--amber-wash` 底/`--amber-line` 边）；
  `valid && builtin`（开关开）→ `使用内置规则`（`st-builtin`：`--text-3` 字/`--border` 边）。
  即 pill 与开关永远同向；「拨关但还没打字」（`allowEmptyOff=true`，有效模板 0）时显示 `配置中`。
- `.st-aside`（右侧槽位不变，移动端已有 `width:100%` 规则可直接吃，见 §7）：开关组
  `<span class="ns-switch-wrap">使用内置乱码判定规则 <label class="switch"><input type="checkbox" role="switch" id="ns-spec-switch" x-model="builtin" @change="onSwitchToggle()"><span class="track"></span></label> <button type="button" class="ns-help-btn" title="…" aria-label="使用内置乱码判定规则说明">?</button></span>`。
  tooltip 全文与 rename §3 逐字一致：`开：只用内置乱码判定规则（下方模板不生效，保存后清空自定义模板）。关：内置明确乱名仍优先列为异类，其余文件按下方模板判定，不符合模板的交给 AI。`

### 3.2 模板字段头与说明
- 行：`<label class="sr-label">命名规格模板</label>`（不再 `for=` 指 textarea）
  + badge `多模板支持`（`.chip` 中性）+ `?` 圆钮（`aria-label="多模板支持说明"`，
  `title` 全文同 rename §1.2：`留空 = 使用内置乱码判定规则；一行一个模板，可写多个，符合任意一个就跳过，全不符才判异类交给 AI。`）。
- 说明一行（12px `--text-3`）：沿用现 `.sr-desc` 文案
  `留空 = 使用内置乱码判定规则；一行一个模板，可写多个，符合任意一个就跳过、全不符才判异类交给 AI。可用占位符 {作者} {描述}，其余字符（含固定前缀、分隔符）原样匹配`。
  现 textarea 下那条重复 `.hint` 删除，不再写第二遍。

### 3.3 插入 bar + 逐行列表 + 计数行
- 插入 bar（独立浅底行）：标签 `点击插入占位符：` + 两 chip 钮 `{作者}`/`{描述}`
  （class 同 rename：`chip rn-token-chip rn-token-author/desc` 可直接复用其样式 →
  设置页 CSS 里以 `.settings-wrap` 前缀抄一份为 `ns-token-*`，色值同 rename §8 token 表）
  + 尾注 `支持字符原样匹配（含固定前缀、分隔符）`。只有这两个 token，不要整串预置 chip。
- 列表框 `.ns-tpl-box`（边 `--border-subtle`、底 `--surface-1`、圆角 `--radius-md`）：
  - `<template x-for>` 逐行：行号（mono 12px `--text-3` tabular，`x-text="idx+1"`）+ 镜面/输入
    （§2 红线 1、4）+ 删除钮 `×`（`@click="deleteRow(idx)"`，`:disabled="builtin" hover/focus-within 显形、触屏常显、aria-label` 同 rename）。
    行 class：`:class="{ 'focused': focusedIdx === idx, 'err': errVisualIdx() === idx }"`——聚焦行底色
    `--brand-wash`；err 行内描 `--err`（只认 `errRow` 映射，禁解析文案，见 §4）。
  - 尾行添加钮：`<button class="ns-tpl-add" id="ns-tpl-add" :disabled="builtin" @click="addRow()">+ 点击添加新模板规则…</button>`，恒在最后一行。
  - 键盘：行内 Enter → `addRowAfter(idx)`（其后插空行、聚焦新行行首）；空行 Backspace →
    删行并聚焦上一行**末尾**（`setSelectionRange(len,len)`）；非空行 Backspace 只删字符。
    从添加行直接打字路径只有点击（同 rename §2.3）。
  - 列表框内下沿计数行（右对齐一行，`--text-3` 12px，顶边 `--border-subtle`）：
    左 `已输入 <span x-text="effectiveCount()"></span> 条模板`（N=0 显示 `已输入 0 条模板`）；
    右 `<span id="ns-spec-format" :class="formatClass()" x-text="formatText()"></span>`：
    与 pill 同源按 `builtin`：`!valid` → `✗ 格式有误`（`--err`，`fmt-err`）；`valid && builtin` → `使用内置规则`（中性，不带 ✓ 不算错误）；
    `valid && !builtin` → `✓ 格式正确`（`--ok`，`fmt-ok`）——拨关空态（N=0 且开关关）显示 `已输入 0 条模板` + `✓ 格式正确`（临时态，允许且不算错）。
    N 为前端对 rows 的计数（允许），合法性只认服务端（§4）。

### 3.4 开关语义（等价关系写死，单一事实源 = rows）
- **开（`builtin=true`）⇔ `serialize()===""` ⇔ 保存得 `name_spec=""`**。关 ⇔ 有效模板 ≥1。
  手动拨开：执行 `rows=['']`（**清空**，不是仅禁用保留行文本——选此不选彼，理由：与 rename 页
  同口径，且「仅禁用」会让开关状态与 serialize 结果不一致、取消还原语义二义）、
  `allowEmptyOff=false`、`focusedIdx=-1`，模板区（行 input、删除钮、添加行、插入 bar）
  整体 `:disabled="builtin"` + 容器加 `is-builtin` 类置灰（opacity .55，只变灰不禁用算没做）。
  此操作丢弃未保存编辑行、不弹确认（明示取舍同 rename §3；救回已保存值走取消 §5）。
- 手动拨关：`allowEmptyOff=true`，模板区恢复可编辑，`$nextTick` 聚焦首个空行（无空行则末行），不预填。
- 打字派生：`afterEdit()`——有效数 >0 → `builtin=false, allowEmptyOff=false`；=0 且 `!allowEmptyOff`
  → `builtin=true`。删空所有行自动变开，与手动拨开同一终态。
- 保存永远发 `serialize()`，不许写 `builtin ? '' : serialize()`（开时 rows 已空、serialize 恒空串）。
- 保存成功收尾：`savedTpl` 更新为已存串；**若存的是空串（含拨关空态直接保存），保存后把 `builtin=true, allowEmptyOff=false, rows=['']`**——与重新进页面看到的状态一致（开关开、pill `使用内置规则`），不许留「开关关 + 已存空串」的悬空态。

### 3.5 点击插入占位符（落点口径同 rename §2.5，Alpine 落法见 §2 红线 3）
`insertToken(tok)` 在 `@mousedown.prevent` 时按序定目标行与选区：
1. 当前聚焦行（`document.activeElement` 是 `.ns-tpl-input`，或 mousedown 前 `focusedIdx` 指向行）：
   在该行光标选区处替换插入，插入后光标停在 token 后（`$nextTick` 里 `setSelectionRange(s+tok.length, …)`）；
2. 无聚焦行 → 最后聚焦行（`focusedIdx`），追加**末尾**；该行已不存在 → 第一条空行；都没有 → 最后一行；
3. 目标是添加行入口（rows 为空态）→ 先建一行空行再插入聚焦；
4. 只写 token 本身，不补 `-`/空格，不自动保存；插入后走 `onInput()` 防抖刷新校验+样例+测试（同一次请求 §4）。
开关开（`builtin`）时插入 bar 的两 chip `:disabled="builtin"` 且整 bar 置灰，点击直接无效（函数内再守卫 `if (this.builtin) return`）。

## 4. 校验 + 规则测试 + 样例：一次 preview 请求三用（合并防抖）

- 数据源不变（现 `preview()` 的 `_seq` 序号丢过期响应保留）：`POST /api/rename/spec/preview`，
  body `{ template: this.serialize(), name: (this.testName || '').trim() }`，防抖 250ms。
  行输入与测试输入**共用同一个** `onInput()` 防抖（现 `_timer` 不另建第二个）。不带
  rename 页的「模板没变且测试为空就跳过请求」优化——设置页该请求还兼带样例刷新，跳过会让
  样例在扫描后回访设置页时不更新；每次防抖到期照发（同现行为）。
- 响应处理（只认最后一次序号）：`valid=!!d.valid`；`error = d.valid ? '' : (d.error||'模板不合法')`；
  `errRow = d.valid ? 0 : (parseInt(d.errorRow,10)||0)`（缺失/越界不标行，**禁正则解析 error 行号**，
  grep 验收）；`samples = (d.valid && d.samples) ? d.samples : []`；`test = d.test || null`。
  网络失败 → `valid=false, error='校验失败：网络错误 '+e, samples=[], test=null`（现口径，不许失败按正确）。
- 错误行：复用现有 `<div class="rn-error ns-error" x-show="error" x-cloak>`，加 `id="vm-name-spec-err"`、
  `role="alert"`（现只有 class，补 id/role 不改样式）。校验通过 → error 清空、errRow=0、红边消失、保存钮恢复。

### 4.1 规则测试区（新增）
- 标题 `规则测试`（13px/600 `--text-1`）+ 副行 `输入测试文本，实时验证匹配效果`（12px `--text-3`）。
- 输入 `<input class="input" id="ns-test-input" x-model="testName" @input="onInput()" placeholder="如：优优-夏日海滩.jpg" aria-label="规则测试文本">`；
  结果位 `<div id="ns-test-result" class="ns-test-result" :class="testClass()" aria-live="polite" x-text="testText()"></div>`，
  固定最小高防跳动（抄 rename `.rn-test-result` 尺寸）。测的是**未保存编辑态**模板。
- 结果文案/配色与 rename §5.3 逐字同：`match`→绿 `✓ 匹配成功（符合模板 {matchedIndex}：{matchedTemplate}）`（`--ok`/`--ok-bg`）；
  `builtin_clean`→绿 `✓ 内置规则未命中 · 正常文件名（不交 AI）`（不许写「符合模板」）；
  `spec_miss`→琥珀 `⚠ 判定为异类 → 将交由 AI 处理`（`--warn`字/`--amber-wash`底/`--amber-line`边）；
  `builtin_hit`→琥珀 `⚠ 判定为异类 → 将交由 AI 处理（内置乱名命中）`；
  测试文本 trim 空 → 弱提示 `输入文件名后实时显示判定结果`（`--text-3`，走 `testText()` 返回此串、
  class 无色）；模板非法 → 红字 `请先修正模板格式`；网络失败/无 test 回判定 → 红字原因。
  **绝不前端自判绿黄**（`testClass/testText` 只读 `this.test.result` 字段 switch 渲染）。

## 5. 取消 / 保存配置（两钮，图二同款）

底部行 `.row.set-actions` 改造：左保留现副文 `.set-mini` `保存后不自动重新扫描，重新扫描后生效`
（`justify-content:space-between`，左副文右钮组，窄屏 wrap）；
右钮组 `<button class="btn sm ghost" id="ns-spec-cancel" @click="cancel()">取消</button>`
+ `<button class="btn sm primary" id="ns-spec-save" :disabled="saving || !valid" @click="save()"><span x-show="saving" class="spinner"></span><svg x-show="!saving" class="icon"><use href="#ic-check"/></svg>保存配置</button>`。
旧文案 `保存命名规格` 删除（与 rename 页统一为「保存配置」，grep 验收无残留）。

- **`取消` = 还原已保存值**（不是清空）：`rows = savedTpl ? savedTpl.split('\n') : ['']`；
  `builtin = effectiveCount()===0`、`allowEmptyOff=false`、`focusedIdx=-1`、`errRow=0`、`error=''`、
  `testName=''`、`test=null`，然后**立即** `preview()`（不走防抖，绕过任何跳过逻辑）刷校验/样例。
  不弹确认、无保存请求发出。
- **`保存配置`**：`if (this.saving || !this.valid) return;` → `POST /api/rename/config { name_spec: this.serialize() }`
  （只传此字段，现口径保留）。成功（`d.ok`）→ `savedTpl = serialize()`（快照前移，取消的新还原点）、
  toast 沿用设置页现文案 `规格已更新，重新扫描后生效`（成功）/`保存失败`（失败）——**不改成 rename 页的
  「命名规格已更新…」**，设置页成功文案本轮不动；随后 `preview()` 刷样例（快照/编辑行均不变，不重拆 rows 丢焦点）。
  失败 → `error=(d&&d.message)||'保存失败'`、`valid=false`、`errRow=0`（保存接口无 errorRow，不解析 message 标行）、
  toast `保存失败`，编辑行与快照不动；网络异常 → toast `保存失败：网络错误 …`（现口径）。
  校验未过/保存中时保存钮禁用；取消钮不随 `valid` 禁用（非法编辑态下取消正是出路）。

## 6. 说明卡、样例区取舍与最终排序

### 6.1 说明卡（新增静态卡，图二同款，rename §7 三条逐字）
浅底卡（`--surface-2`/`--border-subtle`/`--radius-md`），标题 `模板匹配规则与示例`，三条原文照抄 rename §7
（多行匹配 / 占位符规则 / 示例）。静态不折叠。

### 6.2 样例区裁决：保留，移位到测试区之下，且可点填入
**保留**（否决删除）。理由：① 样例区是设置页**唯一**用最近扫描真实文件名做判定的回显，
删掉后在设置页改模板只能靠手打测试文本猜效果；② 后端 `samples` 本就随同一次 preview 响应
（`recent_scan_names()` + `_pick_samples` 最多 3 条，`match = classify_name is None`），
保留零额外请求、零后端成本，删除属纯功能倒退；③ 与图二不冲突——图二测试区给的是手输入口，
真实样例是同一判定接口的快捷入口，叠加不改图二任何元素顺序语义。
落法（防与图二测试区重复造判定 UI）：
- **移位**：从现「textarea 正下方」移到规则测试区**下方**、底部钮行上方（见 §6.4 排序）。
  标题保留原文 `用最近一次扫描的真实文件名试一下`。
- **可点填入**：每行样例名改为 `<button type="button" class="ns-sample-name" @click="fillTest(s.name)">`
  （按钮语义、左对齐、去边框底色吃 `.ns-sample-name` 现样式）——点击把该文件名填进测试输入框
  并立即刷新一次 preview（绕防抖或走 `onInput` 均可，要求 250ms 内结果位出该名判定）。
  点击只填测试框，绝不改模板/不自动保存。
- 行尾 chip 保留原样：`✓ 符合规格，跳过`（`.chip.ok`）/ `✗ 异类，交给 AI`（`.chip.amber`），
  绑 `s.match`（服务端每条样例的判定），文案不改成测试区的「符合模板 N」体（样例行没有模板归属语义）。
- 空态保留现口径：`samples` 空且 `valid` 时显示
  `先到「乱码重命名」页扫描一次，这里会用本次扫描的真实文件名给示例`（`.ns-empty`，位置随样例区下移）；
  非法时样例区隐藏（同现行为，`samples` 已被清空）。

### 6.3 与测试区的关系（一句话写死，避免 developer 做双判定）
样例区 chip 读 `samples[].match`（布尔），测试区读 `test.result`（枚举）——两者同源同一
`classify_name`、同一次响应，但渲染字段不同，不许用一处结果覆盖另一处；样例点击填入后，
测试结果以该名重新请求 preview 回的 `test` 为准，不拿 `s.match` 冒充测试结果。

### 6.4 卡内最终顺序（自上而下）
标题行（图标+标题/status pill+副标题 | 开关组）→ 模板字段头+说明 → 插入 bar →
逐行列表框（含添加行、计数行）→ 错误行 → 说明卡 → 规则测试（标题/副行/输入+结果位）→
样例区（或其空态提示）→ 底部行（左副文 + 取消/保存配置）。

## 7. CSS / 主题 / 窄屏（落点：settings.html 页内 `<style>` 现「命名规格」段）

- 现 `.ns-field/.ns-error/.ns-samples*` 段保留并扩充：**删除/停用 `.ns-field` 对 textarea 的规则**
  （textarea 已删），新增 `ns-tpl-*`、`ns-test-*`、`ns-status`/`st-*`、`ns-switch-wrap`、`ns-help-btn`、
  `ns-spec-guide`、`ns-insert-bar`、`ns-token-*` 全套，数值直接移植 rename 页同名规则
  （`.rn-tpl-*` 等，`templates/rename.html:50-125`）改前缀——颜色/尺寸不许自创第二套。
- Token 表（深浅主题共用，**禁照图二浅色稿写任何 Hex**）：
  底 `--surface-1`/`--surface-2`，边 `--border`/`--border-subtle`，字 `--text-1/2/3`，
  强调 `--brand`/`--brand-wash`，`{描述}` 用 `--violet` + `color-mix(in srgb, var(--violet) 14%, transparent)`，
  成功 `--ok`/`--ok-bg`，警告 `--warn`字/`--amber-wash`底/`--amber-line`边/`--amber`，
  错误 `--err`/`--err-bg`；圆角行框 `--radius-md`、pill `--radius-pill`。深浅两主题都要过截图。
- 窄屏（设置页既有断点 **≤767px**，不用 rename 页的 720）：现规则
  `.st-aside { width:100%; justify-content:flex-start }` 已把开关组推到标题行下一整行左对齐——
  吃现成规则，不新增标题行媒体查询（开关组内 `margin-left:auto` 的 rename 写法在设置页**不要抄**，
  会与 `justify-content:flex-start` 打架）；≤767px 追加三条：测试行输入/结果上下堆叠
  （`.ns-test-row { flex-direction:column }`，结果位 `flex:none`）、插入 bar 允许换行（已有 flex-wrap 兜底，只需确认不溢出）、
  底部行副文与钮组 wrap 后钮组整行（与现 `.page-actions` 窄屏左对齐口径统一为左对齐整行）。
  长模板行内横滚不断行（input 默认），行号列不被挤压（`flex:none` 同 rename）。
- 无障碍：每行 input `aria-label="第N条模板"`；错误行 `role="alert"`；结果位 `aria-live="polite"`；
  删除/添加/`?` 钮均有 `aria-label`；Tab 顺序与 DOM 序一致；`:focus-visible` 环吃现有 `.input`/`.btn` 口径不另造。

## 8. 实现落点清单（给 developer，照单改，禁顺手改后端）

- `templates/settings.html`（**唯一改动文件**）：
  1. 卡片 DOM 按 §3/§4/§5/§6 替换：标题行 pill+开关组、字段头、插入 bar、
     列表框（`x-ref="nsTplList"`、x-for 行、添加行、计数行）、错误行加 id/role、说明卡、
     测试区（`#ns-test-input/#ns-test-result`）、样例区移位改造、底部两钮（`#ns-spec-cancel/#ns-spec-save`）。
     id 固定：`#ns-spec-status`、`#ns-spec-switch`、`#ns-spec-count`、`#ns-spec-format`、`#ns-tpl-add`、`#vm-name-spec-err`。
  2. 页内 `<style>` 现命名规格段按 §7 扩充（移植 rename 规则改 `ns-` 前缀，加 `.settings-wrap` 作用域同现口径）。
  3. `nameSpecCard()` 按 §2 重写：`init` 加载后 `savedTpl=c.name_spec||''`、
     `rows=savedTpl?savedTpl.split('\n'):['']`、`builtin=!effectiveCount()`、`preview()`；
     `preview/save` 按 §4/§5；旧 `template/active` 字段删除不留兼容。
- `services/`、`routers/`、`static/`：**零改动**。`rename.html`：零改动（本轮只补设置页，rename 页已验收形态不许连带重构）。
- `tests/`：grep 出断言 `vm-name-spec`、`保存命名规格`、设置页旧样例文案的用例，同步到新 DOM/文案
  （如断言列表结构、`保存配置`、样例点击元素存在）；不许为过测试保留旧元素。
  断言「前端不解析 error 文案行号」以 grep 无正则解析 `error` 取行号的代码为据（附报告）。

## 9. Evaluator 验收清单（逐条勾；顺序 VPS ＞ NAS ＞ Windows，先推 vps1 给 owner 肉眼确认图二）

设置页「文件处理」（naming 分类）→ 命名规格卡，逐项：

- [ ] 结构：卡内顺序与 §6.4 一致（标题+status pill+开关 / 字段头+多模板支持+? / 插入 bar / 逐行列表+添加行+计数行 / 说明卡 / 规则测试 / 样例区 / 取消·保存配置 同页可见）；旧 `#vm-name-spec` textarea、`保存命名规格` 文案、`active` 绑定的已存态 pill 均不存在（grep 证据）；NAS 与 VPS 同 DOM 无分叉。
- [ ] 加载：已存 `name_spec="{作者}-{描述}\n优优-{描述}"` → 两行编辑行+添加行、开关关、pill `配置中`、计数 `已输入 2 条模板 ✓ 格式正确`。
- [ ] 逐行：点添加行聚焦新行；行内 Enter 新增并聚焦；空行 Backspace 回上一行行尾；删行尾 `×` 无确认焦点不丢；打字时光标不跳（不整列表重挂）。
- [ ] 插入占位符（Alpine 专项）：聚焦行点 `{描述}` 落当前行光标处（先选一段文字再点 → 替换选区）；点页面别处失焦后再点 → 落最后聚焦行末尾；rows 全空时点 → 先建行再插入；插入后光标在 token 后、不自动保存；Network 见 preview body 的 `template` 已含新 token。实现须用 `@mousedown.prevent`+`selectionStart`（grep 证据）。
- [ ] 开关等价：拨开 → 模板区不可编辑且置灰、pill `使用内置规则`、计数 `已输入 0 条模板`；保存 → `name_spec=""`，重进页面开关开。拨关 → 可编辑聚焦空行。带未保存修改拨开再关不假装恢复旧编辑；删空所有行自动开（与手动拨开同终态）；开关与 pill 永远同向。
- [ ] **拨关空态**：开关关着、未输入任何模板时 → pill `配置中`、计数 `已输入 0 条模板`、格式位 `✓ 格式正确`（不是 `使用内置规则`）；此时直接点 `保存配置` → 存 `name_spec=""`，保存后开关自动回开、pill `使用内置规则`，重进页面一致。
- [ ] 高亮：`{作者}`/`{描述}` 行内 token 色、其余普通色，深浅两主题可读；复制文本无富文本残留。
- [ ] 校验与标红：写 `{名名}` → 红字错误行显示服务端原文（含有效序行号）、`✗ 格式有误`、`保存配置` 禁用、对应有效行红边（只认 `errorRow`）；模板含空行时行号为有效序（空行不占号）；前端无解析 error 文案行号代码（grep 证据）；网络失败红字+保存禁用、不显示 ✓。
- [ ] 计数：空行不计数/不报错/保存串中不存在；行内空格不丢（`{作者} {描述}`）；重复行不去重。
- [ ] 规则测试（防假判定）：模板 `{作者}-{描述}\n优优-{描述}`、测 `优优-夏日海滩.jpg` → 绿 `匹配成功（符合模板 2：优优-{描述}）`；测 `乱码123xyz` → 琥珀 `判定为异类 → 将交由 AI 处理`；模板 `{描述}` 测 `ScreenRecording_20250101-123456.mp4` → 琥珀带 `（内置乱名命中）`；空模板测 `优优-夏日海滩.jpg` → 绿 `内置规则未命中…`（无「符合模板」）；测 `IMG_1249.MP4` → 琥珀。测试文本空/模板非法时不出绿黄；改模板后 250ms 内结果跟随编辑态刷新；Network 能见 preview 请求带 `template`+`name`。
- [ ] 样例区保留：扫过描后样例区在测试区下方显示真实文件名 + `✓符合规格，跳过`/`✗异类，交给 AI`（随编辑实时刷新）；未扫描时空态提示在；点样例名 → 测试框填入该名且结果位出判定（此判定走 `test` 字段，非 chip 冒充）。样例区存在不算「图二外多余元素」回归（§6.2 已裁保留）。
- [ ] 取消/保存：改行点 `取消` → 行/开关/pill 恢复已保存值、测试清空、无保存请求；`保存配置` 只发 `{name_spec: 序列化值}`、成功 toast `规格已更新，重新扫描后生效`、重进页面读回同值；服务端拒存（直发非法）→ 显示 message、保存禁用、已存值不变；保存不触发扫描；还原内置路径通（拨开→保存→重进为内置）。
- [ ] 主题与窄屏：深、浅两主题截图无图二 Hex 硬编码、绿/黄/灰三态可读；≤767px 开关组整行、测试上下堆叠、底部钮不重叠不溢出；键盘 Tab 可达所有行与钮、focus 环可见；设置页其它卡（视觉模型/代理等）不受新 CSS 污染（截图回归一屏）。
- [ ] 回归：`tests/test_rename.py` 全绿（含同步的新 DOM 断言）；rename 页形态不变（抽查其命名规格区仍正常）；VPS 先行、NAS 同 DOM 抽查、Windows 冒烟过一遍本卡保存往返。

---

## 12. 去重修订（owner 2026-12-31 20:01：两页重复设置合并到设置页）

**本节优先级最高，与 §1~§9 冲突处以本节为准。** owner 原话口径：重命名页「规则配置」卡里的命名规格整套与设置页命名规格卡内容重复——**图一（`rename.html` 现命名规格整套）的全部编辑功能搬到设置页，设置页原那张旧卡整张换掉；`rename.html` 的重复命名规格区块整块删除，重命名页不再维护命名规格。** 本节逐条点名替换/废止的旧条文：

| 被废止/改写 | 原文位置 | 本节裁决 |
|---|---|---|
| 样例区保留、移位到测试区下、可点填入测试框 | §1 表「样例区」行、§6.2、§6.3、§6.4 排序、§9「样例区保留」勾选项 | **整段废止**。设置页不留样例区（本节 §12.2/§12.3），§9 该勾选项作废，以 §12.8 为准 |
| preview「每次防抖照发」的理由是兼带样例刷新 | §4 第 1 条 | 理由作废（不再刷样例）；**行为保留**：设置页仍每次防抖到期照发，不把 rename 页「模板没变且测试为空就跳过请求」（`rnSpecLastTplSent`）搬进来——见 §12.3 |
| 取消/保存后、`insertToken` 后「刷样例」 | §3.5 第 4 步、§5 两处 | 改读为「刷校验+测试结果」（同一次 preview 响应，不再读 `samples`） |
| 说明一行沿用现 `.sr-desc`  expanded 文案 | §3.2 第 2 条 | 改用图一 hint 原文（§12.2 第 3 项） |
| `rename.html` 本轮不动、两页同构共用 | 文首背景段、§8 | **反转**：rename 页的命名规格区块本轮整块删除（§12.4），从此只有设置页一张卡维护命名规格，rename §1~§10 以后只作设置页的历史出处引用 |
| `samples` 状态字段、`fillTest()` 方法 | §2 | 删除（§12.3） |

其余条文继续有效：§2 Alpine 红线四条、§3.1 标题行/开关组、§3.3 插入 bar+逐行列表+计数行、§3.4 开关等价、§3.5 插入落点（除第 4 步注记外）、§4 响应处理（只认 `valid/error/errorRow/test`）、§4.1 规则测试文案配色、§5 取消=还原快照与保存语义（除回调注记外）、§6.1 说明卡三条原文、§7 token 表与窄屏口径（`ns-samples*` CSS 删除见 §12.3）。**后端仍零改动**（§12.6 已复核）。

### 12.1 图一元素逐项落点（裁决总表，developer 照此施工，禁自由发挥）

| 图一元素（rename.html 现物） | 设置页（唯一维护点） | rename 页 |
|---|---|---|
| 处理流程行 | **不搬**（§12.5） | **保留原位**（`.rn-mode-row`，含「视觉模型在设置页配置」chip） |
| 状态pill / 使用内置乱码判定规则开关+? / 多模板支持 badge+? | 按 §3.1/§3.2 落到卡头与字段头（id 前缀 `ns-`） | 随区块整删 |
| 命名规格模板字段头 + 说明一行 | §3.2 落点，说明一行改图一 hint 原文（§12.2-3） | 随区块整删 |
| 点击插入占位符 bar（`{作者}`/`{描述}`） | §3.3，CSS 以 `ns-` 前缀抄 rename 现值（rename 副本本轮删除后设置页副本即唯一口径，禁两边各留一份） | 随区块整删 |
| 逐行模板列表（行号/镜面高亮/×删除/＋添加行）+ 已输入 N 条 + 格式正确/有误 | §3.3，Alpine 落法见 §2 红线 | 随区块整删 |
| 模板匹配规则与示例卡 | §6.1，三条原文照抄 | 随区块整删 |
| 规则测试（输入框+实时结果位） | §4.1 | 随区块整删 |
| 取消 + 保存配置 两钮 | §5（左副文右钮组，`保存后不自动重新扫描，重新扫描后生效` 保留） | 随区块整删；rename 页只留 `保存目录`（管 root/local_root/source，与 name_spec 无关，见 §12.4） |
| 错误行 | §4 错误行（`#vm-name-spec-err` 沿现 id，补 `role="alert"`） | 随区块整删 |
| 最近扫描真实文件名样例区 | **不存在**（旧设置页有，图一没有，本轮按 owner「全部换成图1」删除） | 不存在（本就没有） |

### 12.2 设置页命名规格卡最终结构（自上而下，与 §6.4 的差别仅为删样例区）

卡外壳沿现物：`<div class="card" x-data="nameSpecCard()" x-init="init()">`（settings.html:1599）。

1. **卡头** `.set-card-head`：icon-orb amber `#ic-check` + `st-text`（标题行：`.st-title`「命名规格」+ 状态 pill `#ns-spec-status`，三态规则/类名同 §3.1；副行 `.st-sub` 现文案「内置明确乱名优先判为异类；…」**一字保留**，不改 rename 页「列为」版）；右侧 `.st-aside` 开关组（「使用内置乱码判定规则」+ `#ns-spec-switch` + `?`，tooltip 全文同 §3.1）.
2. **模板字段头**：label「命名规格模板」+ badge「多模板支持」+ `?`（全文同 §3.2）。
3. **说明一行**（12px `--text-3`）：改用图一 hint 原文 `留空 = 使用内置乱码判定规则；一行一个模板，可写多个，符合任意一个就跳过，全不符才判异类交给 AI。`。现 `.sr-desc` 的 expanded 尾巴（「可用占位符 {作者} {描述}，其余字符…原样匹配」）**删除**——该信息已由第 4 项插入 bar 的尾注「支持字符原样匹配（含固定前缀、分隔符）」覆盖，留着是图一没有的第二遍说明。
4. **插入 bar**：`点击插入占位符：` + `{作者}`/`{描述}` 两 chip（`ns-token-*`，色值同 rename 现 `.rn-token-*`）+ 尾注，`@mousedown.prevent` 落点同 §3.5。
5. **逐行列表框** `.ns-tpl-box`（`x-ref="nsTplList"`）：x-for 行（行号+镜面/输入+删除钮，行 class/键盘行为同 §3.3）+ 添加行 `#ns-tpl-add` + 计数行（左 `#ns-spec-count`「已输入 N 条模板」，右 `#ns-spec-format` 三态同 §3.3）。
6. **错误行** `#vm-name-spec-err`（`role="alert"`，样式吃现 `.rn-error.ns-error`）。
7. **说明卡** `.ns-spec-guide`「模板匹配规则与示例」三条（§6.1 原文）。
8. **规则测试**：标题「规则测试」+ 副行「输入测试文本，实时验证匹配效果」+ `#ns-test-input` + 结果位 `#ns-test-result`（文案配色同 §4.1，`aria-live="polite"`）。
9. **底部行** `.row.set-actions`：左 `.set-mini`「保存后不自动重新扫描，重新扫描后生效」+ 右钮组 取消 `#ns-spec-cancel`（ghost）/保存配置 `#ns-spec-save`（primary，`Saving` 转圈同 §5）。

### 12.3 设置页 JS/CSS 连带删除与改写（在 §2/§3/§4/§5/§7 落法之上增量）

- **状态**：删 `samples`、`fillTest`；`preview()` 响应处理删 `self.samples = …` 一行，**前端不再读 `d.samples`**（后端照常返回，前端忽略；同理 `d.active` 继续不读，§1 已定）。网络失败分支删 `samples=[]`，只置 `valid=false/error/test=null`。
- **防抖行为保留、理由改写**：行输入与测试输入共用一个 `onInput()` 防抖 250ms、到期照发 preview（不引入 rename 的空测试跳过优化）。改写理由仅一句：设置页无样例刷新需求后该请求只剩校验+测试两用，照发是最简正确口径，省一次 POST 不值得在 Alpine 侧再养一份 `lastTplSent` 状态。
- **回调文案改写**：§3.5 第 4 步、`cancel()`、`save()` 成功分支三处「刷样例」一律改为「`preview()` 刷校验/测试结果」；`save()` 成功 `preview()` 后快照/编辑行不变（§5 原口径不变）。
- **DOM 删除**：现 `.ns-samples` 整块（含标题「用最近一次扫描的真实文件名试一下」、样例行 template、`.ns-empty` 空态提示「先到「乱码重命名」页扫描一次…」）整删，不留空态占位。删后 `samples.length` 相关 `x-show` 绑定零残留（grep 验收）。
- **CSS 删除**：`.settings-wrap .ns-samples/.ns-samples-title/.ns-sample/.ns-sample-name/.ns-empty` 五条（现 settings.html:118-122）整删；§7 已定的「删 `.ns-field` 对 textarea 的规则」不变。

### 12.4 rename.html 删除清单（`templates/rename.html`，按锚点删，不按行号缝补）

**删 DOM**：从注释 `<!-- 命名规格（图二重做，docs/spec-rename-template-redesign.md）：逐行模板列表 + 规则测试 -->` 起、到 `<div class="rn-spec-block" id="rnSpecBlock">…</div>` 的闭合 `</div>`止整删（其后紧跟 `<!-- 扫描来源：… -->` 注释，保留）。删除范围含：标题行（状态 pill `#rn-spec-status`、开关 `#rn-spec-switch`、两个 `?` 钮）、字段头+hint、插入 bar（`#rn-spec-insert-bar`）、列表框（`#rn-tpl-list`、计数行 `#rn-spec-count/#rn-spec-format`）、错误行 `#rn-spec-err`、说明卡 `.rn-spec-guide`、规则测试块（`#rn-test-input/#rn-test-result`）、两钮行 `#rn-spec-cancel/#rn-spec-save`。

**删 JS**（同一 `<script>` 内连续段）：顶部状态 vars（`rnSpecRows/rnSpecSaved/rnSpecBuiltin/rnSpecAllowEmptyOff/rnSpecValid/rnSpecErrLine/rnSpecSeq/rnSpecTimer/rnSpecLastTplSent/rnSpecLastFocusIdx` 及其注释段）+ 全部 `rnSpec*` 函数（`rnSpecEffective/rnSpecSerialize/rnSpecShowErr/rnSpecErrLineFromRow/rnSpecHighlightHtml/rnSpecSyncMirror/rnSpecRowEls/rnSpecFocusRow/rnSpecRender/rnSpecApplyErrLine/rnSpecRefreshDerived/rnSpecAfterEdit/rnSpecChanged/rnSpecTestName/rnSpecRenderTest/rnSpecPreview/rnSpecInsertToken/rnSpecToggleSwitch/rnSpecCancel/rnSpecSave/rnSpecLoadFrom`）+ 列表事件委托 IIFE（含测试输入监听，止于 `async function rnLoadCfg()` 之前）整删；并删 `rnLoadCfg()` 内一行调用 `rnSpecLoadFrom(c.name_spec || '');`（GET config 仍返回 `name_spec`，rename 页自此不读该字段，无报错）。**确认无其他调用点**：`rnSave()` 的 POST body 只有 `root/local_root/source`（已核现物），删后保存目录天然不带 `name_spec`。

**删 CSS**（页内 `<style>`）：`.rn-spec-block/.rn-spec-head/.rn-spec-err/.rn-spec-chips/.rn-spec-actions`（含 justify 版）、`.rn-spec-title-row/.rn-spec-title-main/.rn-spec-ico/.rn-spec-title-line/.rn-spec-title/.rn-spec-sub`、`#rn-spec-status.*`、`.rn-spec-switch-wrap`、`.rn-help-btn`（仅规格区两钮使用，grep 确认无他处）、`.rn-spec-field-head`、`.rn-spec-insert-bar/.rn-spec-insert-label`（含文件头那条重复定义的同名规则）、`.rn-spec-insert-note`、`button.rn-token-chip/.rn-token-author/.rn-token-desc`、`.rn-tpl-*` 全套（box/list/row/no/field/input/mirror/del/add）、`.rn-spec-footline`、`#rn-spec-count/#rn-spec-format(.fmt-ok/.fmt-err)`、`.rn-spec-guide*`、`.rn-test-block/.rn-test-row/.rn-test-result(.res-ok/.res-warn/.res-err/.rn-test-idle)`、以及 `@media (max-width:719px)` 内规格三条，连空行一并清掉，禁留注释墓碑。

**保留不动（rename 页其余功能零回归面）**：`.rn-config-card` 卡头（标题「规则配置」+ 副行「扫描来源目录与视觉模型拟名配置」+ key pill + 折叠钮）、**处理流程行 `.rn-mode-row`**（§12.5）、扫描来源行（NAS 下不渲染的既有条件不变）、云端/本地扫描目录双字段、卡脚 `.rn-config-foot`（key 状态 + `保存目录` 钮）、待重命名列表/扫描/拟名/撤销（§11 已验收形态）全部不动。副行文案「扫描来源目录与视觉模型拟名配置」与现物一致，保留二字不改（删规格后该行仍准确描述本卡剩余内容）。

**入口缺口（明示接受，不在本轮施工）**：删块后重命名页无任何「命名规格去哪改」的直达链接，只有处理流程行的「视觉模型在设置页配置」chip 指向视觉模型卡，用户需自行进设置找命名规格卡。本轮按「纯去重删除」收口不新增链；后续可选小步（单独立项）：设置页命名规格卡加 `id="set-name-spec"` 并在 `applyDeepLink()` 白名单加 `name-spec` 分支（同 `vision-model` 先例，先切 naming 分类再 `revealDeepCard`），rename 页处理流程行尾加一枚同款 chip「命名规格在设置页配置」链 `/settings#name-spec`。写在此处防遗忘，不许 developer 本轮顺手做。

### 12.5 处理流程行裁决：不搬进设置页，留 rename 页原位

- 任务口径里图一元素后的「处理流程行?」问号在此裁决：**不单独拷进设置页命名规格卡**。
- 理由三条：① 它是 rename 页的操作管线说明（编码修复→抽帧拟名→逐个确认），描述的动作发生在重命名页，设置页卡是静态配置项，搬入无操作对象、易误读为设置项；② 行尾 chip「视觉模型在设置页配置」是**跨页跳转**语义，搬到设置页内变成自指（文案在设置页里说「在设置页配置」自相矛盾）；③ owner 20:01 要去重的是命名规格编辑控件在两页各一份，处理流程行只在 rename 页出现一次，本就不在重复之列。
- 备选（仅当 owner 验收时明确要求搬才启用，不默认施工）：在设置页卡内标题行之下、字段头之上加一行静态文字 `处理流程：乱码编码修复 → 抽 4 帧拼图拟名 → 逐个确认（不删文件）`（**不带** chip、不可点），其余结构不变。

### 12.6 后端零改动复核（已核现物，developer/evaluator 照此验收）

- 保存是部分保存：`POST /api/rename/config`（`routers/rename.py:40-57`）对缺席字段走 `_opt()` 返回 `None`，`name_spec=None` 时 `services/rename_service.py:467-468` 保留已存值——故 rename 页 `保存目录`（不带 `name_spec`）与设置页 `保存配置`（只带 `name_spec`）互不覆盖，删 rename 侧维护面后无串写风险。`save_config` 对 `name_spec` 做 `.strip()` 后落盘（:475），空串=回内置。
- `POST /api/rename/spec/preview`（`services/rename_service.py:1457`）恒返回 `samples`，带 `name` 才回 `test`、非法回 `errorRow`+`test=null`——设置页本轮只消费 `valid/error/errorRow/test`，rename 页删块后该接口只剩设置页一个调用方，**仍零改动**（不收窄返回字段，防连带回归）。
- 判定链不变：扫描时后端 `load_config()["name_spec"]` 读唯一已存值（`classify_name` 内置优先），重命名页删编辑面不影响已存规格生效。

### 12.7 两页去重后最终结构

**设置页**（`设置 → 文件处理（naming）→ 命名规格` 卡，唯一维护命名规格处）：卡头（标题+状态pill+副标题 | 内置开关组）→ 字段头（模板+多模板支持+?）→ 说明一行（图一 hint）→ 插入 bar → 逐行列表框（含添加行+计数行）→ 错误行 → 模板匹配规则与示例卡 → 规则测试（输入+结果位）→ 底部行（左副文 + 取消/保存配置）。无样例区、无处理流程行。

**重命名页**（`规则配置` 卡 `.rn-config-card`）：卡头（标题+副行+key pill+折叠钮）→ 处理流程行（+视觉模型在设置页配置 chip）→ 扫描来源行（NAS 不渲染）→ 扫描目录字段组（云端/本地，NAS 只本地）→ 卡脚（key 状态 + 保存目录）。**无任何命名规格编辑元素**；命名规格的当前值只经后端扫描判定生效，本页不读不写。

### 12.8 更新验收清单（替代 §9 中已废止条目，其余条目照 §9；顺序 VPS ＞ NAS ＞ Windows，先推 vps1 给 owner 肉眼对照图一）

- [ ] **去重总验收**：设置页命名规格卡结构与 §12.2 九项逐项同序同名；页面内 grep 无 `#vm-name-spec`（textarea 已删）、无「保存命名规格」、无 `.ns-samples/.ns-empty` 元素与 CSS、无 `fillTest`、无 `d.samples` 读取；`保存配置` 在位。
- [ ] **rename 页删净（grep 证据附报告）**：`templates/rename.html` 全文无 `rn-spec-block`、`rnSpec`、`rn-tpl-`、`rn-test-`、`rn-token`、`#rn-spec-`、`点击插入占位符` 残留（CSS/JS/DOM 三处均无，含注释）；处理流程行、扫描来源、双目录字段、`保存目录` 钮健在。
- [ ] **互不覆盖回归（关键）**：设置页设规格 `{作者}-{描述}` 保存 → 去 rename 页改目录点 `保存目录` → GET `/api/rename/config` 的 `name_spec` 不变；再回 rename 页扫描，判定仍按该规格（异类名单与保存前一致）；反向在 rename 页保存目录不清空设置页规格。
- [ ] **设置页功能回归**：§9 的加载/逐行/插入占位符/开关等价/高亮/校验标红/计数/规则测试/取消保存/主题窄屏条目逐条照验（口径不变），其中 preview Network 只需见 `template+name` 往返，不再验样例刷新。
- [ ] **样例区已死**：设置页改模板时无任何真实文件名样例行出现；未扫描过的新环境进设置页也不出现「先去扫描一次」类空态提示（该文案随样例区一并删除）。
- [ ] **rename 页其余功能回归**：折叠/展开配置卡、切换扫描来源、选目录、扫描、拟名、撤销钮（§11）全正常；NAS 形态下配置卡只剩本地目录且无空行残留。
- [ ] **拨关空态点取消**：开关拨关、未输入任何模板时点 `取消` → 编辑行恢复保存前快照、开关与 pill 回到「开 / `使用内置规则`」；不许留下「开关关 + 已输入 0 条 + `使用内置规则`」的悬空态。
- [ ] **空态保存成功后再点取消**：空态直接点 `保存配置` 成功 → 存 `name_spec=""` 且开关自动回开（`builtin=true`、`savedTpl=""`）；此后点 `取消` 仍保持开关开、模板区为空，不把空态/旧编辑内容填回编辑行。
- [ ] `tests/` 同步：断言 `vm-name-spec`/`保存命名规格`/样例区文案的旧用例删除或改写到新结构与 rename 页无规格块断言；`tests/test_rename.py` 全绿。
