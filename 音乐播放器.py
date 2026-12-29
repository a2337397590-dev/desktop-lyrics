# -*- coding: utf-8 -*-
"""
海浪主题透明音乐播放器（配合 QQ 音乐实时歌词）
- 绝对透明：无面板框，元素直接浮在桌面上
- 中间：专辑封面铺满的旋转唱片（唱片机效果）+ 紧挨其下的播放控制按钮
- 中央：主题器物本体（九套皮肤各自造型），紧挨其下的播放按键已融入器物；两侧音柱已移除（v1.50），频谱仍驱动器物演奏
- 可拖拽（位置记忆 + 双重钳制，永远锁在显示器内）
- SMTC 控制 QQ 音乐；非置顶；Ctrl+Shift+P 退出
"""
import asyncio, ctypes, io, json, math, os, queue, sys, threading, time
import urllib.request, urllib.parse, hashlib
from ctypes import wintypes as w
import numpy as np
from PIL import Image, ImageDraw, ImageFont, ImageFilter
import soundcard as sc
from winrt.windows.media.control import GlobalSystemMediaTransportControlsSessionManager as SMTCManager
from winrt.windows.storage.streams import Buffer

# 单实例保护：防止桌面图标/开机自启/手动启动叠加出多份播放器
try:
    import single_instance
    _MUTEX_PLAYER = single_instance.acquire("DesktopMusicPlayer_Overlay")
    if _MUTEX_PLAYER is None:
        sys.exit(0)
except Exception:
    pass

BASE = os.path.dirname(os.path.abspath(__file__))
FONT_LC = os.path.join(BASE, "LongCang_full.ttf")
POS_FILE = os.path.join(BASE, "player_pos.json")
COVER_DIR = os.path.join(BASE, "_covers")   # 封面磁盘缓存：重启后秒加载，不依赖 SMTC 缩略图
try: os.makedirs(COVER_DIR, exist_ok=True)
except Exception: pass

# ================= 跟随歌词主题的播放器美术（九套主题：唱片/音柱/按钮/母题环） =================
# 与「歌词实时联动.py」的九套主题一一对应：ink 月白墨韵 / deepblue 海面琉璃 + 七套 lumen 主题。
# 每套主题有自己的唱片光环、音柱造型、按钮质感与环绕母题（墨纹/水波/冰晶/珠光/金箔/玉环/落樱/星轨/晚霞）。
P_STYLE = {
    "ink":      {"motif":"ink",   "accent":(184,44,34),   "ring":(38,56,78),    "bar":(38,56,78),
                 "bar_edge":(184,44,34), "halo":(255,246,230, 58), "btn_fill":(250,246,236,34),
                 "btn_hov":(250,246,236,72), "btn_edge":(60,80,104,160), "btn_edge_hov":(184,44,34,220),
                 "spindle":(184,44,34,245), "icon":(250,246,236,255)},
    "deepblue":{"motif":"glass", "accent":(96,190,255),   "ring":(190,228,255), "bar":(64,152,232),
                 "bar_edge":(224,244,255), "halo":(120,200,255, 70), "btn_fill":(12,46,86,70),
                 "btn_hov":(24,70,124,120), "btn_edge":(190,228,255,170), "btn_edge_hov":(255,226,168,235),
                 "spindle":(255,226,168,240), "icon":(240,249,255,255)},
    "ice":      {"motif":"snow",  "accent":(64,152,214),   "ring":(158,220,252), "bar":(64,152,214),
                 "bar_edge":(230,248,255), "halo":(130,205,250, 66), "btn_fill":(12,46,80,58),
                 "btn_hov":(26,78,128,110), "btn_edge":(176,226,252,175), "btn_edge_hov":(230,248,255,240),
                 "spindle":(230,248,255,245), "icon":(240,250,255,255)},
    "pearl":    {"motif":"pearl", "accent":(176,146,104),  "ring":(246,242,234), "bar":(176,146,104),
                 "bar_edge":(255,252,245), "halo":(255,246,230, 70), "btn_fill":(40,42,54,52),
                 "btn_hov":(72,66,66,92),  "btn_edge":(226,208,178,170), "btn_edge_hov":(255,250,240,240),
                 "spindle":(176,146,104,245), "icon":(255,252,246,255)},
    "gold":     {"motif":"gold",  "accent":(212,152,44),   "ring":(248,206,120), "bar":(212,152,44),
                 "bar_edge":(255,236,180), "halo":(255,206,110, 74), "btn_fill":(46,28,6,64),
                 "btn_hov":(82,52,14,110), "btn_edge":(248,206,120,180), "btn_edge_hov":(255,236,180,245),
                 "spindle":(255,236,180,245), "icon":(255,248,226,255)},
    "emerald":  {"motif":"jade",  "accent":(28,158,118),   "ring":(128,232,190), "bar":(28,158,118),
                 "bar_edge":(198,252,228), "halo":(60,200,160, 66), "btn_fill":(4,44,38,66),
                 "btn_hov":(8,72,60,112),  "btn_edge":(128,232,190,175), "btn_edge_hov":(214,255,238,242),
                 "spindle":(214,255,238,245), "icon":(232,255,244,255)},
    "sakura":   {"motif":"sakura","accent":(228,104,148),  "ring":(255,196,216), "bar":(228,104,148),
                 "bar_edge":(255,224,234), "halo":(255,158,196, 68), "btn_fill":(66,24,42,58),
                 "btn_hov":(98,36,62,100), "btn_edge":(255,196,216,178), "btn_edge_hov":(255,236,244,245),
                 "spindle":(255,232,240,245), "icon":(255,246,250,255)},
    "twilight": {"motif":"star",  "accent":(132,100,224),  "ring":(188,164,255), "bar":(132,100,224),
                 "bar_edge":(220,206,255), "halo":(130,96,240, 74), "btn_fill":(18,10,54,76),
                 "btn_hov":(40,24,100,124), "btn_edge":(188,164,255,180), "btn_edge_hov":(240,230,255,245),
                 "spindle":(240,230,255,245), "icon":(244,238,255,255)},
    "sunset":   {"motif":"ember", "accent":(232,116,46),   "ring":(255,188,120), "bar":(232,116,46),
                 "bar_edge":(255,220,164), "halo":(255,156,72, 72), "btn_fill":(54,22,6,66),
                 "btn_hov":(92,40,14,112), "btn_edge":(255,188,120,180), "btn_edge_hov":(255,226,180,245),
                 "spindle":(255,226,180,245), "icon":(255,246,232,255)},
}
def _rgba(c,a): return (int(c[0]),int(c[1]),int(c[2]),int(a))
_THEME_CACHE={"mtime":None,"key":None,"val":None}
def _mix_theme_val(a,b,e):
    """v1.28 换肤转场：调色板递归按 e 混合（颜色元组 lerp，其余取新值）。"""
    if isinstance(a,dict) and isinstance(b,dict):
        out={}
        for k,vb in b.items():
            out[k]=_mix_theme_val(a.get(k,vb),vb,e)
        return out
    if isinstance(a,(tuple,list)) and isinstance(b,(tuple,list)) and len(a)==len(b) and len(a) in (3,4):
        try: return tuple(int(round(x+(y-x)*e)) for x,y in zip(a,b))
        except Exception: return b
    return b
_THEME_BLEND={"prev":None,"t0":-9.0}
def theme_colors():
    p=os.path.join(BASE,"lyric_settings.json")
    try: mt=os.path.getmtime(p)
    except Exception: mt=0
    if _THEME_CACHE["val"] is None or _THEME_CACHE["mtime"]!=mt:
        key="ink"
        try:
            with open(p,"r",encoding="utf-8") as f: key=(json.load(f) or {}).get("theme","ink")
        except Exception: pass
        if key not in P_STYLE: key="ink"
        st=P_STYLE[key]
        val={"key":key,"style":st,
             "bar":_rgba(st["bar"],188),"bar_edge":_rgba(st["bar_edge"],150),
             "ring":_rgba(st["ring"],235),"spindle":st["spindle"],
             "btn":st["btn_fill"],"btn_hov":st["btn_hov"],
             "btn_edge":st["btn_edge"],"btn_edge_hov":st["btn_edge_hov"],
             "accent":_rgba(st["accent"],240),"halo":st["halo"],"icon":st["icon"]}
        old=_THEME_CACHE.get("val")
        if old is not None and old.get("key")!=key:
            _THEME_BLEND["prev"]=old; _THEME_BLEND["t0"]=time.monotonic()
        _THEME_CACHE.update({"mtime":mt,"key":key,"val":val})
    val=_THEME_CACHE["val"]
    pv=_THEME_BLEND.get("prev")
    if pv is not None:
        e=(time.monotonic()-float(_THEME_BLEND.get("t0",0.0)))/0.55
        if e>=1.0:
            _THEME_BLEND["prev"]=None
        elif e>0.0:
            e=e*e*(3.0-2.0*e)
            m=_mix_theme_val(pv,val,e); m["key"]=val["key"]
            return m
    return val

# ================= 封面预取（QQ音乐接口 + 磁盘缓存，解决 SMTC 缩略图 10~20s 延迟） =================
_UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
       "Referer": "https://y.qq.com/"}
def _http(url, timeout=6):
    return urllib.request.urlopen(urllib.request.Request(url, headers=_UA), timeout=timeout).read()

def _cover_path(title, artist):
    h = hashlib.md5(((title or "") + "|" + (artist or "")).encode("utf-8")).hexdigest()
    return os.path.join(COVER_DIR, h + ".jpg")

def _search_cover_url(title, artist, dur):
    """按歌名搜 QQ 音乐，用时长指纹消歧（同名歌太多），返回第一个匹配封面 URL。"""
    try:
        kw = (title + " " + artist).strip() if artist else title
        u = "https://c.y.qq.com/soso/fcgi-bin/search_for_qq_cp?" + urllib.parse.urlencode(
            {"w": kw, "format": "json", "p": 1, "n": 10})
        songs = json.loads(_http(u)).get("data", {}).get("song", {}).get("list", [])
        if not songs and artist:
            u = "https://c.y.qq.com/soso/fcgi-bin/search_for_qq_cp?" + urllib.parse.urlencode(
                {"w": title, "format": "json", "p": 1, "n": 10})
            songs = json.loads(_http(u)).get("data", {}).get("song", {}).get("list", [])
        t0 = (title or "").strip().lower()
        best = None; best_score = -1e9
        for s in songs:
            name = (s.get("songname") or "").strip().lower()
            name_score = 30 if name == t0 else (20 if t0 in name else (10 if name in t0 else -20))
            itv = s.get("interval") or 0
            dur_pen = min(60.0, abs(float(itv) - dur)) * 8.0 if (dur > 0 and itv) else 0.0
            score = name_score - dur_pen
            if score > best_score: best_score = score; best = s
        if not best: return None
        mid = best.get("songmid", "")
        if not mid: return None
        # 用 qqmusic 图片 CDN：T002R300x300M000 + albummid；albummid 从搜索结果取
        albummid = best.get("albummid", "")
        if albummid:
            return "https://y.qq.com/music/photo_new/T002R500x500M000%s.jpg" % albummid
        # 兜底：用 songmid 走 cover 接口
        return "https://y.qq.com/music/photo_new/T002R300x300M000%s.jpg" % mid
    except Exception:
        return None

def _fetch_cover_to_disk(title, artist, dur):
    """下载封面到磁盘缓存，返回 PIL 图。带内存去重，避免重复下载。"""
    cp = _cover_path(title, artist)
    if os.path.exists(cp):
        try: return Image.open(cp).convert("RGBA")
        except Exception: pass
    url = _search_cover_url(title, artist, dur)
    if not url: return None
    try:
        data = _http(url, timeout=8)
        rgb = Image.open(io.BytesIO(data)).convert("RGB")
        rgb.save(cp, "JPEG", quality=88)
        return rgb.convert("RGBA")
    except Exception:
        return None

_cover_lock = threading.Lock()
_cover_thread = None

def prefetch_cover_async(title, artist, dur, on_done=None):
    """后台预取封面：不阻塞 SMTC/渲染线程。on_done(img) 在主逻辑引用。"""
    global _cover_thread
    if not title: return
    def work():
        img = _fetch_cover_to_disk(title, artist, dur)
        if img and on_done: on_done(img)
    t = threading.Thread(target=work, daemon=True, name="cover-prefetch")
    _cover_thread = t
    t.start()

def prefetch_neighbors(title, artist):
    """切歌后后台预取同歌手热门曲目封面：下一首若是同歌手/同专辑，开播即秒显。
    用户听歌通常是连续播放同一歌手/歌单，命中率很高。"""
    if not artist: return
    def work():
        try:
            u = "https://c.y.qq.com/soso/fcgi-bin/search_for_qq_cp?" + urllib.parse.urlencode(
                {"w": artist, "format": "json", "p": 1, "n": 10})
            songs = json.loads(_http(u)).get("data", {}).get("song", {}).get("list", [])
            for s in songs[:8]:
                nm = (s.get("songname") or "").strip()
                am = s.get("albummid", "")
                if not nm or not am: continue
                cp = _cover_path(nm, artist)
                if os.path.exists(cp): continue          # 已缓存跳过
                url = "https://y.qq.com/music/photo_new/T002R500x500M000%s.jpg" % am
                try:
                    data = _http(url, timeout=6)
                    rgb = Image.open(io.BytesIO(data)).convert("RGB")
                    rgb.save(cp, "JPEG", quality=85)
                except Exception:
                    continue
        except Exception:
            pass
    threading.Thread(target=work, daemon=True, name="cover-neighbors").start()

# ================= SMTC 后台线程（状态 + 控制 + 专辑封面） =================
_snap = {"title": "", "artist": "", "status": 0, "pos": 0.0, "end": 0.0}
_album = {"key": "", "img": None}
_cmd_q = queue.Queue()
_smtc_lock = threading.Lock()

# 媒体键控制：比 SMTC API 更可靠（QQ 音乐常忽略 SMTC 的 toggle，但响应系统媒体键）。
# VK_MEDIA_PLAY_PAUSE=0xB3, NEXT=0xB0, PREV=0xB1
def send_media_key(vk):
    try:
        u=ctypes.windll.user32
        u.keybd_event(vk,0,0,0)
        time.sleep(0.04)
        u.keybd_event(vk,0,2,0)   # KEYEVENTF_KEYUP
        return True
    except Exception:
        return False

def control_media(cmd):
    """主用媒体键，失败/不支持时由调用方回退 SMTC。"""
    vk={"toggle":0xB3,"next":0xB0,"prev":0xB1}.get(cmd)
    return send_media_key(vk) if vk else False

_SUPPORTED = ("qqmusic", "kugou", "cloudmusic", "netease")
async def _find_session(mgr):
    """优先三家支持的播放器；无匹配但有活动会话则兜底，兼容未知版本ID。"""
    fallback = None
    for s in mgr.get_sessions():
        sid = (s.source_app_user_model_id or "").lower()
        if any(k in sid for k in _SUPPORTED):
            return s
        if fallback is None:
            try:
                info = await s.try_get_media_properties_async()
                if (info.title or "").strip():
                    fallback = s
            except Exception:
                pass
    return fallback

async def _read_thumb(info):
    try:
        th = info.thumbnail
        if not th: return None
        stream = await th.open_read_async()
        if not stream or stream.size <= 0: return None
        buf = Buffer(stream.size)
        await stream.read_async(buf, stream.size, 0)
        return Image.open(io.BytesIO(bytes(buf))).convert("RGBA")
    except Exception:
        return None

def _smtc_worker():
    """只读：负责 SMTC 快照 + 封面。全部 await 加超时，防止 request_async 偶发卡死拖垮整轮。"""
    loop = asyncio.new_event_loop(); asyncio.set_event_loop(loop)
    async def runner():
        while True:
            try:
                mgr = await asyncio.wait_for(SMTCManager.request_async(), 1.6)
                s = await asyncio.wait_for(_find_session(mgr), 1.2)
                if s:
                    info = await asyncio.wait_for(s.try_get_media_properties_async(), 1.2)
                    pb = s.get_playback_info()
                    title = (info.title or "").strip(); artist = (info.artist or "").strip()
                    tl = s.get_timeline_properties()
                    pos = tl.position.total_seconds() if tl.position else 0.0
                    end = tl.end_time.total_seconds() if tl.end_time else 0.0
                    with _smtc_lock:
                        _snap["title"] = title; _snap["artist"] = artist
                        _snap["status"] = int(pb.playback_status)
                        _snap["pos"] = pos; _snap["end"] = end
                    key = title + "|" + artist
                    if key and key != _album["key"]:
                        # 切歌即后台预取同歌手其它封面，下一首大概率秒开
                        prefetch_neighbors(title, artist)
                        # 1) 磁盘缓存命中 → 立即显示（重启/重播同一首也秒开）
                        cp = _cover_path(title, artist)
                        cached = None
                        if os.path.exists(cp):
                            try: cached = Image.open(cp).convert("RGBA")
                            except Exception: pass
                        if cached:
                            with _smtc_lock:
                                _album["key"] = key; _album["img"] = cached
                        else:
                            # 2) 后台用 QQ 音乐接口秒取（时长指纹消歧），同时 SMTC 缩略图兜底
                            def apply(img, k=key):
                                with _smtc_lock:
                                    if _album["key"] != k:   # 期间又切歌了，丢弃过期封面
                                        _album["key"] = k; _album["img"] = img
                            prefetch_cover_async(title, artist, end, apply)
                            th = await _read_thumb(info)
                            if th:
                                with _smtc_lock:
                                    if _album["key"] != key:
                                        _album["key"] = key; _album["img"] = th
            except (asyncio.TimeoutError, Exception):
                pass
            await asyncio.sleep(0.12)
    try: loop.run_until_complete(runner())
    except Exception: pass
    finally: loop.close()

def _cmd_worker():
    """v1.11：播放控制独立于 SMTC 读取线程。
    命令入队后由本线程立即消费：先同步发系统媒体键（不依赖 request_async），
    只有媒体键发送抛异常时才用 SMTC API 兜底（避免两者都成功导致 toggle 抵消）。
    这样即使 SMTC 读取偶发卡住，点击播放键也能即时响应。"""
    loop = asyncio.new_event_loop(); asyncio.set_event_loop(loop)
    while True:
        cmd = _cmd_q.get()   # 阻塞等待，来一条处理一条
        try:
            sent = control_media(cmd)   # 主路径：系统媒体键，同步即时
        except Exception:
            sent = False
        if sent:
            continue
        # 媒体键不可用时的兜底：独立取 session 直接调 SMTC API
        try:
            async def fallback():
                mgr = await asyncio.wait_for(SMTCManager.request_async(), 2.0)
                s = await asyncio.wait_for(_find_session(mgr), 1.5)
                if not s: return
                if cmd == "toggle":   await s.try_toggle_play_pause_async()
                elif cmd == "next":   await s.try_skip_next_async()
                elif cmd == "prev":   await s.try_skip_previous_async()
            loop.run_until_complete(fallback())
        except Exception:
            pass

def start_smtc():
    threading.Thread(target=_smtc_worker, daemon=True, name="player-smtc").start()
    threading.Thread(target=_cmd_worker, daemon=True, name="player-cmd").start()

def read_snap():
    with _smtc_lock: return dict(_snap)

# ================= 音频频谱后台线程（真实系统声音 FFT） =================
SR = 22050                 # 采样率
NFFT = 1024                # FFT 窗口
HOP = 735                  # 每次前进 ~30fps (22050/735=30)
_spectrum = np.zeros(16, dtype=np.float32)   # 16 段频谱能量(0..1)
_energy = 0.0                                # 当前整体音量能量（判断是否有声音）
_energy_raw = 0.0                            # v1.54：未过门限的原始 RMS（低音量时按系统音量归一，供歌词继续判定在播）
_spectrum_lock = threading.Lock()
_audio_ok = False

def _audio_worker():
    """捕获系统扬声器输出（WASAPI loopback），FFT 分频段，平滑后写入 _spectrum。"""
    global _audio_ok, _spectrum, _energy
    try:
        spk = sc.default_speaker()
        mic = sc.get_microphone(id=str(spk.name), include_loopback=True)
    except Exception:
        return
    # 频段划分（对数间隔，覆盖 60Hz~11kHz）
    edges = np.geomspace(60, SR/2, len(_spectrum)+1)
    bins = np.clip(np.searchsorted(np.fft.rfftfreq(NFFT, 1/SR), edges), 1, NFFT//2)
    smooth = np.zeros(len(_spectrum), dtype=np.float32)
    try:
        with mic.recorder(samplerate=SR, channels=1, blocksize=HOP) as rec:
            _audio_ok = True
            _pub_n = 0
            while True:
                try:
                    block = rec.record(numframes=HOP)
                except Exception:
                    continue
                _pub_n += 1
                if _pub_n % 15 == 0:   # 每 ~0.5s 发布一次音频能量
                    _publish_audio_state()
                if block is None or block.size == 0:
                    continue
                x = block.reshape(-1)
                if x.size < NFFT:
                    x = np.pad(x, (NFFT-x.size, 0))
                win = np.hanning(NFFT)
                spec = np.abs(np.fft.rfft(x[:NFFT]*win))
                rms = float(np.sqrt((x**2).mean()))
                vals = np.empty(len(_spectrum), dtype=np.float32)
                for i in range(len(_spectrum)):
                    lo, hi = int(bins[i]), max(int(bins[i])+1, int(bins[i+1]))
                    vals[i] = float(spec[lo:hi].mean()) if hi > lo else 0.0
                # 归一化 + 平滑（攻击快、释放慢，跟节奏又不过抖）
                if vals.max() > 0:
                    vals = vals / (vals.max() + 1e-6)
                attack = 0.55; release = 0.18
                coef = np.where(vals > smooth, attack, release)
                smooth = smooth + coef*(vals - smooth)
                # v1.53：环回底噪实测 0.006~0.015，暂停时偶发 0.14~0.19 的爆音；旧版 0.003 阈值把底噪当音乐，
                # 播放器器物在暂停后仍继续演奏/旋转。这里做底噪门限：低于 0.035 视为静音。
                with _spectrum_lock:
                    _spectrum = smooth.copy()
                    _energy = rms if rms > 0.035 else 0.0
    except Exception:
        _audio_ok = False

def start_audio():
    threading.Thread(target=_audio_worker, daemon=True, name="player-audio").start()

def read_audio():
    with _spectrum_lock: return _spectrum.copy(), _energy

# 把真实音频能量共享给歌词脚本：SMTC 的播放状态/进度会卡死或误报暂停，
# 而系统扬声器的实际能量才是"音乐是否真的在响"的可靠真相。
AUDIO_STATE = os.path.join(BASE, "_audio_state.json")
def _publish_audio_state():
    try:
        # v1.54：播放器可调低系统音量——能量按当前系统音量归一，歌词仍能判定「在播」；真静音/暂停时音量不动、能量为 0，不受影响。
        e_out = _energy
        try:
            # 注意：音频工作线程不直接调 COM，使用主线程每帧刷新到 _st 的缓存值
            v = float(_st.get("vol", 1.0) if _st.get("vol") is not None else 1.0)
            m = bool(_st.get("muted", False))
            if e_out > 0 and v is not None and not m:
                e_out = e_out / max(0.05, min(1.0, float(v)))
        except Exception:
            e_out = _energy
        with open(AUDIO_STATE, "w", encoding="utf-8") as f:
            f.write('{"energy": %.5f, "t": %.3f}' % (e_out, time.time()))
    except Exception:
        pass

# ================= Win32 分层窗 =================
user32 = ctypes.WinDLL("user32", use_last_error=True)
gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
for _n in ("HICON","HCURSOR","HBRUSH","HGDIOBJ","HBITMAP","HFONT","HRGN","HDC","HINSTANCE","HMENU","HWND"):
    if not hasattr(w, _n): setattr(w, _n, ctypes.c_void_p)

WS_EX_LAYERED = 0x00080000; WS_EX_TOOLWINDOW = 0x00000080; WS_EX_NOACTIVATE = 0x08000000
WS_POPUP = 0x80000000; WM_TIMER = 0x0113; WM_DESTROY = 0x0002
WM_LBUTTONDOWN = 0x0201; WM_LBUTTONUP = 0x0202; WM_MOUSEMOVE = 0x0200; WM_MOUSEWHEEL = 0x020A
WM_HOTKEY = 0x0312; ULW_ALPHA = 0x00000002; AC_SRC_OVER = 0x00; AC_SRC_ALPHA = 0x01
HWND_NOTOPMOST = -2; SW_SHOWNA = 8
SWP_NOSIZE = 0x0001; SWP_NOZORDER = 0x0004; SWP_NOACTIVATE = 0x0010
MOD_CONTROL = 0x0002; MOD_SHIFT = 0x0004; VK_P = 0x50
VK_LEFT = 0x25; VK_RIGHT = 0x27; VK_SPACE = 0x20

class BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [("biSize",w.DWORD),("biWidth",w.LONG),("biHeight",w.LONG),("biPlanes",w.WORD),
                ("biBitCount",w.WORD),("biCompression",w.DWORD),("biSizeImage",w.DWORD),
                ("biXPelsPerMeter",w.LONG),("biYPelsPerMeter",w.LONG),("biClrUsed",w.DWORD),("biClrImportant",w.DWORD)]
class BITMAPINFO(ctypes.Structure):
    _fields_ = [("bmiHeader",BITMAPINFOHEADER),("bmiColors",w.DWORD*3)]
class BLENDFUNCTION(ctypes.Structure):
    _fields_ = [("BlendOp",ctypes.c_ubyte),("BlendFlags",ctypes.c_ubyte),("SourceConstantAlpha",ctypes.c_ubyte),("AlphaFormat",ctypes.c_ubyte)]
class POINT(ctypes.Structure):
    _fields_ = [("x",w.LONG),("y",w.LONG)]
class SIZE(ctypes.Structure):
    _fields_ = [("cx",w.LONG),("cy",w.LONG)]
LRESULT = ctypes.c_ssize_t
WNDPROC = ctypes.WINFUNCTYPE(LRESULT, w.HWND, w.UINT, w.WPARAM, w.LPARAM)
class WNDCLASSW(ctypes.Structure):
    _fields_ = [("style",w.UINT),("lpfnWndProc",WNDPROC),("cbClsExtra",ctypes.c_int),("cbWndExtra",ctypes.c_int),
                ("hInstance",w.HINSTANCE),("hIcon",w.HICON),("hCursor",w.HCURSOR),("hbrBackground",w.HBRUSH),
                ("lpszMenuName",w.LPCWSTR),("lpszClassName",w.LPCWSTR)]

user32.RegisterClassW.argtypes = [ctypes.POINTER(WNDCLASSW)]; user32.RegisterClassW.restype = w.ATOM
user32.CreateWindowExW.argtypes = [w.DWORD,w.LPCWSTR,w.LPCWSTR,w.DWORD,ctypes.c_int,ctypes.c_int,ctypes.c_int,ctypes.c_int,w.HWND,w.HMENU,w.HINSTANCE,w.LPVOID]
user32.CreateWindowExW.restype = w.HWND
user32.DefWindowProcW.argtypes = [w.HWND,w.UINT,w.WPARAM,w.LPARAM]; user32.DefWindowProcW.restype = LRESULT
user32.SetTimer.argtypes = [w.HWND,ctypes.c_uint,ctypes.c_uint,w.LPVOID]; user32.SetTimer.restype = ctypes.c_uint
user32.UpdateLayeredWindow.argtypes = [w.HWND,w.HDC,ctypes.POINTER(POINT),ctypes.POINTER(SIZE),w.HDC,ctypes.POINTER(POINT),w.DWORD,ctypes.POINTER(BLENDFUNCTION),w.DWORD]
user32.UpdateLayeredWindow.restype = w.BOOL
user32.RegisterHotKey.argtypes = [w.HWND,ctypes.c_int,w.UINT,w.UINT]; user32.RegisterHotKey.restype = w.BOOL
user32.GetSystemMetrics.argtypes = [ctypes.c_int]; user32.GetSystemMetrics.restype = ctypes.c_int
user32.SetWindowPos.argtypes = [w.HWND,w.HWND,ctypes.c_int,ctypes.c_int,ctypes.c_int,ctypes.c_int,w.UINT]
user32.SetWindowPos.restype = w.BOOL
user32.SetCursor.argtypes = [w.HCURSOR]; user32.SetCursor.restype = w.HCURSOR
user32.GetCursorPos.argtypes = [ctypes.POINTER(w.POINT)]; user32.GetCursorPos.restype = w.BOOL
user32.GetAsyncKeyState.argtypes = [ctypes.c_int]; user32.GetAsyncKeyState.restype = ctypes.c_short
user32.SetCapture.argtypes = [w.HWND]; user32.SetCapture.restype = w.HWND
user32.ReleaseCapture.restype = w.BOOL
user32.DestroyWindow.argtypes = [w.HWND]; user32.DestroyWindow.restype = w.BOOL
user32.GetMessageW.argtypes = [ctypes.POINTER(w.MSG),w.HWND,w.UINT,w.UINT]; user32.GetMessageW.restype = LRESULT
user32.TranslateMessage.argtypes = [ctypes.POINTER(w.MSG)]; user32.TranslateMessage.restype = w.BOOL
user32.DispatchMessageW.argtypes = [ctypes.POINTER(w.MSG)]; user32.DispatchMessageW.restype = LRESULT
gdi32.CreateCompatibleDC.argtypes = [w.HDC]; gdi32.CreateCompatibleDC.restype = w.HDC
gdi32.CreateDIBSection.argtypes = [w.HDC,ctypes.POINTER(BITMAPINFO),w.UINT,ctypes.POINTER(ctypes.c_void_p),w.HANDLE,w.DWORD]
gdi32.CreateDIBSection.restype = w.HBITMAP
gdi32.SelectObject.argtypes = [w.HDC,w.HGDIOBJ]; gdi32.SelectObject.restype = w.HGDIOBJ

_HAND_CURSOR = ctypes.cast(ctypes.c_void_p(32649), w.HCURSOR)
_ARROW_CURSOR = ctypes.cast(ctypes.c_void_p(32532), w.HCURSOR)
_SIZENWSE_CURSOR = ctypes.cast(ctypes.c_void_p(32645), w.HCURSOR)

# ================= v1.54：音量条 + 整体缩放（器物原尺寸 780×200 为基准，缩放只改窗口外框与成品尺寸） =================
BASE_W, BASE_H = 780, 200
SCALE_MIN, SCALE_MAX, SCALE_STEP, SCALE_DEFAULT = 0.55, 1.60, 0.08, 1.0
VOL_STEP = 0.05

def _cur_scale():
    try: return max(SCALE_MIN, min(SCALE_MAX, float(_st.get("scale", SCALE_DEFAULT) or SCALE_DEFAULT)))
    except Exception: return SCALE_DEFAULT

def cur_w():
    return max(200, int(round(BASE_W * _cur_scale())))

def cur_h():
    return max(60, int(round(BASE_H * _cur_scale())))

# ---------- 系统音量（WASAPI 默认输出端点 IAudioEndpointVolume，标量 0..1） ----------
class _GUID_V(ctypes.Structure):
    _fields_ = [("Data1", w.DWORD), ("Data2", w.WORD), ("Data3", w.WORD), ("Data4", ctypes.c_ubyte * 8)]
def _guid_v(sx):
    import uuid
    u = uuid.UUID(sx); g = _GUID_V()
    g.Data1 = u.time_low; g.Data2 = u.time_mid; g.Data3 = u.time_hi_version
    for i, b in enumerate(u.bytes[8:]): g.Data4[i] = b
    return g
def _com_vt_call(ptr, idx, restype, argtypes, *args):
    table = ctypes.cast(ptr, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
    fn = ctypes.WINFUNCTYPE(restype, ctypes.c_void_p, *argtypes)(table[idx])
    return fn(ptr, *args)
_VOL = {"ep": None, "inited": False, "tried": 0.0}
def _vol_init():
    if _VOL["ep"]: return True
    now = time.monotonic()
    if now - float(_VOL.get("tried", 0.0)) < 3.0: return False
    _VOL["tried"] = now
    try:
        ole32 = ctypes.WinDLL("ole32", use_last_error=True)
        ole32.CoInitialize.argtypes = [ctypes.c_void_p]; ole32.CoInitialize.restype = ctypes.c_long
        ole32.CoCreateInstance.argtypes = [ctypes.POINTER(_GUID_V), ctypes.c_void_p, w.DWORD, ctypes.POINTER(_GUID_V), ctypes.POINTER(ctypes.c_void_p)]
        ole32.CoCreateInstance.restype = ctypes.c_long
        ole32.CoInitialize(None)
        en = ctypes.c_void_p()
        hr = ole32.CoCreateInstance(ctypes.byref(_guid_v("BCDE0395-E52F-467C-8E3D-C4579291692E")), None, 23,
                                    ctypes.byref(_guid_v("A95664D2-9614-4F35-A746-DE8DB63617E6")), ctypes.byref(en))
        if hr != 0 or not en.value: return False
        dev = ctypes.c_void_p()
        hr = _com_vt_call(en, 4, ctypes.c_long, [ctypes.c_int, ctypes.c_int, ctypes.POINTER(ctypes.c_void_p)], 0, 0, ctypes.byref(dev))
        if hr != 0 or not dev.value: return False
        ep = ctypes.c_void_p()
        hr = _com_vt_call(dev, 3, ctypes.c_long, [ctypes.POINTER(_GUID_V), w.DWORD, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)],
                     ctypes.byref(_guid_v("5CDF2C82-841E-4546-9722-0CF74078229A")), 23, None, ctypes.byref(ep))
        if hr != 0 or not ep.value: return False
        _VOL["ep"] = ep; _VOL["inited"] = True
        return True
    except Exception:
        _VOL["ep"] = None
        return False

def vol_read():
    """读系统默认输出音量标量 0..1 与静音状态。失败返回 (None, None)。"""
    if not _vol_init():
        return float(_st.get("vol", 0.5) or 0.0), bool(_st.get("muted", False))
    try:
        f = ctypes.c_float(); hr = _com_vt_call(_VOL["ep"], 9, ctypes.c_long, [ctypes.POINTER(ctypes.c_float)], ctypes.byref(f))
        m = w.BOOL(); hr2 = _com_vt_call(_VOL["ep"], 15, ctypes.c_long, [ctypes.POINTER(w.BOOL)], ctypes.byref(m))
        if hr == 0 and hr2 == 0:
            _st["vol"] = max(0.0, min(1.0, float(f.value))); _st["muted"] = bool(m.value)
    except Exception:
        pass
    return float(_st.get("vol", 0.0) or 0.0), bool(_st.get("muted", False))

def vol_write(v):
    """设置系统默认输出音量标量（0..1）。写入后回读确认，HUD 显示真实值。"""
    v = max(0.0, min(1.0, float(v)))
    if _vol_init():
        try:
            hr = _com_vt_call(_VOL["ep"], 7, ctypes.c_long, [ctypes.c_float, ctypes.c_void_p], ctypes.c_float(v), None)
            if hr != 0:
                _hud_flash("音量不可用")
        except Exception:
            _hud_flash("音量不可用")
    _st["vol"] = v
    vol_read()
    return float(_st.get("vol", v) or 0.0)

def vol_toggle_mute():
    if not _vol_init():
        return
    try:
        cur = bool(_st.get("muted", False))
        _com_vt_call(_VOL["ep"], 14, ctypes.c_long, [w.BOOL, ctypes.c_void_p], w.BOOL(not cur), None)
        vol_read()
        _hud_flash("已静音" if _st.get("muted") else "已取消静音", 1.0)
    except Exception:
        pass

def _hud_flash(text, dur=1.1):
    _st["hud"] = str(text); _st["hud_t"] = time.monotonic() + float(dur)

def vol_step(delta):
    v, _m = vol_read()
    nv = vol_write(v + delta)
    if _st.get("muted") and delta > 0:
        vol_toggle_mute()
    _hud_flash("音量 %d%%" % int(round(nv * 100)))

# ---------- 缩放 ----------
def _recreate_dib(W, H):
    """缩放后按新尺寸重建 32 位 DIB 段（UpdateLayeredWindow 必须配同尺寸位图，否则读越界）。"""
    hdc = gdi32.CreateCompatibleDC(0); bmi = BITMAPINFO()
    bmi.bmiHeader.biSize = ctypes.sizeof(BITMAPINFOHEADER)
    bmi.bmiHeader.biWidth = W; bmi.bmiHeader.biHeight = -H
    bmi.bmiHeader.biPlanes = 1; bmi.bmiHeader.biBitCount = 32; bmi.bmiHeader.biCompression = 0
    bits = ctypes.c_void_p()
    hbm = gdi32.CreateDIBSection(hdc, ctypes.byref(bmi), 0, ctypes.byref(bits), None, 0)
    gdi32.SelectObject(hdc, hbm)
    old_hdc = _st.get("hdc"); old_bm = _st.get("hbm")
    _st["hdc"] = hdc; _st["bits"] = bits; _st["hbm"] = hbm
    try:
        if old_bm: gdi32.DeleteObject(old_bm)
        if old_hdc: gdi32.DeleteDC(old_hdc)
    except Exception:
        pass

def apply_scale(new_s, anchor="center"):
    """改变整体缩放：立即重设分层窗口尺寸并保持锚点（center=中心不变，topleft=左上角不变）。"""
    global PX, PY
    new_s = max(SCALE_MIN, min(SCALE_MAX, round(float(new_s) * 100.0) / 100.0))
    old_s = _cur_scale()
    if abs(new_s - old_s) < 1e-6: return
    ow, oh = cur_w(), cur_h()
    _st["scale"] = new_s
    nw, nh = cur_w(), cur_h()
    if anchor == "center":
        PX = int(PX + (ow - nw) / 2.0); PY = int(PY + (oh - nh) / 2.0)
    PX, PY = clamp_pos(PX, PY)
    hwnd = _st.get("hwnd")
    if hwnd:
        try:
            _recreate_dib(nw, nh)
            user32.SetWindowPos(hwnd, 0, PX, PY, nw, nh, SWP_NOZORDER | SWP_NOACTIVATE)
        except Exception:
            pass
    _st["_push_buf"] = None
    save_pos()
    _hud_flash("播放器大小 %d%%" % int(round(new_s * 100)))

# ---------- 交互命中（坐标均为窗口内物理像素，随缩放换算） ----------
# v1.55：音量不再用右侧独立条/翼板，而是做成「嵌在器物本体里的一根弦」。
# 每个主题按自身造型指定这根弦的走向：横弦（古筝/编钟…）或竖弦（冰晶风铃/玉排箫/樱花风铃/月琴）。
# 坐标均为 780×200 基准坐标，命中检测时按当前缩放换算。
_VOL_CHORD = {
    "ink":      dict(mode="h", x0=278, x1=512, y=80.8),
    "deepblue": dict(mode="h", x0=322, x1=446, y=103),
    "ice":      dict(mode="h", x0=308, x1=472, y=30),
    "pearl":    dict(mode="h", x0=328, x1=452, y=74),
    "gold":     dict(mode="h", x0=314, x1=466, y=28),
    "emerald":  dict(mode="v", x=328, y0=66, y1=158),
    "sakura":   dict(mode="h", x0=360, x1=420, y=94),
    "twilight": dict(mode="h", x0=344, x1=436, y=94),
    "sunset":   dict(mode="h", x0=352, x1=432, y=99),
}
# 静音铃舌半径（基准像素），弦从铃舌右侧/下侧 10px 处开始
_BELL_R = 8.5
_CHORD_GAP = 11.0

def _ui_layout():
    s = _cur_scale()
    def P(v): return v * s
    return {"hx": P(758), "hy": P(178), "hr": P(22)}

def _chord_geo():
    """当前主题的音量弦几何（已乘缩放）：a0/a1 为可滑动段（不含铃舌），bell 为静音铃舌圆心。"""
    s = _cur_scale()
    key = theme_colors()["key"]
    ast = art_style()
    ac = ART.chord(ast, key) if (ART is not None and ART.is_art(ast)) else None
    if ac:
        g = ac
    else:
        g = _VOL_CHORD.get(key) or _VOL_CHORD["ink"]
    if g["mode"] == "h":
        return dict(mode="h", a0=(g["x0"] + _CHORD_GAP) * s, a1=g["x1"] * s, y=g["y"] * s, s=s, key=key,
                    bell=(g["x0"] * s, g["y"] * s))
    return dict(mode="v", x=g["x"] * s, a0=(g["y0"] + _CHORD_GAP) * s, a1=g["y1"] * s, s=s, key=key,
                bell=(g["x"] * s, g["y0"] * s))

def _slider_rect_hit(x, y):
    g = _chord_geo(); s = g["s"]
    if g["mode"] == "h":
        return (g["a0"] - 6 * s <= x <= g["a1"] + 8 * s) and (abs(y - g["y"]) <= 13 * s)
    return (abs(x - g["x"]) <= 13 * s) and (g["a0"] - 6 * s <= y <= g["a1"] + 8 * s)

def _mute_hit(x, y):
    g = _chord_geo(); s = g["s"]; bx, by = g["bell"]
    return (x - bx) ** 2 + (y - by) ** 2 <= (_BELL_R * s + 3) ** 2

def _handle_hit(x, y):
    L = _ui_layout()
    return abs(x - L["hx"]) <= L["hr"] and abs(y - L["hy"]) <= L["hr"]

def _vol_from_xy(x, y):
    """把鼠标位置换算成音量 0..1（沿弦方向投影，夹在可滑动段两端之间）。"""
    g = _chord_geo()
    if g["mode"] == "h":
        if g["a1"] <= g["a0"]: return 0.0
        return max(0.0, min(1.0, (x - g["a0"]) / float(g["a1"] - g["a0"])))
    if g["a1"] <= g["a0"]: return 0.0
    return max(0.0, min(1.0, (y - g["a0"]) / float(g["a1"] - g["a0"])))

_UI_FONTS = {}
def _ui_font(sz):
    sz = max(9, int(sz))
    if sz not in _UI_FONTS:
        f = None
        for p in (r"C:\Windows\Fonts\msyh.ttc", r"C:\Windows\Fonts\segoeui.ttf", r"C:\Windows\Fonts\simhei.ttf"):
            try:
                f = ImageFont.truetype(p, sz); break
            except Exception:
                f = None
        if f is None: f = ImageFont.load_default()
        _UI_FONTS[sz] = f
    return _UI_FONTS[sz]

# 每套主题里「音量弦」的材质配色：弦色/已填色/珠钮/铃舌，全部取该器物自身材质
_UI_PAL = {
    "ink":      {"fill":(232, 196, 140, 255), "fill2":(196, 60, 40, 255),  "knob":(255, 248, 234, 255), "edge":(108, 70, 40, 225),  "ink":(255, 238, 206, 255), "hud_bg":(46, 30, 18, 210), "hud_fg":(255, 244, 226, 255)},
    "deepblue": {"fill":(232, 248, 255, 255), "fill2":(255, 226, 168, 255), "knob":(244, 252, 255, 255), "edge":(20, 74, 126, 230),  "ink":(232, 246, 255, 255), "hud_bg":(10, 40, 78, 210), "hud_fg":(238, 250, 255, 255)},
    "ice":      {"fill":(244, 252, 255, 255), "fill2":(90, 160, 230, 255),  "knob":(250, 253, 255, 255), "edge":(56, 112, 176, 230), "ink":(24, 78, 132, 255),   "hud_bg":(12, 46, 86, 210), "hud_fg":(240, 250, 255, 255)},
    "pearl":    {"fill":(255, 250, 240, 255), "fill2":(176, 128, 82, 255),  "knob":(255, 252, 244, 255), "edge":(128, 90, 56, 230),  "ink":(255, 248, 236, 255), "hud_bg":(58, 48, 42, 210), "hud_fg":(255, 250, 240, 255)},
    "gold":     {"fill":(255, 232, 170, 255), "fill2":(240, 176, 84, 255),  "knob":(255, 244, 208, 255), "edge":(112, 60, 18, 230),  "ink":(255, 236, 196, 255), "hud_bg":(52, 32, 10, 210), "hud_fg":(255, 240, 206, 255)},
    "emerald":  {"fill":(232, 255, 244, 255), "fill2":(72, 196, 152, 255),  "knob":(236, 255, 246, 255), "edge":(10, 66, 52, 230),   "ink":(226, 255, 242, 255), "hud_bg":(6, 46, 38, 210),  "hud_fg":(232, 255, 244, 255)},
    "sakura":   {"fill":(255, 236, 244, 255), "fill2":(214, 86, 132, 255),  "knob":(255, 242, 248, 255), "edge":(196, 100, 138, 230), "ink":(110, 38, 64, 255),   "hud_bg":(72, 28, 46, 210), "hud_fg":(255, 240, 246, 255)},
    "twilight": {"fill":(232, 222, 255, 255), "fill2":(176, 148, 255, 255), "knob":(246, 238, 255, 255), "edge":(104, 78, 190, 235), "ink":(232, 224, 255, 255), "hud_bg":(26, 14, 68, 210), "hud_fg":(242, 234, 255, 255)},
    "sunset":   {"fill":(255, 232, 190, 255), "fill2":(250, 148, 74, 255),  "knob":(255, 236, 204, 255), "edge":(104, 42, 14, 230),  "ink":(255, 236, 214, 255), "hud_bg":(66, 30, 10, 210), "hud_fg":(255, 238, 214, 255)},
}

def _draw_knob(d, cx, cy, kr, P, muted, gs):
    """同材质珠钮：投影 + 浅色渐变 + 主题描边 + 高光。"""
    d.ellipse([cx - kr - 1.0 * gs, cy - kr + 1.0 * gs, cx + kr + 1.0 * gs, cy + kr + 2.4 * gs], fill=(0, 0, 0, 115))
    n = int(max(2, kr))
    for i in range(n):
        t = i / float(n - 1); rr = kr * (1.0 - 0.70 * t); yy = cy - kr * 0.28 + t * kr * 0.60
        c = (170, 170, 166, 255) if muted else tuple(int(P["knob"][j] * (1.0 - 0.22 * t) + P["edge"][j] * 0.22 * t) for j in range(3)) + (255,)
        d.ellipse([cx - rr, yy - rr, cx + rr, yy + rr], fill=c)
    d.ellipse([cx - kr, cy - kr, cx + kr, cy + kr], outline=P["edge"], width=max(1, int(round(1.3 * gs))))
    d.ellipse([cx - kr * 0.5, cy - kr * 0.58, cx + kr * 0.05, cy - kr * 0.1], fill=(255, 255, 255, 175))

def draw_overlay(img, TC):
    """v1.55：音量就是嵌在器物本体里的一根「弦」——没有右侧翼板/独立条/常驻胶囊：
    · 弦的起点是一颗同材质的静音铃舌（小圆铃，里面是喇叭/静音红叉），点它静音；
    · 从铃舌向右（或向下）伸出弦：底弦为材质亮色，已填部分点亮成主题强调色，终点是一颗小弦钉；
    · 弦上滑过一颗与器物按键同材质的珠钮（点/拖改音量）；
    · 平时不显示任何文字，只有正在拖动音量时才在弦上方短暂显示「音量 xx%」；静音时显示「已静音」。
    右下角是主题色斜纹缩放柄；调大小时顶部短暂显示主题墨签 HUD。全部按当前缩放直接绘制。"""
    try:
        s = _cur_scale(); L = _ui_layout(); key = TC["key"]
        W, H = img.size
        layer = Image.new("RGBA", (W, H), (0, 0, 0, 0)); d = ImageDraw.Draw(layer)
        vol, muted = vol_read()
        P = _UI_PAL.get(key, _UI_PAL["ink"])
        g = _chord_geo(); gs = g["s"]
        fill = (150, 146, 140, 235) if muted else P["fill2"]
        bx, by = g["bell"]
        # ---- 静音铃舌（弦的起点）：同材质小圆铃 ----
        mr = _BELL_R * gs
        d.ellipse([bx - mr - 1.0 * gs, by - mr + 1.0 * gs, bx + mr + 1.0 * gs, by + mr + 2.6 * gs], fill=(0, 0, 0, 120))
        n = int(max(2, mr))
        for i in range(n):
            t = i / float(n - 1); rr = mr * (1.0 - 0.68 * t); yy = by - mr * 0.28 + t * mr * 0.58
            c = (176, 176, 170, 255) if muted else tuple(int(P["knob"][j] * (1.0 - 0.24 * t) + P["edge"][j] * 0.24 * t) for j in range(3)) + (255,)
            d.ellipse([bx - rr, yy - rr, bx + rr, yy + rr], fill=c)
        d.ellipse([bx - mr, by - mr, bx + mr, by + mr], outline=P["edge"], width=max(1, int(round(1.4 * gs))))
        col = (128, 124, 118, 255) if muted else P["edge"]
        body = [(bx - 4.6 * gs, by - 1.7 * gs), (bx - 2.1 * gs, by - 1.7 * gs), (bx + 0.6 * gs, by - 4.2 * gs), (bx + 0.6 * gs, by + 4.2 * gs), (bx - 2.1 * gs, by + 1.7 * gs), (bx - 4.6 * gs, by + 1.7 * gs)]
        d.polygon(body, fill=col)
        if muted:
            xc = (228, 70, 58, 255)
            d.line([(bx + 2.4 * gs, by - 2.5 * gs), (bx + 6.4 * gs, by + 2.5 * gs)], fill=xc, width=max(2, int(round(1.7 * gs))))
            d.line([(bx + 6.4 * gs, by - 2.5 * gs), (bx + 2.4 * gs, by + 2.5 * gs)], fill=xc, width=max(2, int(round(1.7 * gs))))
        else:
            for rr in (2.7, 5.0):
                d.arc([bx + 0.9 * gs - rr * gs, by - rr * gs, bx + 0.9 * gs + rr * gs, by + rr * gs], -52, 52, fill=col, width=max(1, int(round(1.35 * gs))))
        # ---- 音量弦（从铃舌边缘伸出，到弦钉）----
        a0, a1 = g["a0"], g["a1"]
        f = a0 + (a1 - a0) * vol
        if g["mode"] == "h":
            y = g["y"]
            d.line([(a0, y + 1.2 * gs), (a1, y + 1.2 * gs)], fill=(0, 0, 0, 120), width=max(2, int(round(2.2 * gs))))
            d.line([(a0, y), (a1, y)], fill=P["fill"], width=max(2, int(round(1.6 * gs))))
            if vol > 0.004:
                d.line([(a0, y), (f, y)], fill=fill, width=max(2, int(round(2.4 * gs))))
                d.line([(a0, y - 0.65 * gs), (f, y - 0.65 * gs)], fill=(255, 255, 255, 105), width=max(1, int(round(1.0 * gs))))
            d.ellipse([a1 - 2.2 * gs, y - 2.2 * gs, a1 + 2.2 * gs, y + 2.2 * gs], fill=P["fill"], outline=P["edge"], width=max(1, int(round(1.0 * gs))))
            _draw_knob(d, f, y, 6.2 * gs, P, muted, gs)
        else:
            x = g["x"]
            d.line([(x + 1.2 * gs, a0), (x + 1.2 * gs, a1)], fill=(0, 0, 0, 120), width=max(2, int(round(2.2 * gs))))
            d.line([(x, a0), (x, a1)], fill=P["fill"], width=max(2, int(round(1.6 * gs))))
            if vol > 0.004:
                d.line([(x, a0), (x, f)], fill=fill, width=max(2, int(round(2.4 * gs))))
                d.line([(x - 0.65 * gs, a0), (x - 0.65 * gs, f)], fill=(255, 255, 255, 105), width=max(1, int(round(1.0 * gs))))
            d.ellipse([x - 2.2 * gs, a1 - 2.2 * gs, x + 2.2 * gs, a1 + 2.2 * gs], fill=P["fill"], outline=P["edge"], width=max(1, int(round(1.0 * gs))))
            _draw_knob(d, x, f, 6.2 * gs, P, muted, gs)
        # ---- 只在拖动音量 / 刚静音时短暂显示文字（平时画面上没有任何常驻文字）----
        dragging = _st.get("drag_kind") == "vol"
        hud = _st.get("hud"); ht = float(_st.get("hud_t", 0.0) or 0.0)
        show_hud = bool(hud) and time.monotonic() < ht
        if show_hud:
            try:
                fnt = _ui_font(14.5 * s)
                tw = d.textlength(hud, font=fnt)
                bx0 = W / 2 - tw / 2 - 14 * s; by0 = 4 * s; bx1 = W / 2 + tw / 2 + 14 * s; by1 = by0 + 25 * s
                d.rounded_rectangle([bx0 + 1, by0 + 2, bx1 + 1, by1 + 2], radius=int(round(9 * s)), fill=(0, 0, 0, 70))
                d.rounded_rectangle([bx0, by0, bx1, by1], radius=int(round(9 * s)), fill=P["hud_bg"], outline=P["fill2"][:3] + (130,), width=1)
                d.text((W / 2 - tw / 2, by0 + 4 * s), hud, font=fnt, fill=P["hud_fg"])
            except Exception:
                pass
        # ---- 右下角缩放柄：主题色斜纹 ----
        hx, hy, hr = L["hx"], L["hy"], L["hr"]
        for k in (0, 1, 2):
            off = (3 + k * 4.2) * s
            d.line([(hx + hr * 0.60 - off + 1, hy + hr * 0.60 + 1), (hx + hr * 0.60 + 1, hy + hr * 0.60 - off + 1)], fill=(0, 0, 0, 130), width=max(2, int(round(1.8 * s))))
            d.line([(hx + hr * 0.60 - off, hy + hr * 0.60), (hx + hr * 0.60, hy + hr * 0.60 - off)], fill=P["ink"], width=max(2, int(round(1.8 * s))))
        img.alpha_composite(layer)
    except Exception:
        pass
    return img

# ================= 布局（v1.09：加宽给九主题器物 + 融合按键；两侧真实频谱音柱） =================
PW, PH = 780, 200                  # 窗口加宽：给左右音柱区 + 中央器物留空间
CX = PW // 2                       # 390（器物居中）
CD_CY, CD_R = 84, 60               # 旧唱片常量（保留给未调用的旧函数）
BTN_Y = 168
PREV_CX, PLAY_CX, NEXT_CX = CX-52, CX, CX+52
PREV_R, PLAY_R, NEXT_R = 15, 19, 15
BAR_W = 232                        # 每侧音柱区宽度
BAR_L = (12, 12+BAR_W)             # 左音柱区
BAR_R = (PW-12-BAR_W, PW-12)       # 右音柱区
BAR_N = 16                         # 每侧柱数
BAR_BASE = 176                     # 音柱基线（向上生长）
BAR_MAXH = 158                     # 音柱最大高度

# 九主题器物美术模块（古筝/琉璃海螺/冰晶风铃/珍珠贝/编钟/玉排箫/樱花风铃/月琴/陶笛）
try:
    import 播放器器物 as INST
except Exception:
    _here = os.path.dirname(os.path.abspath(__file__))
    if _here not in sys.path:
        sys.path.insert(0, _here)
    import 播放器器物 as INST
_INST_SS = 2
_INST_CACHE = {}
# v1.85 画风贴图皮肤（5 画风 × 9 主题，原图按钮原样保留）
try:
    import 播放器贴图 as ART
except Exception:
    ART = None
_ART_CACHE = {}
_ART_ST = {"mtime": None, "val": "classic"}

def art_style():
    """读 lyric_settings.json 的 art_style（缺省 classic）；文件变了就清面板缓存。"""
    p = os.path.join(BASE, "lyric_settings.json")
    try: mt = os.path.getmtime(p)
    except Exception: mt = 0
    if _ART_ST["mtime"] != mt:
        v = "classic"
        try:
            with open(p, "r", encoding="utf-8") as f:
                v = (json.load(f) or {}).get("art_style", "classic")
        except Exception:
            pass
        if ART is None or v not in ART.STYLES: v = "classic"
        _ART_ST["mtime"] = mt; _ART_ST["val"] = v
        _ART_CACHE.clear()
    return _ART_ST["val"]

_font_cache = {}
def _font(path, sz):
    k = (path, sz)
    if k not in _font_cache:
        _font_cache[k] = ImageFont.truetype(path, sz)
    return _font_cache[k]

def _spark(d, cx, cy, r, col, inner=0.24):
    pts=[]
    for i in range(8):
        ang=-math.pi/2+i*math.pi/4.0
        rr=r if i%2==0 else r*inner
        pts.append((cx+math.cos(ang)*rr, cy+math.sin(ang)*rr))
    d.polygon(pts, fill=col)

def _blossom(d, cx, cy, r, col, rot):
    for i in range(5):
        ang=rot+i*math.tau/5.0
        px=cx+math.cos(ang)*r*0.58; py=cy+math.sin(ang)*r*0.58
        d.ellipse([px-r*0.48, py-r*0.42, px+r*0.48, py+r*0.42], fill=col)
    d.ellipse([cx-r*0.22, cy-r*0.22, cx+r*0.22, cy+r*0.22], fill=(255,246,214,235))

def make_cd(album=None, size=120, SS=2):
    """主题唱片：封面铺满圆盘 + 主题色双层圈线 + 轴心；2 倍超采样。"""
    S = size*SS
    img = Image.new("RGBA",(S,S),(0,0,0,0))
    TC = theme_colors(); st = TC["style"]; key = TC["key"]
    c = S/2; R = S/2 - 2*SS
    if album is not None:
        cover = album.convert("RGB").resize((int(R*2), int(R*2)), Image.LANCZOS)
        mask = Image.new("L",(int(R*2),int(R*2)),0); md=ImageDraw.Draw(mask)
        md.ellipse([0,0,int(R*2)-1,int(R*2)-1], fill=255)
        disc=Image.new("RGBA",(int(R*2),int(R*2)),(0,0,0,0))
        disc.paste(cover,(0,0),mask)
        # 唱片暗角 + 轴心周围柔光，更像唱片
        vg=Image.new("RGBA",(int(R*2),int(R*2)),(0,0,0,0)); vd=ImageDraw.Draw(vg)
        for k in range(26,0,-1):
            rr=R*2*k/26.0
            vd.ellipse([R-rr,R-rr,R+rr,R+rr],outline=(8,12,20,int(3.2*k)))
        disc.alpha_composite(vg.filter(ImageFilter.GaussianBlur(SS*2.2)))
        img.alpha_composite(disc,(int(c-R),int(c-R)))
    else:
        d=ImageDraw.Draw(img)
        base=(st["ring"][0]*0.24+8, st["ring"][1]*0.24+10, st["ring"][2]*0.24+16)
        for i in range(int(R),0,-1):
            t=i/R
            d.ellipse([c-i,c-i,c+i,c+i],
                      fill=(int(base[0]+(st["ring"][0]-base[0])*t*0.85),
                            int(base[1]+(st["ring"][1]-base[1])*t*0.85),
                            int(base[2]+(st["ring"][2]-base[2])*t*0.85),255))
        d=ImageDraw.Draw(img)
    # 主题色外圈 + 内细圈
    d=ImageDraw.Draw(img)
    d.ellipse([c-R,c-R,c+R,c+R], outline=TC["ring"], width=max(2,int(2.6*SS)))
    if key in ("gold","pearl","ink","twilight"):
        d.ellipse([c-R+5*SS,c-R+5*SS,c+R-5*SS,c+R-5*SS], outline=TC["ring"][:3]+(120,), width=max(1,SS))
    # 轴心
    d.ellipse([c-7*SS,c-7*SS,c+7*SS,c+7*SS], fill=(8,14,26,245), outline=TC["spindle"], width=max(1,int(round(1.2*SS))))
    d.ellipse([c-2.6*SS,c-2.6*SS,c+2.6*SS,c+2.6*SS], fill=TC["spindle"])
    return img

_CD_BASE = None
_CD_KEY = None

def bars_from_spectrum(spec, energy):
    """把声音大小映射到每侧 BAR_N 根柱子的高度（0..1）。静音时全 0。"""
    if energy < 0.035:
        return np.zeros(BAR_N, dtype=np.float32)
    idx = np.linspace(0, len(spec)-1, BAR_N).astype(int)
    vals = spec[idx]
    vals = np.power(vals, 0.70)
    return np.clip(vals * 1.4, 0.0, 1.0)

def draw_bars(d, S, x0, x1, hs, tc, playing):
    """按主题画一侧音柱：造型随母题变化（冰锥/金箔/玉珠/樱瓣/星轨/晚霞/墨笔/水波）。"""
    n=len(hs); gap=6
    bw=(x1-x0-gap*(n-1))/n
    st=tc["style"]; motif=st["motif"]
    fill=tc["bar"]; edge=tc["bar_edge"]; acc=tc["accent"]
    for i,h in enumerate(hs):
        if h<=0.001: continue
        bx=x0+i*(bw+gap); hh=float(h)*BAR_MAXH
        x_l=S(bx); x_r=S(bx+bw); y_b=S(BAR_BASE); y_t=S(BAR_BASE-hh)
        w=S(bw)
        if motif in ("snow",):            # 冰锥：上尖下宽
            mid=(x_l+x_r)//2; tip=S(BAR_BASE-hh*1.06)
            d.polygon([(x_l,y_b),(x_r,y_b),(x_r,S(BAR_BASE-hh*0.55)),(mid,tip),(x_l,S(BAR_BASE-hh*0.55))],
                      fill=fill, outline=edge)
            if hh>8:
                d.line([(mid,S(BAR_BASE-hh*0.92)),(mid,S(BAR_BASE-hh*0.30))], fill=(255,255,255,130), width=max(1,S(1)))
        elif motif in ("sakura",):        # 樱瓣圆条
            r=max(1,w//2)
            d.rounded_rectangle([x_l,y_t,x_r,y_b], radius=r, fill=fill, outline=edge, width=max(1,S(1)))
            if hh>6:
                d.ellipse([x_l+w*0.22,y_t+max(1,S(1.2)),x_l+w*0.62,y_t+max(2,S(4))], fill=(255,244,248,150))
        elif motif in ("jade",):          # 玉柱：圆头条 + 高光点
            r=max(1,int(w*0.42))
            d.rounded_rectangle([x_l,y_t,x_r,y_b], radius=r, fill=fill, outline=edge, width=max(1,S(1)))
            if hh>7:
                d.ellipse([x_l+w*0.18,y_t+w*0.28,x_l+w*0.44,y_t+w*0.56], fill=(230,255,244,170))
        elif motif in ("gold",):          # 金箔条：切角 + 顶部亮片
            c=S(2.2)
            d.polygon([(x_l+c,y_t),(x_r-c,y_t),(x_r,y_t+c),(x_r,y_b),(x_l,y_b),(x_l,y_t+c)],
                      fill=fill, outline=edge)
            d.line([(x_l+c,y_t+S(1)),(x_r-c,y_t+S(1))], fill=(255,246,210,190), width=max(1,S(1.4)))
        elif motif in ("glass",):         # 水波玻璃条：全圆角 + 内部亮线
            r=max(1,w//2)
            d.rounded_rectangle([x_l,y_t,x_r,y_b], radius=r, fill=fill, outline=edge, width=max(1,S(1)))
            if hh>8:
                d.line([(x_l+w*0.32,y_b-S(4)),(x_l+w*0.32,y_t+S(4))], fill=(255,255,255,120), width=max(1,S(1)))
        elif motif in ("ink",):           # 墨笔条：圆润墨柱 + 朱砂印点
            r=max(1,int(w*0.34))
            d.rounded_rectangle([x_l,y_t,x_r,y_b], radius=r, fill=fill, outline=(20,32,50,110), width=max(1,S(1)))
            if h>0.42:
                d.ellipse([x_l+w*0.30,y_t-max(1,S(1.4)),x_l+w*0.70,y_t+max(1,S(1.4))], fill=acc)
        else:                              # star/sunset/pearl：圆角渐变条 + 光点
            r=max(1,int(w*0.40))
            d.rounded_rectangle([x_l,y_t,x_r,y_b], radius=r, fill=fill, outline=edge, width=max(1,S(1)))
            if hh>6:
                cap=(255,250,240,215) if motif=="star" else (255,236,196,200)
                d.ellipse([x_l+w*0.34,y_t-max(1,S(1)),x_l+w*0.66,y_t+max(1,S(2))], fill=cap)

def _disc_halo(d, S, tc, playing, t):
    """唱片外柔光：主题色光晕，音量越大越亮。"""
    hx,hy,hz,_=tc["halo"]; R=CD_R
    for k in range(7,0,-1):
        rr=S(R+2+k*4.2); a=int(hz*(0.16+k*0.045)*(1.0 if playing else 0.72))
        d.ellipse([S(CX)-rr,S(CD_CY)-rr,S(CX)+rr,S(CD_CY)+rr], fill=(hx,hy,hz,a))

def _disc_ornaments(d, S, tc, angle, playing, t):
    """唱片外圈主题母题：墨纹/水波/冰晶/珠串/金环/玉珠/落樱/星轨/晚霞射线（缓转）。"""
    st=tc["style"]; motif=st["motif"]; acc=st["accent"]; ring=st["ring"]
    cx,cy=CX,CD_CY; rot=math.radians(angle*0.55)
    R=CD_R+10
    if motif=="ink":                      # 两段飞白墨弧 + 朱砂点
        for seg,(a0,a1) in enumerate(((-0.30,0.22),(2.70,3.20))):
            pts=[]
            for i in range(26):
                a=a0+(a1-a0)*i/25.0
                rr=R+math.sin(i*0.9+seg)*1.6
                pts.append((S(cx+math.cos(a)*rr),S(cy+math.sin(a)*rr)))
            d.line(pts, fill=(ring[0],ring[1],ring[2],185), width=max(2,S(2.6)))
        for i,a in enumerate((0.55,-0.95,2.2)):
            rr=R+2; px=cx+math.cos(a)*rr; py=cy+math.sin(a)*rr
            d.ellipse([S(px-3+i),S(py-3+i),S(px+3-i),S(py+3-i)], fill=(acc[0],acc[1],acc[2],225))
        # 墨点飞溅
        for i,(da,dr,rad) in enumerate(((0.75,6,1.6),(-0.2,8,1.2),(1.05,12,1.0),(-1.08,7,1.4))):
            px=cx+math.cos(da)*(R+dr); py=cy+math.sin(da)*(R+dr)
            d.ellipse([S(px-rad),S(py-rad),S(px+rad),S(py+rad)], fill=(ring[0],ring[1],ring[2],150))
    elif motif=="glass":                  # 水波弧 + 上浮气泡
        for k in range(3):
            rr=S(R+2+k*3.2); a0=20+k*8
            d.arc([S(cx)-rr,S(cy)-rr,S(cx)+rr,S(cy)+rr], 150-k*6, 330+k*4,
                  fill=(ring[0],ring[1],ring[2],115-k*26), width=max(1,S(1.6)))
        for k in range(7):
            ph=(t*0.22+k*0.143)%1.0
            ang=-math.pi*0.80+k*0.28+math.sin(t*0.7+k)*0.08
            rr=R+math.sin(ph*math.pi)*7
            px=cx+math.cos(ang)*rr; py=cy+math.sin(ang)*rr-ph*16
            rad=1.1+1.5*((k*37)%5)/5.0
            al=int(170*(0.45+0.55*math.sin(ph*math.pi)))
            d.ellipse([S(px-rad),S(py-rad),S(px+rad),S(py+rad)], outline=(230,248,255,al), width=max(1,S(1)))
    elif motif=="snow":                   # 六出冰晶
        for k in range(6):
            a=rot+k*math.pi/3.0
            px=cx+math.cos(a)*R; py=cy+math.sin(a)*R
            r=5.2+1.0*math.sin(t*1.6+k)
            for j in range(3):
                ba=a+j*math.pi/3.0
                dx=math.cos(ba)*r; dy=math.sin(ba)*r
                d.line([(S(px-dx),S(py-dy)),(S(px+dx),S(py+dy))], fill=ring+(225,), width=max(1,S(1.3)))
                for sg in (-1,1):
                    bx=px+sg*dx*0.66; by=py+sg*dy*0.66
                    for br in (0.6,-0.6):
                        d.line([(S(bx),S(by)),(S(bx+math.cos(ba+br)*r*0.36),S(by+math.sin(ba+br)*r*0.36))],
                               fill=ring+(200,), width=max(1,S(1)))
            d.ellipse([S(px-1.4),S(py-1.4),S(px+1.4),S(py+1.4)], fill=(255,255,255,230))
    elif motif=="pearl":                  # 珍珠串 + 月华弧
        for k in range(16):
            a=rot+k*math.tau/16.0
            rr=R+math.sin(k*1.9)*1.3
            px=cx+math.cos(a)*rr; py=cy+math.sin(a)*rr
            rad=1.8+1.5*((k*5)%4)/3.0
            d.ellipse([S(px-rad),S(py-rad),S(px+rad),S(py+rad)], fill=(255,248,236,225), outline=(176,146,104,190), width=max(1,S(0.8)))
            d.ellipse([S(px-rad*0.45),S(py-rad*0.5),S(px),S(py-rad*0.1)], fill=(255,255,255,235))
        rr=S(R+6)
        d.arc([S(cx)-rr,S(cy)-rr,S(cx)+rr,S(cy)+rr], 205, 335, fill=(255,252,244,105), width=max(2,S(2.2)))
    elif motif=="gold":                   # 双金环 + 碎金四芒星
        for k in range(36):
            a=rot+k*math.tau/36.0
            if k%2==0:
                rr=R
                d.line([(S(cx+math.cos(a)*rr),S(cy+math.sin(a)*rr)),
                        (S(cx+math.cos(a)*(rr+3.4)),S(cy+math.sin(a)*(rr+3.4)))],
                       fill=(248,206,120,215), width=max(1,S(1.5)))
            else:
                rr=R+2.6
                d.ellipse([S(cx+math.cos(a)*rr-0.9),S(cy+math.sin(a)*rr-0.9),
                           S(cx+math.cos(a)*rr+0.9),S(cy+math.sin(a)*rr+0.9)], fill=(255,236,180,190))
        for k in range(6):
            a=rot*1.0+k*math.tau/6.0
            tw=0.55+0.45*math.sin(t*2.2+k*1.7)
            px=cx+math.cos(a)*(R+4); py=cy+math.sin(a)*(R+4)
            _spark(d,S(px),S(py),S(3.0+2.6*tw),(255,240,186,int(140+90*tw)))
    elif motif=="jade":                   # 玉珠 + 云纹环
        rr=S(R+1)
        d.ellipse([S(cx)-rr,S(cy)-rr,S(cx)+rr,S(cy)+rr], outline=(128,232,190,95), width=max(1,S(1.3)))
        for k in range(10):
            a=rot+k*math.tau/10.0
            px=cx+math.cos(a)*(R+3); py=cy+math.sin(a)*(R+3)
            rad=2.6 if k%2==0 else 1.8
            d.ellipse([S(px-rad),S(py-rad),S(px+rad),S(py+rad)], fill=(128,232,190,215), outline=(232,255,244,190), width=max(1,S(0.8)))
            d.ellipse([S(px-rad*0.5),S(py-rad*0.55),S(px-rad*0.05),S(py-rad*0.1)], fill=(255,255,255,220))
    elif motif=="sakura":                 # 五瓣樱环 + 飘落花瓣
        for k in range(7):
            a=rot+k*math.tau/7.0
            px=cx+math.cos(a)*(R+1); py=cy+math.sin(a)*(R+1)
            _blossom(d,S(px),S(py),S(4.2+0.7*math.sin(t*1.5+k)),(255,190,214,225),a*1.6+rot)
        for k in range(6):
            ph=(t*0.16+k*0.167)%1.0
            a=rot*1.5+k*1.1
            rr=R+10+ph*15; px=cx+math.cos(a)*rr+math.sin(t+k)*3; py=cy+math.sin(a)*rr*0.72+ph*26
            d.ellipse([S(px-2.3),S(py-1.2),S(px+2.3),S(py+1.2)], fill=(255,188,212,int(190*(1-ph))))
    elif motif=="star":                   # 星轨 + 闪烁星芒
        rr=S(R+3)
        d.ellipse([S(cx)-rr,S(cy)-rr,S(cx)+rr,S(cy)+rr], outline=(188,164,255,92), width=max(1,S(1.2)))
        for k in range(8):
            a=rot*1.2+k*math.tau/8.0
            tw=0.45+0.55*abs(math.sin(t*1.8+k*1.3))
            px=cx+math.cos(a)*(R+2); py=cy+math.sin(a)*(R+2)
            _spark(d,S(px),S(py),S(2.2+3.4*tw),(240,230,255,int(150+95*tw)))
        for k in range(6):
            a=-rot*0.8+k*math.tau/6.0
            px=cx+math.cos(a)*(R+11); py=cy+math.sin(a)*(R+11)
            d.ellipse([S(px-1),S(py-1),S(px+1),S(py+1)], fill=(206,186,255,190))
    else:                                 # ember 晚霞：放射日光 + 上升余烬
        n=22
        for k in range(n):
            a=rot+k*math.tau/n
            r0=R-1; r1=R+(8.5 if k%2==0 else 4.6)+1.4*math.sin(t*1.5+k)
            d.line([(S(cx+math.cos(a)*r0),S(cy+math.sin(a)*r0)),
                    (S(cx+math.cos(a)*r1),S(cy+math.sin(a)*r1))], fill=(255,196,130,175), width=max(1,S(1.6)))
        for k in range(8):
            ph=(t*0.3+k*0.153)%1.0
            a=-math.pi*0.12+k*math.tau/8.0
            px=cx+math.cos(a)*(R+6+math.sin(t*1.3+k)*3); py=cy+math.sin(a)*(R+6)-ph*24
            al=int(225*(1-ph))
            d.ellipse([S(px-1.6-ph),S(py-1.6-ph),S(px+1.6-ph),S(py+1.6-ph)], fill=(255,214,150,al))

def _inst_base(key, hover, playing):
    """器物静态基座缓存（主题, 悬停键, 播放态）；悬停/播放态变化才重建。"""
    ck = (key, hover, bool(playing))
    v = _INST_CACHE.get(ck)
    if v is None:
        v = INST.build_base(key, hover, playing, _INST_SS)
        if len(_INST_CACHE) > 30:
            _INST_CACHE.clear()
        _INST_CACHE[ck] = v
    return v

_PANEL_CACHE = {}
def _panel_static(key, hover, playing, s):
    """静态底：器物 + 按键 + 融合光效，按 780×200 基准绘制并缓存；缩放只在取用时重采样。
    v1.85：art_style 非 classic 时直接用 播放器贴图 的 45 张底图（三键就是原图圆钮，不重画）。"""
    ast = art_style()
    ck = (key, hover, bool(playing), ast)
    v = _ART_CACHE.get(ck)
    if v is None:
        if ART is not None and ART.is_art(ast):
            b = ART.base(ast, key, hover, bool(playing))
            v = b.resize((PW, PH), Image.LANCZOS) if b is not None else Image.new("RGBA", (PW, PH), (10, 24, 46, 1))
        else:
            SS = _INST_SS
            img = Image.new("RGBA", (PW*SS, PH*SS), (10, 24, 46, 1))
            img.alpha_composite(INST.build_base(key, hover, playing, SS), (0, 0))
            v = img.resize((PW, PH), Image.LANCZOS)
        if len(_ART_CACHE) > 24:
            _ART_CACHE.clear()
        _ART_CACHE[ck] = v
    return v

def draw_panel(snap, hover, angle, t):
    """一帧：主题器物（按键已融入器物） + 动态层（弦振/流苏/粒子） + v1.54 音量条/静音键/缩放柄。
    v1.50 起不再绘制两侧音柱。v1.54：静态底按 780×200 缓存；动态层逐帧按 1× 绘制后整体高质量缩放到当前尺寸。"""
    TC = theme_colors(); key = TC["key"]
    s = _cur_scale()
    spec, energy = read_audio()
    playing = (energy >= 0.035)
    hs = bars_from_spectrum(spec, energy)
    # 切歌仪式检测
    ritual = None
    try:
        nm = (snap or {}).get("title") or ""
        ar = (snap or {}).get("artist") or ""
        cur = (nm + "|" + ar) if (nm or ar) else ""
        if cur:
            if _st.get("last_song") and cur != _st.get("last_song"):
                _st["ritual_t"] = t; _st["angle"] = 0.0
            _st["last_song"] = cur
        rt = _st.get("ritual_t")
        if rt is not None and 0.0 <= (t - rt) <= 1.4:
            ritual = (t - rt) / 1.4
    except Exception:
        ritual = None
    frame = _panel_static(key, hover, playing, s).copy()
    if not (ART is not None and ART.is_art(art_style())):
        try:
            INST.draw_motion(frame, 1, key, t, playing, hs, hover)
            INST.draw_show(frame, 1, key, t, playing, hs, hover, ritual)
        except Exception:
            pass
    W, H = cur_w(), cur_h()
    if (W, H) != (PW, PH):
        frame = frame.resize((W, H), Image.LANCZOS)
    draw_overlay(frame, TC)
    return frame

# ================= v1.28 任务栏缩略图控制按钮（ITaskbarList3 ThumbBar：上一首 / 播放暂停 / 下一首） =================
# v1.53：恢复 ThumbBar。真正让 Explorer 在悬停预览时 failfast(0xc000027b, Taskbar.View.dll) 的
# 不是图标（v1.50 手搓 HICON / v1.51 标准 ICO 都一样崩），而是 _THUMBBUTTON 结构体字段顺序写错：
# Win32 定义是 dwMask, iId, iBitmap, hIcon, szTip[260], dwFlags；旧代码把 dwFlags 放在 iId 后面，
# 结果 iId/iBitmap 全部错位、dwFlags 落到数组末尾之外（越界读垃圾），Explorer 的 XAML 任务栏
# 解析该结构时直接 failfast。现按微软 shobjidl_core.h 的布局重写，并恢复悬停预览按钮。
# v1.84：任务栏入口改为「控制台主窗口」（控制台窗口.py 挂缩略图三按钮）；播放器窗口改
# WS_EX_TOOLWINDOW 退出任务栏 / Alt+Tab，本文件的 ThumbBar 随之停用。
# 设 SEAWAVE_TASKENTRY=player 可回到 v1.83 行为（器物小窗当任务栏入口 + 自己挂缩略图按钮）。
_TASK_ENTRY = (os.environ.get("SEAWAVE_TASKENTRY") or "console").strip().lower()
_TB_ENABLE = (_TASK_ENTRY == "player")
ole32 = ctypes.WinDLL("ole32")
WM_COMMAND = 0x0111
WS_EX_APPWINDOW = 0x00040000
_THBN_CLICKED = 0x1800
_WM_TASKBARBUTTONCREATED = user32.RegisterWindowMessageW("TaskbarButtonCreated")
user32.RegisterWindowMessageW.argtypes = [w.LPCWSTR]; user32.RegisterWindowMessageW.restype = w.UINT

class _GUID(ctypes.Structure):
    _fields_ = [("Data1", w.DWORD), ("Data2", w.WORD), ("Data3", w.WORD), ("Data4", ctypes.c_ubyte * 8)]
def _mk_guid(sx):
    import uuid
    u = uuid.UUID(sx); g = _GUID()
    g.Data1 = u.time_low; g.Data2 = u.time_mid; g.Data3 = u.time_hi_version
    for i, b in enumerate(u.bytes[8:]): g.Data4[i] = b
    return g
_CLSID_TaskbarList = _mk_guid("56FDF344-FD6D-11d0-958A-006097C9A090")
_IID_ITaskbarList3 = _mk_guid("EA1AFB91-9E28-4B86-90E9-9E9F8A5EEFAF")

class _THUMBBUTTON(ctypes.Structure):
    # shobjidl_core.h: DWORD dwMask; UINT iId; UINT iBitmap; HICON hIcon; WCHAR szTip[260]; UINT dwFlags;
    # （v1.53 修正：字段顺序必须与 Win32 完全一致，否则 Explorer 读到错位的 iId/dwFlags 会崩溃）
    _fields_ = [("dwMask", w.DWORD), ("iId", w.UINT), ("iBitmap", w.UINT),
                ("hIcon", w.HICON), ("szTip", w.WCHAR * 260), ("dwFlags", w.UINT)]
class _ICONINFO(ctypes.Structure):
    _fields_ = [("fIcon", w.BOOL), ("xHotspot", w.DWORD), ("yHotspot", w.DWORD),
                ("hbmMask", w.HBITMAP), ("hbmColor", w.HBITMAP)]
user32.CreateIconIndirect.argtypes = [ctypes.POINTER(_ICONINFO)]; user32.CreateIconIndirect.restype = w.HICON
user32.LoadImageW.argtypes = [w.HINSTANCE, w.LPCWSTR, w.UINT, ctypes.c_int, ctypes.c_int, w.UINT]; user32.LoadImageW.restype = w.HICON
ole32.CoInitialize.argtypes = [ctypes.c_void_p]; ole32.CoInitialize.restype = ctypes.c_long
ole32.CoCreateInstance.argtypes = [ctypes.POINTER(_GUID), ctypes.c_void_p, w.DWORD, ctypes.POINTER(_GUID), ctypes.POINTER(ctypes.c_void_p)]
ole32.CoCreateInstance.restype = ctypes.c_long
gdi32.CreateCompatibleDC.argtypes = [w.HDC]; gdi32.CreateCompatibleDC.restype = w.HDC
gdi32.CreateDIBSection.argtypes = [w.HDC, ctypes.c_void_p, w.UINT, ctypes.POINTER(ctypes.c_void_p), w.HANDLE, w.DWORD]; gdi32.CreateDIBSection.restype = w.HBITMAP
gdi32.CreateBitmap.argtypes = [ctypes.c_int, ctypes.c_int, w.UINT, w.UINT, ctypes.c_void_p]; gdi32.CreateBitmap.restype = w.HBITMAP
gdi32.DeleteObject.argtypes = [w.HGDIOBJ]; gdi32.DeleteObject.restype = w.BOOL
gdi32.DeleteDC.argtypes = [w.HDC]; gdi32.DeleteDC.restype = w.BOOL

def _tb_icon_color():
    """v1.53：任务栏缩略图按钮图标颜色跟随系统浅色/深色主题。
    旧版写死纯白，在浅色主题（本机 AppsUseLightTheme=1）的白色预览卡上完全看不见，
    看起来就是三个空白方块。浅色用深墨色，深色用白色。"""
    light = True
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize") as k:
            light = bool(winreg.QueryValueEx(k, "AppsUseLightTheme")[0])
    except Exception:
        light = True
    return (28, 38, 52, 255) if light else (255, 255, 255, 255)

def _tb_icon_img(kind, sz=32):
    S = sz * 4
    im = Image.new("RGBA", (S, S), (0, 0, 0, 0)); d = ImageDraw.Draw(im)
    Wc = _tb_icon_color()
    if kind == "prev":
        d.rounded_rectangle([0.14*S, 0.22*S, 0.25*S, 0.78*S], radius=0.05*S, fill=Wc)
        d.polygon([(0.88*S, 0.22*S), (0.88*S, 0.78*S), (0.36*S, 0.50*S)], fill=Wc)
    elif kind == "next":
        d.rounded_rectangle([0.75*S, 0.22*S, 0.86*S, 0.78*S], radius=0.05*S, fill=Wc)
        d.polygon([(0.12*S, 0.22*S), (0.12*S, 0.78*S), (0.64*S, 0.50*S)], fill=Wc)
    elif kind == "play":
        d.polygon([(0.30*S, 0.18*S), (0.30*S, 0.82*S), (0.84*S, 0.50*S)], fill=Wc)
    else:
        d.rounded_rectangle([0.27*S, 0.20*S, 0.43*S, 0.80*S], radius=0.06*S, fill=Wc)
        d.rounded_rectangle([0.57*S, 0.20*S, 0.73*S, 0.80*S], radius=0.06*S, fill=Wc)
    return im.resize((sz, sz), Image.Resampling.LANCZOS)

def _hicon_from_img(im):
    im = im.convert("RGBA"); w_, h_ = im.size
    arr = np.asarray(im, dtype=np.float32)
    a = arr[:, :, 3] / 255.0
    bgra = np.zeros((h_, w_, 4), dtype=np.uint8)
    bgra[:, :, 0] = np.clip(arr[:, :, 2] * a, 0, 255).astype(np.uint8)
    bgra[:, :, 1] = np.clip(arr[:, :, 1] * a, 0, 255).astype(np.uint8)
    bgra[:, :, 2] = np.clip(arr[:, :, 0] * a, 0, 255).astype(np.uint8)
    bgra[:, :, 3] = arr[:, :, 3].astype(np.uint8)
    hdc = gdi32.CreateCompatibleDC(None)
    bmi = BITMAPINFO()
    bmi.bmiHeader.biSize = ctypes.sizeof(BITMAPINFOHEADER)
    bmi.bmiHeader.biWidth = w_; bmi.bmiHeader.biHeight = -h_
    bmi.bmiHeader.biPlanes = 1; bmi.bmiHeader.biBitCount = 32; bmi.bmiHeader.biCompression = 0
    bits = ctypes.c_void_p()
    hbm = gdi32.CreateDIBSection(hdc, ctypes.byref(bmi), 0, ctypes.byref(bits), None, 0)
    if not hbm: return None
    ctypes.memmove(bits, bgra.ctypes.data, bgra.nbytes)
    hmsk = gdi32.CreateBitmap(w_, h_, 1, 1, None)
    ii = _ICONINFO(True, 0, 0, hmsk, hbm)
    hicon = user32.CreateIconIndirect(ctypes.byref(ii))
    gdi32.DeleteObject(hbm)
    if hmsk: gdi32.DeleteObject(hmsk)
    gdi32.DeleteDC(hdc)
    return hicon

def _com_vt(p, idx, restype, argtypes):
    vt = ctypes.cast(p, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
    return ctypes.WINFUNCTYPE(restype, ctypes.c_void_p, *argtypes)(vt[idx])

_TB = {"obj": None, "icons": {}, "added": False, "playing": None, "pending": 0.0}
def _tb_obj():
    if _TB["obj"] is not None: return _TB["obj"]
    try:
        ole32.CoInitialize(None)
        p = ctypes.c_void_p()
        hr = ole32.CoCreateInstance(ctypes.byref(_CLSID_TaskbarList), None, 1, ctypes.byref(_IID_ITaskbarList3), ctypes.byref(p))
        if hr != 0 or not p.value: return None
        _com_vt(p, 3, ctypes.c_long, [])(p)   # ITaskbarList::HrInit
        _TB["obj"] = p
    except Exception:
        _TB["obj"] = None
    return _TB["obj"]

def _tb_icons():
    """v1.51：按钮图标改为写标准 ICO 文件再用 LoadImageW 由系统解码加载。
    旧实现用 CreateIconIndirect + CreateBitmap(未初始化掩码) 手搓 HICON，
    悬停预览时 Win11 任务栏 Taskbar.View.dll 渲染该图标会崩（Explorer 反复
    重启、缩略图按钮丢失、开始菜单图标错乱）。"""
    if not _TB["icons"]:
        idir = os.path.join(BASE, "_tb_icons")
        try: os.makedirs(idir, exist_ok=True)
        except Exception: pass
        for k in ("prev", "play", "pause", "next"):
            _TB["icons"][k] = None
            try:
                p = os.path.join(idir, "tb_%s.ico" % k)
                _tb_icon_img(k, 32).save(p, format="ICO", sizes=[(32, 32)])
                h = user32.LoadImageW(None, p, 1, 32, 32, 0x00000010)  # IMAGE_ICON, LR_LOADFROMFILE
                if h: _TB["icons"][k] = h
            except Exception:
                pass
    return _TB["icons"]

def _tb_make_buttons(playing):
    ic = _tb_icons()
    specs = [(1, "prev", "上一首"), (2, "pause" if playing else "play", "暂停" if playing else "播放"), (3, "next", "下一首")]
    arr = (_THUMBBUTTON * len(specs))()
    for i, (bid, kind, tip) in enumerate(specs):
        arr[i].dwMask = 0x2 | 0x4 | 0x8      # THB_ICON | THB_TOOLTIP | THB_FLAGS
        arr[i].dwFlags = 0                    # THBF_ENABLED
        arr[i].iId = bid
        arr[i].hIcon = ic.get(kind)
        arr[i].szTip = tip
    return arr

def _tb_add():
    if not _TB_ENABLE: return False   # v1.52：默认禁用，避免 Explorer 崩溃
    tb = _tb_obj(); hwnd = _st.get("hwnd")
    if not tb or not hwnd: return False
    if _TB.get("added"): return True
    try:
        arr = _tb_make_buttons(bool(_st.get("playing")))
        hr = _com_vt(tb, 15, ctypes.c_long, [w.HWND, w.UINT, ctypes.c_void_p])(tb, hwnd, 3, ctypes.cast(arr, ctypes.c_void_p))
        _TB["added"] = (hr == 0); _TB["playing"] = bool(_st.get("playing")); _TB["pending"] = 0.0
        try:
            ic = _tb_icons()
            with open(os.path.join(BASE, "_tb_state.txt"), "a", encoding="utf-8") as _f:
                _f.write("add hr=%s added=%s playing=%s icons=%s t=%.3f\n" % (
                    hr, _TB["added"], _TB["playing"],
                    "".join(k[0] if ic.get(k) else "-" for k in ("prev", "play", "pause", "next")), time.time()))
        except Exception: pass
        return _TB["added"]
    except Exception:
        return False

def _tb_update(playing):
    if not _TB_ENABLE: return         # v1.52：默认禁用，避免 Explorer 崩溃
    tb = _tb_obj(); hwnd = _st.get("hwnd")
    if not tb or not hwnd: return
    if not _TB["added"]:
        return   # 等 TaskbarButtonCreated 后的延迟注册（见 WM_TIMER）
    if _TB["playing"] == bool(playing): return
    try:
        arr = _tb_make_buttons(bool(playing))
        hr = _com_vt(tb, 16, ctypes.c_long, [w.HWND, w.UINT, ctypes.c_void_p])(tb, hwnd, 3, ctypes.cast(arr, ctypes.c_void_p))
        if hr == 0: _TB["playing"] = bool(playing)
    except Exception:
        pass

# ================= 主程序 =================
_st = {"hwnd":None,"hdc":None,"bits":None,"hover":None,"running":True,"angle":0.0,"drag":None,"playing":False,
       "scale":SCALE_DEFAULT,"vol":0.5,"muted":False,"hud":"","hud_t":0.0,"svol":None,"drag_kind":None}
# 控制台退出指令（独立文件，避免与歌词指令冲突）
_PLAYER_CONTROL = os.path.join(BASE, "_player_control.json")
_player_seq = 0
def poll_player_control():
    global _player_seq
    try:
        with open(_PLAYER_CONTROL,"r",encoding="utf-8") as f: d=json.load(f)
    except Exception:
        return
    seq=int(d.get("seq",0)); cmd=str(d.get("cmd",""))
    if seq<=_player_seq: return
    _player_seq=seq
    if cmd=="hide" and _st.get("hwnd"):
        user32.ShowWindow(_st["hwnd"],0)
    elif cmd=="show" and _st.get("hwnd"):
        user32.ShowWindow(_st["hwnd"],5)
    elif cmd=="quit":
        user32.PostQuitMessage(0)
    elif cmd in ("toggle","next","prev"):
        # 控制台顶部播放条 / 控制面板的播放控制，转给 SMTC 命令队列执行
        try: _cmd_q.put(cmd)
        except Exception: pass
_PUSH_BUF = None
PX = PY = 0
SW = SH = 0

def clamp_pos(x, y):
    return max(0, min(int(x), max(0, SW-cur_w()-6))), max(0, min(int(y), max(0, SH-cur_h()-6)))

def load_pos():
    """v1.54：读取位置+大小。旧版只有 {x,y,w:780}；若 w 不是 780（v1.09 的 694）仍按中心平移。返回 (x,y,scale)。"""
    try:
        with open(POS_FILE, "r", encoding="utf-8") as f:
            d = json.load(f)
        x, y = d["x"], d["y"]
        old_w = int(d.get("w", 780) or 780)
        if old_w != BASE_W:
            # v1.09 窗口由 694 加宽到 780：保持旧窗口中心（即歌词中心）不变
            x = int(d["x"] + old_w / 2.0 - BASE_W / 2.0)
        sc = float(d.get("scale", SCALE_DEFAULT) or SCALE_DEFAULT)
        sc = max(SCALE_MIN, min(SCALE_MAX, round(sc * 100.0) / 100.0))
        _st["scale"] = sc
        return clamp_pos(x, y)
    except Exception:
        return None

def save_pos():
    try:
        with open(POS_FILE, "w", encoding="utf-8") as f:
            json.dump({"x": PX, "y": PY, "w": cur_w(), "h": cur_h(), "scale": round(_cur_scale(), 2)}, f)
    except Exception:
        pass

def hit_test(x, y):
    """返回窗口内坐标 x,y 命中的控件名：prev/play/next/vol/mute/handle，或 None（空白处=拖动）。"""
    if _handle_hit(x, y): return "handle"
    if _slider_rect_hit(x, y): return "vol"
    if _mute_hit(x, y): return "mute"
    key = theme_colors()["key"]
    ast = art_style()
    if ART is not None and ART.is_art(ast):
        geo = ART.ctrls(ast, key)
    else:
        geo = INST.CTRLS.get(key) or INST.CTRLS["ink"]
    s = _cur_scale()
    for k in ("play", "prev", "next"):
        cx, cy, _r, hr = geo[k]
        if ((x / s) - cx) ** 2 + ((y / s) - cy) ** 2 <= (hr + 2) ** 2:
            return k
    return None

def push_layer(img):
    global _PUSH_BUF
    W, H = cur_w(), cur_h()
    if img.size != (W, H):
        img = img.resize((W, H), Image.LANCZOS)
    arr=np.asarray(img); a=arr[:,:,3]
    buf=_st.get("_push_buf")
    if buf is None or buf.shape != (H,W,4):
        buf=np.empty((H,W,4),dtype=np.uint8); _st["_push_buf"]=buf
    out=buf; t=np.empty((H,W),dtype=np.uint16)
    np.multiply(arr[:,:,2],a,out=t,dtype=np.uint16); np.floor_divide(t,255,out=t); out[:,:,0]=t
    np.multiply(arr[:,:,1],a,out=t,dtype=np.uint16); np.floor_divide(t,255,out=t); out[:,:,1]=t
    np.multiply(arr[:,:,0],a,out=t,dtype=np.uint16); np.floor_divide(t,255,out=t); out[:,:,2]=t
    out[:,:,3]=a
    ctypes.memmove(_st["bits"],out.ctypes.data,W*H*4)
    pt=POINT(PX,PY); sz=SIZE(W,H); src=POINT(0,0)
    blend=BLENDFUNCTION(AC_SRC_OVER,0,255,AC_SRC_ALPHA)
    user32.UpdateLayeredWindow(_st["hwnd"],0,ctypes.byref(pt),ctypes.byref(sz),
                               _st["hdc"],ctypes.byref(src),0,ctypes.byref(blend),ULW_ALPHA)

_PLAYER_WNDPROC=None
def wnd_proc(hwnd,msg,wparam,lparam):
    global PX,PY
    if msg==_WM_TASKBARBUTTONCREATED:
        if not _TB_ENABLE: return 0   # v1.52：默认禁用 ThumbBar
        # v1.51：Explorer 重启后任务栏 XAML 还没稳定，立刻 AddButtons 容易丢按钮/引发崩溃；
        # 交给 WM_TIMER 延迟 0.35s 再注册。
        _TB["added"]=False; _TB["pending"]=time.monotonic()
        return 0
    if msg==WM_COMMAND:
        wl=wparam & 0xFFFF; wh=(wparam>>16) & 0xFFFF
        if wh==_THBN_CLICKED and wl in (1,2,3):
            try: _cmd_q.put({1:"prev",2:"toggle",3:"next"}[wl])
            except Exception: pass
            return 0
    if msg==WM_TIMER:
        # 控制台指令：约每 10 帧(0.33s)检查一次
        _st["_poll_tick"]=_st.get("_poll_tick",0)+1
        if _st["_poll_tick"]>=10:
            _st["_poll_tick"]=0
            try: poll_player_control()
            except Exception: pass
        # 拖拽：完全基于轮询鼠标屏幕坐标+左键状态，绕开窗口消息派发问题
        cp=w.POINT(); user32.GetCursorPos(ctypes.byref(cp))
        ldown = (user32.GetAsyncKeyState(0x01) & 0x8000) != 0
        ctrl_down = (user32.GetAsyncKeyState(0x11) & 0x8000) != 0
        inwin = (PX<=cp.x<=PX+cur_w() and PY<=cp.y<=PY+cur_h())
        # v1.54：每帧刷新系统音量（用户在系统里改音量，滑条也跟着动）
        try:
            _st["svol"]=vol_read()
        except Exception:
            pass
        if ldown and not _st.get("prev_ldown", False):   # 左键刚按下（上升沿）
            if inwin:
                lx,ly = cp.x-PX, cp.y-PY
                bh = hit_test(lx,ly)
                if bh in ("play","prev","next"):     # 按在器物按键上：触发命令
                    _cmd_q.put("toggle" if bh=="play" else ("prev" if bh=="prev" else "next"))
                elif bh=="mute":
                    vol_toggle_mute()
                elif bh=="vol":
                    # 点在音量条上：立即跳到该位置并进入连续拖动
                    v0 = _vol_from_xy(lx, ly)
                    _st["drag_kind"]="vol"; _st["drag_vol_base"]=v0
                    _st["svol"]=(v0, bool(_st.get("muted", False)))
                    vol_write(v0)
                    _hud_flash("音量 %d%%" % int(round(v0*100)), 0.9)
                elif bh=="handle":
                    # 右下角手柄：以左上角为锚点缩放，最小 55% 最大 160%
                    _st["drag_kind"]="scale"; _st["drag_scale"]=(cp.x, cp.y, _cur_scale())
                else:                        # 按在非控件区：开始拖位置
                    _st["drag"]=(cp.x,cp.y,PX,PY)
        _st["prev_ldown"] = ldown
        if _st["drag_kind"]=="vol":
            if ldown and inwin:
                v = _vol_from_xy(cp.x-PX, cp.y-PY)
                if abs(v-float(_st.get("_last_vol_w",-1)))>0.004:
                    _st["_last_vol_w"]=v
                    vol_write(v)
                    _hud_flash("音量 %d%%" % int(round(v*100)), 0.9)
            if not ldown:
                _st["drag_kind"]=None; _st["_last_vol_w"]=-1; vol_read()
        if _st["drag_kind"]=="scale":
            if ldown:
                sx0,sy0,ss0=_st["drag_scale"]
                # 横向/纵向拖动都换算成比例（取两者中变化更大的方向）
                dx=(cp.x-sx0)/float(max(1,BASE_W)); dy=(cp.y-sy0)/float(max(1,BASE_H))
                ds = dx if abs(dx)>=abs(dy) else dy
                ns = max(SCALE_MIN, min(SCALE_MAX, round((ss0+ds)*100.0)/100.0))
                if abs(ns-_cur_scale())>=0.005:
                    apply_scale(ns, anchor="topleft")
                    _st["hud"]="播放器大小 %d%%" % int(round(_cur_scale()*100)); _st["hud_t"]=time.monotonic()+1.0
            else:
                _st["drag_kind"]=None; save_pos()
        if _st["drag"]:
            x0,y0,px0,py0=_st["drag"]
            nx,ny=clamp_pos(px0+(cp.x-x0), py0+(cp.y-y0))
            if nx!=PX or ny!=PY:
                PX,PY=nx,ny
                user32.SetWindowPos(hwnd,0,PX,PY,cur_w(),cur_h(),SWP_NOSIZE|SWP_NOZORDER|SWP_NOACTIVATE)
        if not ldown and _st["drag"]:
            _st["drag"]=None; save_pos()
        ncx,ncy=clamp_pos(PX,PY)
        if ncx!=PX or ncy!=PY:
            PX,PY=ncx,ncy
            user32.SetWindowPos(hwnd,0,PX,PY,cur_w(),cur_h(),SWP_NOSIZE|SWP_NOZORDER|SWP_NOACTIVATE)
        snap=read_snap()
        _,energy=read_audio()
        _st["playing"]=(energy>=0.035)   # v1.53：有声音=在播放（阈值提到 0.035，避开环回底噪）
        if _st["playing"]:
            _st["angle"]=(_st["angle"]+3.0)%360   # 播放时旋转
        if _TB.get("pending") and not _TB["added"] and time.monotonic()-_TB["pending"]>=0.35:
            try: _tb_add()
            except Exception: pass
        try: _tb_update(_st["playing"])
        except Exception: pass
        push_layer(draw_panel(snap,_st["hover"],_st["angle"],time.monotonic()))
        return 0
    if msg==WM_MOUSEMOVE:
        if _st["drag"] or _st.get("drag_kind"):
            return 0   # 拖拽由 timer 轮询屏幕坐标处理
        x=lparam&0xFFFF; y=(lparam>>16)&0xFFFF
        h=hit_test(x,y)
        # v1.54：器物悬停键仍交给器物做高亮；音量/手柄单独处理光标
        if h in ("vol","mute","handle"):
            _st["hover"]=None
            user32.SetCursor(_HAND_CURSOR)
        elif h!=_st["hover"]:
            _st["hover"]=h
            user32.SetCursor(_HAND_CURSOR if h else _ARROW_CURSOR)
        return 0
    if msg==WM_MOUSEWHEEL:
        # v1.54：鼠标在播放器上滚轮 = 调系统音量（每格 ±5%）；按住 Ctrl 滚 = 整体调大小（每格 ±8%）
        try:
            wd = (wparam >> 16) & 0xFFFF
            if wd & 0x8000: wd -= 0x10000
            px = lparam & 0xFFFF; py = (lparam >> 16) & 0xFFFF
            if px & 0x8000: px -= 0x10000
            if py & 0x8000: py -= 0x10000
            inwin = (PX <= px <= PX + cur_w() and PY <= py <= PY + cur_h())
            if inwin and wd != 0:
                notches = int(wd / 120.0) if abs(wd) >= 120 else (1 if wd > 0 else -1)
                if user32.GetAsyncKeyState(0x11) & 0x8000:
                    apply_scale(_cur_scale() + notches * SCALE_STEP, anchor="center")
                else:
                    vol_step(notches * VOL_STEP)
        except Exception:
            pass
        return 0
    if msg==WM_LBUTTONDOWN:
        # 按钮点击也用轮询兜底：这里若收到就处理，收不到则由 timer 的 btn 检测补上
        return 0
    if msg==WM_LBUTTONUP:
        return 0
    if msg==WM_HOTKEY:
        hid = wparam & 0xFFFF
        if hid == 1:
            save_pos(); _st["running"]=False; user32.DestroyWindow(hwnd); return 0
        if hid in (2,3,4):
            # v1.52：替代被撤销的任务栏缩略图按钮
            try: _cmd_q.put({2:"prev", 3:"next", 4:"toggle"}[hid])
            except Exception: pass
            return 0
        if hid==5: vol_step(VOL_STEP); return 0            # Ctrl+Alt+↑ 音量+
        if hid==6: vol_step(-VOL_STEP); return 0           # Ctrl+Alt+↓ 音量-
        if hid==7: vol_toggle_mute(); return 0             # Ctrl+Alt+M 静音
        if hid==8: apply_scale(_cur_scale()+SCALE_STEP, "center"); return 0   # Ctrl+Alt+= 放大
        if hid==9: apply_scale(_cur_scale()-SCALE_STEP, "center"); return 0   # Ctrl+Alt+- 缩小
        if hid==10: apply_scale(SCALE_DEFAULT, "center"); return 0            # Ctrl+Alt+0 还原 100%
        return 0
    if msg==WM_DESTROY:
        _st["running"]=False; return 0
    return user32.DefWindowProcW(hwnd,msg,wparam,lparam)

def main():
    global _PLAYER_WNDPROC,PX,PY,SW,SH
    # DPI 感知：统一用物理像素坐标，鼠标命中/拖拽才准确
    try: ctypes.windll.user32.SetProcessDPIAware()
    except Exception: pass
    # v1.53：给播放器一个固定 AppUserModelID，任务栏不再用 Explorer 自动生成的旧 AppID
    # （之前自动生成的条目会显示成旧版本名「波浪歌词 v1.04」）。显式 AppID 后悬停/点击都归到同一个入口。
    try:
        _sh = ctypes.windll.shell32
        _sh.SetCurrentProcessExplicitAppUserModelID.argtypes = [w.LPCWSTR]
        _sh.SetCurrentProcessExplicitAppUserModelID.restype = ctypes.c_long
        _sh.SetCurrentProcessExplicitAppUserModelID("SeaWaveLyrics.Desktop")
    except Exception: pass
    start_smtc()
    start_audio()
    SW=user32.GetSystemMetrics(0); SH=user32.GetSystemMetrics(1)
    saved=load_pos()
    if saved:
        PX,PY=saved
        save_pos()   # v1.09：写回窗口宽度 w，旧 694 宽位置只平移一次
    else:
        # 默认放在歌词正下方（物理坐标：歌词占 y≈111~826，中心 x≈797；新窗宽 780 → 左缘 407）
        PX,PY=clamp_pos(407, 880)
        save_pos()
    hinst=ctypes.cast(ctypes.windll.kernel32.GetModuleHandleW(None),w.HINSTANCE)

    wc=WNDCLASSW(); _PLAYER_WNDPROC=WNDPROC(wnd_proc)
    wc.lpfnWndProc=_PLAYER_WNDPROC; wc.hInstance=hinst
    wc.hCursor=_ARROW_CURSOR; wc.lpszClassName="WaveMusicPlayerClass"
    try:
        _ico=os.path.join(BASE,"app_icon.ico")
        if os.path.exists(_ico):
            wc.hIcon=user32.LoadImageW(None,_ico,1,32,32,0x00000010)
            wc.hIconSm=user32.LoadImageW(None,_ico,1,16,16,0x00000010)
    except Exception: pass
    if not user32.RegisterClassW(ctypes.byref(wc)):
        if ctypes.get_last_error()!=1410:
            print("RegisterClass failed",ctypes.get_last_error()); return

    W0, H0 = cur_w(), cur_h()
    # v1.84：默认（console）用 WS_EX_TOOLWINDOW —— 器物小窗不占任务栏 / Alt+Tab（像桌面歌词层一样是桌面挂件）；
    #        player 模式沿用 v1.83 的 WS_EX_APPWINDOW（器物小窗当任务栏入口）。
    _wex = WS_EX_LAYERED | (WS_EX_APPWINDOW if _TASK_ENTRY == "player" else WS_EX_TOOLWINDOW)
    hwnd=user32.CreateWindowExW(_wex,
        "WaveMusicPlayerClass","浪里个浪歌词 · 播放器",WS_POPUP,PX,PY,W0,H0,0,0,hinst,None)
    if not hwnd:
        print("CreateWindow failed",ctypes.get_last_error()); return
    # 放到普通窗口层顶部（HWND_TOP，非 TOPMOST）：高于桌面图标层 FolderView，
    # 能收到鼠标拖拽；但不置顶，其他程序窗口打开时仍会盖住它，不遮挡程序。
    user32.SetWindowPos(hwnd,0,PX,PY,W0,H0,0x0010)
    user32.ShowWindow(hwnd,SW_SHOWNA)
    user32.RegisterHotKey(hwnd,1,MOD_CONTROL|MOD_SHIFT,VK_P)
    # v1.52：全局热键替代任务栏缩略图按钮（Ctrl+Shift+← 上一首 / → 下一首 / 空格 播放暂停）
    user32.RegisterHotKey(hwnd,2,MOD_CONTROL|MOD_SHIFT,VK_LEFT)
    user32.RegisterHotKey(hwnd,3,MOD_CONTROL|MOD_SHIFT,VK_RIGHT)
    user32.RegisterHotKey(hwnd,4,MOD_CONTROL|MOD_SHIFT,VK_SPACE)
    # v1.54：音量/大小快捷键（Ctrl+Alt+↑/↓ 音量，Ctrl+Alt+M 静音，Ctrl+Alt+= / - / 0 大小、放大、缩小、还原）
    MOD_CALTMENU = 0x0001
    for _hid,_vk in ((5,0x26),(6,0x28),(7,0x4D),(8,0xBB),(9,0xBD),(10,0x60)):
        try: user32.RegisterHotKey(hwnd,_hid,MOD_CONTROL|MOD_ALT,_vk)
        except Exception: pass
    # v1.54：初始音量读取（音量条显示真实系统音量）
    try: vol_read()
    except Exception: pass

    hdc=gdi32.CreateCompatibleDC(0); bmi=BITMAPINFO()
    bmi.bmiHeader.biSize=ctypes.sizeof(BITMAPINFOHEADER)
    bmi.bmiHeader.biWidth=W0; bmi.bmiHeader.biHeight=-H0
    bmi.bmiHeader.biPlanes=1; bmi.bmiHeader.biBitCount=32; bmi.bmiHeader.biCompression=0
    bits=ctypes.c_void_p()
    hbm=gdi32.CreateDIBSection(hdc,ctypes.byref(bmi),0,ctypes.byref(bits),None,0)
    gdi32.SelectObject(hdc,hbm)
    _st["hwnd"]=hwnd; _st["hdc"]=hdc; _st["bits"]=bits; _st["hbm"]=hbm

    push_layer(draw_panel(read_snap(),None,_st["angle"],time.monotonic()))
    user32.SetTimer(hwnd,1,33,None)   # ~30fps

    msg=w.MSG()
    while _st["running"]:
        r=user32.GetMessageW(ctypes.byref(msg),0,0,0)
        if r<=0: break
        user32.TranslateMessage(ctypes.byref(msg)); user32.DispatchMessageW(ctypes.byref(msg))

if __name__=="__main__":
    main()
