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
  <img src="https://img.shields.io/badge/TDLib-downloader-2CA5E0?style=for-the-badge&logo=telegram&logoColor=white" alt="TDLib">
  <img src="https://img.shields.io/badge/OpenList-storage-FF6B35?style=for-the-badge" alt="OpenList">
  <img src="https://img.shields.io/badge/License-MIT-green?style=for-the-badge" alt="MIT">
</p>

<p align="center">
  <a href="#界面预览">界面预览</a> ·
  <a href="#它能做什么">功能</a> ·
  <a href="#快速开始">快速开始</a> ·
  <a href="install.md">部署文档</a>
</p>

---

**TG 归档台**是一个自托管的单实例 Web 后台：输入一条 `t.me` 链接，它把频道里的视频下载到自己的服务器，自动清洗文件名、按目录规则归档进 OneDrive / 115 / 阿里云盘，之后随时能在浏览器里翻、改名、取回本地。全程不依赖第三方网盘客户端，下载、归档、查重、取回都在同一个界面完成。

适合**一个人或一个小组自己的收藏库**，不做多租户，也不需要公网开放注册。

---

## 为什么用它

### 下过的不会再下一次
- 四条独立事实来源拦截重复：云端已归档、持久「已下载台账」、下载队列中、本地仍有副本
- 解析阶段就在卡片上标出「已下载 / 已归档」，提交前就知道会不会白下
- 确需重下可强制重下；换了个名字要重新归档也能放行

### 链接后面的文字，就是文件名
- `https://t.me/xxx/12345 恋痛猫-西施` → 下载归档名直接是 `恋痛猫-西施.mp4`
- 一条链接里有多支视频时，用九宫格缩略图铺开逐条挑选
- 归档后可在线改名，改动同步写回 OpenList

### 归档不是终点
- 下载完成自动上传网盘，目录模板、同名冲突策略（覆盖 / 跳过 / 重命名）都可配
- 云端归档页网格浏览，支持改名、移动、清理缺失记录、按需取回本地
- 换账号导致本地路径漂移时，对账会按现存副本把「已归档但本地还在」清干净

### 能长期挂着跑
- 磁盘水位熔断与恢复、已归档文件 FIFO 应急清理
- System Doctor 一键自检后端 / 会话 / 网盘 / 磁盘四项
- Session 加密冷备（AES-256-GCM）与一键还原，Bot 远程 `/up` `/retry` `/st` 操控
- 登录限流、HMAC Cookie、CSRF 门禁、CSP、密钥文件 `0600`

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
      <br><sub>归档模板、OpenList、通知与 AI（MCP）接入</sub>
    </td>
  </tr>
</table>

---

## 快速开始

**准备**：Python 3.10+、可直连 Telegram 的网络、已运行的 `tg-files-api`（TDLib 后端，默认 `127.0.0.1:8123`）与 OpenList（默认 `127.0.0.1:5244`）、[my.telegram.org](https://my.telegram.org) 申请的 API ID / Hash。

```bash
git clone https://github.com/dawencaixukun/telegram-files-bridge.git
cd telegram-files-bridge

python -m venv venv && source venv/bin/activate   # Windows: venv\Scripts\activate
pip install -r requirements.txt

export TG_DATA_DIR=/root/tg-files/app-data
export TG_API_URL=http://127.0.0.1:8123/api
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

## 反馈与建议

- 遇到 Bug 或有新需求，欢迎在 [Issues](https://github.com/dawencaixukun/telegram-files-bridge/issues) 提出，附上复现步骤与日志片段
- 涉及密钥、Session、账号信息的问题请走私密渠道，**不要在 Issue 里贴** `.bridge_secret`、`.backend_creds`、`.ext_token` 或 Cookie
- 提交 PR 前请确保不把 `.env`、`data.db`、session 目录带进提交

## 许可

[MIT](LICENSE)

本项目只做「自己账号、自己网盘」的媒体搬运，不提供任何内容源，也不绕过 Telegram 或网盘的访问控制；请自行确认所下载内容的版权与当地法规。
