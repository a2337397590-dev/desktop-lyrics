# -*- coding: utf-8 -*-
"""统一服务与保活守护（v1.84 起同时托管精简控制台）：后台进程保活 + 歌词句首校准；监测面板已下线。

设计为独立进程（由 launcher.pyw 拉起，系统会话，不随临时会话被回收）。
数据源全部只读：歌词脚本写的 CSV、播放器写的音频状态、自身读取的 SMTC、文件心跳。
自愈保持克制：仅在心跳明确过期时重启对应进程，且带冷却，避免抖动。
"""
import os, sys, json, time, csv, threading, subprocess, asyncio

BASE = os.path.dirname(os.path.abspath(__file__))
PYW = sys.executable  # pythonw.exe -> 无控制台窗口

# 单实例：同名守护只允许一份
try:
    import single_instance
    if single_instance.acquire("DesktopLyricsUnifiedMonitor") is None:
        sys.exit(0)
except Exception:
    pass

CSV_PATH   = os.path.join(BASE, "lyric_sync_monitor.csv")
AUDIO_PATH = os.path.join(BASE, "_audio_state.json")
STATE_PATH = os.path.join(BASE, "monitor_state.json")
HIST_PATH  = os.path.join(BASE, "monitor_history.csv")
LOG_PATH   = os.path.join(BASE, "monitor_events.log")
META_PATH  = os.path.join(BASE, "song_meta.json")
SYNC_ADVANCE_PATH = os.path.join(BASE, "sync_advance.json")

# 守护进程主动校准：发现歌词确实落后于 SMTC 时，小步前移歌词本地进度。
# 只向前、不向后——SMTC 自带滞后，向后拉会把正确的歌词越修越慢。
_sync_ctl = {"song": "", "last_spos": None, "last_send": 0.0, "sent": 0.0, "err": float("nan")}

_UNINSTALL_LOCK = threading.Lock()
_UNINSTALL_STATUS = {"running": False, "ok": False, "pct": 0,
                     "phase": "", "msg": ""}

def _set_uninstall_status(**kw):
    with _UNINSTALL_LOCK:
        _UNINSTALL_STATUS.update(kw)

def _app_process_ids():
    """枚举安装目录下所有 SeaWaveLyrics.exe 进程 PID（含本进程，调用方自行排除）。"""
    import ctypes
    from ctypes import wintypes
    class PROCESSENTRY32W(ctypes.Structure):
        _fields_ = [("dwSize", wintypes.DWORD), ("cntUsage", wintypes.DWORD),
                    ("th32ProcessID", wintypes.DWORD),
                    ("th32DefaultHeapID", ctypes.POINTER(ctypes.c_ulong)),
                    ("th32ModuleID", wintypes.DWORD), ("cntThreads", wintypes.DWORD),
                    ("th32ParentProcessID", wintypes.DWORD),
                    ("pcPriClassBase", wintypes.LONG), ("dwFlags", wintypes.DWORD),
                    ("szExeFile", wintypes.WCHAR * 260)]
    k32 = ctypes.windll.kernel32
    k32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    k32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
    k32.Process32FirstW.argtypes = [wintypes.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
    k32.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
    k32.OpenProcess.restype = wintypes.HANDLE
    k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    k32.QueryFullProcessImageNameW.argtypes = [wintypes.HANDLE, wintypes.DWORD,
                                               wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD)]
    k32.CloseHandle.argtypes = [wintypes.HANDLE]
    snap = k32.CreateToolhelp32Snapshot(0x00000002, 0)  # TH32CS_SNAPPROCESS
    if snap == ctypes.c_void_p(-1).value:
        return []
    ids = []
    try:
        e = PROCESSENTRY32W(); e.dwSize = ctypes.sizeof(e)
        ok = k32.Process32FirstW(snap, ctypes.byref(e))
        while ok:
            if e.szExeFile.lower() == "seawave lyrics.exe" or e.szExeFile.lower() == "seawavelyrics.exe":
                pid = e.th32ProcessID
                h = k32.OpenProcess(0x0001 | 0x1000, False, pid)  # TERMINATE | QUERY_LIMITED_INFO
                if h:
                    try:
                        buf = ctypes.create_unicode_buffer(32768)
                        size = wintypes.DWORD(len(buf))
                        if k32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size)):
                            if os.path.dirname(buf.value).lower() == BASE.lower():
                                ids.append(pid)
                    finally:
                        k32.CloseHandle(h)
            ok = k32.Process32NextW(snap, ctypes.byref(e))
    finally:
        k32.CloseHandle(snap)
    return ids

def _stop_app_processes():
    import ctypes
    k32 = ctypes.windll.kernel32
    k32.OpenProcess.restype = ctypes.c_void_p
    k32.OpenProcess.argtypes = [ctypes.c_uint, ctypes.c_int, ctypes.c_uint]
    k32.TerminateProcess.argtypes = [ctypes.c_void_p, ctypes.c_uint]
    k32.CloseHandle.argtypes = [ctypes.c_void_p]
    me = os.getpid()
    for pid in _app_process_ids():
        if pid == me:
            continue
        h = k32.OpenProcess(0x0001, False, pid)
        if h and h != ctypes.c_void_p(-1).value:
            try: k32.TerminateProcess(h, 0)
            except Exception: pass
            k32.CloseHandle(h)
    for _ in range(30):
        alive = [p for p in _app_process_ids() if p != me]
        if not alive:
            return True
        time.sleep(0.1)
    return False

def _close_console_windows():
    """关闭 Edge --app 模式打开的控制台窗口，减少'显示完成但不退出'的困惑。"""
    import ctypes
    from ctypes import wintypes
    user32 = ctypes.windll.user32
    WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    user32.EnumWindows.argtypes = [WNDENUMPROC, wintypes.LPARAM]
    user32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
    user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    user32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT,
                                    wintypes.WPARAM, wintypes.LPARAM]
    def cb(hwnd, _):
        try:
            n = user32.GetWindowTextLengthW(hwnd)
            if n:
                buf = ctypes.create_unicode_buffer(n + 1)
                user32.GetWindowTextW(hwnd, buf, n + 1)
                title = buf.value
                if ("波浪歌词" in title or "浪里个浪歌词" in title) and "控制台" in title:
                    # v1.84：只关闭旧的独立 Edge --app 控制台窗口（Chrome_WidgetWin_1 + MSEdge AppID），
                    # 普通浏览器标签页里的控制台不再作为任务栏独立入口，卸载时也不误关用户主浏览器窗口。
                    cls = ctypes.create_unicode_buffer(256)
                    user32.GetClassNameW(hwnd, cls, 256)
                    if cls.value == "Chrome_WidgetWin_1":
                        user32.PostMessageW(hwnd, 0x0010, 0, 0)  # WM_CLOSE
        except Exception:
            pass
        return True
    try:
        user32.EnumWindows(WNDENUMPROC(cb), 0)
    except Exception:
        pass

def _refresh_desktop_icons():
    """通知 Explorer 刷新 Shell 图标缓存，让已删快捷方式的图标立即消失。"""
    try:
        import ctypes
        # SHChangeNotify(SHCNE_ASSOCCHANGED=0x08000000, SHCNF_IDLIST=0, NULL, NULL)
        ctypes.windll.shell32.SHChangeNotify(0x08000000, 0, None, None)
    except Exception:
        pass


def _remove_our_shortcuts():
    """按快捷方式"实际指向"删除，不依赖名字（覆盖版本改名/下划线/手动重命名）。"""
    import shutil as _sh
    programs = os.path.join(os.environ.get("APPDATA", ""),
                            "Microsoft", "Windows", "Start Menu", "Programs")
    pub = os.environ.get("PUBLIC", r"C:\Users\Public")
    pd = os.environ.get("PROGRAMDATA", r"C:\ProgramData")
    dirs = [
        os.path.join(os.environ.get("USERPROFILE", ""), "OneDrive", "Desktop"),
        os.path.join(os.environ.get("USERPROFILE", ""), "Desktop"),
        os.path.join(pub, "Desktop"),
        programs,
        os.path.join(programs, "Startup"),
        os.path.join(pd, "Microsoft", "Windows", "Start Menu", "Programs"),
    ]
    marker = b"SeaWaveLyrics"
    marker_u = "SeaWaveLyrics".encode("utf-16-le")
    seen = set()
    for d in dirs:
        if not d or not os.path.isdir(d) or d in seen:
            continue
        seen.add(d)
        try:
            names = os.listdir(d)
        except Exception:
            continue
        for n in names:
            p = os.path.join(d, n)
            # 快捷方式：读取二进制，目标含 SeaWaveLyrics 就删
            if os.path.isfile(p) and n.lower().endswith(".lnk"):
                try:
                    b = open(p, "rb").read()
                    if marker in b or marker_u in b:
                        os.remove(p)
                except Exception:
                    pass
            # 开始菜单程序文件夹（旧版建过）
            elif os.path.isdir(p) and any(k in n for k in ("波浪", "浪里", "海浪", "歌词")):
                _sh.rmtree(p, ignore_errors=True)


def _do_uninstall_py():
    """控制台卸载：停止全部进程 → 清理快捷方式/注册表 → 删除文件 → 通知页面关闭。"""
    import shutil as _sh
    name = "波浪歌词 v1.84"
    old_names = ("波浪歌词 v1.83", "波浪歌词 v1.82", "波浪歌词 v1.81", "波浪歌词 v1.79", "波浪歌词 v1.78", "波浪歌词 v1.77", "波浪歌词 v1.76", "波浪歌词 v1.75", "波浪歌词 v1.74", "波浪歌词 v1.73", "波浪歌词 v1.72", "波浪歌词 v1.71", "波浪歌词 v1.70", "波浪歌词 v1.69", "波浪歌词 v1.68", "波浪歌词 v1.67", "波浪歌词 v1.66", "波浪歌词 v1.65", "波浪歌词 v1.64", "波浪歌词 v1.63", "波浪歌词 v1.62", "波浪歌词 v1.61", "波浪歌词 v1.60", "波浪歌词 v1.59", "波浪歌词 v1.58", "波浪歌词 v1.57", "波浪歌词 v1.56", "波浪歌词 v1.55", "波浪歌词 v1.54", "波浪歌词 v1.53", "波浪歌词 v1.52", "波浪歌词 v1.51", "波浪歌词 v1.50", "波浪歌词 v1.49", "波浪歌词 v1.48", "波浪歌词 v1.47", "波浪歌词 v1.46", "波浪歌词 v1.45", "波浪歌词 v1.44", "波浪歌词 v1.43", "波浪歌词 v1.42", "波浪歌词 v1.41", "波浪歌词 v1.40", "波浪歌词 v1.39", "波浪歌词 v1.38", "波浪歌词 v1.37", "波浪歌词 v1.36", "波浪歌词 v1.35", "波浪歌词 v1.34", "波浪歌词 v1.33", "波浪歌词 v1.32", "波浪歌词 v1.31", "波浪歌词 v1.30", "波浪歌词 v1.29", "波浪歌词 v1.28", "波浪歌词 v1.27", "波浪歌词 v1.26", "波浪歌词 v1.25", "波浪歌词 v1.24", "波浪歌词 v1.23", "波浪歌词 v1.22", "波浪歌词 v1.21", "波浪歌词 v1.20", "波浪歌词 v1.19", "波浪歌词 v1.18", "波浪歌词 v1.17", "波浪歌词 v1.16", "波浪歌词 v1.15", "波浪歌词 v1.14", "波浪歌词 v1.13", "波浪歌词 v1.12", "波浪歌词 v1.11", "波浪歌词 v1.10", "波浪歌词 v1.09", "波浪歌词 v1.08", "波浪歌词 v1.07", "波浪歌词 v1.06", "波浪歌词 v1.05", "波浪歌词 v1.04", "波浪歌词 v1.03", "波浪歌词 v1.02", "浪里个浪歌词", "海浪歌词")
    try:
        _set_uninstall_status(running=True, ok=False, pct=8, phase="stop",
                              msg="正在停止程序…")
        _stop_app_processes()

        _set_uninstall_status(pct=22, phase="shortcut", msg="正在删除快捷方式…")
        programs = os.path.join(os.environ.get("APPDATA", ""),
                                "Microsoft", "Windows", "Start Menu", "Programs")
        desktop = os.path.join(os.environ.get("USERPROFILE", ""), "OneDrive", "Desktop")
        if not os.path.isdir(desktop):
            desktop = os.path.join(os.environ.get("USERPROFILE", ""), "Desktop")
        folders = [desktop, os.path.join(programs, "Startup"), programs]
        for d in folders:
            links = [name + ".lnk", "卸载 " + name + ".lnk"]
            for old in old_names:
                links += [old + ".lnk", "卸载 " + old + ".lnk"]
            for n in links:
                try:
                    p = os.path.join(d, n)
                    if os.path.exists(p):
                        os.remove(p)
                except Exception:
                    pass
        if programs:
            _sh.rmtree(os.path.join(programs, name), ignore_errors=True)
            for old in old_names:
                _sh.rmtree(os.path.join(programs, old), ignore_errors=True)
        # 兜底：按快捷方式实际指向删除，覆盖下划线版/改名版/任意手动重命名
        _remove_our_shortcuts()
        # 立即刷新桌面，让图标缓存里的旧图标消失
        _refresh_desktop_icons()
        try:
            import winreg
            key = r"Software\Microsoft\Windows\CurrentVersion\Uninstall\SeaWaveLyrics"
            for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
                try: winreg.DeleteKey(hive, key)
                except Exception: pass
        except Exception:
            pass

        _set_uninstall_status(pct=45, phase="delete", msg="正在删除安装文件（约 200MB）…")
        keep = os.path.abspath(sys.executable).lower()
        for root, dirs, files in os.walk(BASE, topdown=False):
            for fn in files:
                p = os.path.join(root, fn)
                if os.path.abspath(p).lower() == keep:
                    continue
                for _ in range(8):
                    try:
                        os.remove(p); break
                    except Exception:
                        time.sleep(0.12)
            for dn in dirs:
                try: os.rmdir(os.path.join(root, dn))
                except Exception: pass
        _set_uninstall_status(pct=88, phase="finalize", msg="正在做最后清理…")

        # 当前进程自己的 exe 还不能删：交给脱离 Job 的 cmd 在本进程退出后删空目录。
        try:
            tmp = os.environ.get("TEMP", r"C:\Windows\Temp")
            cleanup = os.path.join(tmp, "seawave_final_cleanup.cmd")
            running = os.path.join(tmp, "seawave_cleanup_running")
            with open(running, "w", encoding="ascii") as f:
                f.write("1")
            with open(cleanup, "w", encoding="ascii") as f:
                f.write('@echo off\r\n'
                        'ping 127.0.0.1 -n 3 >nul\r\n'
                        'rmdir /S /Q "%s" >nul 2>&1\r\n'
                        'del /F /Q "%s" >nul 2>&1\r\n'
                        'del /F /Q "%%~f0" >nul 2>&1\r\n' % (BASE, running))
            flags = 0x00000008 | 0x00000200 | 0x01000000 | 0x08000000  # DETACHED|NEW_GROUP|BREAKAWAY|NO_WINDOW
            subprocess.Popen(["cmd.exe", "/c", cleanup], cwd=tmp,
                             stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL, close_fds=True,
                             creationflags=flags)
        except Exception:
            pass

        _set_uninstall_status(running=False, ok=True, pct=100, phase="done",
                              msg="卸载完成，正在关闭窗口…")
        time.sleep(1.2)
        _close_console_windows()
        time.sleep(5)
    except Exception as e:
        _set_uninstall_status(running=False, ok=False, pct=100, phase="error",
                              msg="卸载失败：%s" % e)
        time.sleep(5)
    os._exit(0)


def find_node():
    """安装包内自带 node.exe；否则退回 PATH / 常见安装位置。"""
    local = os.path.join(BASE, "node.exe")
    if os.path.exists(local): return local
    try:
        import shutil
        n = shutil.which("node")
        if n: return n
    except Exception:
        pass
    # 兜底路径按当前用户动态构造，不写死本机用户名（换电脑也能用）。
    # 正常情况 BASE/node.exe 已命中，这里只是 node 缺失时的最后退路。
    for p in (os.path.join(os.path.expanduser("~"), ".workbuddy", "binaries", "node",
                           "versions", "22.23.4-6", "node.exe"),
              r"C:\Program Files\nodejs\node.exe"):
        if os.path.exists(p): return p
    return ""
NODE_PATH  = find_node()
FETCH_MJS  = os.path.join(BASE, "_qrc", "fetch.mjs")
PORT       = 18765

_events = []          # 最近自愈事件
_restart_at = {}      # 脚本 -> 上次重启时刻（冷却）
_miss_count = {}      # 脚本 -> 连续心跳过期次数（二次确认，抗误判）
_pb_holder = {}       # SMTC 快照
_hist = []            # 历史趋势（内存快照，供面板画曲线）
_start_t = time.time()  # 启动宽限：头 20s 不做心跳自愈，避免误判其它进程尚未写完首个心跳
_lock = threading.Lock()

def log_event(level, msg):
    try:
        line = "%s [%s] %s" % (time.strftime("%H:%M:%S"), level, msg)
        with _lock:
            _events.append(line)
            if len(_events) > 60: _events.pop(0)
        with open(LOG_PATH, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except Exception:
        pass

# ---------------- SMTC 自读（独立进程，与歌词脚本互不干扰） ----------------
try:
    from winrt.windows.media.control import GlobalSystemMediaTransportControlsSessionManager as SMTCManager
    _HAS_SMTC = True
except Exception:
    _HAS_SMTC = False

_SUPPORTED_PLAYERS = (("QQ音乐", ("qqmusic",)), ("酷狗音乐", ("kugou",)),
                      ("网易云音乐", ("cloudmusic", "netease")))
def _player_name(sid):
    low = (sid or "").lower()
    for label, keys in _SUPPORTED_PLAYERS:
        if any(k in low for k in keys): return label
    return ""

async def _read_pb(mgr):
    """读取三家播放器会话，未知但有活动的会话兜底（兼容版本ID变化）。"""
    fallback = None
    for s in mgr.get_sessions():
        sid = s.source_app_user_model_id or ""
        src = _player_name(sid)
        try:
            info = await s.try_get_media_properties_async()
            title = (info.title or "").strip()
            if not title: continue
            tl = s.get_timeline_properties()
            pos = tl.position.total_seconds() if tl.position else 0.0
            end = tl.end_time.total_seconds() if tl.end_time else 0.0
            st = int(s.get_playback_info().playback_status)
            pb = {"title": title, "artist": (info.artist or "").strip(),
                  "pos": pos, "end": end, "status": st,
                  "source": src or (sid or "其他").split("\\")[-1][:16]}
            if src: return pb
            if fallback is None: fallback = pb
        except Exception:
            continue
    return fallback

def smtc_loop():
    if not _HAS_SMTC: return
    loop = asyncio.new_event_loop(); asyncio.set_event_loop(loop)
    async def run():
        while True:
            try:
                mgr = await SMTCManager.request_async()
                pb = await _read_pb(mgr)
                if pb: _pb_holder["pb"] = pb
            except Exception:
                pass
            await asyncio.sleep(0.5)
    try: loop.run_until_complete(run())
    except Exception: pass
    finally: loop.close()

# ---------------- v1.84 播放进度跳转（seek） ----------------
# 控制台进度条点击/拖动/滚轮/键盘 → POST /api/control {cmd:"seek", target:"player", pos:秒}
# 1) 先看 SMTC 会话是否允许设置进度（is_playback_position_enabled）：允许就直接 try_change_playback_position_async；
# 2) QQ 音乐实测不支持（controls 全 False、try_change 返回 True 但进度不动）：走 UIA 定位底部播放条轨道 →
#    向（可最小化到托盘的）主窗口 SendMessage 鼠标点击：不激活窗口、不抢前台、无弹窗；
#    用内嵌 PowerShell + 原始 IUIAutomation COM（.NET 托管的 System.Windows.Automation 对隐藏窗口取不到子树）。
_SEEK_PS_SRC = r"""# v1.84 QQ Music progress-bar locator (Windows PowerShell 5.1 / .NET Framework, no third-party deps).
# Why raw COM: managed System.Windows.Automation gets 0 descendants for a tray-minimized QQ Music window;
# raw IUIAutomation + RawViewWalker (same path as python uiautomation) still exposes the full tree.
# Find the two bottom-bar time texts (e.g. 01:23 / 02:56) and the track Pane between them,
# map $Frac to a screen point, ScreenToClient it, print one ASCII JSON line:
#   {ok,hwnd,cx,cy,tw,th,cur,dur,nodes}
$ErrorActionPreference = 'Stop'
$src = @'
using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Runtime.InteropServices;
using System.Text;
using System.Text.RegularExpressions;

public static class V171QqProbe
{
    [StructLayout(LayoutKind.Sequential)] public struct RECT { public int Left, Top, Right, Bottom; }
    [StructLayout(LayoutKind.Sequential)] public struct POINT { public int X, Y; }
    [DllImport("user32.dll")] static extern bool SetProcessDPIAware();
    [DllImport("user32.dll")] static extern bool ScreenToClient(IntPtr hWnd, ref POINT lpPoint);

    [ComImport, Guid("30cbe57d-d9d0-452a-ab13-7ac5ac4825ee"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
    interface IUIA
    {
        [PreserveSig] int CompareElements(IntPtr a, IntPtr b, out int same);
        [PreserveSig] int CompareRuntimeIds(IntPtr a, IntPtr b, out int same);
        [PreserveSig] int GetRootElement(out IntPtr root);
        [PreserveSig] int ElementFromHandle(IntPtr hwnd, out IntPtr el);
        [PreserveSig] int D4(IntPtr a, IntPtr b, IntPtr c);
        [PreserveSig] int D5(IntPtr a, IntPtr b);
        [PreserveSig] int D6(IntPtr a, IntPtr b, IntPtr c);
        [PreserveSig] int D7(IntPtr a, IntPtr b, IntPtr c);
        [PreserveSig] int D8(IntPtr a, IntPtr b, IntPtr c);
        [PreserveSig] int D9(IntPtr a, IntPtr b);
        [PreserveSig] int D10(IntPtr a, IntPtr b, IntPtr c);
        [PreserveSig] int D11(IntPtr a, IntPtr b);
        [PreserveSig] int D12(IntPtr a, IntPtr b);
        [PreserveSig] int get_RawViewWalker(out IntPtr walker);
    }

    [UnmanagedFunctionPointer(CallingConvention.StdCall)] delegate int FirstChildDel(IntPtr self, IntPtr el, out IntPtr child);
    [UnmanagedFunctionPointer(CallingConvention.StdCall)] delegate int NextSibDel(IntPtr self, IntPtr el, out IntPtr sibling);
    [UnmanagedFunctionPointer(CallingConvention.StdCall)] delegate int GetIntDel(IntPtr self, out int val);
    [UnmanagedFunctionPointer(CallingConvention.StdCall)] delegate int GetPtrDel(IntPtr self, out IntPtr val);
    [UnmanagedFunctionPointer(CallingConvention.StdCall)] delegate int GetRectDel(IntPtr self, out RECT rect);

    static T Del<T>(IntPtr comObj, int slot) where T : class
    {
        IntPtr vtbl = Marshal.ReadIntPtr(comObj);
        IntPtr fn = Marshal.ReadIntPtr(vtbl, slot * IntPtr.Size);
        return (T)(object)Marshal.GetDelegateForFunctionPointer(fn, typeof(T));
    }

    static string Clean(string s)
    {
        if (s == null) return "";
        StringBuilder sb = new StringBuilder();
        foreach (char c in s) { if (c >= 0x20 && c < 0x7f) sb.Append(c); else sb.Append('?'); }
        return sb.ToString();
    }
    static string Err(string code) { return "{\"ok\":false,\"err\":\"" + Clean(code) + "\"}"; }

    class TextItem { public string Name; public RECT R; }
    class PaneItem { public RECT R; }

    static string NameOf(GetPtrDel fn, IntPtr el)
    {
        IntPtr b = IntPtr.Zero;
        int hr = fn(el, out b);
        if (hr != 0 || b == IntPtr.Zero) return "";
        try { return Marshal.PtrToStringBSTR(b) ?? ""; }
        finally { Marshal.FreeBSTR(b); }
    }

    public static string Probe(double frac)
    {
        try { SetProcessDPIAware(); } catch { }
        Process[] procs = Process.GetProcessesByName("QQMusic");
        if (procs.Length == 0) return Err("noproc");
        IUIA uia;
        try
        {
            Type t = Type.GetTypeFromCLSID(new Guid("ff48dba4-60ef-4201-aa87-54103eef594e"));
            uia = (IUIA)Activator.CreateInstance(t);
        }
        catch (Exception e) { return Err("no_uia:" + e.Message); }
        IntPtr walker = IntPtr.Zero;
        int hr = uia.get_RawViewWalker(out walker);
        if (hr != 0 || walker == IntPtr.Zero) return Err("no_walker");

        FirstChildDel firstChild = Del<FirstChildDel>(walker, 4);
        NextSibDel nextSib = Del<NextSibDel>(walker, 6);
        Regex timeRe = new Regex(@"^\d{1,3}:\d{2}$");

        int totalNodes = 0;
        string dbg = "";
        bool found = false; long bestScore = long.MinValue; long bestHwnd = 0;
        string bestCur = "", bestDur = ""; RECT bestTr = new RECT();

        HashSet<long> seen = new HashSet<long>();
        foreach (Process p in procs)
        {
            IntPtr hw = p.MainWindowHandle;
            if (hw == IntPtr.Zero) { dbg += "nowin;"; continue; }
            long hwKey = hw.ToInt64();
            if (seen.Contains(hwKey)) continue;
            seen.Add(hwKey);
            IntPtr rootEl = IntPtr.Zero;
            hr = uia.ElementFromHandle(hw, out rootEl);
            dbg += "efh=" + hr + "/" + (rootEl != IntPtr.Zero ? 1 : 0) + ";";
            if (hr != 0 || rootEl == IntPtr.Zero) continue;

            // element slots: 21 CurrentControlType, 23 CurrentName, 43 CurrentBoundingRectangle
            GetIntDel getCt = Del<GetIntDel>(rootEl, 21);
            GetPtrDel getName = Del<GetPtrDel>(rootEl, 23);
            GetRectDel getRect = Del<GetRectDel>(rootEl, 43);

            List<TextItem> texts = new List<TextItem>();
            List<PaneItem> panes = new List<PaneItem>();

            Stack<IntPtr> stack = new Stack<IntPtr>();
            IntPtr c0 = IntPtr.Zero;
            int hr0 = firstChild(walker, rootEl, out c0);
            dbg += "fc=" + hr0 + "/" + (c0 != IntPtr.Zero ? 1 : 0) + ";";
            if (hr0 == 0 && c0 != IntPtr.Zero) stack.Push(c0);
            int guard = 0;
            while (stack.Count > 0 && guard < 6000)
            {
                guard++;
                IntPtr el = stack.Pop();
                totalNodes++;
                int ct = 0;
                if (getCt(el, out ct) == 0)
                {
                    if (ct == 50020) // Text
                    {
                        RECT rc;
                        if (getRect(el, out rc) == 0 && rc.Right > rc.Left && rc.Bottom > rc.Top)
                        {
                            string nm = NameOf(getName, el).Trim();
                            if (timeRe.IsMatch(nm)) { TextItem ti = new TextItem(); ti.Name = nm; ti.R = rc; texts.Add(ti); }
                        }
                    }
                    else if (ct == 50033) // Pane
                    {
                        RECT rc;
                        if (getRect(el, out rc) == 0)
                        {
                            int w = rc.Right - rc.Left, h = rc.Bottom - rc.Top;
                            if (w >= 60 && w <= 700 && h >= 6 && h <= 40) { PaneItem pi = new PaneItem(); pi.R = rc; panes.Add(pi); }
                        }
                    }
                }
                IntPtr ch = IntPtr.Zero;
                int hrc = firstChild(walker, el, out ch);
                if (hrc == 0 && ch != IntPtr.Zero) stack.Push(ch);
                IntPtr sib = IntPtr.Zero;
                int hrs = nextSib(walker, el, out sib);
                if (hrs == 0 && sib != IntPtr.Zero) stack.Push(sib);
            }

            if (texts.Count < 2 || panes.Count < 1) { dbg += "t=" + texts.Count + ",p=" + panes.Count + ";"; continue; }
            for (int i = 0; i < texts.Count; i++)
            {
                for (int j = 0; j < texts.Count; j++)
                {
                    if (i == j) continue;
                    TextItem a = texts[i], b = texts[j];
                    if (a.R.Left >= b.R.Left) continue;
                    if (Math.Abs(a.R.Top - b.R.Top) > 6) continue;
                    double cy = ((a.R.Top + a.R.Bottom) / 2.0 + (b.R.Top + b.R.Bottom) / 2.0) / 2.0;
                    PaneItem pick = null;
                    foreach (PaneItem pn in panes)
                    {
                        RECT r = pn.R;
                        if (r.Left < a.R.Right - 4) continue;
                        if (r.Left > a.R.Right + 30) continue;
                        if (r.Right > b.R.Left + 4) continue;
                        if (r.Right < b.R.Left - 30) continue;
                        double pcy = (r.Top + r.Bottom) / 2.0;
                        if (Math.Abs(pcy - cy) > 16) continue;
                        if (pick == null || (r.Right - r.Left) > (pick.R.Right - pick.R.Left)) pick = pn;
                    }
                    if (pick == null) continue;
                    long score = a.R.Top; // bottom-most time pair = bottom player bar
                    if (!found || score > bestScore)
                    {
                        found = true; bestScore = score; bestHwnd = hwKey; bestCur = a.Name; bestDur = b.Name; bestTr = pick.R;
                    }
                }
            }
        }
        if (!found) return Err("noelements:" + totalNodes.ToString() + ":" + dbg);

        double f = frac; if (f < 0.015) f = 0.015; if (f > 0.985) f = 0.985;
        int tw = bestTr.Right - bestTr.Left, th = bestTr.Bottom - bestTr.Top;
        int sx = (int)Math.Round(bestTr.Left + tw * f);
        int sy = (int)Math.Round((bestTr.Top + bestTr.Bottom) / 2.0);
        POINT pt = new POINT(); pt.X = sx; pt.Y = sy;
        ScreenToClient(new IntPtr(bestHwnd), ref pt);
        StringBuilder sb = new StringBuilder();
        sb.Append("{\"ok\":true,\"hwnd\":").Append(bestHwnd)
          .Append(",\"cx\":").Append(pt.X).Append(",\"cy\":").Append(pt.Y)
          .Append(",\"tw\":").Append(tw).Append(",\"th\":").Append(th)
          .Append(",\"cur\":\"").Append(bestCur).Append("\",\"dur\":\"").Append(bestDur)
          .Append("\",\"nodes\":").Append(totalNodes).Append("}");
        return sb.ToString();
    }
}
'@
try {
  Add-Type -TypeDefinition $src -Language CSharp
  Write-Output ([V171QqProbe]::Probe(__FRAC__))
} catch {
  $m = [string]$_.Exception.Message
  $m = ($m -replace '"', "'") -replace '[^\x20-\x7E]', '?'
  Write-Output ('{"ok":false,"err":"compile: ' + $m + '"}')
}"""
_SEEK_PS_CACHE = {"enc": None}


def _powershell_exe():
    p = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32",
                     "WindowsPowerShell", "v1.0", "powershell.exe")
    return p if os.path.exists(p) else "powershell.exe"


def _qq_ui_probe(frac, timeout=14.0):
    """调用内嵌 PowerShell 探针：返回 {ok,hwnd,cx,cy,tw,th,...}；失败 {ok:False,err}。"""
    import base64
    try:
        ps = _SEEK_PS_SRC.replace("__FRAC__", "%.4f" % max(0.0, float(frac)))
        enc = base64.b64encode(ps.encode("utf-16-le")).decode("ascii")
        cmd = [_powershell_exe(), "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
               "-EncodedCommand", enc]
        kw = dict(stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=timeout)
        try:
            r = subprocess.run(cmd, stdin=subprocess.DEVNULL, creationflags=0x08000000, **kw)
        except TypeError:
            r = subprocess.run(cmd, **kw)
        out = (r.stdout or b"").decode("utf-8", "replace").strip().splitlines()
        for line in reversed(out):
            line = line.strip()
            if line.startswith("{") and line.endswith("}"):
                try:
                    return json.loads(line)
                except Exception:
                    pass
        return {"ok": False, "err": "noout"}
    except Exception as e:
        return {"ok": False, "err": "probe:" + str(e)[:80]}


async def _smtc_session():
    """返回 (session, sid) —— 只认三家受支持播放器（QQ 音乐 / 酷狗 / 网易云）。
    v1.84：seek 链路绝不回退到任意会话 —— 否则 QQ 音乐没开时会把浏览器（MSEdge 等）里正在放
    的视频当成"当前播放器"去跳进度。"""
    if not _HAS_SMTC:
        return (None, "")
    mgr = await SMTCManager.request_async()
    for s in mgr.get_sessions():
        sid = s.source_app_user_model_id or ""
        if _player_name(sid):
            return (s, sid)
    return (None, "")


async def _smtc_cur_timeline():
    """返回 (pos_true, end, status, sid) 或 None。pos_true 按 last_updated_time 外推到此刻。"""
    try:
        s, sid = await _smtc_session()
        if s is None:
            return None
        tl = s.get_timeline_properties()
        pos = tl.position.total_seconds() if tl.position else 0.0
        end = tl.end_time.total_seconds() if tl.end_time else 0.0
        st = int(s.get_playback_info().playback_status)
        try:
            lu = tl.last_updated_time.timestamp()
        except Exception:
            lu = 0.0
        raw = pos
        ext = pos + max(0.0, min(8.0, time.time() - lu)) if (st == 4 and lu > 0) else pos
        return (ext, end, st, sid, raw)
    except Exception:
        return None


async def _smtc_try_seek(target):
    """SMTC 原生进度跳转。返回 (status, detail)：status in ok / unsupported / nosession / fail。"""
    try:
        s, sid = await _smtc_session()
        if s is None:
            return ("nosession", "")
        ctrl = s.get_playback_info().controls
        if not bool(getattr(ctrl, "is_playback_position_enabled", False)):
            return ("unsupported", sid)
        ok = await s.try_change_playback_position_async(int(max(0.0, float(target)) * 10_000_000))
        if not ok:
            return ("fail", "SMTC 拒绝跳转")
        for _ in range(4):
            await asyncio.sleep(0.25)
            tl = s.get_timeline_properties()
            p = tl.position.total_seconds() if tl.position else -1.0
            try:
                lu = tl.last_updated_time.timestamp()
                if lu > 0 and int(s.get_playback_info().playback_status) == 4:
                    p = p + max(0.0, min(8.0, time.time() - lu))
            except Exception:
                pass
            if abs(p - target) <= 3.0:
                return ("ok", sid)
        return ("fail", "SMTC 跳转未生效")
    except Exception as e:
        return ("fail", "smtc:" + str(e)[:80])


def _qq_ui_seek(target_pos, end_pos, timeout=8.0):
    """QQ 音乐：UIA 找底部进度条 → 向窗口 SendMessage 鼠标点击 → SMTC 读回验证。返回 (ok, detail)。"""
    try:
        tgt = max(0.0, float(target_pos))
        dur = float(end_pos or 0.0)
        if dur <= 1.0:
            return (False, "duration")
        frac = max(0.015, min(0.985, tgt / dur))
        info = _qq_ui_probe(frac)
        if not info.get("ok"):
            return (False, "uia:" + str(info.get("err", ""))[:60])
        import ctypes
        from ctypes import wintypes
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass
        u = ctypes.windll.user32
        u.SendMessageTimeoutW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM,
                                          wintypes.UINT, wintypes.UINT, ctypes.POINTER(ctypes.c_size_t)]
        u.SendMessageTimeoutW.restype = ctypes.c_size_t
        hwnd = int(info["hwnd"]); x = int(info["cx"]); y = int(info["cy"])
        lp = ((y & 0xFFFF) << 16) | (x & 0xFFFF)
        for msg, wp, wait in ((0x0200, 0, 0.0), (0x0201, 1, 0.05), (0x0202, 0, 0.0)):
            res = ctypes.c_size_t()
            u.SendMessageTimeoutW(hwnd, msg, wp, lp, 2, 800, ctypes.byref(res))
            if wait:
                time.sleep(wait)
        t0 = time.time()
        tc = t0
        i = 0

        def _hit(p, st, now):
            if st not in (4, 5):
                return False
            if st == 4:
                # 播放态：跳转成功后位置会从目标继续往前走，确认窗口按已过时间放宽
                return (tgt - 3.0) <= p <= (tgt + 3.0 + min(max(0.0, now - tc), 20.0))
            return abs(p - tgt) <= 3.0

        while time.time() - t0 < timeout:
            time.sleep(0.25)
            i += 1
            now = time.time()
            # v1.84：优先读守护线程 smtc_loop 定期刷新的 _pb_holder（原始位置，不额外外推），
            # 避免每次轮询都新建 SMTC 会话拖慢确认；每 4 轮再用 _smtc_cur_timeline 复核一次。
            try:
                pb = _pb_holder.get("pb") or {}
                if pb.get("source") == "QQ音乐":
                    if _hit(float(pb.get("pos") or 0.0), int(pb.get("status") or 0), now):
                        return (True, "qq-ui")
            except Exception:
                pass
            if i % 4 == 0:
                cur = None
                try:
                    cur = asyncio.run(_smtc_cur_timeline())
                except Exception:
                    cur = None
                if cur:
                    # QQ 音乐跳转后 last_updated_time 不一定重置，外推值不可靠，只用原始位置
                    raw = cur[4] if len(cur) > 4 else cur[0]
                    if _hit(raw, cur[2], time.time()):
                        return (True, "qq-ui")
        return (False, "unverified")
    except Exception as e:
        return (False, "exc:" + str(e)[:80])


def _do_seek(pos):
    """同步执行一次进度跳转（HTTP 线程里调用）。返回响应 dict。"""
    try:
        if pos is None or isinstance(pos, bool):
            raise ValueError("missing")
        tgt = float(pos)
        if tgt != tgt or tgt in (float("inf"), float("-inf")):
            raise ValueError("not finite")
    except Exception:
        return {"ok": False, "cmd": "seek", "error": "bad pos"}
    if not _HAS_SMTC:
        return {"ok": False, "cmd": "seek", "error": "SMTC 不可用"}
    info = None
    try:
        info = asyncio.run(_smtc_cur_timeline())
    except Exception:
        info = None
    if not info:
        return {"ok": False, "cmd": "seek", "error": "没有检测到播放会话"}
    _pos, end, _st, sid = info[:4]
    if not _player_name(sid):
        return {"ok": False, "cmd": "seek", "error": "当前播放器不支持进度跳转"}
    if end <= 1.0:
        return {"ok": False, "cmd": "seek", "error": "未知歌曲时长"}
    tgt = max(0.0, min(float(end) - 1.0, tgt))
    try:
        ok_s, detail = asyncio.run(_smtc_try_seek(tgt))
    except Exception as e:
        ok_s, detail = ("fail", str(e)[:80])
    via = ""; err = ""
    if ok_s == "ok":
        via = "smtc"
    elif ok_s == "unsupported" and ("qqmusic" in (sid or "").lower()):
        ok_q, detail2 = _qq_ui_seek(tgt, end)
        if ok_q:
            via = "qq-ui"
        else:
            err = detail2
    elif ok_s == "unsupported":
        err = "当前播放器不支持进度跳转"
    else:
        err = detail or "跳转失败"
    if via:
        pos_out = tgt
        if via == "qq-ui":
            # v1.84：QQ 音乐跳转后确认往往滞后几秒（歌曲仍在播放），把"确认时刻的真实位置"返回给控制台，
            # 控制台据此继续外推，避免进度条先跳到目标再猛跳回去。
            try:
                pb = _pb_holder.get("pb") or {}
                p = float(pb.get("pos") or -1.0)
                if pb.get("source") == "QQ音乐" and int(pb.get("status") or 0) in (4, 5) and (tgt - 3.0) <= p <= (tgt + 15.0):
                    pos_out = p
            except Exception:
                pass
            try:
                cur2 = asyncio.run(_smtc_cur_timeline())
                if cur2 and cur2[2] in (4, 5):
                    raw2 = cur2[4] if len(cur2) > 4 else cur2[0]
                    if (tgt - 3.0) <= raw2 <= (tgt + 15.0):
                        pos_out = max(pos_out, raw2)
            except Exception:
                pass
        try:
            log_event("操作", "进度跳转 %.1fs（%s）" % (tgt, via))
        except Exception:
            pass
        return {"ok": True, "cmd": "seek", "pos": round(pos_out, 2), "via": via}
    try:
        log_event("警告", "进度跳转失败 %.1fs：%s" % (tgt, err))
    except Exception:
        pass
    return {"ok": False, "cmd": "seek", "pos": round(tgt, 2), "error": str(err)[:120]}


# ---------------- 只读取样 ----------------
def _read_csv_tail():
    """返回 CSV 最后一行的 dict（按固定列位置，不依赖表头）。"""
    d = {}
    try:
        with open(CSV_PATH, "r", encoding="utf-8") as f:
            lines = f.readlines()
        if len(lines) < 2: return d
        parts = lines[-1].rstrip("\n").split(",")
        keys = ["time","src","track_rate","avg_err","frame_ms","fps","char",
                "local_pos","smtc_pos","playing","rate"]
        for i, k in enumerate(keys):
            if i < len(parts): d[k] = parts[i]
    except Exception:
        pass
    return d

def _read_audio():
    try:
        with open(AUDIO_PATH, "r", encoding="utf-8") as f:
            d = json.load(f)
        return float(d.get("energy", 0)), float(d.get("t", 0))
    except Exception:
        return 0.0, 0.0

def _fresh(path, secs):
    try: return (time.time() - os.path.getmtime(path)) < secs
    except Exception: return False

def _grade(v, good, warn, higher_better=True):
    """按阈值给 ok/warn/error。"""
    if v is None: return "error"
    if higher_better:
        if v >= good: return "ok"
        if v >= warn: return "warn"
        return "error"
    else:
        if v <= good: return "ok"
        if v <= warn: return "warn"
        return "error"

def dim(status, label, value, detail=""):
    return {"status": status, "label": label, "value": value, "detail": detail}

def _active_sync(lpos, spos, pb, playing, energy):
    """监测守护主动修正歌词进度：只在 SMTC 明确前进且歌词确实落后时小步前移。"""
    title = (pb.get("title") or "").strip()
    if not title or lpos != lpos or spos != spos:
        return
    if not (playing or energy > 0.003):
        return
    now = time.time()
    if title != _sync_ctl["song"]:
        _sync_ctl.update(song=title, last_spos=spos, last_send=now, sent=0.0, err=float("nan"))
        return
    prev = _sync_ctl["last_spos"]
    _sync_ctl["last_spos"] = spos
    # SMTC 没前进说明这次读到的还是旧进度，不能拿它当校准依据
    if prev is None or spos <= prev + 0.05:
        return
    if now - _sync_ctl["last_send"] < 2.0:
        return
    err = spos - lpos           # >0 表示歌词本地进度落后于播放进度
    _sync_ctl["err"] = err      # 供面板实时显示
    # SMTC 自带 0.4~1.4s 台阶滞后，"本地领先 SMTC 约 1s"是常态，不能据此放慢。
    # 只有明显偏离常态才在句首微调字速：落后>0.8s 加快、超前>2s 放慢。
    if not (err > 0.8 or err < -2.0):
        return
    if now - _sync_ctl["last_send"] < 3.0:
        return
    try:
        with open(SYNC_ADVANCE_PATH, "w", encoding="utf-8") as f:
            json.dump({"seq": int(now * 1000), "err": round(err, 3),
                       "ts": now, "trust": True}, f, ensure_ascii=False)
        _sync_ctl["last_send"] = now
        _sync_ctl["sent"] += abs(err) * 0.05
        log_event("同步", "句首微调：%s %.2fs" % ("落后加快" if err > 0 else "超前放慢", abs(err)))
    except Exception:
        pass

def sample():
    now = time.time()
    row = _read_csv_tail()
    energy, audio_t = _read_audio()
    pb = dict(_pb_holder.get("pb") or {})

    # 各数值
    src = row.get("src", "-")
    # CSV 的 avg_err_ms 列本就是毫秒值（歌词脚本已乘 1000），这里直接用，单位=毫秒
    try: err = float(row.get("avg_err", "nan"))
    except Exception: err = float("nan")
    try: rate = float(row.get("track_rate", "nan"))
    except Exception: rate = float("nan")
    try: fps = float(row.get("fps", "nan"))
    except Exception: fps = float("nan")
    try: fm = float(row.get("frame_ms", "nan"))
    except Exception: fm = float("nan")
    try: lpos = float(row.get("local_pos", "nan"))
    except Exception: lpos = float("nan")
    try: spos = float(row.get("smtc_pos", "nan"))
    except Exception: spos = float("nan")
    try: playing = int(float(row.get("playing", "0")))
    except Exception: playing = 0
    ch = row.get("char", "")

    # 守护主动校准：像其它播放器一样，发现落后就悄悄把歌词往前推，不只在面板上报红/绿
    _active_sync(lpos, spos, pb, bool(playing), energy)

    # 心跳
    lyric_alive = _fresh(CSV_PATH, 8.0)
    player_alive = _fresh(AUDIO_PATH, 6.0)
    audio_fresh = (now - audio_t) < 2.0 if audio_t > 0 else False

    groups = []

    # 1) 进程层
    groups.append({"name": "进程", "items": [
        dim("ok" if lyric_alive else "error", "歌词进程", "运行中" if lyric_alive else "未运行", "心跳 CSV"),
        dim("ok" if player_alive else "error", "播放器进程", "运行中" if player_alive else "未运行", "心跳 音频状态"),
        dim("ok", "监测守护", "运行中", "本进程"),
    ]})

    # 2) 数据源层
    has_song = bool(pb.get("title"))
    src_txt = pb.get("source") or ""
    groups.append({"name": "数据源", "items": [
        dim("ok" if has_song else "warn", "播放来源", src_txt or "无会话",
            (pb.get("title") or "") + ("  ·  %ss" % int(pb["end"]) if pb.get("end") else "")),
        dim("ok" if has_song else "warn", "SMTC 会话", pb.get("title") or "无会话",
            (pb.get("artist") or "") + ("  ·  %ss" % int(pb["end"]) if pb.get("end") else "")),
        dim("ok" if audio_fresh else "warn", "音频能量", "%.4f" % energy,
            "实时" if audio_fresh else "数据陈旧"),
        dim("ok" if (playing or energy > 0.003) else "warn", "播放裁决",
            "播放中" if (playing or energy > 0.003) else "已暂停", "能量优先"),
    ]})

    # 3) 歌词层
    groups.append({"name": "歌词", "items": [
        dim("ok" if src == "QRC" else ("warn" if src == "LRC" else "error"), "歌词源",
            src, "逐字时间轴" if src == "QRC" else ("按字均分" if src == "LRC" else "未加载")),
        dim("ok" if lyric_alive else "error", "歌词进度", ("%.1fs" % lpos) if lpos == lpos else "-",
            "当前字: %s" % ch),
        dim("ok", "匹配歌名", pb.get("title") or "-", "SMTC 上报，选歌按时长指纹消歧"),
    ]})

    # 4) 同步层（误差单位=毫秒；跟踪率是 SMTC 上报固有命中率，低属正常，不判为故障）
    def err_stat(e):
        if e != e: return "error"
        return _grade(e, 200, 600, higher_better=False)
    groups.append({"name": "同步", "items": [
        dim(err_stat(err), "平均误差", ("%dms" % err) if err == err else "-", "<200ms 为优"),
        dim("ok" if (rate == rate and rate >= 15) else "warn", "跟踪率",
            ("%.0f%%" % rate) if rate == rate else "-", "SMTC 固有命中率，仅供参考"),
        dim("ok" if (lpos != lpos or abs(lpos-spos) < 3) else "warn", "本地/上报差",
            ("%.1fs" % abs(lpos-spos)) if (lpos == lpos and spos == spos) else "-", "本地略领先属正常"),
        dim("ok", "主动校准", ("已前移 %.2fs" % _sync_ctl["sent"]) if _sync_ctl["sent"] > 0 else "监控中",
            ("参考误差 %+.2fs（本地领先为正，正常）" % _sync_ctl["err"]) if _sync_ctl.get("err")==_sync_ctl.get("err") else "监听本地/上报差，落后≥0.5s 才微调"),
    ]})

    # 5) 渲染层（20fps 以上视为流畅）
    groups.append({"name": "渲染", "items": [
        dim(_grade(fps, 20, 12), "帧率", ("%.0f fps" % fps) if fps == fps else "-",
            ("%.0fms/帧" % fm) if fm == fm else ""),
    ]})

    # 6) 环境层
    node_ok = bool(NODE_PATH) and os.path.exists(FETCH_MJS)
    groups.append({"name": "环境", "items": [
        dim("ok" if node_ok else "error", "QRC 解密", "就绪" if node_ok else "缺失", "node + fetch.mjs"),
        dim("ok" if src != "LRC" else "warn", "QQ音乐接口", "正常" if src != "LRC" else "降级中",
            "src=LRC 表示逐字未取到"),
    ]})

    # 整体健康度：只看真正影响「匹配是否正确/程序是否在跑」的关键维度，
    # 跟踪率、本地/上报差这类仅供参考的项不拉低整体状态。
    fatal = [lyric_alive, player_alive, has_song, audio_fresh, node_ok, src in ("QRC", "LRC")]
    key_err = err_stat(err) == "error"
    if not all(fatal) or key_err: overall = "error"
    elif src == "LRC" or err_stat(err) == "warn" or fps == fps and fps < 20: overall = "warn"
    else: overall = "ok"

    # 趋势点（误差秒/跟踪率/帧率/能量），保留最近 90 点
    _hist.append({
        "err": (None if err != err else round(err, 1)),
        "rate": (None if rate != rate else round(rate, 1)),
        "fps": (None if fps != fps else round(fps, 1)),
        "energy": round(energy, 4),
    })
    if len(_hist) > 90: _hist.pop(0)

    # 歌曲元信息 + 进度（歌词层每秒落盘），供控制台顶部播放条使用
    meta = {}
    try:
        with open(META_PATH, "r", encoding="utf-8") as f: meta = json.load(f) or {}
    except Exception:
        pass
    if not meta.get("title"): meta["title"] = pb.get("title") or ""
    if not meta.get("artist"): meta["artist"] = pb.get("artist") or ""
    if not meta.get("duration"): meta["duration"] = pb.get("end", 0.0) or 0.0

    # v1.84：两行歌词状态（歌词进程写入 song_meta.json 的 lyric 字段），由 /state 透传给控制台
    lyric = meta.get("lyric") if isinstance(meta.get("lyric"), dict) else {}

    state = {
        "ts": now,
        "clock": time.strftime("%H:%M:%S"),
        "overall": overall,
        "song": (pb.get("title") or "—") + ((" · " + pb["artist"]) if pb.get("artist") else ""),
        "energy": round(energy, 4),
        "meta": meta,
        "lyric": lyric,
        "groups": groups,
        "events": list(_events),
        "hist": list(_hist),
    }

    # 写状态 JSON + 历史
    try:
        tmp = STATE_PATH + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(state, f, ensure_ascii=False)
        os.replace(tmp, STATE_PATH)
    except Exception:
        pass
    try:
        new = not os.path.exists(HIST_PATH)
        with open(HIST_PATH, "a", encoding="utf-8") as f:
            if new: f.write("ts,overall,src,err_ms,rate,fps,energy,lpos,spos\n")
            f.write("%.1f,%s,%s,%.0f,%.1f,%.1f,%.4f,%.1f,%.1f\n" % (
                now, overall, src,
                0 if err != err else err,
                0 if rate != rate else rate,
                0 if fps != fps else fps,
                energy,
                0 if lpos != lpos else lpos,
                0 if spos != spos else spos))
    except Exception:
        pass

    # 自愈：进程保活（带冷却 + 启动宽限期）
    # 播放器启动要初始化 soundcard loopback，需数秒才写首个心跳；冷却必须给足，
    # 且判定"进程死"要更保守，避免杀进程后设备未释放导致新进程启动即崩。
    if now - _start_t < 25:
        return state
    for script, alive, secs, cool in (
        ("歌词实时联动.py", lyric_alive, 10.0, 60),
        ("音乐播放器.py", player_alive, 15.0, 90),   # 播放器心跳阈值/冷却都更宽松
    ):
        if alive:
            _miss_count[script] = 0
            continue
        last = _restart_at.get(script, 0)
        if now - last < cool:
            continue
        # 二次确认：心跳过期后再连续观察一次仍过期，才动手（抗瞬时卡顿误判）
        miss = _miss_count.get(script, 0) + 1
        _miss_count[script] = miss
        if miss < 2:
            continue
        _miss_count[script] = 0
        _restart_at[script] = now
        log_event("自愈", "%s 心跳连续过期，尝试重启" % script)
        try:
            _kill_script(script)
            time.sleep(1.5)   # 等旧进程释放 loopback 设备
            DETACHED = 0x00000008 | 0x00000200 | 0x01000000  # DETACHED|NEW_GROUP|BREAKAWAY
            exe_name=os.path.basename(sys.executable).lower()
            if exe_name not in ("pythonw.exe","python.exe") and script in _SCRIPT_MODES:
                cmd=[sys.executable,_SCRIPT_MODES[script]]   # 安装包：host.exe lyric/player
            else:
                cmd=[PYW,script]
            subprocess.Popen(cmd, cwd=BASE,
                             stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL, creationflags=DETACHED,
                             close_fds=True)
            log_event("自愈", "%s 已拉起" % script)
        except Exception as e:
            log_event("错误", "重启 %s 失败: %s" % (script, e))

    return state

_SCRIPT_MODES={"歌词实时联动.py":"lyric","音乐播放器.py":"player"}
def _kill_script(script):
    """按命令行精确匹配杀掉对应进程（兼容旧 pythonw 与安装包 host.exe）。
    v1.84：host.exe 不能再按「命令行包含 lyric」粗匹配——安装路径 SeaWaveLyrics.exe 本身就含 Lyric，
    会把播放器/监测守护一起杀掉；改为匹配「可执行文件之后的模式参数 lyric/player」。"""
    try:
        exe_name=os.path.basename(sys.executable).lower()
        mode=_SCRIPT_MODES.get(script,"")
        mypid=int(os.getpid())
        if mode and exe_name not in ("pythonw.exe","python.exe"):
            filt="Name='%s'" % os.path.basename(sys.executable)
            # 匹配：...SeaWaveLyrics.exe" lyric  /  ...SeaWaveLyrics.exe lyric（不匹配路径里的 SeaWaveLyrics）
            ps = ("Get-CimInstance Win32_Process -Filter \"%s\" | "
                  "Where-Object { $_.CommandLine -match '\\.exe\"?\\s+%s(\\s|$)' -and $_.ProcessId -ne %d } | "
                  "ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }" % (filt,mode,mypid))
        else:
            filt="Name='pythonw.exe'"
            ps = ("Get-CimInstance Win32_Process -Filter \"%s\" | "
                  "Where-Object { $_.CommandLine -like '*%s*' -and $_.ProcessId -ne %d } | "
                  "ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }" % (filt,script,mypid))
        exe = r"C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe"
        if not os.path.exists(exe): exe = "powershell"
        subprocess.run([exe, "-NoProfile", "-WindowStyle", "Hidden", "-Command", ps],
                       stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                       stderr=subprocess.DEVNULL, timeout=10,
                       creationflags=0x08000000)  # CREATE_NO_WINDOW：守护自愈不弹黑框
    except Exception:
        pass

# ---------------- HTTP 面板 ----------------
_HTML = None
def _load_html():
    global _HTML
    p = os.path.join(BASE, "监测面板.html")
    try:
        with open(p, "r", encoding="utf-8") as f: _HTML = f.read()
    except Exception:
        _HTML = "<h2>监测面板.html 缺失</h2>"

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs, unquote

# 控制台选项：与歌词脚本保持一致
FONT_LABELS = {
    '龙藏体':'龙藏体 · 手写行书','漓雨手书':'漓雨手书 · 古风毛笔楷行','玄宗行书':'玄宗行书 · 唐风笔墨行书',
    '霞鹜文楷':'霞鹜文楷 · 温润文艺','志莽行书':'志莽行书 · 飘逸洒脱','马善政楷书':'马善政楷书 · 清秀楷体',
    '柳公权楷书':'柳公权楷书 · 骨力清劲柳体',
    # v1.84 方正中华精品字库 22 款（与 歌词实时联动.py FONTS / FONT_LABELS 保持一致）
    '颜真卿楷书':'颜真卿楷书 · 唐楷雄浑颜体','欧阳询楷书':'欧阳询楷书 · 险劲峻拔欧体',
    '褚遂良楷书':'褚遂良楷书 · 空灵清雅褚体','赵孟頫楷书':'赵孟頫楷书 · 圆润流美赵体',
    '灵飞经小楷':'灵飞经小楷 · 钟绍京小楷','文征明小楷':'文征明小楷 · 明代精楷',
    '苏轼行书':'苏轼行书 · 东坡丰腴跌宕','黄庭坚行书':'黄庭坚行书 · 山谷长枪大戟',
    '米芾行书':'米芾行书 · 襄阳痛快刷字','赵佶瘦金书':'赵佶瘦金书 · 宋徽宗瘦金',
    '赵孟頫行书':'赵孟頫行书 · 子昂圆润行书','王献之小楷':'王献之小楷 · 大令洛神小楷',
    '董其昌行书':'董其昌行书 · 香光淡雅行书','王铎行草':'王铎行草 · 觉斯雄强行草',
    '文征明行草':'文征明行草 · 衡山清劲行草','杨凝式行书':'杨凝式行书 · 韭花帖行书',
    '李邕行书':'李邕行书 · 北海碑版行书','孙过庭草书':'孙过庭草书 · 书谱草书（繁）',
    '书体坊米芾行书':'书体坊米芾行书 · 米芾行书（繁）','八大山人行楷':'八大山人行楷 · 八大冷逸行楷',
    '张猛龙碑楷书':'张猛龙碑楷书 · 魏碑方峻','爨宝子碑楷书':'爨宝子碑楷书 · 爨碑古拙',
    # v1.84 仅保留九成宫欧楷（与 歌词实时联动.py FONTS 保持一致）
    '九成宫欧楷':'九成宫欧楷 · 欧阳询楷书',
    '楷体':'楷体 · 经典中文','宋体':'宋体 · 传统印刷','仿宋':'仿宋 · 公文清雅','黑体':'黑体 · 简洁醒目',
    '等线':'等线 · 圆润现代','微软雅黑':'微软雅黑 · 屏幕清晰','思源黑体':'思源黑体 · 现代粗体','思源宋体':'思源宋体 · 典雅宋体',
}
THEME_LABELS = {
    'ink':'月白墨韵 · 墨书朱砂（推荐）','deepblue':'海面琉璃 · 水光倒影',
    'ice':'冰川蓝 · 冰晶霜雪','pearl':'珍珠白 · 月华珠光','gold':'鎏金黄 · 金辉流彩',
    'emerald':'翡翠绿 · 碧玉流光','sakura':'樱花粉 · 落樱缤纷','twilight':'暮光紫 · 星河暮色',
    'sunset':'落日橙 · 熔金晚霞',
}
LAYOUT_LABELS = {'classic':'经典 · 横排双行','scroll':'卷轴 · 题签竖款','minimal':'留白 · 极简题字'}
# v1.84 主题套装：每套主题一键配好 推荐字体 + 版式 + 落款印文
KITS = {
    'ink':{'font':'柳公权楷书','layout':'scroll','seal':'墨'},
    'deepblue':{'font':'柳公权楷书','layout':'classic','seal':'潮'},
    'ice':{'font':'柳公权楷书','layout':'minimal','seal':'霜'},
    'pearl':{'font':'柳公权楷书','layout':'classic','seal':'珠'},
    'gold':{'font':'柳公权楷书','layout':'scroll','seal':'金'},
    'emerald':{'font':'柳公权楷书','layout':'classic','seal':'玉'},
    'sakura':{'font':'柳公权楷书','layout':'minimal','seal':'樱'},
    'twilight':{'font':'柳公权楷书','layout':'classic','seal':'星'},
    'sunset':{'font':'柳公权楷书','layout':'scroll','seal':'霞'},
}
FX_LABELS = {'high':'高 · 全开（填墨/材质/折枝/落笔）','mid':'中 · 精简','low':'低 · 关闭（经典外观）'}
# v1.84 控制台两行歌词预览字体同步：字体名 → 安装目录内字库文件（与 歌词实时联动.py FONTS 的 30 款
# 非系统字库一致；8 款系统字体由浏览器直接用系统字体族名，不走本路由）
FONT_FILES = {
    '龙藏体': 'LongCang_full.ttf', '漓雨手书': 'LiyuShoushu.ttf', '玄宗行书': 'XuanZongTi.otf',
    '霞鹜文楷': 'LXGWWenKai-Medium.ttf', '志莽行书': 'ZhiMangXing_full.ttf', '马善政楷书': 'MaShanZheng_full.ttf',
    '柳公权楷书': 'FZLiuGongQuanKai.ttf',
    '颜真卿楷书': 'FZYanZQKSJF.TTF', '欧阳询楷书': 'FZOuYXKSJF.TTF', '褚遂良楷书': 'FZChuSLKSJW.TTF',
    '赵孟頫楷书': 'FZZhaoMFKSJF.TTF', '灵飞经小楷': 'FZLingFJXKJW.TTF', '文征明小楷': 'FZWenZMXKJW.TTF',
    '苏轼行书': 'FZSuSXSJF.TTF', '黄庭坚行书': 'FZHuangTJXSJF.TTF', '米芾行书': 'FZMiFXSJW.TTF',
    '赵佶瘦金书': 'FZZhaoJSJSJF.TTF', '赵孟頫行书': 'FZZhaoMFXSJF.TTF', '王献之小楷': 'FZWangXZXKJW.TTF',
    '董其昌行书': 'FZDongQCXSJW.TTF', '王铎行草': 'FZWangDXCJF.TTF', '文征明行草': 'FZWenZMXCJF.TTF',
    '杨凝式行书': 'FZYangNSXSJW.TTF', '李邕行书': 'FZLiYXSJW.TTF', '孙过庭草书': 'FZSunGTCSFU.TTF',
    '书体坊米芾行书': 'STFMiFXSFU.TTF', '八大山人行楷': 'FZBaDSRXKJW.TTF', '张猛龙碑楷书': 'FZZhangMLBKSJW.TTF',
    '爨宝子碑楷书': 'FZCuanBZBKSJF.TTF', '九成宫欧楷': 'JiuchenggongOuyangKai_V8_Regular.ttf',
}
def font_file_path(name):
    """v1.84：字体名白名单 → BASE 目录内字库绝对路径；未知字体 / 越界路径返回 None。"""
    fn = FONT_FILES.get(name)
    if not fn or os.path.isabs(fn):
        return None
    base_real = os.path.realpath(BASE)
    fp = os.path.realpath(os.path.join(BASE, fn))
    try:
        if os.path.commonpath([fp, base_real]) != base_real:
            return None
    except Exception:
        return None
    return fp if os.path.isfile(fp) else None
SETTINGS_PATH = os.path.join(BASE, "lyric_settings.json")
LEAD_STATE_PATH = os.path.join(BASE, "lead_auto_state.json")
CONTROL_PATH  = os.path.join(BASE, "_control.json")
PLAYER_CONTROL_PATH = os.path.join(BASE, "_player_control.json")
DEFAULT_CFG = {'main':86,'sub':42,'base_x':205,'base_y':72,'gap':112,'rows':6,
               'theme':'ink','art_style':'classic','font':'柳公权楷书','heart':True,'wave':1.0,'alpha':1.0,'lead':0.0,
               'lead_auto':True,'cfg_ver':10,'layout':'classic','seal':'',
               'fx_level':'high','ornament':True,
               'win_locked':False,'lyric_mode':'classic','two_x':688.0,'two_y':141.0}
_control_counter = 0

class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def _send(self, code, body, ctype):
        data = body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)
    def _json(self, obj, code=200):
        self._send(code, json.dumps(obj, ensure_ascii=False), "application/json; charset=utf-8")
    def do_GET(self):
        u = urlparse(self.path); path = u.path
        if path == "/state":
            # v1.84：/state 透传两行歌词。监测状态 2s 刷一次，这里顺手把歌词进程 0.3s 落盘的
            # song_meta.json（进度/播放态/lyric 快照）合并进来，保证换句换字贴近实时。
            state = {}
            try:
                with open(STATE_PATH, "r", encoding="utf-8") as f: state = json.load(f) or {}
            except Exception:
                state = {}
            try:
                with open(META_PATH, "r", encoding="utf-8") as f: live = json.load(f) or {}
                if isinstance(live, dict) and live:
                    m = state.get("meta") if isinstance(state.get("meta"), dict) else {}
                    for k in ("title", "artist", "pos", "duration", "playing", "char", "ts"):
                        if k in live: m[k] = live[k]
                    state["meta"] = m
                    ly = live.get("lyric")
                    if isinstance(ly, dict): state["lyric"] = ly
            except Exception:
                pass
            self._send(200, json.dumps(state, ensure_ascii=False), "application/json; charset=utf-8")
        elif path == "/api/settings":
            cfg = dict(DEFAULT_CFG)
            try:
                with open(SETTINGS_PATH, "r", encoding="utf-8") as f: cfg.update(json.load(f) or {})
            except Exception: pass
            self._json({"ok":True,"settings":cfg,"fonts":FONT_LABELS,"themes":THEME_LABELS,"kits":KITS,"layouts":LAYOUT_LABELS,"fx_levels":FX_LABELS})
        elif path == "/api/lead_state":
            # v1.84 自动校准提前量的实时状态（歌词进程每秒写一次 lead_auto_state.json）
            st = {}
            try:
                with open(LEAD_STATE_PATH, "r", encoding="utf-8") as f: st = json.load(f) or {}
            except Exception:
                st = {}
            fresh = bool(st) and (time.time() - float(st.get("ts", 0) or 0) < 12.0)
            st["available"] = fresh
            st["ok"] = True
            self._json(st)
        elif path == "/api/uninstall_status":
            with _UNINSTALL_LOCK:
                self._json(dict(_UNINSTALL_STATUS))
        elif path == "/monitor":
            # 详细监测页（从控制台「实时状态」卡片右上角进入）
            try:
                with open(os.path.join(BASE,"监测面板.html"),"r",encoding="utf-8") as f: body=f.read()
            except Exception:
                body="<h2>监测面板.html 缺失</h2>"
            self._send(200, body, "text/html; charset=utf-8")
        elif path.startswith("/fonts/name/"):
            # v1.84 控制台两行歌词预览字体同步：按字体名（白名单）返回安装目录内字库文件
            name = unquote(path[len("/fonts/name/"):])
            fp = font_file_path(name)
            if not fp:
                self._json({"ok": False, "error": "unknown font"}, 404)
            else:
                try:
                    with open(fp, "rb") as f: data = f.read()
                    self.send_response(200)
                    self.send_header("Content-Type", "font/otf" if fp.lower().endswith(".otf") else "font/ttf")
                    self.send_header("Content-Length", str(len(data)))
                    self.send_header("Cache-Control", "max-age=86400")
                    self.end_headers()
                    self.wfile.write(data)
                except Exception:
                    self._json({"ok": False, "error": "font missing"}, 404)
        elif path in ("/fonts/FZLiuGongQuanKai.ttf", "/fonts/LongCang_full.ttf"):
            # v1.84 装饰字体（柳公权楷书）；v1.84 起同路由提供手账铅笔字「龙藏体」LongCang_full.ttf
            try:
                with open(os.path.join(BASE, os.path.basename(path)), "rb") as f: data = f.read()
                self.send_response(200)
                self.send_header("Content-Type", "font/ttf")
                self.send_header("Content-Length", str(len(data)))
                self.send_header("Cache-Control", "max-age=86400")
                self.end_headers()
                self.wfile.write(data)
            except Exception:
                self._json({"ok": False, "error": "font missing"}, 404)
        elif path in ("/api/console", "/"):
            # 精简控制台页面（v1.84 起不再提供监测面板 iframe，根路径也直接进控制台）
            try:
                with open(os.path.join(BASE,"控制台.html"),"r",encoding="utf-8") as f: body=f.read()
            except Exception:
                body="<h2>控制台.html 缺失</h2>"
            self._send(200, body, "text/html; charset=utf-8")
        else:
            self._json({"ok":False,"error":"not found"}, 404)
    def do_POST(self):
        global _control_counter
        u = urlparse(self.path); path = u.path
        try:
            n = int(self.headers.get("Content-Length","0"))
            raw = self.rfile.read(n).decode("utf-8") if n>0 else "{}"
            req = json.loads(raw) if raw else {}
        except Exception:
            req = {}
        if path == "/api/settings":
            cfg = dict(DEFAULT_CFG)
            try:
                with open(SETTINGS_PATH,"r",encoding="utf-8") as f: cfg.update(json.load(f) or {})
            except Exception: pass
            for k in DEFAULT_CFG:
                if k in req: cfg[k]=req[k]
            if cfg.get('art_style') not in ('classic','realistic','gongbi','clay','neon','porcelain'):
                cfg['art_style']='classic'
            try:
                with open(SETTINGS_PATH,"w",encoding="utf-8") as f: json.dump(cfg,f,ensure_ascii=False,indent=1)
                self._send_cmd("reload")   # 通知歌词层重载配置
                self._json({"ok":True,"settings":cfg})
            except Exception as e:
                self._json({"ok":False,"error":str(e)},500)
        elif path == "/api/control":
            cmd = str(req.get("cmd",""))
            target = str(req.get("target","lyric"))  # lyric / player / all
            ok=False
            if cmd in ("show","hide","reload","quit"):
                if target in ("lyric","all"): ok=self._send_cmd(cmd) or ok
                if target in ("player","all") and cmd in ("show","hide","quit"):
                    ok=self._send_player_cmd(cmd) or ok
                self._json({"ok":True,"cmd":cmd,"target":target})
            elif cmd in ("toggle","next","prev"):
                # 播放控制：通过播放器控制文件传给播放器的 SMTC 命令队列
                ok=self._send_player_cmd(cmd)
                self._json({"ok":ok,"cmd":cmd,"target":"player"})
            elif cmd == "seek":
                # v1.84：进度条点击/拖动跳转（SMTC 原生优先；QQ 音乐走 UIA 点击底部进度条）
                self._json(_do_seek(req.get("pos", None)))
            elif cmd == "uninstall":
                # 卸载：先回响应，再由独立线程停全部进程、清理、删文件；页面轮询真实进度。
                with _UNINSTALL_LOCK:
                    if _UNINSTALL_STATUS.get("running"):
                        self._json({"ok":True,"cmd":"uninstall","already":True})
                        return
                    _UNINSTALL_STATUS.update({"running":True,"ok":False,"pct":8,
                                              "phase":"stop","msg":"正在停止程序…"})
                self._json({"ok":True,"cmd":"uninstall"})
                threading.Thread(target=_do_uninstall_py, daemon=True).start()
            else:
                self._json({"ok":False,"error":"unknown cmd"},400)
        else:
            self._json({"ok":False,"error":"not found"},404)
    def _send_cmd(self, cmd):
        global _control_counter
        try:
            _control_counter+=1
            with open(CONTROL_PATH,"w",encoding="utf-8") as f:
                json.dump({"seq":_control_counter,"cmd":cmd},f)
            return True
        except Exception:
            return False
    def _send_player_cmd(self, cmd):
        global _control_counter
        try:
            _control_counter+=1
            with open(PLAYER_CONTROL_PATH,"w",encoding="utf-8") as f:
                json.dump({"seq":_control_counter,"cmd":cmd},f)
            return True
        except Exception:
            return False

def http_loop():
    try:
        srv = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
        srv.serve_forever()
    except Exception as e:
        log_event("错误", "HTTP 面板启动失败: %s" % e)

def main():
    log_event("系统", "统一监测守护启动")
    # v1.84：清理旧版桌面快捷方式用 Edge --app 打开的控制台窗口，它会在任务栏多占一个独立入口
    # （Microsoft Edge · 127.0.0.1/api/console）。新版控制台改为普通浏览器标签页打开，不再产生任务栏图标。
    try:
        threading.Thread(target=lambda: (time.sleep(1.0), _close_console_windows()), daemon=True).start()
    except Exception:
        pass
    threading.Thread(target=smtc_loop, daemon=True, name="smtc-reader").start()
    threading.Thread(target=http_loop, daemon=True, name="http-panel").start()
    # 首次立即采样
    try: sample()
    except Exception: pass
    while True:
        time.sleep(2)
        try: sample()
        except Exception as e: log_event("错误", "采样异常: %s" % e)

if __name__ == "__main__":
    main()
