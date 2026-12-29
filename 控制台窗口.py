# -*- coding: utf-8 -*-
"""v1.60 控制台 · 原生桌面窗口。

用 pywebview（Windows 上走 Edge WebView2 内嵌内核）打开独立应用窗口：
  - 有自己的窗口标题/图标/任务栏按钮，不跳浏览器、没有地址栏；
  - 仍是本地 18765 服务（/api/*、控制台页面全部保留）；
  - 若冻结宿主里 pywebview 装载不了：自动用本机 Python（pythonw）起独立窗口进程；
  - 再不行退回 Edge --app 独立窗口，最后才退回默认浏览器。

v1.60 新增：
  - 单实例：已有「波浪歌词 · 控制台」窗口 → 还原并前置它，本进程直接退出；
  - 几何记忆：窗口位置/大小存同目录 `_console_win.json`，下次按上次的打开（越界/过小会校正）；
  - 防白屏：窗口先 hidden=True 创建，页面 loaded 后再 show()；
  - 日志轮转：`_console_win.log` 超过 256 KB 自动转成 `.1`，只留一份旧档。

v1.83 新增：
  - 控制台窗口设为工具窗口（不占任务栏 / Alt+Tab），任务栏只留桌面播放器 1 个图标；
    设 SEAWAVE_CONSOLE_KEEP_TASKBAR=1 可临时恢复旧行为（回调开关）。

v1.84 变更（任务栏入口 v2 · 控制台主窗口，QQ 音乐式）：
  - 撤掉 v1.83 的「控制台退出任务栏」：控制台窗口回到任务栏，成为唯一入口 ——
    点任务栏图标 / 预览卡 → 窗口放大（还原）↔ 收起（最小化）；
  - 给控制台窗口挂 3 个任务栏缩略图按钮：上一首 / 播放暂停 / 下一首（ITaskbarList3 ThumbBar，
    经 WinForms UI 线程 form.Invoke 装 WndProc 子类收点击，POST /api/control 转发播放器）；
  - 桌面器物小窗（音乐播放器.py）改 WS_EX_TOOLWINDOW 退出任务栏 / Alt+Tab，照常显示可交互；
  - 设 SEAWAVE_TASKENTRY=player 可切回 v1.83 行为（控制台藏任务栏、器物小窗当入口）。

用法：python 控制台窗口.py [url]
"""
import json
import os
import sys
import threading
import time
import urllib.request

BASE = os.path.dirname(os.path.abspath(__file__))
_arg = sys.argv[1] if len(sys.argv) > 1 and sys.argv[1].startswith("http") else None
URL = _arg or os.environ.get("SEAWAVE_CONSOLE_URL") or "http://127.0.0.1:18765/api/console"
TITLE = "波浪歌词 · 控制台"
DETACHED = 0x00000008 | 0x00000200  # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP
WIN_CFG = os.path.join(BASE, "_console_win.json")
LOG_FILE = os.path.join(BASE, "_console_win.log")
LOG_MAX = 256 * 1024
DEF_W, DEF_H = 1440, 1000
MIN_W, MIN_H = 1120, 720
# v1.84 任务栏入口：console（默认）= 控制台主窗口占任务栏 + 缩略图三按钮；player = 回到 v1.83（控制台藏任务栏，器物小窗当入口）
TASK_ENTRY = (os.environ.get("SEAWAVE_TASKENTRY") or "console").strip().lower()


def wait_ready(timeout=20.0):
    """等 18765 的 HTTP 服务起来（最多 timeout 秒）。"""
    base = URL.rsplit("/api/", 1)[0]
    t0 = time.time()
    while time.time() - t0 < timeout:
        try:
            with urllib.request.urlopen(base + "/state", timeout=1) as r:
                if r.status == 200:
                    return True
        except Exception:
            pass
        time.sleep(0.5)
    return False


def _log(msg):
    """写窗口日志；超过 LOG_MAX 先轮转成 .1（只保留一份旧档），避免日志无限增长。"""
    try:
        if os.path.exists(LOG_FILE) and os.path.getsize(LOG_FILE) > LOG_MAX:
            try:
                bak = LOG_FILE + ".1"
                if os.path.exists(bak):
                    os.remove(bak)
                os.replace(LOG_FILE, bak)
            except Exception:
                pass
        with open(LOG_FILE, "a", encoding="utf-8") as f:
            f.write("%s %s\n" % (time.strftime("%m-%d %H:%M:%S"), msg))
    except Exception:
        pass


# ----------------------------------------------------------------------------
# 单实例：已有控制台窗口就把它还原/前置
# ----------------------------------------------------------------------------
def focus_existing():
    """桌面上已有标题为 TITLE 的窗口 → 还原（若最小化）+ 前置，返回 True。"""
    try:
        import ctypes
        u = ctypes.windll.user32
        hwnd = u.FindWindowW(None, TITLE)
        if not hwnd:
            return False
        # v1.85 修复：最小化/隐藏时只 SetForegroundWindow 还原不回来（用户点图标像没反应）
        if u.IsIconic(hwnd):
            u.ShowWindow(hwnd, 9)   # SW_RESTORE
        if not u.IsWindowVisible(hwnd):
            u.ShowWindow(hwnd, 5)   # SW_SHOW
        u.SetWindowPos(hwnd, 0, 0, 0, 0, 0, 0x0001 | 0x0002 | 0x0040 | 0x0004)  # NOSIZE|NOMOVE|SHOWWINDOW|NOZORDER
        try:
            u.SwitchToThisWindow(hwnd, True)
        except Exception:
            pass
        u.SetForegroundWindow(hwnd)
        return True
    except Exception:
        return False


# ----------------------------------------------------------------------------
# v1.85b 修复：控制台从最小化恢复后 WebView2 白屏（米色空白、点不了 → 表现为切不了字体）
#   pywebview 的 WinForms 宿主在最小化时把 WebView2 控件挪到 ~(32000,32000)，
#   恢复时不再重排 → 页面不可见。restored 事件里回到 UI 线程重排控件并唤醒 controller。
# ----------------------------------------------------------------------------
def _webview_heal(win=None):
    try:
        from System import Action
        from System.Drawing import Rectangle
        from webview.platforms import winforms as wf
        inst = getattr(wf.BrowserView, "instances", None) or {}
        form = None
        if win is not None:
            try:
                form = inst.get(getattr(win, "uid", None))
            except Exception:
                form = None
        if form is None:
            try:
                form = list(inst.values())[0] if inst else None
            except Exception:
                form = None
        if form is None:
            return False
        W = wf.WinForms

        def _do():
            try:
                n = int(form.Controls.Count)
                for i in range(n):
                    c = form.Controls[i]
                    tn = ""
                    try:
                        tn = str(c.GetType().Name)
                    except Exception:
                        pass
                    if "WebView" not in tn and not hasattr(c, "CoreWebView2Controller"):
                        continue
                    info = [tn]
                    try:
                        info.append("vis=%s" % bool(c.Visible))
                        info.append("bounds=%s" % str(c.Bounds))
                    except Exception:
                        pass
                    try:
                        c.Dock = W.DockStyle.Fill
                    except Exception as e:
                        info.append("dock_err=%r" % (e,))
                    try:
                        c.Bounds = Rectangle(0, 0, int(form.ClientSize.Width), int(form.ClientSize.Height))
                    except Exception as e:
                        info.append("bounds_err=%r" % (e,))
                    # 关键：Visible 先 False 再 True，触发 WinForms VisibleChanged →
                    # WebView2 内部控制器的 IsVisible 重新下发，把最小化时藏掉的
                    # Chrome_WidgetWin_0 重新显示出来。
                    try:
                        c.Visible = False
                        c.Visible = True
                        info.append("vis_toggled")
                    except Exception as e:
                        info.append("vis_err=%r" % (e,))
                    try:
                        cv = getattr(c, "CoreWebView2", None)
                        info.append("core=%s" % (cv is not None))
                    except Exception as e:
                        info.append("core_err=%r" % (e,))
                    try:
                        c.Invalidate(True)
                        c.Update()
                    except Exception:
                        pass
                    _log("heal state: " + " ".join(info))
                try:
                    form.PerformLayout()
                except Exception:
                    pass
            except Exception as e:
                _log("heal do err %r" % (e,))
            fix_child_windows(form)

        try:
            if hasattr(form, "InvokeRequired") and form.InvokeRequired:
                form.Invoke(Action(_do))
            else:
                _do()
        except Exception as e:
            _log("heal invoke err %r" % (e,))
            _do()
        return True
    except Exception as e:
        _log("heal failed %r" % (e,))
        return False


def fix_child_windows(form=None):
    """兜底：Win32 层面把跑到屏幕外的 WinForms/WebView 子窗口挪回父窗口客户区。"""
    try:
        import ctypes
        from ctypes import wintypes as wt
        u = ctypes.windll.user32
        hwnd = 0
        if form is not None:
            try:
                hwnd = int(form.Handle.ToInt64())
            except Exception:
                hwnd = 0
        if not hwnd:
            hwnd = _find_own_window()
        if not hwnd or not u.IsWindow(hwnd) or u.IsIconic(hwnd):
            return False
        rc = wt.RECT()
        u.GetClientRect(hwnd, ctypes.byref(rc))
        cw, ch = rc.right, rc.bottom
        if cw < 200 or ch < 200:
            return False
        kids = []
        EnumProc = ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)
        u.EnumChildWindows(hwnd, EnumProc(lambda c, l: (kids.append(c), True)[1]), 0)
        moved = False
        for c in kids:
            try:
                if u.GetParent(c) != hwnd:
                    continue
                cls = ctypes.create_unicode_buffer(128)
                u.GetClassNameW(c, cls, 128)
                if not str(cls.value).startswith("WindowsForms10"):
                    continue
                rr = wt.RECT()
                u.GetWindowRect(c, ctypes.byref(rr))
                pr = wt.RECT()
                u.GetWindowRect(hwnd, ctypes.byref(pr))
                off = (rr.left < pr.left - 50 or rr.top < pr.top - 50
                       or rr.right > pr.right + 50 or rr.bottom > pr.bottom + 50)
                if off:
                    u.SetWindowPos(c, 0, 0, 0, cw, ch, SWP_NOZORDER | SWP_NOACTIVATE | SWP_SHOWWINDOW)
                    moved = True
            except Exception:
                pass
        if moved:
            _log("heal: child windows moved back")
        return moved
    except Exception as e:
        _log("fix_child err %r" % (e,))
        return False


def bind_heal(win):
    """最小化/最大化 → 普通：延迟重排 WebView2 与子窗口。"""
    def on_restored(*a):
        def _go():
            for d in (0.05, 0.35, 0.9):
                time.sleep(d)
                try:
                    _webview_heal(win)
                except Exception:
                    pass
        threading.Thread(target=_go, daemon=True).start()
    try:
        win.events.restored += on_restored
    except Exception as e:
        _log("bind_heal failed %r" % (e,))


# ----------------------------------------------------------------------------
# 窗口几何记忆（_console_win.json）
# ----------------------------------------------------------------------------
def _screen_rect():
    """整个虚拟桌面的像素范围 (left, top, right, bottom)。"""
    try:
        import ctypes
        u = ctypes.windll.user32
        vx, vy = u.GetSystemMetrics(76), u.GetSystemMetrics(77)   # SM_XVIRTUALSCREEN / SM_YVIRTUALSCREEN
        vw, vh = u.GetSystemMetrics(78), u.GetSystemMetrics(79)   # SM_CXVIRTUALSCREEN / SM_CYVIRTUALSCREEN
        if vw > 0 and vh > 0:
            return vx, vy, vx + vw, vy + vh
    except Exception:
        pass
    return 0, 0, 1920, 1080


def load_geo():
    """读上次的窗口几何；尺寸夹在 [MIN, 6000]，位置不在任何屏内就只沿用尺寸。"""
    try:
        with open(WIN_CFG, "r", encoding="utf-8") as f:
            g = json.load(f)
        g = g if isinstance(g, dict) else {}
    except Exception:
        return {}
    try:
        w = max(MIN_W, min(int(g.get("w") or DEF_W), 6000))
        h = max(MIN_H, min(int(g.get("h") or DEF_H), 4000))
    except Exception:
        w, h = DEF_W, DEF_H
    out = {"w": w, "h": h}
    try:
        if g.get("x") is not None and g.get("y") is not None:
            x, y = int(g["x"]), int(g["y"])
            l, t, r, b = _screen_rect()
            # 标题栏至少要露出一块（横向 160px、纵向 40px），否则不要这个位置
            if x + w > l + 160 and x < r - 160 and y + 60 > t and y < b - 40:
                out["x"], out["y"] = x, y
    except Exception:
        pass
    return out


def save_geo(geo):
    """原子写入 _console_win.json（先写 .tmp 再 replace）。"""
    try:
        if not geo.get("w") or not geo.get("h"):
            return
        tmp = WIN_CFG + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(geo, f, ensure_ascii=False)
        os.replace(tmp, WIN_CFG)
    except Exception as e:
        _log("save_geo failed: %r" % (e,))


def bind_geo(win):
    """监听窗口 resize / move / maximized / restored / closed，记住"普通态"几何。"""
    st = {"x": None, "y": None, "w": None, "h": None, "max": False, "dirty": False}
    lock = threading.Lock()

    def _flush():
        with lock:
            if not st["dirty"]:
                return
            st["dirty"] = False
            g = {"w": st["w"], "h": st["h"]}
            if st["x"] is not None and st["y"] is not None:
                g["x"], g["y"] = st["x"], st["y"]
            save_geo(g)

    def on_resize(*a):
        if st["max"]:
            return
        try:
            w, h = (int(a[0]), int(a[1])) if len(a) >= 2 else (int(win.width), int(win.height))
        except Exception:
            return
        if w >= MIN_W and h >= MIN_H:
            st["w"], st["h"], st["dirty"] = w, h, True

    def on_move(*a):
        if st["max"]:
            return
        try:
            x, y = (int(a[0]), int(a[1])) if len(a) >= 2 else (int(win.x), int(win.y))
        except Exception:
            return
        st["x"], st["y"], st["dirty"] = x, y, True

    def on_max(*a):
        st["max"] = True

    def on_restore(*a):
        st["max"] = False

    def on_closed(*a):
        _flush()

    for name, fn in (("resized", on_resize), ("moved", on_move), ("maximized", on_max),
                     ("restored", on_restore), ("closed", on_closed)):
        try:
            getattr(win.events, name).__iadd__(fn)
        except Exception:
            pass
    return st


def spawn_external():
    """冻结的宿主 exe 里 pythonnet 加载不了：用本机装有 pywebview 的 pythonw 另起窗口进程。"""
    if os.environ.get("SEAWAVE_CONSOLE_SPAWNED") or not getattr(sys, "frozen", False):
        return False
    here = os.path.abspath(__file__)
    cands = [
        os.environ.get("SEAWAVE_PYTHONW"),
        os.path.join(BASE, "_runtime", "pythonw.exe"),
        r"C:\Users\x\.workbuddy\binaries\python\versions\3.13.12\pythonw.exe",
    ]
    try:
        import shutil
        cands += [shutil.which("pythonw"), shutil.which("python")]
    except Exception:
        pass
    try:
        import subprocess
    except Exception:
        return False
    for c in cands:
        if c and os.path.exists(c):
            try:
                # 用干净环境启动（宿主 exe 的 PATH/PYTHON* 是 PyInstaller 改过的，会让外部 python 加载错运行时）
                keep = ("SYSTEMROOT", "WINDIR", "SYSTEMDRIVE", "TEMP", "TMP", "USERPROFILE", "APPDATA",
                        "LOCALAPPDATA", "PROGRAMDATA", "COMSPEC", "PATHEXT", "NUMBER_OF_PROCESSORS",
                        "PROCESSOR_ARCHITECTURE", "OS", "COMPUTERNAME", "USERNAME")
                env = {k: v for k, v in os.environ.items() if k.upper() in keep}
                env["PATH"] = r"C:\Windows\System32;C:\Windows;C:\Windows\System32\Wbem"
                env["SEAWAVE_CONSOLE_SPAWNED"] = "1"
                p = subprocess.Popen([c, here, URL], cwd=BASE, env=env,
                                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                     creationflags=DETACHED, close_fds=True)
                _log("spawned pid=%s via %s" % (p.pid, c))
                return True
            except Exception as e:
                _log("spawn fail %s: %r" % (c, e))
    _log("no python candidate for " + here + " BASE=" + BASE)
    return False


def run_fallback():
    """没有 WebView2/pywebview 时的退路：Edge --app 独立窗口（无地址栏），最后才是浏览器。"""
    edge = None
    for p in (r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
              r"C:\Program Files\Microsoft\Edge\Application\msedge.exe"):
        if os.path.exists(p):
            edge = p
            break
    if edge:
        try:
            import subprocess
            profile = os.path.join(BASE, "_console_edge_profile")
            geo = load_geo()
            subprocess.Popen([edge, "--app=" + URL, "--user-data-dir=" + profile,
                              "--window-size=%d,%d" % (geo.get("w", DEF_W), geo.get("h", DEF_H)),
                              "--no-first-run", "--no-default-browser-check"],
                             stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                             creationflags=DETACHED, close_fds=True)
            return
        except Exception:
            pass
    try:
        import webbrowser
        webbrowser.open(URL, new=2)
    except Exception:
        pass


# ----------------------------------------------------------------------------
# v1.83：控制台窗口不再占任务栏（只保留桌面播放器 1 个任务栏入口）
#   设成工具窗口 WS_EX_TOOLWINDOW（去掉 WS_EX_APPWINDOW）→ 任务栏按钮和 Alt+Tab 条目消失。
#   窗口本体 / 标题栏 / 页面 / 最小化 / 关闭都不变；开始菜单快捷方式再点一次，
#   focus_existing() 仍能把窗口还原前置（FindWindowW 按标题找窗，不受影响）。
#   环境变量 SEAWAVE_CONSOLE_KEEP_TASKBAR=1 可临时恢复旧的「占任务栏」行为（回调开关）。
# ----------------------------------------------------------------------------
WS_EX_TOOLWINDOW = 0x00000080
WS_EX_APPWINDOW = 0x00040000
GWL_EXSTYLE = -20
SW_HIDE = 0
SW_SHOWNOACTIVATE = 4
SW_SHOWMINNOACTIVE = 7
SWP_NOSIZE = 0x0001
SWP_NOMOVE = 0x0002
SWP_NOZORDER = 0x0004
SWP_NOACTIVATE = 0x0010
SWP_FRAMECHANGED = 0x0020


def _find_own_window():
    """按「本进程 PID + 标题 == TITLE」找控制台顶层窗口（隐藏/最小化状态都能找到）。"""
    try:
        import ctypes
        from ctypes import wintypes as wt
        u = ctypes.windll.user32
        mypid = os.getpid()
        found = []
        EnumProc = ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)

        def cb(hwnd, lparam):
            pid = wt.DWORD(0)
            u.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            if pid.value == mypid:
                buf = ctypes.create_unicode_buffer(256)
                u.GetWindowTextW(hwnd, buf, 256)
                if buf.value == TITLE:
                    found.append(hwnd)
            return True

        u.EnumWindows(EnumProc(cb), 0)
        return found[0] if found else None
    except Exception:
        return None


def _hide_from_taskbar(retry=3, delay=0.3):
    """把控制台窗口设成工具窗口 → 从任务栏 / Alt+Tab 消失；失败静默跳过（fail-open）。"""
    if os.environ.get("SEAWAVE_CONSOLE_KEEP_TASKBAR"):
        return False
    try:
        import ctypes
        u = ctypes.windll.user32
        for _ in range(max(1, retry)):
            hwnd = _find_own_window()
            if hwnd:
                ex = u.GetWindowLongW(hwnd, GWL_EXSTYLE)
                if ex & WS_EX_TOOLWINDOW:
                    return True
                visible = bool(u.IsWindowVisible(hwnd))
                iconic = bool(u.IsIconic(hwnd))
                if visible:
                    u.ShowWindow(hwnd, SW_HIDE)
                u.SetWindowLongW(hwnd, GWL_EXSTYLE, (ex & ~WS_EX_APPWINDOW) | WS_EX_TOOLWINDOW)
                u.SetWindowPos(hwnd, 0, 0, 0, 0, 0,
                               SWP_NOMOVE | SWP_NOSIZE | SWP_NOZORDER | SWP_NOACTIVATE | SWP_FRAMECHANGED)
                if visible:
                    u.ShowWindow(hwnd, SW_SHOWMINNOACTIVE if iconic else SW_SHOWNOACTIVATE)
                _log("taskbar: hidden hwnd=%s visible=%s iconic=%s ex=0x%X->0x%X" % (
                    hwnd, visible, iconic, ex, u.GetWindowLongW(hwnd, GWL_EXSTYLE)))
                return True
            time.sleep(delay)
        _log("taskbar: console window not found, keep taskbar entry")
    except Exception as e:
        _log("taskbar: hide failed: %r" % (e,))
    return False


# ----------------------------------------------------------------------------
# v1.84：任务栏入口 = 控制台主窗口（QQ 音乐式）
#   · 控制台窗口回到任务栏：点图标 / 预览卡 → 放大（还原）↔ 收起（最小化）；
#   · 悬停预览卡挂 3 个缩略图按钮：上一首 / 播放暂停 / 下一首（ITaskbarList3 ThumbBar）；
#   · pywebview 的 WinForms 窗口跑在独立 UI 线程：跨线程 SetWindowSubclass 返回 FALSE，
#     必须 form.Invoke(Action(...)) 回 UI 线程装子类（探针 _ui提案\_v184\probe_console_thumbbar.py 已验证）；
#   · 按钮点击（WM_COMMAND, THBN_CLICKED）→ POST /api/control（与页面顶部播放条同一通道）→ 播放器 0.3s 内执行；
#   · 播/停状态每 2s 读一次 /state 的 meta.playing → ThumbBarUpdateButtons 换 播放/暂停 图标与提示；
#   · Explorer 重启后窗口会再收到 TaskbarButtonCreated → 自动重挂；任何一步失败都 fail-open（不挡开窗）。
# ----------------------------------------------------------------------------
_base_api = URL.rsplit("/api/", 1)[0] if "/api/" in URL else "http://127.0.0.1:18765"
_CTL_API = _base_api + "/api/control"
_STATE_API = _base_api + "/state"
WM_COMMAND = 0x0111
_THBN_CLICKED = 0x1800
_TBM = {"obj": None, "hwnd": None, "cb": None, "installed": False, "added": False,
        "playing": None, "pending": 0.0, "watch": False, "icons": {}}
try:
    import ctypes as _ct
    from ctypes import wintypes as _wt
    _u32 = _ct.windll.user32
    _ole32 = _ct.windll.ole32
    _ct32 = _ct.windll.comctl32
    _TASKBAR_BTN_CREATED = _u32.RegisterWindowMessageW("TaskbarButtonCreated")
    _SUBCLASSPROC = _ct.WINFUNCTYPE(_ct.c_ssize_t, _wt.HWND, _wt.UINT, _wt.WPARAM, _wt.LPARAM,
                                    _ct.c_size_t, _ct.c_size_t)

    class _GUID(_ct.Structure):
        _fields_ = [("Data1", _wt.DWORD), ("Data2", _wt.WORD), ("Data3", _wt.WORD), ("Data4", _ct.c_ubyte * 8)]

    def _mk_guid(sx):
        import uuid
        u = uuid.UUID(sx)
        g = _GUID()
        g.Data1 = u.time_low
        g.Data2 = u.time_mid
        g.Data3 = u.time_hi_version
        for i, b in enumerate(u.bytes[8:]):
            g.Data4[i] = b
        return g

    _CLSID_TaskbarList = _mk_guid("56FDF344-FD6D-11d0-958A-006097C9A090")
    _IID_ITaskbarList3 = _mk_guid("EA1AFB91-9E28-4B86-90E9-9E9F8A5EEFAF")

    class _THUMBBUTTON(_ct.Structure):
        # shobjidl_core.h：DWORD dwMask; UINT iId; UINT iBitmap; HICON hIcon; WCHAR szTip[260]; UINT dwFlags;
        # 字段顺序必须与 Win32 完全一致（v1.53 教训：写错会让 Explorer failfast）
        _fields_ = [("dwMask", _wt.DWORD), ("iId", _wt.UINT), ("iBitmap", _wt.UINT),
                    ("hIcon", _wt.HICON), ("szTip", _wt.WCHAR * 260), ("dwFlags", _wt.UINT)]

    def _com_vt(p, idx, restype, argtypes):
        vt = _ct.cast(p, _ct.POINTER(_ct.POINTER(_ct.c_void_p))).contents
        return _ct.WINFUNCTYPE(restype, _ct.c_void_p, *argtypes)(vt[idx])

    _ole32.CoInitialize.argtypes = [_ct.c_void_p]
    _ole32.CoInitialize.restype = _ct.c_long
    _ole32.CoCreateInstance.argtypes = [_ct.POINTER(_GUID), _ct.c_void_p, _wt.DWORD,
                                        _ct.POINTER(_GUID), _ct.POINTER(_ct.c_void_p)]
    _ole32.CoCreateInstance.restype = _ct.c_long
    _u32.LoadImageW.argtypes = [_wt.HINSTANCE, _wt.LPCWSTR, _wt.UINT, _ct.c_int, _ct.c_int, _wt.UINT]
    _u32.LoadImageW.restype = _wt.HICON
    _ct32.SetWindowSubclass.argtypes = [_wt.HWND, _SUBCLASSPROC, _ct.c_size_t, _ct.c_size_t]
    _ct32.SetWindowSubclass.restype = _wt.BOOL
    _ct32.DefSubclassProc.argtypes = [_wt.HWND, _wt.UINT, _wt.WPARAM, _wt.LPARAM]
    _ct32.DefSubclassProc.restype = _ct.c_ssize_t
    _WIN32_TB = True
except Exception:
    _WIN32_TB = False


def _tb_icon_color():
    """缩略图按钮图标颜色跟随系统浅色/深色主题（浅色用深墨色，深色用白色）。"""
    light = True
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                            r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize") as k:
            light = bool(winreg.QueryValueEx(k, "AppsUseLightTheme")[0])
    except Exception:
        light = True
    return (28, 38, 52, 255) if light else (255, 255, 255, 255)


def _tb_icon_img(kind, sz=32):
    """与 音乐播放器.py 同一套 32×32 图标字形（上一首 / 播放 / 暂停 / 下一首）。"""
    from PIL import Image, ImageDraw
    S = sz * 4
    im = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    Wc = _tb_icon_color()
    if kind == "prev":
        d.rounded_rectangle([0.14 * S, 0.22 * S, 0.25 * S, 0.78 * S], radius=0.05 * S, fill=Wc)
        d.polygon([(0.88 * S, 0.22 * S), (0.88 * S, 0.78 * S), (0.36 * S, 0.50 * S)], fill=Wc)
    elif kind == "next":
        d.rounded_rectangle([0.75 * S, 0.22 * S, 0.86 * S, 0.78 * S], radius=0.05 * S, fill=Wc)
        d.polygon([(0.12 * S, 0.22 * S), (0.12 * S, 0.78 * S), (0.64 * S, 0.50 * S)], fill=Wc)
    elif kind == "play":
        d.polygon([(0.30 * S, 0.18 * S), (0.30 * S, 0.82 * S), (0.84 * S, 0.50 * S)], fill=Wc)
    else:
        d.rounded_rectangle([0.27 * S, 0.20 * S, 0.43 * S, 0.80 * S], radius=0.06 * S, fill=Wc)
        d.rounded_rectangle([0.57 * S, 0.20 * S, 0.73 * S, 0.80 * S], radius=0.06 * S, fill=Wc)
    return im.resize((sz, sz), Image.Resampling.LANCZOS)


def _tb_icons():
    """写 _tb_icons/tb_*.ico 再 LoadImageW 由系统解码（与播放器同一目录同一套文件）。"""
    if _TBM.get("icons"):
        return _TBM["icons"]
    idir = os.path.join(BASE, "_tb_icons")
    try:
        os.makedirs(idir, exist_ok=True)
    except Exception:
        pass
    for k in ("prev", "play", "pause", "next"):
        _TBM["icons"][k] = None
        try:
            p = os.path.join(idir, "tb_%s.ico" % k)
            _tb_icon_img(k, 32).save(p, format="ICO", sizes=[(32, 32)])
            h = _u32.LoadImageW(None, p, 1, 32, 32, 0x00000010)  # IMAGE_ICON, LR_LOADFROMFILE
            if h:
                _TBM["icons"][k] = h
        except Exception:
            pass
    return _TBM["icons"]


def _tb_make_buttons(playing):
    ic = _tb_icons()
    specs = [(1, "prev", "上一首"), (2, "pause" if playing else "play", "暂停" if playing else "播放"),
             (3, "next", "下一首")]
    arr = (_THUMBBUTTON * len(specs))()
    for i, (bid, kind, tip) in enumerate(specs):
        arr[i].dwMask = 0x2 | 0x4 | 0x8      # THB_ICON | THB_TOOLTIP | THB_FLAGS
        arr[i].dwFlags = 0
        arr[i].iId = bid
        arr[i].hIcon = ic.get(kind)
        arr[i].szTip = tip
    return arr


def _tb_obj():
    if _TBM["obj"] is not None:
        return _TBM["obj"]
    try:
        _ole32.CoInitialize(None)
        p = _ct.c_void_p()
        hr = _ole32.CoCreateInstance(_ct.byref(_CLSID_TaskbarList), None, 1,
                                     _ct.byref(_IID_ITaskbarList3), _ct.byref(p))
        if hr != 0 or not p.value:
            _log("thumbbar: CoCreateInstance hr=0x%X" % (hr & 0xFFFFFFFF))
            return None
        _com_vt(p, 3, _ct.c_long, [])(p)   # ITaskbarList::HrInit
        _TBM["obj"] = p
    except Exception as e:
        _log("thumbbar: obj failed %r" % (e,))
        _TBM["obj"] = None
    return _TBM["obj"]


def _tb_add():
    """给控制台窗口挂 3 个缩略图按钮（ThumbBarAddButtons，vtable 15）。"""
    if _TBM["added"]:
        return True
    hwnd = _TBM.get("hwnd")
    tb = _tb_obj()
    if not tb or not hwnd:
        return False
    try:
        arr = _tb_make_buttons(bool(_TBM.get("playing")))
        hr = _com_vt(tb, 15, _ct.c_long, [_wt.HWND, _wt.UINT, _ct.c_void_p])(
            tb, hwnd, 3, _ct.cast(arr, _ct.c_void_p))
        _TBM["added"] = (hr == 0)
        if hr == 0:
            _TBM["playing"] = bool(_TBM.get("playing"))
        _log("thumbbar: add hwnd=%s hr=0x%X added=%s" % (hwnd, hr & 0xFFFFFFFF, _TBM["added"]))
        return _TBM["added"]
    except Exception as e:
        _log("thumbbar: add failed %r" % (e,))
        return False


def _tb_update(playing):
    """播放状态变化时换 播放/暂停 图标与提示（ThumbBarUpdateButtons，vtable 16）。"""
    if not _TBM["added"]:
        return
    if _TBM["playing"] == bool(playing):
        return
    tb = _TBM.get("obj")
    hwnd = _TBM.get("hwnd")
    if not tb or not hwnd:
        return
    try:
        arr = _tb_make_buttons(bool(playing))
        hr = _com_vt(tb, 16, _ct.c_long, [_wt.HWND, _wt.UINT, _ct.c_void_p])(
            tb, hwnd, 3, _ct.cast(arr, _ct.c_void_p))
        if hr == 0:
            _TBM["playing"] = bool(playing)
    except Exception:
        pass


def _tb_send_cmd(cmd):
    """按钮点击 → POST /api/control（后台线程，别卡 UI 线程）。"""
    def run():
        try:
            data = json.dumps({"cmd": cmd}).encode("utf-8")
            req = urllib.request.Request(_CTL_API, data=data, headers={"Content-Type": "application/json"})
            with urllib.request.urlopen(req, timeout=3) as r:
                _log("thumbbar: cmd=%s -> %s" % (cmd, r.status))
        except Exception as e:
            _log("thumbbar: cmd=%s failed %r" % (cmd, e))
    threading.Thread(target=run, daemon=True).start()


def _tb_watch_loop():
    """每 2s 读一次 /state 的 meta.playing，同步 播放/暂停 按钮图标。"""
    while True:
        try:
            with urllib.request.urlopen(_STATE_API, timeout=2) as r:
                st = json.loads(r.read().decode("utf-8"))
            pl = (st.get("meta") or {}).get("playing")
            if isinstance(pl, bool):
                _tb_update(pl)
        except Exception:
            pass
        time.sleep(2.0)


def _tb_start_watch():
    if _TBM.get("watch"):
        return
    _TBM["watch"] = True
    threading.Thread(target=_tb_watch_loop, daemon=True).start()


def _tb_add_later(delay=0.35):
    """TaskbarButtonCreated 到达后延迟挂按钮（Explorer 刚重建任务栏时留一点稳定时间），失败重试。"""
    time.sleep(delay)
    for _ in range(4):
        if _tb_add():
            _tb_start_watch()
            return
        time.sleep(0.5)


def _tb_subclass(hwnd, msg, wparam, lparam, uid, refdata):
    """控制台窗口的 WndProc 子类：只拦 TaskbarButtonCreated 与缩略图按钮点击，其余原样透传。"""
    try:
        if msg == _TASKBAR_BTN_CREATED:
            _TBM["pending"] = time.monotonic()
            _TBM["added"] = False
            _log("thumbbar: TaskbarButtonCreated hwnd=%s" % hwnd)
            threading.Thread(target=_tb_add_later, args=(0.35,), daemon=True).start()
            return 0
        if msg == WM_COMMAND:
            hi = (wparam >> 16) & 0xFFFF
            bid = wparam & 0xFFFF
            if hi == _THBN_CLICKED and bid in (1, 2, 3):
                _tb_send_cmd({1: "prev", 2: "toggle", 3: "next"}[bid])
                return 0
    except Exception as e:
        _log("thumbbar: subclass err %r" % (e,))
    return _ct32.DefSubclassProc(hwnd, msg, wparam, lparam)


def _tb_install(win, hwnd):
    """给控制台窗口装 WndProc 子类。

    pywebview 的 WinForms 窗口跑在独立 STA UI 线程（app.Run）；从别的线程直接调
    SetWindowSubclass 会返回 FALSE。这里经 form.Invoke(Action(...)) 回到 UI 线程再装。
    """
    if not _WIN32_TB:
        _log("thumbbar: win32 types unavailable")
        return False
    try:
        cb = _SUBCLASSPROC(_tb_subclass)
        _TBM["cb"] = cb        # 保持引用，防 GC
        res = {"ok": False, "via": "direct"}
        try:
            from System import Action
            from webview.platforms import winforms as wf
            inst = getattr(wf.BrowserView, "instances", None) or {}
            form = None
            if hasattr(inst, "get"):
                form = inst.get(getattr(win, "uid", None))
            if form is None and inst:
                try:
                    form = list(inst.values())[0]
                except Exception:
                    form = None
            if form is not None and hasattr(form, "Invoke"):
                res["via"] = "ui-invoke"
                form.Invoke(Action(lambda: res.__setitem__("ok", bool(_ct32.SetWindowSubclass(hwnd, cb, 1, 0)))))
            else:
                res["ok"] = bool(_ct32.SetWindowSubclass(hwnd, cb, 1, 0))
        except Exception as e:
            _log("thumbbar: ui-invoke failed %r, try direct" % (e,))
            res["ok"] = bool(_ct32.SetWindowSubclass(hwnd, cb, 1, 0))
        _TBM["installed"] = res["ok"]
        _TBM["hwnd"] = hwnd
        _log("thumbbar: subclass installed=%s via=%s hwnd=%s" % (res["ok"], res["via"], hwnd))
        return res["ok"]
    except Exception as e:
        _log("thumbbar: install failed %r" % (e,))
        return False


def _reveal(win):
    """hidden 创建后：等页面 loaded（最多 6 秒）再显示，避免先闪一下白底窗口。"""
    ok = False
    try:
        ok = bool(win.events.loaded.wait(6))
    except Exception:
        ok = False
    time.sleep(0.05 if ok else 0.25)

    if TASK_ENTRY == "player":
        # v1.83 旧行为（回调开关 SEAWAVE_TASKENTRY=player）：控制台退出任务栏，器物小窗当唯一入口
        _hide_from_taskbar()
        try:
            win.show()
            _log("shown (page loaded=%s)" % ok)
        except Exception as e:
            _log("show failed: %r" % (e,))
        _hide_from_taskbar(retry=2, delay=0.25)
        return

    # v1.84：控制台 = 任务栏主窗口（普通窗口）——show 之前先在 UI 线程装好子类，第一次挂任务栏按钮就能收到消息
    hwnd = None
    for _ in range(30):        # 最多等 3s 让窗口句柄就绪
        hwnd = _find_own_window()
        if hwnd:
            break
        time.sleep(0.1)
    if hwnd:
        _tb_install(win, hwnd)
    else:
        _log("thumbbar: own window not found before show")
    try:
        win.show()
        _log("shown (page loaded=%s)" % ok)
    except Exception as e:
        _log("show failed: %r" % (e,))
    if hwnd and _TBM.get("installed"):
        def _after_show():
            # 等 TaskbarButtonCreated（收到就 0.35s 后挂）；1.2s 等不到也兜底直接挂
            t0 = time.monotonic()
            while time.monotonic() - t0 < 1.2 and not _TBM.get("pending"):
                time.sleep(0.05)
            for _ in range(4):
                if _tb_add():
                    _tb_start_watch()
                    return
                time.sleep(0.5)
            _log("thumbbar: add gave up (fail-open)")
        threading.Thread(target=_after_show, daemon=True).start()


def main():
    wait_ready()
    if focus_existing():
        _log("single-instance: focused existing window")
        return
    try:
        import webview
    except Exception as e:
        _log("import webview failed: %r frozen=%s" % (e, getattr(sys, "frozen", False)))
        if spawn_external():
            return
        run_fallback()
        return
    # 注意：pywebview 的 icon 只接受真正的 .ico（传 png 会被 System.Drawing.Icon 拒绝并直接崩掉进程）
    icon = os.path.join(BASE, "app_icon.ico")
    if not os.path.exists(icon):
        icon = None
    storage = os.path.join(BASE, "_webview")
    geo = load_geo()
    try:
        try:
            import ctypes
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("SeaWaveLyrics.Console")
        except Exception:
            pass
        win = webview.create_window(
            TITLE, URL,
            width=geo.get("w", DEF_W), height=geo.get("h", DEF_H),
            x=geo.get("x"), y=geo.get("y"),
            min_size=(MIN_W, MIN_H), background_color="#f7efe0", text_select=False,
            hidden=True,
        )
        bind_geo(win)
        bind_heal(win)
        _log("create_window geo=%s url=%s" % (geo, URL))
        webview.start(_reveal, (win,), gui="edgechromium", private_mode=False, storage_path=storage,
                      icon=icon if os.path.exists(icon) else None)
    except Exception as e:
        _log("webview start failed: %r frozen=%s" % (e, getattr(sys, "frozen", False)))
        if spawn_external():
            return
        run_fallback()


if __name__ == "__main__":
    main()