# -*- coding: utf-8 -*-
"""
动态壁纸程序 —— 让海浪循环视频成为真正的桌面动态壁纸
================================================
原理：把视频帧循环绘制到桌面底层 WorkerW 窗口（图标之下、壁纸之上）。
      用独立线程读取视频帧，通过 InvalidateRect + UpdateWindow 强制
      触发 WM_PAINT 重绘，解决子窗口绘制缓存问题。

退出：Ctrl + Shift + W
================================================
"""

import ctypes
from ctypes import wintypes as w
for _n in ("HICON", "HCURSOR", "HBRUSH", "HGDIOBJ", "HBITMAP", "HFONT", "HRGN", "HDC", "HINSTANCE", "HMENU", "HWND"):
    if not hasattr(w, _n):
        setattr(w, _n, ctypes.c_void_p)
import os
import sys
import threading
import time
import cv2
import numpy as np

BASE = os.path.dirname(os.path.abspath(__file__))
VIDEO = os.path.join(BASE, "A_young_woman_taking_a_selfie__2026-12-06T04-46-08.mp4")
LOG = os.path.join(BASE, "wallpaper_debug.log")

user32 = ctypes.WinDLL("user32", use_last_error=True)
gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)

LRESULT = ctypes.c_ssize_t
WNDPROC = ctypes.WINFUNCTYPE(LRESULT, w.HWND, w.UINT, w.WPARAM, w.LPARAM)


class WNDCLASSW(ctypes.Structure):
    _fields_ = [
        ("style", w.UINT), ("lpfnWndProc", WNDPROC),
        ("cbClsExtra", ctypes.c_int), ("cbWndExtra", ctypes.c_int),
        ("hInstance", w.HINSTANCE), ("hIcon", w.HICON), ("hCursor", w.HCURSOR),
        ("hbrBackground", w.HBRUSH), ("lpszMenuName", w.LPCWSTR),
        ("lpszClassName", w.LPCWSTR),
    ]


class BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [
        ("biSize", w.DWORD), ("biWidth", w.LONG), ("biHeight", w.LONG),
        ("biPlanes", w.WORD), ("biBitCount", w.WORD), ("biCompression", w.DWORD),
        ("biSizeImage", w.DWORD), ("biXPelsPerMeter", w.LONG), ("biYPelsPerMeter", w.LONG),
        ("biClrUsed", w.DWORD), ("biClrImportant", w.DWORD),
    ]


class BITMAPINFO(ctypes.Structure):
    _fields_ = [("bmiHeader", BITMAPINFOHEADER), ("bmiColors", w.DWORD * 3)]


class PAINTSTRUCT(ctypes.Structure):
    _fields_ = [
        ("hdc", w.HDC), ("fErase", w.BOOL), ("rcPaint", w.RECT),
        ("fRestore", w.BOOL), ("fIncUpdate", w.BOOL), ("rgbReserved", ctypes.c_ubyte * 32),
    ]


WM_PAINT = 0x000F
WM_HOTKEY = 0x0312
WM_DESTROY = 0x0002
WM_ERASEBKGND = 0x0014
WS_POPUP = 0x80000000
HWND_BOTTOM = 1
SWP_NOACTIVATE = 0x0010
MOD_CONTROL = 0x0002
MOD_SHIFT = 0x0004
VK_W = 0x57
DIB_RGB_COLORS = 0
SRCCOPY = 0x00CC0020
RDW_INVALIDATE = 0x0001
RDW_UPDATENOW = 0x0100
RDW_ALLCHILDREN = 0x0080

user32.FindWindowW.argtypes = [w.LPCWSTR, w.LPCWSTR]
user32.FindWindowW.restype = w.HWND
user32.FindWindowExW.argtypes = [w.HWND, w.HWND, w.LPCWSTR, w.LPCWSTR]
user32.FindWindowExW.restype = w.HWND
user32.SendMessageTimeoutW.argtypes = [w.HWND, w.UINT, w.WPARAM, w.LPARAM, w.UINT, w.UINT, ctypes.POINTER(LRESULT)]
user32.SendMessageTimeoutW.restype = LRESULT
user32.RegisterClassW.argtypes = [ctypes.POINTER(WNDCLASSW)]
user32.RegisterClassW.restype = w.ATOM
user32.CreateWindowExW.argtypes = [w.DWORD, w.LPCWSTR, w.LPCWSTR, w.DWORD,
                                   ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                                   w.HWND, w.HMENU, w.HINSTANCE, w.LPVOID]
user32.CreateWindowExW.restype = w.HWND
user32.DefWindowProcW.argtypes = [w.HWND, w.UINT, w.WPARAM, w.LPARAM]
user32.DefWindowProcW.restype = LRESULT
user32.SetParent.argtypes = [w.HWND, w.HWND]
user32.SetParent.restype = w.HWND
user32.SetWindowPos.argtypes = [w.HWND, w.HWND, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, w.UINT]
user32.SetWindowPos.restype = w.BOOL
user32.RegisterHotKey.argtypes = [w.HWND, ctypes.c_int, w.UINT, w.UINT]
user32.RegisterHotKey.restype = w.BOOL
user32.GetSystemMetrics.argtypes = [ctypes.c_int]
user32.GetSystemMetrics.restype = ctypes.c_int
user32.BeginPaint.argtypes = [w.HWND, ctypes.POINTER(PAINTSTRUCT)]
user32.BeginPaint.restype = w.HDC
user32.EndPaint.argtypes = [w.HWND, ctypes.POINTER(PAINTSTRUCT)]
user32.EndPaint.restype = w.BOOL
user32.RedrawWindow.argtypes = [w.HWND, w.LPVOID, w.HRGN, w.UINT]
user32.RedrawWindow.restype = w.BOOL
user32.ShowWindow.argtypes = [w.HWND, ctypes.c_int]
user32.ShowWindow.restype = w.BOOL
user32.UpdateWindow.argtypes = [w.HWND]
user32.UpdateWindow.restype = w.BOOL

gdi32.StretchDIBits.argtypes = [w.HDC, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                                ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                                w.LPVOID, ctypes.POINTER(BITMAPINFO), w.UINT, w.DWORD]
gdi32.StretchDIBits.restype = ctypes.c_int

_state = {"hwnd": None, "sw": 0, "sh": 0, "bmi": None,
          "frame": None, "frame_no": 0, "paint_no": 0, "running": True}
_frame_lock = threading.Lock()


def log(msg):
    try:
        with open(LOG, "a", encoding="utf-8") as f:
            f.write(f"{time.strftime('%H:%M:%S')} {msg}\n")
    except Exception:
        pass


def find_workerw():
    progman = user32.FindWindowW("Progman", None)
    result = LRESULT()
    user32.SendMessageTimeoutW(progman, 0x052C, 0, 0, 0x0001, 1000, ctypes.byref(result))
    found = [None]
    WNDENUMPROC = ctypes.WINFUNCTYPE(w.BOOL, w.HWND, w.LPARAM)

    def enum_windows(hwnd, lparam):
        def_view = user32.FindWindowExW(hwnd, 0, "SHELLDLL_DefView", None)
        if def_view:
            worker = user32.FindWindowExW(0, hwnd, "WorkerW", None)
            if worker:
                found[0] = worker
                return False
        return True

    user32.EnumWindows(WNDENUMPROC(enum_windows), 0)
    return found[0] if found[0] else progman


def paint_frame(hdc):
    """把当前帧绘制到 DC。"""
    with _frame_lock:
        frame = _state["frame"]
    if frame is None:
        return
    sw, sh = _state["sw"], _state["sh"]
    bmi = _state["bmi"]
    bmi.bmiHeader.biWidth = sw
    bmi.bmiHeader.biHeight = -sh
    gdi32.StretchDIBits(hdc, 0, 0, sw, sh, 0, 0, sw, sh,
                        frame.ctypes.data_as(ctypes.c_void_p),
                        ctypes.byref(bmi), DIB_RGB_COLORS, SRCCOPY)


def wnd_proc(hwnd, msg, wparam, lparam):
    if msg == WM_ERASEBKGND:
        return 1
    if msg == WM_PAINT:
        ps = PAINTSTRUCT()
        hdc = user32.BeginPaint(hwnd, ctypes.byref(ps))
        if hdc:
            _state["paint_no"] += 1
            if _state["paint_no"] in (1, 2, 3, 50, 100) or _state["paint_no"] % 300 == 0:
                log(f"WM_PAINT #{_state['paint_no']}, frame #{_state['frame_no']}")
            paint_frame(hdc)
            user32.EndPaint(hwnd, ctypes.byref(ps))
        return 0
    if msg == WM_HOTKEY:
        user32.PostQuitMessage(0)
        return 0
    if msg == WM_DESTROY:
        user32.PostQuitMessage(0)
        return 0
    return user32.DefWindowProcW(hwnd, msg, wparam, lparam)


def frame_loop(cap, sw, sh, interval):
    """独立线程：读帧 -> 缩放 -> 强制重绘。"""
    dt = interval / 1000.0
    hwnd = _state["hwnd"]
    while _state["running"]:
        t0 = time.perf_counter()
        ok, frame = cap.read()
        if not ok:
            cap.set(cv2.CAP_PROP_POS_FRAMES, 0)
            continue
        _state["frame_no"] += 1

        resized = cv2.resize(frame, (sw, sh), interpolation=cv2.INTER_LINEAR)
        rgb = cv2.cvtColor(resized, cv2.COLOR_BGR2RGB)
        rgb = np.ascontiguousarray(rgb[::-1])
        with _frame_lock:
            _state["frame"] = rgb

        # 强制窗口立即重绘（关键）
        user32.RedrawWindow(hwnd, None, None, RDW_INVALIDATE | RDW_UPDATENOW | RDW_ALLCHILDREN)

        if _state["frame_no"] in (1, 2, 3, 50, 100, 200) or _state["frame_no"] % 300 == 0:
            log(f"帧 #{_state['frame_no']}, paint #{_state['paint_no']}")

        elapsed = time.perf_counter() - t0
        if dt > elapsed:
            time.sleep(dt - elapsed)


def main():
    if os.path.exists(LOG):
        os.remove(LOG)
    if not os.path.exists(VIDEO):
        log("视频文件不存在: " + VIDEO)
        sys.exit(1)

    sw = user32.GetSystemMetrics(0)
    sh = user32.GetSystemMetrics(1)
    _state["sw"], _state["sh"] = sw, sh

    cap = cv2.VideoCapture(VIDEO)
    if not cap.isOpened():
        log("无法打开视频")
        sys.exit(1)
    fps = cap.get(cv2.CAP_PROP_FPS) or 24.0
    interval = max(30, int(1000.0 / fps))
    log(f"启动: {fps:.1f}fps, 屏幕 {sw}x{sh}, interval={interval}ms")

    # 预读第一帧
    ok, first = cap.read()
    if ok:
        rgb = cv2.cvtColor(cv2.resize(first, (sw, sh)), cv2.COLOR_BGR2RGB)
        _state["frame"] = np.ascontiguousarray(rgb[::-1])
        cap.set(cv2.CAP_PROP_POS_FRAMES, 0)

    bmi = BITMAPINFO()
    bmi.bmiHeader.biSize = ctypes.sizeof(BITMAPINFOHEADER)
    bmi.bmiHeader.biPlanes = 1
    bmi.bmiHeader.biBitCount = 24
    bmi.bmiHeader.biCompression = 0
    _state["bmi"] = bmi

    hinst = ctypes.windll.kernel32.GetModuleHandleW(None)
    wc = WNDCLASSW()
    wc.lpfnWndProc = WNDPROC(wnd_proc)
    wc.hInstance = hinst
    wc.lpszClassName = "SeaWaveDynamicWallpaper4"
    wc.hbrBackground = 0
    user32.RegisterClassW(ctypes.byref(wc))

    worker = find_workerw()
    log(f"WorkerW: {worker}")

    hwnd = user32.CreateWindowExW(0, "SeaWaveDynamicWallpaper4", "Dynamic Wallpaper",
                                  WS_POPUP, 0, 0, sw, sh, 0, 0, hinst, None)
    if not hwnd:
        raise ctypes.WinError(ctypes.get_last_error())
    _state["hwnd"] = hwnd

    user32.SetParent(hwnd, worker)
    user32.SetWindowPos(hwnd, HWND_BOTTOM, 0, 0, sw, sh, SWP_NOACTIVATE)
    user32.ShowWindow(hwnd, 5)
    user32.UpdateWindow(hwnd)

    user32.RegisterHotKey(hwnd, 1, MOD_CONTROL | MOD_SHIFT, VK_W)

    t = threading.Thread(target=frame_loop, args=(cap, sw, sh, interval), daemon=True)
    t.start()
    log("动态壁纸已启动")

    msg = w.MSG()
    while user32.GetMessageW(ctypes.byref(msg), 0, 0, 0) > 0:
        user32.TranslateMessage(ctypes.byref(msg))
        user32.DispatchMessageW(ctypes.byref(msg))

    _state["running"] = False
    t.join(timeout=2)
    cap.release()
    log(f"退出: 帧 {_state['frame_no']}, 重绘 {_state['paint_no']}")


if __name__ == "__main__":
    main()
