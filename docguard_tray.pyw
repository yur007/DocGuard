#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
DocGuard 桌面常驻系统托盘启动器（零第三方依赖，纯 Python 标准库 + Win32 API）
特点:
  1. 使用 pythonw 无黑框运行，安静驻留 Windows 右下角系统托盘。
  2. 单实例保护：若已在运行，再次双击快捷方式直接唤起独立桌面窗口。
  3. 优先以 Edge/Chrome --app 独立窗口模式打开，无浏览器地址栏干扰。
  4. 右键托盘菜单支持：打开控制台、直达语义检索、重启后台服务（随时调试重载）、查看日志、开机自启开关、退出。
"""

import ctypes
import os
import shutil
import socket
import subprocess
import sys
import time
import webbrowser
import winreg
from ctypes import wintypes
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
WEB_SCRIPT = SCRIPT_DIR / "docguard_web.py"
ICON_PATH = SCRIPT_DIR / "web" / "docguard.ico"
LOGS_DIR = SCRIPT_DIR / "logs"
LOG_FILE = LOGS_DIR / "console.log"

PORT = 8765
BASE_URL = f"http://127.0.0.1:{PORT}"
RUN_REG_PATH = r"Software\Microsoft\Windows\CurrentVersion\Run"
RUN_REG_NAME = "DocGuardDesktopTray"
MUTEX_NAME = "Local\\DocGuardDesktopTraySingleInstance"

# Win32 constants
WM_DESTROY = 0x0002
WM_COMMAND = 0x0111
WM_USER = 0x0400
WM_TRAYICON = WM_USER + 20
WM_LBUTTONUP = 0x0202
WM_LBUTTONDBLCLK = 0x0203
WM_RBUTTONUP = 0x0205

NIM_ADD = 0x00000000
NIM_MODIFY = 0x00000001
NIM_DELETE = 0x00000002
NIF_MESSAGE = 0x00000001
NIF_ICON = 0x00000002
NIF_TIP = 0x00000004

IMAGE_ICON = 1
LR_LOADFROMFILE = 0x00000010
LR_DEFAULTSIZE = 0x00000040
IDI_APPLICATION = 32512

MF_STRING = 0x00000000
MF_SEPARATOR = 0x00000800
MF_CHECKED = 0x00000008
MF_UNCHECKED = 0x00000000
TPM_LEFTALIGN = 0x0000
TPM_BOTTOMALIGN = 0x0020
TPM_RIGHTBUTTON = 0x0002

CREATE_NO_WINDOW = 0x08000000
ERROR_ALREADY_EXISTS = 183

# Menu command IDs
ID_OPEN_MAIN = 1001
ID_OPEN_SEARCH = 1002
ID_OPEN_SYS = 1007
ID_RESTART = 1003
ID_OPEN_LOG = 1004
ID_TOGGLE_AUTOSTART = 1005
ID_EXIT = 1006

SW_RESTORE = 9

# Win32 API bindings (64-bit safe)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
user32 = ctypes.WinDLL("user32", use_last_error=True)
shell32 = ctypes.WinDLL("shell32", use_last_error=True)

LRESULT = ctypes.c_ssize_t
WNDPROC = ctypes.WINFUNCTYPE(LRESULT, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)


class WNDCLASSW(ctypes.Structure):
    _fields_ = [
        ("style", wintypes.UINT),
        ("lpfnWndProc", WNDPROC),
        ("cbClsExtra", ctypes.c_int),
        ("cbWndExtra", ctypes.c_int),
        ("hInstance", wintypes.HINSTANCE),
        ("hIcon", wintypes.HICON),
        ("hCursor", wintypes.HANDLE),
        ("hbrBackground", wintypes.HBRUSH),
        ("lpszMenuName", wintypes.LPCWSTR),
        ("lpszClassName", wintypes.LPCWSTR),
    ]


class NOTIFYICONDATAW(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("hWnd", wintypes.HWND),
        ("uID", wintypes.UINT),
        ("uFlags", wintypes.UINT),
        ("uCallbackMessage", wintypes.UINT),
        ("hIcon", wintypes.HICON),
        ("szTip", wintypes.WCHAR * 128),
        ("dwState", wintypes.DWORD),
        ("dwStateMask", wintypes.DWORD),
        ("szInfo", wintypes.WCHAR * 256),
        ("uVersion", wintypes.UINT),
        ("szInfoTitle", wintypes.WCHAR * 64),
        ("dwInfoFlags", wintypes.DWORD),
    ]


kernel32.CreateMutexW.argtypes = [wintypes.LPVOID, wintypes.BOOL, wintypes.LPCWSTR]
kernel32.CreateMutexW.restype = wintypes.HANDLE
kernel32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
kernel32.GetModuleHandleW.restype = wintypes.HMODULE

user32.RegisterClassW.argtypes = [ctypes.POINTER(WNDCLASSW)]
user32.RegisterClassW.restype = wintypes.ATOM
user32.CreateWindowExW.argtypes = [
    wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD,
    ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
    wintypes.HWND, wintypes.HMENU, wintypes.HINSTANCE, wintypes.LPVOID,
]
user32.CreateWindowExW.restype = wintypes.HWND
user32.DefWindowProcW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
user32.DefWindowProcW.restype = LRESULT
user32.GetMessageW.argtypes = [ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT]
user32.GetMessageW.restype = wintypes.BOOL
user32.TranslateMessage.argtypes = [ctypes.POINTER(wintypes.MSG)]
user32.DispatchMessageW.argtypes = [ctypes.POINTER(wintypes.MSG)]
user32.PostQuitMessage.argtypes = [ctypes.c_int]
user32.DestroyWindow.argtypes = [wintypes.HWND]
user32.LoadImageW.argtypes = [wintypes.HINSTANCE, wintypes.LPCWSTR, wintypes.UINT, ctypes.c_int, ctypes.c_int, wintypes.UINT]
user32.LoadImageW.restype = wintypes.HANDLE
user32.LoadIconW.argtypes = [wintypes.HINSTANCE, wintypes.LPCWSTR]
user32.LoadIconW.restype = wintypes.HICON
user32.CreatePopupMenu.restype = wintypes.HMENU
user32.AppendMenuW.argtypes = [wintypes.HMENU, wintypes.UINT, ctypes.c_size_t, wintypes.LPCWSTR]
user32.DestroyMenu.argtypes = [wintypes.HMENU]
user32.GetCursorPos.argtypes = [ctypes.POINTER(wintypes.POINT)]
user32.SetForegroundWindow.argtypes = [wintypes.HWND]
user32.TrackPopupMenu.argtypes = [wintypes.HMENU, wintypes.UINT, ctypes.c_int, ctypes.c_int, ctypes.c_int, wintypes.HWND, wintypes.LPVOID]
user32.RegisterWindowMessageW.argtypes = [wintypes.LPCWSTR]
user32.RegisterWindowMessageW.restype = wintypes.UINT
shell32.Shell_NotifyIconW.argtypes = [wintypes.DWORD, ctypes.POINTER(NOTIFYICONDATAW)]
shell32.Shell_NotifyIconW.restype = wintypes.BOOL


def get_python_executables():
    """Return (python_exe, pythonw_exe) paths cleanly."""
    exe = Path(sys.executable)
    if exe.name.lower() == "pythonw.exe":
        py = exe.with_name("python.exe")
        return (str(py) if py.exists() else str(exe), str(exe))
    pyw = exe.with_name("pythonw.exe")
    return (str(exe), str(pyw) if pyw.exists() else str(exe))


def find_app_browser() -> str:
    """Locate Edge or Chrome so we can launch DocGuard as a clean standalone desktop app window."""
    candidates = [
        Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")) / r"Microsoft\Edge\Application\msedge.exe",
        Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / r"Microsoft\Edge\Application\msedge.exe",
        Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / r"Google\Chrome\Application\chrome.exe",
        Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")) / r"Google\Chrome\Application\chrome.exe",
        Path(os.environ.get("LOCALAPPDATA", "")) / r"Google\Chrome\Application\chrome.exe",
    ]
    for p in candidates:
        if p.exists():
            return str(p)
    for name in ("msedge.exe", "chrome.exe"):
        found = shutil.which(name)
        if found:
            return found
    return ""


def _get_hwnd_process_name(hwnd) -> str:
    pid = wintypes.DWORD(0)
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    if not pid.value:
        return ""
    PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
    h = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid.value)
    if not h:
        return ""
    try:
        buf = ctypes.create_unicode_buffer(512)
        size = wintypes.DWORD(512)
        if kernel32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size)):
            return os.path.basename(buf.value).lower()
    except Exception:
        pass
    finally:
        kernel32.CloseHandle(h)
    return ""


def _focus_existing_window() -> bool:
    """Only restore & focus an existing Edge/Chrome window actually displaying the ZhiDang console."""
    found = []
    EnumWindowsProc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    def _cb(hwnd, _lp):
        if user32.IsWindowVisible(hwnd):
            length = user32.GetWindowTextLengthW(hwnd)
            if length > 0:
                buf = ctypes.create_unicode_buffer(length + 1)
                user32.GetWindowTextW(hwnd, buf, length + 1)
                title = buf.value
                # Strictly match browser process + exact ZhiDang console title (never match Antigravity/IDE/Explorer)
                if "智档 ZhiDang · 本地文档管家" in title or "DocGuard 本地文档安全归档与去重控制台" in title:
                    proc_name = _get_hwnd_process_name(hwnd)
                    if proc_name in ("msedge.exe", "chrome.exe"):
                        found.append(hwnd)
                        return False
        return True

    try:
        user32.EnumWindows(EnumWindowsProc(_cb), 0)
        if found:
            hwnd = found[0]
            if user32.IsIconic(hwnd):
                user32.ShowWindow(hwnd, SW_RESTORE)
            user32.SetForegroundWindow(hwnd)
            return True
    except Exception:
        pass
    return False


def open_app_window(url: str = BASE_URL, reuse_existing: bool = True):
    if reuse_existing and url == BASE_URL and _focus_existing_window():
        return
    browser = find_app_browser()
    if browser:
        try:
            subprocess.Popen(
                [browser, f"--app={url}", "--window-size=1320,860"],
                creationflags=CREATE_NO_WINDOW,
            )
            return
        except Exception:
            pass
    webbrowser.open(url)


def is_port_open(port: int = PORT) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(0.3)
        return s.connect_ex(("127.0.0.1", port)) == 0


def wait_for_server(port: int = PORT, timeout: float = 6.0) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        if is_port_open(port):
            return True
        time.sleep(0.15)
    return False


def is_autostart_enabled() -> bool:
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_REG_PATH, 0, winreg.KEY_READ) as key:
            winreg.QueryValueEx(key, RUN_REG_NAME)
            return True
    except FileNotFoundError:
        return False
    except OSError:
        return False


def set_autostart(enable: bool) -> bool:
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_REG_PATH, 0, winreg.KEY_SET_VALUE) as key:
            if enable:
                _, pyw = get_python_executables()
                cmd = f'"{pyw}" "{Path(__file__).resolve()}" --silent'
                winreg.SetValueEx(key, RUN_REG_NAME, 0, winreg.REG_SZ, cmd)
            else:
                try:
                    winreg.DeleteValue(key, RUN_REG_NAME)
                except FileNotFoundError:
                    pass
        return True
    except OSError:
        return False


class DocGuardTrayApp:
    def __init__(self, silent: bool = False):
        self.silent = silent
        self.server_proc = None
        self.log_fp = None
        self.hwnd = None
        self.hicon = None
        self._last_open_ts = 0.0
        self.wm_taskbar_created = user32.RegisterWindowMessageW("TaskbarCreated")
        self._wndproc_ref = WNDPROC(self._wndproc)

    def start_backend(self):
        self.stop_backend()
        LOGS_DIR.mkdir(parents=True, exist_ok=True)
        self.log_fp = open(LOG_FILE, "a", encoding="utf-8", buffering=1)
        self.log_fp.write(f"\n[{time.strftime('%Y-%m-%d %H:%M:%S')}] Starting DocGuard backend on port {PORT}...\n")
        py_exe, _ = get_python_executables()
        env = os.environ.copy()
        env["PYTHONUTF8"] = "1"
        env["PYTHONIOENCODING"] = "utf-8"
        runtime_dir = SCRIPT_DIR / "runtime"
        if runtime_dir.exists():
            env["PYTHONHOME"] = str(runtime_dir)
            env["PYTHONNOUSERSITE"] = "1"
            env["TCL_LIBRARY"] = str(runtime_dir / "tcl" / "tcl8.6")
            env["TK_LIBRARY"] = str(runtime_dir / "tcl" / "tk8.6")
        self.server_proc = subprocess.Popen(
            [py_exe, str(WEB_SCRIPT), "--no-browser", "--port", str(PORT)],
            cwd=str(SCRIPT_DIR),
            stdout=self.log_fp,
            stderr=subprocess.STDOUT,
            creationflags=CREATE_NO_WINDOW,
            env=env,
        )
        wait_for_server(PORT, timeout=6.0)

    def stop_backend(self):
        if self.server_proc is not None:
            try:
                self.server_proc.terminate()
                self.server_proc.wait(timeout=3)
            except Exception:
                try:
                    self.server_proc.kill()
                except Exception:
                    pass
            self.server_proc = None
        if self.log_fp is not None:
            try:
                self.log_fp.close()
            except Exception:
                pass
            self.log_fp = None

    def _load_icon(self):
        if ICON_PATH.exists():
            h = user32.LoadImageW(
                None,
                str(ICON_PATH),
                IMAGE_ICON,
                0,
                0,
                LR_LOADFROMFILE | LR_DEFAULTSIZE,
            )
            if h:
                return h
        return user32.LoadIconW(None, ctypes.cast(IDI_APPLICATION, wintypes.LPCWSTR))

    def _add_tray_icon(self):
        nid = NOTIFYICONDATAW()
        nid.cbSize = ctypes.sizeof(NOTIFYICONDATAW)
        nid.hWnd = self.hwnd
        nid.uID = 1
        nid.uFlags = NIF_MESSAGE | NIF_ICON | NIF_TIP
        nid.uCallbackMessage = WM_TRAYICON
        nid.hIcon = self.hicon
        nid.szTip = "智档 ZhiDang · 本地文档管家与系统瘦身（单击打开）"
        shell32.Shell_NotifyIconW(NIM_ADD, ctypes.byref(nid))

    def _remove_tray_icon(self):
        nid = NOTIFYICONDATAW()
        nid.cbSize = ctypes.sizeof(NOTIFYICONDATAW)
        nid.hWnd = self.hwnd
        nid.uID = 1
        shell32.Shell_NotifyIconW(NIM_DELETE, ctypes.byref(nid))

    def _show_context_menu(self):
        menu = user32.CreatePopupMenu()
        auto_flag = MF_STRING | (MF_CHECKED if is_autostart_enabled() else MF_UNCHECKED)
        user32.AppendMenuW(menu, MF_STRING, ID_OPEN_MAIN, "打开 智档 ZhiDang 控制台")
        user32.AppendMenuW(menu, MF_STRING, ID_OPEN_SEARCH, "打开本地语义检索")
        user32.AppendMenuW(menu, MF_STRING, ID_OPEN_SYS, "打开系统瘦身与维护")
        user32.AppendMenuW(menu, MF_SEPARATOR, 0, None)
        user32.AppendMenuW(menu, MF_STRING, ID_RESTART, "重启后台服务（重载代码）")
        user32.AppendMenuW(menu, MF_STRING, ID_OPEN_LOG, "查看运行日志 (console.log)")
        user32.AppendMenuW(menu, auto_flag, ID_TOGGLE_AUTOSTART, "开机自动启动（静默驻留）")
        user32.AppendMenuW(menu, MF_SEPARATOR, 0, None)
        user32.AppendMenuW(menu, MF_STRING, ID_EXIT, "退出 智档 ZhiDang")

        pt = wintypes.POINT()
        user32.GetCursorPos(ctypes.byref(pt))
        user32.SetForegroundWindow(self.hwnd)
        user32.TrackPopupMenu(menu, TPM_LEFTALIGN | TPM_BOTTOMALIGN | TPM_RIGHTBUTTON, pt.x, pt.y, 0, self.hwnd, None)
        user32.DestroyMenu(menu)

    def _wndproc(self, hwnd, msg, wparam, lparam):
        if msg == self.wm_taskbar_created:
            self._add_tray_icon()
            return 0
        if msg == WM_TRAYICON:
            ev = lparam & 0xFFFF
            if ev == WM_LBUTTONUP:
                now = time.monotonic()
                if now - self._last_open_ts < 1.5:
                    return 0
                self._last_open_ts = now
                if not is_port_open(PORT):
                    self.start_backend()
                open_app_window(BASE_URL, reuse_existing=True)
            elif ev == WM_LBUTTONDBLCLK:
                # Ignore double-click event because WM_LBUTTONUP already opened/focused the window
                self._last_open_ts = time.monotonic()
            elif ev == WM_RBUTTONUP:
                self._show_context_menu()
            return 0
        if msg == WM_COMMAND:
            cmd = wparam & 0xFFFF
            if cmd == ID_OPEN_MAIN:
                if not is_port_open(PORT):
                    self.start_backend()
                open_app_window(BASE_URL, reuse_existing=True)
            elif cmd == ID_OPEN_SEARCH:
                if not is_port_open(PORT):
                    self.start_backend()
                open_app_window(f"{BASE_URL}/#search", reuse_existing=False)
            elif cmd == ID_OPEN_SYS:
                if not is_port_open(PORT):
                    self.start_backend()
                open_app_window(f"{BASE_URL}/#sys", reuse_existing=False)
            elif cmd == ID_RESTART:
                self.start_backend()
            elif cmd == ID_OPEN_LOG:
                LOGS_DIR.mkdir(parents=True, exist_ok=True)
                if not LOG_FILE.exists():
                    LOG_FILE.write_text("", encoding="utf-8")
                os.startfile(str(LOG_FILE))
            elif cmd == ID_TOGGLE_AUTOSTART:
                set_autostart(not is_autostart_enabled())
            elif cmd == ID_EXIT:
                self._remove_tray_icon()
                self.stop_backend()
                user32.DestroyWindow(self.hwnd)
                user32.PostQuitMessage(0)
            return 0
        if msg == WM_DESTROY:
            self._remove_tray_icon()
            self.stop_backend()
            user32.PostQuitMessage(0)
            return 0
        return user32.DefWindowProcW(hwnd, msg, wparam, lparam)

    def run(self):
        hinst = kernel32.GetModuleHandleW(None)
        cls_name = "DocGuardTrayWindowClass"
        wc = WNDCLASSW()
        wc.lpfnWndProc = self._wndproc_ref
        wc.hInstance = hinst
        wc.lpszClassName = cls_name
        user32.RegisterClassW(ctypes.byref(wc))

        self.hwnd = user32.CreateWindowExW(
            0, cls_name, "DocGuardTray", 0, 0, 0, 0, 0, None, None, hinst, None
        )
        self.hicon = self._load_icon()
        self._add_tray_icon()

        if not is_port_open(PORT):
            self.start_backend()

        if not self.silent:
            open_app_window(BASE_URL)

        msg = wintypes.MSG()
        while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            user32.TranslateMessage(ctypes.byref(msg))
            user32.DispatchMessageW(ctypes.byref(msg))


def main():
    silent = "--silent" in sys.argv
    open_search = "--search" in sys.argv

    # Single-instance check: if already running, just pop open the app window
    mutex = kernel32.CreateMutexW(None, False, MUTEX_NAME)
    if ctypes.get_last_error() == ERROR_ALREADY_EXISTS:
        if not silent:
            open_app_window(f"{BASE_URL}/#search" if open_search else BASE_URL)
        return

    try:
        app = DocGuardTrayApp(silent=silent)
        app.run()
    finally:
        if mutex:
            kernel32.CloseHandle(mutex)


if __name__ == "__main__":
    main()
