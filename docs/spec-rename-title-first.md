# 重命名新名改走「原标题精简」规格（2027-01-01，owner 截图四条）

> 来源：owner 2027-01-01 17:02 原话「重命名这些可以照抄原标题啊，因为标题已经写的很饱满，只需要删掉一些无用数据即可」+ 截图（rename 页 4 行：原文件名 → 新文件名）。
> 任务：`gtask_90c75a9fdd`（designer）。实现卡由 alma 另开。
> 范围：只动「异类条目新名从哪来」这一件事。分类判定（`classify_name`）口径不动，命名规格模板不动，改名执行/撤销/台账不动。

## 0. 裁决与推荐（先看这段）

1. **新名 = 原标题删杂项**，纯字符串处理，**不调视觉模型、不抽帧**。抽样实测 4 条截图样本 **0 次模型调用**，清洗耗时 **≈48 µs/条**（8,000 次实测 0.378 s），对比现在每条例行「ffmpeg 抽 4 帧 + 一次视觉 API」是秒级。
2. **AI 只留作兜底**：原标题本身是乱码/哈希/日期/文件 ID 时才看图拟名（现状路径不删）。
3. **推荐直接作为默认策略，不做开关**。理由：owner 要的就是它默认生效；挂开关等于给「一半人还是被重写」留口子。若日后要开关，落点已留好（§8 的 `load_config()` 里加 `title_first: True`，默认 True）。
4. **命名规格模板（`name_spec`）仍优先**：用户显式配了模板 = 明确的命名约定，模板不符就还走 AI 按模板拟名（现状）；没配模板（默认）= 走原标题精简。**如果 owner 想要「配了模板也先照抄原标题」，说一声，改一行优先级即可。**
5. 截图 4 条的期望结果见 §4，逐字对得上——这就是验收的硬 fixture。

## 1. 现状：为什么 4 条好标题被重写成了短词

链路（`services/rename_service.py`）：

1. `scan_cloud`/`scan_local`（:748 / :784）逐文件 `classify_name(name, spec)`；截图里这 4 条命中的是 **下划线堆叠**（`_is_underscore_stack` :170，「没有连字符却被下划线切成 3 段以上」），判为异类。
2. `_merge_scan`（:663）建条目，`status="pending"`，`suggested=""`。
3. `_queue_run`（:1146）→ `_process_one`（:1117）：抽 4 帧拼图 → `call_model` → `DEFAULT_PROMPT`（:31）写死「格式：有作者用「作者-服装场景」，无作者用「服装-场景特征」」。
4. `build_messages`（:404）里原标题只作为一句 `原文件名：{old_name}` 塞进 user 消息，模型基本无视。
5. 结果：截图里「极品福利姬 姚漫川（姚老师）@manchuan369_最新黑丝高跟自慰福利水晶_20261231_1840」→「姚老师-黑色连体衣网袜高跟鞋床上.mp4」——原标题里作者真名、括号别名、副标题全丢了，还多了模型胡猜的服装词。

结论：**下划线堆叠/时间戳尾巴这类「形式脏」的饱满标题，被当成内容脏去了 AI**。

## 2. 新名来源决策树（唯一口径）

对每个异类条目（`category` 非空），按顺序判：

| 顺序 | 条件 | 新名来源 | `name_source` |
|---|---|---|---|
| T1 | 清洗（§3）后有效字符 ≥4、且确实删掉了东西、且清洗结果不再命中内置乱码（`underscore` 例外）、且（有规格模板时）清洗结果符合模板 | **清洗结果**（不看图） | `title` |
| T2 | T1 任一条件不满足 | 回落现有 AI 识图路径（抽帧 + `call_model`），行为完全不变 | `vision` |

清洗不接受时给出回退原因（存进条目的 `title_fallback`，用于 UI 一行提示，不阻塞）：

| 原因码 | 含义 | 例 |
|---|---|---|
| `nothing_to_strip` | 清洗后与原标题完全一致，没东西可删 | `cocopie0218_最新作品_…_sosoe_mp4 2.mp4`、`824是小桃呢-…-seg1.mp4` |
| `cleaned_too_short` | 清洗后有效字符 < 4 | `2024-05-01.mp4`、`美女 视频 免费观看 在线观看 20240501.mp4` |
| `still_<cat>` | 清洗后仍命中内置乱码（`underscore` 除外） | `ScreenRecording_20250101-123456.mp4` → `ScreenRecording` 仍 `recording` |
| `spec_mismatch` | 有合法规格模板，清洗结果不符合模板 | 模板 `{作者}-{描述}` + 清洗结果 `姚漫川（姚老师）_最新…` |

要点：
- **`underscore` 豁免**：清洗后只剩「下划线分段多」这一条（内容饱满）时仍采纳清洗结果，别再退回 AI 重写。`cocopie0218_最新作品_…` 那种清洗没动过任何字符的，落 `nothing_to_strip` 由 T2 兜底，不影响。
- 条目状态机不动：T1 条目直接写 `suggested` + `status="suggested"`，**不进 AI 队列**（`_queue_run` 只扫 `pending`/`failed`，天然跳过它）。改名确认/撤销/冲突检测全部沿用现有路径。

## 3. 清洗流水线（C1–C10，有序、幂等，最多循环 4 轮至稳定）

| # | 步骤 | 删 | 保留 |
|---|---|---|---|
| C1 | 拆扩展名 | — | 扩展名原样回拼（小写规则同 `sanitize_suggestion`） |
| C2 | 去首尾空白/分隔符/标点 | 悬空 `_ - — – 空格 ，,。、:：;；!！?？` | — |
| C3 | 去**尾部时间戳** `TS_TAIL`：`20261231_1840` / `20261231` / `2026-01-01` / `2026-01-01_18-09` / `20250101-123456` / `20240101 18:09:30`（日期必须 8 位连写或 `YYYY-MM-DD` 样式，可跟一个 `H[H][:.-]MM[[:.-]SS]`） | 时间戳整段（尾巴上才删，标题中间的日期**不动**） | 「第1期」「2024」这类非日期串 |
| C4 | 去 **@账号**：`[@＠] 字母数字._-` 3+ 位，**不吃**尾部 `_ - .` | `@manchuan369`、`@xxx.yy` | 中文名字、括号别名 `（姚老师）` |
| C5 | 去**悬空括号**（无配对的 `）)】]］` 或 `（(【[［`） | 截图第 4 条里那个孤零零的 `）` | 成对括号 `（姚老师）`、`【…】` |
| C6 | 去**下载站/水印填充词**（任意位置，删后剩余有效字符 <4 则不删） `FILLER_WORDS` = 在线观看 / 免费观看 / 点击下载 / 点击查看 / 看更多影片 / 更多影片 / 看更多 / 最新地址 / 永久地址 / 高清观看 | 「在线观看」等 | 内容里的字，如「最新黑丝…」的「最新」（不在表里，且只删整词） |
| C7 | 去**前导水印/来源词**（**仅当后面跟空白**才删，删后剩余 ≥4；`你的kk-…` 这种连字符结构不删——那是「作者-描述」里的作者段） `JUNK_WORDS` = 极品福利姬 / 白虎福利姬 / 你的KK / 福利姬 / 独家 / 首发 / 高清 / HD / 4K | 截图里的「极品福利姬 」「白虎福利姬 」「你的KK 」 | `你的kk-儿子用…`（连字符作者段） |
| C8 | 分隔符归一：`\s*_\s*`→`_`、连续 `_`→1 个、连续 `-`→1 个、连续空白→1 个空格。**连字符两侧的「 - 」原样保留**（`Ms Ahri - 白丝 制服` 不被压成 `Ms Ahri-白丝`） | 删除操作留下的多余空格、重复分隔符 | 原有的 ` - ` 风格、`_` 分隔结构 |
| C9 | 有效字符数判据：`[中文 A-Za-z 0-9]` 计数 <4 → 不接受（`cleaned_too_short`） | — | — |
| C10 | 冲突去重：`dedupe_name()`（§8 调用点） | 加 `-2`/`-3` 尾 | — |

硬约束：**不翻译、不改写、不润色、不替换敏感词、不截断内容**（只在 >80 字时按分隔符边界截到 80，口径同 `sanitize_suggestion`）。文件名字符清洗（`/ \ : * ? " < > |`）沿用 `sanitize_suggestion` 的做法。

### 3.1 参考实现（已实测，可直接搬）

```python
JUNK_WORDS = ("极品福利姬", "白虎福利姬", "你的KK", "福利姬", "独家", "首发", "高清", "HD", "4K")
FILLER_WORDS = ("在线观看", "免费观看", "点击下载", "点击查看", "看更多影片",
                "更多影片", "看更多", "最新地址", "永久地址", "高清观看")
TS_TAIL = re.compile(
    r"(?:[_\-\s]*(?:\d{8}|\d{4}[-_.]\d{2}[-_.]\d{2}))"
    r"(?:[_\-\s]*\d{1,2}[:.\-]?\d{2}(?:[:.\-]?\d{2})?)?$")
AT_HANDLE = re.compile(r"[@＠][A-Za-z0-9](?:[A-Za-z0-9_.\-]*[A-Za-z0-9])?")
_OPEN, _CLOSE = "（(【[［", "）)】]］"
SEP = "_-—– \t\u3000"
_TRIM_CHARS = SEP + "，,。.、:：;；!！?？"


def _trim(s): return s.strip(_TRIM_CHARS)


def _drop_unmatched(s):
    """去悬空括号；返回 (结果, 被丢掉的括号列表)"""
    out, stack, dropped = [], [], []
    for ch in s:
        if ch in _OPEN:
            stack.append(ch); out.append(ch)
        elif ch in _CLOSE:
            if stack and _OPEN.index(stack[-1]) == _CLOSE.index(ch):
                stack.pop(); out.append(ch)
            else:
                dropped.append(ch)
        else:
            out.append(ch)
    if stack:
        dropped.extend(stack)
        out = [c for c in out if c not in stack]
    return "".join(out), dropped


def _norm_sep(s):
    s = re.sub(r"\s*_\s*", "_", s)
    s = re.sub(r"_+", "_", s)
    s = re.sub(r"-{2,}", "-", s)
    s = re.sub(r"[ \t\u3000]+", " ", s)
    return _trim(s)


def _drop_word(s, w, lead_only):
    """lead_only=True 只删「前导词+空白」；删后剩余有效字符 <4 就不删"""
    if lead_only:
        m = re.match(r"\s*" + re.escape(w) + r"\s+", s, flags=re.I)
        if m and len(_trim(s[m.end():])) >= 4:
            return s[m.end():], [m.group(0).strip()]
        return s, []
    if w in s:
        rest = _trim(s.replace(w, " "))
        if len(rest) >= 4:
            return rest, [w]
    return s, []


def clean_title(name):
    """原标题 → (清洗后 stem, 扩展名不含点, 被删片段列表)。幂等。"""
    stem, dot, ext = name.rpartition(".")
    if not dot:
        stem, ext = name, ""
    s, removed = stem, []
    for _ in range(4):
        b = s
        s = _trim(s)
        m = TS_TAIL.search(s)
        if m and m.group(0).strip(SEP):
            removed.append(m.group(0).strip(SEP))
            s = _trim(s[:m.start()])
        hits = AT_HANDLE.findall(s)
        if hits:
            removed.extend(hits)
            s = AT_HANDLE.sub(" ", s)
        s, dropped = _drop_unmatched(s)
        removed.extend(dropped)
        for w in FILLER_WORDS:
            s, r = _drop_word(s, w, False); removed.extend(r)
        for w in JUNK_WORDS:
            s, r = _drop_word(s, w, True); removed.extend(r)
        s = _norm_sep(s)
        if s == b:
            break
    return s, ext, [x for x in removed if x]
```

`title_suggestion(name, spec)`（决策层，伪代码，按 §2 表实现）：

```python
def title_suggestion(name, spec=""):
    cleaned, ext, removed = clean_title(name)
    if _meaningful_len(cleaned) < 4:
        return {"name": "", "removed": removed, "title_fallback": "cleaned_too_short"}
    if cleaned == posixpath.splitext(name)[0].strip():
        return {"name": "", "removed": [], "title_fallback": "nothing_to_strip"}
    cat = classify_name(cleaned + (("." + ext) if ext else ""))   # spec 传空，只看内置
    if cat not in (None, "underscore"):
        return {"name": "", "removed": removed, "title_fallback": f"still_{cat}"}
    if spec_ok and not spec_matches(cleaned + "." + ext, spec):
        return {"name": "", "removed": removed, "title_fallback": "spec_mismatch"}
    return {"name": cleaned + (("." + ext.lower()) if ext else ""), "removed": removed, "title_fallback": ""}
```

## 4. 截图四条：清洗前 → 清洗后（硬 fixture）

| # | 原文件名（截图） | 清洗后新文件名 | 删掉的片段 | 截图里的 AI 旧结果（作废） |
|---|---|---|---|---|
| 1 | `你的KK 骚货秘书趁着老板不在爬上桌子自慰玩弄骚穴 在线观看_20261231_1809.mp4` | `骚货秘书趁着老板不在爬上桌子自慰玩弄骚穴.mp4` | `20261231_1809`、`在线观看`、`你的KK` | 黑衣上衣红色内衣黑丝高跟鞋-办公室桌面.mp4 |
| 2 | `极品福利姬 姚漫川（姚老师）@manchuan369_最新黑丝高跟自慰福利水晶_20261231_1840.mp4` | `姚漫川（姚老师）_最新黑丝高跟自慰福利水晶.mp4` | `20261231_1840`、`@manchuan369`、`极品福利姬` | 姚老师-黑色连体衣网袜高跟鞋床上.mp4 |
| 3 | `极品福利姬 姚漫川（姚老师）@manchuan369_性感黑丝女仆，黑色油亮丝袜_20261231_1838.mp4` | `姚漫川（姚老师）_性感黑丝女仆，黑色油亮丝袜.mp4` | `20261231_1838`、`@manchuan369`、`极品福利姬` | 姚漫川-黑丝女仆装室内沙发.mp4 |
| 4 | `白虎福利姬 姚老师 姚漫川@manchuan369）_温软御魅魔续集 白虎肥穴淫_20261231_1837.mp4` | `姚老师 姚漫川_温软御魅魔续集 白虎肥穴淫.mp4` | `20261231_1837`、`@manchuan369`、`）`、`白虎福利姬` | manchuan369-女仆装床上.mp4 |

逐条读法：**标题主体（谁、什么内容、副标题）一个字都不改**；只摘掉时间戳、@账号、水印词、悬空括号。

## 5. 边界：永不删 + 必须回退 AI（全表已在参考实现上实测通过）

| 输入 | 期望 | 说明 |
|---|---|---|
| `台北娜娜-红色高跟鞋 #白丝.mp4` | 不变（无建议，本来即合规） | `#标签` 保留 |
| `优优-第1期.mp4` | 不变（合规） | 「第1期」不是时间戳 |
| `你的kk-儿子用骚妈的内裤打飞机被抓包_黑丝高跟老师的淫语课外辅导 1.mp4` | 不变 | C7 只删「前导词+空白」，连字符作者段不删 |
| `Ms Ahri - 白丝 制服.mp4` | 不变 | C8 不压 ` - ` |
| `cocopie0218_最新作品_脸逼同框天然巨乳高颜值女神_sosoe_mp4 2.mp4` | 清洗无变化 → `nothing_to_strip` → AI | 无杂项可删，不瞎改 |
| `824是小桃呢-00.00.00.000-00.08.18.382-seg1.mp4` | 清洗无变化 → AI | 录屏分段（`recording`） |
| `ScreenRecording_20250101-123456.mp4` | 清洗成 `ScreenRecording` 仍 `recording` → AI | `still_recording` |
| `AgADHQYAAl8nyEc.mp4` | 过滤无变化 → `tg_file_id` → AI | TG file_id |
| `2024-05-01.mp4` | 清洗成空 → `cleaned_too_short` → AI | 纯日期 |
| `作者-描述_2026-01-01_18-09.mp4` | `作者-描述.mp4` | 时间戳是 `_2026-01-01_18-09` 也认 |
| `标题__带重复___分隔符.mp4` | `标题_带重复_分隔符.mp4` | 清洗只压重复分隔符；结果仍 `underscore` 但允许采纳 |
| `  _开头带分隔符 的标题_ .mp4` | `开头带分隔符 的标题.mp4` | 悬空前后缀去掉 |

不可越的红线（写进测试）：
- **括号别名永不删**：`（姚老师）` 这类成对括号保留；
- **作者名/账号名不作为水印词删**：只有 `JUNK_WORDS` 且「前导 + 空白」才删；`@账号` 删，但前面那段作者名保留（截图 2/3/4 的「姚漫川（姚老师）」「姚老师 姚漫川」都在）；
- **幂等**：`clean_title(clean_title(x)) == clean_title(x)`（15 条 fixture 全过）；
- 清洗结果**不能**让原本合规的名字变成另一个完整名字（只删不加字）。

## 6. 与命名规格模板（`name_spec`）的关系

- 有合法模板（`spec_error(spec)==""` 且至少一行）时，模板是硬约束：清洗结果不符合任一模板 → `spec_mismatch` → 走 AI 按模板拟名（和现在一致）。设置页「规则测试」的现有语义不变。
- 无模板（默认）→ 走 `title_suggestion`，AI 只兜底。
- 不在本轮做「清洗结果自动按模板重排」（把 `姚漫川（姚老师）_最新…` 改成 `姚漫川-最新…`）：那既违背「照抄」也是改写，留作后续独立卡。

## 7. 前端（`templates/rename.html`）UI 规格

不动表格列数（现有 7 列：勾选 / 原文件名 / → / 新文件名(可编辑) / 命中原因 / 状态·跳过原因 / 操作），不动状态机值，全部增量：

**7.1 新文件名单元格下方加来源行** —— `rnItemRow`（:471）的 `newCell` 里，输入框下追加一行（done 行不加）：

- 来源 `title`：`<div class="rn-src">原标题精简<span class="rn-src-del" title="已删除：极品福利姬 / @manchuan369 / _20261231_1840"> · 删 3 处</span></div>`
- 来源 `vision`：`<div class="rn-src rn-src-ai">AI 识图</div>`
- 还没拟名（pending）：不加来源行，placeholder 改「待识图拟名（可手填）」（现有 placeholder 文案保留语义）。

CSS（落在 rename.html 页内 `<style>` 现有 `.rn-skip-reason`（:102）旁边，用 token，不新增颜色字面量）：
```css
.rn-src { font-size: 11.5px; line-height: 1.45; color: var(--text-3); margin-top: 4px; }
.rn-src-del { color: var(--text-3); opacity: .85; cursor: help; }
.rn-src-ai { color: var(--text-3); }
```
深浅主题都走 `--text-3`，无浅色特例需求；窄屏（≤600px，表格已横滚）不掉列。

**7.2 顶部计数**（`rnCounts` :418，`#rn-counts` :235）在「N 项已识别」后加两枚 chip（沿用 `.chip` 现有样式，不新增变体）：
- `原标题精简 <b>N</b>`（有 N>0 才显示）
- `待识图 <b>M</b>`（pending+failed 且非 title 的条目，有则显示）

**7.3 无视觉模型也可用**：现在 `start_queue`（:1168）一上来就 `_vision_missing()` 报「未配置视觉模型」。
- 若队列里**没有**要 AI 的条目（全部已由 title 精简出建议）→ 「开始拟名」按钮前端 disabled，`title="本轮无需识图：已按原标题精简 N 条"`，后端 `start_queue` 也返回 `{"ok": True, "message": "无需识图：标题已精简"}` 而不报缺配置。
- 若既有 title 又有待识图条目 → 正常启动队列，仅处理 pending/failed（现有逻辑天然如此）。

**7.4 文案（照抄，别自创）**：
- 来源：「原标题精简」「AI 识图」
- 删除提示 tooltip：`已删除：极品福利姬 / @manchuan369 / _20261231_1840`
- 扫描完成 toast 追加：` · 已按原标题精简 N 条（未调用视觉模型）`（N=0 不追加）
- 回退原因提示（放状态列 `rn-err` 旁不加图标，仅 title）：`标题无可精简，已排入识图队列`

## 8. 数据与实现落点（给 developer，别自由发挥）

后端 `services/rename_service.py`：
1. 新增常量 + `clean_title()` + `title_suggestion()`（§3.1 原样搬，`_meaningful_len` 已有 :130 可直接复用）。
2. `_merge_scan`（:663）建条目时对每条 `f["category"]` 非空的算 `title_suggestion(f["name"], spec)`：
   - `name` 非空 → `suggested = dedupe_name(name, taken)`、`status = "suggested"`、`name_source = "title"`、`removed = [...]`、`title_fallback = ""`；**沿用已有条目的 suggested 时不动**（与现状「同路径已有拟名/状态沿用」一致）。
   - `name` 为空 → 现行为（`status="pending"`、`suggested=""`）、`name_source=""`、`title_fallback=<原因码>`。
   - `spec = load_config()["name_spec"]`（已有）；`taken` 取法参考 `_taken_names`（:1101）。
3. `_process_one`（:1117）成功后写 `name_source = "vision"`（`vision` 兜底条目来源标记）；重试/重跑队列不改 title 条目的既有值。
4. `load_items()`（:548）读旧清单没有 `name_source` 的条目补空串（不得 KeyError）；`/api/rename/items`（`routers/rename.py:109`）直接吐 `load_items()`，字段自动带出，不用改路由。
5. `start_queue`（:1168）：`_vision_missing()` 之前先看有没有 `pending/failed` 条目；没有就返回 `ok=True` + 「无需识图」文案。
6. `confirm_rename`（:1247）不要重算 title 建议，也不要覆盖用户手改的名字（现有的 `sanitize_suggestion` 链路保持）。
7. `DEFAULT_PROMPT` / `spec_instruction` / `build_messages` **一个字都不改**（AI 兜底路径不动）。

前端 `templates/rename.html`：§7 的四处（`rnItemRow` :471、`rnCounts` :418、`start_queue` 按钮态、toast 文案）+ 两行 CSS。

**不要做的**：不改 `classify_name`/`_classify_builtin`/`_is_underscore_stack`；不改 `spec_matches`/`spec_instruction`；不动改名执行与撤销；不加设置项（除 owner 另外点头要开关）。

## 9. Evaluator 验收清单（逐条勾）

后端：
- [ ] §4 四条截图 fixture 逐字命中（新 `tests/test_title_first.py` 参数化，断言 `clean_title` 输出 + `removed` 集合）
- [ ] §5 表 12 条边界逐条命中（含 3 条「不变」、4 条回退 AI 原因码）
- [ ] 幂等：`clean_title(clean_title(x)) == clean_title(x)`，§5 全表
- [ ] `title_suggestion` 决策：4 条截图返回 `name_source="title"`；`ScreenRecording_…`、`AgAD…`、`2024-05-01`、`cocopie…` 返回对应 `title_fallback` 且 `name=""`
- [ ] 有模板 `{作者}-{描述}` 时：截图 2 落 `spec_mismatch` → 走 AI；无模板时走 title（两种都要有用例）
- [ ] `_merge_scan` 后条目字段：`name_source="title"`、`suggested` 已填、`status="suggested"`，且 `_queue_run` 不处理它（模拟队列启动，断言 title 条目不进 `_process_one`、0 次 `call_model`）
- [ ] `start_queue`：全是 title 条目时返回 `ok=True` + 「无需识图」文案，**不**报「未配置视觉模型」
- [ ] 旧 `.rename_items.json`（无 `name_source` 字段）加载不炸
- [ ] 冲突：同目录已有同名 → `dedupe_name` 生效，`-2` 尾正常
- [ ] 全量 `pytest -q` 不回落（当前 590 passed / 0 failed / 0 skipped 基线）
前端：
- [ ] 深浅主题 × 桌面/窄屏（600px）四张截图：来源行「原标题精简 · 删 N 处」/「AI 识图」显示正确，无换行错位、不撑破列
- [ ] tooltip 文案为「已删除：…」，四项按删除顺序，`/` 分隔
- [ ] 全 title 场景「开始拟名」按钮 disabled 且 title 提示正确；混合场景可点
- [ ] `#rn-counts` 两枚新 chip 在 0 条时不显示；点「仅看已识别」计数一致
- [ ] 手改新名后来源行不消失（仅提示来源，不锁输入）

## 10. 非目标 / 后续

- 不做「清洗结果按模板重排」（§6）。
- 不做水印词表可视化编辑（`JUNK_WORDS` 先写死在 `rename_service.py`；后续若要做，放设置页命名规格卡下方，别放 rename 页）。
- 不做逐文件「清洗预览/对比高亮」（当前只给来源行 + 删除 tooltip）。
- 不动分类判定与命名规格模板语义；`underscore` 类的好标题在清洗后不再进 AI，是这次顺带的确定性收益，但判定本身不改。
