# tgb 多后端方案：Kurigram + TDLib，单活切换

- 日期：2026-12-22
- 基线：本地 `main` 6aeabba 静态盘点 + 140vps 实测
- 状态：已实现（test 分支）：门面单活切换、Kurigram 后端全量
  （索引/回填/增量监听/下载引擎/登录向导/别名映射）、设置页后端卡、
  单元测试 tests/test_multi_backend.py。待 140vps 实机验证后由用户
  批准合并。kurigram 已进主 requirements（懒加载，未选中不加载）。

## 1. 背景与目标

现状：tgb（Python/FastAPI，实测约 96MB，13 天峰值约 103MB）本身很省；
内存大头是背后的 `tg-files-api` 容器（Java + TDLib，实测约 638MB，
占整机 2GB 的 31.5%，容器上限 1GB 已用 62%）。

目标：tgb 支持两个可选后端，用户在设置里选一个：

| 后端 | 形态 | 定位 |
|---|---|---|
| TDLib | 现有 Java telegram-files 容器（:8123） | 稳定、功能全，内存大 |
| Kurigram | 内嵌在 tgb 进程内的 Python MTProto 客户端 | 省内存、无额外容器 |

预期收益：选 Kurigram 时整机省下约 638MB，tgb 合并内存估算
150–250MB（未实测，需 Phase 0 验证）。

## 2. 已定原则（不讨论项）

1. **单活**：任意时刻只跑一个后端。切换 = 关旧的、开新的。
   绝不后台多后端并行（内存扛不住，同账号双 session 还会
   互相抢下载、触发 FloodWait）。
2. **全局共享**：所有 Telegram 账号共享同一个选定后端，
   不按账号绑后端。单用户场景，按账号绑是过度设计。
3. **接口轻量**：Python 鸭子类型约定——方法名、参数、返回 dict
   形状一致即可。不要抽象基类、不要 DTO、不要插件注册表。
   最多一个 `typing.Protocol` 写签名给类型检查，运行时零成本。
4. **不重构语言**：tgb 保持 Python。瓶颈在网络/磁盘/FloodWait，
   不在 Python 性能；Rust 重构省约 60MB 却要重写 2.8 万行后端。
5. **切换可逆**：两后端数据目录各自保留，切回去旧 session、
   旧索引都还在，天然回滚。
6. **不做自动故障切换**：后端挂了明确报错，不偷偷切另一个
   （session 与索引会分叉）。

## 3. 架构

```
                    ┌─────────────────────────────┐
  前端 (Jinja2/HTMX/Alpine) ── routers ── services
                    └──────────────┬──────────────┘
                                   │ 只调 BACKEND 约 10 个方法
                          ┌────────▼────────┐
                          │  BACKEND 单例    │  启动时按配置选一个实现
                          └───┬─────────┬───┘
                  ┌───────────▼──┐   ┌──▼───────────────┐
                  │ TdlibBackend │   │ KurigramBackend  │
                  │ (现有        │   │ (新增，内嵌)      │
                  │  BackendClient│   │  Client + SQLite │
                  │  基本原样)    │   │  索引 + 下载引擎  │
                  └──────┬───────┘   └──────────────────┘
                         │ HTTP/WS :8123
                  ┌──────▼───────────────┐
                  │ tg-files-api 容器     │
                  │ Java + TDLib          │
                  └──────────────────────┘
```

- 配置项：`TG_BACKEND=tdlib|kurigram`（环境变量为默认值，
  设置页选择落盘到 app-data，重启后生效选择）。
- `BACKEND` 单例在启动时按配置实例化对应实现，业务层无感知。
- 只实例化选中的后端，未选中的不 import 其重依赖
  （Kurigram 未选时不加载，省内存）。

## 4. 公共接口（约 10 个方法）

业务层实际调用盘点后，公共部分只留跨后端操作：

| 方法 | 说明 |
|---|---|
| `ping()` | 健康检查 |
| `list_telegrams()` | 账号列表（形状照旧） |
| `list_chats(telegram_id)` | 会话列表 |
| `list_files(telegram_id, chat_id, ...)` | 按会话列文件（分页/筛选） |
| `list_files_all_pages(...)` | 全翻页 |
| `list_all_files()` / `list_all_files_page_info()` | 全局文件列表 |
| `resolve_link(telegram_id, link)` | 解析 t.me 链接 |
| `start_download(...)` / `start_download_multiple(...)` | 启动下载 |
| `cancel_download(...)` / `remove_file(...)` | 取消 / 删除 |
| `fetch_file_bytes(telegram_id, unique_id)` | 缩略图字节 |
| `close()` | 优雅关闭（切换/停机时） |

返回继续用现有 dict 形状（含 `uniqueId`、`downloadStatus`、
`localPath` 等字段），前端和 services 不改。

### 不进公共接口的东西

- telegram-files 的门户认证（`auth_login`/`auth_bootstrap`/
  `auth_password`）、`get_setting`/`create_setting`：Java 后端专属。
  Kurigram 模式下 settings 改 tgb 本地存储，初始化门禁看本地标志
  （tgb 自有门户认证 `core/auth.py` 已独立存在）。
- `telegram_api` TDLib 方法直通：业务层实际只用了 6 个
  （GetChatHistory / GetMessage / GetRemoteFile / DownloadFile /
  SendMessage / SearchChatMessages），逐个改成具名方法，
  两后端各实现，消除 TDLib 形状泄漏。
- 登录向导 3 个方法（手机号/验证码/两步验证）：各后端自己实现
  同形状的向导接口，Kurigram 原生支持，session 落盘。
- 清理泄漏：业务层直接摸 `BACKEND._cache`（10 处）、
  `BACKEND._request`（2 处）、`_unwrap_files`（5 处）等私有成员，
  换后端前收回封装内，改为公开的缓存失效方法。

## 5. Kurigram 后端要新建的三块（主要工作量）

### 5.1 文件索引（最大一块）

Java 后端有自己的库，`/files` 和按会话列表都带
`downloadStatus` / `localPath`。Kurigram 没有索引，必须自建：

- SQLite 索引（放 app-data 下 kurigram 专属目录）：
  账号、会话、文件（chat_id、message_id、file_unique_id、
  file_id、文件名、大小、类型、日期、下载状态、本地路径）。
- 首次启用：按会话回填历史，限速分批（防 FloodWait），
  大频道设回填上限或按需回填，进度在 UI 可见、可暂停。
- 增量维护：Kurigram 消息 handler 监听新消息/编辑/删除，
  实时更新索引，替代轮询。
- 全局列表、搜索、筛选全部走本地索引查询。

### 5.2 文件身份

- TDLib 的 `uniqueId` 是归档台账、去重、缩略图索引的主键
  （archive_service 全篇以 unique_id 对账）。
- Pyrogram 系 `file_unique_id` 是另一套命名空间，旧台账对不上。
- 处理：Kurigram 模式下台账以 `file_unique_id` 为主键；
  迁移时用记录里已有的 chatId+messageId 回源建别名映射，
  缺失的用文件名+大小兜底；映射表落盘，切回 TDLib 时反向可用。
- 已下载文件本体不搬动，`localPath` 指向同一下载目录。

### 5.3 下载引擎

- 队列：任务落盘（SQLite），重启恢复未完成任务。
- 执行：`download_media` 带进度回调，进度经现有 WS 通道推前端，
  事件形状与现在一致。
- 取消：取消 asyncio task + 清理半成品文件（或保留 .part 续传，
  二期再说）。
- 限速与并发：**沿用设置页现有两层，不新定默认值**。
  一是设置页「下载」卡的并发上限 `autoDownloadLimit`
  （个/账号，默认 5，现存 Java 后端 settings，Kurigram 模式
  改存 tgb 本地，下载引擎按账号信号量读它）；
  二是 tgb 自有节流器 throttle_service（并发区间、放行间隔、
  日预算、保守/稳健/平衡三档），本就与后端无关，原样保留。
- 完成回调：更新索引 downloadStatus/localPath，触发归档流水线，
  与现在行为一致。

### 5.4 相对容易的部分

- 登录向导：手机号/验证码/两步验证原生支持；api_id/api_hash
  **复用现有的**（已确认在 tg-files-api 容器环境变量里，是用户
  自己申请的，不是项目自带公共 id）。api_id 标识的是应用不是
  登录 session，Kurigram 新建独立 session 即可，与 TDLib 的
  session 互不影响、可单独吊销；新申请一套没有实际隔离收益
  （同账号、同服务器、同 IP，限流是账号级的），还可能撞上
  my.telegram.org 的申请报错。取出后存 tgb 本地配置（600 权限），
  不进代码仓库、不进聊天。
- 多账号：多个 Client 实例，`list_telegrams` 形状照旧。
- 缩略图：按索引里存的 thumb file_id 下载；
  现有 thumb heal 逻辑（GetMessage+DownloadFile）可简化。
- 监听/订阅：消息 handler 替代轮询，甚至更实时。
- 发消息/搜索：SendMessage、SearchChatMessages 都有对应 API。

## 6. 切换流程（单活保证）

设置页切换后端时：

1. 查活跃下载任务：有则拦下让用户确认（不闷头切）。
   TDLib 下载进度在它自己库里，关开可续；
   Kurigram 任务落盘，回来可恢复。
2. 优雅关闭旧后端：
   - Kurigram：关所有 Client、刷索引落盘。
   - TDLib：断开连接；若 tgb 有 docker 权限（本机为 root 运行，
     可用），执行 `docker stop tg-files-api` 释放约 638MB；
     无权限时退化为提示用户手动停容器，功能不受影响。
3. 启动新后端并等健康检查通过（Kurigram：Client 连通；
   TDLib：`docker start` 后等 :8123 就绪）。
4. 健康检查通过才把选择写进配置。
5. 新后端起不来：自动回滚，重启旧后端，配置不改，用户无感。
6. 切换全程 UI 显示进度状态，期间业务接口返回「后端切换中」。

启动时同理：按配置只拉起选中的后端；选 Kurigram 时不碰
tg-files-api 容器（它应保持停止状态，省内存）。

## 7. 数据目录隔离

```
app-data/
├── (现有 tgb 数据：台账、设置、注册表……)
├── backend-tdlib/      # TDLib 模式专属状态（如有）
└── backend-kurigram/
    ├── sessions/       # Kurigram session 文件（敏感，600 权限）
    ├── index.db        # 文件索引 SQLite
    └── downloads.db    # 下载任务（或与 index 合库）
```

- 下载文件本体目录两后端共用，`localPath` 互通。
- session 文件等同账号凭据：权限 600、不进备份明文、不进仓库。

## 8. 分期实施

### Phase 0：PoC（不碰生产）

独立脚本用 Kurigram 登录同一账号的第二个 session：
列会话、扫一个会话历史文件、下单个文件、量内存。
验证三件事：内存实测、下载速度、file_unique_id 与旧
uniqueId 的对齐方式。api_id/api_hash 直接从现有容器环境变量
取出复用，用户只需配合收一次验证码。PoC 不通过则方案终止，
零损失。

### Phase 1：接口收口 + Kurigram 只读

- 清理私有成员泄漏，`telegram_api` 直通改具名方法。
- BACKEND 按配置选实现，TdlibBackend = 现有 BackendClient。
- KurigramBackend 实现只读部分：登录、列账号/会话/文件
  （SQLite 索引 + 回填 + 增量监听）、缩略图、搜索、发消息。
- 切换流程（第 6 节）落地。
- 与 TDLib 模式对比同一会话文件列表一致性。

### Phase 2：下载引擎 + 台账映射

- Kurigram 下载队列/取消/进度/重启恢复。
- uniqueId 别名映射，归档流水线在 Kurigram 模式跑通。
- 切到 Kurigram 观察一周，Java 容器保持停止。
- **Java 后端长期保留，不删除**（2026-12-22 定案）：TDLib
  后端胜在稳定，问题只是小内存机器带不动。单活切换下未选中
  就不运行、不占内存，保留它等于保留一个随时可切回的稳定
  选项；内存够的机器可选 TDLib，小内存机器选 Kurigram。

每期走既有工作流：`test` 分支 → 部署服务器验证 → 合 `main`。

## 9. 风险与对策

| 风险 | 对策 |
|---|---|
| 历史回填扫大频道触发 FloodWait | 限速分批、进度可见可暂停、大频道按需回填 |
| 新旧 session 并存期（PoC/迁移）双客户端抢下载 | 单活原则；PoC 只读+单文件下载，不与生产同时下 |
| Kurigram 上游维护变化 | 接口已隔离，未来可再加 Telethon/oxigram 等实现 |
| 索引与真实消息不一致（漏监听） | 定期对账任务：抽查会话最近 N 条与索引比对修复 |
| 切换中途进程崩溃 | 配置最后写；启动时按配置拉起，状态可恢复 |
| api_id/api_hash 泄漏 | 只存服务器本地配置，600 权限，不进仓库不进聊天 |

## 10. 未来扩展（不在本期）

- oxigram（Pyrogram 兼容、Rust 核心 grammers，2026-12-21 出
  0.4 版）：成熟后可作第三个后端选项，接口不用改。
- Telethon / gotd：同理，写一个实现即可，框架不动。

## 11. 待用户确认

1. Kurigram 首次启用时历史回填范围
   （建议：只扫已加入会话的最近文件，全量回填手动触发）。

（api_id/api_hash 已定：复用现有的，见 5.4。
下载并发已定：沿用设置页现有两层，见 5.3。
Java 后端已定：长期保留，见 Phase 2。）
