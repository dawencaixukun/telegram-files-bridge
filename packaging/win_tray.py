# -*- coding: utf-8 -*-
"""Windows 托盘图标（纯 ctypes，零第三方依赖）：右键菜单「打开页面 / 退出」。

只给 Windows 便携包用（packaging/win_launcher.py 里懒加载，非 Windows 不会 import 本模块）。
- 托盘图标挂在一个隐藏窗口上，逻辑跑在 daemon 线程里（消息循环 = GetMessageW）；
- 右键（或左键双击）弹菜单；「打开页面」回调 on_open，「退出」回调 on_quit；
- stop() 从外部线程调用：删图标 + WM_CLOSE 结束消息循环。
"""
import ctypes
import threading

WM_APP = 0x8000
WM_TRAY = WM_APP + 1
WM_COMMAND = 0x0111
WM_CLOSE = 0x0010
WM_DESTROY = 0x0002
WM_LBUTTONUP = 0x0202
WM_LBUTTONDBLCLK = 0x0203
WM_RBUTTONUP = 0x0205
WM_CONTEXTMENU = 0x007B
NIM_ADD, NIM_MODIFY, NIM_DELETE = 0, 1, 2
NIF_MESSAGE, NIF_ICON, NIF_TIP = 0x1, 0x2, 0x4
ID_OPEN, ID_QUIT = 1, 2
MF_STRING = 0x0000
TPM_RIGHTBUTTON, TPM_BOTTOMALIGN = 0x0002, 0x0020
IDI_APPLICATION = 32512
WS_OVERLAPPED = 0x00000000
LRESULT = ctypes.c_ssize_t
WPARAM = ctypes.c_size_t
LPARAM = ctypes.c_ssize_t
HWND = ctypes.c_void_p


class WNDCLASSW(ctypes.Structure):
    _fields_ = [("style", ctypes.c_uint),
                ("lpfnWndProc", ctypes.c_void_p),
                ("cbClsExtra", ctypes.c_int),
                ("cbWndExtra", ctypes.c_int),
                ("hInstance", ctypes.c_void_p),
                ("hIcon", ctypes.c_void_p),
                ("hCursor", ctypes.c_void_p),
                ("hbrBackground", ctypes.c_void_p),
                ("lpszMenuName", ctypes.c_wchar_p),
                ("lpszClassName", ctypes.c_wchar_p)]


class NOTIFYICONDATAW(ctypes.Structure):
    _fields_ = [("cbSize", ctypes.c_uint),
                ("hWnd", ctypes.c_void_p),
                ("uID", ctypes.c_uint),
                ("uFlags", ctypes.c_uint),
                ("uCallbackMessage", ctypes.c_uint),
                ("hIcon", ctypes.c_void_p),
                ("szTip", ctypes.c_wchar * 128),
                ("dwState", ctypes.c_uint),
                ("dwStateMask", ctypes.c_uint),
                ("szInfo", ctypes.c_wchar * 256),
                ("uVersion", ctypes.c_uint),
                ("szInfoTitle", ctypes.c_wchar * 64),
                ("dwInfoFlags", ctypes.c_uint),
                ("guidItem", ctypes.c_byte * 16),
                ("hBalloonIcon", ctypes.c_void_p)]


class POINT(ctypes.Structure):
    _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]


class TrayIcon:
    """Windows 托盘图标。start() 非阻塞（daemon 线程）；stop() 可跨线程调用。"""

    def __init__(self, tip: str, on_open, on_quit):
        self.tip = (tip or "tgb")[:120]
        self.on_open = on_open
        self.on_quit = on_quit
        self._hwnd = None
        self._nid = None
        self._thread = None
        self._ready = threading.Event()
        self.user32 = None

    # ---- Win32 绑定（实例化后再绑定，避免在非 Windows 上 import 即炸） ----
    def _bind(self):
        self.user32 = ctypes.WinDLL("user32", use_last_error=True)
        self.shell32 = ctypes.WinDLL("shell32", use_last_error=True)
        self.kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        self.WNDPROC = ctypes.WINFUNCTYPE(LRESULT, HWND, ctypes.c_uint, WPARAM, LPARAM)
        u, s = self.user32, self.shell32
        u.DefWindowProcW.argtypes = [HWND, ctypes.c_uint, WPARAM, LPARAM]
        u.DefWindowProcW.restype = LRESULT
        u.RegisterClassW.argtypes = [ctypes.POINTER(WNDCLASSW)]
        u.CreateWindowExW.argtypes = [ctypes.c_uint, ctypes.c_wchar_p, ctypes.c_wchar_p,
                                      ctypes.c_uint, ctypes.c_int, ctypes.c_int,
                                      ctypes.c_int, ctypes.c_int, HWND,
                                      ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p]
        u.CreateWindowExW.restype = HWND
        u.DestroyWindow.argtypes = [HWND]
        u.PostMessageW.argtypes = [HWND, ctypes.c_uint, WPARAM, LPARAM]
        u.GetMessageW.argtypes = [ctypes.c_void_p, HWND, ctypes.c_uint, ctypes.c_uint]
        u.GetMessageW.restype = ctypes.c_int
        u.TranslateMessage.argtypes = [ctypes.c_void_p]
        u.DispatchMessageW.argtypes = [ctypes.c_void_p]
        u.LoadIconW.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
        u.LoadIconW.restype = ctypes.c_void_p
        u.CreatePopupMenu.restype = ctypes.c_void_p
        u.AppendMenuW.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_size_t, ctypes.c_wchar_p]
        u.SetForegroundWindow.argtypes = [HWND]
        u.TrackPopupMenu.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_int,
                                     ctypes.c_int, ctypes.c_int, HWND, ctypes.c_void_p]
        u.DestroyMenu.argtypes = [ctypes.c_void_p]
        u.GetCursorPos.argtypes = [ctypes.POINTER(POINT)]
        u.PostQuitMessage.argtypes = [ctypes.c_int]
        s.Shell_NotifyIconW.argtypes = [ctypes.c_uint, ctypes.POINTER(NOTIFYICONDATAW)]
        s.Shell_NotifyIconW.restype = ctypes.c_int
        # 回调引用必须自持，避免被 GC 掉（wndproc 是 C 侧指针）
        self._wndproc_cb = self.WNDPROC(self._wndproc)

    def start(self) -> bool:
        """拉起托盘线程；成功注册图标返回 True。"""
        self._bind()
        self._thread = threading.Thread(target=self._run, name="tgb-tray", daemon=True)
        self._thread.start()
        self._ready.wait(timeout=3.0)
        return self._hwnd is not None

    def _wndproc(self, hwnd, msg, wparam, lparam):
        u = self.user32
        if msg == WM_TRAY:
            ev = int(lparam & 0xFFFF)
            if ev in (WM_RBUTTONUP, WM_CONTEXTMENU):
                self._show_menu(hwnd)
            elif ev in (WM_LBUTTONUP, WM_LBUTTONDBLCLK):
                self._safe_call(self.on_open)
            return 0
        if msg == WM_COMMAND:
            cmd = int(wparam & 0xFFFF)
            if cmd == ID_OPEN:
                self._safe_call(self.on_open)
            elif cmd == ID_QUIT:
                self._safe_call(self.on_quit)
            return 0
        if msg == WM_CLOSE:
            u.DestroyWindow(hwnd)
            return 0
        if msg == WM_DESTROY:
            u.PostQuitMessage(0)
            return 0
        return u.DefWindowProcW(hwnd, msg, wparam, lparam)

    @staticmethod
    def _safe_call(fn):
        try:
            if fn:
                fn()
        except Exception:
            pass

    def _show_menu(self, hwnd):
        u = self.user32
        menu = u.CreatePopupMenu()
        if not menu:
            return
        try:
            u.AppendMenuW(menu, MF_STRING, ID_OPEN, "打开页面")
            u.AppendMenuW(menu, MF_STRING, ID_QUIT, "退出")
            pt = POINT()
            u.GetCursorPos(ctypes.byref(pt))
            u.SetForegroundWindow(hwnd)
            cmd = u.TrackPopupMenu(menu, TPM_RIGHTBUTTON | TPM_BOTTOMALIGN, pt.x, pt.y,
                                   hwnd, None)
            if cmd == ID_OPEN:
                self._safe_call(self.on_open)
            elif cmd == ID_QUIT:
                self._safe_call(self.on_quit)
            u.PostMessageW(hwnd, 0x0000, 0, 0)
        finally:
            u.DestroyMenu(menu)

    def _run(self):
        u, s, k = self.user32, self.shell32, self.kernel32
        wc = WNDCLASSW()
        wc.lpfnWndProc = ctypes.cast(self._wndproc_cb, ctypes.c_void_p)
        wc.lpszClassName = "tgb_tray_wnd_class"
        wc.hInstance = k.GetModuleHandleW(None)
        u.RegisterClassW(ctypes.byref(wc))
        hwnd = u.CreateWindowExW(0, "tgb_tray_wnd_class", "tgb", WS_OVERLAPPED,
                                 0, 0, 0, 0, None, None, None, None)
        if not hwnd:
            self._ready.set()
            return
        nid = NOTIFYICONDATAW()
        nid.cbSize = ctypes.sizeof(NOTIFYICONDATAW)
        nid.hWnd = hwnd
        nid.uID = 1
        nid.uFlags = NIF_MESSAGE | NIF_ICON | NIF_TIP
        nid.uCallbackMessage = WM_TRAY
        nid.hIcon = u.LoadIconW(None, ctypes.c_void_p(IDI_APPLICATION))
        nid.szTip = self.tip
        if not s.Shell_NotifyIconW(NIM_ADD, ctypes.byref(nid)):
            u.DestroyWindow(hwnd)
            self._ready.set()
            return
        self._hwnd = hwnd
        self._nid = nid
        print(f"[tgb] 托盘图标已添加：{self.tip}", flush=True)
        self._ready.set()
        msg = ctypes.create_string_buffer(64)
        while u.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            u.TranslateMessage(ctypes.byref(msg))
            u.DispatchMessageW(ctypes.byref(msg))

    def stop(self) -> None:
        """外部线程调用：删托盘图标并结束消息循环。"""
        if not self._hwnd or self.user32 is None:
            return
        try:
            if self._nid is not None:
                self.shell32.Shell_NotifyIconW(NIM_DELETE, ctypes.byref(self._nid))
            self.user32.PostMessageW(self._hwnd, WM_CLOSE, 0, 0)
        except Exception:
            pass
