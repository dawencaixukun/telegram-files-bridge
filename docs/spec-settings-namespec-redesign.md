# 设置页「命名规格」卡图二重做规格（2026-12-31，templates/settings.html）

> **⚠ 2026-12-31 20:01 owner 合并裁决（覆盖本文件任何旧口径）**
>
> 「两边内容重复，把图一功能全部放到设置里，把设置里原有的都换成图 1 功能」→ **命名规则配置只留设置页这一份**：
> 1. 设置页本卡 = 图一同款「规则配置」卡：**处理流程静态行**（乱码编码修复 → 抽 4 帧拼图拟名 → 逐个确认（不删文件））+ 本文件 §2~§5 的命名规格编辑器整块（逐行模板 / 插入占位符 / 内置开关 / 模板匹配规则与示例 / 规则测试 / 取消·保存配置）。
> 2. 设置页原有的**样例区删除**（`.ns-samples` / `.ns-empty` 及 §6.2 的「样例区保留」裁决一并作废）——图一里没有它，试跑交给规则测试框；`samples` 字段后端照回、前端不再渲染。
> 3. **重命名页的 `#rnSpecBlock`（命名规格整块）与处理流程行删除**，改成一行只读摘要 + 去设置页链接，见 `docs/spec-rename-template-redesign.md` §14。
> 4. 新增深链 `#name-spec`：设置页 `applyDeepLink()` 加分支——`activate('naming', false)` + 滚到本卡（卡加 `id="name-spec-config"`，`scroll-margin-top:92px`），重命名页摘要里的「去设置修改 →」指它。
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
  会与下述编辑态打架。pill 三态按**编辑态**：`!valid` → `格式有误`（`st-error`：`--err` 字/`--err-bg` 底）；
  有效模板 ≥1 → `配置中`（`st-configuring`：`--amber` 字/`--amber-wash` 底/`--amber-line` 边）；
  有效模板 =0 → `使用内置规则`（`st-builtin`：`--text-3` 字/`--border` 边）。与开关永远同向（§3.4）。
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
    N=0 → `使用内置规则`（中性，不带 ✓ 不算错误）；N≥1 且 `valid` → `✓ 格式正确`（`--ok`，`fmt-ok`）；
    `!valid` → `✗ 格式有误`（`--err`，`fmt-err`）。N 为前端对 rows 的计数（允许），合法性只认服务端（§4）。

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
- [ ] 高亮：`{作者}`/`{描述}` 行内 token 色、其余普通色，深浅两主题可读；复制文本无富文本残留。
- [ ] 校验与标红：写 `{名名}` → 红字错误行显示服务端原文（含有效序行号）、`✗ 格式有误`、`保存配置` 禁用、对应有效行红边（只认 `errorRow`）；模板含空行时行号为有效序（空行不占号）；前端无解析 error 文案行号代码（grep 证据）；网络失败红字+保存禁用、不显示 ✓。
- [ ] 计数：空行不计数/不报错/保存串中不存在；行内空格不丢（`{作者} {描述}`）；重复行不去重。
- [ ] 规则测试（防假判定）：模板 `{作者}-{描述}\n优优-{描述}`、测 `优优-夏日海滩.jpg` → 绿 `匹配成功（符合模板 2：优优-{描述}）`；测 `乱码123xyz` → 琥珀 `判定为异类 → 将交由 AI 处理`；模板 `{描述}` 测 `ScreenRecording_20250101-123456.mp4` → 琥珀带 `（内置乱名命中）`；空模板测 `优优-夏日海滩.jpg` → 绿 `内置规则未命中…`（无「符合模板」）；测 `IMG_1249.MP4` → 琥珀。测试文本空/模板非法时不出绿黄；改模板后 250ms 内结果跟随编辑态刷新；Network 能见 preview 请求带 `template`+`name`。
- [ ] 样例区保留：扫过描后样例区在测试区下方显示真实文件名 + `✓符合规格，跳过`/`✗异类，交给 AI`（随编辑实时刷新）；未扫描时空态提示在；点样例名 → 测试框填入该名且结果位出判定（此判定走 `test` 字段，非 chip 冒充）。样例区存在不算「图二外多余元素」回归（§6.2 已裁保留）。
- [ ] 取消/保存：改行点 `取消` → 行/开关/pill 恢复已保存值、测试清空、无保存请求；`保存配置` 只发 `{name_spec: 序列化值}`、成功 toast `规格已更新，重新扫描后生效`、重进页面读回同值；服务端拒存（直发非法）→ 显示 message、保存禁用、已存值不变；保存不触发扫描；还原内置路径通（拨开→保存→重进为内置）。
- [ ] 主题与窄屏：深、浅两主题截图无图二 Hex 硬编码、绿/黄/灰三态可读；≤767px 开关组整行、测试上下堆叠、底部钮不重叠不溢出；键盘 Tab 可达所有行与钮、focus 环可见；设置页其它卡（视觉模型/代理等）不受新 CSS 污染（截图回归一屏）。
- [ ] 回归：`tests/test_rename.py` 全绿（含同步的新 DOM 断言）；rename 页形态不变（抽查其命名规格区仍正常）；VPS 先行、NAS 同 DOM 抽查、Windows 冒烟过一遍本卡保存往返。
