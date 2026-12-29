# -*- coding: utf-8 -*-
"""版本号统一升级工具。

用法：
    python bump_version.py            # 自动 +0.01（1.02 -> 1.03）
    python bump_version.py 1.04       # 指定版本号

作用：把工作区源码、打包源目录(_payload / _交付)、打包 spec 里写死的
版本号统一改成新值，并把旧版本名加入卸载/清理的 old_names，
这样每次改完只需跑这一条命令，不会再漏改某处。
"""
import os
import re
import sys

ROOT = os.path.dirname(os.path.abspath(__file__))
VERFILE = os.path.join(ROOT, "version.txt")
SPEC = "_build_installer/浪里个浪歌词_一键安装包.spec"

# 含版本号的文件（相对 ROOT），脚本只改这些文件里的 X.XX
FILES = [
    "installer.py",
    "统一监测.pyw",
    "控制台.html",
    "监测面板.html",
    SPEC,
    "_payload/installer.py",
    "_payload/统一监测.pyw",
    "_payload/控制台.html",
    "_payload/监测面板.html",
    "_交付/浪里个浪歌词/installer.py",
    "_交付/浪里个浪歌词/统一监测.pyw",
    "_交付/浪里个浪歌词/控制台.html",
    "_交付/浪里个浪歌词/监测面板.html",
]


def read_version():
    with open(VERFILE, encoding="utf-8") as f:
        return f.read().strip()


def write_version(v):
    with open(VERFILE, "w", encoding="utf-8") as f:
        f.write(v + "\n")


def bump(v):
    m = re.fullmatch(r"(\d+)\.(\d+)", v)
    if not m:
        raise SystemExit("版本号格式应为 x.y，当前为: %s" % v)
    return "%d.%02d" % (int(m.group(1)), int(m.group(2)) + 1)


def main():
    old = read_version()
    new = sys.argv[1].strip() if len(sys.argv) > 1 else bump(old)
    if not re.fullmatch(r"\d+\.\d+", new):
        raise SystemExit("目标版本号格式应为 x.y，当前为: %s" % new)
    print("版本号: %s -> %s" % (old, new))

    old_full = "波浪歌词 v" + old
    new_full = "波浪歌词 v" + new

    changed = []
    for rel in FILES:
        p = os.path.join(ROOT, rel)
        if not os.path.exists(p):
            print("  跳过(不存在): %s" % rel)
            continue
        with open(p, encoding="utf-8") as f:
            s = f.read()
        orig = s
        # 替换版本号：vX.XX、纯 X.XX（DisplayVersion/spec 文件名）、波浪歌词 vX.XX
        s = s.replace(old_full, new_full)       # 波浪歌词 v1.02 -> v1.03
        s = s.replace("v" + old, "v" + new)     # 其余 v1.02
        s = s.replace("_" + old + "_", "_" + new + "_")  # 文件名 波浪歌词_v1.02_安装包
        s = s.replace("'" + old + "'", "'" + new + "'")  # DisplayVersion '1.02'
        s = s.replace('"' + old + '"', '"' + new + '"')
        if s != orig:
            with open(p, "w", encoding="utf-8") as f:
                f.write(s)
            changed.append(rel)

    # 把旧版本名加入 old_names（卸载/升级时清理旧快捷方式）
    for p in [os.path.join(ROOT, "installer.py"),
              os.path.join(ROOT, "统一监测.pyw"),
              os.path.join(ROOT, "_payload/installer.py"),
              os.path.join(ROOT, "_payload/统一监测.pyw"),
              os.path.join(ROOT, "_交付/浪里个浪歌词/installer.py"),
              os.path.join(ROOT, "_交付/浪里个浪歌词/统一监测.pyw")]:
        if not os.path.exists(p):
            continue
        with open(p, encoding="utf-8") as f:
            s = f.read()
        if old_full not in s and '"' + old_full + '"' not in s:
            # 在 old_names / OLD_APPS 元组首位插入旧版本名
            pat = None
            if "OLD_APPS = (" in s:
                pat = "OLD_APPS = ("
            elif "old_names = (" in s:
                pat = "old_names = ("
            if pat:
                s = s.replace(pat, pat + '"' + old_full + '", ', 1)
                with open(p, "w", encoding="utf-8") as f:
                    f.write(s)
                changed.append(os.path.basename(os.path.dirname(p)) + "/" + os.path.basename(p) + "(旧名)")

    write_version(new)
    print("已更新 %d 处文件：" % len(changed))
    for c in changed:
        print("  - %s" % c)
    print("\n下一步：python -m PyInstaller --clean --noconfirm %s" % SPEC)
    print("新安装包名：波浪歌词_v%s_安装包.exe" % new)


if __name__ == "__main__":
    main()
