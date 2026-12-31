# -*- coding: utf-8 -*-
"""Windows 便携 exe 启动器（PyInstaller 入口，windowed 无控制台）。

双击 tgb.exe 的行为（designer 口径 + 托盘退出入口，其他平台不适用）：
1. 不弹黑控制台、不要求管理员权限；日志落 data/logs/launcher.log；
2. 单实例：已有实例在跑时，直接把浏览器开到那个实例的页面然后退出，
   不再报端口占用（实例端口记在 data/state/launcher.json）；
3. 无显式 BRIDGE_PORT 时自动挑空闲端口（8000 起顺延）；显式端口被别的程序占了才弹窗
   「端口可能被占用」，给「重试（换空闲端口）/取消」+ 日志位置；
4. 系统托盘图标（右下角）：右键菜单「打开页面 / 退出」——退出会先停服务、再收掉捆绑的
   OpenList / rqbit，不留后台进程；
5. bin/ 里捆了官方现成组件（OpenList / rqbit / ffmpeg）的，端口空闲时顺手拉起
   （隐藏窗口、日志进 data/logs/），关 exe 时一并收掉；缺了就跳过、不报错。

Linux/NAS 继续 uvicorn bridge_server:app 老路子，与此文件无关。
"""
import ctypes
import json
import os
import socket
import subprocess
import sys
import threading
import time
import urllib.request
import webbrowser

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


def _health_ok(port: int, timeout: float = 1.5) -> bool:
    """该端口上是不是我们自己的 tgb 服务（/health 200 且返回 ok）。"""
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{int(port)}/health", timeout=timeout) as r:
            if r.status != 200:
                return False
            body = r.read(4096).decode("utf-8", "replace")
            return '"ok":true' in body.replace(" ", "")
    except Exception:
        return False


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
    """Windows 消息框（无控制台模式下 print 看不见，失败必须弹窗说清）。"""
    try:
        flags = 0x35 if retry_cancel else 0x30
        return ctypes.windll.user32.MessageBoxW(None, text, title, flags)
    except Exception:
        return 2


# ---- 单实例记号：data/state/launcher.json {port, pid} ----

def _instance_file(data_dir: str) -> str:
    return os.path.join(data_dir, "state", "launcher.json")


def _running_instance_port(data_dir: str):
    """已有实例在跑则返回它的端口（/health 验真，不信过期文件）；否则 None。"""
    try:
        with open(_instance_file(data_dir), encoding="utf-8") as f:
            doc = json.load(f) or {}
        port = int(doc.get("port") or 0)
    except Exception:
        return None
    if port and _health_ok(port):
        return port
    return None


def _write_instance(data_dir: str, port: int) -> None:
    try:
        path = _instance_file(data_dir)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            json.dump({"port": int(port), "pid": os.getpid()}, f)
    except Exception:
        pass


def _clear_instance(data_dir: str, port: int) -> None:
    try:
        with open(_instance_file(data_dir), encoding="utf-8") as f:
            doc = json.load(f) or {}
        if int(doc.get("port") or 0) == int(port):
            os.remove(_instance_file(data_dir))
    except Exception:
        pass


# ---- 捆绑组件（bin/）：官方现成二进制，只在端口空闲时拉起 ----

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
        rq_args = [rqbit, "--http-api-listen-addr", "127.0.0.1:3030"]
        # 做种上传限速（spec ④b）：rqbit 只认启动参数，没有运行期接口 → 每次拉起时读配置带上
        try:
            import json as _json
            with open(os.path.join(data_dir, "state", ".bt_config.json"), "r", encoding="utf-8") as _f:
                _mbps = float((_json.load(_f) or {}).get("btUploadLimitMBps") or 0)
            if _mbps > 0:
                rq_args += ["--ratelimit-upload", str(int(_mbps * 1024 * 1024))]
        except Exception:
            pass
        rq_args += ["server", "start", "--persistence-location", sess, dl]
        out.append(("rqbit", 3030, rq_args, "rqbit.log", [sess, dl]))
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


def _start_tray(tip: str, on_open, on_quit):
    """拉起托盘（Windows only）；失败返回 None，不影响主服务。"""
    try:
        if os.name != "nt":
            return None
        here = os.path.dirname(os.path.abspath(__file__))
        if here not in sys.path:
            sys.path.insert(0, here)
        from win_tray import TrayIcon
        tray = TrayIcon(tip, on_open, on_quit)
        if tray.start():
            return tray
    except Exception as e:  # noqa: BLE001
        print(f"[tgb] 托盘图标启动失败（不影响使用）：{e}", flush=True)
    return None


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

    # 单实例：已有实例在跑 → 直接开它的页面，然后本进程退出（不报端口占用）
    running_port = _running_instance_port(data_dir)
    if running_port:
        print(f"[tgb] 已有实例在跑（端口 {running_port}），直接打开页面", flush=True)
        webbrowser.open(f"http://127.0.0.1:{running_port}/init")
        return 0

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
    _write_instance(data_dir, port)

    procs: list = []
    start_sidecars(program_dir, data_dir, log_dir, procs)

    state = {"server": None, "tray": None, "quitting": False}

    def _open_page() -> None:
        webbrowser.open(base + "/init")

    def _quit() -> None:
        if state["quitting"]:
            return
        state["quitting"] = True
        print("[tgb] 托盘退出：正在停服务…", flush=True)
        try:
            if state["server"] is not None:
                state["server"].should_exit = True  # uvicorn 主循环检测后优雅退出
        except Exception:
            pass

    state["tray"] = _start_tray(f"tgb 便携版 · 端口 {port}", _open_page, _quit)

    # 测试钩子：设 TGB_AUTOQUIT_SEC=N（秒）后自动走一遍「退出」，用来验退出路径会停服务+收组件
    _auto = os.environ.get("TGB_AUTOQUIT_SEC", "").strip()
    if _auto:
        try:
            threading.Timer(float(_auto), _quit).start()
        except ValueError:
            pass

    def _open_browser() -> None:
        if _wait_ready(base, timeout=60.0):
            webbrowser.open(base + "/init")
        else:
            _msgbox(f"服务没起来（{base}/health 一直没响应）。\n\n"
                    f"请看日志：{log_dir} 的 launcher.log，"
                    f"把最后几十行发出来就能定位。",
                    "tgb 便携版")
            _quit()

    threading.Thread(target=_open_browser, daemon=True).start()

    import uvicorn
    import bridge_server  # 直接引用 app 对象：冻结时字符串导入找不到模块
    try:
        cfg = uvicorn.Config(bridge_server.app, host="127.0.0.1", port=port, log_level="info")
        server = uvicorn.Server(cfg)
        state["server"] = server
        server.run()
    finally:
        try:
            if state["tray"] is not None:
                state["tray"].stop()
        except Exception:
            pass
        stop_sidecars(procs)
        _clear_instance(data_dir, port)
        print("[tgb] 已退出：服务已停、组件已收", flush=True)
        if log_fh is not None:
            try:
                log_fh.close()
            except Exception:
                pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
