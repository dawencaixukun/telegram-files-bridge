# telegram-files-bridge

自托管的 Telegram 媒体归档系统：把频道/群组里的大文件**下下来、存到自己网盘、再随时取回**，全过程在一个 Web 后台里完成。

`Python 3.10+` · `FastAPI` · `TDLib` · `OpenList` · `MIT`

---

## 这个项目解决什么

Telegram 的媒体收藏有三件麻烦事：文件会过期/限速、手机上存不下、散落在各个频道里找不回来。本项目把这条链路接成一条流水线：

```
t.me 链接 / 频道消息 / 浏览器嗅探
        │
        ▼
  TDLib 后端下载 ──► 本地磁盘 ──► 自动归档到 OpenList 网盘（OneDrive/115/阿里云盘…）
        │                              │
        ▼                              ▼
   任务队列 / 断点续传            云端归档库：网格浏览、改名、移动、取回本地
        │
        ▼
  Web 后台（任务 / 浏览 / 库存 / 归档 / 订阅 / 日志 / 设置）
```

- **下载**：提交 `t.me` 消息链接或「频道 + 消息 ID」入队，支持批量、多账号、断点续传、FloodWait 冷却与请求节流。
- **浏览**：直接翻频道历史媒体，勾选即取回；「链接」页把消息里的 `t.me` 链接展开成可下载候选，**链接后的文字直接当文件名**。
- **归档**：下载完成自动按目录模板上传网盘，文件名广告自动清洗（Emby/Jellyfin 友好），归档后可改名并同步到 OpenList。
- **取回**：云端文件可按需拉回本地，中断后从已传字节继续。
- **运维**：System Doctor 全链路自检、SSE 实时日志、磁盘水位熔断、Session 加密冷备、Telegram Bot 远程操控。

不适合：多租户 SaaS、需要公网开放注册的场景。这是给**单人/单团队自用**的单实例系统。

---

## 功能总览

### 下载与传输
- 提交 `t.me` 链接、频道 + 消息 ID，或浏览器扩展嗅探到的直链（M3U8/MP4）
- 批量提交、多账号并发、按账号限速与每日预算节流（避免账号被风控）
- 断点续传；FloodWait 自动冷却与恢复，账号健康度可视化
- 频道监听：规则命中后新消息实时入库，无需手动翻历史

### 浏览与取回
- 「媒体」「链接」两个标签页；媒体页只列视频，支持无限滚动与隐藏已归档
- 一条链接含多个视频时以九宫格缩略图呈现，链接后的文字作为下载/归档文件名
- 卡片角标区分「已下载 / 已归档 / 在队列」，点选前就能看出会不会白下
- 收藏置顶、会话侧栏隐藏/显示、`/preview` 缩略图与 `/m/{kind}/{key}` 签名直链

### 查重（避免重复下载浪费流量）
四类事实来源共同拦截，任一命中都会在解析阶段标注、在提交阶段拦下：

| 类型 | 来源 | 处理 |
|---|---|---|
| `cloud` | 云端已归档（含大小/文件名匹配） | 直达网盘查看 |
| `history` | 持久「已下载台账」`.downloaded_registry.json` | 显示下载时间与路径 |
| `task` | 已在下载队列 | 跳任务队列，不允许重复入队 |
| `local` | 本地仍有副本 | 跳本地库存 |

确需重下可「强制重新下载」；带自定义备注名时可绕过同名拦截，按新名字重新归档。

### 归档与云端库
- 下载完成后自动上传 OpenList，目录模板可配（`{year}/{month}`、按订阅规则等）
- 同名冲突策略：覆盖 / 跳过 / 重命名；失败任务可批量重试或忽略
- 云端归档页：网格 + 分页 + 缩略图衍生队列（入库即做、失败留痕）
- 云端改名（同步 OpenList）、移动/复制、清理缺失记录、按需取回本地
- 「已归档但本地仍在」自动对账清理：换账号导致路径漂移也能按现存副本兜住

### 运维与安全
- System Doctor：Java 后端 / TDLib 会话 / OpenList / 磁盘水位四项并发探针
- 磁盘高水位熔断、低水位恢复、已归档文件 FIFO 应急清理、目录级占用下钻
- Session 备份：tar + AES-256-GCM 加密，本地快照 + 上传 `/TG-Backups/`，支持一键还原
- Telegram Bot 双向操控：`/up` `/retry` `/dir` `/dl` `/st` `/err` `/help` 及内联按钮
- 登录限流、HMAC 会话 Cookie、CSRF 门禁、CSP、密钥文件 `0600`

### 集成
- **MCP**：`/mcp` 暴露下载/归档/存储能力给 Claude、Codex 等 AI 客户端（`X-MCP-Token`）
- **浏览器扩展 OmniSnag**（`extension/`）：m3u8/mpd/fMP4 嗅探、按作品归并去重、远端下载桥接
- 对外 API：`/api/search`、`/api/files/check-dedup`、`/api/tg/resolve-link`、`/api/tg/quick-download` 等

---

## 页面地图

| 路径 | 说明 |
|---|---|
| `/` | 仪表盘：任务、库存、归档、磁盘、告警总览 |
| `/submit` | 提交下载：链接 / 频道 + 消息 ID / M3U8 |
| `/tasks` | 任务队列（分页、进度、重试、取消） |
| `/browse` | 浏览下载：**媒体**（频道历史）与**链接**（消息内链接） |
| `/library/local` | 本地库存：文件、大小、状态、删除 |
| `/library/cloud` | 云端归档：网格、改名、移动、取回、清理缺失 |
| `/subscriptions` | 频道订阅与自动归档规则 |
| `/account` | 账号健康：FloodWait、限速、会话状态 |
| `/logs` | 日志中心（SSE 实时推送） |
| `/settings` | 归档模板、OpenList、通知、AI 接入（MCP Token） |
| `/tg-login` | Telegram 登录向导（手机号 / 验证码 / 2FA） |
| `/health` | 健康检查（适合反代/探活） |

---

## 架构

三层解耦，入口只做装配：

```
bridge_server.py            # 微内核入口：中间件、路由挂载、生命周期（< 400 行）
├── core/                   # 配置、认证、后端通信、状态、日志、签名 URL、二次确认
├── services/               # 19 个领域服务：任务、归档、浏览、OpenList、备份、水位、
│                           #   节流、监听、订阅、M3U8、MCP、存储抽象、衍生队列、Doctor…
├── routers/                # 12 个子路由：auth/dashboard/tasks/browse/library/archive/
│                           #   subscriptions/system/api/ext_m3u8/media/mcp
├── templates/              # Jinja2 页面与 partials（htmx 局部刷新）
├── static/                 # 零构建前端：main.css + app.js + htmx/Alpine/ApexCharts
├── extension/              # OmniSnag 浏览器扩展（MV3）
├── tests/                  # pytest 回归（76 个测试文件）
└── docs/                   # 设计文档、接口说明、评审记录
```

外部依赖（不在本仓库内）：

| 组件 | 默认地址 | 作用 |
|---|---|---|
| `tg-files-api`（TDLib/Vert.x 容器） | `http://127.0.0.1:8123/api` | 账号登录、消息拉取、文件下载 |
| `OpenList`（Go） | `http://127.0.0.1:5244` | 网盘聚合挂载、归档存储、直链 |
| 反向代理（Caddy/Nginx，生产必需） | 443 → 8000 | TLS、SSE 免缓冲、WebSocket 升级 |

前端零构建：改 CSS/JS 不需要编译，资源 URL 带内容哈希版本戳，换文件即自动失效缓存。

---

## 快速开始

### 1. 准备

- Python 3.10+（推荐 3.11/3.12）
- 一个可直连 Telegram 的网络环境
- 已运行的 `tg-files-api` 与 `OpenList`
- Telegram API ID / Hash（[my.telegram.org](https://my.telegram.org) 免费申请）

### 2. 安装与启动

```bash
git clone https://github.com/dawencaixukun/telegram-files-bridge.git
cd telegram-files-bridge

python -m venv venv
source venv/bin/activate          # Windows: venv\Scripts\activate
pip install -r requirements.txt

export TG_DATA_DIR=/root/tg-files/app-data        # Windows 用 $env:TG_DATA_DIR='C:\tg-data\app-data'
export TG_API_URL=http://127.0.0.1:8123/api
export OPENLIST_URL=http://127.0.0.1:5244

python -m uvicorn bridge_server:app --host 127.0.0.1 --port 8000
```

打开 `http://127.0.0.1:8000`：

1. 首次访问进入 `/init` 设置管理密码（一次性，写 `.bridge_initialized` 防重放）
2. `/tg-login` 完成 Telegram 登录（手机号 → 验证码 → 2FA）
3. `/settings` 配置 OpenList 地址与归档目录模板
4. `/health` 与首页 System Doctor 全绿即就绪

### 3. 生产注意事项

- 只监听 `127.0.0.1`，由反代对外；HTTPS 下设 `BRIDGE_SECURE_COOKIE=1`
- SSE 与长连接：Nginx `proxy_buffering off;`、`proxy_read_timeout` 调大；Caddy 默认即可
- 大文件上传/取回：放开 `client_max_body_size`，并给数据盘留足水位余量
- 反代 IP 写入 `BRIDGE_TRUSTED_PROXIES`，否则限流按反代 IP 统计
- `.bridge_secret`、`.backend_creds`、`.openlist_auth`、`.ext_token` 均为 `0600` 密钥文件，**不要提交、不要外发**

常用环境变量（完整清单见 [install.md](install.md)）：

| 变量 | 默认 | 说明 |
|---|---|---|
| `BRIDGE_HOST` / `BRIDGE_PORT` | `127.0.0.1` / `8000` | 监听地址 |
| `TG_DATA_DIR` | `/root/tg-files/app-data` | 数据根目录（会话、台账、日志） |
| `TG_API_URL` | `http://127.0.0.1:8123/api` | TDLib 后端 |
| `OPENLIST_URL` | `http://127.0.0.1:5244` | 网盘服务 |
| `BRIDGE_LOGIN_LIMIT` / `BRIDGE_LOGIN_WINDOW` | `10` / `300` | 登录防暴破 |
| `BRIDGE_AUTO_ARCHIVE_INTERVAL` | `30` | 自动归档巡检间隔（秒） |
| `TG_SESSION_BACKUP_REMOTE_DIR` | `/TG-Backups` | 异地备份目录 |

### 4. 数据目录

```
$TG_DATA_DIR/
├── account/<id>/td.binlog      # TDLib 授权本体，删了要重新登录
├── session-backups/            # 本地加密快照
├── .archive_jobs.json          # 归档任务队列
├── .archive_config.json        # 归档与清理配置
├── .subscriptions.json         # 订阅规则
├── .downloaded_registry.json   # 已下载台账（查重事实来源）
├── .custom_file_notes.json     # 备注命名映射
├── storage_index.json          # 云端稳定 ID 索引（改名/移动后仍可定位）
├── .retrieve_jobs.json         # 云端取回队列
├── .m3u8_tasks.json            # M3U8 下载任务
├── .watch_seen.json            # 频道监听已读位置
├── .throttle_config.json       # 请求节流配置
├── .throttle_state.json        # 节流预算与跨日状态
├── .throttle_queue.json        # 节流排队任务
├── .notify_config.json         # 通知配置
├── .waiting_disk.json          # 水位挂起任务
├── .flood_wait_state.json      # 防风控冷却状态
└── logs/                       # 运行日志
```

---

## 测试

```bash
python -m pytest tests -q
```

- 覆盖路由、服务、模板渲染与安全边界（CSRF、路径穿越、密钥泄漏、CSP）
- 少数用例依赖 Linux 环境（块设备统计 `st_blocks`、sshd 配置检查），在 Windows 上会失败，属预期
- 仅改前端时可先跑 `tests/test_frontend_*.py` 与 `tests/test_browse_*.py` 缩小范围

---

## 文档

| 文档 | 内容 |
|---|---|
| [install.md](install.md) | 生产部署、Systemd、反向代理、备份还原、故障排查（最全） |
| [docs/spec-telegram-link-download.md](docs/spec-telegram-link-download.md) | 链接下载与备注命名设计 |
| [docs/plan-archive-to-openlist.md](docs/plan-archive-to-openlist.md) | 归档到 OpenList 的工作流 |
| [docs/spec-advanced-features-pack.md](docs/spec-advanced-features-pack.md) | 查重、通知、搜索、重试等增强包 |
| [docs/spec-deep-features-doctor-preview-floodwait.md](docs/spec-deep-features-doctor-preview-floodwait.md) | Doctor、预览、FloodWait |
| [docs/spec-session-backup-watermark-and-ssh-hardening.md](docs/spec-session-backup-watermark-and-ssh-hardening.md) | Session 备份、磁盘水位、SSH 加固 |
| [docs/extension-api.md](docs/extension-api.md) | 浏览器扩展与 Bridge 的接口约定 |
| [docs/reviews/security-review.md](docs/reviews/security-review.md) | 安全评审记录 |

---

## 安全与合规

- 本项目只做「自己账号、自己网盘」的媒体搬运，不提供任何内容源，也不绕过 Telegram 或网盘的访问控制。
- 请自行确认所下载内容的版权与当地法规；公开部署时务必配置强密码与 HTTPS。
- 漏洞与敏感问题请走私下渠道反馈，不要在 Issue 里贴密钥、Cookie、Session 或账号信息。

## 许可

[MIT](LICENSE)
