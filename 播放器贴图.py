# -*- coding: utf-8 -*-
"""v1.85 画风贴图皮肤（5 画风 × 9 主题 = 45 张器物底图，放在同目录 `播放器贴图/`）。

底图由 `_ui提案/_v185i/i_build.py` 从 `_ui提案/_v185/tex/cell/` 的 45 张原图生成：
裁掉标题带与底部进度条（三键与器物原样不动），按逻辑画布 780×200 的 2 倍输出透明底 PNG。
三键（上一首 / 播放暂停 / 下一首）就是原图本身的圆钮与字形，本模块不再重画、不加新按钮，
只在此刻 hover 的键位上叠一圈淡光提示；点击由 音乐播放器.py 的命中区负责。
classic（经典）画风不走这里，仍用 播放器器物.py 的纯代码器物。

对外接口（坐标均为 780×200 逻辑坐标，供 音乐播放器.py 调用）：
  STYLES / LABELS / KEYS / is_art(style) / art_of(settings)
  ctrls(style, key)  -> {"prev": (cx, cy, r_vis, hit), "play": ..., "next": ...}
  chord(style, key)  -> {"mode": "h", "x0": .., "x1": .., "y": ..}
  base(style, key, hover, playing, ss=2) -> RGBA (780*ss × 200*ss)
"""
import json
import os

from PIL import Image, ImageDraw, ImageFilter

BASE = os.path.dirname(os.path.abspath(__file__))
ART_DIR = os.path.join(BASE, "播放器贴图")
STYLES = ["classic", "realistic", "gongbi", "clay", "neon", "porcelain"]
LABELS = {
    "classic": "经典",
    "realistic": "写实材质",
    "gongbi": "工笔淡彩",
    "clay": "黏土摆件",
    "neon": "线稿灯饰",
    "porcelain": "青花瓷",
}
KEYS = ["ink", "gold", "deepblue", "sakura", "emerald", "ice", "pearl", "twilight", "sunset"]
CW, CH = 780, 200          # 逻辑画布
SS = 2                     # 底图倍率（1560×400）
GS = 4                     # 叠加层超采样倍率（相对逻辑）

_DATA = {"mtime": None, "val": None}
_CACHE = {}


def art_of(settings):
    """从 lyric_settings 字典里取 art_style；缺省/未知一律回 classic。"""
    s = (settings or {}).get("art_style", "classic")
    return s if s in STYLES else "classic"


def is_art(style):
    return bool(style) and style != "classic" and style in STYLES


def data():
    p = os.path.join(ART_DIR, "art.json")
    try:
        mt = os.path.getmtime(p)
    except Exception:
        return None
    if _DATA["val"] is None or _DATA["mtime"] != mt:
        try:
            with open(p, "r", encoding="utf-8") as f:
                _DATA["val"] = json.load(f)
            _DATA["mtime"] = mt
            _CACHE.clear()
        except Exception:
            return None
    return _DATA["val"]


def entry(style, key):
    d = data()
    if not d:
        return None
    return (d.get("skins") or {}).get("%s_%s" % (style, key))


def ctrls(style, key):
    e = entry(style, key)
    if not e:
        return None
    return {n: (b["x"], b["y"], b["r"], b["hit"]) for n, b in zip(("prev", "play", "next"), e["btns"])}


def chord(style, key):
    e = entry(style, key)
    if not e:
        return None
    return dict(e["chord"])


# ---------------- 矢量三键 ----------------

def _bar(d, cx, cy, w, h, rad, fill):
    d.rounded_rectangle([cx - w / 2.0, cy - h / 2.0, cx + w / 2.0, cy + h / 2.0], radius=rad, fill=fill)


def draw_glyph(d, cx, cy, h, kind, color, alpha=255):
    """按「字形半高 h」画三键矢量字形（逻辑坐标）。"""
    col = tuple(color[:3]) + (alpha,)
    if kind == "pause":
        bw = 0.40 * h
        gap = 0.34 * h
        _bar(d, cx - gap / 2.0 - bw / 2.0, cy, bw, 2.0 * h, 0.13 * h, col)
        _bar(d, cx + gap / 2.0 + bw / 2.0, cy, bw, 2.0 * h, 0.13 * h, col)
    elif kind == "play":
        d.polygon([(cx - 0.70 * h, cy - 1.00 * h), (cx - 0.70 * h, cy + 1.00 * h), (cx + 1.02 * h, cy)], fill=col)
    elif kind == "prev":
        d.polygon([(cx + 0.90 * h, cy - 1.00 * h), (cx + 0.90 * h, cy + 1.00 * h), (cx - 0.36 * h, cy)], fill=col)
        _bar(d, cx - 0.88 * h, cy, 0.36 * h, 2.06 * h, 0.12 * h, col)
    elif kind == "next":
        d.polygon([(cx - 0.90 * h, cy - 1.00 * h), (cx - 0.90 * h, cy + 1.00 * h), (cx + 0.36 * h, cy)], fill=col)
        _bar(d, cx + 0.88 * h, cy, 0.36 * h, 2.06 * h, 0.12 * h, col)


def _draw_overlay(layer, e, hover, playing):
    """原图的三个圆形按钮一律原样保留，不重画、不加新按钮；
    只在此刻鼠标悬停的那个键位上叠一圈很淡的柔光作点击提示。"""
    if not hover:
        return
    b = dict(zip(("prev", "play", "next"), e["btns"])).get(hover)
    if not b:
        return
    G = float(GS)
    cx, cy, R = b["x"] * G, b["y"] * G, b["r"] * G
    d = ImageDraw.Draw(layer)
    hv = tuple(b.get("hover") or (255, 255, 255)) + (70,)
    d.ellipse([cx - R * 1.45, cy - R * 1.45, cx + R * 1.45, cy + R * 1.45],
              outline=hv, width=max(3, int(round(R * 0.30))))
    layer.alpha_composite(layer.filter(ImageFilter.GaussianBlur(9.0)))
    d2 = ImageDraw.Draw(layer)
    hv2 = tuple(b.get("hover") or (255, 255, 255)) + (150,)
    d2.ellipse([cx - R * 1.06, cy - R * 1.06, cx + R * 1.06, cy + R * 1.06],
               outline=hv2, width=max(2, int(round(R * 0.09))))


def base(style, key, hover, playing, ss=SS):
    """返回 RGBA 底图（780*ss × 200*ss）：贴图底 + 动态三键。调用方按 (style,key,hover,playing) 缓存。"""
    ck = (style, key, hover, bool(playing), ss)
    v = _CACHE.get(ck)
    if v is not None:
        return v
    e = entry(style, key)
    if not e:
        return None
    img = Image.open(os.path.join(ART_DIR, e["img"])).convert("RGBA")
    if img.size != (CW * SS, CH * SS):
        img = img.resize((CW * SS, CH * SS), Image.LANCZOS)
    layer = Image.new("RGBA", (CW * GS, CH * GS), (0, 0, 0, 0))
    _draw_overlay(layer, e, hover, playing)
    layer = layer.resize((CW * ss, CH * ss), Image.LANCZOS)
    out = img.copy() if ss == SS else img.resize((CW * ss, CH * ss), Image.LANCZOS)
    out.alpha_composite(layer)
    if len(_CACHE) > 40:
        _CACHE.clear()
    _CACHE[ck] = out
    return out
