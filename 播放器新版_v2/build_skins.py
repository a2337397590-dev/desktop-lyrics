# -*- coding: utf-8 -*-
"""播放器 v2.0 · 皮肤生成。

唯一基准：`_ui提案/_v185/tex/cell/` 下的 45 张原图（698x313，5 皮肤 x 9 主题）。不使用任何旧版贴图或旧版预览。

对每张原图做的事（原图的样子一律照搬，按钮、器物、文字都不动）：
1. 只把「必须随播放变化」的部分在原位抹平：进度弦与拖动珠、两个时间药丸（程序里按同样式子实时重画）；
2. 放大到 2.5 倍（1745x783）并轻度锐化；
3. 从原图取主题色（时间药丸的填充色），连同按钮位置、进度弦坐标写进 skins.json。

运行：python build_skins.py   ->  skins/*.png + skins/skins.json
"""
import os, sys, json, colorsys
import numpy as np
from PIL import Image, ImageDraw, ImageFilter

HERE = os.path.dirname(os.path.abspath(__file__))
CELL = os.path.abspath(os.path.join(HERE, "..", "_ui提案", "_v185", "tex", "cell"))
OUT = os.path.join(HERE, "skins")
STYLES = ["realistic", "gongbi", "clay", "neon", "porcelain"]
KEYS = ["ink", "gold", "deepblue", "sakura", "emerald", "ice", "pearl", "twilight", "sunset"]
CW, CH = 698, 313
SCALE = 2.5

# 三键在原图上的圆心与半径（原图坐标，逐主题实测）
BTN = {
    "ink":      [(310.9, 182.7, 10.0), (348.6, 182.4, 12.0), (386.1, 182.7, 10.0)],
    "gold":     [(310.0, 135.0,  9.0), (348.0, 135.0, 11.0), (386.0, 135.0,  9.0)],
    "deepblue": [(300.4, 184.1, 13.5), (347.4, 188.1, 17.0), (394.0, 184.0, 13.0)],
    "sakura":   [(329.7, 134.1,  8.0), (348.5, 164.0,  9.0), (368.0, 135.8,  7.5)],
    "emerald":  [(307.4, 173.0, 11.0), (345.3, 172.7, 13.5), (383.3, 172.8, 11.5)],
    "ice":      [(313.5, 162.2, 12.0), (351.7, 164.0, 14.5), (389.8, 162.3, 12.0)],
    "pearl":    [(298.3, 180.8, 16.5), (348.8, 169.7, 20.5), (399.9, 180.7, 16.0)],
    "twilight": [(313.1, 189.0, 11.5), (349.5, 192.8, 13.5), (386.0, 189.3, 11.5)],
    "sunset":   [(280.0, 194.0,  9.0), (327.3, 199.1, 18.0), (379.6, 188.7, 15.0)],
}
# 原图里画死的进度区（原图坐标）
TRACK = dict(x0=112, x1=588, y=259, bead=(241, 259, 7))
PILLS = [(62, 105), (590, 636)]
PILL_Y = (250, 268)
HUE = {"ink": 28, "gold": 40, "deepblue": 210, "sakura": 340, "emerald": 155, "ice": 200,
       "pearl": 35, "twilight": 265, "sunset": 18}

# ---- 刻法参数 ----
CARVE = {
    "gongbi":    dict(K=0.40, alpha=0.94, lo=0.38, hi=0.34, bleed=(1.3, 70), dark_l=0.30, lift=(150, 140, 128)),
    "realistic": dict(K=0.30, alpha=0.95, lo=0.45, hi=0.60, bleed=None,    dark_l=0.33, lift=(165, 150, 135)),
    "clay":      dict(K=0.44, alpha=0.94, lo=0.40, hi=0.50, bleed=None,    dark_l=0.30, lift=(160, 145, 130)),
}
DEFAULT_ACCENT = {"realistic": (176, 67, 55), "gongbi": (186, 58, 41), "clay": (197, 94, 63),
                  "neon": (237, 207, 155), "porcelain": (60, 84, 124)}
PORCELAIN_DARK, PORCELAIN_LIGHT, PORCELAIN_DARK_L = (40, 58, 116), (236, 242, 250), 0.40
NEON_STROKE_R, NEON_FILL = 0.15, 0.66
SS, SIZE_F = 4, 0.80


# ---------------- 抹除（按周围像素补齐） ----------------
def inpaint(arr, mask, passes=4):
    """归一化卷积扩散：先由未遮盖像素加权填充，再逐轮把已填像素当作新边界。"""
    a = arr.copy()
    w = (~mask).astype(np.float32)
    a[mask] = 0
    for _ in range(passes):
        num = np.asarray(Image.fromarray(np.clip(a, 0, 255).astype(np.uint8)).filter(ImageFilter.GaussianBlur(5)), np.float32)
        den = np.asarray(Image.fromarray((w * 255).astype(np.uint8), "L").filter(ImageFilter.GaussianBlur(5)), np.float32) / 255.0
        ok = mask & (den > 1e-3)
        a[ok] = num[ok] / den[ok][..., None]
        w[ok] = 1.0
    return np.clip(a, 0, 255)


def erase_ui(cell, key):
    a = np.asarray(cell.convert("RGB"), np.float32)
    m = np.zeros(a.shape[:2], bool)
    yy, xx = np.mgrid[0:CH, 0:CW]
    t = TRACK
    m |= (yy >= 254) & (yy <= 264) & (xx >= 108) & (xx <= 592)
    m |= ((xx - t["bead"][0]) ** 2 + (yy - t["bead"][1]) ** 2) <= (t["bead"][2] + 2) ** 2
    for x0, x1 in PILLS:
        m |= (yy >= PILL_Y[0]) & (yy <= PILL_Y[1]) & (xx >= x0) & (xx <= x1)
    return inpaint(a, m)


# ---------------- 刻 / 绣 ----------------
def _shift(m, dx, dy):
    out = np.zeros_like(m)
    h, w = m.shape
    xs0, xs1 = max(0, dx), min(w, w + dx)
    ys0, ys1 = max(0, dy), min(h, h + dy)
    if xs1 > xs0 and ys1 > ys0:
        out[ys0:ys1, xs0:xs1] = m[ys0 - dy:ys1 - dy, xs0 - dx:xs1 - dx]
    return out


def _blur(m, sigma):
    if sigma <= 0:
        return m
    return np.asarray(Image.fromarray((m * 255).astype(np.uint8), "L").filter(ImageFilter.GaussianBlur(sigma)), np.float32) / 255.0


def glyph_mask(kind, n, cx, cy, s, shrink):
    m = Image.new("L", (n, n), 0)
    d = ImageDraw.Draw(m)
    s2 = s - shrink
    if s2 <= 0.5:
        return m
    if kind == "play":                      # 暂停态 ‖
        bw, gap, hh = 0.30 * s2, 0.46 * s2, 0.92 * s2
        for sgn in (-1, 1):
            xc = cx + sgn * (bw * 0.5 + gap * 0.5)
            d.rectangle([xc - bw / 2.0, cy - hh, xc + bw / 2.0, cy + hh], fill=255)
        return m
    pts = ([(0.62, -1.0), (0.62, 1.0), (-0.70, 0.0)] if kind == "prev" else [(-0.62, -1.0), (-0.62, 1.0), (0.70, 0.0)])
    gx = sum(p[0] for p in pts) / 3.0
    d.polygon([(cx + (gx + (px - gx) * 0.92) * s, cy + py * 0.92 * s) for px, py in pts], fill=255)
    return m


def carve(canvas, cx, cy, r_px, kind, style, key, bg_l):
    """在 canvas(RGBA) 的 (cx,cy) 处刻一个图标。"""
    s = r_px * SIZE_F
    half = int(np.ceil(r_px * 1.25)) + 8
    x0, y0 = int(round(cx)) - half, int(round(cy)) - half
    n = half * 2
    crop = canvas.crop((x0, y0, x0 + n, y0 + n))
    arr = np.asarray(crop.convert("RGB"), np.float32)
    c, k = (cx - x0) * SS, (cy - y0) * SS
    m = np.asarray(glyph_mask(kind, n * SS, c, k, s * SS, 0).resize((n, n), Image.LANCZOS), np.float32) / 255.0
    mc = arr[m < 0.02].mean(axis=0) if (m < 0.02).any() else arr.reshape(-1, 3).mean(axis=0)
    d = int(np.clip(round(r_px * 0.06), 1, 2))

    if style in CARVE:
        p = CARVE[style]
        if bg_l < p["dark_l"]:
            t = np.clip(mc + np.array(p["lift"], np.float32), 0, 255)
            arr = arr + (t - arr) * (m * p["alpha"])[..., None]
            arr = arr * (1.0 - 0.16 * np.clip(m - _shift(m, d, d), 0, 1))[..., None]
        else:
            arr = arr * (1.0 - (m * p["alpha"])[:, :, None] * (1.0 - p["K"]))
            hi_c = np.clip(mc + np.array([95, 90, 80], np.float32), 0, 255)
            arr = arr * (1.0 - p["lo"] * np.clip(m - _shift(m, d, d), 0, 1))[..., None]
            arr = arr + (hi_c - arr) * (p["hi"] * np.clip(m - _shift(m, -d, -d), 0, 1))[..., None]
            arr = arr + (hi_c - arr) * (p["hi"] * 0.45 * np.clip(_shift(m, d, d) - m, 0, 1))[..., None]
            if p["bleed"]:
                sg, ba = p["bleed"]
                arr = arr + (np.clip(mc * 0.45, 0, 255) - arr) * (ba / 255.0 * np.clip(_blur(m, sg) - m, 0, 1))[..., None]
    elif style == "porcelain":
        t = np.array(PORCELAIN_LIGHT if bg_l < PORCELAIN_DARK_L else PORCELAIN_DARK, np.float32)
        arr = arr + (t - arr) * (m * (0.80 if bg_l < PORCELAIN_DARK_L else 0.88))[..., None]
        arr = arr + (t * 0.8 - arr) * (0.35 * np.clip(_blur(m, 1.0) - m, 0, 1))[..., None]
    elif style == "neon":
        stroke = max(2.0, NEON_STROKE_R * r_px)
        inner = np.asarray(glyph_mask(kind, n * SS, c, k, s * SS, stroke * SS).resize((n, n), Image.LANCZOS), np.float32) / 255.0
        line = np.clip(m - inner, 0, 1)
        r, g, b = colorsys.hsv_to_rgb(HUE[key] / 360.0, 0.36, 1.0)
        col = np.array([r * 255, g * 255, b * 255], np.float32)
        for bl, ga in ((0.16, 70), (0.42, 34)):
            arr = arr + (col - arr) * (ga / 255.0 * _blur(line, bl * s))[..., None]
        arr = arr + (col - arr) * (NEON_FILL * m)[..., None]
        arr = arr + (col - arr) * (0.96 * line)[..., None]
    out = Image.fromarray(np.clip(arr, 0, 255).astype(np.uint8), "RGB")
    canvas.paste(out, (x0, y0))


def local_lum(canvas, x, y, r_px):
    a = np.asarray(canvas.crop((int(x - r_px * 1.8), int(y - r_px * 1.8), int(x + r_px * 1.8) + 1, int(y + r_px * 1.8) + 1)).convert("RGB"), np.float32)
    return float((0.299 * a[..., 0] + 0.587 * a[..., 1] + 0.114 * a[..., 2]).mean() / 255.0)


def build(style, key):
    cell = Image.open(os.path.join(CELL, "%s_%s.png" % (style, key))).convert("RGB").resize((CW, CH), Image.LANCZOS)
    # 主题色：左侧时间药丸的填充色（避开中间的白字）
    ca = np.asarray(cell, np.float32)
    band = ca[253:266, 235:248].reshape(-1, 3)
    sat = band.max(axis=1) - band.min(axis=1)
    th = max(40.0, 0.6 * float(sat.max()))
    pick = band[sat >= th] if (sat >= th).any() else band
    accent = [int(v) for v in np.median(pick, axis=0)]
    page_bg = [int(v) for v in np.median(ca[200:240, 10:50].reshape(-1, 3), axis=0)]
    clean = erase_ui(cell, key)
    big = Image.fromarray(clean.astype(np.uint8), "RGB").resize((int(CW * SCALE), int(CH * SCALE)), Image.LANCZOS)
    big = big.filter(ImageFilter.UnsharpMask(radius=2, percent=55, threshold=2))
    slots = [(cx * SCALE, cy * SCALE, r * SCALE) for cx, cy, r in BTN[key]]
    name = "%s_%s" % (style, key)
    big.convert("RGB").save(os.path.join(OUT, name + ".png"), optimize=True)
    t = TRACK
    return name, dict(
        img="skins/%s.png" % name, style=style, key=key, accent=accent, page_bg=page_bg,
        buttons=[dict(x=x / (CW * SCALE), y=y / (CH * SCALE), hit=r * 1.35 * SCALE) for x, y, r in slots],
        track=dict(x0=t["x0"] / CW, x1=t["x1"] / CW, y=t["y"] / CH),
        time_left=dict(x=84 / CW, y=t["y"] / CH), time_right=dict(x=613 / CW, y=t["y"] / CH))


def main():
    os.makedirs(OUT, exist_ok=True)
    os.makedirs(os.path.join(HERE, "web"), exist_ok=True)
    skins = {}
    for st in STYLES:
        for k in KEYS:
            name, meta = build(st, k)
            skins[name] = meta
    with open(os.path.join(OUT, "skins.json"), "w", encoding="utf-8") as f:
        json.dump(dict(styles=STYLES, keys=KEYS, width=int(CW * SCALE), height=int(CH * SCALE), skins=skins), f, ensure_ascii=False)
    # 同一份数据写成 JS，双击 index.html 即可用（file:// 下 fetch 读不了 json）
    with open(os.path.join(HERE, "web", "skins.js"), "w", encoding="utf-8") as f:
        f.write("window.SKINS = " + json.dumps(dict(styles=STYLES, keys=KEYS, skins=skins), ensure_ascii=False) + ";")
    print("skins", len(skins), "->", OUT)


if __name__ == "__main__":
    main()
