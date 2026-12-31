# tgb 阶段A 基线审计（2027-01-01）

- 仓库 HEAD：`3bab5d9`（feat(settings): 命名规格去重收尾）
- 环境：Windows / Python 3.14.7 / pytest 9.2.0，本地隔离实测（不连 TG、不连 OpenList、不碰生产数据）
- 状态：**完成（阶段A）**。本报告只审计、不改变功能代码。所有数字为本地实测，VPS/NAS 上绝对值会不同，热点排序与相对量级可参考；阶段B 每改一项须在目标机复测前后值。
- 未测项（诚实标注）：HTTP 全链路 TTFB（需登录态隔离实例，未在本机冒充）、OpenList 上传吞吐与 TG 下载吞吐（网络/外部服务 bound，需 VPS 带真实凭据测，方法见 §6.3）。

---

## 1. 代码量基线

统计口径：`pathlib rglob` 数行，排除 `.git/build/dist/data/buildpyi/openlist-review/.tmp` 等目录；vendor 压缩 JS 单独标注。

| 类别 | 行数 | 文件数 | 备注 |
|---|---:|---:|---|
| Python 总计（含 tests） | 47,523 | 108 | |
| Python 生产（不含 tests） | 38,559 | 68 | core 9,428 / services 20,050 / routers 7,113 / scripts 922 / 根目录 505 |
| Python tests | 8,964 | 40 | |
| HTML（templates + partials + init_live + extension 页） | 16,166 | 35 | 其中内联 `<script>` 7,173 行、内联 `<style>` 1,518 行 |
| JS 自有（static + extension， vendor 压缩包除外） | 10,692 | — | vendor 三件套合计仅 ~20 行（压缩） |
| CSS | 7,039 | 4 | main.css 4,153 / skin.css 1,278 / tokens.css 206 / extension sidepanel 1,402 |
| **生产代码合计（py+html+js+css）** | **≈71,866** | — | |

Top Python 大文件：

| 文件 | 行数 |
|---|---:|
| core/kurigram_backend.py | 2,418 |
| services/archive_service.py | 2,369 |
| services/openlist_service.py | 1,947 |
| services/task_service.py | 1,854 |
| core/state.py | 1,626 |
| services/rename_service.py | 1,569 |
| routers/library.py | 1,531 |
| tests/test_rename.py | 1,446（测试） |
| services/m3u8_service.py | 1,421 |
| core/backend.py | 1,319 |
| routers/system.py | 1,266 |
| services/thumb_frame_service.py | 1,253 |
| services/browse_service.py | 1,138 |
| services/multidisk.py | 1,106 |
| core/config.py | 1,080 |

Top 前端大文件：`static/js/app.js` 4,958 行（220 KiB / gzip 54 KiB）、`static/css/main.css` 4,153 行（152 KiB / 39 KiB）、`templates/settings.html` 2,904 行（179 KiB / 37 KiB）、`extension/sidepanel/main.js` 2,751 行、`templates/browse.html` 2,129 行（106 KiB / 28 KiB）、`static/css/skin.css` 1,278 行（58 KiB / 11 KiB）。

最长函数（可维护性热点，阶段B/P2 拆分候选）：`m3u8_service._download_worker` 362 行、`archive_service._auto_archive_sweep_impl` 255 行、`watch_service.parse_chat_history_notes` 254 行、`archive_service._archive_worker` 251 行、`task_service._dashboard_stats` 250 行、`api_tg_quick_download` 242 行。

去重/死代码候选汇总（§3.3/§3.4 给细节）：CSS 跨文件同选择器+同规则体重复 **26 组**；JS 同名同义函数多处复制（DirPicker 一整套约 10 个函数在 login/settings 两页各一份、`toast` 3 份、`fmtBytes` 3 份、`esc` 3 份）；未被引用函数候选 19 个（需复核，见 §3.4）；pyflakes 未用导入 49 条。可安全削减量级估算见 §5（约数百至两千行，**不是 80%**）。

## 2. 测试基线

- `python -m pytest -q`：**537 passed / 9 skipped / 0 failed**（5.6s，两次复跑一致；2027-01-01 本地）。
- 9 skipped 归类：POSIX 权限位断言 2 条（`test_rename.py:144`、`test_state_io.py:16`，Windows 无）；需要 ffmpeg 7 条（`test_thumb_frame.py`，本机未装）。
- 目标形态「VPS 0 failed / 0 skipped」的差距：① 本地这 9 条 skip 在 VPS（Linux + ffmpeg）上应转通过；② VPS 现有 5 条 env-dependent 失败，根因见 §3.1。

## 3. 静态隐患

### 3.1 VPS 形态 5 条失败：根因已复现（测试隔离缺陷，非生产逻辑 bug）

`local_data_roots()` 优先级为 **①界面选择（`_UI_CONFIG["data_dirs"]`，导入期从 `.ui_config.json` 读入）> ②`TG_DATA_DIRS` env > ③`TG_DATA_DIR` env**。

- `tests/test_multidisk.py` 两个 TestCase 的 `setUp` 只保存/设置 `TG_DATA_DIRS`，**从不清 `_UI_CONFIG["data_dirs"]`、不保存 `TG_DATA_DIR`**。VPS 进程的 `_UI_CONFIG` 在 import 时已装载该机真实持久化配置（init 时保存过选盘），于是 `_ui_roots()` 永远返回 VPS 真实根，测试里 mkdtemp 的两块「假盘」根本不生效。
- 复现（本机模拟 VPS 配置污染：`state._UI_CONFIG["data_dirs"]=[{"volume":"","path":"/data"}]` 后跑两文件）：**19/42 条失败**，典型报错 `AssertionError: '\data' != 'C:\...\tgb-md-b-...'`（`test_pick_auto_most_free`、`test_summary_sums_two_disks`、`test_same_mount_*`、迁移类等）。VPS 实际只红 5 条，说明该机持久化 `data_dirs` 形态介于两者之间（部分根与 defaults 重合）——机制相同，红条数取决于该机配置值。
- 对照实验：仅设 `TG_DATA_DIR=/data`（env，无 UI 污染）→ 42 条全过；说明触发条件是 **UI 配置污染**，不是单盘 env。
- `test_download_root_follow.py` 相对健康：每条用例显式写 `data_dirs` 并在 tearDown 还原；但 `setUp` 未清 `TG_DATA_DIR`，`test_no_selection_keeps_default` 依赖 `TG_DOWNLOAD_DIR`——在该机 env 带 `TG_DATA_DIR=/data` 且 `_rel_for` 口径变化时可能飘，阶段B 一并加固。
- 修复方向（P0，纯测试侧）：两个文件 `setUp` 统一快照并清空 `_UI_CONFIG["data_dirs"]`、保存/弹出 `TG_DATA_DIR`、`TG_DATA_DIRS`、`TG_DOWNLOAD_DIR`，`tearDown` 还原；另加一条「污染探针」用例（先塞假 data_dirs 再断言被隔离）。生产代码零改动。
- 附带发现（同一机制的生产侧含义）：`_UI_CONFIG` 导入期一次性装载，进程内任何代码改它都会影响全进程——这在生产是单进程设计的有意取舍，但测试同进程跑多文件时天然互相污染，阶段B 可考虑进程级 fixture。

### 3.2 真 bug（pyflakes ≥95% 置信，已实测复现）

`core/config.py:100-101` 使用 `sys.stderr` / `sys.exit(1)`，但模块顶部未 `import sys`（只有第 80、125 行的 `import sys as _sys` 函数内/尾部导入），且 `_check_data_dir(APP_ROOT_DIR)` 在第 104 行导入期就被调用。本机复现：

```
$ TG_DATA_DIR=/proc/tgb-nope-data python -c "import core.config"
NameError: name 'sys' is not defined. Did you mean: '_sys'?
  File "core/config.py", line 100, in _check_data_dir
```

即 NAS 上数据目录不可写（正是这段代码要友好提示的场景）时，用户看不到提示、只看到 traceback（含糊的「容器反复重启」）。修复 1 行：顶部加 `import sys` 并删函数内别名导入；加一条子进程回归用例。属 P0。

### 3.3 静默吞异常（仓库自带工具审计）

- `python scripts/audit_silent_except.py`（HEAD `3bab5d9`）：except 处理器总数 **1,075**，已处理（有 log/raise/可观测返回）582，**裸吞 492（wide 250 + narrow 242）**；裸 `except:` 全仓仅 1 处。
- 裸吞重灾区（文件级）：`services/multidisk.py` 36、`services/thumb_frame_service.py` 35、`core/kurigram_backend.py` 26、`routers/system.py` 25、`services/task_service.py` 20、`core/backend.py` 19、`services/m3u8_service.py` 19、`services/openlist_service.py` 19。
- 典型形态：请求体解析 `except Exception: pass`（如 `routers/rename.py` 多处）、配置读取失败回默认、缩略图/探针失败静默降级。多数是刻意的容错，但无日志意味着线上出问题时无迹可查。阶段B 策略：不要求逐个加日志，先给「用户可感知路径」（保存设置、改名、归档、迁移、下载落盘）补 debug 级日志，工具设 `--max-bare` 门禁防回升。

### 3.4 死代码候选（需逐条复核后才能删）

以「函数名在全仓 py/html/js 仅出现定义 1 次」筛，非路由处理器，共 19 个：

| 候选 | 文件:行 | 复核要点 |
|---|---|---|
| `torrent_info_hash` | core/bencode.py:144 | 纯函数无引用，可删类 |
| `reset_cache` | core/removed_files.py:158 | 可能预留给测试/运维入口 |
| `search_files` / `alias_for_kurigram` | core/kurigram_backend.py:354/482 | 疑似后端协议面/动态分发，先查 `BACKEND.*` 字符串调用 |
| `high_water_disks` | services/multidisk.py:296 | 注释自述「兼容旧名」，查外部 import |
| `download_base_for` / `migrate_file` / `_openlist_mtime_epoch` / `_openlist_fs_remove` / `openlist_download_to_file` / `openlist_storages` / `_browse_frame_counts` / `_doctor_hint_restart` | 多文件 | 逐个全仓 grep（含 extension/脚本调用）后判定 |
| `_reset_overrides_cache_for_tests` / `_wait_migration_for_tests` / `is_lost` / `clear_lost` | services/multidisk.py | **测试在用**（tests 目录被排除于本次扫描），保留 |
| `visit_*` | scripts/audit_silent_except.py | AST visitor 框架回调命名，保留 |

结论：真正可删的预计只有前两类的一部分，量级 ~100–300 行。先建白名单再删，禁止按扫描结果盲删。

### 3.5 pyflakes 全量（app 代码）

983 条告警中：21 条是 `from core/services import *` 的「unable to detect undefined names」（`bridge_server.py` + 各 router），其余大头是 star-import 连带的重定义噪声；真实项：未定义名 2 条（即 §3.2 的 `sys`）、未用导入 49、赋值后未用 6、未用 `global` 声明 6。阶段B 先消除 star-import（或至少在 `bridge_server.py`），再把 pyflakes 转绿作为门禁——否则真 bug 会继续淹没在噪声里（本次 `sys` 就是例子）。

### 3.6 重复代码

- **CSS**：`main.css` 与 `skin.css`（后者加载在前者之后做覆盖）之间有 **26 组选择器+规则体完全相同**（如 `::-webkit-scrollbar`、`.btn:active`、`.switch input`）。完全相同 = 后加载者纯冗余，删前一份不改变渲染；但需逐条确认不是「skin 独立成主题」的有意保留。另有多个选择器出现 3–4 次（响应式/状态变体，多为正当）。
- **JS**：目录选择器（DirPicker）整套逻辑在 `templates/login.html` 与 `templates/settings.html` 各一份（`renderCrumbs/renderList/gotoDir/paintCards/renderCards/closeNewForm/submitNewDir` 等同名同义），`toast` 在 `app.js` + onboarding + tasks 三处，`fmtBytes`/`esc` 各 3 处，`schedule` 3 处。`app.js` 内 `fetch(` 60 处、`innerHTML` 34 处——封装一个请求层与 esc/fmt 工具层可收敛数百行。
- **Python**：未发现大面积整函数复制；同名函数（`default_root`、`public_config`）经比对为不同语义，不合并。

### 3.7 全局可变状态与并发面（风险提示，未证实为现行 bug）

`core/state.py` 有 19 个模块级可变 dict（`_UI_CONFIG`、`_DOWNLOADED_REGISTRY`、`_ARCHIVE_JOBS`、`_WAITING_DISK_TASKS` 等）；全仓 `threading.Thread` 4 处、`asyncio.create_task` 27 处、`asyncio.Lock` 20 处、`asyncio.to_thread` 22 处。风险形态：请求协程写配置/台账的同时，迁移线程/watchdog 线程读同一 dict；`save_json` 落盘时机若与并发写交错可能互相覆盖。阶段B 应对「配置保存」「台账更新」「迁移状态机」三条路径做定点审查 + 并发回归用例，不要全仓改造。

### 3.8 其他小项

- `services/rename_service.py:196/239` docstring 非法转义 `\s` 触发 SyntaxWarning（未来 Python 将升级为 SyntaxError，3.14 已警告）：改 raw 字符串即可，P0 顺手带走。
- 无 TODO/FIXME 堆积（全仓仅 1 处无关命中）——债务主要在吞异常与重复，不在显式标记。

## 4. 性能基线（本地隔离实测，函数级；复现命令见 §6）

| 项 | 实测（本机） | 判断 |
|---|---|---|
| 进程冷启动 `import bridge_server`（子进程×3） | min 702 ms / median **709 ms** | `import core.state` 已占 577 ms；大头是解释器+依赖+模块期初始化。绝对值不可与 VPS 直接比，阶段B 用同一命令在 VPS 复测 |
| `classify_name(name, "{作者}-{描述}")` | median **0.026 ms/个** | 不是热点 |
| `spec_preview`（600 样本全量传入） | median **16.7 ms**，p95 17.1 ms（n=30） | **可测的真热点（小）**：先对全部样本跑 `classify_name`（rename_service 1482–1487 行），再由 `_pick_samples` 只取 3 条。常见情况首 3 条即混合——全量 600 次分类纯浪费 |
| `spec_preview`（非法模板） | 0.002 ms | 校验短路，无问题 |
| 云端搜索过滤 `_cloud_search_filter`（5,000 行合成行） | q=空 0.32 ms；q=无匹配 1.6 ms；q=少量命中 1.8 ms；q=全命中 **11.5 ms**（含每行高亮 HTML 生成） | 服务端过滤非瓶颈（毫秒级）；体感慢更可能在渲染行数/缩略图请求数，阶段B 须以 VPS 浏览器网络面板定性后再动手 |
| 大目录扫描（600 文件 / 5 子目录，隔离 tmp） | os.walk 7.7 ms / os.scandir 7.5 ms | 同量级；下载目录扫描已有缓存+失效逻辑，无 100× 空间 |
| 本地读吞吐（64 MiB，1 MiB 分块） | ~23 ms ≈ **2.8 GiB/s**（pagecache） | 仅本机上限参考，非网络吞吐 |
| `multidisk._copy_progress` 拷贝 64 MiB | median ~51 ms ≈ 1.25 GiB/s | 本地拷贝上限参考；归档上传真实吞吐 = OpenList 往返，见 §6.3 |

未测、不得编数字：列表页真实 TTFB（需登录态全栈）、归档上传 MB/s（需 OpenList 通道）、重命名扫描端到端（涉及磁盘 I/O 与模型时延）。

## 5. 优化与修复清单（P0/P1/P2）

| 级 | 项 | 预期收益 | 风险/成本 |
|---|---|---|---|
| P0 | 修 `core/config.py` 的 `sys` 未定义（顶部 `import sys`）+ 子进程回归用例 | 数据目录不可写时从 traceback 变明确日志+退出码 1 | 极低；1 行逻辑 |
| P0 | 测试隔离：`test_multidisk`/`test_download_root_follow` 快照清空 `_UI_CONFIG["data_dirs"]` 与 `TG_DATA_DIR*`，加污染探针用例 | VPS 5 条飘测转绿，阶段B 有可信回归基线 | 低；纯测试侧 |
| P0 | `spec_preview` 提前终止：收集首 3 条且混合、或找到第一个异类后即停（保持 `_pick_samples` 语义） | 典型请求分类部分从 ~16.7ms(600样本) 降到 <1ms；**须 VPS 同命令复测才可宣称** | 低；补「全同类样本仍正确」用例 |
| P0 | `rename_service` 两处 docstring 改 raw 字符串 | 消 SyntaxWarning，防未来 Python 升级断裂 | 零 |
| P1 | 静默吞异常分批治理 + `audit_silent_except --max-bare` 门禁：先 multidisk/thumb_frame/kurigram_backend/system 四文件，用户可感知路径补日志 | 线上问题可观测；防新增裸吞回升 | 中；逐个判断刻意容错 vs 漏日志 |
| P1 | 消除 `from core/services import *`（bridge_server 与 routers），pyflakes 门禁转绿 | 真 bug（如 §3.2）不再淹没于噪声 | 中；靠全量测试兜底 |
| P1 | JS 去重：DirPicker 抽共享组件（login/settings 共用）、`toast/fmtBytes/esc` 单一实现 | 约数百行；两页行为一致 | 中；逐页回归选盘路径 |
| P1 | CSS 去重：删 26 组完全相同规则（保留 skin 语义） | ~100 行级，减小首屏 CSS | 低-中；须核对主题意图+视觉回归 |
| P1 | 清未用导入 49 条、死代码候选逐条复核（先建白名单） | 数十至数百行 | 低；删前全仓复核动态调用 |
| P2 | giant 函数拆分（`_download_worker` 362 行等）、`app.js` 按页拆文件 | 可维护性，非性能 | 中-高；性能项之后单独立项 |
| P2 | 真实链路计时埋点：VPS 记录 library/归档/重命名扫描服务端耗时分布 | 阶段C 对比报告有真数据 | 低；只加计时日志 |

### 关于「100× / 减 80%」的可达性（诚实评估）

- **不可达，也不应当作承诺**：热点本身只有毫秒级（分类 0.026ms、搜索过滤 ≤11.5ms/5000行、扫描 7.5ms/600文件），端到端体感由 TG/OpenList 网络往返、缩略图与渲染行数主导，本地代码优化无法产生 100×；减 80% 等于删功能，与「功能一个不少」冲突。
- **真实可承诺的目标**（阶段B 逐项复测后宣称，不达不宣称）：
  1. `spec_preview` 典型场景分类次数 600→≤4，该函数样本段耗时 **-90% 以上**（其余场景不变）；
  2. VPS 全量 pytest **0 failed**（5 条飘测清零；Linux+ffmpeg 后 9 条本地 skip 消失）；
  3. 代码净减 **3–7%**（约 1,200–2,500 行：JS/CSS 去重 + 死代码/未用导入），零功能回退；
  4. 裸吞异常先降可达比例（如 -25%）并设门禁防回升，不承诺清零；
  5. 启动耗时不承诺比例改善——仅 VPS 复测基线后，有把握再单独立项。

## 6. 复现方法（阶段B/C 沿用同一命令对比）

### 6.1 代码量 / 测试 / 静态

```
python -m pytest tests -q -rs                       # 537 passed / 9 skipped（本地）
python -m pyflakes core services routers bridge_server.py
python scripts/audit_silent_except.py               # 裸吞基线（会写 docs/reports/，跑完注意 git 状态）
TG_DATA_DIR=/proc/tgb-nope-data python -c "import core.config"   # §3.2 复现（修复前 NameError）
```

### 6.2 性能（隔离函数级，样本量与 §4 一致）

```python
import sys, time, statistics
sys.path.insert(0, ".")
from services.rename_service import spec_preview
samples = [f"优优-第{i}期-夏日甜点教程 1080p.mp4" for i in range(600)]
ts = []
for _ in range(30):
    t0 = time.perf_counter(); spec_preview("{作者}-{描述}", samples=samples)
    ts.append((time.perf_counter()-t0)*1000)
print("median ms:", statistics.median(ts))
# 云端过滤：行形状须含 filename 键（见 routers/library._cloud_filename_of）
from routers.library import _cloud_search_filter
rows = [{"filename": f"video-{i:05d}-dessert.mp4", "drive": "quark",
         "remote_dir": "/a", "mediakind": "video"} for i in range(5000)]
# 启动：子进程计时 import bridge_server（×3 取 median）
```

### 6.3 真实链路（阶段B 在 VPS 执行，本地不编数字）

- TTFB：登录态对 `/library/cloud`、`/library/local`、`/rename`、`/settings` 各发 20 次 GET 记录服务端耗时（curl `--write-out` 或浏览器面板），须先灌 500+ 条云端行并注明样本量。
- 归档吞吐：固定已知大小文件走正常归档链路计时，注明 OpenList 目标盘类型；本地拷贝上限（§4）只作对照。
- VPS 形态回归：`python -m pytest tests -q` 在 VPS 容器内执行（Linux + ffmpeg 齐备时预期 0 skipped），与本地 537/9 对照。

## 7. 阶段B 准入条件（本审计的交付口径）

1. P0 四项先行（sys 修复、测试隔离、spec_preview 提前终止、SyntaxWarning），每项附回归用例与前后实测；
2. 每改一项跑全量 pytest，VPS 形态以 0 failed 为准入线；
3. 任何「提升 X%」宣称必须能对应 §6 同一命令在同一机器的前后数字；
4. 不在阶段B 混入无关重构（P2 拆分项单独立项）。
