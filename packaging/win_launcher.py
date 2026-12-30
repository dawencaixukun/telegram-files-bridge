# -*- coding: utf-8 -*-
"""Windows 便携 exe 启动器（PyInstaller 入口，windowed 无控制台）。

双击 tgb.exe 的行为（designer 三点口径，其他平台不适用）：
1. 不弹黑控制台、不要求管理员权限；日志落 data/logs/launcher.log；
2. 端口：BRIDGE_PORT 显式指定且被占 → 弹窗说明港口可能被占用，给「换空闲端口」或退出；
   未指定时自动挑 8000 起的空闲端口。服务就绪后自动开浏览器进 /init；
3. bin/ 里捆了官方现成组件（OpenList / rqbit / ffmpeg）的，端口空闲时顺手拉起
   （隐藏窗口、日志进 data/logs/），关 exe 时一并收掉；缺了就跳过、不报错。

Linux/NAS 继续 uvicorn bridge_server:app 老路子，与此文件无关。
"""
import ctypes
import os
import socket
import subprocess
import sys
import threading
import time
import urllib.request
import webbrowser

# 便携模式显式标定（冻结态本就自动，此处防源码随手双击测试时落错地方）
os.environ.setdefault("TGB_PORTABLE", "1")


def _port_free(port: int) -> bool:
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        s.bind(("127.0.0.1", port))
        return True
    except OSError:
        return False
    finally:
        s.close()


def _free_port(preferred: int) -> int:
    for port in range(preferred, preferred + 50):
        if _port_free(port):
            return port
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


def _msgbox(text: str, title: str, retry_cancel: bool = False) -> int:
    """Windows 消息框（无控制台模式下 print 看不见，失败必须弹窗说清）。返回值同 MessageBoxW。"""
    try:
        flags = 0x30  # MB_ICONWARNING | MB_OK
        if retry_cancel:
            flags = 0x35  # MB_RETRYCANCEL | MB_ICONWARNING
        return ctypes.windll.user32.MessageBoxW(None, text, title, flags)
    except Exception:
        return 2


# ----------------------------------------------------------------------
# 捆绑组件（bin/）：官方现成二进制，只认端口空闲 + 文件存在，拉起失败不阻主服务
# ----------------------------------------------------------------------

def sidecar_commands(program_dir: str, data_dir: str):
    """(name, port, [args], log_name, [dirs]) 列表：命令构造纯函数，方便单测。"""
    bin_dir = os.path.join(program_dir, "bin")
    out = []
    openlist = os.path.join(bin_dir, "openlist.exe")
    if os.path.exists(openlist):
        ol_data = os.path.join(data_dir, "openlist")
        out.append(("OpenList", 5244,
                    [openlist, "server", "--data", ol_data],
                    "openlist.log", [ol_data]))
    rqbit = os.path.join(bin_dir, "rqbit.exe")
    if os.path.exists(rqbit):
        sess = os.path.join(data_dir, "backends", "rqbit-session")
        dl = os.path.join(data_dir, "downloads", "tg")
        out.append(("rqbit", 3030,
                    [rqbit, "--http-api-listen-addr", "127.0.0.1:3030",
                     "server", "start", "--persistence-location", sess, dl],
                    "rqbit.log", [sess, dl]))
    return out


def start_sidecars(program_dir: str, data_dir: str, log_dir: str, procs: list) -> None:
    for name, port, cmd, log_name, dirs in sidecar_commands(program_dir, data_dir):
        if not _port_free(port):
            print(f"[tgb] {name} 端口 {port} 已有服务在跑，跳过捆绑版", flush=True)
            continue
        for d in dirs:
            try:
                os.makedirs(d, exist_ok=True)
            except Exception:
                pass
        try:
            log_fh = open(os.path.join(log_dir, log_name), "ab")
            kwargs = {}
            if os.name == "nt":
                kwargs["creationflags"] = 0x08000000  # CREATE_NO_WINDOW
            proc = subprocess.Popen(cmd, stdout=log_fh, stderr=subprocess.STDOUT, **kwargs)
            procs.append((name, proc, log_fh))
            print(f"[tgb] 已拉起捆绑 {name}（日志 data/logs/{log_name}）", flush=True)
        except Exception as e:  # noqa: BLE001
            print(f"[tgb] 捆绑 {name} 拉起失败（不影响主服务）：{e}", flush=True)


def stop_sidecars(procs: list) -> None:
    for _name, proc, log_fh in procs:
        try:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except Exception:
                proc.kill()
        except Exception:
            pass
        try:
            log_fh.close()
        except Exception:
            pass


def main() -> int:
    os.environ.setdefault("BRIDGE_HOST", "127.0.0.1")

    from core import paths as _paths
    program_dir = _paths.program_dir()
    data_dir = _paths.default_root()
    log_dir = os.path.join(data_dir, "logs")
    os.makedirs(log_dir, exist_ok=True)
    try:
        log_fh = open(os.path.join(log_dir, "launcher.log"), "a", encoding="utf-8", buffering=1)
        sys.stdout = log_fh
        sys.stderr = log_fh
    except Exception:
        log_fh = None

    explicit = bool(os.environ.get("BRIDGE_PORT"))
    try:
        port = int(os.environ["BRIDGE_PORT"]) if explicit else _free_port(8000)
    except ValueError:
        port = _free_port(8000)
        explicit = False
    if explicit and not _port_free(port):
        choice = _msgbox(
            f"端口 {port} 可能被占用（本机已有程序在用它）。\n\n"
            f"点「重试」：改用空闲端口继续启动；点「取消」：退出。\n"
            f"日志在 {log_dir} 的 launcher.log；也可关掉占用端口的程序后双击重开，"
            f"或设环境变量 BRIDGE_PORT 换一个端口。",
            "tgb 便携版", retry_cancel=True)
        if choice != 4:  # IDRETRY
            return 1
        port = _free_port(8000 if port != 8000 else 8001)
    os.environ["BRIDGE_PORT"] = str(port)
    base = f"http://127.0.0.1:{port}"
    print(f"[tgb] 便携版启动中：{base}（日志 data/logs/launcher.log）", flush=True)

    procs: list = []
    start_sidecars(program_dir, data_dir, log_dir, procs)

    def _open_browser() -> None:
        if _wait_ready(base, timeout=60.0):
            webbrowser.open(base + "/init")
        else:
            _msgbox(f"服务没起来（{base}/health 一直没响应）。\n\n"
                    f"请看日志：{log_dir} 的 launcher.log，"
                    f"把最后几十行发出来就能定位。",
                    "tgb 便携版")

    threading.Thread(target=_open_browser, daemon=True).start()

    import uvicorn
    import bridge_server  # 直接引用 app 对象：冻结时字符串导入找不到模块，必须显式拉起分析
    try:
        uvicorn.run(bridge_server.app, host="127.0.0.1", port=port, reload=False)
    finally:
        stop_sidecars(procs)
        if log_fh is not None:
            try:
                log_fh.close()
            except Exception:
                pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
