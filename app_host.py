# -*- coding: utf-8 -*-
"""浪里个浪歌词一体机宿主：一个 exe 按参数运行歌词 / 播放器 / 监测守护。

用法：
  海浪歌词.exe            -> 启动器：拉起歌词、播放器、统一监测
  海浪歌词.exe lyric      -> 运行歌词实时联动.py
  海浪歌词.exe player     -> 运行音乐播放器.py
  海浪歌词.exe monitor    -> 运行统一监测.pyw
  海浪歌词.exe desktop    -> 启动全套并打开控制台原生窗口（桌面/开始菜单快捷方式用；开机自启走无参数静默）
  海浪歌词.exe selftest   -> 宿主自检（winrt / soundcard / numpy / PIL / fontTools 能否导入）

所有脚本都放在 exe 同目录，配置文件也写同目录，安装包卸载/迁移很干净。
"""
import os
import runpy
import subprocess
import sys
import time

BASE = os.path.dirname(os.path.abspath(sys.executable))
SCRIPTS = {
    "lyric": "歌词实时联动.py",
    "player": "音乐播放器.py",
    "monitor": "统一监测.pyw",
}
DETACHED = 0x00000008 | 0x00000200 | 0x01000000  # DETACHED | NEW_GROUP | BREAKAWAY_FROM_JOB


def spawn(mode):
    return subprocess.Popen(
        [sys.executable, mode],
        cwd=BASE,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=DETACHED,
        close_fds=True,
    )


def open_console():
    """v1.59：控制台改为原生桌面窗口——同目录 `控制台窗口.py` 用 pywebview（Edge WebView2 内嵌内核）
    开独立应用窗口（自己的标题/图标/任务栏按钮，无地址栏、不跳浏览器）；等待 18765 就绪后在本进程里直接运行。
    `控制台窗口.py` 自带退路（Edge --app → 默认浏览器），这里再兜底一次 webbrowser。"""
    import urllib.request
    url = "http://127.0.0.1:18765/api/console"
    # 最多等 20 秒，确认 HTTP 面板已经起来
    for _ in range(40):
        try:
            with urllib.request.urlopen("http://127.0.0.1:18765/state", timeout=1) as r:
                if r.status == 200:
                    break
        except Exception:
            pass
        time.sleep(0.5)
    script = os.path.join(BASE, "控制台窗口.py")
    if os.path.exists(script):
        try:
            runpy.run_path(script, run_name="__main__")
            return
        except SystemExit:
            return
        except Exception:
            pass
    try:
        import webbrowser
        webbrowser.open(url, new=2)
    except Exception:
        pass


def launcher():
    # 开机入口：静默启动歌词 + 播放器 + 守护全套，不弹任何窗口。
    spawn("lyric")
    time.sleep(1.5)
    spawn("player")
    time.sleep(0.5)
    spawn("monitor")


def desktop_launcher():
    # 桌面/开始菜单入口：用户主动双击，给可见反馈——拉起全套并打开控制台。
    # 这样双击不会"看起来没反应"；开机自启仍走静默 launcher()。
    launcher()
    open_console()


def main():
    if BASE not in sys.path:
        sys.path.insert(0, BASE)
    os.chdir(BASE)
    mode = sys.argv[1] if len(sys.argv) > 1 else "launcher"
    if mode == "launcher":
        launcher()
        return
    if mode == "desktop":
        desktop_launcher()
        return
    if mode == "selftest":
        import winrt.windows.media.control  # noqa: F401
        import winrt.windows.storage.streams  # noqa: F401
        import soundcard, numpy, fontTools.ttLib  # noqa: F401
        from PIL import Image, ImageFont, ImageDraw  # noqa: F401
        with open(os.path.join(BASE, "_host_selftest.txt"), "w", encoding="utf-8") as f:
            f.write("ok|numpy=%s|soundcard=%s|pil=%s\n" % (
                numpy.__version__,
                getattr(soundcard, "__version__", "?"),
                getattr(Image, "__version__", "?"),
            ))
        return
    script = SCRIPTS.get(mode)
    if not script:
        return
    path = os.path.join(BASE, script)
    if not os.path.exists(path):
        return
    runpy.run_path(path, run_name="__main__")


if __name__ == "__main__":
    main()
