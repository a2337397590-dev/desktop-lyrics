# -*- coding: utf-8 -*-
"""波浪歌词 · 播放器器物美术（九主题，v1.09）

九套主题各一件会随频谱"活起来"的器物，并把 上一曲 / 播放暂停 / 下一曲
三枚控制键嵌进器物本体（不再是漂浮的圆按钮）：
  ink      月白墨韵 → 古筝（七弦雁柱，琴面螺钿三键）
  deepblue 海面琉璃 → 琉璃海螺（螺口三颗珍珠键）
  ice      冰川蓝   → 冰晶风铃（三枚垂冰键）
  pearl    珍珠白   → 珍珠贝（贝中三珠键）
  gold     鎏金黄   → 编钟（三枚铜钟即三键）
  emerald  翡翠绿   → 玉排箫（玉璧三键嵌于管身）
  sakura   樱花粉   → 樱花风铃（三朵垂樱键）
  twilight 暮光紫   → 月琴（月面三枚星盘键）
  sunset   落日橙   → 陶笛（三枚指孔键）

对外接口：
  CTRLS[key]                      -> {"prev"/"play"/"next": (cx, cy, 视觉半径, 命中半径)}
  build_base(key, hover, playing, ss) -> RGBA 静态基座（器物+按键，供缓存）
  draw_motion(img, ss, key, t, playing, hs, hover) -> 逐帧动态（弦振/流苏/粒子/星芒）
"""
import math
import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageChops

PW_I, PH_I = 780, 200
CX_I = 390

CTRLS = {
    "ink":      {"prev": (350, 132, 12.5, 20), "play": (390, 132, 15.0, 23), "next": (430, 132, 12.5, 20)},
    "deepblue": {"prev": (348, 140, 13.5, 21), "play": (390, 144, 17.0, 25), "next": (432, 140, 13.5, 21)},
    "ice":      {"prev": (350, 112, 14.5, 20), "play": (390, 114, 17.0, 24), "next": (430, 112, 14.5, 20)},
    "pearl":    {"prev": (346, 126, 15.0, 22), "play": (390, 116, 19.5, 28), "next": (434, 126, 15.0, 22)},
    "gold":     {"prev": (350, 86, 13.0, 22),  "play": (390, 98, 16.0, 27),  "next": (430, 86, 13.0, 22)},
    "emerald":  {"prev": (350, 113, 13.5, 20), "play": (390, 113, 16.0, 23), "next": (430, 113, 13.5, 20)},
    "sakura":   {"prev": (350, 138, 15.0, 22), "play": (390, 146, 18.0, 26), "next": (430, 138, 15.0, 22)},
    "twilight": {"prev": (354, 130, 12.5, 20), "play": (390, 134, 15.0, 23), "next": (426, 130, 12.5, 20)},
    "sunset":   {"prev": (346, 128, 13.0, 20), "play": (390, 136, 15.5, 23), "next": (432, 128, 13.0, 20)},
}

LOOK = {
    "ink":      dict(shape="disc", c_in=(252, 242, 224), c_out=(212, 186, 148), rim=(108, 68, 36), ring=(232, 196, 140),
                     icon=(58, 34, 16), h_in=(255, 250, 236), h_out=(242, 218, 178), h_rim=(204, 146, 60),
                     h_icon=(92, 40, 12), glow=(238, 190, 112)),
    "deepblue": dict(shape="pearl", c_in=(250, 253, 255), c_out=(194, 224, 244), rim=(100, 154, 200), ring=(224, 246, 255),
                     icon=(16, 62, 108), h_in=(255, 252, 236), h_out=(250, 222, 166), h_rim=(202, 140, 58),
                     h_icon=(104, 56, 12), glow=(255, 206, 120)),
    "ice":      dict(shape="ice", c_in=(250, 253, 255), c_out=(168, 216, 250), rim=(78, 148, 208), ring=(226, 246, 255),
                     icon=(18, 78, 136), h_in=(255, 255, 255), h_out=(228, 242, 255), h_rim=(228, 166, 80),
                     h_icon=(112, 54, 8), glow=(186, 226, 255)),
    "pearl":    dict(shape="pearl", c_in=(255, 255, 252), c_out=(222, 208, 194), rim=(112, 86, 62), ring=(244, 236, 226),
                     icon=(82, 56, 32), h_in=(255, 252, 232), h_out=(250, 222, 168), h_rim=(196, 140, 60),
                     h_icon=(108, 58, 16), glow=(255, 214, 140)),
    "gold":     dict(shape="bell"),
    "emerald":  dict(shape="jade", c_in=(238, 255, 248), c_out=(108, 210, 174), rim=(18, 102, 80), ring=(216, 252, 238),
                     icon=(8, 74, 56), h_in=(250, 255, 250), h_out=(162, 234, 202), h_rim=(228, 176, 86),
                     h_icon=(78, 48, 8), glow=(150, 244, 206)),
    "sakura":   dict(shape="blossom", c_in=(255, 248, 252), c_out=(255, 226, 238), rim=(208, 110, 148), ring=(228, 104, 148),
                     icon=(124, 34, 66), h_in=(255, 252, 244), h_out=(255, 238, 208), h_rim=(228, 156, 76),
                     h_icon=(134, 62, 16), glow=(255, 190, 216)),
    "twilight": dict(shape="star", c_in=(128, 104, 224), c_out=(42, 28, 108), rim=(206, 186, 255), ring=(206, 186, 255),
                     icon=(246, 240, 255), h_in=(172, 146, 252), h_out=(66, 48, 152), h_rim=(255, 226, 160),
                     h_icon=(255, 250, 236), glow=(168, 140, 255)),
    "sunset":   dict(shape="hole", c_in=(96, 40, 16), c_out=(30, 10, 4), rim=(232, 166, 100), ring=(232, 166, 100),
                     icon=(255, 226, 186), h_in=(152, 68, 26), h_out=(54, 20, 8), h_rim=(255, 238, 186),
                     h_icon=(255, 248, 226), glow=(255, 190, 110)),
}


# ================= 基础工具 =================
def _scaler(ss):
    return lambda v: int(round(v * ss))


def _mix(c1, c2, u):
    return tuple(int(round(c1[i] + (c2[i] - c1[i]) * u)) for i in range(3))


def _mix3(stops, u):
    u = max(0.0, min(1.0, float(u)))
    for i in range(len(stops) - 1):
        p0, c0 = stops[i]
        p1, c1 = stops[i + 1]
        if u <= p1 or i == len(stops) - 2:
            k = 0.0 if p1 <= p0 else max(0.0, min(1.0, (u - p0) / (p1 - p0)))
            return _mix(c0, c1, k)
    return stops[-1][1]


def _rot_ell_pts(cx, cy, a, b, deg, n=24):
    th = math.radians(deg)
    co, si = math.cos(th), math.sin(th)
    pts = []
    for i in range(n):
        t = math.tau * i / n
        x = math.cos(t) * a
        y = math.sin(t) * b
        pts.append((cx + x * co - y * si, cy + x * si + y * co))
    return pts


def _glow(size, S, cx, cy, rx, ry, color, amax=30, blur=14, n=9):
    layer = Image.new("RGBA", size, (0, 0, 0, 0))
    ld = ImageDraw.Draw(layer)
    for k in range(n):
        u = k / max(1, n - 1.0)
        ex = rx * (0.44 + 0.56 * u)
        ey = ry * (0.44 + 0.56 * u)
        a = int(3 + amax * (u ** 2.2))
        ld.ellipse([S(cx - ex), S(cy - ey), S(cx + ex), S(cy + ey)], fill=color + (a,))
    return layer.filter(ImageFilter.GaussianBlur(S(blur)))


def _shadow(size, S, cx, cy, rx, ry, alpha=100, blur=5):
    layer = Image.new("RGBA", size, (0, 0, 0, 0))
    ImageDraw.Draw(layer).ellipse([S(cx - rx), S(cy - ry), S(cx + rx), S(cy + ry)], fill=(14, 18, 26, alpha))
    return layer.filter(ImageFilter.GaussianBlur(S(blur)))


def _soft_ellipse(size, S, cx, cy, rx, ry, color, alpha=100, blur=3):
    layer = Image.new("RGBA", size, (0, 0, 0, 0))
    ImageDraw.Draw(layer).ellipse([S(cx - rx), S(cy - ry), S(cx + rx), S(cy + ry)], fill=color + (alpha,))
    return layer.filter(ImageFilter.GaussianBlur(S(blur)))


def _grad_layer(size, S, box, stops, radius=0, mask=None):
    """竖向渐变层；radius>0 圆角裁切，mask 传入全尺寸 L 蒙版。返回 (layer, (x0,y0))。"""
    x0, y0, x1, y1 = S(box[0]), S(box[1]), S(box[2]), S(box[3])
    gw, gh = max(1, x1 - x0), max(1, y1 - y0)
    g = Image.new("RGBA", (gw, gh), (0, 0, 0, 0))
    gd = ImageDraw.Draw(g)
    for i in range(gh):
        c = _mix3(stops, i / max(1, gh - 1.0))
        gd.line([(0, i), (gw, i)], fill=c + (255,))
    a = g.getchannel("A")
    if mask is not None:
        crop = mask.crop((x0, y0, x1, y1))
        g.putalpha(ImageChops.multiply(a, crop))
    elif radius > 0:
        m = Image.new("L", (gw, gh), 0)
        ImageDraw.Draw(m).rounded_rectangle([0, 0, gw - 1, gh - 1], radius=S(radius), fill=255)
        g.putalpha(ImageChops.multiply(a, m))
    return g, (x0, y0)


def _poly_mask(size, S, pts):
    m = Image.new("L", size, 0)
    ImageDraw.Draw(m).polygon([(S(x), S(y)) for x, y in pts], fill=255)
    return m


def _radial_disc(S, cx, cy, r, c_in, c_out, power=1.25):
    rp = max(1, S(r))
    layer = Image.new("RGBA", (rp * 2, rp * 2), (0, 0, 0, 0))
    ld = ImageDraw.Draw(layer)
    for i in range(rp, 0, -1):
        u = i / float(rp)
        c = _mix(c_in, c_out, u ** power)
        ld.ellipse([rp - i, rp - i, rp + i, rp + i], fill=c + (255,))
    return layer, (S(cx) - rp, S(cy) - rp)


def _radial_ellipse(S, cx, cy, rx, ry, c_in, c_out, power=1.2):
    rxp, ryp = max(1, S(rx)), max(1, S(ry))
    layer = Image.new("RGBA", (rxp * 2, ryp * 2), (0, 0, 0, 0))
    ld = ImageDraw.Draw(layer)
    steps = max(rxp, ryp)
    for i in range(steps, 0, -1):
        u = i / float(steps)
        c = _mix(c_in, c_out, u ** power)
        ex, ey = rxp * i / steps, ryp * i / steps
        ld.ellipse([rxp - ex, ryp - ey, rxp + ex, ryp + ey], fill=c + (255,))
    return layer, (S(cx) - rxp, S(cy) - ryp)


def _spark(d, x, y, r, col, inner=0.25):
    pts = []
    for i in range(8):
        ang = -math.pi / 2 + i * math.pi / 4.0
        rr = r if i % 2 == 0 else r * inner
        pts.append((x + math.cos(ang) * rr, y + math.sin(ang) * rr))
    d.polygon(pts, fill=col)


def _icon(d, S, cx, cy, r, kind, playing, col):
    """在 (cx,cy) 以半径 r 画上一曲/播放暂停/下一曲图标。颜色为 RGB 或 RGBA。"""
    if len(col) == 3:
        col = col + (255,)
    if kind == "prev":
        d.rectangle([S(cx - r * 0.66), S(cy - r * 0.46), S(cx - r * 0.36), S(cy + r * 0.46)], fill=col)
        d.polygon([(S(cx - r * 0.28), S(cy - r * 0.46)), (S(cx - r * 0.28), S(cy + r * 0.46)), (S(cx + r * 0.52), S(cy))], fill=col)
    elif kind == "next":
        d.rectangle([S(cx + r * 0.36), S(cy - r * 0.46), S(cx + r * 0.66), S(cy + r * 0.46)], fill=col)
        d.polygon([(S(cx + r * 0.28), S(cy - r * 0.46)), (S(cx + r * 0.28), S(cy + r * 0.46)), (S(cx - r * 0.52), S(cy))], fill=col)
    elif kind == "play":
        if playing:
            for sg in (-1, 1):
                xc = cx + sg * r * 0.24
                d.rectangle([S(xc - r * 0.16), S(cy - r * 0.50), S(xc + r * 0.16), S(cy + r * 0.50)], fill=col)
        else:
            d.polygon([(S(cx - r * 0.30), S(cy - r * 0.52)), (S(cx - r * 0.30), S(cy + r * 0.52)), (S(cx + r * 0.56), S(cy))], fill=col)


def _draw_ctrl(canvas, S, key, kind, hover, playing):
    L = LOOK[key]
    if L["shape"] == "bell":
        return
    cx, cy, r, _ = CTRLS[key][kind]
    hov = (hover == kind)
    d = ImageDraw.Draw(canvas)
    if L["shape"] == "blossom":
        petal_in = L["h_out"] if hov else L["c_out"]
        petal_edge = L["h_rim"] if hov else L["rim"]
        for i in range(5):
            a = -math.pi / 2 + i * math.tau / 5
            px = cx + math.cos(a) * r * 0.54
            py = cy + math.sin(a) * r * 0.54
            pts = _rot_ell_pts(px, py, r * 0.46, r * 0.33, math.degrees(a), 14)
            d.polygon([(S(x), S(y)) for x, y in pts], fill=petal_in + (255,), outline=petal_edge)
        rr = r * 0.62
        layer, off = _radial_disc(S, cx, cy, rr, L["h_in"] if hov else L["c_in"],
                                  L["c_out"] if hov else (255, 238, 246), 1.1)
        canvas.alpha_composite(layer, off)
        d = ImageDraw.Draw(canvas)
        d.ellipse([S(cx - rr), S(cy - rr), S(cx + rr), S(cy + rr)], outline=petal_edge, width=max(1, int(1.3 * S(1))))
        _icon(d, S, cx, cy, rr * 0.70, kind, playing, L["h_icon"] if hov else L["icon"])
        return
    c_in, c_out, rim = (L["h_in"], L["h_out"], L["h_rim"]) if hov else (L["c_in"], L["c_out"], L["rim"])
    layer, off = _radial_disc(S, cx, cy, r, c_in, c_out, 1.25 if L["shape"] != "hole" else 1.6)
    canvas.alpha_composite(layer, off)
    d = ImageDraw.Draw(canvas)
    w = max(2, int(round((2.0 if L["shape"] in ("disc", "pearl") else 1.8) * S(1))))
    d.ellipse([S(cx - r), S(cy - r), S(cx + r), S(cy + r)], outline=rim, width=w)
    if L["shape"] in ("disc", "jade", "star", "ice"):
        rr = r - 2.6
        if rr > 2:
            ring_c = L["h_rim"] if (hov and L["shape"] == "star") else L.get("ring", rim)
            d.ellipse([S(cx - rr), S(cy - rr), S(cx + rr), S(cy + rr)], outline=ring_c, width=max(1, int(0.9 * S(1))))
    if L["shape"] in ("pearl", "disc", "jade", "ice"):
        rr = r * 0.24
        hx, hy = cx - r * 0.32, cy - r * 0.36
        d.ellipse([S(hx - rr), S(hy - rr * 0.8), S(hx + rr), S(hy + rr * 0.8)], fill=(255, 255, 255))
        rr2 = r * 0.09
        d.ellipse([S(cx + r * 0.34 - rr2), S(cy + r * 0.36 - rr2), S(cx + r * 0.34 + rr2), S(cy + r * 0.36 + rr2)],
                  fill=(255, 255, 255) if L["shape"] != "disc" else L.get("ring", rim))
    if L["shape"] == "ice":
        _spark(d, S(cx + r * 0.38), S(cy - r * 0.42), S(r * 0.30), (255, 255, 255))
    ir = r * (0.64 if L["shape"] == "hole" else (0.76 if L["shape"] == "pearl" else 0.71))
    _icon(d, S, cx, cy, ir, kind, playing, L["h_icon"] if hov else L["icon"])


def _hover_glow(canvas, S, key, hover):
    if not hover or hover not in CTRLS[key]:
        return
    cx, cy, r, _ = CTRLS[key][hover]
    col = tuple(LOOK[key].get("glow", (255, 220, 150)))
    canvas.alpha_composite(_glow(canvas.size, S, cx, cy, r + 13, r + 13, col, amax=112, blur=6, n=7))


def _h(hs, i):
    try:
        return max(0.0, min(1.0, float(hs[int(i) % len(hs)])))
    except Exception:
        return 0.0


def _fringe(d, S, x, y, t, playing, n=9, length=18, spread=9, c1=(152, 32, 26), c2=(192, 54, 40)):
    """朱红流苏：从 (x,y) 向下垂落，播放时轻摆。"""
    for k in range(n):
        a = (k - (n - 1) / 2.0) / max(1.0, n / 2.0)
        sw = math.sin(t * 2.0 + k * 0.55) * (1.5 if playing else 0.35)
        ex = x + a * spread + sw
        ey = y + length + (1.0 - abs(a)) * 2.0 + math.cos(k * 1.7) * 0.8
        mx = (x + ex) / 2.0 + sw * 0.45 + a * spread * 0.15
        my = (y + ey) / 2.0
        c = c1 if k % 2 == 0 else c2
        d.line([(S(x), S(y)), (S(mx), S(my)), (S(ex), S(ey))], fill=c + (255,), width=max(1, int(1.25 * S(1))), joint="curve")


def _tassel(canvas_unused, d, S, x, y, t, playing, bead=(228, 188, 120), cord=(152, 32, 26), length=18, spread=9):
    """珠穗：挂绳 + 珠子 + 流苏（动态层调用）。"""
    by = y + 12
    d.line([(S(x), S(y)), (S(x - 1), S(by))], fill=cord + (255,), width=max(2, int(1.5 * S(1))))
    d.ellipse([S(x - 5), S(by - 4), S(x + 4), S(by + 4)], fill=bead + (255,), outline=(120, 80, 36))
    d.ellipse([S(x - 2.6), S(by - 2.4), S(x + 0.2), S(by - 0.2)], fill=(255, 244, 214))
    _fringe(d, S, x - 0.5, by + 4, t, playing, n=9, length=length, spread=spread, c1=cord, c2=(196, 58, 42))


# ================= ink 月白墨韵 · 古筝 =================
def _base_ink(canvas, S, hover, playing, ss):
    x0, x1, y0, y1 = 256, 524, 40, 148
    canvas.alpha_composite(_glow(canvas.size, S, 390, 88, 182, 88, (255, 244, 224), amax=36, blur=14))
    canvas.alpha_composite(_shadow(canvas.size, S, 390, 151, 126, 9, alpha=100, blur=5))
    g, off = _grad_layer(canvas.size, S, (x0, y0, x1, y1),
                         [(0.0, (186, 122, 76)), (0.42, (148, 84, 50)), (1.0, (92, 48, 26))], radius=14)
    canvas.alpha_composite(g, off)
    d = ImageDraw.Draw(canvas)
    u = S(1)
    d.rounded_rectangle([S(x0), S(y0), S(x1), S(y1)], radius=S(14), outline=(40, 22, 12), width=max(2, int(2.1 * u)))
    d.line([(S(x0 + 24), S(y0 + 5.5)), (S(x1 - 24), S(y0 + 5.5))], fill=(226, 178, 120), width=max(1, int(1.5 * u)))
    for ax in (x0 + 7, x1 - 19):
        d.rounded_rectangle([S(ax), S(y0 + 8), S(ax + 12), S(y1 - 8)], radius=S(3), fill=(34, 26, 24), outline=(10, 8, 8),
                            width=max(1, S(0.9)))
        d.line([(S(ax + 3.4), S(y0 + 12)), (S(ax + 3.4), S(y1 - 12))], fill=(118, 98, 84), width=max(1, int(1.2 * u)))
        d.line([(S(ax + 1.2), S(y0 + 9.6)), (S(ax + 10.8), S(y0 + 9.6))], fill=(214, 174, 110), width=max(1, int(1.1 * u)))
    # 面板描金卷云（下部两角）
    for gx in (x0 + 66, x1 - 66):
        d.arc([S(gx - 13), S(y1 - 24), S(gx + 13), S(y1 - 8)], 200, 340, fill=(224, 186, 124), width=max(1, int(1.3 * u)))
        d.arc([S(gx - 5), S(y1 - 20), S(gx + 9), S(y1 - 10)], 180, 350, fill=(224, 186, 124), width=max(1, int(1.0 * u)))
    # 雁柱
    ys = [58 + i * 7.6 for i in range(7)]
    for i, yi in enumerate(ys):
        px = 390 + (i - 3) * 25 + 7 * math.sin((i - 3) * 0.55)
        bt, bb, bh = 2.0, 4.2, 9.0
        d.polygon([(S(px - bt), S(yi + 1)), (S(px + bt), S(yi + 1)), (S(px + bb), S(yi + bh)), (S(px - bb), S(yi + bh))],
                  fill=(235, 216, 186), outline=(108, 72, 42))
        d.line([(S(px + bb * 0.2), S(yi + 2.2)), (S(px + bb * 0.74), S(yi + bh - 0.6))], fill=(255, 250, 236),
               width=max(1, int(0.9 * u)))
        d.line([(S(px - bb - 1.5), S(yi + bh + 1.2)), (S(px + bb + 1.5), S(yi + bh + 1.2))], fill=(52, 26, 12),
               width=max(1, int(1.2 * u)))
    # 面板分界线 + 朱砂小印
    d.line([(S(x0 + 18), S(y1 - 29)), (S(x1 - 18), S(y1 - 29))], fill=(218, 170, 110), width=max(1, int(1.2 * u)))
    sx, sy = x0 + 27, y1 - 21
    d.rounded_rectangle([S(sx), S(sy), S(sx + 11), S(sy + 11)], radius=S(1.6), fill=(184, 44, 34), outline=(118, 26, 20),
                        width=max(1, S(0.7)))
    for lx in (sx + 3.6, sx + 7.4):
        d.line([(S(lx), S(sy + 2.8)), (S(lx), S(sy + 8.4))], fill=(255, 242, 226), width=max(1, int(0.95 * u)))
    _hover_glow(canvas, S, "ink", hover)
    for kind in ("prev", "play", "next"):
        _draw_ctrl(canvas, S, "ink", kind, hover, playing)


def _motion_ink(img, S, t, playing, hs, hover):
    d = ImageDraw.Draw(img)
    u = S(1)
    ys = [58 + i * 7.6 for i in range(7)]
    for i, yi in enumerate(ys):
        hv = _h(hs, i * 2 + 1) if playing else 0.0
        amp = 0.22 + 2.4 * hv
        ph = t * 6.2 + i * 0.85
        pts = []
        for k in range(49):
            v = k / 48.0
            x = 276 + (504 - 276) * v
            dy = amp * math.sin(math.pi * 3 * v + ph) * math.sin(math.pi * v)
            pts.append((S(x), S(yi + dy)))
        d.line([(px, py + S(1.1)) for px, py in pts], fill=(48, 26, 14), width=max(1, int(1.2 * u)), joint="curve")
        d.line(pts, fill=(248, 236, 208), width=max(1, int(1.25 * u)), joint="curve")
        if playing and hv > 0.22:
            v = (t * 0.34 + i * 0.173) % 1.0
            px_, py_ = pts[int(v * 48)]
            rr = 1.5 + 1.3 * hv
            d.ellipse([px_ - S(rr), py_ - S(rr), px_ + S(rr), py_ + S(rr)], fill=(255, 252, 230))
    # 琴尾朱穗
    _tassel(None, d, S, 507, 142, t, playing, length=18, spread=9)
    # 飘起的墨花 / 朱砂点
    if playing:
        for i in range(9):
            ph = (t * 0.40 + i * 0.137) % 1.0
            px = 312 + i * 19 + 11 * math.sin(t * 0.9 + i * 1.9)
            py = 38 - ph * 30
            al = (1.0 - ph) * (0.30 + 0.70 * _h(hs, i * 2))
            col = (184, 44, 34) if i % 3 == 0 else (40, 52, 70)
            col = tuple(int(c + (246 - c) * (1 - al)) for c in col)  # 尾部渐淡（用浅色模拟，不写 alpha）
            r = 1.4 + (i % 3) * 0.75
            d.ellipse([S(px - r), S(py - r), S(px + r), S(py + r)], fill=col)


# ================= deepblue 海面琉璃 · 琉璃海螺 =================
def _base_deepblue(canvas, S, hover, playing, ss):
    size = canvas.size
    u = S(1)
    canvas.alpha_composite(_glow(size, S, 390, 96, 154, 86, (140, 214, 255), amax=42, blur=14))
    canvas.alpha_composite(_shadow(size, S, 392, 160, 86, 9, alpha=96, blur=5))
    d = ImageDraw.Draw(canvas)
    # 螺旋壳体（内 → 外渐大）
    cxi, cyi, N = 384, 88, 104
    stops = [(0.0, (244, 242, 230)), (0.26, (184, 230, 246)), (0.52, (104, 192, 232)), (0.78, (48, 136, 194)), (1.0, (24, 86, 152))]
    for k in range(N):
        v = k / (N - 1.0)
        ang = 2.25 + v * math.tau * 2.04
        rad = 4 + 56 * (v ** 1.12)
        rr = 5.5 + 23 * (v ** 1.05)
        px = cxi + math.cos(ang) * rad * 1.0
        py = cyi + math.sin(ang) * rad * 0.64
        c = _mix3(stops, v)
        d.ellipse([S(px - rr), S(py - rr), S(px + rr), S(py + rr)], fill=c + (255,), outline=_mix(c, (18, 66, 108), 0.42) + (255,))
        hl = _mix(c, (255, 255, 255), 0.55)
        d.ellipse([S(px - rr * 0.62), S(py - rr * 0.72), S(px - rr * 0.12), S(py - rr * 0.22)], fill=hl + (255,))
        d.ellipse([S(px + rr * 0.20), S(py + rr * 0.34), S(px + rr * 0.44), S(py + rr * 0.56)], fill=_mix(c, (255, 255, 255), 0.30) + (255,))
    # 螺口外唇（翻卷，深水蓝让三颗珠键跳出来）
    lip_pts = [(308, 138), (320, 123), (352, 116), (428, 116), (460, 123), (474, 140), (458, 155), (392, 162), (322, 155)]
    mask = _poly_mask(size, S, lip_pts)
    g, off = _grad_layer(size, S, (306, 114, 476, 164), [(0, (176, 228, 246)), (0.42, (108, 188, 228)), (1, (42, 118, 182))], mask=mask)
    canvas.alpha_composite(g, off)
    d = ImageDraw.Draw(canvas)
    d.line([(S(x), S(y)) for x, y in lip_pts + [lip_pts[0]]], fill=(20, 74, 126), width=max(2, int(1.9 * u)), joint="curve")
    # 唇面高光 + 卷边纹理
    d.arc([S(320), S(120), S(462), S(158)], 200, 340, fill=(206, 240, 254), width=max(1, int(1.5 * u)))
    d.arc([S(330), S(128), S(452), S(164)], 30, 150, fill=(214, 242, 255), width=max(1, int(1.3 * u)))
    for k in range(7):
        gx = 328 + k * 21
        d.line([(S(gx), S(151 + 3.4 * math.sin(k * 1.2))), (S(gx + 5), S(157))], fill=(160, 216, 242), width=max(1, int(1.0 * u)))
    # 螺尖卷纹（右上方小螺旋）
    for k in range(20):
        v = k / 19.0
        a = v * math.tau * 1.4 + 0.5
        rr = 2 + 10 * v
        px = 456 + math.cos(a) * rr
        py = 74 + math.sin(a) * rr * 0.9
        d.ellipse([S(px - 4.6), S(py - 4.6), S(px + 4.6), S(py + 4.6)], fill=_mix((218, 240, 250), (74, 160, 212), v) + (255,),
                  outline=(28, 92, 144))
    # 壳脊水光弧
    for (ax, ay, bx, by) in ((326, 54, 372, 92), (408, 44, 452, 80)):
        d.arc([S(ax), S(ay), S(bx), S(by)], 200, 340, fill=(214, 244, 255), width=max(1, int(1.3 * u)))
    for kind in ("prev", "play", "next"):
        cx_, cy_, rr_, _ = CTRLS["deepblue"][kind]
        canvas.alpha_composite(_glow(size, S, cx_, cy_, rr_ + 5, rr_ + 5, (214, 244, 255), amax=70, blur=4, n=5))
    _hover_glow(canvas, S, "deepblue", hover)
    for kind in ("prev", "play", "next"):
        _draw_ctrl(canvas, S, "deepblue", kind, hover, playing)


def _motion_deepblue(img, S, t, playing, hs, hover):
    d = ImageDraw.Draw(img)
    u = S(1)
    # 上浮气泡
    n = 9 if playing else 4
    for i in range(n):
        sp = 0.18 + 0.05 * (i % 3)
        ph = (t * sp + i * 0.173) % 1.0
        px = 316 + (i * 37) % 150 + 7 * math.sin(t * 1.7 + i * 1.4)
        py = 150 - ph * 122
        rr = 1.2 + (i % 4) * 0.75
        d.ellipse([S(px - rr), S(py - rr), S(px + rr), S(py + rr)], fill=(214, 244, 255), outline=(120, 190, 234))
        if i % 3 == 0:
            d.ellipse([S(px - rr * 0.5), S(py - rr * 0.5), S(px - rr * 0.1), S(py - rr * 0.1)], fill=(255, 255, 255))
    # 壳体闪光星点
    for i, (sx, sy) in enumerate(((338, 78), (420, 66), (444, 112), (366, 102))):
        tw = 0.5 + 0.5 * abs(math.sin(t * 1.9 + i * 1.3)) if playing else 0.35
        rr = 2.0 + 2.8 * tw
        _spark(d, S(sx), S(sy), S(rr), (255, 252, 232) if i % 2 else (224, 248, 255))
    # 水波弧（唇下）
    for k in range(2):
        y = 168 + k * 5
        ph = (t * 0.6 + k * 0.5) % 1.0
        w = 66 - k * 14
        pts = [(S(390 + (j / 16.0 - 0.5) * w * 2 * (0.7 + 0.3 * ph)), S(y + 2.2 * math.sin(j * 0.9 + t * 2.4 + k)))
               for j in range(17)]
        d.line(pts, fill=(120, 188, 226), width=max(1, int(1.2 * u)), joint="curve")


# ================= ice 冰川蓝 · 冰晶风铃 =================
def _ice_crystal(canvas, S, cx, top, bot, w, c_l, c_r, outline=(82, 148, 208)):
    d = ImageDraw.Draw(canvas)
    u = S(1)
    shoulder = top + (bot - top) * 0.36
    waist = bot - (bot - top) * 0.17
    Lp = [(cx, top), (cx - w * 0.46, shoulder), (cx - w * 0.36, waist), (cx, bot)]
    Rp = [(cx, top), (cx + w * 0.46, shoulder), (cx + w * 0.36, waist), (cx, bot)]
    d.polygon([(S(x), S(y)) for x, y in Lp], fill=c_l + (255,))
    d.polygon([(S(x), S(y)) for x, y in Rp], fill=c_r + (255,))
    # 内部切面：深浅三角
    p1 = (cx, top + (bot - top) * 0.10)
    p2 = (cx - w * 0.26, shoulder + 4)
    p3 = (cx - w * 0.20, waist - 6)
    d.polygon([(S(x), S(y)) for x, y in (p1, p2, p3, (cx, bot - (bot - top) * 0.14))], fill=_mix(c_l, (255, 255, 255), 0.45) + (255,))
    p4 = (cx + w * 0.24, shoulder + 6)
    d.polygon([(S(x), S(y)) for x, y in (p1, p4, (cx + w * 0.18, waist - 8), (cx, bot - (bot - top) * 0.20))],
              fill=_mix(c_r, (60, 130, 196), 0.25) + (255,))
    outline_pts = [(cx, top), (cx + w * 0.46, shoulder), (cx + w * 0.36, waist), (cx, bot),
                   (cx - w * 0.36, waist), (cx - w * 0.46, shoulder), (cx, top)]
    d.line([(S(x), S(y)) for x, y in outline_pts], fill=outline + (255,), width=max(2, int(1.9 * u)), joint="curve")
    d.line([(S(cx), S(top + 6)), (S(cx), S(bot - 8))], fill=(255, 255, 255), width=max(1, int(1.2 * u)))


def _base_ice(canvas, S, hover, playing, ss):
    size = canvas.size
    u = S(1)
    canvas.alpha_composite(_glow(size, S, 390, 100, 160, 86, (176, 226, 255), amax=40, blur=14))
    canvas.alpha_composite(_shadow(size, S, 390, 178, 76, 7, alpha=74, blur=4))
    # 冰梁
    g, off = _grad_layer(size, S, (298, 21, 482, 38), [(0, (244, 250, 255)), (0.5, (192, 228, 252)), (1, (134, 194, 238))], radius=8)
    canvas.alpha_composite(g, off)
    d = ImageDraw.Draw(canvas)
    d.rounded_rectangle([S(298), S(21), S(482), S(38)], radius=S(8), outline=(92, 154, 212), width=max(2, int(1.8 * u)))
    d.line([(S(314), S(26.5)), (S(466), S(26.5))], fill=(255, 255, 255), width=max(1, int(1.5 * u)))
    # 梁端小雪晶
    for cx in (296, 484):
        _spark(d, S(cx), S(29.5), S(8.5), (212, 240, 255), 0.42)
        _spark(d, S(cx), S(29.5), S(5.2), (255, 255, 255), 0.42)
    # 吊绳
    for cx in (350, 390, 430):
        d.line([(S(cx), S(38)), (S(cx), S(49))], fill=(132, 182, 220), width=max(1, int(1.4 * u)))
        d.ellipse([S(cx - 3), S(37), S(cx + 3), S(43)], outline=(224, 244, 255), width=max(1, int(1.2 * u)))
    # 三枚垂冰
    _ice_crystal(canvas, S, 350, 46, 166, 31, (226, 246, 255), (146, 206, 246))
    _ice_crystal(canvas, S, 430, 46, 166, 31, (226, 246, 255), (146, 206, 246))
    _ice_crystal(canvas, S, 390, 45, 178, 38, (238, 250, 255), (158, 216, 250))
    _hover_glow(canvas, S, "ice", hover)
    for kind in ("prev", "play", "next"):
        _draw_ctrl(canvas, S, "ice", kind, hover, playing)


def _motion_ice(img, S, t, playing, hs, hover):
    d = ImageDraw.Draw(img)
    u = S(1)
    # 两侧小冰棱（轻摆）
    for i, (cx, top, ln) in enumerate(((318, 38, 46), (462, 38, 58))):
        sw = math.sin(t * 1.9 + i * 1.7) * (3.4 if playing else 1.0)
        bx = cx + sw
        d.line([(S(cx), S(top)), (S(bx), S(top + ln))], fill=(132, 182, 220), width=max(1, int(1.3 * u)))
        d.polygon([(S(bx), S(top + ln - 2)), (S(bx + 6), S(top + ln + 9)), (S(bx), S(top + ln + 22)), (S(bx - 6), S(top + ln + 9))],
                  fill=(214, 240, 255), outline=(104, 166, 216))
        d.line([(S(bx), S(top + ln + 2)), (S(bx), S(top + ln + 18))], fill=(255, 255, 255), width=max(1, int(1.0 * u)))
    # 飘雪
    n = 12 if playing else 6
    for i in range(n):
        sp = 0.16 + 0.05 * (i % 4)
        ph = (t * sp + i * 0.137) % 1.0
        px = 286 + (i * 53) % 208 + 9 * math.sin(t * 1.3 + i * 1.1)
        py = -4 + ph * 198
        rr = 1.6 + (i % 3) * 0.9
        col = (255, 255, 255) if i % 3 else (214, 240, 255)
        if i % 4 == 0:
            for a in range(3):
                ang = a * math.pi / 3
                dx, dy = math.cos(ang) * rr * 2.2, math.sin(ang) * rr * 2.2
                d.line([(S(px - dx), S(py - dy)), (S(px + dx), S(py + dy))], fill=col, width=max(1, int(0.9 * u)))
        else:
            d.ellipse([S(px - rr), S(py - rr), S(px + rr), S(py + rr)], fill=col)
    # 冰晶星芒
    for i, (sx, sy) in enumerate(((330, 90), (450, 92), (374, 150), (406, 156))):
        tw = 0.45 + 0.55 * abs(math.sin(t * 2.0 + i * 1.4)) if playing else 0.4
        rr = 2.0 + 3.0 * tw
        _spark(d, S(sx), S(sy), S(rr), (255, 255, 255) if i % 2 else (212, 240, 255))


# ================= pearl 珍珠白 · 珍珠贝 =================
def _fan_pts(cx, cy, r0, r1, a0, a1, n=56, lobes=0, lobe_amp=0.0):
    pts = []
    for k in range(n + 1):
        v = k / float(n)
        a = math.radians(a0 + (a1 - a0) * v)
        rr = r1 + lobe_amp * math.cos(v * math.tau * lobes)
        pts.append((cx + math.cos(a) * rr, cy + math.sin(a) * rr))
    pts.append((cx + math.cos(math.radians(a1)) * r0, cy + math.sin(math.radians(a1)) * r0))
    pts.append((cx + math.cos(math.radians(a0)) * r0, cy + math.sin(math.radians(a0)) * r0))
    return pts


def _base_pearl(canvas, S, hover, playing, ss):
    size = canvas.size
    u = S(1)
    canvas.alpha_composite(_glow(size, S, 390, 96, 168, 88, (255, 244, 228), amax=42, blur=14))
    canvas.alpha_composite(_shadow(size, S, 390, 165, 90, 9, alpha=92, blur=5))
    d = ImageDraw.Draw(canvas)
    # 1) 上壳（掀起的扇形贝壳盖）
    hx, hy = 390, 120
    top_pts = _fan_pts(hx, hy, 0, 86, 198, 342, 60, 8, 5.0)
    mask = _poly_mask(size, S, top_pts)
    g, off = _grad_layer(size, S, (300, 26, 480, 122), [(0, (253, 246, 236)), (0.5, (240, 220, 194)), (1, (200, 162, 122))], mask=mask)
    canvas.alpha_composite(g, off)
    d = ImageDraw.Draw(canvas)
    d.line([(S(x), S(y)) for x, y in top_pts + [top_pts[0]]], fill=(146, 108, 74), width=max(2, int(2.0 * u)))
    for k in range(9):
        a = math.radians(206 + k * 16)
        r1 = 82 + 5 * math.cos(k * 0.66)
        d.line([(S(hx + math.cos(a) * 12), S(hy + math.sin(a) * 12)), (S(hx + math.cos(a) * r1), S(hy + math.sin(a) * r1))],
               fill=(186, 148, 110), width=max(1, int(1.5 * u)))
        d.line([(S(hx + math.cos(a + 0.03) * 30), S(hy + math.sin(a + 0.03) * 30)),
                (S(hx + math.cos(a + 0.03) * (r1 - 8)), S(hy + math.sin(a + 0.03) * (r1 - 8)))], fill=(255, 248, 238), width=max(1, int(1.0 * u)))
    # 2) 壳内暖光（略偏粉橘，衬出白珠）
    layer, off = _radial_ellipse(S, 390, 118, 64, 42, (255, 248, 238), (226, 176, 156), 1.25)
    canvas.alpha_composite(layer, off)
    d = ImageDraw.Draw(canvas)
    # 3) 下壳（贝壳碗）
    bowl_pts = [(302, 124)] + [(390 + math.cos(math.radians(a)) * 88, 122 + math.sin(math.radians(a)) * 42) for a in range(0, 181, 4)] + [(478, 124)]
    mask = _poly_mask(size, S, bowl_pts)
    g, off = _grad_layer(size, S, (300, 120, 480, 166), [(0, (240, 206, 180)), (0.45, (212, 168, 132)), (1, (160, 118, 82))], mask=mask)
    canvas.alpha_composite(g, off)
    d = ImageDraw.Draw(canvas)
    d.line([(S(x), S(y)) for x, y in bowl_pts], fill=(140, 102, 68), width=max(2, int(2.0 * u)), joint="curve")
    for k in range(7):
        a = math.radians(22 + k * 22.6)
        d.line([(S(390), S(160)), (S(390 + math.cos(a) * 84), S(122 + math.sin(a) * 38))], fill=(150, 112, 78), width=max(1, int(1.4 * u)))
        d.line([(S(390 + 6), S(158)), (S(390 + math.cos(a + 0.02) * 76), S(122 + math.sin(a + 0.02) * 32))], fill=(244, 222, 200), width=max(1, int(1.0 * u)))
    # 4) 贝口前缘（只画下弧 + 柔和内沿，不做整圈"微笑线"）
    layer, off = _radial_ellipse(S, 390, 122, 88, 16, (250, 232, 214), (200, 154, 122), 1.2)
    canvas.alpha_composite(layer, off)
    d = ImageDraw.Draw(canvas)
    d.arc([S(302), S(106), S(478), S(138)], 12, 168, fill=(150, 112, 78), width=max(2, int(1.9 * u)))
    d.arc([S(314), S(110), S(466), S(132)], 24, 156, fill=(255, 244, 230), width=max(1, int(1.4 * u)))
    # 5) 珠下落影 + 珠键
    for kind in ("prev", "play", "next"):
        cx_, cy_, rr_, _ = CTRLS["pearl"][kind]
        canvas.alpha_composite(_soft_ellipse(size, S, cx_ + 1.5, cy_ + rr_ * 0.80, rr_ * 1.02, rr_ * 0.40, (104, 66, 40), alpha=120, blur=2.4))
    _hover_glow(canvas, S, "pearl", hover)
    for kind in ("prev", "play", "next"):
        _draw_ctrl(canvas, S, "pearl", kind, hover, playing)


def _motion_pearl(img, S, t, playing, hs, hover):
    d = ImageDraw.Draw(img)
    u = S(1)
    # 珍珠星芒
    for i, (sx, sy, base) in enumerate(((390, 104, 4.2), (346, 122, 3.0), (434, 122, 3.0), (352, 66, 2.6))):
        tw = 0.45 + 0.55 * abs(math.sin(t * 2.1 + i * 1.2)) if playing else 0.35
        _spark(d, S(sx), S(sy), S(base * (0.55 + 0.6 * tw)), (255, 252, 236) if i < 3 else (246, 228, 196))
    # 小泡泡
    n = 7 if playing else 3
    for i in range(n):
        ph = (t * (0.16 + 0.04 * (i % 3)) + i * 0.161) % 1.0
        px = 318 + (i * 41) % 146 + 6 * math.sin(t * 1.5 + i)
        py = 152 - ph * 112
        rr = 1.1 + (i % 3) * 0.7
        d.ellipse([S(px - rr), S(py - rr), S(px + rr), S(py + rr)], fill=(255, 252, 244), outline=(198, 174, 140))
    # 贝壳柔光点
    for i in range(6):
        a = math.radians(204 + i * 27)
        tw = 0.4 + 0.6 * abs(math.sin(t * 1.4 + i * 1.1)) if playing else 0.3
        rr = 1.2 + 1.6 * tw
        px, py = 390 + math.cos(a) * 70, 120 + math.sin(a) * 70
        d.ellipse([S(px - rr), S(py - rr), S(px + rr), S(py + rr)], fill=(255, 252, 242))


# ================= gold 鎏金黄 · 编钟 =================
def _bell_pts(cx, top, bot, wt, wb):
    pts = []
    pts += [(cx - wt * 0.5, top + 6), (cx - wt * 0.5 - 1, top + 2), (cx - wt * 0.26, top), (cx + wt * 0.26, top),
            (cx + wt * 0.5 + 1, top + 2), (cx + wt * 0.5, top + 6)]
    pts += [(cx + wb * 0.42, top + (bot - top) * 0.58), (cx + wb * 0.5, bot - 8), (cx + wb * 0.5 - 2, bot)]
    for k in range(1, 9):
        v = k / 9.0
        pts.append((cx + wb * 0.5 - 2 - (wb - 4) * v, bot - 9.5 * math.sin(math.pi * v) - 1.5))
    pts += [(cx - wb * 0.5 + 2, bot), (cx - wb * 0.5, bot - 8), (cx - wb * 0.42, top + (bot - top) * 0.58)]
    return pts


def _gold_bell(canvas, S, cx, top, bot, wt, wb, kind, ctrl_cy, ctrl_r, hover, playing):
    size = canvas.size
    u = S(1)
    hov = (hover == kind)
    if hov:
        canvas.alpha_composite(_glow(size, S, cx, (top + bot) / 2.0, wb * 0.78, (bot - top) * 0.66, (255, 214, 120), amax=120, blur=7, n=7))
    pts = _bell_pts(cx, top, bot, wt, wb)
    mask = _poly_mask(size, S, pts)
    stops = [(0, (255, 236, 168)), (0.4, (248, 204, 108)), (0.75, (214, 156, 66)), (1, (156, 100, 36))] if hov else \
            [(0, (248, 212, 126)), (0.36, (222, 166, 66)), (0.72, (176, 116, 38)), (1, (118, 72, 20))]
    g, off = _grad_layer(size, S, (cx - wb * 0.5 - 2, top - 1, cx + wb * 0.5 + 2, bot + 1), stops, mask=mask)
    canvas.alpha_composite(g, off)
    d = ImageDraw.Draw(canvas)
    d.line([(S(x), S(y)) for x, y in pts + [pts[0]]], fill=(255, 244, 196) if hov else (92, 56, 14),
           width=max(2, int((3.0 if hov else 2.2) * u)), joint="curve")
    # 钟面纹：上部乳钉 3×3、下部弦纹
    hh = bot - top
    for row in range(3):
        yy = top + hh * (0.10 + row * 0.092)
        span = (wt * 0.5 - 3.2) + (wb * 0.5 - wt * 0.5) * (row * 0.092 / 0.58)
        for cc in (-1, 0, 1):
            bx = cx + cc * span * 0.62
            rr = 2.15 if kind == "play" else 1.85
            d.ellipse([S(bx - rr), S(yy - rr), S(bx + rr), S(yy + rr)], fill=(255, 228, 152), outline=(118, 76, 26))
    for k, dy in enumerate((0.86, 0.90)):
        yy = top + hh * dy
        hw = wb * (0.36 + 0.03 * k)
        d.line([(S(cx - hw), S(yy)), (S(cx + hw), S(yy))], fill=(112, 70, 22), width=max(1, int(1.2 * u)))
    # 钟钮
    d.ellipse([S(cx - 4.5), S(top - 3.5), S(cx + 4.5), S(top + 4)], fill=(232, 190, 104), outline=(104, 64, 20))
    d.ellipse([S(cx - 1.8), S(top - 0.8), S(cx + 1.8), S(top + 2.2)], fill=(60, 32, 10))
    _icon(d, S, cx, ctrl_cy, ctrl_r * 0.92, kind, playing, (72, 38, 8) if not hov else (52, 24, 2))


def _base_gold(canvas, S, hover, playing, ss):
    size = canvas.size
    u = S(1)
    canvas.alpha_composite(_glow(size, S, 390, 94, 176, 86, (255, 208, 126), amax=36, blur=14))
    canvas.alpha_composite(_shadow(size, S, 390, 174, 100, 8, alpha=98, blur=4))
    d = ImageDraw.Draw(canvas)
    # 立柱
    for px in (306, 474):
        g, off = _grad_layer(size, S, (px - 5, 34, px + 5, 172), [(0, (120, 50, 30)), (0.5, (88, 34, 20)), (1, (58, 22, 12))], radius=3)
        canvas.alpha_composite(g, off)
        d = ImageDraw.Draw(canvas)
        d.rounded_rectangle([S(px - 5), S(34), S(px + 5), S(172)], radius=S(3), outline=(40, 16, 8), width=max(1, S(1)))
        d.line([(S(px - 2.4), S(44)), (S(px - 2.4), S(154))], fill=(168, 86, 50), width=max(1, int(1.2 * u)))
        for gy in (160, 30):
            d.rounded_rectangle([S(px - 8.5), S(gy), S(px + 8.5), S(gy + 9.5)], radius=S(2), fill=(226, 180, 96), outline=(112, 70, 22),
                                width=max(1, S(0.9)))
            d.line([(S(px - 5), S(gy + 2.4)), (S(px + 5), S(gy + 2.4))], fill=(255, 236, 176), width=max(1, int(1.0 * u)))
    # 横梁
    g, off = _grad_layer(size, S, (290, 19, 490, 36), [(0, (130, 54, 32)), (0.5, (98, 38, 22)), (1, (66, 24, 12))], radius=4)
    canvas.alpha_composite(g, off)
    d = ImageDraw.Draw(canvas)
    d.rounded_rectangle([S(290), S(19), S(490), S(36)], radius=S(4), outline=(40, 16, 8), width=max(1, int(1.5 * u)))
    for yy in (22.8, 32.4):
        d.line([(S(298), S(yy)), (S(482), S(yy))], fill=(232, 188, 104), width=max(1, int(1.2 * u)))
    # 梁端云纹卷头
    for ex in (290, 490):
        d.arc([S(ex - 7), S(17), S(ex + 7), S(38)], 90, 270, fill=(232, 188, 104), width=max(2, int(2.0 * u)))
        d.arc([S(ex - 3), S(23), S(ex + 4), S(32)], 90, 270, fill=(255, 222, 150), width=max(1, int(1.4 * u)))
    # 吊环
    for hx in (350, 390, 430):
        d.ellipse([S(hx - 4.5), S(36), S(hx + 4.5), S(46)], outline=(232, 190, 110), width=max(2, int(1.7 * u)))
        d.ellipse([S(hx - 1.6), S(38.4), S(hx + 1.6), S(41.6)], fill=(255, 232, 170))
    # 三枚钟：两侧小钟 + 中央大钟
    gprev = CTRLS["gold"]["prev"]; gplay = CTRLS["gold"]["play"]; gnext = CTRLS["gold"]["next"]
    _gold_bell(canvas, S, 350, 48, 128, 22, 34, "prev", gprev[1], gprev[2], hover, playing)
    _gold_bell(canvas, S, 430, 48, 128, 22, 34, "next", gnext[1], gnext[2], hover, playing)
    _gold_bell(canvas, S, 390, 45, 158, 31, 47, "play", gplay[1], gplay[2], hover, playing)


def _motion_gold(img, S, t, playing, hs, hover):
    d = ImageDraw.Draw(img)
    u = S(1)
    # 钟锤摆动
    for i, (cx, top, bot) in enumerate(((350, 48, 128), (390, 45, 158), (430, 48, 128))):
        sw = math.sin(t * 2.6 + i * 1.3) * (5.0 if playing else 0.8)
        anchor_y = bot - 12
        ex, ey = cx + sw, bot + 10
        d.line([(S(cx), S(anchor_y)), (S(ex), S(ey))], fill=(96, 56, 18), width=max(2, int(1.6 * u)))
        d.ellipse([S(ex - 3.6), S(ey - 2), S(ex + 3.6), S(ey + 5.4)], fill=(246, 208, 118), outline=(104, 62, 18))
        d.ellipse([S(ex - 1.6), S(ey + 0.2), S(ex + 0.8), S(ey + 2.4)], fill=(255, 244, 200))
    # 金屑上浮
    if playing:
        for i in range(9):
            ph = (t * (0.30 + 0.05 * (i % 3)) + i * 0.143) % 1.0
            px = 304 + (i * 43) % 174 + 7 * math.sin(t * 1.1 + i * 1.7)
            py = 22 - ph * 16
            r = 1.3 + (i % 3) * 0.7
            col = (255, 232, 156) if i % 2 else (255, 208, 118)
            d.ellipse([S(px - r), S(py - r), S(px + r), S(py + r)], fill=col)
    # 钟身星芒
    for i, (sx, sy) in enumerate(((350, 70), (390, 78), (430, 70), (316, 104), (464, 104))):
        tw = 0.45 + 0.55 * abs(math.sin(t * 2.2 + i * 1.4)) if playing else 0.3
        _spark(d, S(sx), S(sy), S(2.0 + 2.5 * tw), (255, 246, 204))


# ================= emerald 翡翠绿 · 玉排箫 =================
def _base_emerald(canvas, S, hover, playing, ss):
    size = canvas.size
    u = S(1)
    canvas.alpha_composite(_glow(size, S, 390, 100, 160, 86, (112, 234, 194), amax=38, blur=14))
    canvas.alpha_composite(_shadow(size, S, 390, 172, 84, 8, alpha=94, blur=4))
    d = ImageDraw.Draw(canvas)
    tops = [60, 48, 38, 28, 38, 48, 60]
    centers = [390 + (i - 3) * 20 for i in range(7)]
    bw, bottom = 17, 168
    for cx, ty in zip(centers, tops):
        g, off = _grad_layer(size, S, (cx - bw / 2, ty, cx + bw / 2, bottom),
                             [(0, (176, 238, 212)), (0.35, (106, 208, 172)), (0.8, (50, 160, 126)), (1, (28, 118, 92))], radius=8)
        canvas.alpha_composite(g, off)
        d = ImageDraw.Draw(canvas)
        d.rounded_rectangle([S(cx - bw / 2), S(ty), S(cx + bw / 2), S(bottom)], radius=S(8), outline=(16, 86, 66), width=max(2, int(1.6 * u)))
        d.line([(S(cx - bw * 0.24), S(ty + 9)), (S(cx - bw * 0.24), S(bottom - 10))], fill=(216, 250, 238), width=max(1, int(1.5 * u)))
        # 顶端吹口
        d.ellipse([S(cx - bw / 2 + 1.6), S(ty - 2.6), S(cx + bw / 2 - 1.6), S(ty + 5.6)], fill=(8, 62, 50),
                  outline=(216, 252, 238), width=max(1, int(1.2 * u)))
        d.ellipse([S(cx - bw * 0.20), S(ty + 0.6), S(cx + bw * 0.06), S(ty + 2.2)], fill=(72, 168, 140))
    # 竹节纹（两侧露出）
    for cx in centers:
        for yy in (108, 148):
            d.line([(S(cx - bw / 2 + 1.5), S(yy)), (S(cx + bw / 2 - 1.5), S(yy))], fill=(22, 102, 82), width=max(1, int(1.2 * u)))
    # 两道朱漆束带
    for by in (88, 130):
        g, off = _grad_layer(size, S, (316, by, 464, by + 8), [(0, (170, 54, 42)), (0.5, (132, 36, 28)), (1, (98, 24, 18))], radius=2)
        canvas.alpha_composite(g, off)
        d = ImageDraw.Draw(canvas)
        d.rounded_rectangle([S(316), S(by), S(464), S(by + 8)], radius=S(2), outline=(70, 16, 12), width=max(1, S(0.9)))
        for yy in (by + 1.6, by + 6.4):
            d.line([(S(320), S(yy)), (S(460), S(yy))], fill=(232, 196, 120), width=max(1, int(0.9 * u)))
    # 束带金扣
    for bx in (390,):
        d.rounded_rectangle([S(bx - 6), S(86.4), S(bx + 6), S(97.6)], radius=S(2), fill=(232, 190, 110), outline=(112, 70, 22), width=max(1, S(0.9)))
        d.ellipse([S(bx - 2.4), S(89.4), S(bx + 2.4), S(94.6)], fill=(120, 44, 30))
    _hover_glow(canvas, S, "emerald", hover)
    for kind in ("prev", "play", "next"):
        _draw_ctrl(canvas, S, "emerald", kind, hover, playing)


def _motion_emerald(img, S, t, playing, hs, hover):
    d = ImageDraw.Draw(img)
    u = S(1)
    # 箫口气流光点
    tops = [60, 48, 38, 28, 38, 48, 60]
    centers = [390 + (i - 3) * 20 for i in range(7)]
    if playing:
        for i, (cx, ty) in enumerate(zip(centers, tops)):
            ph = (t * (0.42 + 0.08 * _h(hs, i * 2)) + i * 0.137) % 1.0
            py = ty - 4 - ph * 26
            px = cx + 5 * math.sin(t * 2.0 + i * 1.3)
            r = 1.2 + (i % 3) * 0.55
            col = (176, 246, 220) if i % 2 else (124, 228, 196)
            d.ellipse([S(px - r), S(py - r), S(px + r), S(py + r)], fill=col)
    # 右侧玉佩流苏
    _tassel(None, d, S, 466, 92, t, playing, bead=(176, 240, 214), cord=(166, 50, 38), length=20, spread=9)
    # 玉光星芒
    for i, (sx, sy) in enumerate(((350, 100), (390, 98), (430, 100), (464, 72), (318, 74))):
        tw = 0.45 + 0.55 * abs(math.sin(t * 1.9 + i * 1.4)) if playing else 0.3
        _spark(d, S(sx), S(sy), S(1.8 + 2.2 * tw), (224, 255, 244))


# ================= sakura 樱花粉 · 樱花风铃 =================
def _blossom_shape(canvas, S, cx, cy, r, petal_fill, petal_edge, center_fill):
    d = ImageDraw.Draw(canvas)
    for i in range(5):
        a = -math.pi / 2 + i * math.tau / 5
        px = cx + math.cos(a) * r * 0.56
        py = cy + math.sin(a) * r * 0.56
        pts = _rot_ell_pts(px, py, r * 0.52, r * 0.36, math.degrees(a), 14)
        d.polygon([(S(x), S(y)) for x, y in pts], fill=petal_fill, outline=petal_edge)
    d.ellipse([S(cx - r * 0.24), S(cy - r * 0.24), S(cx + r * 0.24), S(cy + r * 0.24)], fill=center_fill)


def _base_sakura(canvas, S, hover, playing, ss):
    size = canvas.size
    u = S(1)
    canvas.alpha_composite(_glow(size, S, 390, 90, 164, 88, (255, 196, 220), amax=40, blur=14))
    canvas.alpha_composite(_shadow(size, S, 390, 180, 64, 6, alpha=64, blur=4))
    d = ImageDraw.Draw(canvas)
    # 樱枝
    branch = [(290, 42), (318, 30), (352, 24), (390, 26), (428, 24), (460, 28), (488, 40)]
    d.line([(S(x), S(y + 1.8)) for x, y in branch], fill=(104, 62, 64), width=max(3, int(4.8 * u)), joint="curve")
    d.line([(S(x), S(y)) for x, y in branch], fill=(148, 98, 98), width=max(2, int(3.0 * u)), joint="curve")
    # 枝上小花苞/樱
    _blossom_shape(canvas, S, 322, 28, 7.5, (255, 204, 224), (214, 124, 158), (255, 240, 204))
    _blossom_shape(canvas, S, 462, 26, 7.5, (255, 214, 230), (214, 124, 158), (255, 240, 204))
    _blossom_shape(canvas, S, 440, 22, 5.2, (255, 224, 236), (214, 124, 158), (255, 240, 204))
    # 吊绳
    d.line([(S(390), S(24)), (S(390), S(47))], fill=(140, 96, 112), width=max(1, int(1.4 * u)))
    # 玻璃风铃罩
    dome = [(390 + math.cos(math.radians(a)) * 36, 86 + math.sin(math.radians(a)) * 38) for a in range(180, 361, 5)]
    dome += [(426, 98), (354, 98)]
    mask = _poly_mask(size, S, dome)
    g, off = _grad_layer(size, S, (352, 46, 428, 99), [(0, (255, 246, 250)), (0.45, (253, 200, 224)), (1, (226, 132, 168))], mask=mask)
    canvas.alpha_composite(g, off)
    d = ImageDraw.Draw(canvas)
    d.line([(S(x), S(y)) for x, y in dome + [dome[0]]], fill=(150, 84, 112), width=max(2, int(2.0 * u)), joint="curve")
    # 玻璃高光
    d.arc([S(362), S(54), S(404), S(96)], 200, 290, fill=(255, 255, 255), width=max(2, int(2.4 * u)))
    d.line([(S(414), S(68)), (S(418), S(86))], fill=(255, 236, 244), width=max(1, int(1.6 * u)))
    # 铃口
    layer, off = _radial_ellipse(S, 390, 98, 36, 7, (255, 226, 238), (206, 128, 160), 1.1)
    canvas.alpha_composite(layer, off)
    d = ImageDraw.Draw(canvas)
    d.ellipse([S(354), S(91), S(426), S(105)], outline=(158, 90, 118), width=max(2, int(1.7 * u)))
    d.ellipse([S(364), S(94.4), S(416), S(101.6)], fill=(234, 152, 184))
    # 铃身彩绘樱
    _blossom_shape(canvas, S, 390, 72, 11.5, (255, 244, 248), (228, 110, 150), (255, 210, 140))
    # 垂绳到三朵樱花键
    for (x0, y0, x1, y1) in ((390, 100, 390, 128), (364, 101, 350, 124), (416, 101, 430, 124)):
        mx = (x0 + x1) / 2.0 + (2 if x1 > x0 else -2)
        my = (y0 + y1) / 2.0
        d.line([(S(x0), S(y0)), (S(mx), S(my)), (S(x1), S(y1))],
               fill=(150, 104, 122), width=max(1, int(1.4 * u)), joint="curve")
    _hover_glow(canvas, S, "sakura", hover)
    for kind in ("prev", "play", "next"):
        _draw_ctrl(canvas, S, "sakura", kind, hover, playing)


def _motion_sakura(img, S, t, playing, hs, hover):
    d = ImageDraw.Draw(img)
    u = S(1)
    # 落樱
    n = 10 if playing else 5
    for i in range(n):
        sp = 0.17 + 0.05 * (i % 3)
        ph = (t * sp + i * 0.137) % 1.0
        px = 278 + (i * 47) % 224 + 14 * math.sin(t * 1.1 + i * 1.9)
        py = 8 + ph * 186
        ang = math.degrees(t * (0.9 + 0.2 * (i % 3)) + i * 1.3)
        a, b = 4.2 + (i % 3) * 0.8, 2.4 + (i % 2) * 0.5
        col = (255, 190, 214) if i % 3 else ((255, 222, 234) if i % 2 else (242, 160, 192))
        pts = _rot_ell_pts(px, py, a, b, ang, 12)
        d.polygon([(S(x), S(y)) for x, y in pts], fill=col)
    # 风铃小星芒
    for i, (sx, sy) in enumerate(((374, 62), (412, 84), (390, 150))):
        tw = 0.4 + 0.6 * abs(math.sin(t * 2.0 + i * 1.5)) if playing else 0.25
        _spark(d, S(sx), S(sy), S(1.8 + 2.4 * tw), (255, 250, 252) if i != 2 else (255, 230, 200))
    # 樱花键轻晃光点
    if playing:
        for i in range(4):
            ph = (t * 0.5 + i * 0.23) % 1.0
            px = 334 + i * 36 + 6 * math.sin(t * 1.6 + i)
            py = 160 - ph * 12
            d.ellipse([S(px - 1.6), S(py - 1.6), S(px + 1.6), S(py + 1.6)], fill=(255, 226, 238))


# ================= twilight 暮光紫 · 月琴 =================
def _base_twilight(canvas, S, hover, playing, ss):
    size = canvas.size
    u = S(1)
    canvas.alpha_composite(_glow(size, S, 390, 104, 162, 88, (150, 120, 255), amax=46, blur=15))
    canvas.alpha_composite(_shadow(size, S, 390, 173, 62, 8, alpha=100, blur=4))
    d = ImageDraw.Draw(canvas)
    # 琴颈
    g, off = _grad_layer(size, S, (383, 24, 397, 74), [(0, (104, 82, 186)), (0.5, (64, 48, 136)), (1, (38, 28, 92))], radius=3)
    canvas.alpha_composite(g, off)
    d = ImageDraw.Draw(canvas)
    d.rounded_rectangle([S(383), S(24), S(397), S(74)], radius=S(3), outline=(24, 16, 62), width=max(1, int(1.4 * u)))
    # 琴头
    g, off = _grad_layer(size, S, (375, 9, 405, 30), [(0, (122, 96, 206)), (1, (50, 36, 112))], radius=6)
    canvas.alpha_composite(g, off)
    d = ImageDraw.Draw(canvas)
    d.rounded_rectangle([S(375), S(9), S(405), S(30)], radius=S(6), outline=(24, 16, 62), width=max(1, int(1.5 * u)))
    # 四轸
    for sx, sy in ((370, 15), (373, 22), (410, 15), (407, 22)):
        ax = 390 + (4 if sx > 390 else -4)
        d.line([(S(ax), S(sy)), (S(sx), S(sy))], fill=(96, 74, 168), width=max(2, int(2.0 * u)))
        d.ellipse([S(sx - 3.4), S(sy - 3.4), S(sx + 3.4), S(sy + 3.4)], fill=(216, 198, 255), outline=(90, 70, 158),
                  width=max(1, int(0.9 * u)))
    # 月琴盘面（圆月）
    layer, off = _radial_disc(S, 390, 114, 54, (96, 80, 188), (26, 16, 70), 1.25)
    canvas.alpha_composite(layer, off)
    d = ImageDraw.Draw(canvas)
    d.ellipse([S(336), S(60), S(444), S(168)], outline=(190, 168, 255), width=max(2, int(2.6 * u)))
    d.ellipse([S(341), S(65), S(439), S(163)], outline=(126, 104, 210), width=max(1, int(1.1 * u)))
    # 月面环形山暗纹
    for (px, py, pr, ry) in ((368, 84, 9, 6), (420, 78, 5, 3.6), (412, 102, 4, 2.8)):
        d.ellipse([S(px - pr), S(py - ry), S(px + pr), S(py + ry)], outline=(70, 54, 154), width=max(1, int(1.2 * u)))
    # 月牙浅纹（左上）
    for k in range(10):
        v = k / 9.0
        a = math.radians(150 + v * 90)
        rr = 34
        d.ellipse([S(390 + math.cos(a) * rr - 1.2), S(114 + math.sin(a) * rr - 1.2), S(390 + math.cos(a) * rr + 1.2), S(114 + math.sin(a) * rr + 1.2)],
                  fill=(196, 178, 255))
    # 弦桥
    d.rounded_rectangle([S(377), S(92), S(403), S(98)], radius=S(2), fill=(226, 212, 255), outline=(66, 46, 136), width=max(1, S(0.9)))
    _hover_glow(canvas, S, "twilight", hover)
    for kind in ("prev", "play", "next"):
        _draw_ctrl(canvas, S, "twilight", kind, hover, playing)


def _motion_twilight(img, S, t, playing, hs, hover):
    d = ImageDraw.Draw(img)
    u = S(1)
    # 四弦振动（琴颈 → 弦桥）
    for i, xn in enumerate((384, 388, 392, 396)):
        hv = _h(hs, i * 3 + 1) if playing else 0.0
        amp = 0.25 + 2.2 * hv
        pts = []
        for k in range(15):
            v = k / 14.0
            y = 54 + 40 * v
            dx = amp * math.sin(math.pi * v) * math.sin(v * math.pi * 2 + t * 7.0 + i * 0.8)
            pts.append((S(xn + dx), S(y)))
        d.line(pts, fill=(238, 230, 255), width=max(1, int(1.25 * u)), joint="curve")
        if playing and hv > 0.25:
            v = (t * 0.33 + i * 0.19) % 1.0
            px_, py_ = pts[int(v * 14)]
            rr = 1.3 + 1.2 * hv
            d.ellipse([px_ - S(rr), py_ - S(rr), px_ + S(rr), py_ + S(rr)], fill=(255, 250, 236))
    # 星芒环绕
    n = 8 if playing else 4
    for i in range(n):
        a = t * 0.25 + i * math.tau / n
        rad = 66 + 8 * math.sin(t * 0.8 + i * 1.7)
        px = 390 + math.cos(a) * rad
        py = 112 + math.sin(a) * rad * 0.72
        tw = 0.45 + 0.55 * abs(math.sin(t * 2.0 + i * 1.3)) if playing else 0.3
        col = (244, 236, 255) if i % 3 else (255, 226, 170)
        if i % 2 == 0:
            _spark(d, S(px), S(py), S(1.8 + 2.6 * tw), col)
        else:
            r = 1.0 + 1.0 * tw
            d.ellipse([S(px - r), S(py - r), S(px + r), S(py + r)], fill=col)
    # 星屑上浮
    if playing:
        for i in range(7):
            ph = (t * 0.3 + i * 0.151) % 1.0
            px = 318 + (i * 31) % 144 + 8 * math.sin(t * 1.2 + i * 2.1)
            py = 168 - ph * 150
            r = 1.0 + (i % 3) * 0.5
            d.ellipse([S(px - r), S(py - r), S(px + r), S(py + r)], fill=(206, 190, 255))


# ================= sunset 落日橙 · 陶笛 =================
def _base_sunset(canvas, S, hover, playing, ss):
    size = canvas.size
    u = S(1)
    canvas.alpha_composite(_glow(size, S, 392, 100, 172, 88, (255, 190, 120), amax=42, blur=14))
    canvas.alpha_composite(_shadow(size, S, 392, 171, 72, 8, alpha=96, blur=4))
    # 笛身（微倾的陶梨形）
    body = _rot_ell_pts(392, 106, 64, 48, -12, 72)
    mask = _poly_mask(size, S, body)
    g, off = _grad_layer(size, S, (324, 54, 460, 158), [(0, (248, 162, 88)), (0.4, (212, 108, 50)), (0.8, (162, 68, 28)), (1, (112, 42, 16))], mask=mask)
    canvas.alpha_composite(g, off)
    d = ImageDraw.Draw(canvas)
    # 笛嘴（右上）
    mp = [(432, 76), (486, 52), (493, 66), (446, 98)]
    mask2 = _poly_mask(size, S, mp)
    g, off = _grad_layer(size, S, (430, 50, 496, 100), [(0, (204, 100, 46)), (1, (128, 50, 20))], mask=mask2)
    canvas.alpha_composite(g, off)
    d = ImageDraw.Draw(canvas)
    d.line([(S(x), S(y)) for x, y in mp + [mp[0]]], fill=(76, 28, 8), width=max(2, int(2.0 * u)), joint="curve")
    d.ellipse([S(480), S(54), S(495), S(67)], fill=(34, 12, 5), outline=(232, 170, 104), width=max(1, int(1.4 * u)))
    # 笛身轮廓与柔光
    d.line([(S(x), S(y)) for x, y in body + [body[0]]], fill=(72, 26, 8), width=max(2, int(2.3 * u)), joint="curve")
    hl = _rot_ell_pts(366, 82, 17, 7.5, -20, 28)
    d.polygon([(S(x), S(y)) for x, y in hl], fill=(255, 206, 140))
    hl2 = _rot_ell_pts(362, 79, 8, 3.2, -20, 20)
    d.polygon([(S(x), S(y)) for x, y in hl2], fill=(255, 236, 196))
    # 彩绘落日纹（右上肩）
    for rr, wd in ((13, 1.8), (8.5, 1.4)):
        xx, yy = 418, 86
        d.ellipse([S(xx - rr), S(yy - rr), S(xx + rr), S(yy + rr)], outline=(255, 222, 172), width=max(1, int(wd * u)))
    d.ellipse([S(418 - 4), S(86 - 4), S(418 + 4), S(86 + 4)], fill=(255, 216, 160))
    for k in range(5):
        a = math.radians(200 + k * 35)
        d.line([(S(418 + math.cos(a) * 15), S(86 + math.sin(a) * 15)), (S(418 + math.cos(a) * 20), S(86 + math.sin(a) * 20))],
               fill=(255, 222, 172), width=max(1, int(1.4 * u)))
    # 笛身云纹弧
    d.arc([S(346), S(88), S(384), S(110)], 190, 330, fill=(255, 208, 148), width=max(1, int(1.4 * u)))
    # 小指孔（装饰）
    for hx, hy, hr in ((338, 96, 4.2), (360, 76, 3.6)):
        d.ellipse([S(hx - hr), S(hy - hr * 0.8), S(hx + hr), S(hy + hr * 0.8)], fill=(60, 24, 8), outline=(232, 168, 102),
                  width=max(1, int(1.1 * u)))
    # 挂绳小环（左）
    d.arc([S(326), S(104), S(338), S(116)], 120, 300, fill=(232, 190, 120), width=max(2, int(1.8 * u)))
    _hover_glow(canvas, S, "sunset", hover)
    for kind in ("prev", "play", "next"):
        _draw_ctrl(canvas, S, "sunset", kind, hover, playing)


def _motion_sunset(img, S, t, playing, hs, hover):
    d = ImageDraw.Draw(img)
    u = S(1)
    # 余烬光点上升
    n = 10 if playing else 5
    for i in range(n):
        sp = 0.22 + 0.06 * (i % 3)
        ph = (t * sp + i * 0.137) % 1.0
        px = 310 + (i * 41) % 160 + 8 * math.sin(t * 1.2 + i * 1.8)
        py = 150 - ph * 138
        r = 1.2 + (i % 3) * 0.75
        col = (255, 214, 140) if i % 3 else ((255, 172, 96) if i % 2 else (255, 236, 190))
        d.ellipse([S(px - r), S(py - r), S(px + r), S(py + r)], fill=col)
    # 笛嘴暖光余韵
    if playing:
        for k in range(2):
            ph = (t * 0.55 + k * 0.5) % 1.0
            rr = 5 + ph * 13
            d.arc([S(486 - rr), S(58 - rr * 0.8), S(486 + rr), S(58 + rr * 0.8)], 200, 340,
                  fill=(255, 220, 160) if k == 0 else (255, 190, 120), width=max(1, int(1.2 * u)))
    # 左侧挂穗
    _tassel(None, d, S, 331, 112, t, playing, bead=(236, 196, 124), cord=(152, 34, 26), length=17, spread=8)
    # 暖光星芒
    for i, (sx, sy) in enumerate(((418, 84), (358, 128), (410, 142))):
        tw = 0.45 + 0.55 * abs(math.sin(t * 2.0 + i * 1.4)) if playing else 0.3
        _spark(d, S(sx), S(sy), S(1.8 + 2.4 * tw), (255, 244, 208))


_BUILDERS = {
    "ink": _base_ink, "deepblue": _base_deepblue, "ice": _base_ice, "pearl": _base_pearl, "gold": _base_gold,
    "emerald": _base_emerald, "sakura": _base_sakura, "twilight": _base_twilight, "sunset": _base_sunset,
}
_MOTIONS = {
    "ink": _motion_ink, "deepblue": _motion_deepblue, "ice": _motion_ice, "pearl": _motion_pearl, "gold": _motion_gold,
    "emerald": _motion_emerald, "sakura": _motion_sakura, "twilight": _motion_twilight, "sunset": _motion_sunset,
}


def build_base(key, hover, playing, ss):
    """构建静态基座（器物本体 + 融合按键 + 悬停光）。调用方按 (key, hover, playing) 缓存。"""
    canvas = Image.new("RGBA", (PW_I * ss, PH_I * ss), (0, 0, 0, 0))
    fn = _BUILDERS.get(key) or _BUILDERS["ink"]
    fn(canvas, _scaler(ss), hover, playing, ss)
    return canvas


def draw_motion(img, ss, key, t, playing, hs, hover=None):
    """在已合成的帧上绘制逐帧动态（弦振、流苏、粒子、星芒）。"""
    fn = _MOTIONS.get(key) or _MOTIONS["ink"]
    fn(img, _scaler(ss), t, playing, hs, hover)


# ================= v1.27 器物「演奏」与切歌仪式 =================
SHOW_GEO = {
    "ink": (390, 92, 140, 84), "deepblue": (390, 92, 140, 86), "ice": (390, 82, 120, 92),
    "pearl": (390, 112, 128, 90), "gold": (390, 92, 130, 96), "emerald": (390, 104, 130, 92),
    "sakura": (390, 122, 128, 86), "twilight": (390, 108, 132, 94), "sunset": (390, 122, 118, 86),
}
SHOW_COL = {
    "ink":      ((184, 44, 34), (255, 188, 208), (232, 196, 140)),
    "deepblue": ((120, 200, 255), (232, 248, 255), (255, 226, 168)),
    "ice":      ((150, 212, 250), (242, 251, 255), (200, 232, 255)),
    "pearl":    ((230, 208, 176), (255, 252, 244), (214, 190, 150)),
    "gold":     ((240, 190, 88), (255, 240, 196), (212, 152, 44)),
    "emerald":  ((100, 220, 176), (226, 255, 242), (28, 150, 112)),
    "sakura":   ((248, 168, 198), (255, 232, 240), (255, 150, 186)),
    "twilight": ((190, 168, 255), (244, 234, 255), (140, 110, 230)),
    "sunset":   ((255, 168, 96), (255, 230, 190), (240, 120, 50)),
}


def draw_show(img, ss, key, t, playing, hs, hover=None, ritual=None):
    """器物随音乐『演奏』：古筝飘梅瓣、海螺吹气泡、编钟震金纹、风铃转晶芒…
    切歌时 ritual=0→1 触发一圈主题色仪式光环与粒子迸散。"""
    S = _scaler(ss)
    layer = Image.new("RGBA", img.size, (0, 0, 0, 0))
    d = ImageDraw.Draw(layer)
    try:
        e = float(sum(float(x) for x in hs) / max(1, len(hs))) if playing else 0.0
    except Exception:
        e = 0.0
    e = max(0.0, min(1.0, e))
    cx, cy, gw, gh = SHOW_GEO.get(key, SHOW_GEO["ink"])
    acc, lt, aux = SHOW_COL.get(key, SHOW_COL["ink"])
    act = (0.28 + 0.72 * min(1.0, e * 1.8)) if playing else 0.0

    if key == "ink":                                   # 古筝：梅瓣随弦飘起
        if playing:
            n = int(4 + 5 * min(1.0, e * 1.8))
            for i in range(n):
                ph = (t * 0.20 + i * 0.173) % 1.0
                px = 300 + i * 26 + math.sin(t * 1.3 + i * 1.9) * 12 + ph * 20
                py = 104 - ph * 68 + math.sin(ph * 6.0 + i) * 5
                rr = 3.6 + (i % 3) * 1.0
                a = int(228 * (1.0 - ph) * min(1.0, 0.35 + e * 1.5))
                rot = ph * 3.0 + i * 1.2
                for j in range(5):
                    an = rot + j * math.tau / 5.0
                    bx = px + math.cos(an) * rr * 0.6; by = py + math.sin(an) * rr * 0.6
                    d.ellipse([S(bx - rr * 0.42), S(by - rr * 0.36), S(bx + rr * 0.42), S(by + rr * 0.36)],
                              fill=(255, 176, 198, a))
                d.ellipse([S(px - rr * 0.18), S(py - rr * 0.18), S(px + rr * 0.18), S(py + rr * 0.18)],
                          fill=(255, 246, 214, a))
            for i in range(3):
                ph = (t * 0.7 + i * 0.33) % 1.0
                px = 300 + ph * 200; py = 64 + i * 11
                d.ellipse([S(px - 1.6), S(py - 1.6), S(px + 1.6), S(py + 1.6)],
                          fill=acc + (int(210 * math.sin(ph * math.pi) * act),))
    elif key == "deepblue":                            # 琉璃海螺：螺口吹出气泡与水纹
        if playing:
            for i in range(9):
                ph = (t * 0.30 + i * 0.111) % 1.0
                px = 452 + ph * 26 + math.sin(t * 2.0 + i * 1.7) * 9
                py = 76 - ph * 64
                rr = 1.6 + (i % 4) * 1.0 + ph * 1.2
                a = int((1.0 - ph * 0.55) * (150 + 80 * min(1, e * 1.8)))
                d.ellipse([S(px - rr), S(py - rr), S(px + rr), S(py + rr)], outline=(224, 246, 255, a),
                          fill=(150, 214, 250, int(a * 0.22)), width=max(1, S(1)))
                if i % 3 == 0:
                    d.ellipse([S(px - rr * 0.5), S(py - rr * 0.5), S(px - rr * 0.05), S(py - rr * 0.05)],
                              fill=(255, 255, 255, int(a * 0.9)))
        for k in range(3):
            ph = (t * 0.6 + k * 0.33) % 1.0
            rr = 10 + ph * 26
            d.arc([S(456 - rr), S(74 - rr * 0.7), S(456 + rr), S(74 + rr * 0.7)], -60, 60,
                  fill=(190, 232, 255, int((1 - ph) * 150 * max(0.25, act))), width=max(1, S(1.4)))
    elif key == "ice":                                 # 冰晶风铃：晶芒环转 + 清脆气流弧
        if playing:
            for i in range(6):
                ang = t * 0.7 + i * math.tau / 6.0
                px = cx + math.cos(ang) * gw * 0.52; py = cy + math.sin(ang) * gh * 0.46
                tw = 0.4 + 0.6 * abs(math.sin(t * 2.2 + i * 1.3))
                _spark(d, S(px), S(py), S(3.0 + 3.0 * tw), (240, 250, 255, int(235 * tw * min(1.0, 0.35 + e * 1.5))))
            for i in range(4):
                ph = (t * 0.55 + i * 0.25) % 1.0
                px = cx + math.sin(t * 0.9 + i * 2.1) * 34
                py = 34 - ph * 24
                d.ellipse([S(px - 1.5), S(py - 1.5), S(px + 1.5), S(py + 1.5)], fill=(220, 242, 255, int(210 * (1 - ph))))
        for k in range(2):
            ph = (t * 0.8 + k * 0.5) % 1.0
            rr = 24 + ph * 30
            d.arc([S(cx - rr), S(152 - rr * 0.4), S(cx + rr), S(152 + rr * 0.4)], 200, 340,
                  fill=(200, 232, 255, int((1 - ph) * 120 * max(0.25, act))), width=max(1, S(1.3)))
    elif key == "pearl":                               # 珍珠贝：珠光涟漪 + 珠串轻绕
        if playing:
            for k in range(3):
                ph = (t * 0.55 + k * 0.33) % 1.0
                rx = 20 + ph * 58; ry = rx * 0.55
                d.ellipse([S(cx - rx), S(cy - ry), S(cx + rx), S(cy + ry)],
                          outline=(255, 248, 232, int((1 - ph) * 150 * min(1.0, 0.35 + e * 1.6))), width=max(1, S(1.5)))
            for i in range(6):
                ang = t * 0.55 + i * math.tau / 6.0
                px = cx + math.cos(ang) * (gw * 0.45); py = cy + math.sin(ang) * (gh * 0.42)
                rr = 2.4 + 1.6 * abs(math.sin(t * 1.7 + i))
                d.ellipse([S(px - rr), S(py - rr), S(px + rr), S(py + rr)], fill=(255, 252, 244, 225),
                          outline=(176, 146, 104, 200), width=max(1, S(0.9)))
                d.ellipse([S(px - rr * 0.4), S(py - rr * 0.45), S(px), S(py - rr * 0.05)], fill=(255, 255, 255, 240))
    elif key == "gold":                                # 编钟：金色音纹一圈圈荡开
        for k in range(3):
            ph = (t * 0.75 + k * 0.333) % 1.0
            rx = 22 + ph * 66; ry = rx * 0.44
            a = int((1 - ph) * 185 * (0.35 + 0.65 * act))
            d.ellipse([S(cx - rx), S(cy - ry), S(cx + rx), S(cy + ry)], outline=(248, 206, 120, a), width=max(1, S(2.2)))
        if playing:
            for i in range(9):
                ph = (t * 0.42 + i * 0.111) % 1.0
                px = cx + math.sin(t * 0.8 + i * 2.3) * 44 + (i - 4) * 4
                py = 104 - ph * 74
                tw = 0.6 + 0.4 * math.sin(t * 3.0 + i)
                _spark(d, S(px), S(py), S((2.4 + 2.6 * min(1, e * 1.8)) * tw),
                       (255, 240, 190, int(235 * (1 - ph * 0.6) * min(1.0, 0.35 + e * 1.5))))
    elif key == "emerald":                             # 玉排箫：吹出的玉露与清音
        if playing:
            for i in range(6):
                ph = (t * 0.5 + i * 0.167) % 1.0
                px = 406 + ph * 44 + math.sin(t * 1.4 + i) * 6
                py = 66 + i * 5 - ph * 26
                rr = 1.8 + 1.8 * ph
                a = int((1 - ph) * (150 + 80 * min(1, e * 1.8)))
                d.ellipse([S(px - rr), S(py - rr), S(px + rr), S(py + rr)], fill=(190, 248, 224, a),
                          outline=(240, 255, 248, int(a * 0.8)), width=max(1, S(0.8)))
            for i in range(5):
                ang = t * 0.4 + i * math.tau / 5.0
                px = cx + math.cos(ang) * gw * 0.46; py = 110 + math.sin(ang) * gh * 0.34
                d.ellipse([S(px - 2.2), S(py - 2.2), S(px + 2.2), S(py + 2.2)], fill=(190, 250, 226, 220))
    elif key == "sakura":                              # 樱花风铃：落樱绕铃
        if playing:
            for i in range(11):
                ph = (t * 0.26 + i * 0.091) % 1.0
                px = cx + math.sin(t * 0.9 + i * 1.7) * 58 + (i - 5) * 9 + ph * 10
                py = 30 + ph * 110
                rr = 3.2 + (i % 3) * 1.1
                rot = ph * 4.0 + i
                a = int(235 * (1 - ph * 0.75) * min(1.0, 0.35 + e * 1.5))
                for j in range(5):
                    an = rot + j * math.tau / 5.0
                    bx = px + math.cos(an) * rr * 0.6; by = py + math.sin(an) * rr * 0.6
                    d.ellipse([S(bx - rr * 0.44), S(by - rr * 0.36), S(bx + rr * 0.44), S(by + rr * 0.36)],
                              fill=(255, 188, 214, a))
                d.ellipse([S(px - 1), S(py - 1), S(px + 1), S(py + 1)], fill=(255, 246, 214, a))
    elif key == "twilight":                            # 月琴：星子绕月
        if playing:
            for i in range(7):
                ang = t * 0.5 + i * math.tau / 7.0
                px = cx + math.cos(ang) * gw * 0.48; py = cy + math.sin(ang) * gh * 0.36
                tw = 0.45 + 0.55 * abs(math.sin(t * 1.9 + i * 1.2))
                _spark(d, S(px), S(py), S(2.2 + 3.6 * tw), (244, 234, 255, int(235 * tw * min(1.0, 0.35 + e * 1.5))))
            for i in range(5):
                ph = (t * 0.3 + i * 0.2) % 1.0
                px = cx - 52 + i * 26 + math.sin(t * 1.2 + i) * 6; py = 56 - ph * 30
                d.ellipse([S(px - 1.2), S(py - 1.2), S(px + 1.2), S(py + 1.2)], fill=(206, 186, 255, int(200 * (1 - ph))))
    else:                                              # sunset 陶笛：余烬上升 + 暖霞弧
        if playing:
            for i in range(9):
                ph = (t * 0.40 + i * 0.111) % 1.0
                px = cx + math.sin(t * 1.0 + i * 2.0) * 38 + (i - 4) * 4
                py = 140 - ph * 86
                rr = 1.5 + 1.6 * ph
                d.ellipse([S(px - rr * 2.0), S(py - rr * 2.0), S(px + rr * 2.0), S(py + rr * 2.0)], fill=(255, 160, 92, int(40 * (1 - ph))))
                d.ellipse([S(px - rr), S(py - rr), S(px + rr), S(py + rr)], fill=(255, 214, 150, int(230 * (1 - ph * 0.7))))
        for k in range(2):
            ph = (t * 0.55 + k * 0.5) % 1.0
            rr = 18 + ph * 40
            d.arc([S(cx - rr), S(132 - rr * 0.42), S(cx + rr), S(132 + rr * 0.42)], 200, 340,
                  fill=(255, 196, 132, int((1 - ph) * 130 * max(0.25, act))), width=max(1, S(1.5)))

    # ---- v1.28 闲置微动：未播放（暂停/待机）时器物周围漂浮几枚冷色微粒，静置也有呼吸感 ----
    if not playing:
        cool = (int(lt[0] * 0.55 + 112), int(lt[1] * 0.55 + 126), int(lt[2] * 0.55 + 146))
        br = 0.55 + 0.45 * math.sin(t * 1.15)
        for i in range(4):
            ph = (t * 0.070 + i * 0.27) % 1.0
            px = cx + math.sin(t * 0.42 + i * 2.0) * (gw * 0.52) + (i - 1.5) * 10.0
            py = cy + gh * 0.34 - ph * gh * 0.86
            a = int((0.30 + 0.70 * math.sin(ph * math.pi)) * (78 + 60 * br))
            if key == "ink":
                d.ellipse([S(px - 2.0), S(py - 2.0), S(px + 2.0), S(py + 2.0)], fill=(150, 62, 50, a))
            elif key in ("ice", "gold", "twilight"):
                _spark(d, S(px), S(py), S(3.0 + 2.0 * (i % 2)), cool + (min(255, a + 30),))
            elif key == "sakura":
                rr = 2.6 + (i % 2) * 0.8
                for j in range(5):
                    an = ph * 2.0 + i + j * math.tau / 5.0
                    bx = px + math.cos(an) * rr * 0.6; by = py + math.sin(an) * rr * 0.6
                    d.ellipse([S(bx - rr * 0.44), S(by - rr * 0.36), S(bx + rr * 0.44), S(by + rr * 0.36)],
                              fill=(226, 172, 196, int(a * 0.9)))
            elif key == "deepblue":
                rr = 2.0 + (i % 2) * 1.0
                d.ellipse([S(px - rr), S(py - rr), S(px + rr), S(py + rr)], outline=cool + (a,),
                          fill=(150, 206, 244, int(a * 0.28)), width=max(1, S(1)))
            else:
                d.ellipse([S(px - 1.8), S(py - 1.8), S(px + 1.8), S(py + 1.8)], fill=cool + (a,))

    # ---- 切歌仪式：主题色光环荡开 + 粒子迸散 ----
    if ritual is not None and 0.0 <= ritual <= 1.0:
        r = ritual; ease = 1.0 - (1.0 - r) ** 2.2
        for k, dl in enumerate((0.0, 0.14)):
            q = r - dl
            if q <= 0: continue
            e2 = 1.0 - (1.0 - q) ** 2.0
            rx = 24 + e2 * 96; ry = rx * 0.62
            a = int((1.0 - q) ** 1.2 * (215 if k == 0 else 130))
            d.ellipse([S(cx - rx), S(cy - ry), S(cx + rx), S(cy + ry)], outline=lt + (a,), width=max(2, S(2.4)))
        for i in range(18):
            ang = i * math.tau / 18.0 + 0.2
            dist = 22 + ease * 88
            px = cx + math.cos(ang) * dist
            py = cy + math.sin(ang) * dist * 0.66 - ease * 14 + math.sin(i * 1.7 + r * 6.0) * 4
            a = int((1.0 - r) ** 1.1 * 235)
            if i % 3 == 0: _spark(d, S(px), S(py), S(4.6 * (1 - r * 0.5)), lt + (a,))
            elif i % 3 == 1: d.ellipse([S(px - 2.2), S(py - 2.2), S(px + 2.2), S(py + 2.2)], fill=acc + (a,))
            else: d.ellipse([S(px - 1.7), S(py - 1.7), S(px + 1.7), S(py + 1.7)], fill=aux + (a,))
    img.alpha_composite(layer)
