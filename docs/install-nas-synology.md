# 群晖 DSM 安装指南（pm-010）

> 适用：群晖 DSM 7.2 及以上、装有 **Container Manager** 的机型（x86_64 / ARM64）。
> DS124 / DS223 / DS223j 等无 Container Manager 的机型不支持。
> 状态：随 pm-010 批次 1 交付；镜像名与 compose 字段以最终仓库里的 `deploy/nas/docker-compose.yml` 为准。

## 1. 准备

1. 在「文件管理」里建一个共享文件夹给本程序用，例如 `tgb`（下文路径按 `/volume1/tgb` 举例，卷号按你机器实际为准）。
2. 在「控制面板 → 用户与群组」记下要跑程序的用户 UID/GID（或用默认 docker 用户，见 compose 的 `PUID`/`PGID`）。
3. 确认该共享文件夹对此用户可读写（权限 → 读取/写入）。

## 2. 在 Container Manager 里建项目

1. 打开 **Container Manager → 项目 → 新增**。
2. 项目名填 `tgb`，路径选 `/volume1/docker/tgb`（项目文件所在的共享文件夹）。
3. 来源选「创建 docker-compose.yml」，粘贴下面的内容（按需改路径与端口）：

```yaml
services:
  tgb:
    image: ghcr.io/<owner>/tgb:latest    # 以实际仓库镜像为准
    container_name: tgb
    restart: unless-stopped
    ports:
      - "8000:8000"                      # 网页入口；DSM 占用了 5000/5001，不会冲突
    environment:
      - TZ=Asia/Shanghai
      - PUID=1026                        # 改成你的用户 UID
      - PGID=100                        # 改成你的用户 GID
      - TG_DATA_DIR=/data
      - TG_DOWNLOAD_DIR=/data/downloads
      - RQBIT_HTTP_API=http://rqbit:3030
    volumes:
      - /volume1/tgb:/data               # 数据、会话、下载都落这里
    depends_on:
      - rqbit

  rqbit:
    image: ghcr.io/<owner>/tgb-rqbit:latest
    container_name: tgb-rqbit
    restart: unless-stopped
    environment:
      - TZ=Asia/Shanghai
      - PUID=1026
      - PGID=100
    volumes:
      - /volume1/tgb:/data
```

4. 点「完成」，等待两个容器变成 `运行中`。

## 3. 首次登录

1. 浏览器打开 `http://<NAS的IP>:8000`。
2. 按首启向导设管理员密码，然后在「设置 → 后端」里登录 Telegram（Kurigram 内嵌后端，无需额外容器）。
3. 下载一个文件验证：文件应落在 `/volume1/tgb/downloads` 里，属主是你填的 `PUID:PGID`，在「文件管理」里能删除。

## 4. 远程访问（可选）

群晖自带反向代理：**控制面板 → 登录门户 → 高级 → 反向代理服务器 → 新增**。

- 来源：`HTTPS` / `<你的域名>` / 端口 443
- 目的地：`HTTP` / `127.0.0.1` / `8000`
- 证书：选你在「安全性 → 证书」里已有的那张
- 自定义标头里加 `Upgrade` / `Connection: $http_upgrade`，WebSocket 才能通

## 5. 升级与备份

- 升级：Container Manager → 项目 → `tgb` → 操作 → 重新构建（或拉取最新镜像后重启）。
- 备份：整个 `/volume1/tgb` 共享文件夹就是全部数据（会话、任务、下载），用 NAS 自带备份套上即可。
- 删除容器不会删数据；数据只在共享文件夹里。

## 6. 常见问题

| 现象 | 处理 |
|---|---|
| 页面打不开 | Container Manager 里看 `tgb` 日志；确认端口 8000 没被别的套件占用 |
| 体检页「本地存储」报不可写 | 共享文件夹权限没给到 `PUID` 对应用户，回第 1 步第 3 条 |
| 体检页「OpenList」显示未配置 | 正常：NAS 版默认不带网盘挂载，想用云端归档再自己接 OpenList |
| 重启 NAS 后服务没起来 | 检查项目里两个容器是否设置了 `restart: unless-stopped` |

## 多块盘（可选）

**在初始化页自选数据盘与文件夹（推荐）**：在 compose 的 `tgb.volumes` 里把要用的物理盘挂整块盘（一块盘一行；容器内路径与宿主一致时，界面直接显示宿主路径）：

```yaml
- /volume1:/volume1
```

`rqbit` 服务（BT 下载）的 `volumes` 里也要加同一行 `- /volume1:/volume1`，否则界面选了这块盘上新目录后 BT 文件写不过去。

挂好重建容器后，`/init` 的「数据盘与文件夹」会列出这块盘，可从盘根逐层选任意文件夹或新建，选中保存即生效（优先于环境变量）。第二块盘照抄一行（如 `/volume2:/volume2`）。

也可以用环境变量指定多块盘的数据根（旧写法兼容；界面选择优先）：

```yaml
- TG_DATA_DIRS=/volume1/docker/tgb,/volume2/docker/tgb
```

- 新文件默认落到剩余空间最多的盘；提交页可手动指定某一块盘（记得上次选择）。
- 跨盘迁移：本地文件页选中文件 →「搬到另一块盘」，校验大小一致后删源，失败自动回滚。
- 任何一块盘满（≥ 高水位百分比或剩余低于水位 GB）该盘只停止接收新文件并出红横幅提醒，**不会删除你的任何文件**；所有盘都满 → 新下载进入「等待空间」，腾出空间自动继续。
- 阈值沿用「系统设置 → 磁盘水位」（低水位默认 75%、高水位默认 85%、水位 5GB）。
