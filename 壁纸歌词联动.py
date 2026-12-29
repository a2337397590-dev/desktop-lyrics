# -*- coding: utf-8 -*-
"""
壁纸歌词联动程序 —— 蓝色桌面歌词
================================================
功能：
  1. 通过 Windows 系统媒体会话(SMTC) 读取 QQ 音乐当前播放的歌曲名、歌手、进度、播放状态
  2. 通过 QQ 音乐官方接口拉取带时间戳的 LRC 歌词并本地缓存
  3. 在壁纸之上显示半透明蓝色悬浮歌词窗，当前行高亮 + 发光，跟随进度滚动
  4. 与海边蓝色壁纸色调呼应（蓝色主题）

退出快捷键： Ctrl + Shift + Q
================================================
"""

import asyncio
import ctypes
from ctypes import wintypes as w
# 补齐此 Python 版本 wintypes 缺失的句柄类型
for _name in ("HICON", "HCURSOR", "HBRUSH", "HGDIOBJ", "HBITMAP", "HFONT", "HRGN", "HDC", "HINSTANCE", "HMENU", "HWND"):
    if not hasattr(w, _name):
        setattr(w, _name, ctypes.c_void_p)
import json
import os
import re
import sys
import threading
import time
import urllib.parse
import urllib.request

from winrt.windows.media.control import (
    GlobalSystemMediaTransportControlsSessionManager as SMTCManager,
)

# ============================================================
# 一、读取 QQ 音乐播放状态（Windows 媒体会话）
# ============================================================

def get_playback():
    async def _inner():
        mgr = await SMTCManager.request_async()
        for session in mgr.get_sessions():
            sid = session.source_app_user_model_id or ""
            if "QQMusic" not in sid:
                continue
            info = await session.try_get_media_properties_async()
            tl = session.get_timeline_properties()
            pos = tl.position
            end = tl.end_time
            status = int(session.get_playback_info().playback_status)
            return {
                "title": (info.title or "").strip(),
                "artist": (info.artist or "").strip(),
                "pos": pos.total_seconds() if pos else 0.0,
                "end": end.total_seconds() if end else 0.0,
                "status": status,  # 4 = PLAYING
            }
        return None
    try:
        return asyncio.run(_inner())
    except Exception:
        return None


# ============================================================
# 二、歌词获取与解析（QQ 音乐接口）
# ============================================================

UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"}

def parse_lrc(text):
    result = []
    for line in (text or "").splitlines():
        m = re.match(r"^\s*\[(\d{1,2}):(\d{2})(?:\.(\d{1,3}))?\](.*)$", line)
        if not m:
            continue
        minute, sec = int(m.group(1)), int(m.group(2))
        frac = m.group(3)
        t = minute * 60 + sec + (int(frac) / (10 ** len(frac)) if frac else 0)
        lyric = m.group(4).strip()
        # 跳过纯元数据行与空行
        if not lyric or re.match(r"^[a-zA-Z]+:", lyric):
            continue
        result.append((t, lyric))
    return sorted(result)


def fetch_lyric(title, artist):
    try:
        keyword = f"{title} {artist}".strip()
        search_url = "https://c.y.qq.com/soso/fcgi-bin/client_search_cp?" + \
            urllib.parse.urlencode({"w": keyword, "format": "json", "p": 1, "n": 5})
        req = urllib.request.Request(search_url, headers=UA)
        data = json.loads(urllib.request.urlopen(req, timeout=8).read().decode("utf-8", "ignore"))
        songs = data.get("data", {}).get("song", {}).get("list", [])
        if not songs:
            return []
        songmid = songs[0].get("songmid", "")
        for s in songs:
            if s.get("songname", "").strip().lower() == title.strip().lower():
                songmid = s.get("songmid", songmid)
                break
        lyric_url = "https://c.y.qq.com/lyric/fcgi-bin/fcg_query_lyric_new.fcg?" + \
            urllib.parse.urlencode({"songmid": songmid, "format": "json", "nobase64": 1, "g_tk": 5381})
        req2 = urllib.request.Request(lyric_url, headers={**UA, "Referer": "https://y.qq.com/"})
        d2 = json.loads(urllib.request.urlopen(req2, timeout=8).read().decode("utf-8", "ignore"))
        return parse_lrc(d2.get("lyric", ""))
    except Exception:
        return []


# 歌词缓存: key -> lines
_lyric_cache = {}
_cache_lock = threading.Lock()

def get_lyric_async(key, title, artist):
    with _cache_lock:
        if key in _lyric_cache:
            return
    def worker():
        lines = fetch_lyric(title, artist)
        with _cache_lock:
            _lyric_cache[key] = lines
    threading.Thread(target=worker, daemon=True).start()


# ============================================================
# 三、Win32 分层窗口（桌面歌词悬浮窗）
# ============================================================

user32 = ctypes.WinDLL("user32", use_last_error=True)
gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)

WS_EX_LAYERED = 0x00080000
WS_EX_TRANSPARENT = 0x00000020
WS_EX_TOPMOST = 0x00000008
WS_EX_TOOLWINDOW = 0x00000080
WS_POPUP = 0x80000000
WM_TIMER = 0x0113
WM_HOTKEY = 0x0312
WM_DESTROY = 0x0002
ULW_ALPHA = 0x00000002
AC_SRC_OVER = 0x00
MOD_CONTROL = 0x0002
MOD_SHIFT = 0x0004
VK_Q = 0x51
TRANSPARENT = 1
DT_CENTER = 0x00000001
DT_VCENTER = 0x00000004
DT_SINGLELINE = 0x00000020
NONANTIALIASED_QUALITY = 3
FW_NORMAL = 400
FW_BOLD = 700
DEFAULT_CHARSET = 1


class BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [
        ("biSize", w.DWORD), ("biWidth", w.LONG), ("biHeight", w.LONG),
        ("biPlanes", w.WORD), ("biBitCount", w.WORD), ("biCompression", w.DWORD),
        ("biSizeImage", w.DWORD), ("biXPelsPerMeter", w.LONG), ("biYPelsPerMeter", w.LONG),
        ("biClrUsed", w.DWORD), ("biClrImportant", w.DWORD),
    ]


class BITMAPINFO(ctypes.Structure):
    _fields_ = [("bmiHeader", BITMAPINFOHEADER), ("bmiColors", w.DWORD * 3)]


class BLENDFUNCTION(ctypes.Structure):
    _fields_ = [
        ("BlendOp", ctypes.c_ubyte), ("BlendFlags", ctypes.c_ubyte),
        ("SourceConstantAlpha", ctypes.c_ubyte), ("AlphaFormat", ctypes.c_ubyte),
    ]


class POINT(ctypes.Structure):
    _fields_ = [("x", w.LONG), ("y", w.LONG)]


class SIZE(ctypes.Structure):
    _fields_ = [("cx", w.LONG), ("cy", w.LONG)]


class RECT(ctypes.Structure):
    _fields_ = [("left", w.LONG), ("top", w.LONG), ("right", w.LONG), ("bottom", w.LONG)]


LRESULT = ctypes.c_ssize_t  # wintypes 未定义 LRESULT，用有符号指针宽度整数替代
WNDPROC = ctypes.WINFUNCTYPE(LRESULT, w.HWND, w.UINT, w.WPARAM, w.LPARAM)


class WNDCLASSW(ctypes.Structure):
    _fields_ = [
        ("style", w.UINT), ("lpfnWndProc", WNDPROC),
        ("cbClsExtra", ctypes.c_int), ("cbWndExtra", ctypes.c_int),
        ("hInstance", w.HINSTANCE), ("hIcon", w.HICON), ("hCursor", w.HCURSOR),
        ("hbrBackground", w.HBRUSH), ("lpszMenuName", w.LPCWSTR),
        ("lpszClassName", w.LPCWSTR),
    ]


# 函数签名
user32.RegisterClassW.argtypes = [ctypes.POINTER(WNDCLASSW)]
user32.RegisterClassW.restype = w.ATOM
user32.CreateWindowExW.argtypes = [w.DWORD, w.LPCWSTR, w.LPCWSTR, w.DWORD,
                                   ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                                   w.HWND, w.HMENU, w.HINSTANCE, w.LPVOID]
user32.CreateWindowExW.restype = w.HWND
user32.DefWindowProcW.argtypes = [w.HWND, w.UINT, w.WPARAM, w.LPARAM]
user32.DefWindowProcW.restype = LRESULT
user32.SetTimer.argtypes = [w.HWND, ctypes.c_uint, ctypes.c_uint, w.LPVOID]
user32.SetTimer.restype = ctypes.c_uint
user32.UpdateLayeredWindow.argtypes = [w.HWND, w.HDC, ctypes.POINTER(POINT), ctypes.POINTER(SIZE),
                                       w.HDC, ctypes.POINTER(POINT), w.DWORD, ctypes.POINTER(BLENDFUNCTION), w.DWORD]
user32.UpdateLayeredWindow.restype = w.BOOL
user32.RegisterHotKey.argtypes = [w.HWND, ctypes.c_int, w.UINT, w.UINT]
user32.RegisterHotKey.restype = w.BOOL
user32.GetSystemMetrics.argtypes = [ctypes.c_int]
user32.GetSystemMetrics.restype = ctypes.c_int
gdi32.CreateRoundRectRgn.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int]
gdi32.CreateRoundRectRgn.restype = w.HRGN
user32.SetWindowRgn.argtypes = [w.HWND, w.HRGN, w.BOOL]
user32.SetWindowRgn.restype = ctypes.c_int

gdi32.CreateCompatibleDC.argtypes = [w.HDC]
gdi32.CreateCompatibleDC.restype = w.HDC
gdi32.CreateDIBSection.argtypes = [w.HDC, ctypes.POINTER(BITMAPINFO), w.UINT,
                                   ctypes.POINTER(ctypes.c_void_p), w.HANDLE, w.DWORD]
gdi32.CreateDIBSection.restype = w.HBITMAP
gdi32.SelectObject.argtypes = [w.HDC, w.HGDIOBJ]
gdi32.SelectObject.restype = w.HGDIOBJ
gdi32.CreateFontW.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                              w.DWORD, w.DWORD, w.DWORD, w.DWORD, w.DWORD, w.DWORD, w.DWORD, w.DWORD, w.LPCWSTR]
gdi32.CreateFontW.restype = w.HFONT
gdi32.SetTextColor.argtypes = [w.HDC, w.COLORREF]
gdi32.SetTextColor.restype = w.COLORREF
gdi32.SetBkMode.argtypes = [w.HDC, ctypes.c_int]
gdi32.SetBkMode.restype = ctypes.c_int
gdi32.DeleteObject.argtypes = [w.HGDIOBJ]
gdi32.DeleteObject.restype = w.BOOL

user32.DrawTextW.argtypes = [w.HDC, w.LPCWSTR, ctypes.c_int, ctypes.POINTER(RECT), w.UINT]
user32.DrawTextW.restype = ctypes.c_int
user32.LoadStringW.argtypes = [w.HINSTANCE, w.UINT, w.LPWSTR, ctypes.c_int]


def rgb(r, g, b):
    return (b << 16) | (g << 8) | r


# 窗口尺寸与布局
WIN_W, WIN_H = 940, 190
ROW_H = 54
ROWS = 3
# 蓝色主题配色（呼应海边壁纸）
COLOR_BG = bytes([26, 18, 8, 255])          # BGRA: 深蓝黑 (R=8,G=18,B=26)
COLOR_SUB = rgb(96, 150, 205)               # 上下行：柔和蓝
COLOR_MAIN = rgb(120, 215, 255)             # 当前行：亮青蓝
COLOR_GLOW = rgb(30, 90, 150)               # 发光层：深蓝
COLOR_HINT = rgb(110, 170, 220)             # 提示文字

# 运行时状态
_state = {
    "hwnd": None, "hdc": None, "hbm": None, "bits": None,
    "font_main": None, "font_sub": None, "font_hint": None,
    "key": None, "lines": [], "idx": -1,
    "last_pos": 0.0, "last_wall": time.monotonic(), "playing": True,
    "smtc_tick": 0,
}


def make_font(size, weight):
    return gdi32.CreateFontW(-size, 0, 0, 0, weight, 0, 0, 0,
                             DEFAULT_CHARSET, 0, 0, NONANTIALIASED_QUALITY, 0, "Microsoft YaHei")


def init_gdi():
    hdc = gdi32.CreateCompatibleDC(0)
    bmi = BITMAPINFO()
    bmi.bmiHeader.biSize = ctypes.sizeof(BITMAPINFOHEADER)
    bmi.bmiHeader.biWidth = WIN_W
    bmi.bmiHeader.biHeight = -WIN_H  # top-down DIB
    bmi.bmiHeader.biPlanes = 1
    bmi.bmiHeader.biBitCount = 32
    bmi.bmiHeader.biCompression = 0  # BI_RGB
    bits = ctypes.c_void_p()
    hbm = gdi32.CreateDIBSection(hdc, ctypes.byref(bmi), 0, ctypes.byref(bits), None, 0)
    gdi32.SelectObject(hdc, hbm)
    gdi32.SetBkMode(hdc, TRANSPARENT)
    _state["hdc"] = hdc
    _state["hbm"] = hbm
    _state["bits"] = bits.value
    _state["font_main"] = make_font(30, FW_BOLD)
    _state["font_sub"] = make_font(21, FW_NORMAL)
    _state["font_hint"] = make_font(22, FW_NORMAL)


def refresh_smtc():
    """拉取播放状态；用本地时钟在两次 SMTC 更新之间平滑插值进度。"""
    pb = get_playback()
    now = time.monotonic()
    if pb and pb["title"]:
        key = pb["title"] + "|" + pb["artist"]
        _state["playing"] = (pb["status"] == 4)
        # SMTC 位置更新有节流，只有变化时才重置基准
        if abs(pb["pos"] - _state["last_pos"]) > 0.45 or pb["pos"] == 0:
            _state["last_pos"] = pb["pos"]
            _state["last_wall"] = now
        if key != _state["key"]:
            _state["key"] = key
            _state["lines"] = []
            _state["idx"] = -1
            get_lyric_async(key, pb["title"], pb["artist"])
        with _cache_lock:
            if key in _lyric_cache:
                _state["lines"] = _lyric_cache[key]
    else:
        _state["playing"] = False
        if _state["key"] != "__none__":
            _state["key"] = "__none__"
            _state["lines"] = []


def current_position():
    pos = _state["last_pos"]
    if _state["playing"]:
        pos += time.monotonic() - _state["last_wall"]
    return pos


def find_line_index(pos):
    lines = _state["lines"]
    if not lines:
        return -1
    idx = 0
    for i, (t, _) in enumerate(lines):
        if t <= pos:
            idx = i
        else:
            break
    return idx


def draw_text(text, top, height, font, color, glow=False):
    hdc = _state["hdc"]
    gdi32.SelectObject(hdc, font)
    if glow:
        # 先用深蓝多层偏移绘制，形成柔光效果
        for dx, dy in [(-2, 0), (2, 0), (0, -2), (0, 2), (-1, -1), (1, 1)]:
            gdi32.SetTextColor(hdc, COLOR_GLOW)
            rc = RECT(dx, top + dy, WIN_W + dx, top + height + dy)
            user32.DrawTextW(hdc, text, -1, ctypes.byref(rc), DT_CENTER | DT_VCENTER | DT_SINGLELINE)
    gdi32.SetTextColor(hdc, color)
    rc = RECT(0, top, WIN_W, top + height)
    user32.DrawTextW(hdc, text, -1, ctypes.byref(rc), DT_CENTER | DT_VCENTER | DT_SINGLELINE)


def render():
    bits = _state["bits"]
    hdc = _state["hdc"]
    if not bits:
        return
    # 填充背景
    ctypes.memmove(bits, COLOR_BG * (WIN_W * WIN_H), WIN_W * WIN_H * 4)

    lines = _state["lines"]
    if not lines:
        key = _state["key"]
        if key == "__none__" or not key:
            hint = "♫  等待 QQ 音乐播放…"
        else:
            hint = "♫  " + key.replace("|", " - ") + "\n歌词加载中…"
        draw_text(hint.replace("\n", " "), 0, WIN_H, _state["font_hint"], COLOR_HINT)
    else:
        idx = find_line_index(current_position())
        _state["idx"] = idx
        start = max(0, idx - 1)
        for row in range(ROWS):
            li = start + row
            if li >= len(lines):
                break
            text, _ = lines[li]
            if li == idx:
                draw_text(text, row * ROW_H + 8, ROW_H + 10, _state["font_main"], COLOR_MAIN, glow=True)
            else:
                alpha_color = COLOR_SUB
                draw_text(text, row * ROW_H + 8, ROW_H + 10, _state["font_sub"], alpha_color)

    hwnd = _state["hwnd"]
    pt = POINT(0, 0)
    sz = SIZE(WIN_W, WIN_H)
    src = POINT(0, 0)
    blend = BLENDFUNCTION(AC_SRC_OVER, 0, 208, 0)  # 整体不透明度 208/255
    user32.UpdateLayeredWindow(hwnd, 0, ctypes.byref(pt), ctypes.byref(sz),
                               hdc, ctypes.byref(src), 0, ctypes.byref(blend), ULW_ALPHA)


def wnd_proc(hwnd, msg, wparam, lparam):
    if msg == WM_TIMER:
        _state["smtc_tick"] += 1
        if _state["smtc_tick"] % 2 == 0:      # 每 300ms 查询一次媒体状态
            refresh_smtc()
        render()
        return 0
    elif msg == WM_HOTKEY:
        user32.PostQuitMessage(0)
        return 0
    elif msg == WM_DESTROY:
        user32.PostQuitMessage(0)
        return 0
    return user32.DefWindowProcW(hwnd, msg, wparam, lparam)


def main():
    hinst = ctypes.windll.kernel32.GetModuleHandleW(None)
    wc = WNDCLASSW()
    wc.lpfnWndProc = WNDPROC(wnd_proc)
    wc.hInstance = hinst
    wc.lpszClassName = "BlueLyricsWallpaperClass"
    wc.hbrBackground = 0
    wc.style = 0
    wc.cbClsExtra = 0
    wc.cbWndExtra = 0
    wc.lpszMenuName = None
    atom = user32.RegisterClassW(ctypes.byref(wc))
    if not atom and ctypes.get_last_error() != 1410:  # 1410 = 类已存在
        raise ctypes.WinError(ctypes.get_last_error())

    screen_w = user32.GetSystemMetrics(0)
    screen_h = user32.GetSystemMetrics(1)
    x = (screen_w - WIN_W) // 2
    y = screen_h - WIN_H - 110  # 位于屏幕下方海面区域

    hwnd = user32.CreateWindowExW(
        WS_EX_LAYERED | WS_EX_TRANSPARENT | WS_EX_TOPMOST | WS_EX_TOOLWINDOW,
        "BlueLyricsWallpaperClass", "Wallpaper Lyrics", WS_POPUP,
        x, y, WIN_W, WIN_H, 0, 0, hinst, None,
    )
    if not hwnd:
        raise ctypes.WinError(ctypes.get_last_error())
    _state["hwnd"] = hwnd

    # 圆角窗口
    rgn = gdi32.CreateRoundRectRgn(0, 0, WIN_W, WIN_H, 20, 20)
    user32.SetWindowRgn(hwnd, rgn, True)

    user32.ShowWindow(hwnd, 5)  # SW_SHOW
    init_gdi()

    # 全局热键 Ctrl+Shift+Q 退出
    ok = user32.RegisterHotKey(hwnd, 1, MOD_CONTROL | MOD_SHIFT, VK_Q)
    if not ok:
        print("提示: 全局退出热键注册失败，可用任务管理器结束进程")

    refresh_smtc()
    render()
    user32.SetTimer(hwnd, 1, 150, None)

    print("蓝色桌面歌词已启动 —— 壁纸联动中")
    print("按 Ctrl + Shift + Q 退出")

    msg = w.MSG()
    while user32.GetMessageW(ctypes.byref(msg), 0, 0, 0) > 0:
        user32.TranslateMessage(ctypes.byref(msg))
        user32.DispatchMessageW(ctypes.byref(msg))

    # 清理
    user32.KillTimer(hwnd, 1)
    for key in ("font_main", "font_sub", "font_hint"):
        if _state[key]:
            gdi32.DeleteObject(_state[key])
    if _state["hbm"]:
        gdi32.DeleteObject(_state["hbm"])
    if _state["hdc"]:
        gdi32.DeleteDC(_state["hdc"])
    print("已退出")


if __name__ == "__main__":
    main()
