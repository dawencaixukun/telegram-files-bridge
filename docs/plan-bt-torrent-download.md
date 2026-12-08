# 种子（BT）下载接入方案

> 状态：方案待评审，尚未写代码
> 日期：2026-12-08
> 下载引擎：rqbit v9.1.0（Rust，单二进制），已部署 vps3

## 1. 目标与边界

**目标**：在 tgb 里加一条与「TG 下载」平行的第二条下载管线 —— 用户贴磁力链接或上传 .torrent，tgb 交给 rqbit 拉取，完成后自动进现有的 OpenList 归档管线，落在「本地在存 / 云端归档」里与其他资产一致。

**不做的**：
- 不自研 BT 协议栈（DHT / tracker / piece 校验全部交给 rqbit）。
- 不替换 TG 排版下载，两者并存、共用归档出口。
- 不在本轮做 RSS 订阅与做种率运营。

## 2. 现状（已完成的部署事实）

| 项 | 值 |
|---|---|
| 二进制 | `/usr/local/bin/rqbit`，v9.1.0，md5 `60330dfacc48d9a230671a63a87dcee7` |
| 服务 | `/etc/systemd/system/rqbit.service`，enabled + active，`Restart=always` |
| HTTP API | `http://127.0.0.1:3030`（只监听回环），Basic Auth |
| 凭据 | `rqbit:<随机24hex>`，明文存 `/root/tg-files/.rqbit_auth`（600） |
| 下载目录 | `/root/tg-files/app-data/bt-downloads` |
| 会话持久化 | `/root/tg-files/app-data/rqbit-session`（JSON，8K） |
| BT 监听 | TCP `[::]:4240`，DHT `[::]:50075`，上传限速 1 MiB/s |
| 真机烟测 | Debian 13 netinst 757MB / 3032 片，42 秒完成，产物已清理 |

## 3. 总体架构

```
浏览器 /api/bt/submit
   │
   ▼
routers/bt.py ──页面 /bt + JSON API（CSRF 双提交）
   │
   ▼
services/bt_service.py ──任务模型、.bt_tasks.json 持久化、轮询循环
   │                        │
   │ HTTP                   └─ 完成回调 → _archive_enqueue() → OpenList
   ▼
core/rqbit_client.py ──127.0.0.1:3030（Basic Auth，读 .rqbit_auth）
   │
   ▼
rqbit 进程（独立 systemd 单元，与 tg-bridge 生命周期解耦）
```

**关键取舍**：rqbit 跑独立进程而不是内嵌/子进程托管。理由：它有自己的持久化会话与 DHT 表，重启 tgb 不该打断正在跑的种子；反过来 rqbit 挂了也不该拖垮 tgb，tgb 侧按「接口不可达」降级显示即可。

**三层职责**：
- `core/rqbit_client.py`：只管 HTTP 细节（超时、Basic Auth、错误归一），不碰业务语义。
- `services/bt_service.py`：任务生命周期、进度聚合、完成判定、归档接线。
- `routers/bt.py`：页面渲染与 JSON 契约，鉴权与 CSRF 复用现有中间件。

## 4. rqbit API 契约（v9.1.0 实测，非文档推断）

### 4.1 入队

```
POST /torrents?list_only=true|false&overwrite=true
Body: 原始 .torrent 二进制  或  magnet:?xt=urn:btih:<40hex>
```

返回：

```json
{"id":0,"details":{"id":0,"info_hash":"e75a1a6b…","name":"debian-13.8.0-amd64-netinst.iso",
"output_folder":"/root/tg-files/app-data/bt-downloads/","total_pieces":3032,
"files":[{"name":"…","components":["…"],"length":794820608,"included":true,
"attributes":{"symlink":false,"hidden":false,"padding":false,"executable":false}}]},
"output_folder":"…","seen_peers":null}
```

- `?list_only=true` 只解析不入队（200），用于「提交前预览文件清单与总体积」。
- `files[].components` 是子目录结构，多文件种子归档时必须靠它还原目录层级。
- **磁力必须带合法 btih**：传 `btih:000…` 时 rqbit 直接断开连接（curl 返回码 000），不会给 4xx。所以 tgb 侧必须先做格式校验，不能把用户输入原样透传。

### 4.2 进度（唯一可用的渐进端点）

```
GET /torrents/{id}/stats/v1
```

```json
{"state":"live","file_progress":[…],"error":null,
"progress_bytes":794820608,"uploaded_bytes":0,"total_bytes":794820608,"finished":true,
"live":{"snapshot":{"downloaded_and_checked_bytes":…,"downloaded_and_checked_pieces":3032,…},
"download_speed":{"mbps":0.0,"human_readable":"0.00 MiB/s"},
"upload_speed":{…},"time_remaining":null}}
```

- **完成判据**：`finished == true` 或 `progress_bytes == total_bytes`（两者都用，防止 finished 字段在某些状态缺失）。
- `GET /stats`（全局）与 `GET /torrents/{id}/stats` 是**聚合值**，不含单任务进度，别拿错。
- `GET /torrents` 只有清单（id / info_hash / name / output_folder / total_pieces），无进度。

### 4.3 动作

| 端点 | 语义 | 实测 |
|---|---|---|
| `POST /torrents/{id}/pause` | 暂停 | 200 |
| `POST /torrents/{id}/start` | 继续 | 200 |
| `POST /torrents/{id}/forget` | 从清单移除，**保留磁盘文件** | 200 |
| `DELETE /torrents/{id}?delete_files=true` | 想删文件 | **405** |
| `POST /torrents/{id}/delete` | 同上 | **500** |

**硬结论**：v9.1.0 的 HTTP API 没有可用的删文件接口。`forget` 只清清单。所以「取消并删除」必须由 tgb 自己 `shutil.rmtree`，且**必须先 forget 再删盘**，顺序反了 rqbit 会继续写已删目录。

### 4.4 两个坑

1. **`id` 不稳定**：rqbit 内部自增 id，进程重启后重新分配。tgb 的任务表必须用 `info_hash` 做稳定键，每轮同步用 `GET /torrents` 重建 `info_hash → id` 映射，不能把 id 当主键存盘。
2. **没有 OpenAPI**：`/docs/openapi.json` 与 `/webui` 都 404，契约只能靠实测维护（本方案第 4 节即为基线）。

## 5. 任务数据模型

沿用 `services/m3u8_service.py` 的既有风格（`_M3U8_TASKS_FILE` + 原子写 `os.replace(tmp, …)`），保证两套任务表读代码一致。

```python
_BT_TASKS_FILE = os.path.join(APP_ROOT_DIR, ".bt_tasks.json")
_BT_TASKS: Dict[str, Dict[str, Any]] = {}      # 键 = 内部 id
_BT_MAX_CONCURRENT = 3                          # 对齐 _M3U8_MAX_CONCURRENT_DOWNLOADS
_BT_MAX_QUEUE = 50

task = {
    "id": "bt_20261208_ab12cd",        # 内部主键
    "info_hash": "e75a1a6b…",          # 与 rqbit 对齐的稳定键
    "rqbit_id": 0,                     # 每次同步刷新，仅作缓存
    "name": "debian-13.8.0-amd64-netinst.iso",
    "source": "magnet" | "torrent",
    "source_ref": "magnet:?xt=…" ,     # magnet 原文；torrent 则存上传文件名
    "files": [{"path": "…", "length": 794820608, "components": ["…"]}],
    "total_bytes": 794820608,
    "downloaded_bytes": 0,
    "download_speed": "0.00 MiB/s",
    "state": "queued|downloading|paused|finished|failed|canceled",
    "error": None,
    "out_dir": "/root/tg-files/app-data/bt-downloads",
    "created_at": 0, "started_at": None, "finished_at": None,
    "archive": {"status": "none|queued|done|failed", "job_ids": [], "remote_dir": ""},
}
```

## 6. 集成点（改哪些文件，接到哪一行）

| # | 位置 | 改动 |
|---|---|---|
| 1 | `core\rqbit_client.py`（新建） | `rqbit_add_torrent(bytes\|str, list_only=False)`、`rqbit_list()`、`rqbit_stat_v1(rid)`、`rqbit_pause/start/forget(rid)`；从 `/root/tg-files/.rqbit_auth` 读凭据，未配置时整体降级为「BT 未启用」 |
| 2 | `services\bt_service.py`（新建） | 任务模型 + `.bt_tasks.json` + `bt_poll_loop()`（3~`5s 一轮）+ `bt_submit()` / `bt_cancel()` / `bt_delete(delete_files)` |
| 3 | `routers\bt.py`（新建） | `GET /bt` 页面；`POST /api/bt/submit`、`/api/bt/list`、`/api/bt/cancel`、`/api/bt/delete`、`/api/bt/pause`、`/api/bt/resume`、`/api/bt/archive` |
| 4 | `routers\__init__.py` + `bridge_server.py:26-39,88-100` | 导入并 `app.include_router(bt_router)` |
| 5 | `bridge_server.py:144-174` `@app.on_event("startup")` | 加 `asyncio.create_task(bt_poll_loop())` |
| 6 | `services\__init__.py:11-29` `_SUBMODULES` | 追加 `"services.bt_service"`（与 `"services.m3u8_service"` 同位置） |
| 7 | `templates\bt.html`（新建）+ `templates\base.html:69-85` | 「操作」组加 `<a class="nav-item" href="/bt">种子下载`，图标复用 `#ic-download` |
| 8 | `templates\settings.html` | 新增一张卡（order 号必须补）：rqbit 地址 / 是否启用 / 同时下载数 / 完成后自动归档 |
| 9 | `services\archive_service.py:1575 _archive_enqueue` | BT 完成后把每个产物文件（或整个目录）包成 job 丢进去，复用关键词分流 |

**归档接线细节**：
- 单文件种子 → `remote_dir = _keyword_dir_match(name)` 或 `defaultDir`，`local_path = out_dir/<name>`。
- 多文件种子 → 以种子名建目录逐个文件入队，保留 `components` 层级；目录关键词按种子名匹配。
- 归档 job 的 `id` 用 `bt_<task_id>_<idx>`，避免与 TG 任务 id 撞车（`_archive_enqueue` 按 id 幂等去重）。
- 归档失败不影响 BT 任务本身状态，只把 `archive.status` 标 failed 并保留本地文件。

## 7. 分阶段交付

**P0（最小闭环，约 1 个提交）**
提交磁力 / 上传 .torrent → 入队 → 轮询进度 → 页面列表可见进度条与速度 → 完成后通知 → 一键归档进 OpenList。

**P1（体验补全）**
暂停 / 继续 / 取消（含删盘）、文件清单预览（`list_only`）、多文件种子按目录归档、磁盘水位联动（超阈值自动 pause 全部）。

**P2（运营向）**
设置页限速与做种策略、RSS 自动拉种、BT 资产在「本地在存」里加来源徽标区分来源。

## 8. 风险与对策

| 风险 | 实测依据 | 对策 |
|---|---|---|
| **磁盘打满** | vps3 20G 盘仅剩 9.6G 可用 | 入队前按 `total_bytes` 做水位预检（现成 `watermark_service`），不足直接拒；下载中每轮巡检，超线全量 pause |
| **内存吃紧** | 总 1974MB，已用 1401MB | 并发上限 3；超大种子（>5000 文件）先 `list_only` 解析再决定是否入队 |
| **rqbit id 漂移** | 重启后自增重排 | 全程以 `info_hash` 为主键，id 只当缓存 |
| **删盘无 API** | `delete` 端点 405/500 | tgb 侧 `forget` → `shutil.rmtree`，且校验路径必须在 `bt-downloads` 之下 |
| **磁力格式非法导致连接被断** | curl 返回 000 | 正则 `^magnet:\?xt=urn:btih:[0-9a-zA-Z]{32,40}` 前置校验，不合法直接 400 |
| **rqbit 未启动** | — | client 层捕获连接异常，页面显示「BT 引擎未就绪」而不是 500 |
| **无入向 peer（NAT）** | UPnP 已开但云安全组未放行 4240 | P2 再评估；当前靠 DHT + 出向连接，公网种子实测可用 |

## 9. 需要拍板的四个决策

1. **下载目录**：继续用 `/root/tg-files/app-data/bt-downloads`，还是挂到 OpenList 的挂载盘下直接可见？建议前者（本地暂存区，归档后清理，与现有「本地在存」语义一致）。
2. **完成后是否自动归档**：建议默认「自动归档 + 保留本地」，在设置卡里给开关。
3. **是否做种**：当前上传限速 1 MiB/s 且 `forget` 前一直做种。建议归档成功后立即 `forget` 停种，省上行与句柄。
4. **取消语义**：`取消`是否默认删盘？建议默认删（BT 的中间产物没有留存价值），页面给单独的「仅停止、保留文件」次要按钮。
