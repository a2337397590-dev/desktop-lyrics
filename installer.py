# -*- coding: utf-8 -*-
"""浪里个浪歌词 · 标准 Windows 安装向导（原生 Win32 界面，无第三方依赖）。

流程：欢迎 -> 选择安装位置与选项 -> 准备安装 -> 进度 -> 完成。
安装内容：歌词透明层、透明播放器、统一监测守护、Wallpaper Engine 壁纸工程、
字体、QRC 运行环境、图标与控制台，全部打进同一个 exe。

测试参数（不弹向导）：
  --dir X    指定安装目录
  --silent   静默安装
  --no-start 安装后不启动
"""
import ctypes
import json
import math
import os
import shutil
import subprocess
import sys
import threading
import time
from ctypes import wintypes

APP = "波浪歌词 v1.85"
OLD_APPS = ("波浪歌词 v1.84", "波浪歌词 v1.83", "波浪歌词 v1.82", "波浪歌词 v1.81", "波浪歌词 v1.79", "波浪歌词 v1.78", "波浪歌词 v1.77", "波浪歌词 v1.76", "波浪歌词 v1.75", "波浪歌词 v1.74", "波浪歌词 v1.73", "波浪歌词 v1.72", "波浪歌词 v1.71", "波浪歌词 v1.70", "波浪歌词 v1.69", "波浪歌词 v1.68", "波浪歌词 v1.67", "波浪歌词 v1.66", "波浪歌词 v1.65", "波浪歌词 v1.64", "波浪歌词 v1.63", "波浪歌词 v1.62", "波浪歌词 v1.61", "波浪歌词 v1.60", "波浪歌词 v1.59", "波浪歌词 v1.58", "波浪歌词 v1.57", "波浪歌词 v1.56", "波浪歌词 v1.55", "波浪歌词 v1.54", "波浪歌词 v1.53", "波浪歌词 v1.52", "波浪歌词 v1.51", "波浪歌词 v1.50", "波浪歌词 v1.49", "波浪歌词 v1.48", "波浪歌词 v1.47", "波浪歌词 v1.46", "波浪歌词 v1.45", "波浪歌词 v1.44", "波浪歌词 v1.43", "波浪歌词 v1.42", "波浪歌词 v1.41", "波浪歌词 v1.40", "波浪歌词 v1.39", "波浪歌词 v1.38", "波浪歌词 v1.37", "波浪歌词 v1.36", "波浪歌词 v1.35", "波浪歌词 v1.34", "波浪歌词 v1.33", "波浪歌词 v1.32", "波浪歌词 v1.31", "波浪歌词 v1.30", "波浪歌词 v1.29", "波浪歌词 v1.28", "波浪歌词 v1.27", "波浪歌词 v1.26", "波浪歌词 v1.25", "波浪歌词 v1.24", "波浪歌词 v1.23", "波浪歌词 v1.22", "波浪歌词 v1.21", "波浪歌词 v1.20", "波浪歌词 v1.19", "波浪歌词 v1.18", "波浪歌词 v1.17", "波浪歌词 v1.16", "波浪歌词 v1.15", "波浪歌词 v1.14", "波浪歌词 v1.13", "波浪歌词 v1.12", "波浪歌词 v1.11", "波浪歌词 v1.10", "波浪歌词 v1.09", "波浪歌词 v1.08", "波浪歌词 v1.07", "波浪歌词 v1.06", "波浪歌词 v1.05", "波浪歌词 v1.04", "波浪歌词 v1.03", "波浪歌词 v1.02", "浪里个浪歌词", "海浪歌词", "桌面歌词播放器")
APP_ID = "SeaWaveLyrics"
HOST_EXE = "SeaWaveLyrics.exe"
DETACHED = 0x00000008 | 0x00000200 | 0x01000000
UNINSTALL_KEY = r"HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\SeaWaveLyrics"
PRESERVE = {
    "lyric_settings.json", "lyric_lead.json", "player_pos.json",
    "_audio_state.json", "monitor_state.json", "lyric_sync_monitor.csv",
    "monitor_history.csv", "monitor_events.log",
}

# ---------- Win32 基础定义 ----------
user32 = ctypes.windll.user32
try:
    user32.SetProcessDPIAware()          # 防止 125%/150% 缩放下按钮坐标被放大而裁切
except Exception:
    pass
kernel32 = ctypes.windll.kernel32
gdi32 = ctypes.windll.gdi32
HWND = wintypes.HWND
HANDLE = wintypes.HANDLE
HINSTANCE = wintypes.HINSTANCE
DWORD = wintypes.DWORD
UINT = wintypes.UINT
LPCWSTR = wintypes.LPCWSTR
LPWSTR = wintypes.LPWSTR
WPARAM = ctypes.c_size_t
LPARAM = ctypes.c_ssize_t
LRESULT = ctypes.c_ssize_t
HCURSOR = HANDLE
ATOM = wintypes.WORD
WNDPROC = ctypes.WINFUNCTYPE(LRESULT, HWND, UINT, WPARAM, LPARAM)

WM_PAINT = 0x000F
WM_DRAWITEM = 0x002B
WM_CTLCOLORBTN = 0x0134
WM_CTLCOLOREDIT = 0x0133
WM_CTLCOLORSTATIC = 0x0138
BS_OWNERDRAW = 0x0000000F
ODT_BUTTON = 1
ODS_DISABLED = 0x00000002
ODS_HOTLIGHT = 0x00000040
DT_CENTER = 0x00000001
DT_VCENTER = 0x00000004
DT_SINGLELINE = 0x00000020

WS_CHILD = 0x40000000
WS_VISIBLE = 0x10000000
WS_TABSTOP = 0x00010000
WS_BORDER = 0x00800000
WS_OVERLAPPEDWINDOW = 0x00CF0000
BS_PUSHBUTTON = 0
BS_DEFPUSHBUTTON = 1
BS_AUTOCHECKBOX = 3
ES_AUTOHSCROLL = 0x0080
SS_LEFT = 0
SS_ICON = 3
SW_HIDE = 0
SW_SHOW = 5
WM_COMMAND = 0x0111
WM_DESTROY = 0x0002
WM_CLOSE = 0x0010
WM_SETFONT = 0x0030
BM_GETCHECK = 0x00F0
STM_SETICON = 0x0170
PBM_SETRANGE = 0x0401
PBM_SETPOS = 0x0402
WM_APP_PROGRESS = 0x8001
WM_APP_DONE = 0x8002
WM_APP_FAIL = 0x8003
MB_OK = 0
MB_ICONERROR = 0x10
MB_ICONINFORMATION = 0x40

user32.CreateWindowExW.restype = HWND
user32.CreateWindowExW.argtypes = [DWORD, LPCWSTR, LPCWSTR, DWORD,
                                   ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                                   HWND, HANDLE, HINSTANCE, ctypes.c_void_p]
user32.SendMessageW.restype = LRESULT
user32.SendMessageW.argtypes = [HWND, UINT, WPARAM, LPARAM]
user32.PostMessageW.restype = wintypes.BOOL
user32.PostMessageW.argtypes = [HWND, UINT, WPARAM, LPARAM]
user32.SetWindowTextW.argtypes = [HWND, LPCWSTR]
user32.GetWindowTextW.argtypes = [HWND, LPWSTR, ctypes.c_int]
user32.ShowWindow.argtypes = [HWND, ctypes.c_int]
user32.SetForegroundWindow.argtypes = [HWND]
user32.SetForegroundWindow.restype = wintypes.BOOL
user32.EnableWindow.argtypes = [HWND, wintypes.BOOL]
user32.DefWindowProcW.restype = LRESULT
user32.DefWindowProcW.argtypes = [HWND, UINT, WPARAM, LPARAM]
user32.LoadImageW.restype = HANDLE
user32.LoadImageW.argtypes = [HINSTANCE, LPCWSTR, UINT, ctypes.c_int, ctypes.c_int, UINT]
user32.LoadCursorW.restype = HCURSOR
user32.LoadCursorW.argtypes = [HINSTANCE, ctypes.c_void_p]
user32.RegisterClassW.restype = ATOM
user32.RegisterClassW.argtypes = [ctypes.c_void_p]
user32.SetWindowPos.restype = wintypes.BOOL
user32.SetWindowPos.argtypes = [HWND, HWND, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, UINT]
user32.GetMessageW.restype = wintypes.LONG
user32.GetMessageW.argtypes = [ctypes.c_void_p, HWND, UINT, UINT]
user32.TranslateMessage.argtypes = [ctypes.c_void_p]
user32.DispatchMessageW.restype = LRESULT
user32.DispatchMessageW.argtypes = [ctypes.c_void_p]
user32.DestroyWindow.argtypes = [HWND]
user32.DrawTextW.restype = ctypes.c_int
user32.DrawTextW.argtypes = [wintypes.HDC, LPCWSTR, ctypes.c_int, ctypes.c_void_p, UINT]
user32.DrawIcon.argtypes = [wintypes.HDC, ctypes.c_int, ctypes.c_int, HANDLE]
user32.DrawIcon.restype = wintypes.BOOL
user32.DrawIconEx.argtypes = [wintypes.HDC, ctypes.c_int, ctypes.c_int, HANDLE,
                              ctypes.c_int, ctypes.c_int, UINT, UINT, ctypes.c_void_p, UINT]
user32.BeginPaint.restype = wintypes.HDC
user32.BeginPaint.argtypes = [HWND, ctypes.c_void_p]
user32.EndPaint.restype = wintypes.BOOL
user32.EndPaint.argtypes = [HWND, ctypes.c_void_p]
user32.GetClientRect.restype = wintypes.BOOL
user32.GetClientRect.argtypes = [HWND, ctypes.c_void_p]
gdi32.GetStockObject.restype = HANDLE
gdi32.GetStockObject.argtypes = [ctypes.c_int]
gdi32.CreatePen.restype = HANDLE
gdi32.CreatePen.argtypes = [ctypes.c_int, ctypes.c_int, wintypes.COLORREF]
gdi32.Polyline.argtypes = [wintypes.HDC, ctypes.c_void_p, ctypes.c_int]
gdi32.Polyline.restype = wintypes.BOOL
gdi32.MoveToEx.argtypes = [wintypes.HDC, ctypes.c_int, ctypes.c_int, ctypes.c_void_p]
gdi32.MoveToEx.restype = wintypes.BOOL
gdi32.LineTo.argtypes = [wintypes.HDC, ctypes.c_int, ctypes.c_int]
gdi32.LineTo.restype = wintypes.BOOL
gdi32.CreateSolidBrush.restype = wintypes.HBRUSH
gdi32.CreateSolidBrush.argtypes = [wintypes.COLORREF]
gdi32.SelectObject.argtypes = [wintypes.HDC, HANDLE]
gdi32.SelectObject.restype = HANDLE
gdi32.DeleteObject.argtypes = [HANDLE]
gdi32.RoundRect.argtypes = [wintypes.HDC, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                            ctypes.c_int, ctypes.c_int]
gdi32.RoundRect.restype = wintypes.BOOL
user32.FillRect.argtypes = [wintypes.HDC, ctypes.c_void_p, HANDLE]
user32.FillRect.restype = ctypes.c_int
gdi32.SetTextColor.argtypes = [wintypes.HDC, wintypes.COLORREF]
gdi32.SetTextColor.restype = wintypes.COLORREF
gdi32.SetBkColor.argtypes = [wintypes.HDC, wintypes.COLORREF]
gdi32.SetBkColor.restype = wintypes.COLORREF
gdi32.SetBkMode.argtypes = [wintypes.HDC, ctypes.c_int]
gdi32.SetBkMode.restype = ctypes.c_int
gdi32.CreateFontW.restype = HANDLE
kernel32.GetModuleHandleW.restype = HINSTANCE
kernel32.GetModuleHandleW.argtypes = [LPCWSTR]


class POINT(ctypes.Structure):
    _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]


class RECT(ctypes.Structure):
    _fields_ = [("left", ctypes.c_long), ("top", ctypes.c_long),
                ("right", ctypes.c_long), ("bottom", ctypes.c_long)]


class DRAWITEMSTRUCT(ctypes.Structure):
    _fields_ = [("CtlType", UINT), ("CtlID", UINT), ("itemID", UINT),
                ("itemAction", UINT), ("itemState", UINT), ("hwndItem", HWND),
                ("hDC", wintypes.HDC), ("rcItem", RECT), ("itemData", ctypes.c_size_t)]


class PAINTSTRUCT(ctypes.Structure):
    _fields_ = [("hdc", wintypes.HDC), ("fErase", wintypes.BOOL), ("rcPaint", RECT),
                ("fRestore", wintypes.BOOL), ("fIncUpdate", wintypes.BOOL),
                ("rgbReserved", ctypes.c_byte * 32)]


class MSG(ctypes.Structure):
    _fields_ = [("hwnd", HWND), ("message", UINT), ("wParam", WPARAM),
                ("lParam", LPARAM), ("time", DWORD), ("pt", POINT)]


class WNDCLASSW(ctypes.Structure):
    _fields_ = [("style", UINT), ("lpfnWndProc", WNDPROC), ("cbClsExtra", ctypes.c_int),
                ("cbWndExtra", ctypes.c_int), ("hInstance", HINSTANCE), ("hIcon", HANDLE),
                ("hCursor", HCURSOR), ("hbrBackground", wintypes.HBRUSH),
                ("lpszMenuName", LPCWSTR), ("lpszClassName", LPCWSTR)]


def rgb(r, g, b):
    return r | (g << 8) | (b << 16)


PALETTE = {
    "window": rgb(247, 250, 253),
    "header_top": rgb(231, 241, 250),
    "header_bottom": rgb(211, 230, 246),
    "line": rgb(169, 200, 228),
    "gold": rgb(198, 178, 132),
    "wave": rgb(203, 224, 241),
    "text": rgb(31, 58, 95),
    "muted": rgb(78, 112, 145),
    "accent": rgb(47, 111, 168),
    "accent_dark": rgb(31, 92, 145),
    "accent_light": rgb(222, 237, 250),
    "white": rgb(255, 255, 255),
}


def send(hwnd, msg, wp=0, lp=0):
    return user32.SendMessageW(hwnd, msg, WPARAM(wp), LPARAM(lp))


def set_text(hwnd, text):
    user32.SetWindowTextW(hwnd, str(text))


def get_text(hwnd):
    buf = ctypes.create_unicode_buffer(2048)
    user32.GetWindowTextW(hwnd, buf, 2048)
    return buf.value


# ---------- 安装核心逻辑 ----------
def payload_dir():
    base = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))
    p = os.path.join(base, "payload")
    if not os.path.isdir(p):
        p = os.path.join(base, "_payload")
    return p


def default_install_dir():
    local = os.environ.get("LOCALAPPDATA") or os.path.join(os.path.expanduser("~"), "AppData", "Local")
    return os.path.join(local, APP_ID)


def safe_install_dir(target):
    """桌面/文档/下载/盘符根目录容易被系统保护或占用，统一拉回默认安装位置。"""
    try:
        p = os.path.abspath(os.path.expanduser(os.path.expandvars(target or "")))
    except Exception:
        return default_install_dir()
    if not p:
        return default_install_dir()
    local = os.path.abspath(os.environ.get("LOCALAPPDATA")
                            or os.path.join(os.path.expanduser("~"), "AppData", "Local"))
    low = p.rstrip("\\/").lower()
    if low.startswith(local.rstrip("\\/").lower() + os.sep):
        return p                      # AppData 之内（含默认位置）允许
    blocked = [os.path.abspath(os.path.expanduser("~")),
               os.path.abspath(os.path.splitdrive(p)[0] + os.sep)]
    for name in ("Desktop", "Personal", "MyDocuments", "Documents", "Downloads"):
        try:
            d = shell_folder(name)
        except Exception:
            d = ""
        if d:
            blocked.append(os.path.abspath(d))
    for d in blocked:
        dl = d.rstrip("\\/").lower()
        if low == dl or low.startswith(dl + os.sep):
            return default_install_dir()
    return p


def parse_args():
    target = None
    silent = False
    no_start = False
    args = sys.argv[1:]
    for i, a in enumerate(args):
        if a == "--dir" and i + 1 < len(args):
            target = args[i + 1]
        elif a == "--silent":
            silent = True
        elif a == "--no-start":
            no_start = True
    return safe_install_dir(target), silent, no_start


def ps(command, timeout=45):
    exe = r"C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe"
    if not os.path.exists(exe):
        exe = "powershell"
    try:
        return subprocess.run(
            [exe, "-NoProfile", "-Command", command],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=True, errors="replace", timeout=timeout,
            creationflags=0x08000000,   # CREATE_NO_WINDOW：不弹黑色控制台
        ).stdout.strip()
    except Exception:
        return ""


def q(s):
    return "'" + str(s).replace("'", "''") + "'"


def shell_folder(name):
    return ps("[Environment]::GetFolderPath('%s')" % name)


def choose_folder(initial):
    cmd = ("$sh=New-Object -ComObject Shell.Application; "
           "$f=$sh.BrowseForFolder(0,'选择安装文件夹',0,%s); "
           "if($f){$f.Self.Path}" % q(initial or os.path.expanduser("~")))
    return ps(cmd, timeout=180)


def stop_existing():
    """结束旧进程并等待其真正退出。

    关键：Windows 上进程被 Stop-Process 后，其加载的 DLL 不会立刻解除映射。
    若立即覆盖 SeaWaveLyrics.exe / _internal\\*.dll，会报 WinError 1224
    「请求的操作无法在使用用户映射区域打开的文件上执行」。
    因此杀完后必须轮询确认进程消失，再给系统一点时间释放文件映射。
    """
    cmd = (
        "$ErrorActionPreference='SilentlyContinue'; "
        "Get-CimInstance Win32_Process | Where-Object { "
        "($_.Name -eq 'pythonw.exe' -and $_.CommandLine -match '歌词实时联动.py|音乐播放器.py|统一监测.pyw') "
        "-or ($_.Name -eq '" + HOST_EXE + "') "
        "} | ForEach-Object { Stop-Process -Id $_.ProcessId -Force }"
    )
    ps(cmd)
    # 轮询等待进程真正退出（最多约 8 秒），确保 DLL 映射被释放
    for _ in range(16):
        check = (
            "@(Get-Process -Name '" + os.path.splitext(HOST_EXE)[0] +
            "' -ErrorAction SilentlyContinue).Count"
        )
        try:
            if (ps(check, timeout=10).strip() or "0") == "0":
                break
        except Exception:
            break
        time.sleep(0.5)
    time.sleep(0.8)  # 再留一点时间给内核解除文件映射


def wait_uninstall_cleanup():
    """若上一次卸载的后台清理还在跑，等它结束再装，避免边删边复制装出残缺目录。"""
    tmp = os.environ.get("TEMP", r"C:\Windows\Temp")
    marker = os.path.join(tmp, "seawave_cleanup_running")
    try:
        if not os.path.exists(marker):
            return
        if time.time() - os.path.getmtime(marker) > 60:   # 陈旧标记，直接清掉
            os.remove(marker)
            return
    except Exception:
        return
    for _ in range(120):                                  # 最多等 30 秒
        if not os.path.exists(marker):
            return
        time.sleep(0.25)
    try:
        os.remove(marker)
    except Exception:
        pass


def copy_payload(target, progress=None):
    src = payload_dir()
    if not os.path.isdir(src):
        raise RuntimeError("安装载荷缺失，请重新下载安装包")
    had_covers = os.path.isdir(os.path.join(target, "_covers"))
    os.makedirs(target, exist_ok=True)
    for stale in ("_control.json", "_player_control.json",
                  "_lyric.pid", "_player.pid", "_qq_link.json"):
        try:
            p = os.path.join(target, stale)
            if os.path.exists(p):
                os.remove(p)
        except Exception:
            pass
    files = []
    for root, dirs, names in os.walk(src):
        rel = os.path.relpath(root, src)
        for f in names:
            files.append((root, rel, f))
    total = sum(os.path.getsize(os.path.join(r, f)) for r, _, f in files) or 1
    done = 0
    for index, (root, rel, f) in enumerate(files):
        dst_dir = target if rel == "." else os.path.join(target, rel)
        os.makedirs(dst_dir, exist_ok=True)
        dst = os.path.join(dst_dir, f)
        if rel == "_covers" and had_covers:
            continue
        if rel == "." and f in PRESERVE and os.path.exists(dst):
            done += os.path.getsize(os.path.join(root, f))
            continue
        src_file = os.path.join(root, f)
        last_exc = None
        for attempt in range(6):
            try:
                shutil.copy2(src_file, dst)
                last_exc = None
                break
            except (PermissionError, OSError) as exc:
                # WinError 1224：文件仍被映射/占用；5：拒绝访问。都先等一下再重试。
                last_exc = exc
                try:
                    if os.path.exists(dst):
                        os.chmod(dst, 0o666)
                except Exception:
                    pass
                time.sleep(0.5 * (attempt + 1))
        if last_exc is not None:
            raise RuntimeError(
                "无法写入文件：%s\n\n"
                "该文件可能仍被旧程序或安全软件占用。请确保已关闭歌词程序后重试；"
                "若反复失败，可重启电脑后再安装。\n"
                "（原始错误：%s）" % (dst, last_exc)
            ) from last_exc
        done += os.path.getsize(os.path.join(root, f))
        if progress and index % 12 == 0:
            progress(min(99, int(done * 100 / total)), "正在复制文件 %d / %d" % (index + 1, len(files)))
    # v1.84：升级时清掉上一版留在 _internal 里、这一版载荷已不再提供的旧运行库
    # （覆盖复制不会删旧文件：v1.84 宿主已排除 PyQt5，但老用户目录里还留着上一版约 80MB 的 PyQt5）
    src_int = os.path.join(src, "_internal")
    dst_int = os.path.join(target, "_internal")
    if os.path.isdir(src_int) and os.path.isdir(dst_int):
        keep = set()
        for r0, _d0, n0 in os.walk(src_int):
            for f0 in n0:
                keep.add(os.path.relpath(os.path.join(r0, f0), src_int).lower())
        for r0, _d0, n0 in os.walk(dst_int, topdown=False):
            for f0 in n0:
                rel0 = os.path.relpath(os.path.join(r0, f0), dst_int)
                if rel0.lower() not in keep:
                    try:
                        os.remove(os.path.join(r0, f0))
                    except Exception:
                        pass
            if r0 != dst_int:
                try:
                    if not os.listdir(r0):
                        os.rmdir(r0)
                except Exception:
                    pass
    # 关键文件校验：杀毒软件误删 _socket.pyd 等 DLL 时，程序会直接启动失败
    critical = [HOST_EXE, "node.exe",
                os.path.join("_internal", "_socket.pyd"),
                os.path.join("_internal", "python313.dll"),
                os.path.join("_internal", "VCRUNTIME140.dll")]
    missing = [r for r in critical
               if not os.path.isfile(os.path.join(target, r))
               or os.path.getsize(os.path.join(target, r)) == 0]
    if missing:
        for r in list(missing):
            try:
                shutil.copy2(os.path.join(src, r), os.path.join(target, r))
            except Exception:
                pass
        missing = [r for r in critical
                   if not os.path.isfile(os.path.join(target, r))
                   or os.path.getsize(os.path.join(target, r)) == 0]
    if missing:
        raise RuntimeError(
            "关键文件缺失或被安全软件删除：%s\n\n"
            "请把安装目录加入杀毒软件白名单（或暂时关闭实时防护），"
            "删除安装目录后重新运行安装包。" % "、".join(missing)
        )
    if progress:
        progress(99, "文件复制完成")


def make_shortcuts(target, exe_path, opts):
    folders = []
    desktop = shell_folder("Desktop")
    startup = shell_folder("Startup")
    programs = shell_folder("Programs")
    if opts.get("desktop", True) and desktop:
        folders.append(desktop)
    if opts.get("startup", True) and startup:
        folders.append(startup)
    if opts.get("startmenu", True) and programs:
        menu = os.path.join(programs, APP)
        try:
            os.makedirs(menu, exist_ok=True)
        except Exception:
            pass
        folders.append(menu)
        # v1.84：旧版本还在开始菜单「所有应用」里各留了一个「波浪歌词 vX.XX」文件夹（以前只删 .lnk 没删文件夹）
        for old in OLD_APPS:
            stale_dir = os.path.join(programs, old)
            if os.path.isdir(stale_dir):
                shutil.rmtree(stale_dir, ignore_errors=True)
    # 桌面/开始菜单：用户主动双击，给可见反馈（打开控制台）；开机自启保持静默。
    for folder in folders:
        if not os.path.isdir(folder):
            continue
        for old in OLD_APPS:
            for ext in (".lnk", ".vbs"):
                stale = os.path.join(folder, old + ext)
                if os.path.exists(stale):
                    try:
                        os.remove(stale)
                    except Exception:
                        pass
        link = os.path.join(folder, APP + ".lnk")
        icon = os.path.join(target, "app_icon.ico")
        if not os.path.exists(icon):
            icon = exe_path + ",0"
        # startup 目录无参数=静默；其它目录传 desktop=打开控制台
        args = "" if folder == startup else "desktop"
        cmd = (
            "$s=(New-Object -ComObject WScript.Shell).CreateShortcut(%s); "
            "$s.TargetPath=%s; $s.Arguments=%s; $s.WorkingDirectory=%s; $s.IconLocation=%s; "
            "$s.Description=%s; $s.Save()" % (
                q(link), q(exe_path), q(args), q(target), q(icon), q(APP + " · 桌面歌词与播放器")
            )
        )
        ps(cmd)
    # 开始菜单卸载入口：用户可在“所有应用”里直接卸载
    if opts.get("startmenu", True) and programs:
        menu = os.path.join(programs, APP)
        if os.path.isdir(menu):
            link = os.path.join(menu, "卸载 " + APP + ".lnk")
            cmd = (
                "$s=(New-Object -ComObject WScript.Shell).CreateShortcut(%s); "
                "$s.TargetPath='powershell.exe'; $s.Arguments=%s; "
                "$s.WorkingDirectory=%s; $s.IconLocation=%s; $s.Description=%s; $s.Save()" % (
                    q(link),
                    q('-NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File "%s"'
                      % os.path.join(target, "uninstall.ps1")),
                    q(target), q(exe_path + ",0"), q("卸载 " + APP)
                )
            )
            ps(cmd)


def write_uninstaller(target, exe_path):
    script = os.path.join(target, "uninstall.ps1")
    content = r'''$ErrorActionPreference = 'SilentlyContinue'
# 由独立 detached 进程执行卸载（见统一监测.pyw），此脚本不再担心杀掉发起者线程。
Get-Process -Name "SeaWaveLyrics" -ErrorAction SilentlyContinue | Stop-Process -Force
Start-Sleep -Milliseconds 800
$base = Split-Path -Parent $MyInvocation.MyCommand.Path
$desktop = [Environment]::GetFolderPath('Desktop')
$startup = [Environment]::GetFolderPath('Startup')
$programs = [Environment]::GetFolderPath('Programs')
$name = '波浪歌词 v1.84'
foreach ($old in @('浪里个浪歌词','海浪歌词')) {
  Remove-Item -Path (Join-Path $desktop ($old + '.lnk')) -Force
  Remove-Item -Path (Join-Path $startup ($old + '.lnk')) -Force
}
foreach ($p in @($desktop, $startup, (Join-Path $programs $name))) {
  Remove-Item -Path (Join-Path $p ($name + '.lnk')) -Force
  Remove-Item -Path (Join-Path $p ('卸载 ' + $name + '.lnk')) -Force
  Remove-Item -Path (Join-Path $p ('海浪歌词.lnk')) -Force
}
# 按实际指向删除所有快捷方式：覆盖下划线版/改名版/任意手动重命名。
$linkDirs = @($desktop, $startup, (Join-Path $programs $name), (Join-Path $env:PUBLIC 'Desktop'))
foreach ($ld in $linkDirs) {
  if (-not (Test-Path $ld)) { continue }
  Get-ChildItem -LiteralPath $ld -Filter '*.lnk' -File -ErrorAction SilentlyContinue | ForEach-Object {
    $raw = [IO.File]::ReadAllBytes($_.FullName)
    $txt = [Text.Encoding]::Unicode.GetString($raw) + [Text.Encoding]::ASCII.GetString($raw)
    if ($txt -like '*SeaWaveLyrics*') { Remove-Item -LiteralPath $_.FullName -Force -ErrorAction SilentlyContinue }
  }
}
Remove-Item -Path (Join-Path $programs $name) -Recurse -Force
Remove-Item -Path 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\SeaWaveLyrics' -Recurse -Force
# 通知 Explorer 刷新图标缓存：让已删快捷方式的图标立即从桌面消失（否则要手动F5）
try {
  Add-Type -TypeDefinition 'using System;using System.Runtime.InteropServices;public class SWRefresh{[DllImport("shell32.dll")]public static extern void SHChangeNotify(int e,uint f,IntPtr a,IntPtr b);}'
  [SWRefresh]::SHChangeNotify(0x08000000,0,[IntPtr]::Zero,[IntPtr]::Zero)
} catch {}
if (-not (Test-Path (Join-Path $base 'SeaWaveLyrics.exe'))) { exit 0 }
# 用 robocopy 镜像空目录快速清空（比 rmdir 逐个删快很多），再由独立 cmd 延迟收尾，
# 避免删除正在执行的脚本自身导致中断。
$empty = Join-Path $env:TEMP 'seawave_empty_dir'
New-Item -ItemType Directory -Path $empty -Force | Out-Null
$cleanup = Join-Path $env:TEMP 'seawave_cleanup.cmd'
Set-Content -LiteralPath $cleanup -Encoding ASCII -Value @"
@echo off
ping 127.0.0.1 -n 3 >nul
robocopy "$empty" "$base" /MIR /NFL /NDL /NJH /NJS /NC /NS /NP >nul 2>&1
rmdir /S /Q "$base" >nul 2>&1
rmdir /S /Q "$empty" >nul 2>&1
del /F /Q "%~f0" >nul 2>&1
"@
Start-Process -FilePath 'cmd.exe' -ArgumentList '/c "' + $cleanup + '"' -WindowStyle Hidden
'''
    with open(script, "w", encoding="utf-8-sig") as f:
        f.write(content)
    bat = os.path.join(target, "uninstall.bat")
    with open(bat, "w", encoding="utf-8") as f:
        # 双击 bat 会先弹一个 cmd 黑窗：用 start 立即最小化并退出自身，
        # 再由隐藏的 PowerShell 执行真正卸载，把黑框时间压到几乎不可见。
        f.write('@echo off\n'
                'start "" /min powershell.exe -NoProfile -ExecutionPolicy Bypass '
                '-WindowStyle Hidden -File "%~dp0uninstall.ps1"\n'
                'exit\n')
    # 控制面板 / 开始菜单卸载统一走隐藏 PowerShell，不经 bat、不弹黑框
    uninstall_cmd = ('powershell.exe -NoProfile -ExecutionPolicy Bypass '
                     '-WindowStyle Hidden -File "%s"' % script)
    cmd = (
        "New-Item -Path %s -Force | Out-Null; "
        "Set-ItemProperty -Path %s -Name DisplayName -Value %s; "
        "Set-ItemProperty -Path %s -Name DisplayVersion -Value '1.84'; "
        "Set-ItemProperty -Path %s -Name Publisher -Value %s; "
        "Set-ItemProperty -Path %s -Name DisplayIcon -Value %s; "
        "Set-ItemProperty -Path %s -Name UninstallString -Value %s; "
        "Set-ItemProperty -Path %s -Name NoModify -Value 1; "
        "Set-ItemProperty -Path %s -Name NoRepair -Value 1" % (
            q(UNINSTALL_KEY),
            q(UNINSTALL_KEY), q(APP),
            q(UNINSTALL_KEY),
            q(UNINSTALL_KEY), q("波浪歌词"),
            q(UNINSTALL_KEY), q(exe_path + ",0"),
            q(UNINSTALL_KEY), q(uninstall_cmd),
            q(UNINSTALL_KEY),
            q(UNINSTALL_KEY),
        )
    )
    ps(cmd)


def start_app(target, exe_path):
    try:
        subprocess.Popen(
            [exe_path], cwd=target,
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL, creationflags=DETACHED, close_fds=True,
        )
    except Exception:
        pass


def run_install(target, opts, progress=None):
    def say(pct, text):
        if progress:
            progress(pct, text)
    say(1, "正在准备安装...")
    target = safe_install_dir(target)
    try:
        os.makedirs(target, exist_ok=True)
        probe = os.path.join(target, "__write_test__.tmp")
        with open(probe, "w") as f:
            f.write("ok")
        os.remove(probe)
    except Exception:
        target = default_install_dir()
        say(3, "安装位置不可写，已自动改用默认位置")
        os.makedirs(target, exist_ok=True)
    wait_uninstall_cleanup()
    stop_existing()
    time.sleep(0.6)
    copy_payload(target, lambda p, t: say(5 + int(p * 0.72), t))
    exe_path = os.path.join(target, HOST_EXE)
    say(80, "正在写入安装信息...")
    # v1.84：安装器自己写 version.txt（以前要手工补写）；顺手清掉上一版的窗口诊断日志（_webview 保留：皮肤/手账三态偏好存在里面）
    try:
        with open(os.path.join(target, "version.txt"), "w", encoding="utf-8") as f:
            f.write(APP.rsplit("v", 1)[-1] + "\n")
    except Exception:
        pass
    for _stale_log in ("_console_win.log", "_console_win.log.1"):
        try:
            _lp = os.path.join(target, _stale_log)
            if os.path.exists(_lp):
                os.remove(_lp)
        except Exception:
            pass
    with open(os.path.join(target, "install_info.json"), "w", encoding="utf-8") as f:
        json.dump({"app": APP, "dir": target, "exe": exe_path}, f, ensure_ascii=False, indent=2)
    say(86, "正在创建快捷方式...")
    make_shortcuts(target, exe_path, opts)
    say(93, "正在注册卸载信息...")
    write_uninstaller(target, exe_path)
    if opts.get("autostart", True):
        say(97, "正在启动程序...")
        start_app(target, exe_path)
    say(100, "安装完成")


def message(text, flags=MB_OK | MB_ICONINFORMATION):
    try:
        user32.MessageBoxW(0, str(text), APP + " 安装", flags)
    except Exception:
        pass


# ---------- 原生安装向导 ----------
def make_font(height, bold=False, face="Microsoft YaHei UI"):
    weight = 700 if bold else 400
    return gdi32.CreateFontW(-height, 0, 0, 0, weight, 0, 0, 0, 1, 0, 0, 0, 0x10, face)


class Wizard:
    PAGE_WELCOME, PAGE_OPTIONS, PAGE_READY, PAGE_PROGRESS, PAGE_FINISH = range(5)

    def __init__(self, target):
        self.target = target
        self.hwnd = None
        self.ids = {}
        self.pages = {i: [] for i in range(5)}
        self.busy = False
        self.error = None
        self.status = ""
        self.hinst = kernel32.GetModuleHandleW(None)
        self.icon = 0
        icon_path = os.path.join(payload_dir(), "app_icon.ico")
        if os.path.exists(icon_path):
            self.icon = user32.LoadImageW(None, icon_path, 1, 48, 48, 0x10)
        self.font = make_font(14)
        self.font_title = make_font(19, True)
        self.font_small = make_font(12)
        self.bg_brush = gdi32.CreateSolidBrush(PALETTE["window"])
        self.white_brush = gdi32.CreateSolidBrush(PALETTE["white"])
        self.primary_brush = gdi32.CreateSolidBrush(PALETTE["accent_dark"])
        self.secondary_brush = gdi32.CreateSolidBrush(PALETTE["white"])
        self.line_brush = gdi32.CreateSolidBrush(PALETTE["line"])
        self.gold_brush = gdi32.CreateSolidBrush(PALETTE["gold"])
        top, bottom = PALETTE["header_top"], PALETTE["header_bottom"]
        self.header_brushes = []
        for y in range(86):
            t = y / 85.0
            channels = [
                int((top >> n & 0xFF) * (1 - t) + (bottom >> n & 0xFF) * t)
                for n in (0, 8, 16)
            ]
            self.header_brushes.append(gdi32.CreateSolidBrush(rgb(*channels)))
        self.build()

    def add(self, cls, text, x, y, w, h, cid, style=WS_CHILD | WS_VISIBLE, page=None):
        hwnd = user32.CreateWindowExW(0, cls, text, style, x, y, w, h,
                                      self.hwnd, HANDLE(cid), self.hinst, None)
        if not hwnd:
            return None
        f = self.font_title if cid == 100 else (self.font_small if cid in (102, 112, 131) else self.font)
        send(hwnd, WM_SETFONT, f or 0, 1)
        self.ids[cid] = hwnd
        if page is not None:
            self.pages[page].append(hwnd)
        return hwnd

    def build(self):
        wc = WNDCLASSW()
        wc.style = 0
        self.wndproc_cb = WNDPROC(self.wndproc)  # 必须持有引用，否则回调被回收
        wc.lpfnWndProc = self.wndproc_cb
        wc.cbClsExtra = 0
        wc.cbWndExtra = 0
        wc.hInstance = self.hinst
        wc.hIcon = self.icon
        wc.hCursor = user32.LoadCursorW(None, ctypes.c_void_p(32512))
        wc.hbrBackground = wintypes.HBRUSH(6)
        wc.lpszMenuName = None
        wc.lpszClassName = "SeaWaveInstaller"
        user32.RegisterClassW(ctypes.byref(wc))
        self.hwnd = user32.CreateWindowExW(0, "SeaWaveInstaller", APP + " 安装向导",
                                           WS_OVERLAPPEDWINDOW, 0, 0, 736, 600,
                                           None, None, self.hinst, None)
        if not self.hwnd:
            raise RuntimeError("无法创建安装窗口")
        w, h = 736, 600
        x = (user32.GetSystemMetrics(0) - w) // 2
        y = (user32.GetSystemMetrics(1) - h) // 2
        user32.SetWindowPos(self.hwnd, None, x, y, w, h, 0x0004)

        # 顶部标题栏与图标在 WM_PAINT 中绘制，便于做淡雅蓝色渐变背景

        # 欢迎页
        self.add("Static", "欢迎安装 " + APP, 48, 108, 620, 30, 110, page=0)
        self.add("Static", "所有组件已经打包完毕，按提示完成安装即可。", 48, 140, 620, 24, 111, page=0)
        features = (
            "•  QQ 音乐当前歌曲实时歌词，逐字高亮\n"
            "•  透明桌面播放器：旋转唱片 / 专辑封面 / 实时频谱\n"
            "•  统一监测守护：自动恢复、状态面板\n"
            "•  Wallpaper Engine 海浪动态壁纸工程（seawave）\n"
            "•  多款热门字体与配色，Ctrl + Shift + S 随时切换\n"
            "•  桌面图标与开机自启可选，不弹控制台"
        )
        self.add("Static", features, 70, 185, 590, 190, 112, page=0)

        # 选项页
        self.add("Static", "选择安装位置", 48, 100, 620, 26, 120, page=1)
        self.add("Edit", self.target, 48, 132, 540, 26, 121,
                 WS_CHILD | WS_VISIBLE | WS_BORDER | WS_TABSTOP | ES_AUTOHSCROLL, page=1)
        self.add("Button", "浏览...", 600, 131, 88, 28, 122,
                 WS_CHILD | WS_VISIBLE | WS_TABSTOP | BS_PUSHBUTTON, page=1)
        self.add("Static", "建议保持默认位置；更新安装会保留你的字体 / 配色 / 位置设置。",
                 48, 165, 620, 22, 123, page=1)
        self.add("Static", "选择附加选项", 48, 202, 620, 26, 124, page=1)
        checks = [
            (125, "创建桌面快捷方式"),
            (126, "添加到开始菜单"),
            (127, "开机自动启动（推荐）"),
            (128, "安装完成后立即运行"),
        ]
        for cid, text in checks:
            self.add("Button", text, 60, 238 + (cid - 125) * 34, 560, 24, cid,
                     WS_CHILD | WS_VISIBLE | WS_TABSTOP | BS_AUTOCHECKBOX, page=1)
            send(self.ids[cid], BM_GETCHECK + 1, 1, 0)  # BM_SETCHECK=0x00F1

        # 准备页
        self.add("Static", "准备安装", 48, 100, 620, 26, 130, page=2)
        self.add("Static", "", 48, 135, 640, 220, 131,
                 WS_CHILD | WS_VISIBLE | WS_BORDER, page=2)
        self.add("Static", "点击“安装”开始。安装过程无需联网，也不会修改系统目录。",
                 48, 368, 620, 22, 132, page=2)

        # 进度页
        self.add("Static", "正在安装，请稍候...", 48, 110, 620, 30, 140, page=3)
        self.bar = None
        try:
            self.bar = user32.CreateWindowExW(0, "msctls_progress32", "", WS_CHILD | WS_VISIBLE,
                                              48, 155, 640, 26, self.hwnd, HANDLE(141), self.hinst, None)
        except Exception:
            self.bar = None
        if self.bar:
            self.ids[141] = self.bar
            self.pages[3].append(self.bar)
            send(self.bar, PBM_SETRANGE, 0, 100)
            send(self.bar, PBM_SETPOS, 0, 0)
            send(self.bar, 0x0409, 0, PALETTE["accent"])  # PBM_SETBARCOLOR
            send(self.bar, 0x2001, 0, PALETTE["window"])  # CCM_SETBKCOLOR
        self.add("Static", "正在准备...", 48, 198, 620, 24, 142, page=3)

        # 完成页
        self.add("Static", "✓", 46, 100, 40, 44, 150, page=4)
        self.add("Static", APP + " 安装完成", 92, 108, 560, 30, 151, page=4)
        self.add("Static", "程序已启动，歌词与播放器直接进入状态，不会弹出控制台。",
                 48, 158, 620, 24, 152, page=4)
        done_text = (
            "Ctrl + Shift + S  打开歌词设置（字体 / 配色 / 字号 / 位置）\n"
            "Ctrl + Shift + Q  退出歌词     Ctrl + Shift + P  退出播放器\n"
            "监测面板：浏览器打开 http://127.0.0.1:18765\n"
            "壁纸工程：安装目录 seawave 文件夹，可导入 Wallpaper Engine"
        )
        self.add("Static", done_text, 48, 200, 640, 150, 153,
                 WS_CHILD | WS_VISIBLE | WS_BORDER, page=4)
        self.add("Button", "打开安装目录", 48, 370, 130, 30, 154,
                 WS_CHILD | WS_VISIBLE | WS_TABSTOP | BS_PUSHBUTTON, page=4)
        self.add("Button", "立即运行", 192, 370, 110, 30, 155,
                 WS_CHILD | WS_VISIBLE | WS_TABSTOP | BS_PUSHBUTTON, page=4)

        # 底部按钮
        self.add("Button", "取消", 430, 400, 88, 30, 903,
                 WS_CHILD | WS_VISIBLE | WS_TABSTOP | BS_PUSHBUTTON)
        self.add("Button", "上一步", 530, 400, 88, 30, 901,
                 WS_CHILD | WS_VISIBLE | WS_TABSTOP | BS_PUSHBUTTON)
        self.add("Button", "下一步", 630, 400, 88, 30, 902,
                 WS_CHILD | WS_VISIBLE | WS_TABSTOP | BS_DEFPUSHBUTTON)

        self.page = 0
        self.show(0)
        # 关键修复：主窗口 CreateWindowExW 没带 WS_VISIBLE，必须显式 ShowWindow。
        # 否则安装器进程正常启动、消息循环也正常跑，但屏幕上根本看不到窗口，
        # 表现就是"双击安装包没反应"（实测一次留下 9 个隐藏的安装器进程）。
        user32.ShowWindow(self.hwnd, SW_SHOW)
        try:
            user32.SetForegroundWindow(self.hwnd)
        except Exception:
            pass

    def paint_header(self, hwnd):
        ps = PAINTSTRUCT()
        hdc = user32.BeginPaint(hwnd, ctypes.byref(ps))
        rc = RECT()
        user32.GetClientRect(hwnd, ctypes.byref(rc))
        for y, brush in enumerate(self.header_brushes):
            row = RECT(0, y, rc.right, y + 1)
            user32.FillRect(hdc, ctypes.byref(row), brush)
        line = RECT(0, 86, rc.right, 87)
        user32.FillRect(hdc, ctypes.byref(line), self.gold_brush)
        line2 = RECT(0, 87, rc.right, 88)
        user32.FillRect(hdc, ctypes.byref(line2), self.line_brush)
        wave_pen = gdi32.CreatePen(0, 1, PALETTE["wave"])
        old_pen = gdi32.SelectObject(hdc, wave_pen)
        for k in range(3):
            pts = (POINT * 26)()
            for i in range(26):
                x = 430 + i * 12
                y = 58 + k * 9 + int(5 * math.sin(i * 0.55 + k * 1.1))
                pts[i] = POINT(x, y)
            gdi32.Polyline(hdc, ctypes.cast(pts, ctypes.c_void_p), 26)
        gdi32.SelectObject(hdc, old_pen)
        gdi32.DeleteObject(wave_pen)
        if self.icon:
            user32.DrawIcon(hdc, 24, 14, self.icon)
        old_font = gdi32.SelectObject(hdc, self.font_title)
        gdi32.SetTextColor(hdc, PALETTE["text"])
        gdi32.SetBkMode(hdc, 1)
        title_rect = RECT(88, 14, 620, 48)
        user32.DrawTextW(hdc, APP + " 安装向导", -1, ctypes.byref(title_rect),
                         DT_SINGLELINE | DT_VCENTER)
        gdi32.SelectObject(hdc, self.font_small)
        gdi32.SetTextColor(hdc, PALETTE["muted"])
        sub_rect = RECT(90, 50, 640, 78)
        user32.DrawTextW(hdc, "桌面歌词 · 透明播放器 · 动态壁纸 · 全部整合在一个安装程序中",
                         -1, ctypes.byref(sub_rect), DT_SINGLELINE | DT_VCENTER)
        gdi32.SelectObject(hdc, old_font)
        user32.EndPaint(hwnd, ctypes.byref(ps))

    def draw_button(self, di):
        hdc = di.hDC
        rc = RECT()
        user32.GetClientRect(di.hwndItem, ctypes.byref(rc))  # 用真实客户区，避开 DPI 缩放导致的 rcItem 偏差
        disabled = bool(di.itemState & ODS_DISABLED)
        hot = bool(di.itemState & ODS_HOTLIGHT)
        primary = di.CtlID == 902
        if disabled:
            fill, border, color = rgb(226, 233, 240), rgb(198, 210, 222), rgb(140, 153, 166)
        elif primary:
            fill = PALETTE["accent"] if hot else PALETTE["accent_dark"]
            border, color = PALETTE["accent_dark"], PALETTE["white"]
        else:
            fill = PALETTE["accent_light"] if hot else PALETTE["white"]
            border, color = PALETTE["line"], PALETTE["text"]
        fill_brush = gdi32.CreateSolidBrush(fill)
        old_brush = gdi32.SelectObject(hdc, fill_brush)
        gdi32.RoundRect(hdc, rc.left, rc.top, rc.right, rc.bottom, 12, 12)
        gdi32.SelectObject(hdc, old_brush)
        gdi32.DeleteObject(fill_brush)
        pen = gdi32.CreatePen(0, 1, border)
        null_brush = gdi32.GetStockObject(5)
        old_pen = gdi32.SelectObject(hdc, pen)
        old_brush = gdi32.SelectObject(hdc, null_brush)
        gdi32.RoundRect(hdc, rc.left, rc.top, rc.right, rc.bottom, 12, 12)
        gdi32.SelectObject(hdc, old_pen)
        gdi32.SelectObject(hdc, old_brush)
        gdi32.DeleteObject(pen)
        hl = gdi32.CreatePen(0, 1, rgb(255, 255, 255) if primary else rgb(240, 248, 255))
        old_pen = gdi32.SelectObject(hdc, hl)
        gdi32.MoveToEx(hdc, rc.left + 4, rc.top + 2, None)
        gdi32.LineTo(hdc, rc.right - 4, rc.top + 2)
        gdi32.SelectObject(hdc, old_pen)
        gdi32.DeleteObject(hl)
        buf = ctypes.create_unicode_buffer(256)
        user32.GetWindowTextW(di.hwndItem, buf, 256)
        old_font = gdi32.SelectObject(hdc, self.font)
        gdi32.SetBkMode(hdc, 1)
        gdi32.SetTextColor(hdc, color)
        user32.DrawTextW(hdc, buf.value, -1, ctypes.byref(rc), DT_CENTER | DT_VCENTER | DT_SINGLELINE)
        gdi32.SelectObject(hdc, old_font)

    def wndproc(self, hwnd, msg, wp, lp):
        if msg == WM_PAINT:
            self.paint_header(hwnd)
            return 0
        if msg in (WM_CTLCOLORSTATIC, WM_CTLCOLORBTN):
            gdi32.SetBkMode(wintypes.HDC(wp), 1)
            gdi32.SetTextColor(wintypes.HDC(wp), PALETTE["text"])
            return ctypes.cast(self.bg_brush, ctypes.c_void_p).value or 0
        if msg == WM_CTLCOLOREDIT:
            gdi32.SetBkColor(wintypes.HDC(wp), PALETTE["white"])
            gdi32.SetTextColor(wintypes.HDC(wp), PALETTE["text"])
            return ctypes.cast(self.white_brush, ctypes.c_void_p).value or 0
        if msg == WM_DRAWITEM:
            di = ctypes.cast(lp, ctypes.POINTER(DRAWITEMSTRUCT)).contents
            if di.CtlType == ODT_BUTTON:
                self.draw_button(di)
            return 0
        if msg == WM_COMMAND:
            cid = int(wp) & 0xFFFF
            self.command(cid)
            return 0
        if msg == WM_APP_PROGRESS:
            pct = int(wp)
            if self.bar:
                send(self.bar, PBM_SETPOS, pct, 0)
            set_text(self.ids[142], "%s  (%d%%)" % (self.status, pct))
            return 0
        if msg == WM_APP_DONE:
            self.busy = False
            self.enable_nav(True)
            set_text(self.ids[902], "完成")
            self.show(4)
            return 0
        if msg == WM_APP_FAIL:
            self.busy = False
            self.enable_nav(True)
            message(self.error or "未知错误", MB_ICONERROR)
            self.show(2)
            return 0
        if msg == WM_DESTROY:
            user32.PostQuitMessage(0)
            return 0
        if msg == WM_CLOSE:
            if self.busy:
                return 0
            user32.DestroyWindow(hwnd)
            return 0
        return user32.DefWindowProcW(hwnd, msg, wp, lp)

    def show(self, page):
        self.page = page
        for p, controls in self.pages.items():
            for h in controls:
                user32.ShowWindow(h, SW_SHOW if p == page else SW_HIDE)
        user32.EnableWindow(self.ids[901], 1 if page in (1, 2) else 0)
        if page == 2:
            set_text(self.ids[902], "安装")
            lines = [
                "安装位置：%s" % self.target,
                "桌面快捷方式：%s" % ("是" if self.checked(125) else "否"),
                "开始菜单：%s" % ("是" if self.checked(126) else "否"),
                "开机自动启动：%s" % ("是" if self.checked(127) else "否"),
                "安装完成后运行：%s" % ("是" if self.checked(128) else "否"),
                "",
                "包含：歌词层 / 播放器 / 监测守护 / 壁纸工程 / 字体 / QRC 环境 / 图标",
            ]
            set_text(self.ids[131], "\n".join(lines))
        elif page == 3:
            set_text(self.ids[902], "安装中...")
        elif page == 4:
            set_text(self.ids[902], "完成")
        else:
            set_text(self.ids[902], "下一步")

    def checked(self, cid):
        return send(self.ids[cid], BM_GETCHECK, 0, 0) == 1

    def enable_nav(self, enabled):
        for cid in (901, 902, 903):
            user32.EnableWindow(self.ids[cid], 1 if enabled else 0)

    def command(self, cid):
        if self.busy and cid not in (902, 903):
            return
        if cid == 903:  # 取消
            if not self.busy:
                user32.DestroyWindow(self.hwnd)
        elif cid == 901:  # 上一步
            if self.page > 0:
                self.show(self.page - 1)
        elif cid == 902:  # 下一步 / 安装 / 完成
            if self.page == 0:
                self.show(1)
            elif self.page == 1:
                target = get_text(self.ids[121]).strip()
                if not target:
                    message("请选择安装位置", MB_ICONERROR)
                    return
                picked = os.path.abspath(os.path.expanduser(target))
                normalized = safe_install_dir(picked)
                if normalized.lower() != picked.lower():
                    set_text(self.ids[121], normalized)
                    message("桌面 / 文档 / 下载等位置容易被系统保护，已自动改为默认安装位置：\n%s" % normalized,
                            MB_ICONINFORMATION)
                self.target = normalized
                self.show(2)
            elif self.page == 2:
                self.busy = True
                self.enable_nav(False)
                self.show(3)
                opts = {
                    "desktop": self.checked(125),
                    "startmenu": self.checked(126),
                    "startup": self.checked(127),
                    "autostart": self.checked(128),
                }
                threading.Thread(target=self.install_worker, args=(opts,), daemon=True).start()
            elif self.page == 4:
                user32.DestroyWindow(self.hwnd)
        elif cid == 122:  # 浏览
            picked = choose_folder(get_text(self.ids[121]))
            if picked:
                set_text(self.ids[121], picked)
        elif cid == 154:  # 打开安装目录
            try:
                os.startfile(self.target)
            except Exception:
                pass
        elif cid == 155:  # 立即运行
            start_app(self.target, os.path.join(self.target, HOST_EXE))

    def report(self, pct, text):
        self.status = text
        if self.hwnd:
            user32.PostMessageW(self.hwnd, WM_APP_PROGRESS, int(pct), 0)

    def install_worker(self, opts):
        try:
            run_install(self.target, opts, self.report)
            user32.PostMessageW(self.hwnd, WM_APP_DONE, 0, 0)
        except Exception as exc:
            if isinstance(exc, PermissionError):
                self.error = ("没有权限写入：%s\n\n请保持默认安装位置，或关闭 Windows 受控文件夹访问后重试。"
                              % getattr(exc, "filename", ""))
            else:
                self.error = str(exc)
            user32.PostMessageW(self.hwnd, WM_APP_FAIL, 0, 0)

    def run(self):
        msg = MSG()
        while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            user32.TranslateMessage(ctypes.byref(msg))
            user32.DispatchMessageW(ctypes.byref(msg))


def main():
    target, silent, no_start = parse_args()
    if silent:
        opts = {"desktop": True, "startup": True, "startmenu": True, "autostart": not no_start}
        try:
            run_install(target, opts)
        except Exception as e:
            message("安装失败：%s" % e, MB_ICONERROR)
        return
    Wizard(target).run()


if __name__ == "__main__":
    main()
