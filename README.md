<p align="center">
  <img src="readme-assets/logo.png" width="120" height="120" alt="TG 归档台">
</p>

<p align="center">
  <strong style="font-size:28px">TG 归档台 · telegram-files-bridge</strong><br>
  把 Telegram 的频道媒体，变成你自己的私人在线影院
</p>

<p align="center">
  <img src="https://img.shields.io/badge/Python-3.10%2B-3776AB?style=for-the-badge&logo=python&logoColor=white" alt="Python">
  <img src="https://img.shields.io/badge/FastAPI-0.115-009688?style=for-the-badge&logo=fastapi&logoColor=white" alt="FastAPI">
  <img src="https://img.shields.io/badge/Kurigram%20%2F%20TDLib-dual%20backend-2CA5E0?style=for-the-badge&logo=telegram&logoColor=white" alt="Kurigram / TDLib">
  <img src="https://img.shields.io/badge/OpenList-storage-FF6B35?style=for-the-badge" alt="OpenList">
  <img src="https://img.shields.io/badge/License-MIT-green?style=for-the-badge" alt="MIT">
</p>

<p align="center">
  <a href="#界面预览">界面预览</a> ·
  <a href="#它能做什么">功能</a> ·
  <a href="#双后端kurigram--tdlib">双后端</a> ·
  <a href="#快速开始">快速开始</a> ·
  <a href="#数据目录与备份">数据目录</a> ·
  <a href="install.md">部署文档</a>
</p>

---

**TG 归档台**是一个自托管的单实例 Web 后台：输入一条 `t.me` 链接，它把频道里的视频下载到自己的服务器，自动清洗文件名、按目录规则归档进 OneDrive / 115 / 阿里云盘，之后随时能在浏览器里翻、改名、取回本地。全程不依赖第三方网盘客户端，下载、归档、查重、取回都在同一个界面完成。Telegram 接入层是**双后端**：省内存的 Kurigram（内嵌 Python）与稳定的 TDLib（Java 容器）二选一，设置页一键切换。

适合**一个人或一个小组自己的收藏库**，不做多租户，也不需要公网开放注册。

---

## 为什么用它

一句话：下过的不会再下一次，链接后面的文字就是文件名，归档进网盘后还能在同一个界面里翻、改名、取回，而且能长期挂在小机器上自己跑。

### 下过的不会再下一次
- 四条独立事实来源拦截重复：云端已归档、持久「已下载台账」、下载队列中、本地仍有副本
- 再加一层 **SHA-256 内容哈希**：下载完成即流式算哈希存索引，同一视频换频道重传、改了文件名也能认出来；同名同大小但内容不同则放行，不误杀。存量文件后台逐个补算（限速让行），进度在设置页后端卡可见
- 解析阶段就在卡片上标出「已下载 / 已归档」，提交前就知道会不会白下
- 确需重下可强制重下；换了个名字要重新归档也能放行

### 链接后面的文字，就是文件名
- `https://t.me/xxx/12345 恋痛猫-西施` → 下载归档名直接是 `恋痛猫-西施.mp4`
- 一条链接里有多支视频时，用九宫格缩略图铺开逐条挑选
- 归档后可在线改名，改动同步写回 OpenList

### 归档不是终点
- 下载完成自动上传网盘，目录模板、同名冲突策略（覆盖 / 跳过 / 重命名）都可配
- 云端归档页网格浏览，支持改名、移动、清理缺失记录、按需取回本地；点卡片开详情弹窗，可抽 6 帧候选点选封面（单卡/批量抽帧补图保留）
- 换账号导致本地路径漂移时，对账会按现存副本把「已归档但本地还在」清干净

### 能长期挂着跑
- 磁盘水位熔断与恢复、已归档文件 FIFO 应急清理
- System Doctor 一键自检后端 / 会话 / 网盘 / 磁盘四项
- Telegram Bot 通知推送（下载/归档/磁盘告警）
- 登录限流、HMAC Cookie、CSRF 门禁、CSP、密钥文件 `0600`
- 全站移动端适配：手机上单列大卡片、表格按屏宽裁列、触控目标 ≥32px；电脑端同样逐页审计过排版
- 部署备份只保留最新一份，启动自动轮转清理，不攒垃圾

---

## 乱码命名

左导航「乱码命名」入口：扫描来源云端/本地可选（默认云端），扫描目录可弹窗逐级选择指定（云端默认归档目录、本地默认下载落地目录且限定下载目录范围内，只扫选定目录不全盘），扫描选定目录里哈希式、纯数字、来源站默认名、只有日期的视频（已备注的「人名+序号」跳过），后台队列并发 1 逐个用 OpenList 直链分段抽 4 帧拼图，调 OpenAI 兼容视觉模型拟名，拟名逐个确认/编辑后才改名并同步台账；默认不自动改名，本功能不删除任何文件。模型 base_url / api_key / model 在设置页「视觉模型」卡配置（含拉取模型，key 存 `secrets/` 600 不回显），乱码页只留扫描来源与云端/本地目录选择；默认提示词只提取水印作者、服装、场景，用户可在设置页自行添加/改写自定义提示词（留空用默认）。注意帧图会发给所配模型服务；模型拒答的条目标记失败可重试，不阻塞队列。磁盘水位过高时队列自动暂停。

## 双后端：Kurigram / TDLib

Telegram 接入层有两个后端，**全局单选、单活运行**——同一时间只跑选中的那个，切换时自动关闭另一个，绝不后台双跑。所有账号共用同一个后端，不按账号绑定。设置页顶部「Telegram 后端」卡可查看当前后端、健康状态与索引进度，并一键「切到 TDLib / 切到 Kurigram」；选择会落盘，重启不丢。初始默认值可用环境变量 `TG_BACKEND=kurigram|tdlib` 指定。

| | Kurigram（推荐小内存机器） | TDLib |
|---|---|---|
| 形态 | 内嵌 Python（Pyrogram 系），随主程序跑 | 独立 Java 容器 `tg-files-api`（默认 `127.0.0.1:8123`） |
| 内存 | tgb 本体约 80MB（下载时峰值约 220MB） | Java 容器约 650MB，2GB 机器上很吃紧 |
| 本地数据库 | SQLite 索引约几 MB，只索引白名单会话 | TDLib 加密库可涨到 1.5GB+，缓存碰过的所有会话 |
| 单任务暂停/继续 | ✅ 断点续传 | ❌ 明确提示不支持，请切 Kurigram |
| 上传本地文件到收藏 | ✅ | ❌ 明确提示不支持，请切 Kurigram |
| 链接下载只缓存目标文件 | ✅ | — |

注意：

- **两个后端各存一份独立 session，格式不兼容**，第一次切到某个后端需在该后端重新登录一次（手机号 → 验证码 → 2FA）；之后来回切换免登录（session 还在的话）。删掉某后端的 session/数据库，切回去就要重新登录。
- Kurigram 需要 Telegram `api_id` / `api_hash`（[my.telegram.org](https://my.telegram.org) 申请）：在设置页后端卡填写（落盘 `0600`），或用环境变量 `TELEGRAM_API_ID` / `TELEGRAM_API_HASH`。已有 TDLib 容器在用的那套凭据可以直接复用，不必新申请。
- 切到 Kurigram 时会自动尝试停掉 Java 容器释放内存；切回 TDLib 时再拉起。部署环境没有 Docker 权限时需手动停/启容器。

### 缓存白名单：显示开关就是缓存开关

「管理会话」里的开关同时管显示与缓存：**开 = 显示并缓存，关 = 隐藏且不缓存**。

- 新关注的频道 / 新会话**默认不开启**，手动打开才进侧栏并开始回填索引；收藏（Saved Messages）始终显示。
- 关掉一个会话会立即清掉它的文件索引与回填状态（已下载完成的文件记录保留），不再为没在看的频道白占索引和流量。
- 贴 `t.me` 链接下载时**只缓存目标文件本身**，不会把所在频道的内容一并索引进来。

### 下载与上传

- **单任务暂停/继续**（Kurigram）：任务列表直接点暂停，保留 `.part` 与进度并释放并发名额；继续时按分片偏移断点续传，完成校验大小后落名。服务重启后暂停的任务保持暂停，不会自己跑起来。
- 下载并发沿用设置页的 `autoDownloadLimit`（默认 5）加既有节流（throttle）节奏，两个后端一致。
- **上传到收藏**（Kurigram）：提交页「上传到收藏」卡支持多选、带进度条，单文件上限 2GB（普通账号）；视频/图片/音频按类型发送，其余按文件发送，上传后进入收藏索引并计算内容哈希，不触发其他会话缓存。

---

## 界面预览

> 截图取自真实运行实例，文件名与缩略图已做模糊处理。

<table>
  <tr>
    <td align="center" width="50%">
      <a href="readme-assets/display/01-dashboard.png"><img src="readme-assets/display/01-dashboard.png" width="360" alt="总览"></a>
      <br><strong>总览</strong>
      <br><sub>任务、库存、归档、磁盘水位与告警一屏汇总</sub>
    </td>
    <td align="center" width="50%">
      <a href="readme-assets/display/02-browse-media.png"><img src="readme-assets/display/02-browse-media.png" width="360" alt="浏览下载 · 媒体"></a>
      <br><strong>浏览下载 · 媒体</strong>
      <br><sub>频道历史视频网格，勾选即入队，角标标出已归档</sub>
    </td>
  </tr>
  <tr>
    <td align="center" width="50%">
      <a href="readme-assets/display/03-browse-link.png"><img src="readme-assets/display/03-browse-link.png" width="360" alt="浏览下载 · 链接"></a>
      <br><strong>浏览下载 · 链接</strong>
      <br><sub>消息里的 t.me 链接单独成列表，链接后的文字即文件名</sub>
    </td>
    <td align="center" width="50%">
      <a href="readme-assets/display/04-library-cloud.png"><img src="readme-assets/display/04-library-cloud.png" width="360" alt="云端归档"></a>
      <br><strong>云端归档</strong>
      <br><sub>网盘里的成品库：改名、移动、取回、清理缺失</sub>
    </td>
  </tr>
  <tr>
    <td align="center" width="50%">
      <a href="readme-assets/display/05-tasks.png"><img src="readme-assets/display/05-tasks.png" width="360" alt="任务队列"></a>
      <br><strong>任务队列</strong>
      <br><sub>进度、速度、重试与取消，断点续传可接着跑</sub>
    </td>
    <td align="center" width="50%">
      <a href="readme-assets/display/06-settings.png"><img src="readme-assets/display/06-settings.png" width="360" alt="设置"></a>
      <br><strong>设置</strong>
      <br><sub>归档模板、OpenList 与通知</sub>
    </td>
  </tr>
</table>

---

## 快速开始

**准备**：Python 3.10+、可直连 Telegram 的网络、OpenList（默认 `127.0.0.1:5244`）、[my.telegram.org](https://my.telegram.org) 申请的 API ID / Hash。后端二选一：用 Kurigram 无需额外服务（依赖已在 `requirements.txt`）；用 TDLib 需另行运行 `tg-files-api` 容器（默认 `127.0.0.1:8123`）。

> 双后端、缓存白名单、暂停/继续、哈希查重、上传收藏等新功能目前在 **`test` 分支**，尚未合并 `main`；想用新功能请 checkout `test`。

```bash
git clone https://github.com/dawencaixukun/telegram-files-bridge.git
cd telegram-files-bridge

python -m venv venv && source venv/bin/activate   # Windows: venv\Scripts\activate
pip install -r requirements.txt

export TG_DATA_DIR=/root/tg-files/app-data
export TG_BACKEND=kurigram            # 或 tdlib（默认 tdlib，设置页切换后以落盘选择为准）
export TELEGRAM_API_ID=<你的 api_id>   # Kurigram 用；也可启动后在设置页后端卡填写
export TELEGRAM_API_HASH=<你的 api_hash>
export TG_API_URL=http://127.0.0.1:8123/api   # 仅 TDLib 后端需要
export OPENLIST_URL=http://127.0.0.1:5244

python -m uvicorn bridge_server:app --host 127.0.0.1 --port 8000
```

打开 `http://127.0.0.1:8000`，四步就绪：

1. `/init` 设置管理密码（一次性）
2. `/tg-login` 登录 Telegram（手机号 → 验证码 → 2FA）
3. `/settings` 填 OpenList 地址与归档目录模板
4. `/health` 与首页 System Doctor 全绿

生产环境请只监听 `127.0.0.1`，由 Caddy / Nginx 反代并启用 HTTPS（`BRIDGE_SECURE_COOKIE=1`）；SSE 需要关闭 `proxy_buffering`。完整部署、Systemd、备份还原与故障排查见 [install.md](install.md)。

---

## 数据目录与备份

`TG_DATA_DIR`（下称 app-data）根目录只留六个分类目录，路径统一由 `core/paths.py` 定义：

```
app-data/
├── state/      状态 JSON、已下载台账、data.db
├── secrets/    密钥与令牌（目录 700、文件 600）：bridge_secret、backend_creds、ext token 等
├── cache/      可再生缓存：本地缩略图、storage_index、derivatives
├── downloads/  下载落地（tg/ 子目录，BT / m3u8 共用）
├── logs/       logs.jsonl 等日志（自带轮转）
└── backends/   account（TDLib）/ backend-kurigram（session+索引）/ rqbit-session
```

- 旧版本平铺在根目录的文件，启动时**自动迁移**到新分类（幂等），旧位置留相对软链兜底，外部挂载/引用不受影响；下一版本再清软链。升级前仍建议先整目录备份一份。
- **备份轮转只留最新**：部署备份 `app-pre-*.tar.gz`（目录可用 `TG_BACKUP_DIR` 指定，默认数据目录同级 `backups/`）只保留最新一份，启动时自动删除旧的并记日志；System Doctor 显示备份占用。
- 日志别无限涨：tgb 自身 `logs.jsonl` 自带轮转；若同机还跑 rqbit / systemd journal，建议给 journal 设 `SystemMaxUse` 上限、给 rqbit 日志配 logrotate。

---

## 反馈与建议

- 遇到 Bug 或有新需求，欢迎在 [Issues](https://github.com/dawencaixukun/telegram-files-bridge/issues) 提出，附上复现步骤与日志片段
- 涉及密钥、Session、账号信息的问题请走私密渠道，**不要在 Issue 里贴** `secrets/` 下的任何文件（`.bridge_secret`、`.backend_creds`、`.ext_token` 等）或 Cookie
- 提交 PR 前请确保不把 `.env`、`data.db`、session 目录带进提交

## 许可

[MIT](LICENSE)

本项目只做「自己账号、自己网盘」的媒体搬运，不提供任何内容源，也不绕过 Telegram 或网盘的访问控制；请自行确认所下载内容的版权与当地法规。
