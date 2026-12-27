# tgb Dockerfile — 群晖/飞牛 NAS 容器部署（pm-010 批次 1：能装能跑）
# 只装本体；下载引擎 rqbit 走官方镜像 sidecar（compose 里的 rqbit 服务），
# 与 vps1 上 rqbit.service 9.1.0 的契约一致，避免把二进制版本钉死在代码镜像里。
FROM python:3.11-slim

# ffmpeg/ffprobe：缩略图/抽帧必需（services/thumb_common.py 里 shutil.which("ffmpeg")）
# curl：健康检查用
RUN apt-get update && apt-get install -y --no-install-recommends \
    ffmpeg \
    curl \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .

# 数据目录：运行时由 TG_DATA_DIR 指到用户共享文件夹的挂载点（批次 2 再加 PUID/PGID）
RUN mkdir -p /data/state /data/logs /data/cache /data/backends /data/downloads

EXPOSE 8000

# 健康检查：bridge_server 的 /health 路由
HEALTHCHECK --interval=30s --timeout=10s --start-period=40s --retries=3 \
  CMD curl -fsS http://127.0.0.1:8000/health || exit 1

CMD ["uvicorn", "bridge_server:app", "--host", "0.0.0.0", "--port", "8000"]
