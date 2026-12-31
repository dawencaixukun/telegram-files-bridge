# 前端样式去重基线（designer · 阶段A 附件，HEAD 3bab5d9）

给 @developer 的重复代码节用：**settings.html / rename.html 的 inline `<style>` 与全局 `main.css` / `skin.css` 的重复、覆盖位置，带行号**。方法：读 `static/css/*.css` 与模板 `<style>` 块，按「类名 + 声明属性」算重叠（不渲染、不计像素）。所有行号按 `3bab5d9`。

## 0. 样式文件与内联 <style> 块（行范围）

| 文件 | 内联 <style> 行范围 | 约行数 |
|---|---|---|
| `templates/settings.html` | 9–250 | 240 |
| `templates/rename.html` | 9–140 | 130 |
| `templates/submit.html` | 9–207 | 197 |
| `templates/library_cloud.html` | 617–768 | 150 |
| `templates/browse.html` | 9–213、984–2131 | ~1350（最大一块，另案） |
| 全局 | `tokens.css` 206 行（`:root` 暗色 12–136 / `[data-theme="light"]` 137–206）· `main.css` 4153 行 · `skin.css` 1278 行 | |

**先看这两条防误砍**：
- `tokens.css` 的 155 个变量在两块里同名出现 = 暗色默认 + 亮色覆盖，**不是重复**，不准合并。
- `main.css` 与 `skin.css` 有 **187 个同名类**（`.btn/.card/.chip/.icon/.alert/.field/.hint/.pill/.dot/.badge/...`）——`skin.css` 头部写明「加载于 main.css 之后，只做覆盖，不改布局骨架」（`base.html:52-53` 顺序 tokens→main→skin）。**这是主题覆盖层，不是冗余**，不准按类名合并或删掉其中一个。

## 1. inline `<style>` 覆写全局同名类（真正可收敛的重复）

### 1.1 `templates/settings.html`（67 个类；按重叠属性数排序，前 20）

| 类 | inline 行 | 全局行（main.css 除注明） | 重叠属性数 | 说明 |
|---|---|---|---|---|
| `.set-row` | 30–33 | 3510, 3513, 3763 | 20 | inline 是 `.settings-wrap .set-row` 更具体：`padding:12px 0; border-bottom; flex-wrap:nowrap`，全局是 `display:flex; gap:8px; min-height:38px` → **叠加不是重复**，合并要保留两边语义 |
| `.rn-error` | 102–104 | 3865–3869 | 15 | 设置页自己的一份 `.rn-error`，与 rename 页/全局错位 |
| `.input` | 39–42 | 938, 950, 957 | 15 | `.settings-wrap .input` 尺寸覆写 |
| `.rn-prompt-row` | 106–107 | 3871 | 12 | |
| `.rn-eye` | 91–93 | 3859, 3861 | 12 | |
| `.kw-row` | 202–204 | 3492, 3498, 3499 | 9 | 按文件名分流目录 |
| `.sr-control` | 37–39 | 1194, 1195, 1242 | 7 | |
| `.set-card-head` | 21–23 | 1186–1188 | 7 | |
| `.rn-tag` | 87 | 3855 | 7 | |
| `.doctor-comp-fix` | 216 | 3230 | 7 | |
| `.set-nav-item` | 16–18 | 1178–1180 | 6 | |
| `.doctor-latency` | 213 | 3218 | 6 | |
| `.btn` | 12, 13, 48 | 413, 428, 429 | 6 | `.settings-wrap .btn` |
| `.set-num` | 39, 41, 231 | 3520, 3791 | 5 | |
| `.set-mini` | 43, 45, 233 | 3521, 3760 | 5 | |
| `.page-actions` | 11–13 | 667, 484 | 5 | |
| `.doctor-comp-title` | 214 | 3211 | 5 | |
| `.sr-desc` | 35–36 | 1193 | 4 | |
| `.card` | 20, 111, 224 | 615, 626, 627 | 4 | |
| `.arch-row` / `.arch-num` / `.arch-key` | 190–191, 39/42/231 | 3477 / 3487, 3791 / 3479, 3501 | 4 | 归档卡老段 |

其余 47 个同类重叠（≤4 属性）：`.set-more`(68–70)、`.rn-model-row`(94–95)、`.rn-label-row`(88)、`.rn-example`(105)、`.kw-arrow`(203, 242)、`.doctor-comp-card`(209–211)、`.ol-cred`(61–63)、`.ns-tpl-*`(133–155)、`.arch-list`(186–189)、`.set-actions`(47–49)、`.throttle-budget`(74–76) 等。

### 1.2 `templates/rename.html`（13 个类）

| 类 | inline 行 | 全局行（main.css） | 重叠属性数 |
|---|---|---|---|
| `.rn-collapse` | 17–19 | 3846, 3848 | 14 |
| `.rn-config-foot` | 43, 133 | 3877 | 7 |
| `.input` | 41, 75–80 | 938, 950, 957 | 7 |
| `.icon` | 19, 56, 71 | 454–456 | 6 |
| `.rn-config-head` | 11, 131 | 3841 | 5 |
| `.p-dot` | 16 | 793, 797, 809 | 5 |
| `.chip` | 22–24 | 513, 527, 528 | 5 |
| `.card-title` | 13, 56 | 635, 2161 | 4 |
| `.rn-dir-row` | 126–127 | 3891, 3894 | 3 |
| `.btn` | 42, 103, 118 | 413, 428, 429 | 3 |
| `.rn-dir-path` / `.rn-dir-modal` / `.field` | 125 / 122 / 39 | 3888 / 3887 / 923, 926, 932 | 1 |

**典型证据（这俩值不一样，合并别直接删 inline）**：
- `.rn-collapse`：inline `margin-left:0; font-size:12.5px; padding:6px 8px; border-radius:8px`（rename.html:17）vs main.css:3846 `margin-left:auto; font-size:13px; padding:6px 4px`（无 radius）→ inline 赢（同 specificity 且后加载? 不：inline 在 `<head>` 的 style 里、main.css 先加载 → **同权重时 inline 的 `<style>` 在 head 中位置晚，inline 胜**）。所以线上跑的是 12.5px 版本，删 inline 会变成 13px/auto 对齐——会走样。
- `.set-row`：main.css:3513 `min-height:38px; gap:8px` + settings.html:31 `padding:12px 0; border-bottom:1px solid var(--border-subtle); flex-wrap:nowrap` → 两者叠加才是现状。

## 2. 跨模板重名类（27 个，定义在 2 个以上模板的 inline `<style>` 里）

`.btn`(browse/library_cloud/rename/settings/submit/tasks) · `.input`(library_cloud/logs/rename/settings/tasks) · `.active`(browse/library_cloud/library_local/logs/settings) · `.dot`(account/library_local/logs/tasks) · `.field`(library_cloud/onboarding/rename/tasks) · `.css`(browse/library_cloud/settings/tasks) · `.card-title`(browse/library_local/rename/submit) · `.ok` · `.warn` · `.chip`(rename/submit/tasks) · `.pill`(browse/tasks) · `.icon` · `.hint` · `.icon-orb`(settings/submit) · `.select`(settings/tasks) · `.progress`(settings/tasks) · `.err`(settings/submit) · `.fpill`(dashboard/library_cloud/logs) · `.primary`(browse/submit) · `.vc-chips/.vc-more/.vc-foot/.vc-primary/.t-img`(browse + library_cloud 双份，疑似同一套卡片样式复制) · `.blue/.gray/.cnt`(library_local + tasks)。

> 这一组就是「**不能按类名合并**」的地方：`.btn` 在 submit 是编辑区工具栏尺寸、在 settings 是 `.settings-wrap .btn` 覆写、在 browse 是卡片操作钮；`.chip` 在 rename 页与 settings 页各自一套 padding/高度。要合并必须先把它们归到「同一个组件 + 修饰类」再抽公共，不能按名删重。`browse↔library_cloud` 那 5 个 `.vc-*`/`.t-img` 是最像真重复的一组，优先看。

## 3. 硬编码值（token 收敛空间，按文件）

| 文件 | 硬编码 hex | rgba() | var(--) | border-radius 总数 / 硬编码 |
|---|---|---|---|---|
| settings.html 内联 | 1 | 4 | 120 | 20 / 16 |
| rename.html 内联 | 21 | 16 | 51 | 9 / 8 |
| submit.html 内联 | 9 | 10 | 65 | 22 / 22 |
| library_cloud.html 内联 | 9 | 4 | 38 | 16 / 16 |
| main.css | 61 | 182 | 952 | — |
| skin.css | 98 | 136 | 348 | — |

- 内联样式里 `border-radius` 几乎全是硬编码 px（settings 16/20、rename 8/9、submit 22/22、library_cloud 16/16），没走 `--radius-control/--radius-md/--radius-card`。
- `rename.html` + `library_cloud.html` 的 hex/rgba 多为 `[data-theme="light"]` 浅色覆写里写死的色（如 `#FEF2F2/#991B1B/#FCA5A5`）——收敛时这是新增 token 而不是删。

## 4. 零引用

全仓库（templates + static js/css + py）只在定义处出现的 inline 类：**settings.html `.doctor-body`（1 个）**；rename.html 0 个。（`rn-*` 那些由 JS 拼串的未误报，已按全仓出现次数核过。）

## 5. 阶段B 建议顺序（减码不回归的前提下）

1. **先 inline → 全局**：settings/rename 这 80 个覆写类，逐个把 inline 的**差值**并进全局（或改成 `.page-x .类` 作用域选择器保留），把 inline 里与全局同值的声明删掉。验收：同页面同角色元素的 computed style 不变（我按页面走查 + 深浅主题）。
2. **再同名异义类**：`.vc-*` / `.t-img` 先并（同一套卡片）；`.btn/.chip/.input/.field/.pill/.dot` 需要先定一个 base 组件 + 修饰类再替换，**禁止按类名删**。
3. **最后 token 化硬编码**：先把「同名色反复出现」抽成 token（如 `#FEF2F2`、`rgba(255,255,255,.10)`），半径走已有 `--radius-*`；`tokens.css` 两块与 `skin.css` 覆盖层不动。
4. 别碰：`tokens.css` 双主题块、`skin.css`（覆盖层，187 同名类是设计使然）。

## 6. 改完后我给 evaluator 的「UI 不回归」勾选清单（草稿，阶段B 定稿再补）

- [ ] 每个被合并/删除的样式：改前/改后同页面同元素的 computed 值（颜色/字号/圆角/间距）一致；不一致处必须是「统一了不同写法但视觉相同」并留截图。
- [ ] 深浅两主题：全部 9 个页面（/、/submit、/browse、/tasks、/library/local、/library/cloud、/rename、/settings 五个页签、/account、/logs）走一遍，无白底/无对比度丢失/无错位。
- [ ] 窄屏三档：1400 / 1024 / 767 宽各看 侧栏、设置页 set-row、rename 列表、云端卡片。
- [ ] 组件逐个：btn（primary/ghost/xs）、chip、pill（ok/pending/failed/archived）、switch、input/select/textarea、card/card-title、hint/set-mini、icon-orb、toast、弹窗（归档/目录选择）。
- [ ] 最近改造过的块（最易被误删 CSS）：设置页命名规格卡（`ns-*`）、归档卡（`arch-*`）、seed 卡（`kw-*`）、rename 结果表（`rn-*`）、侧栏（`.session-status`/`.badge`）、服务端搜索高亮 `mark`。
- [ ] `grep` 证据：删掉的类在 templates+js 中零引用；新增 token 无重复定义；main/skin/tokens 行数变化报数。
