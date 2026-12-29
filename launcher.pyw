# -*- coding: utf-8 -*-
"""Desktop lyrics + player launcher.

Started by a desktop shortcut or the Startup folder (Windows shell session),
so it is not tied to any temporary agent session and will not be reaped.
"""
import os
import sys
import time
import subprocess

D = os.path.dirname(os.path.abspath(__file__))
PY = sys.executable  # pythonw.exe -> no console window


def spawn(script):
    path = os.path.join(D, script)
    if not os.path.exists(path):
        return None
    return subprocess.Popen(
        [PY, path],
        cwd=D,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        close_fds=True,
    )


# 开机/桌面入口：启动歌词 + 播放器 + 守护全套（不自动弹控制台）。
# 控制台保留手动入口：浏览器访问 http://127.0.0.1:18765/api/console
spawn("歌词实时联动.py")
time.sleep(1.5)
spawn("音乐播放器.py")
time.sleep(0.5)
spawn("统一监测.pyw")   # 统一监测守护：集中采集 + 进程保活 + 面板
