# -*- coding: utf-8 -*-
"""Windows 便携 exe 启动器（PyInstaller 入口）。

双击 tgb.exe：
1. 数据落点由 core.paths.default_root() 决定（冻结态自动是 exe 同目录 data/）；
2. 随机挑一个空闲端口起服务（默认 8000，被占就顺延到 8001…；
   显式 BRIDGE_PORT 环境变量优先）；
3. 服务起来后自动开浏览器进 /init（首次配置）或首页。

只服务 Windows 便携包；Linux/NAS 继续 uvicorn bridge_server:app 老路子。
"""
import os
import socket
import sys
import threading
import time
import urllib.request
import webbrowser

# 便携模式显式标定（冻结态本就自动，此处防源码随手双击测试时落错地方）
os.environ.setdefault("TGB_PORTABLE", "1")


def _free_port(preferred: int) -> int:
    for port in range(preferred, preferred + 50):
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            s.bind(("127.0.0.1", port))
            return port
        except OSError:
            continue
        finally:
            s.close()
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def _wait_ready(url: str, timeout: float = 60.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            with urllib.request.urlopen(url + "/health", timeout=2) as r:
                if r.status == 200:
                    return True
        except Exception:
            time.sleep(0.5)
    return False


def main() -> int:
    os.environ.setdefault("BRIDGE_HOST", "127.0.0.1")
    try:
        if os.environ.get("BRIDGE_PORT"):
            port = int(os.environ["BRIDGE_PORT"])
        else:
            port = _free_port(8000)
            os.environ["BRIDGE_PORT"] = str(port)
    except ValueError:
        port = _free_port(8000)
        os.environ["BRIDGE_PORT"] = str(port)

    base = f"http://127.0.0.1:{port}"

    def _open_browser() -> None:
        # /init 本身会判初始化状态：已初始化则它自己跳首页，未初始化停在初始化页
        for _ in range(120):
            if _wait_ready(base, timeout=1.0):
                webbrowser.open(base + "/init")
                return
            time.sleep(0.5)
        webbrowser.open(base + "/init")

    threading.Thread(target=_open_browser, daemon=True).start()

    import uvicorn
    import bridge_server  # 直接引用 app 对象：冻结时字符串导入找不到模块，必须显式拉起分析
    print(f"[tgb] 便携版启动中：{base}（数据目录见 data\，关掉这个窗口即停止）", flush=True)
    uvicorn.run(bridge_server.app, host="127.0.0.1", port=port, reload=False)
    return 0


if __name__ == "__main__":
    sys.exit(main())
