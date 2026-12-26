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

**TG 归档台**是一个自托管的单实例 Web 后台：输入 `t.me` 链接或浏览频道，把视频下载到自己的服务器，自动清洗文件名并归档进 OneDrive / 115 / 阿里云盘，之后可在浏览器里浏览、改名、取回。下载、归档、查重、取回都在同一个界面完成，适合个人或小团队自用。

---

## 它能做什么

- **不重复下载**：云端已归档、本地台账、下载队列、本地副本四路查重，外加 SHA-256 内容哈希，换频道重传或改名也能认出来。
- **按备注命名**：链接后的文字直接作为文件名；多视频链接用缩略图挑选；归档后改名同步写回 OpenList。
- **自动归档**：下载完成自动上传网盘，目录模板与同名冲突策略可配；云端归档页支持改名、移动、清理缺失、按需取回、抽帧选封面。
- **乱码命名**：扫描云端或本地目录，抽帧调视觉模型拟名，确认后改名。
- **长期挂着跑**：磁盘水位熔断与应急清理、System Doctor 自检、Telegram Bot 通知、登录限流、HMAC Cookie、CSRF、CSP。
- **其他**：全站移动端适配；部署备份只保留最新一份。

## 双后端：Kurigram / TDLib

Telegram 接入层支持两个后端，**默认 `kurigram`（推荐），`tdlib` 为可选兼容后端**。全局单选、单活运行，切换时自动关闭另一个；设置页「Telegram 后端」卡可查看状态并一键切换，选择落盘、重启不丢，环境变量 `TG_BACKEND` 仅作初始默认值。

| | Kurigram（默认） | TDLib（可选） |
|---|---|---|
| 形态 | 内嵌 Python，随主程序运行 | 独立 Java 容器 `tg-files-api`（`:8123`） |
| 资源 | 本体约 80MB；SQLite 索引几 MB | 容器约 650MB；加密库可达 1.5GB+ |
| 单任务暂停/继续 | 支持断点续传 | 不支持 |
| 上传本地文件到收藏 | 支持 | 不支持 |
| 链接下载只缓存目标文件 | 支持 | — |

- 两个后端各存一份独立 session，格式不兼容；首次切到某个后端需重新登录一次，之后来回切换免登录。
- Kurigram 需要 `api_id` / `api_hash`（[my.telegram.org](https://my.telegram.org)），可在设置页填写，或设置 `TELEGRAM_API_ID` / `TELEGRAM_API_HASH`。
- 切到 Kurigram 时会尝试停掉 Java 容器，切回 TDLib 时再拉起；无 Docker 权限时需手动操作。
- 「管理会话」的开关同时管显示与缓存：开 = 显示并缓存，关 = 隐藏且不缓存；新会话默认关闭，收藏始终显示。

---

## 界面预览

> 截图取自真实运行实例；文件名、路径、聊天名与缩略图均已自动打码处理。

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
      <br><sub>下载并发、rqbit 种子策略与自动归档</sub>
    </td>
  </tr>
</table>

---

## 快速开始

**准备**：Python 3.10+、可直连 Telegram 的网络、OpenList（默认 `127.0.0.1:5244`）、API ID / Hash。默认 Kurigram 无需额外服务；只有显式选择 TDLib 时才需运行 `tg-files-api` 容器。

```bash
git clone https://github.com/dawencaixukun/telegram-files-bridge.git
cd telegram-files-bridge

python -m venv venv && source venv/bin/activate   # Windows: venv\Scripts\activate
pip install -r requirements.txt

export TG_DATA_DIR=/root/tg-files/app-data
export TG_BACKEND=kurigram            # 可选 tdlib；设置页切换后以落盘选择为准
export TELEGRAM_API_ID=<你的 api_id>   # 也可启动后在设置页填写
export TELEGRAM_API_HASH=<你的 api_hash>
export TG_API_URL=http://127.0.0.1:8123/api   # 仅 TDLib 后端需要
export OPENLIST_URL=http://127.0.0.1:5244

python -m uvicorn bridge_server:app --host 127.0.0.1 --port 8000
```

打开 `http://127.0.0.1:8000`：

1. `/init` 设置管理员账号
2. `/tg-login` 登录 Telegram（手机号 → 验证码 → 2FA）
3. `/settings` 配置 OpenList 与归档目录
4. 首页 System Doctor 全绿即可使用

生产部署请只监听 `127.0.0.1`，由 Caddy / Nginx 反代并启用 HTTPS（`BRIDGE_SECURE_COOKIE=1`）；SSE 需关闭 `proxy_buffering`。Systemd、备份还原与故障排查见 [install.md](install.md)。

---

## 数据目录与备份

`TG_DATA_DIR`（app-data）下的路径统一由 `core/paths.py` 定义：

```
app-data/
├── state/      状态 JSON、已下载台账、data.db
├── secrets/    密钥与令牌（目录 700、文件 600）
├── cache/      可再生缓存：缩略图、storage_index、derivatives
├── downloads/  下载落地（tg/ 子目录，BT / m3u8 共用）
├── logs/       logs.jsonl 等（自带轮转）
└── backends/   account（TDLib）/ backend-kurigram（session+索引）/ rqbit-session
```

- 旧版平铺在根目录的文件启动时自动迁移到分类目录，旧位置留软链兜底；升级前建议先整目录备份。
- 部署备份 `app-pre-*.tar.gz` 只保留最新一份，启动时自动清理旧备份；journal / rqbit 日志建议另设上限。

---

## 反馈与许可

- Bug 或需求请提 [Issue](https://github.com/dawencaixukun/telegram-files-bridge/issues)，附复现步骤与日志片段；**不要在 Issue 里贴** `secrets/` 下的文件或 Cookie。
- 提交 PR 前请确保不把 `.env`、`data.db`、session 目录带进提交。
- 许可：[MIT](LICENSE)。本项目只做「自己账号、自己网盘」的媒体搬运，不提供内容源，请自行确认所下载内容的版权与当地法规。
