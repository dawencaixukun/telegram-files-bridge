# 命名规格重做（图二落地规格，2026-12-31 owner 图二）

落点选择（二选一，已选）：**新开本文件** `docs/spec-rename-template-redesign.md`。
本文件**覆盖** `docs/spec-rename-ux-and-upload-limit.md` §①（旧「单个 textarea」口径作废）；
旧文件 §②③④④b⑤⑥⑦⑧ 不动、不受影响。

参考：图二 `qcclip-image-ZMaBuJ.png`（浅色稿，仅取结构/文案/交互，颜色一律落站内 token）；
现行图一为 `templates/rename.html` 的 `.rn-spec-block`（单个 textarea `#rn-spec`）改造前对照。

## 0.1 两处矛盾裁决（2026-12-31 designer 钉死，覆盖下文任何旧表述）

evaluator 实测发现本规格两处自相矛盾，现裁决如下（developer/evaluator 按此实现与验收，不再二选一讨论）。注：developer 19:05 已先行把两处口径写入 §2.1/§4/§5.2/§10 草案，本裁决确认该方向并补齐下列缺口，草案与本节冲突处以本节为准：

**裁决一：「符合模板 N」的 N = 最具体命中，非第一条命中，非最后一条命中。** 多条模板都命中同一文件名时，取字面量字符数最多的一条（定义与平手规则见 §5.2）；平手取最早一条。理由：第一条命中会让图二示例报模板 1（`{作者}` 恰好等于优优），与图二及 §10 清单的「模板 2：优优-{描述}」冲突，改预期到模板 1 等于放弃图二展示语义；取「最后一条命中」在两行交换顺序后会报到泛模板（`{作者}-{描述}`），同样不对。此口径**只影响规则测试里「符合模板 N」的展示归属**，扫描判定（`classify_name`/`spec_matches`「任意一条命中即合规」）一字不动。

**裁决二：行号以「后端报有效序 + 结构化 `errorRow`」为准，前端不解析文案。** `spec_error()` 的行号 = trim 去空行后该行在有效模板中的序号（1-based，空行不占号）；只要有错就带 `第N行：` 前缀（哪怕只有一条有效行——旧「单行无前缀」口径作废，设置页单行错误文案自此也带 `第1行：`，属预期内文案变更，见 §9 回归口径）。`spec_preview()` 在 `valid=false` 时与 `error` 并列返回 `errorRow`（整数，有效序行号，与 `error` 文案中的 N 同源同值）；`valid=true` 时 `errorRow=null`。前端标红只认 `errorRow` 并经有效行映射落到视觉行，**不许**从错误文案正则解析行号（开发者当前前端草案中的文案解析须删掉，验收以 grep 为据）。理由：只改后端文案编号仍留「文案即接口」的脆弱点；结构化字段让定位与文案解耦，且设置页只显示文案、不做行定位，唯一影响是行号数字口径变化，无功能回归（细则见 §2.1/§4/§9）。

## 0. 不变项（硬约束，developer 不许改）

| 项 | 口径 |
|---|---|
| 后端存储字段 | 仍只有配置键 `name_spec`（一个多行字符串，一行一个模板），不新增字段、不迁移老配置 |
| 模板语义 | `{作者}` / `{描述}` 占位符，其余字符原样匹配（分隔符 `-—–` 两侧空格放宽是既有后端口径 `services/rename_service.py:_spec_literal_pat`，不动）；符合任意一条即合规，空模板 = 用内置规则 |
| 判定顺序 | `classify_name()` 既有顺序：**内置明确乱名优先判异类**（命中内置规则即使合规模板也不放行，2026-12-29 裁决，`tests/test_rename.py:1122` 已有此例），内置未命中才看规格，不合规格 → 判异类交 AI。图二副标题「内置明确乱名优先列为异类；其余不符合规格的也算异类，交给 AI 按规格拟名」就是这句，不许改成「关掉开关就不用内置规则」 |
| 保存接口 | 仍走现有 `POST /api/rename/config` 只提交 `{name_spec}`（`routers/rename.py:rename_config_save`，非法时现行逻辑「不保存任何字段、保留旧值」原样保留） |
| 形态 | VPS / NAS 同一 DOM、同一交互（本区块无 `_nas` 条件分叉）；优先级仍 VPS > NAS > Windows |

本轮**只改前端结构与校验/测试交互**，加一个服务端判定字段（§5）。~~设置页已有的命名规格卡本轮不动~~ —— **已作废**：2026-12-31 19:58 owner 看图二追问设置页没改，见 §13（同一套编辑器同时落到设置页，后端/存储仍不变）；§5 的接口扩展仍须向后兼容。

## 1. 页面结构（替换 `.rn-spec-block`，自上而下）

位置仍在重命名页配置卡内、原 rn-spec-block 所在处（`rn-mode-row` 之下、扫描来源行之上）。删除旧 textarea `#rn-spec`、旧「保存命名规则」/「还原内置规则」两个按钮、旧预置 chips（`{作者}-{描述}` 等整串预置作废）。新结构：

```
┌ 命名规格  [状态badge]                         (开关·) 使用内置乱码判定规则 (?) ┐
│ 内置明确乱名优先列为异类；其余不符合规格的也算异类，交给 AI 按规格拟名          │
│ 命名规格模板 [多模板支持] (?)                                                   │
│ 留空 = 使用内置乱码判定规则；一行一个模板，可写多个，符合任意一个就跳过，        │
│ 全不符才判异类交给 AI。                                                       │
│ ┌ 点击插入占位符： [{作者}] [{描述}]  支持字符原样匹配（含固定前缀、分隔符） ┐ │
│ ┌──────────────────────────────────────────────────────────────────────┐ │
│ │ 1  {作者} - {描述}                                              × │ │
│ │ 2  优优-{描述}                                                  × │ │
│ │ 3  + 点击添加新模板规则…                                              │ │
│ └──────────────────────────────────────────────────────────────────────┘ │
│                                          已输入 2 条模板   ✓ 格式正确        │
│ [错误行 #rn-spec-err，仅非法时显示]                                          │
│ ┌ 💡 模板匹配规则与示例 ───────────────────────────────────────────────┐ │
│ │ • 多行匹配：… • 占位符规则：… • 示例：…                               │ │
│ └──────────────────────────────────────────────────────────────────────┘ │
│ ┌ 规则测试 ─────────────────────────────────────────────────────────────┐ │
│ │ 输入测试文本，实时验证匹配效果                                        │ │
│ │ [优优-夏日海滩.jpg              ] [✓ 匹配成功（符合模板 2：优优-{描述}）]│ │
│ └──────────────────────────────────────────────────────────────────────┘ │
│                                              [取消] [保存配置]              │
└────────────────────────────────────────────────────────────────────────────┘
```

### 1.1 标题行
- 店标图标沿用区块现有图标位（图二的盾形图标用站内已有 SVG 图标集里最接近的一个，不新引图片）。
- 标题 `命名规格`（15px / 600 / `var(--text-1)`）+ 状态 badge `#rn-spec-status`（chip 样式），文案按**当前编辑态**实时切换（见 §3），不是已存态：
  - 有 ≥1 条有效模板且校验通过 → `配置中`（琥珀：`var(--amber)` 字、`var(--amber-wash)` 底、`var(--amber-line)` 边）；
  - 空模板（内置模式）→ `使用内置规则`（中性，`--text-3` 字 / `--border` 边）；
  - 校验非法 → `格式有误`（`--err` 字 / `--err-bg` 底）。
- 副标题一行（12px，`var(--text-3)`）：`内置明确乱名优先列为异类；其余不符合规格的也算异类，交给 AI 按规格拟名`。
- 右上开关：复用全站 `.switch` 组件（`static/css/main.css:1526`，`<label class="switch"><input type="checkbox" role="switch"><span class="track"></span></label>`），标签 `使用内置乱码判定规则`（13px，`--text-2`），后跟 ⓘ 按钮（`title`/tooltip 文案见 §3）。

### 1.2 模板字段头与说明
- 字段标签 `命名规格模板`（复用 `.rn-field-label`）+ badge `多模板支持`（中性 chip）+ `?` 圆钮（`aria-label="多模板支持说明"`，点击/聚焦弹同一 tooltip，不跳转）：
  tooltip 全文：`留空 = 使用内置乱码判定规则；一行一个模板，可写多个，符合任意一个就跳过，全不符才判异类交给 AI。`
- 标签下一行说明（12px，`--text-3`）：`留空 = 使用内置乱码判定规则；一行一个模板，可写多个，符合任意一个就跳过，全不符才判异类交给 AI。`（与图二一致，不再重复举例、不写第二遍 hint）

## 2. 逐行模板列表（替代 textarea）

### 2.1 行模型与序列化（唯一口径）
- 编辑态数据 = 行数组 `rnSpecRows: string[]`（每行对应一个 `<input>`）。页面加载时由已存 `name_spec` 按行拆入（`split('\n')`），**永远至少渲染一行编辑行 + 底部一行「添加行」**。
- **空行忽略**：每行两端空白在一切出口（计数、校验、规则测试、保存）先 `trim`，trim 后为空的行**整体忽略**（不报错、不计数、保存时不写进字符串）。行内空格保留（如 `{作者} {描述}`、`七崽 - Cos` 的分隔符空格是模板本体，不许压扁）。
- 序列化（保存/校验/测试共用一个函数）：`rows.map(trim).filter(非空).join('\n')` → 就是提交给后端的 `name_spec` / `template`。这与后端 `spec_templates()` / `spec_error()` 的「按行 strip、跳空行」完全一致。
- 重复行不去重（后端也没去重），原样计入「已输入 N 条」。
- 行号 = 视觉行序（含中间空行，供定位编辑）；但**「符合模板 N」的 N 是有效模板序**（trim 去空后的第几个，与底部计数同序）。校验报错的「第N行」**一律是有效序**（trim 去空后的第几个），两处同序，不许对不上。
- **后端配合改（本轮必做）**：`services/rename_service.py:spec_error()` 现在报物理行号（含空行）且单行非法不带前缀。本轮改成：行号 = 有效序（`todo` 枚举序，空行不占号）；**只要有错就带 `第N行：` 前缀（哪怕只有一条有效行）**。这是文案变更：设置页旧卡片同接口会看到新文案，属预期内回归，developer 提交说明写明，并更新 `tests/test_rename.py` 里断言旧物理行号/无前缀的用例（不许删覆盖）。
- **结构化定位字段（本轮必做，禁止前端解析文案）**：`spec_preview()` 响应在 `valid=false` 时新增 `errorRow`（整数，有效序行号）与 `error` 并列返回；`error` 文本仍是给人看的全文（含 `第N行：`）。前端标红只认 `errorRow`，**不许**从文案正则解析行号（文案一改就错位）。`errorRow` 怎么定位：复用 `spec_error` 校验逻辑时同步算出出错行的有效序（实现上让 `spec_error` 返回结构化结果或加内部函数，`error` 拼装不变）；`valid=true` 时 `errorRow=null`，`valid=false` 时 `errorRow` 必为 ≥1 的整数且与 `error` 文案中的 `第N行` 同源同值，不许两处各算一遍。无 `name` 的旧调用（设置页）响应多出 `errorRow` 字段不破旧字段，设置页不读该字段即可。

### 2.2 每行渲染
- 行容器：左行号（12px mono、`--text-3`、tabular-nums）、中输入、右删除钮 `×`。
- 输入框：单行 `<input class="input">`（`autocomplete=off spellcheck=false`，`aria-label="第N条模板"`）。`{作者}` / `{描述}` **chip 高亮（纯视觉）**：用「透明字 input + 背后镜像层」做（input 文字设透明、caret 用 `--text-1`，背后 `<code>` 镜像同步文本与横滚值，`{作者}` 段染 `--brand` 字 + `--brand-wash` 底、`{描述}` 段染 `--violet` 字 + `color-mix(in srgb, var(--violet) 14%, transparent)` 底，其余字符 `--text-1`，字体/字号/内边距与 input 完全一致防错位）。高亮只认成对的 `{作者}` / `{描述}`，多余 `{` `}` 按普通字符显示。高亮层 `pointer-events:none`、不进 DOM 文本语义（`aria-hidden`），不许用 contenteditable（粘贴富文本/回车行为失控）。
- 当前聚焦行整行染 `--brand-wash` 浅底（图二第 2 行浅蓝即此效果）；非法行（§4 报错定位到该行时）描 `--err` 边。
- 删除钮：ghost `×`（`aria-label="删除第N条模板"`），桌面端 hover / focus-within 时显形，触屏（`@media (hover:none)`）常显；点击删行**无二次确认**，焦点移到上一行末尾（无上一行则下一行/添加行）。删空最后一行内容不删行结构——行还在（空行），只是不再计数（§2.1）。

### 2.3 添加行与键盘
- 底部恒有一行添加行：`+ 点击添加新模板规则…`（灰字，`--text-3`，整行可点、hover 手型）。点击 → 在其上方插入一个新空编辑行并聚焦（添加行仍留作最后一行）。开关开启（内置模式）时添加行置灰禁用、不可点（§3）。
- 编辑行内按 **Enter** = 新增下一行并聚焦（`preventDefault`，绝不触发任何保存）。**Backspace 在空行** = 删该行并把焦点和光标落到上一行末尾；非空行 Backspace 只删字符。
- 从添加行直接打字路径只有点击（不许在添加行里直接变输入框，避免双输入源）。
- 打字时**不许整列表重渲染**（丢光标）：输入只同步本行镜像高亮 + 底部状态/计数；增删行、取消还原、开关切换才允许重渲染。

### 2.4 底部计数与格式状态（列表框内下沿，右对齐一行）
- 左：`已输入 N 条模板`（N = 有效模板数，`--text-3`；N=0 显示 `已输入 0 条模板`）。
- 右：格式状态 `#rn-spec-format`：
  - N=0 → `使用内置规则`（中性灰，**不带 ✓ 也不算错误**，空模板合法）；
  - N≥1 且服务端校验通过 → `✓ 格式正确`（`--ok`）；
  - 非法 → `✗ 格式有误`（`--err`），详情走下方错误行（§4）。
- 判定来源只有服务端校验结果（§4），前端不许自己数括号判合法。

### 2.5 点击插入占位符
- 插入 bar（独立浅底行，`--surface-2` 底 / `--border-subtle` 边 / 圆角 `--radius-md`）：标签 `点击插入占位符：`（`--text-3`）+ 两个 chip 钮 `{作者}`、`{描述}`（token 色同 §2.2，`cursor:pointer` + hover 下划线/描边）+ 尾注 `支持字符原样匹配（含固定前缀、分隔符）`（`--text-3`）。**只有这两个 token chip，不要恢复旧的整串预置 chip**（`{作者}-{描述}` 等）。
- 点击行为（口径定死）：
  1. 插入到**当前聚焦编辑行**的文本光标处（选区 start..end 处替换），光标停在插入 token 之后，不换行、不新建行；
  2. 没有任何编辑行聚焦时（点 bar 前焦点在别处）→ 落到已加载以来的**最后聚焦行**，该行不存在则落到第一条空行（都没有则最后一行），追加在该行**末尾**；
  3. 目标是添加行（尚无编辑行）→ 先按 §2.3 建一行空编辑行再插入并聚焦；
  4. 插入只写 token 本身，不自动补 `-` 或空格（分隔符由用户自己打，契合「原样匹配」）；不自动保存；插入后触发一次防抖校验+测试刷新（§4/§5）。
- 内置模式（开关开）时插入 bar 置灰禁用（§3）。

## 3. 「使用内置乱码判定规则」开关语义

开关**没有后端字段**，它是「有效模板为空」的编辑态别名，单一事实源 = 行数组：

- **开（checked）⇔ 有效模板数 N=0**。校验/保存的序列化结果恒为 `""`。
- **关 ⇔ N≥1**。用户在任意编辑行打出第一个非空字符 → 开关自动变关；把所有行删空 → 自动变开。开关据此派生回显，不单独存状态。
- **手动拨到开**：把编辑行全部清空（只剩一行空行 + 禁用添加行），模板区（编辑行、插入 bar、添加行、删除钮）整体**置灰禁用**（`disabled` + `opacity` 走 `--text-3` 系，不许只变灰但还能编辑）。**此操作会丢弃当前未保存的编辑行内容**（单向，不弹确认）；想找回的是「已保存值」走取消（§6），未保存的编辑救不回来——这是本规格的明示取舍，toggle 两下不许假装恢复。
- **手动拨到关**：模板区恢复可编辑，焦点落到空编辑行；不预填任何模板。
- ⓘ tooltip 全文（把易误解处写死）：`开：只用内置乱码判定规则（下方模板不生效，保存后清空自定义模板）。关：内置明确乱名仍优先列为异类，其余文件按下方模板判定，不符合模板的交给 AI。`
- 与现有「留空=内置」关系：开关开 = 留空，两者是同一件事的两种入口（拨开关 / 删空行 / 保存空串），loading 时已存 `name_spec=""` 即显示开。§1.1 状态 badge 与开关必须永远同向（`配置中`⇔关，`使用内置规则`⇔开），不一致即 bug。

## 4. 校验状态（沿用现有回路，只换数据源）

- 数据源不变：`POST /api/rename/spec/preview`，请求体 `template` = §2.1 序列化字符串；防抖 250ms；用序号（现有 `rnSpecSeq` 模式）丢弃过期响应——只认最后一次。
- 响应 `valid`/`error` 现有字段照旧用：`valid=false` → 错误行 `#rn-spec-err`（`role="alert"`）显示服务端原文（如 `第2行：不认识的占位符 {名}，只支持 {作者} {描述}`），`✗ 格式有误`，保存钮禁用，并把有效行标红边（只认响应新增字段 `errorRow` 的有效序值；`errorRow` 缺失时只显示错误行不标行，不许解析文案）。工具提示/网络失败 → 错误行显示 `校验失败：网络错误 …`，保存钮禁用（与现有行为一致，不许失败时按正确处理）。
- 校验通过（或 N=0）→ 铲除错误行与红边、恢复 `✓ 格式正确` / `使用内置规则`、保存钮可用。

## 5. 规则测试（实时判定，服务端为准，不许前端造假）

### 5.1 判定方裁决：服务端接口
**否决「前端复刻同一套匹配逻辑」**：后端匹配不只是 `{作者}`→正则一句话（作者段禁 `-—–` 且须含非空白、`{描述}` 为 `.+`、分隔符两侧空格放宽、剥扩展名+整串锚定、副本尾剥离、**内置规则优先于模板**这一整套 `classify_name`）。前端复刻必然漂移，图上绿/黄会和真实扫描判定对不上。前端只许做两件与判定无关的事：§2.4 计数、§2.2 高亮渲染。**执行层验收会在 JS 里 grep 正则匹配/模板判定代码，出现即打回。**

### 5.2 接口扩展（在现有 preview 上加，不新增接口）
- 请求：`POST /api/rename/spec/preview`，body 新增可选 `name`（测试文本）。只传 `template` 的旧调用（设置页）判定与旧字段（`ok/valid/active/samples`）不变；`error` 文案行号口径按裁决二变更（有效序 + 只要有错必带 `第N行：`，含原单行无前缀情形），并多出 `errorRow` 字段——设置页只原样显示 `error`、不读 `errorRow`，回归口径见 §9。
实现：`services/rename_service.py:spec_preview()` 加可选参数 `name: Optional[str] = None`；`routers/rename.py:rename_spec_preview` 透传 `body.get("name")`。判定**必须复用** `classify_name()` 与逐条 `_spec_matches_one()`，不许重写正则：
  ```
  tpls = spec_templates(tpl)
  if name 为空(trim 后): test = null
  elif 模板非法: test = null（valid/error 已在顶层，测试区不给判定）
  else:
    cat = classify_name(name, tpl)          # None=放行 / "spec"=规格不合 / 其余=内置细分原因
    matched = [i for i,t in enumerate(tpls) if _spec_matches_one(name, t)]
    idx = 命中里「字面量字符数最多」那条的下标（1-based，tpls 有效序）；字面量字符数 = 模板去掉 `{作者}`/`{描述}` 占位符后剩余字符数（trim 后计）；平手（字面量字符数相同）取第一个命中（下标最小）。无命中则 null
    # 裁决理由：`优优-{描述}` 比 `{作者}-{描述}` 更具体（字面量 3 > 1），图二示例要报模板 2；总体判定（match/spec_miss）仍是「任意一条命中即合规」，本规则只决定「符合模板 N」报哪一条，不改变 classify_name 语义
    cat == None        → result="match"（tpls 非空，idx 必有值）或 "builtin_clean"（tpls 空）
    cat == "spec"      → result="spec_miss"
    其余 cat 非空       → result="builtin_hit"，category=cat（idx 照常算出供调试，UI 不用）
  ```
- 响应新增字段（旧字段 `ok/valid/active/error/samples` 全保留）：
  `test: null | {name, result: match|spec_miss|builtin_hit|builtin_clean, matchedIndex, matchedTemplate, category}`
- 后端单测（`tests/test_rename.py` 补）：模板 `{作者}-{描述}\n优优-{描述}` + 名 `优优-夏日海滩.jpg` → `match, index=2`；名 `乱码123xyz` 对同模板 → `spec_miss`；**内置优先**：模板 `{描述}` + 名 `ScreenRecording_20250101-123456.mp4` → `builtin_hit` 且 `category="recording"`（模板再合规也黄）；空模板 + `优优-夏日海滩.jpg` → `builtin_clean`；空模板 + `IMG_1249.MP4` → `builtin_hit/serial`；非法模板 → `test=null` 且 `valid=false`；不带 `name` 的老请求判定与旧字段与改造前一致（设置页回归，`error` 行号口径除外，见裁决二）。裁决一专项（必补）：两行交换顺序模板 `优优-{描述}\n{作者}-{描述}` + 名 `优优-夏日海滩.jpg` → `match, matchedIndex=1, matchedTemplate="优优-{描述}"`（证明取字面量最长条、非最后命中；注此时最长条恰在第 1 行）；平手专项：模板 `{作者}-{描述}\n{描述}-{作者}` + 名 `小明-海滩.jpg` → 两条字面量同长（均为 `-`）且都命中 → `matchedIndex=1`（最早条）。字面量字符数按 `spec_templates()` 返回的 trim 后模板计：去掉成对 `{作者}`/`{描述}` 后的剩余长度，不成对的 `{`/`}` 按字面字符计入。

### 5.3 测试区渲染（一个输入 + 一个结果位，不做图上的双输入框）
- 标题 `规则测试` + 副行 `输入测试文本，实时验证匹配效果`。输入框 `#rn-test-input`（单行，`placeholder="如：优优-夏日海滩.jpg"`，`aria-label="规则测试文本"`）。
- 防抖 250ms，与 §4 合并为**同一次** preview 请求（`{template: <序列化>, name: <测试文本>}`），共用序号防乱序。测试用的是**未保存的编辑态模板**，不是已存配置。输入 trim 后为空 → 结果位清空、显示弱提示 `输入文件名后实时显示判定结果`（`--text-3`），不发请求。
- 结果位 `#rn-test-result`（`aria-live="polite"`，固定最小高度防跳动）按服务端 `test.result` 渲染，文案写死：

  | result | 显示 |
  |---|---|
  | `match` | `✓ 匹配成功（符合模板 {matchedIndex}：{matchedTemplate}）`，绿：`--ok` 字 / `--ok-bg` 底 |
  | `builtin_clean` | `✓ 内置规则未命中 · 正常文件名（不交 AI）`，绿（不许写「符合模板」——此时无模板） |
  | `spec_miss` | `⚠ 判定为异类 → 将交由 AI 处理`，琥珀：`--warn` 字 / `--amber-wash` 底 / `--amber-line` 边 |
  | `builtin_hit` | `⚠ 判定为异类 → 将交由 AI 处理（内置乱名命中）`，琥珀 |
  | 模板非法 / 网络失败 | 只显示红字原因（`请先修正模板格式` 或网络错），绝不显示绿/黄判定 |

- 桌面布局：输入框与结果位左右并排（输入 flex:1，结果位定宽跟随内容）；窄屏（<720px）上下堆叠。

## 6. 取消 / 保存配置

- 两钮落在命名规格区块底部右对齐：`取消`（ghost）+ `保存配置`（primary）。删除旧「保存命名规则」「还原内置规则」钮——还原内置的新路径 = 拨开开关（或删空所有行）→ 保存配置。提交说明写明此行为变更。卡片底原有 `保存目录` 钮（`#rn-config-foot`）不动、保持独立：`保存配置` 只存 `name_spec`，不顺带存目录。
- `取消` = 还原已保存值（不是清空）：把加载时/上次保存成功时的快照重新拆行渲染，开关/badge/计数随派生规则重置，测试文本清空、结果位清空，错误行与红边清除，并对还原值立即跑一次校验刷新格式状态。不弹确认。
- `保存配置`：序列化 → `POST /api/rename/config {name_spec}`（现有接口）。校验未过/失败中时禁用。成功 → 快照更新，toast+页内文案沿用 `命名规格已更新，重新扫描后生效`；失败 → 错误行显示服务端 `message`，编辑行保留、快照不变。保存接口响应不带 `errorRow`，此路径不解析 `message` 中的行号标红边（标行只认 preview 响应的 `errorRow`）。保存不自动触发扫描。

## 7. 说明卡（静态，不做折叠）

浅底卡（`--surface-2` 底 / `--border-subtle` 边 / `--radius-md`），标题 `模板匹配规则与示例`，三条照图二原文（12px，`--text-2`）：

- `多行匹配：一行一个模板，符合任意一个规则即视为合规（跳过 AI 重命名）`
- `占位符规则：{作者}、{描述} 会自动识别对应字段，其他字符（如连字符、固定前缀等）原样严格匹配`
- `示例：输入‘优优-{描述}’，将匹配‘优优-风景照’、‘优优-人像’等名称`

（注：UI 沿用图二原文，后端「分隔符两侧空格放宽」既有口径本轮不动，developer 不要为此改 `_spec_literal_pat`。）

## 8. 主题与响应式

- 图二浅色稿一律落 token：底 `--surface-1`/`--surface-2`，边 `--border`/`--border-subtle`，字 `--text-1/2/3`，强调 `--brand`/`--brand-wash`，成功 `--ok`/`--ok-bg`，警告 `--warn`/`--amber-wash`/`--amber-line`，错误 `--err`/`--err-bg`。不许把浅色稿 Hex 写进 CSS。深/浅两主题都要过。
- 圆角：外层沿用配置卡圆角，内嵌行/卡 `--radius-md`，badge `--radius-pill`。
- <720px：标题行开关换行到标题下右对齐，插入 bar 允许换行，测试输入与结果上下堆叠，计数/格式行与底部按钮不挤压。长模板行内横滚，不断行。

## 9. 实现落点（给 developer）

- `templates/rename.html`：删 `#rn-spec` textarea 及 `rnSpecPreset` 整串预置逻辑；新增 §1~§3、§6 DOM（id 固定：`#rn-tpl-list`、`#rn-tpl-add`、`#rn-spec-switch`、`#rn-spec-status`、`#rn-spec-count`、`#rn-spec-format`、`#rn-spec-err`（复用）、`#rn-spec-cancel`、`#rn-spec-save`（复用 id）、`#rn-test-input`、`#rn-test-result`）；JS 现有 `rnSpecPreview/rnSpecOnInput/rnLoadCfg/rnSpecSave` 改数据源为 §2.1 序列化函数 + §5.2 带 `name` 的请求。旧 `rnSpecReset` 删除，其能力由 §3+§6 覆盖。
- `services/rename_service.py`：`spec_preview()` 按 §5.2 扩展（裁决一：命中里取字面量字符数最多一条，平手取最早）；`routers/rename.py` 透传 `name`。另按裁决二：`spec_error()` 行号改报有效序（trim 去空行后枚举）且只要有错必带 `第N行：` 前缀（含单行），并让 `spec_preview()` 在 `valid=false` 时返回同源的 `errorRow`、合法时 `errorRow=null`（实现上抽结构化结果共用，`error` 文案拼装不变）。保存接口经 `spec_error()` 返回的 `message` 行号口径同步变更，仅文案数字变化。`classify_name`/`spec_matches` 判定语义、存储格式零改动。设置页 `templates/settings.html` 本轮不改 DOM/JS：其单行非法文案自此带 `第1行：` 前缀、多行带空行时行号为有效序，均属裁决二预期变更，不算回归失败；结构化 `errorRow` 新字段设置页不读即可。
- `tests/test_rename.py`：断言旧 textarea/旧按钮文案（`保存命名规则` 等）的用例同步改到新 DOM/文案（不要为了过测试保留旧元素）；补 §5.2 的 `test` 单测（含裁决一交换顺序与平手两专项）；`spec_error` 单测补裁决二四例：`{作者}-{描述}\n\n{服装}-{描述}` → `第2行：不认识的占位符 {服装}，只支持 {作者} {描述}` 且 `errorRow=2`；`\n{服装}-{描述}\n优优-{描述}` → `第1行：…` 且 `errorRow=1`；单有效行带前后空行 `\n{服装}-{描述}\n` → `第1行：不认识的占位符 {服装}，只支持 {作者} {描述}`（旧无前缀断言更新、不许删覆盖）；合法时 `errorRow=null`；保留 `classify_name` 内置优先既有例不许动。

## 10. Evaluator 验收清单（逐条勾）

结构与范围
- [ ] rn-spec-block 已换为 §1 结构（标题+状态 badge+开关 / 模板头+`多模板支持`+`?` / 插入 bar / 逐行列表 / 计数行 / 说明卡 / 规则测试 / 取消·保存配置 同页可见）；旧 textarea、整串预置 chip、「保存命名规则」「还原内置规则」按钮均不存在（DOM 查 `#rn-spec`、`rnSpecPreset`、旧文案）。
- [ ] VPS 与 NAS 两形态 DOM 一致、无 `_nas` 分叉；设置页命名规格卡改造后仍可用（发无 `name` 请求拿旧字段，忽略新增 `errorRow`）；设置页单行非法错误文案为 `第1行：…`（裁决二预期变更）、合法判定与拒存行为不变，不按旧无前缀文案判回归失败。

逐行列表
- [ ] 加载已存 `name_spec="{作者}-{描述}\n优优-{描述}"` → 两行编辑行 + 一行添加行；点添加行出现新空行且焦点在新行；在任一行按 Enter 新行并聚焦。
- [ ] 点插入栏 `{作者}`：有聚焦行时插入该行光标处；无聚焦时落最后聚焦行/末尾；选区选中文字时替换选区；不自动保存、不新增行。
- [ ] 空行（纯空格/空）不计数、不报错、保存后字符串中不存在；行内空格（如 `{作者} {描述}`）保存不丢失；计数 `已输入 N 条` 与有效行一致。
- [ ] 删除：点行尾 `×` 删行无确认、焦点不丢；空行 Backspace 删行回上一行行尾。删到全空 → 开关自动开、状态变 `使用内置规则`、格式状态为中性非错误。
- [ ] `{作者}`/`{描述}` 在行内有 token 色高亮、其余字符普通色，深浅主题均可读；复制出的文本无富文本残留。

开关与状态
- [ ] 有模板时状态 badge=`配置中`、开关=关；删空后 badge=`使用内置规则`、开关=开，两者永远同步。
- [ ] 拨开关到开：模板区（含插入 bar、添加行、删除钮）不可编辑、置灰，保存得 `name_spec=""`；拨到关：可编辑且焦点在空行；带未保存修改拨开再关不假装恢复旧编辑。
- [ ] ⓘ tooltip 与 `?` tooltip 文案与规格逐字一致。

校验与计数
- [ ] 写 `{名名}` 或无占位符行 → 防抖后出红字错误行（带有效序行号）、状态 `✗ 格式有误`、`errorRow` 指向的那条有效行红边、`保存配置` 禁用，其它行内容不丢。
- [ ] 报错行号一律有效序：模板串含空行（如 `{作者}-{描述}` + 空行 + `{名名}`）→ 错误文案报 `第2行`（不是物理第3行）、`errorRow=2`、第二条有效行红边；单条有效行非法（如只有 `{名名}`）→ 文案带 `第1行：` 前缀。前端不许解析文案行号（grep 证据附报告）。
- [ ] 合法多行 → `已输入 N 条模板 ✓ 格式正确`；网络失败 → 红字提示 + 保存禁用，不显示 ✓。

规则测试（防假判定，重点）
- [ ] 模板 `{作者}-{描述}\n优优-{描述}`、测 `优优-夏日海滩.jpg` → 绿 `匹配成功（符合模板 2：优优-{描述}）`（两条都命中时报字面量字符数最多的那条；平手报第一个命中）；测 `乱码123xyz` → 黄 `判定为异类 → 将交由 AI 处理`。
- [ ] 内置优先：模板只剩 `{描述}`、测 `ScreenRecording_20250101-123456.mp4` → 黄且带 `（内置乱名命中）`，不许绿（证明走 `classify_name` 整体判定而非只看模板）。
- [ ] 空模板测 `优优-夏日海滩.jpg` → 绿 `内置规则未命中…`（无「符合模板」字样）；测 `IMG_1249.MP4` → 黄。
- [ ] 模板非法/测试文本为空时不出绿黄判定；改模板后测试结果在 250ms 防抖内跟随未保存编辑态刷新。
- [ ] 后端 `spec_preview(name=…)` 单测 §5.2 六例全过；前端 JS 无模板匹配判定逻辑（grep 证据附报告），Network 里能看到 preview 请求带 `template`+`name`。

取消与保存
- [ ] 改行后点 `取消`：行、开关、badge 恢复到已保存值，测试清空，无保存请求发出。
- [ ] `保存配置` 只发 `{name_spec: 序列化值}`，成功后刷新仍读回同值，文案 `命名规格已更新，重新扫描后生效`；卡片底 `保存目录` 行为不被连带触发。
- [ ] 服务端拒存的非法模板（绕过前端直发）→ 前端显示服务端 message 且已存值不变。
- [ ] 还原内置路径通：拨开关开（或删空行）→ 保存配置 → 重进页面为内置模式。

主题与回归
- [ ] 深、浅两主题截图：无浅色稿硬编码色、绿/黄/灰三态两主题可读，开关样式与站内一致。
- [ ] 窄屏（<720px）标题/测试/按钮不重叠不溢出；键盘 Tab 可达所有行与按钮、focus 环可见。
- [ ] `tests/test_rename.py` 全绿（新单测 + 改过的旧断言），设置页预览回归绿；VPS 形态先验、NAS 形态同 DOM 抽查一致。

## 11. 「撤销上一次」按钮防误触（2026-12-31 owner 验收，只改 rename 页布局/样式）

### 11.1 现行问题（`templates/rename.html:406-415`、`:191-199`）

- `#rn-undo-btn` 与主按钮 `#rn-apply-btn` 同在右侧 `.rn-sticky-actions` 里相邻排列（撤销在左、执行在右），容器 `gap:8px`。
- 两钮同档同形：均为 `.btn.sm`（`main.css:451`，padding 6×12 / 13px / 图标 18px，桌面 `min-height:34px`、≤640px `38px`；圆角均 `--radius-control`），仅靠实心/透明区分，滑手点主按钮时极易命中左邻的撤销钮（owner 截图 c0074550…）。

### 11.2 改法：二选一已裁定——「左侧隔离区 ＋ 降级样式」，不采用「右侧拉大间距＋分隔线」

理由：窄屏（≤767px）`.rn-sticky-actions` 整行右对齐（`:215`），右侧方案在窄屏换行后两钮仍同行相邻、隔离失效；左侧隔离区则宽窄两态都与主按钮分处 bar 两端、且窄屏自动上下分行。只搬位置＋降样式，不双轨。

- **位置**：`#rn-undo-btn` 移出 `.rn-sticky-actions`，放进左侧 `.rn-sticky-info` 末尾（`#rn-sticky-hint` 之后），左对齐自成一行。bar 本就是 `space-between` 两端布局（`:190`），撤销与主按钮就此分处最左/最右，正常宽度下间距 ≥ 数百 px，不再需要分隔线（不加竖线、不加gap hack）。
- **样式降级**：`btn sm ghost` → `btn xs ghost rn-undo-btn`（去 `sm`、加页内类），视觉上比主按钮小一号：12px 字、13px 图标（`.btn.xs` 既有档，`main.css:454-455`）、无边框裸文字感、灰字（见 §11.4 CSS）。触控高度仍吃 `.btn.xs` 全站档（桌面 ≥28px、≤640px ≥32px），**不许再往小压**——防误触靠离主按钮远，不靠难点击。
- 主按钮 `#rn-apply-btn` 原样不动（仍是 `.rn-sticky-actions` 里唯一按钮，`btn sm primary`）。

### 11.3 DOM 落点（developer 照此改 `templates/rename.html`，仅此两处）

改前（`:406-415`）：

```html
<div class="rn-sticky-bar" id="rn-sticky-bar">
  <div class="rn-sticky-info">
    <span class="rn-sel-summary" id="rn-sel-summary">…</span>
    <span class="rn-sticky-hint" id="rn-sticky-hint"></span>
  </div>
  <div class="rn-sticky-actions">
    <button class="btn sm ghost" type="button" id="rn-undo-btn" onclick="rnUndo()" hidden>…</button>
    <button class="btn sm primary" type="button" id="rn-apply-btn" onclick="rnApply()" disabled>…</button>
  </div>
</div>
```

改后：

```html
<div class="rn-sticky-bar" id="rn-sticky-bar">
  <div class="rn-sticky-info">
    <span class="rn-sel-summary" id="rn-sel-summary">…</span>
    <span class="rn-sticky-hint" id="rn-sticky-hint"></span>
    <button class="btn xs ghost rn-undo-btn" type="button" id="rn-undo-btn" onclick="rnUndo()" hidden><svg class="icon"><use href="#ic-undo"/></svg><span id="rn-undo-label">撤销上一次</span></button>
  </div>
  <div class="rn-sticky-actions">
    <button class="btn sm primary" type="button" id="rn-apply-btn" onclick="rnApply()" disabled><svg class="icon"><use href="#ic-check"/></svg><span id="rn-apply-label">执行重命名</span></button>
  </div>
</div>
```

- `#rn-undo-btn`、`#rn-undo-label`、`onclick="rnUndo()"`、`hidden` 属性逐字保留；JS `rnUpdateBar()`（`:1111-1117`）按 id 取钮/改文案/切 `hidden`/`disabled`，不依赖父容器，**零 JS 改动**。
- `hidden` 语义保留：无可撤销时 `display:none` 不渲染不占位（hidden 时左侧少一行，不会留空行——CSS §11.4 第 3 条保证）。

### 11.4 CSS 落点（rename 页内 `<style>`，`:191-199` 附近，只动/加这三条既有选择器附近规则，不要新增弹窗/分隔样式）

```css
.rn-sticky-info > .rn-undo-btn { align-self: flex-start; margin-top: 2px; padding-left: 2px; border-color: transparent; color: var(--text-3); font-weight: 500; }
.rn-sticky-info > .rn-undo-btn:hover { color: var(--text-1); transform: none; box-shadow: none; border-color: transparent; }
.rn-sticky-bar .btn[hidden] { display: none; }
```

1. 第 1 条：贴左对齐（与上方已选计数文字同左缘，`padding-left:2px` 收掉 xs 的 9px 左内距使其文字左缘对齐）、去边框、灰字 `text-3`、500 字重——与主按钮（实心渐变、600 字重）形态完全拉开。颜色全用 token，深浅主题自适应，不写 Hex。
2. 第 2 条：hover 只提亮到 `text-1`，关掉 `.btn:hover` 的上浮+阴影（降级钮不做"要被点"的动效），悬停时边框仍透明。
3. 第 3 条：现有 `.rn-sticky-actions .btn[hidden]{display:none}`（`:199`）改为 `.rn-sticky-bar .btn[hidden]`——撤销钮搬出 actions 后原选择器盖不到它，不改这条的话 hidden 可能被 `.btn` 的 `inline-flex` 压过而漏出来。这是本节唯一的既有规则修改，必改。
4. 不加竖分隔线、不加新类容器、不改 `.rn-sticky-actions` 的 `gap:8px`（其内只剩主按钮，gap 无实际内容）。

窄屏（≤767px）：bar 已是 wrap 两行——上行 `.rn-sticky-info`（含撤销钮）、下行 `.rn-sticky-actions` 右对齐主按钮（`:214-215` 既有规则不动），两钮上下分行天然隔离，无需额外媒体查询。

### 11.5 逻辑红线（本节不许动）

- `rnUndo()`（`:1218-1239`）整函数不动：含 `window.confirm('撤销上一次重命名，把 N 项恢复成原名？')`（`:1222`）二次确认、`rnApplying` 时直返、`/api/rename/undo` 接口。降级样式不许拿走 confirm（误触防线＝位置隔离＋样式降级＋原 confirm 三重，少一重都不行）。
- 撤销文案仍由 `rnUpdateBar()` 拼 `撤销上一次（N 项）`；可用性仍读 `rnUndoInfo.available`（`:442`、`/api/rename/items` 的 `undo` 字段），后端零改动。
- 不新增任何弹窗/mask/提示组件；冲突、禁用态（`nConf>0` 时主钮 disabled＋title）、hint 文案行为不变。

### 11.6 Evaluator 验收清单（逐条勾，验证顺序 VPS ＞ NAS ＞ Windows）

- [ ] DOM：`#rn-undo-btn` 的父链为 `.rn-sticky-info`（grep/DevTools 证据），不再出现在 `.rn-sticky-actions` 内；`.rn-sticky-actions` 内只剩 `#rn-apply-btn` 一个按钮。
- [ ] 样式档：撤销钮 class 为 `btn xs ghost rn-undo-btn`（无 `sm`），与主钮 `btn sm primary` 不同尺寸/不同形（无边框、无底色、灰字、12px）；截图对比两钮大小肉眼可辨。
- [ ] 间距：桌面宽下撤销钮左缘与主钮左缘相距 ≥200px（量截图即可）；≤767px 窄屏两钮分行、不相邻。
- [ ] hidden：无可撤销快照时撤销钮不显示、不占位（左栏不高出空行）；执行过一次重命名后撤销钮出现于左栏并带 `（N 项）`。
- [ ] 触达与交互：点撤销仍弹原生 confirm（写明恢复项数），取消即停、不发 `/api/rename/undo` 请求；确认后恢复原名、summary 刷新；执行中（`rnApplying`）撤销钮 disabled。键盘 Tab 可达且 focus 环可见。
- [ ] 回归：主按钮文案/计数/disabled 逻辑、冲突 hint、深浅两主题截图均无变化；`tests/test_rename.py` 全绿（grep `rn-undo` 旧断言如有则同步新父链/class，不许为过测试保留旧 DOM）。


## 13. 设置页「命名规格」卡也换成图二那套（2026-12-31 19:58 owner 追问「该设计怎么还没进行」）

背景：`e3abfdd`/`16777f5` 只改了重命名页，设置页 → **自动命名规则** 页签的「命名规格」卡还是旧单个 textarea（`#vm-name-spec`）＋旧 placeholder＋「用最近一次扫描…」示例区＋「保存命名规格」按钮。owner 对比图二后指出没落地。本轮把同一套编辑器落到设置页；**后端与存储不变**（仍是一个 `name_spec` 多行串），版式/文案/行为与重命名页逐字一致。

### 13.1 做法：抽共享组件，不许复制两份
1. 把 `templates/rename.html` 的 `#rnSpecBlock`（`.rn-spec-block` 整块 + 其页内 CSS）和它依赖的 `<script>`（`rnSpec*` 函数与状态变量）抽成共享件：模板 `templates/partials/_name_spec_editor.html`，脚本 `static/js/name_spec_editor.js`（两页各自 `{% include %}` + 同一份 js）。二选一后别两头都放。
2. **抽完后重命名页的 DOM（id/class/文案）、行为一字不差**：`git diff` 里 rename.html 只应有「原地换成一行 include」，没有功能改动；537 passed 不降。
3. 设置页（`templates/settings.html:1598-1655` 整张卡）内部整体换成该 include，外面保留 `<div class="card" id="nameSpecCard">`：
   - **删**：`#vm-name-spec` textarea、`.ns-samples` / `.ns-empty` 示例区、`保存命名规格` 按钮、设置页内 `nameSpecCard()` Alpine 组件、settings.html 的 `.ns-samples` / `.ns-samples-title` / `.ns-empty` 三条 CSS。
   - grep 须为 0：`vm-name-spec`、`nameSpecCard`、`ns-samples`、`ns-empty`、`保存命名规格`。
4. 两页同一份代码 → 保存 toast 与重命名页一致：`命名规格已更新，重新扫描后生效`；只 POST `{name_spec}`（`/api/rename/config`），不碰别的设置字段；不自动重扫。
5. 页签名称「自动命名规则」与卡片位置不动；**不做**图二顶部面包屑（设置 / 文件处理 / 命名规格）——设置页是页签布局，不另造一套。

### 13.2 设置页特有验收（§10 的全部条目对设置页同样适用，这里只列额外要勾的）
- [ ] 设置 → 自动命名规则 → 命名规格卡：标题行 `命名规格` + 状态 chip，右上「使用内置乱码判定规则」开关；模板区是逐行列表 + 添加行 + 插入占位符 bar；有「模板匹配规则与示例」与「规则测试」；底部 `取消` / `保存配置`。
- [ ] 旧 `#vm-name-spec`、旧示例区、`保存命名规格` 按钮在页面与模板里都不存在（grep 为 0）。
- [ ] 两页抓 `#rnSpecBlock` 的 outerHTML 对比：结构/class/文案一致（除动态值）。
- [ ] 交互同 §10：逐行增删/Enter 加行/空行 Backspace 删行、插入占位符落光标、开关=清空模板、非法模板带有效序行号 + `errorRow` 标红、规则测试四态（含「符合模板 2：优优-{描述}」与内置优先黄）、取消还原、保存后刷新仍在。
- [ ] 深/浅主题各看一遍（设置页浅色是主场景）；VPS、NAS 都验（该块无 `_nas` 分叉）。
- [ ] 全量 pytest 报数；`tests/test_rename.py` 等若断言旧 `#vm-name-spec` / `nameSpecCard`，同步更新到新结构，不许删覆盖。


## 14. 合并裁决：命名规格配置只留设置页一份（2026-12-31 20:01 owner）

owner：「两边内容重复，把图一功能全部放到设置里，把设置里原有的都换成图 1 功能」。所以重命名页不再保留自己那份命名规格编辑器，配置只在设置页（见 `docs/spec-settings-namespec-redesign.md` 顶部合并裁决）。§1~§13 中凡说「命名规格块在重命名页」的落点，一律改成「在设置页」；行为/文案/判定口径不变。

**重命名页照做（只在 `templates/rename.html`）**
1. **删**：`#rnSpecBlock` 整块（.rn-spec-block 及它专用的 CSS `.rn-spec-*` / `.rn-tpl-*` / `.rn-test-*` / `.rn-token-*` / `.rn-spec-guide` 等，若别处无引用一并删），以及 `rnSpec*` 全部 JS（`rnSpecRows/rnSpecSaved/rnSpecBuiltin/rnSpecAllowEmptyOff/rnSpecValid/rnSpecErrLine/rnSpecSeq/rnSpecTimer/rnSpecLastFocusIdx`、`rnSpecSerialize/rnSpecPreview/rnSpecSave/rnSpecCancel/rnSpecInsertToken/rnSpecToggleSwitch/...`）。
2. **删**：`rn-mode-row` 那排静态「处理流程：乱码编码修复 → 抽 4 帧拼图拟名 → 逐个确认（不删文件）」+「视觉模型在设置页配置」chip（它已随图一搬去设置页）。
3. **留**：扫描来源（VPS radio / NAS 静态「扫描来源：本地下载目录」）、扫描目录字段 + hint、底部 `保存目录` 钮、`rnScan()/rnStart()/rnPick()/rnSave()` 等与扫描有关的逻辑与测试、待重命名表、sticky bar（执行重命名 + 撤销）。
4. **新增一行只读摘要**（放在扫描目录字段下方、`rn-config-foot` 上方，或卡头右侧，二选一写死）：
   `命名规则：{内置规则 | 已自定义 N 条模板} · 视觉模型：{已配置 | 未配置}` + 链接 `去设置修改 →`（`href="/settings#name-spec"`）
   - 数据：现有 `GET /api/rename/config` 的 `name_spec`（按行 trim 非空计数 N）与 `has_api_key`（现 `rnLoadCfg()` 已在读，见 `rnKeyState()`）；不新增接口。
   - 摘要随 `rnLoadCfg()` 刷新（从设置页回来/保存目录后重读即可），不需要实时联动。
5. **处理流程说明去哪**：搬到设置页规则配置卡（见 settings 规格顶部裁决）。若 owner 之后要求重命名页也保留那行文字，单行加回即可，默认不加。
6. 卡片标题从「规则配置 / 扫描来源目录与视觉模型拟名配置」改成「扫描范围 / 扫描来源目录」，副文案不许再提「视觉模型」（那是设置页的事）。

**设置页侧（配合项，见 settings 规格）**：卡容器 `id="name-spec-config"`；`applyDeepLink()` 加 `#name-spec` 分支（`activate('naming', false)` + 滚到该卡并高亮）；不要动现有 `#vision-model`、`#archive` 两个分支。

**验收**
- [ ] 重命名页 HTML 里搜不到 `rn-spec`、`rnSpecRows`、`使用内置乱码判定规则`、`点击插入占位符`、`规则测试`（整块已删）；仍有 扫描来源/扫描目录/保存目录/待重命名表/sticky bar，`重新扫描`「`开始拟名` 各 1 个。
- [ ] 重命名页摘要：设了 `name_spec` 两行时显示「已自定义 2 条模板」，空则为「内置规则」；点「去设置修改 →」→ `/settings#name-spec` 落在 naming 页签并滚到规则配置卡。
- [ ] 设置页规则配置卡有处理流程行 + 命名规格整块，无样例区；保存后回重命名页摘要数字更新（刷新或 rnLoadCfg）。
- [ ] 全量 pytest 报数，旧断言更新不删覆盖。
