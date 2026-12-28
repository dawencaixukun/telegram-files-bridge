# 飞牛 fnOS 安装指南（pm-010）

> 适用：飞牛私有云 fnOS（自带 Docker / Docker Compose）。
> 装不了 Docker 的机型不支持。
> 状态：随 pm-010 批次 1 交付；镜像名与 compose 字段以最终仓库里的 `deploy/nas/docker-compose.yml` 为准。

## 0. 先选 Docker 数据卷（必做，飞牛实测踩坑）

打开 **Docker → 设置**，**先选一次数据卷**（选 `/vol1`）。不选的话，飞牛的 dockermgr 启动逻辑日志会停在
「Docker startup deferred: select a data volume in Docker settings first」，Docker 守护进程根本不会起来，
后续 Compose 报「无法指定路径」。选过一次后重启 NAS 也自启。

> 实测（2026-12-28，fnOS 1.2.1202 / x86_64）：未选数据卷时 dockerd 不自启，手动拉起 dockerd 才跑通容器；
> 虚机重启后需重新在设置里选一次数据卷，否则服务失联。

## 1. 准备

1. 在「文件管理」里建一个文件夹给本程序用，例如 `/vol1/1000/docker/tgb`（下文按此路径举例，实际路径按你机器为准）。
2. 记下要跑程序的用户 UID/GID：飞牛默认普通用户 uid 为 `1000`；在「设置 → 用户与群组」里可确认。
3. 确认该文件夹对此用户可读写。

## 2. 用 Docker 建项目

1. 打开 **Docker → Compose**（或「项目」）→ **新建**。
2. 名称填 `tgb`，路径选 `/vol1/1000/docker/tgb`。
3. 粘贴下面的内容（按需改路径与端口）：

```yaml
services:
  tgb:
    image: ghcr.io/<owner>/tgb:latest    # 以实际仓库镜像为准
    container_name: tgb
    restart: unless-stopped
    ports:
      - "8000:8000"                      # 网页入口；被占用就换宿主端口，例如 8080:8000
    environment:
      - TZ=Asia/Shanghai
      - PUID=1000                        # 改成你的用户 UID
      - PGID=1000                        # 改成你的用户 GID
      - TG_DATA_DIR=/data
      - TG_DOWNLOAD_DIR=/data/downloads
      - RQBIT_HTTP_API=http://rqbit:3030
    volumes:
      - /vol1/1000/docker/tgb:/data      # 数据、会话、下载都落这里
    depends_on:
      - rqbit

  rqbit:
    image: ghcr.io/<owner>/tgb-rqbit:latest
    container_name: tgb-rqbit
    restart: unless-stopped
    environment:
      - TZ=Asia/Shanghai
      - PUID=1000
      - PGID=1000
    volumes:
      - /vol1/1000/docker/tgb:/data
```

4. 点「启动」，等待两个容器变成 `运行中`。

## 3. 首次登录

1. 浏览器打开 `http://<NAS的IP>:8000`。
2. 按首启向导设管理员密码，然后在「设置 → 后端」里登录 Telegram（Kurigram 内嵌后端，无需额外容器）。
3. 下载一个文件验证：文件应落在你指定的文件夹里，属主是你填的 `PUID:PGID`，在「文件管理」里能删除。

## 4. 远程访问（可选）

飞牛自带反向代理：在管理后台的「网络 / 反向代理」里新增一条：

- 来源：`HTTPS` / `<你的域名>` / 端口 443
- 目的地：`HTTP` / `127.0.0.1` / `8000`
- 自定义标头里加 `Upgrade` / `Connection: $http_upgrade`，WebSocket 才能通

## 5. 升级与备份

- 升级：Docker → Compose → `tgb` → 拉取最新镜像后重启。
- 备份：整个 `/vol1/1000/docker/tgb` 文件夹就是全部数据（会话、任务、下载），用飞牛自带备份套上即可。
- 删除容器不会删数据；数据只在你自己指定的文件夹里。

## 6. 常见问题

| 现象 | 处理 |
|---|---|
| 页面打不开 | Docker 里看 `tgb` 日志；确认端口 8000 没被占用 |
| 体检页「本地存储」报不可写 | 文件夹权限没给到 `PUID` 对应用户，回第 1 步第 3 条 |
| 体检页「OpenList」显示未配置 | 正常：NAS 版默认不带网盘挂载，想用云端归档再自己接 OpenList |
| 重启 NAS 后服务没起来 | 检查两个容器是否设置了 `restart: unless-stopped` |

## 7. 与群晖的差异

只有路径前缀不同：群晖 `/volume1/...`，飞牛 `/vol1/...`。其余步骤、compose 内容、验收项完全一致；文档里两份各一节，不重复维护。
