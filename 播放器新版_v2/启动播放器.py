# -*- coding: utf-8 -*-
"""启动器：双击本文件，用默认浏览器打开播放器界面。"""
import os, webbrowser
webbrowser.open("file:///" + os.path.join(os.path.dirname(os.path.abspath(__file__)), "web", "index.html").replace("\\", "/"))
