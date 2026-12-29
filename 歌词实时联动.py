# -*- coding: utf-8 -*-
"""
QQ 音乐实时歌词联动壁纸（配合 Wallpaper Engine 纯海浪视频）
=============================================================
- SMTC 读取当前播放歌曲/进度/状态（QQ 音乐）
- QQ 音乐接口拉 LRC 歌词并缓存（按行时间+字数均分定位到每个字）
- 透明分层窗铺在桌面歌词区，鼠标穿透
- 图层：普通窗口(非置顶) —— 被程序盖到只遮重叠部分，其它地方照常显示
- 海浪主导：涌浪周期锁定壁纸视频 5.17s 循环；中浪/涟漪/逐字相位随歌曲密度变化
- 爱心：当前字上方双峰心跳缩放 + 多层渐变 + 辉光 + 星芒
- 设置面板：Ctrl + Shift + S 打开/关闭（字号/位置/行距/行数/字体/配色/特效/提前量）
- 退出：Ctrl + Shift + Q
"""
import asyncio, ctypes, json, math, os, random, re, shutil, subprocess, sys, threading, time, urllib.parse, urllib.request
from datetime import datetime, timezone
from ctypes import wintypes as w
import numpy as np
from PIL import Image, ImageDraw, ImageFont, ImageFilter, ImageChops

BASE_DIR = os.path.dirname(os.path.abspath(__file__))

# 单实例保护：防止桌面图标/开机自启/手动启动叠加出多份透明层
try:
    import single_instance
    _MUTEX_LYRIC = single_instance.acquire("DesktopLyricOverlay_QQMusic")
    if _MUTEX_LYRIC is None:
        sys.exit(0)
except Exception:
    pass  # 保护失效时不影响主程序运行

for _n in ("HICON","HCURSOR","HBRUSH","HGDIOBJ","HBITMAP","HFONT","HRGN","HDC","HINSTANCE","HMENU","HWND"):
    if not hasattr(w, _n): setattr(w, _n, ctypes.c_void_p)
from winrt.windows.media.control import GlobalSystemMediaTransportControlsSessionManager as SMTCManager

TAU = math.pi * 2.0
SEA_LOOP = 124.0 / 24.0   # 壁纸视频循环周期：5.1667s（诗句涌浪与之同频）

# ================= 媒体状态 =================
# 关键：SMTC(WinRT) 读取每次要 1.5~3 秒，绝不能在主线程逐帧调用。
# 用一个常驻后台线程 + 常驻事件循环持续轮询，主线程只读线程安全快照。
_smtc_lock=threading.Lock()
_smtc_snap={"title":"","artist":"","pos":0.0,"end":0.0,"status":0,"wall":0.0,"source":""}

# 支持的播放器：QQ音乐 / 酷狗 / 网易云。ID 大小写不敏感，兼容各版本命名差异。
_PLAYER_IDS = [
    ("QQ音乐",   ("qqmusic",)),
    ("酷狗音乐", ("kugou",)),
    ("网易云音乐", ("cloudmusic", "netease")),
]
def player_of(sid):
    """根据 SMTC 的 source_app_user_model_id 识别播放器名，未识别返回空串。"""
    low = (sid or "").lower()
    for label, keys in _PLAYER_IDS:
        if any(k in low for k in keys):
            return label
    return ""

def _smtc_true_pos(tl, st):
    """v1.40：用 TimelineProperties.last_updated_time 推导"此刻"的真实播放位置。

    实测（QQ 音乐 15:39/15:44 两轮）：复用同一会话对象轮询时 tl.position 长时间冻结
    （整首歌停在 193.13 不动），只有新建 manager 才偶尔刷新一次，而且刷新出来的
    position 对应的是 last_updated_time 那一刻、往往已经滞后 5~10 秒。
    旧版把它当作"当前时刻的位置"来锚定本地时钟 → 歌词整句整句地落后。
    系统给的 last_updated_time 正是 position 的采样时刻：
      播放中：真实位置 = position + (now - last_updated_time)   （实测与新建 manager 一致到 ~10ms）
      暂停时：position 停在上次时间轴刷新值，由调用方沿用暂停瞬间的精确位置（见 _smtc_refine）。
    返回 (pos, raw, age, lut_ts)。
    """
    raw = tl.position.total_seconds() if tl.position else 0.0
    try:
        lut = tl.last_updated_time
        if lut is None: return raw, raw, 0.0, 0.0
        if lut.tzinfo is None: lut = lut.replace(tzinfo=timezone.utc)
        lut_ts = lut.timestamp()
        age = datetime.now(timezone.utc).timestamp() - lut_ts
    except Exception:
        return raw, raw, 0.0, 0.0
    if st == 4 and 0.0 <= age <= 3600.0:
        return raw + age, raw, age, lut_ts
    return raw, raw, age, lut_ts

_SMTC_W = {}   # worker 私有状态：暂停保持 / 恢复外推（见 _smtc_refine）
def _smtc_refine(pb, W):
    """v1.40：修正单次快照里的 pos（见 _smtc_true_pos）。

    - 播放中：直接用 raw + (now - last_updated_time)，与新建 manager 的读数一致；
    - 刚恢复播放：QQ 还没写新时间轴前，raw/lut 仍是暂停前的值，age 会混入暂停时长
      （实测暂停 9s 后恢复，立刻读到 raw+age 比真实位置超前 30s）→ 先按
      "暂停点 + 恢复后经过时间"外推，等 raw/lut 任一刷新（0.7~5s）再切回官方推导；
    - 暂停/停止：raw 停在最后一次时间轴刷新值（实测滞后十来秒），沿用暂停瞬间
      播放中算出的精确位置；若暂停期间拖动进度（raw 变了）则以新 raw 为准。
    """
    now=time.time()
    title=pb.get("title")
    st=int(pb.get("status",0) or 0)
    raw=float(pb.get("raw_pos", pb.get("pos",0.0)) or 0.0)
    lut=float(pb.get("lut",0.0) or 0.0)
    if st==4:
        if W.get("title")!=title:
            W.clear()
            W.update(title=title, hold_pos=float(pb["pos"]), hold_wall=now,
                     raw=raw, lut=lut, was_playing=True, resume_wait=False)
            return pb
        if not W.get("was_playing",False):
            W["resume_wait"]=True; W["resume_wall"]=now
            W["raw0"]=W.get("raw"); W["lut0"]=W.get("lut")
        if W.get("resume_wait"):
            changed=(abs(raw-float(W.get("raw0") or 0.0))>0.05 or
                     (lut>0 and abs(lut-float(W.get("lut0") or 0.0))>0.2))
            if changed:
                W["resume_wait"]=False
            else:
                est=float(W.get("hold_pos",raw))+max(0.0,now-float(W.get("resume_wall",now)))
                endv=float(pb.get("end",0.0) or 0.0)
                if endv>0: est=min(est,max(0.0,endv-0.2))
                pb["pos"]=est
        W["hold_pos"]=float(pb["pos"]); W["hold_wall"]=now
        W["raw"]=raw; W["lut"]=lut; W["was_playing"]=True
        return pb
    # 非播放态
    if title==W.get("title") and W.get("hold_pos") is not None:
        if W.get("was_playing",False):
            pb["pos"]=float(W["hold_pos"])
            W["was_playing"]=False; W["resume_wait"]=False
            W["raw"]=raw; W["lut"]=lut
        elif W.get("raw") is not None and abs(raw-float(W["raw"]))>0.05:
            pb["pos"]=raw; W["hold_pos"]=raw; W["raw"]=raw; W["lut"]=lut
        else:
            pb["pos"]=float(W["hold_pos"])
    else:
        W.clear()
        W.update(title=title, hold_pos=raw, raw=raw, lut=lut, was_playing=False, resume_wait=False)
        pb["pos"]=raw
    return pb

async def _smtc_read(mgr):
    """优先读取三家支持的播放器；若无匹配但有活动会话，兜底接受（兼容未知版本ID）。"""
    fallback = None
    for s in mgr.get_sessions():
        sid = s.source_app_user_model_id or ""
        src = player_of(sid)
        try:
            info = await s.try_get_media_properties_async()
            title = (info.title or "").strip()
        except Exception:
            continue
        if not title:
            continue
        if not src:
            if fallback is None:
                fallback = (s, sid, info, title)
            continue
        tl = s.get_timeline_properties()
        st = int(s.get_playback_info().playback_status)
        pos, raw_pos, age, lut = _smtc_true_pos(tl, st)
        end = tl.end_time.total_seconds() if tl.end_time else 0.0
        return {"title":title, "artist":(info.artist or "").strip(),
                "pos":pos, "raw_pos":raw_pos, "age":age, "lut":lut,
                "end":end, "status":st, "source":src}
    if fallback is not None:
        s, sid, info, title = fallback
        try:
            tl = s.get_timeline_properties()
            st = int(s.get_playback_info().playback_status)
            pos, raw_pos, age, lut = _smtc_true_pos(tl, st)
            return {"title":title, "artist":(info.artist or "").strip(),
                    "pos":pos, "raw_pos":raw_pos, "age":age, "lut":lut,
                    "end":tl.end_time.total_seconds() if tl.end_time else 0.0,
                    "status":st,
                    "source":(sid or "其他播放器").split("\\")[-1][:16]}
        except Exception:
            pass
    return None

def _smtc_worker():
    """常驻后台线程：高频快照 + 后台定期重建 manager。

    v1.29：实测 SMTCManager.request_async() 每次耗时 6~13 秒（COM 激活很慢），
    旧版每轮都重新 request，导致歌词实际上 6~13 秒才拿到一次新进度；
    切歌后 resync 还可能拿到上一首的旧 pos（整首错位）。而拿到 manager 之后
    复用同一 manager 读 session 只要 1~5ms。于是拆成两个协程：
      · refresh：后台不断 request_async() 更新 manager（约每 6~12 秒一次）；
      · poll：每 0.12 秒用当前 manager 读 session/timeline 写快照。
    两协程并发互不阻塞（已实测 request 进行中 poll 仍为 5ms 级）。
    若某版播放器复用 manager 时 timeline 不推进，poll 读到的 pos 会不变，
    refresh 换新 manager 后仍能刷新（最坏退化为旧版节奏，不会更差）。
    """
    loop=asyncio.new_event_loop(); asyncio.set_event_loop(loop)
    async def runner():
        state={"mgr":None}
        async def refresh():
            while True:
                try:
                    m=await SMTCManager.request_async()
                    if m is not None: state["mgr"]=m
                except Exception as ex:
                    _diag("SMTC刷新异常: %r" % (ex,))
                await asyncio.sleep(6.0)
        async def poll():
            last_sig=None
            while True:
                mgr=state.get("mgr")
                if mgr is not None:
                    try:
                        pb=await _smtc_read(mgr)
                        if pb:
                            # v1.40：把 pos 修正为"此刻"的真实播放位置（暂停保持/恢复外推）
                            pb=_smtc_refine(pb,_SMTC_W)
                            # 只有内容真的变了（进度推进/切歌/状态变化）才更新快照并把 wall 记为变化时刻；
                            # 修正后播放中每次轮询 pos 都会前进（~0.12s 一次），本地时钟始终贴着真实位置。
                            sig=(pb.get("title"),round(float(pb.get("pos") or 0.0),2),
                                 round(float(pb.get("end") or 0.0),1),pb.get("status"),pb.get("source"))
                            if sig!=last_sig:
                                last_sig=sig
                                pb["wall"]=time.monotonic()
                                with _smtc_lock: _smtc_snap.update(pb)
                                _sdiag("pos=%.2f raw=%.2f age=%.1f end=%.1f st=%s title=%s" % (
                                       float(pb.get("pos") or 0.0), float(pb.get("raw_pos") or 0.0),
                                       float(pb.get("age") or 0.0), float(pb.get("end") or 0.0),
                                       pb.get("status"), pb.get("title","")))
                    except Exception:
                        pass
                await asyncio.sleep(0.12)
        await asyncio.gather(refresh(),poll())
    try: loop.run_until_complete(runner())
    except Exception: pass
    finally: loop.close()

def start_smtc_thread():
    t=threading.Thread(target=_smtc_worker,daemon=True,name="smtc-reader"); t.start()

_SDIAG_AT=[0.0]
def _sdiag(msg):
    """SMTC 快照变化日志（限频 0.4s），用于验证高频读数是否实时推进。"""
    try:
        now=time.time()
        if now-_SDIAG_AT[0]<0.4: return
        _SDIAG_AT[0]=now
        with open(os.path.join(BASE_DIR,"_smtc_diag.log"),"a",encoding="utf-8") as f:
            f.write("%s %s\n" % (time.strftime("%m-%d %H:%M:%S"), msg))
    except Exception: pass

def get_playback():
    """供诊断/设置用的同步快照读取（不含阻塞）。"""
    with _smtc_lock: return dict(_smtc_snap)

# 读取播放器共享的真实音频能量。SMTC 的播放状态/进度会卡死或误报暂停，
# 而系统扬声器的实际能量才是"音乐是否真的在响"的可靠真相，用它裁决 playing。
_AUDIO_STATE = os.path.join(BASE_DIR, "_audio_state.json")
SYNC_ADVANCE = os.path.join(BASE_DIR, "sync_advance.json")  # 监测守护主动校准指令
_LIVE_HITS = []          # 最近出现有效能量的单调时刻（播放状态去抖用）
_AUDIO_LIVE_TH = 0.035   # v1.53：环回底噪实测 0.006~0.015（暂停时也会偶发 0.14~0.19 的爆音），0.003 的旧阈值把底噪当成了音乐
def audio_is_live():
    """音乐是否真的在响——带 1.8s 粘性，单帧静音不算停。

    v1.53：阈值从 0.003 提到 0.035。实测暂停时环回底噪中位数约 0.011、偶发爆音到 0.19，
    旧阈值 0.003 让 live 几乎恒为 True → playing 恒为 True → 暂停后本地时钟继续推进、歌词还在动。
    并且 refresh_smtc 里 SMTC 明确 PAUSED(5) 时以 SMTC 为准（见该函数），能量只在 SMTC 报播放中时做辅助。
    规则：最近 1.8s 内出现过有效能量 → 判定在播；连续 1.8s 静音才算真停。
    """
    try:
        with open(_AUDIO_STATE, "r", encoding="utf-8") as f:
            d = json.load(f)
        if time.time() - float(d.get("t", 0)) > 1.5:
            return None                       # 播放器没在运行/数据陈旧 → 不参与裁决
        energy = float(d.get("energy", 0))
    except Exception:
        return None
    now = time.monotonic()
    if energy > _AUDIO_LIVE_TH:
        _LIVE_HITS.append(now)
    while _LIVE_HITS and now - _LIVE_HITS[0] > 1.8:
        _LIVE_HITS.pop(0)
    return bool(_LIVE_HITS)

def apply_monitor_advance():
    """消费监测守护的句级微调指令：记录目标误差，交给下一句句首用字速修正。
    不再直接改 pos（句中间跳字观感差），而是句首把误差摊到整句的字速上。"""
    try:
        with open(SYNC_ADVANCE, "r", encoding="utf-8") as f:
            d = json.load(f) or {}
        seq = d.get("seq")
        if seq is None or seq == _st.get("sync_adv_seq"):
            return
        _st["sync_adv_seq"] = seq
        if d.get("trust"):
            _st["phrase_err"] = float(d.get("err", 0.0))  # >0 落后需加快，<0 超前需放慢
    except Exception:
        return

# ================= 歌词获取/解析 =================
UA = {"User-Agent":"Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
      "Referer":"https://y.qq.com/"}
def _get(url):
    return urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=6).read().decode("utf-8","ignore")

def _node_env():
    """v1.42/v1.43：给 node 子进程一份干净的最小环境（白名单）。
    沙箱 IDE / 任务运行器会往环境里注入 NODE_OPTIONS=--require 某 shim、
    ELECTRON_RUN_AS_NODE=1、PYTHONPATH、NODE_EXTRA_CA_CERTS 等变量，
    冻结程序继承后再起 node 会以 rc=5 静默退出或输出为空（实测同一 node 手动跑 rc=0）。
    甚至只删 NODE_* 仍可能失败，所以这里直接按白名单重建（系统目录/临时目录/去掉
    shim 的 PATH），保证安装包在任何宿主里的 QRC 解密都稳定。"""
    keep=("SystemRoot","SYSTEMROOT","windir","WINDIR","TEMP","TMP","USERPROFILE",
          "APPDATA","LOCALAPPDATA","HOMEDRIVE","HOMEPATH","ComSpec","PATHEXT",
          "NUMBER_OF_PROCESSORS","PROCESSOR_ARCHITECTURE","OS")
    e={}
    for k in keep:
        v=os.environ.get(k)
        if v: e[k]=v
    parts=[p for p in os.environ.get("PATH","").split(os.pathsep)
           if p and not any(x in p.lower() for x in ("safe-bin","shim"))]
    sysroot=e.get("SystemRoot","C:\\Windows")
    e["PATH"]=os.pathsep.join(parts) if parts else sysroot+"\\system32"
    return e

def _search_songs(kw):
    """三级搜索（v1.46）：纯 Python vkeys → 旧 QQ 接口 → node 库。
    1.22 以来 node 被放在第一位，但受限/冻结宿主里内置 node.exe 每次都以 rc=5
    静默退出（每次切歌都白等两次子进程 + 刷诊断日志），真正稳定的反而是纯 urllib
    的 vkeys；改为纯 Python 优先、node 只作最后兜底。"""
    # ① vkeys：纯 Python，无子进程；输出转换成旧接口同构
    try:
        u = "https://api.vkeys.cn/v2/music/tencent?word=" + urllib.parse.quote(kw)
        rows = json.loads(_get(u)).get("data") or []
        out = []
        for x in rows:
            mid = x.get("mid") or ""
            if not mid: continue
            iv = x.get("interval") or 0
            if isinstance(iv, str):
                m = re.match(r"(?:(\d+)\s*分)?\s*(\d+)\s*秒", iv)
                sec = (int(m.group(1) or 0) * 60 + int(m.group(2))) if m else 0
            else:
                try: sec = float(iv)
                except Exception: sec = 0
            sing = x.get("singer_list") or []
            names = [s.get("name") for s in sing if isinstance(s, dict) and s.get("name")]
            if not names and x.get("singer"): names = [str(x["singer"])]
            out.append({"songname": x.get("song") or x.get("title") or "",
                        "singer": [{"name": n} for n in names],
                        "interval": sec, "songmid": mid})
        if out: return out
    except Exception:
        pass
    # ② 旧 QQ 搜索接口
    try:
        u = "https://c.y.qq.com/soso/fcgi-bin/search_for_qq_cp?" + urllib.parse.urlencode(
            {"w":kw, "format":"json", "p":1, "n":8})
        lst = json.loads(_get(u)).get("data",{}).get("song",{}).get("list",[])
        if lst: return lst
    except Exception:
        pass
    # ③ node 库（最后兜底）
    try:
        node = find_node()
        r = None
        for _att in range(2):
            r = subprocess.run([node, "search.mjs", kw], cwd=_QRC_DIR, env=_node_env(),
                               stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=7,
                               creationflags=0x08000000)
            if r.returncode == 0: break
            time.sleep(0.25)
        if r is not None and r.returncode == 0:
            d = json.loads(r.stdout.decode("utf-8", "ignore"))
            lst = d.get("data", {}).get("song", {}).get("list", [])
            if lst: return lst
    except Exception:
        pass
    _diag("搜索无结果 kw=%r" % (kw,))
    return []

def norm_song_name(s):
    """歌名归一化：去掉酷狗/网易云/QQ 搜索结果常带的版本与音质后缀，便于跨播放器匹配。
    例：'晴天 (Live)'、'晴天(原唱 周杰伦)'、'晴天 - 周杰伦'、'晴天 (高清臻音)' → '晴天'。"""
    if not s: return ""
    s = str(s).strip().lower()
    # "歌名 - 歌手" 形式：取横杠前
    s = re.split(r"\s*[-\u2013\u2014]\s*", s)[0]
    # 去括号内容（版本/音质/原唱标注），中英文括号都处理
    s = re.sub(r"[（(][^）)]*[）)]", "", s)
    # 去常见噪音词与音质标注
    s = re.sub(r"(live|伴奏|原唱|翻唱|cover|臻音|无损|高品质|dj|remix|现场版| explicit)", "", s)
    # 去标点与多余空白
    s = re.sub(r"[\s\W_]+", "", s)
    return s

def fetch_lyric(title, artist, want_mid=False, want_dur=0.0):
    try:
        # 先用纯歌名搜：结果最全、便于时长消歧。SMTC artist 常错标，
        # 带 artist 搜反而漏掉真正版本；仅当纯歌名无结果时用 title+artist 兜底。
        songs = list(_search_songs(title) or [])
        # v1.49：歌名搜索对冷门/特殊歌名会模糊到无关结果（实测"Hohoho 2006"只搜歌名
        # 返回"东方的斗魂"等，带歌手才命中蛋堡版）→ 把"歌名+歌手"的结果也并入候选池。
        # 纯歌名结果仍保留，SMTC 歌手标错时也不影响。
        if artist:
            try:
                _seen={(x.get("songmid") or "") for x in songs}
                for x in (_search_songs((title+" "+artist).strip()) or []):
                    if (x.get("songmid") or "") not in _seen:
                        songs.append(x)
            except Exception:
                pass
        # 同名歌消歧：SMTC 的 artist 常错标(如"爱情攻略"错标成王力宏)，
        # 单靠歌名+歌手会命中同名但错误的版本。用 SMTC 上报的歌曲总时长做指纹，
        # 在歌名匹配的候选里选时长最接近的一首，远胜过按搜索顺序/错误歌手选。
        if not songs: return ([], "") if want_mid else []
        t0=title.strip().lower()
        n0=norm_song_name(title)   # 归一化目标歌名（兼容酷狗/网易云上报的版本后缀）
        best=None; best_score=-1e9
        for s in songs:
            name=(s.get("songname") or "").strip().lower()
            nn=norm_song_name(name)
            sing=(s.get("singer") or "")
            sing=" ".join(x.get("name","") for x in sing) if isinstance(sing,list) else str(sing)
            # 歌名相关度（主信号）——用归一化名比对，去掉版本/音质后缀干扰
            if n0 and nn:
                name_score=(32 if nn==n0 else (22 if n0 in nn else (14 if nn in n0 else -20)))
            else:
                name_score=(30 if name==t0 else (20 if t0 in name else (10 if name in t0 else -20)))
            # 时长指纹（决定性信号）：差 1 秒扣 8 分。同名歌不同版本名都很像，
            # 只有时长能可靠区分（如"爱情攻略"精确名匹配的是226s粤语版，
            # 但用户实际听的是212s的R&B版——时长差更小才是正解）。
            dur_pen=0.0
            itv=s.get("interval") or 0
            if want_dur>0 and itv:
                dur_pen=min(60.0, abs(float(itv)-want_dur))*8.0
            # 歌手分词匹配：SMTC 的 "王力宏/卢巧音" 与候选 "卢巧音 王力宏" 其实是同一首，
            # 旧的字符串包含判断会因演唱者顺序不同而漏判。按 /、,，空白 切词后取交集。
            def _toks(x): return set(re.split(r"[/、,，\s]+", str(x or "").strip().lower())) - {""}
            artist_bonus=3.0 if (_toks(artist) & _toks(sing)) else 0.0
            score=name_score - dur_pen + artist_bonus
            if score>best_score: best_score=score; best=s
        mid=(best or songs[0]).get("songmid","")
        lu = "https://c.y.qq.com/lyric/fcgi-bin/fcg_query_lyric_new.fcg?" + urllib.parse.urlencode(
            {"songmid":mid, "format":"json", "nobase64":1, "g_tk":5381})
        j = json.loads(_get(lu))
        raw=j.get("lyric","") or ""
        # 提取歌曲元信息（歌名/歌手/作词/作曲/编曲），供主行固定在第4排时前面几行展示
        meta={"title":title,"artist":artist,"songname":"","album":"",
              "作词":"","作曲":"","编曲":""}
        for m in re.finditer(r"\[(ar|ti|al|by):([^\]]*)\]", raw):
            k={"ar":"artist","ti":"songname","al":"album"}.get(m.group(1))
            if k and m.group(2).strip(): meta[k]=m.group(2).strip()
        for line in raw.splitlines():
            m=re.match(r"^\s*\[\d{1,2}:\d{2}[^\]]*\](词|曲|编曲|作词|作曲|制作人|演唱)\s*(?:Lyricist|Composer|Arrangement(?:\s+and\s+Keyboards)?)?\s*[:：]\s*(.+?)\s*$", line, re.I)
            if m:
                key=m.group(1); val=m.group(2).strip()
                if key in ("词","作词"): meta["作词"]=val
                elif key in ("曲","作曲"): meta["作曲"]=val
                elif key=="编曲": meta["编曲"]=val
        with _lock: _meta_cache[title.strip().lower()]=meta
        lines=parse_lrc(raw)
        return (lines, mid) if want_mid else lines
    except Exception as ex:
        _diag("取词异常 %r artist=%r dur=%s: %r" % (title, artist, dur, ex))
        return ([], "") if want_mid else []

# 制作人员/版权行不进歌词。QQ 音乐的 LRC/QRC 把这些行也带上时间戳，
# 且写法五花八门："词 Lyricist：娃娃" / "编曲及键盘 Arrangement and Keyboards：…" /
# "录音室 Recording Studio：…" / "版权声明：…"。旧正则只认"词："这种紧挨冒号的，
# 其余全被当歌词逐字滚动（前 30 秒满屏英文制作名单），这里统一识别。
_CREDIT_CN=("词","曲","编曲","作词","作曲","制作人","制作协力","制作","演唱","原唱",
            "录音","混音","母带","吉他","低音吉他","贝斯","鼓","口琴","键盘","钢琴","弦乐",
            "和声","和声编写","监制","出品","发行","版权","统筹","企划","策划","摄影","设计",
            "文案","美术","工程","后期","OP","SP")
_CREDIT_EN=re.compile(r"(?:Lyricist|Composer|Arrangement|Keyboards?|Producer|Production|"
                      r"Drums?|Bass|Guitars?|Harmonica|Vocal(?:s)?|Recording|Studio|"
                      r"Engineer|Mixing|Mastering|Copyright)", re.I)
def _is_credit_lyric(ly):
    if re.match(r"^[a-zA-Z]+:", ly): return True          # [ar:xxx] 残留 / 英文标签行
    head=re.split(r"[:：]", ly, 1)[0].strip()
    if not head: return True
    # 制作署名两种写法都要拦：带冒号的"词 Lyricist：娃娃"，
    # 和无冒号的"母带后期处理工程 Mastering Engineer by CB"。
    # 前提都是行内确有制作类标记（中文前缀或英文职位词），避免误伤真歌词。
    cn_hit=any(head.startswith(k) for k in _CREDIT_CN)
    en_hit=bool(_CREDIT_EN.search(head))
    if cn_hit or en_hit: return True
    return False

def _ensure_cts(lines):
    """v1.38：给没有逐字时间轴的 LRC 行按字数均分生成 cts。
    LRC 只有整行时间，parse_lrc 原本存 cts=None → 渲染走 fallback 分支，
    hl/c_local/_fill_prog 三者对不上，观感就是"只有第一个字渐变/整字瞬间全红/不流畅"。
    补齐 cts 后 LRC 与 QRC 走同一条逐字渲染路径：每个字都能从左往右渐变、逐字高亮。
    行时长优先用 dur，否则用下一行起点；标点也占时间（与字符数一致，避免 zip 错位）。
    """
    if not lines: return lines
    out=[]
    n=len(lines)
    for i,ln in enumerate(lines):
        try:
            if not isinstance(ln,list) or len(ln)<2: out.append(ln); continue
            if ln[2]:  # 已有 QRC 逐字时间轴，原样保留
                out.append(ln); continue
            t=float(ln[0]); txt=str(ln[1])
            dur=float(ln[3]) if len(ln)>3 and ln[3]>0 else 0.0
            if dur<=0:
                dur=(float(lines[i+1][0])-t) if i+1<n and isinstance(lines[i+1],list) and len(lines[i+1])>=1 else 4.0
            dur=max(0.6,dur)
            chars=[c for c in txt if not c.isspace()]
            if not chars: out.append(ln); continue
            step=dur/max(1,len(chars))
            ncts=[(t+k*step,step) for k in range(len(chars))]
            out.append([t,txt,ncts,dur])
        except Exception:
            out.append(ln)
    return out

def _is_word_char(c):
    """英文单词内的字符：字母/数字/撇号/连字符。连续这些字符视为一个"整词"单元。"""
    return c.isascii() and (c.isalpha() or c.isdigit() or c in "'’-")

def _merge_word_cts(lines):
    """v1.39：把英文字母逐字母拆分的时间轴合并为"整词共享"，中文仍逐字。
    背景：LRC 由 _ensure_cts 按字符均分，英文单词被拆成字母逐个蹦。
    关键：必须按原始文本的"空格"界定词边界——若先把空格去掉，整句会被当成
    一个超长词，整句一起亮（比逐字母更糟）。这里扫描原文 token：
      - 连续 ASCII 字母/数字/撇号/连字符且长度>=2 → 视为一个词，共享首字母 st
        与整词时长（末字母结束 - 首字符起），整词一起从左到右洇红；
      - 中文、单个字母、标点各占原时间，不动；
      - 已是整词共享的 QRC（各字母时间戳相同）判定为幂等，跳过。
    """
    out=[]
    for ln in lines:
        try:
            if not isinstance(ln,list) or len(ln)<3 or not ln[2]:
                out.append(ln); continue
            txt=str(ln[1]); cts=list(ln[2])
            # 按原文空格切 token，并记录每个 token 在非空格字符序列里的起始下标
            tokens=[]; idx=0
            for tok in re.split(r"\s+", txt):
                if not tok: continue
                tokens.append((idx,tok)); idx+=len(tok)
            chars=[c for c in txt if not c.isspace()]
            if len(cts)!=len(chars):
                out.append(ln); continue
            patched=list(cts); changed=False
            for (st_idx,tok) in tokens:
                if len(tok)<2: continue
                if not all(_is_word_char(c) for c in tok): continue
                en_idx=st_idx+len(tok)
                if en_idx>len(cts): continue
                gst=cts[st_idx][0]
                gen=max(cts[k][0]+cts[k][1] for k in range(st_idx,en_idx))
                gdu=max(0.08,gen-gst)
                # 幂等：时间戳已共享则跳过（QRC 整词本就共享）
                if all(abs(cts[k][0]-gst)<1e-6 and abs(cts[k][1]-gdu)<1e-6
                       for k in range(st_idx,en_idx)):
                    continue
                for k in range(st_idx,en_idx):
                    patched[k]=(gst,gdu)
                changed=True
            if changed:
                nl=list(ln); nl[2]=patched
                out.append(nl)
            else:
                out.append(ln)
        except Exception:
            out.append(ln)
    return out

def _cts_line_uniform(cts):
    """单行是否"等步长均分"：把共享同一起点的连续字母（英文整词）合并成一组后，
    各组起点严格等差、且每组字符数×步长 == 该组时长。
    均分 LRC（含英文整词合并后）恒满足；真实 QRC 因长音/停顿/拖腔不满足。"""
    try:
        g={}
        for st,du in cts:
            k=round(float(st),3)
            if k in g:
                if abs(g[k][0]-float(du))>0.005: return False
                g[k][1]+=1
            else:
                g[k]=[float(du),1]
        ks=sorted(g)
        if len(ks)<3: return False
        diffs=[ks[i+1]-ks[i] for i in range(len(ks)-1)]
        step=min(diffs)
        if step<0.05: return False
        # 起点间隔是步长的整数倍（英文整词占 k 个步长）；毫秒取整误差容差 30ms / 25%
        for d in diffs:
            k=round(d/step)
            if k<1 or abs(d-k*step)>max(0.03,step*0.25): return False
        for k in ks:
            du,n=g[k]
            if abs(du-n*step)>max(0.05,step*0.25): return False
        return True
    except Exception:
        return False

def _cts_is_uniform(lines):
    """v1.44：判断歌词逐字时间轴是不是"整句按字数均分"的兜底（而非真实 QRC 逐字）。
    逐行做等步长校验（兼容英文整词共享时间戳），按多数行判定。
    旧版直接比每行时长是否全等，遇到歌词里夹英文词（整词合并导致该行首字时长≠其余）
    就会把整首误判成真实 QRC，从而不再触发补抓（实测《逗阵兄弟》中招）。"""
    try:
        n=0; eq=0
        for ln in (lines or []):
            if not isinstance(ln,list) or len(ln)<3 or not ln[2]: continue
            cts=ln[2]
            if len(cts)<5: continue
            n+=1
            if _cts_line_uniform(cts): eq+=1
        return n>0 and eq>=max(1,(n*3+3)//5)
    except Exception:
        return False

def _qrc_upgrade_async(key, title, artist, dur=0.0):
    """v1.40：缓存里是"按字均分"的 LRC 时，后台补抓 QRC 逐字时间轴并热替换。

    旧逻辑 get_lyric_async 命中缓存就直接 return，早期取词时 QRC 偶发失败（node 超时/
    接口返回空）写进缓存的均分版本会永远留在内存和磁盘里 → 这首歌逐字时间永远对不上。
    现在检测到均分时间轴就按 key 节流（20s）后台重抓：有 mid 直接用，没有就先搜歌拿 mid，
    成功后替换内存缓存并落盘，渲染下一帧立即用上真实逐字时间。"""
    now=time.monotonic()
    with _lock:
        if key in _qrc_busy or key in _qrc_done: return
        if now-_qrc_try.get(key,-1e9)<20.0: return
        _qrc_try[key]=now
        _qrc_busy.add(key)
        mid=_mid_cache.get(key,"")
    def w():
        try:
            m=mid
            if not m:
                lines,m2=fetch_lyric(title,artist,True,dur)
                m=m2 or ""
                if m:
                    with _lock: _mid_cache[key]=m
                if not m:
                    _diag("QRC 逐字补全：未找到 mid key=%r title=%r" % (key,title))
                    return
            qraw=fetch_qrc(m)
            ql=parse_qrc(qraw)
            if ql:
                # 拿到了官方 QRC 就采用并标记该 key 已补全（即使它本身是等间隔的时间戳，
                # 也不再来回重抓——例如用户上传的 karaoke 时间轴）
                with _lock:
                    _cache[key]=ql
                    _cache_dur[key]=float(dur or _cache_dur.get(key,0.0) or 0.0)
                    _mid_cache[key]=m
                    _qrc_done.add(key)
                _save_lyric_cache(key, ql, float(dur or _cache_dur.get(key,0.0) or 0.0), m)
                _diag("QRC 逐字补全成功 key=%r mid=%s lines=%d uniform=%s" % (
                      key,m,len(ql),_cts_is_uniform(ql)))
            else:
                _diag("QRC 逐字补全仍为空 key=%r mid=%s rawlen=%d" % (key,m,len(qraw)))
        except Exception as ex:
            _diag("QRC 逐字补全异常 key=%r: %r" % (key,ex))
        finally:
            with _lock: _qrc_busy.discard(key)
    threading.Thread(target=w,daemon=True,name="qrc-upgrade").start()

def parse_lrc(text):
    out=[]
    for line in (text or "").splitlines():
        m=re.match(r"^\s*\[(\d{1,2}):(\d{2})(?:\.(\d{1,3}))?\](.*)$", line)
        if not m: continue
        t=int(m.group(1))*60+int(m.group(2))+(int(m.group(3))/(10**len(m.group(3))) if m.group(3) else 0)
        ly=m.group(4).strip()
        if not ly: continue
        if _is_credit_lyric(ly): continue
        if re.match(r"^[\s\W_]+$", ly): continue
        if t < 0.2 and re.search(r"\s[-\u2013\u2014]\s", ly): continue   # 开头"歌名 - 歌手"标题行
        out.append([t, ly, None, 0.0])
    return _merge_word_cts(_ensure_cts(sorted(out, key=lambda x:x[0])))

_QRC_DIR=os.path.join(BASE_DIR, "_qrc")
def find_node():
    """安装包内自带 node.exe；找不到再退回 PATH / 常见安装位置。"""
    local = os.path.join(BASE_DIR, "node.exe")
    if os.path.exists(local): return local
    n = shutil.which("node")
    if n: return n
    # 兜底路径按当前用户动态构造，不能写死本机用户名（换电脑就失效）。
    # 正常情况 BASE_DIR/node.exe 已命中，这里只是安装包缺失 node 时的最后退路。
    for p in (os.path.join(os.path.expanduser("~"), ".workbuddy", "binaries", "node",
                           "versions", "22.23.4-6", "node.exe"),
              r"C:\Program Files\nodejs\node.exe"):
        if os.path.exists(p): return p
    return "node"
# ===== v1.45 纯 Python QRC 抓取/解密（不再依赖 node 子进程） =====
# 现场发现：安装后的冻结程序里 node.exe 子进程会以 rc=5 静默退出（无论怎么清环境），
# 导致逐字 QRC 一直抓不到、只能退回按字均分的 LRC。这里直接用 urllib 请求
# musicu.fcg 的 GetPlayLyricInfo，并用下面的定制 3DES + zlib 解密（算法移植自
# lx-music-desktop 的 qrcDecode，为 QRC 专用非标准 DES 变体，不可用标准 DES 代替）。
_QRC_M32=0xFFFFFFFF
_QRC_SBOX=[
 [14,4,13,1,2,15,11,8,3,10,6,12,5,9,0,7,0,15,7,4,14,2,13,1,10,6,12,11,9,5,3,8,4,1,14,8,13,6,2,11,15,12,9,7,3,10,5,0,15,12,8,2,4,9,1,7,5,11,3,14,10,0,6,13],
 [15,1,8,14,6,11,3,4,9,7,2,13,12,0,5,10,3,13,4,7,15,2,8,15,12,0,1,10,6,9,11,5,0,14,7,11,10,4,13,1,5,8,12,6,9,3,2,15,13,8,10,1,3,15,4,2,11,6,7,12,0,5,14,9],
 [10,0,9,14,6,3,15,5,1,13,12,7,11,4,2,8,13,7,0,9,3,4,6,10,2,8,5,14,12,11,15,1,13,6,4,9,8,15,3,0,11,1,2,12,5,10,14,7,1,10,13,0,6,9,8,7,4,15,14,3,11,5,2,12],
 [7,13,14,3,0,6,9,10,1,2,8,5,11,12,4,15,13,8,11,5,6,15,0,3,4,7,2,12,1,10,14,9,10,6,9,0,12,11,7,13,15,1,3,14,5,2,8,4,3,15,0,6,10,10,13,8,9,4,5,11,12,7,2,14],
 [2,12,4,1,7,10,11,6,8,5,3,15,13,0,14,9,14,11,2,12,4,7,13,1,5,0,15,10,3,9,8,6,4,2,1,11,10,13,7,8,15,9,12,5,6,3,0,14,11,8,12,7,1,14,2,13,6,15,0,9,10,4,5,3],
 [12,1,10,15,9,2,6,8,0,13,3,4,14,7,5,11,10,15,4,2,7,12,9,5,6,1,13,14,0,11,3,8,9,14,15,5,2,8,12,3,7,0,4,10,1,13,11,6,4,3,2,12,9,5,15,10,11,14,1,7,6,0,8,13],
 [4,11,2,14,15,0,8,13,3,12,9,7,5,10,6,1,13,0,11,7,4,9,1,10,14,3,5,12,2,15,8,6,1,4,11,13,12,3,7,14,10,15,6,8,0,5,9,2,6,11,13,8,1,4,10,7,9,5,0,15,14,2,3,12],
 [13,2,8,4,6,15,11,1,10,9,3,14,5,0,12,7,1,15,13,8,10,3,7,4,12,5,6,11,0,14,9,2,7,11,4,1,9,12,14,2,0,6,10,13,15,3,5,8,2,1,14,7,4,10,8,13,15,12,9,0,3,5,6,11]]
_QRC_SHIFT=[1,1,2,2,2,2,2,2,1,2,2,2,2,2,2,1]
_QRC_PERM_C=[56,48,40,32,24,16,8,0,57,49,41,33,25,17,9,1,58,50,42,34,26,18,10,2,59,51,43,35]
_QRC_PERM_D=[62,54,46,38,30,22,14,6,61,53,45,37,29,21,13,5,60,52,44,36,28,20,12,4,27,19,11,3]
_QRC_COMPR=[13,16,10,23,0,4,2,27,14,5,20,9,22,18,11,3,25,7,15,6,26,19,12,1,40,51,30,36,46,54,29,39,50,44,32,47,43,48,38,55,33,52,45,41,49,35,28,31]
_QRC_IP0=[(57,31),(49,30),(41,29),(33,28),(25,27),(17,26),(9,25),(1,24),(59,23),(51,22),(43,21),(35,20),(27,19),(19,18),(11,17),(3,16),(61,15),(53,14),(45,13),(37,12),(29,11),(21,10),(13,9),(5,8),(63,7),(55,6),(47,5),(39,4),(31,3),(23,2),(15,1),(7,0)]
_QRC_IP1=[(56,31),(48,30),(40,29),(32,28),(24,27),(16,26),(8,25),(0,24),(58,23),(50,22),(42,21),(34,20),(26,19),(18,18),(10,17),(2,16),(60,15),(52,14),(44,13),(36,12),(28,11),(20,10),(12,9),(4,8),(62,7),(54,6),(46,5),(38,4),(30,3),(22,2),(14,1),(6,0)]
_QRC_BN=lambda a,b,c: ((a[(b//32)*4+3-((b%32)//8)]>>(7-(b%8)))&1)<<c
_QRC_BI=lambda a,b,c: ((a>>(31-b))&1)<<c
_QRC_BL=lambda a,b,c: (((a<<b)&_QRC_M32)&0x80000000)>>c
_QRC_SB=lambda a: (a&32)|((a&31)>>1)|((a&1)<<4)
def _qrc_ip(inp):
    s0=s1=0
    for b,c in _QRC_IP0: s0|=_QRC_BN(inp,b,c)
    for b,c in _QRC_IP1: s1|=_QRC_BN(inp,b,c)
    return s0&_QRC_M32,s1&_QRC_M32
def _qrc_ipinv(s0,s1):
    BI=_QRC_BI; o=[0]*8
    o[3]=(BI(s1,7,7)|BI(s0,7,6)|BI(s1,15,5)|BI(s0,15,4)|BI(s1,23,3)|BI(s0,23,2)|BI(s1,31,1)|BI(s0,31,0))&0xff
    o[2]=(BI(s1,6,7)|BI(s0,6,6)|BI(s1,14,5)|BI(s0,14,4)|BI(s1,22,3)|BI(s0,22,2)|BI(s1,30,1)|BI(s0,30,0))&0xff
    o[1]=(BI(s1,5,7)|BI(s0,5,6)|BI(s1,13,5)|BI(s0,13,4)|BI(s1,21,3)|BI(s0,21,2)|BI(s1,29,1)|BI(s0,29,0))&0xff
    o[0]=(BI(s1,4,7)|BI(s0,4,6)|BI(s1,12,5)|BI(s0,12,4)|BI(s1,20,3)|BI(s0,20,2)|BI(s1,28,1)|BI(s0,28,0))&0xff
    o[7]=(BI(s1,3,7)|BI(s0,3,6)|BI(s1,11,5)|BI(s0,11,4)|BI(s1,19,3)|BI(s0,19,2)|BI(s1,27,1)|BI(s0,27,0))&0xff
    o[6]=(BI(s1,2,7)|BI(s0,2,6)|BI(s1,10,5)|BI(s0,10,4)|BI(s1,18,3)|BI(s0,18,2)|BI(s1,26,1)|BI(s0,26,0))&0xff
    o[5]=(BI(s1,1,7)|BI(s0,1,6)|BI(s1,9,5)|BI(s0,9,4)|BI(s1,17,3)|BI(s0,17,2)|BI(s1,25,1)|BI(s0,25,0))&0xff
    o[4]=(BI(s1,0,7)|BI(s0,0,6)|BI(s1,8,5)|BI(s0,8,4)|BI(s1,16,3)|BI(s0,16,2)|BI(s1,24,1)|BI(s0,24,0))&0xff
    return o
def _qrc_f(state,key):
    M=_QRC_M32; BL=_QRC_BL
    t1=(BL(state,31,0)|((state&0xf0000000)>>1)|BL(state,4,5)|BL(state,3,6)|((state&0x0f000000)>>3)|BL(state,8,11)|BL(state,7,12)|((state&0x00f00000)>>5)|BL(state,12,17)|BL(state,11,18)|((state&0x000f0000)>>7)|BL(state,16,23))&M
    t2=(BL(state,15,0)|((state&0x0000f000)<<15)|BL(state,20,5)|BL(state,19,6)|((state&0x00000f00)<<13)|BL(state,24,11)|BL(state,23,12)|((state&0x000000f0)<<11)|BL(state,28,17)|BL(state,27,18)|((state&0x0000000f)<<9)|BL(state,0,23))&M
    l=[(t1>>24)&255,(t1>>16)&255,(t1>>8)&255,(t2>>24)&255,(t2>>16)&255,(t2>>8)&255]
    for i in range(6): l[i]^=key[i]
    sb=_QRC_SBOX; S=_QRC_SB
    s=((sb[0][S(l[0]>>2)]<<28)|(sb[1][S(((l[0]&3)<<4)|(l[1]>>4))]<<24)|
       (sb[2][S(((l[1]&15)<<2)|(l[2]>>6))]<<20)|(sb[3][S(l[2]&63)]<<16)|
       (sb[4][S(l[3]>>2)]<<12)|(sb[5][S(((l[3]&3)<<4)|(l[4]>>4))]<<8)|
       (sb[6][S(((l[4]&15)<<2)|(l[5]>>6))]<<4)|sb[7][S(l[5]&63)])&M
    return (BL(s,15,0)|BL(s,6,1)|BL(s,19,2)|BL(s,20,3)|BL(s,28,4)|BL(s,11,5)|BL(s,27,6)|BL(s,16,7)|
            BL(s,0,8)|BL(s,14,9)|BL(s,22,10)|BL(s,25,11)|BL(s,4,12)|BL(s,17,13)|BL(s,30,14)|BL(s,9,15)|
            BL(s,1,16)|BL(s,7,17)|BL(s,23,18)|BL(s,13,19)|BL(s,31,20)|BL(s,26,21)|BL(s,2,22)|BL(s,8,23)|
            BL(s,18,24)|BL(s,12,25)|BL(s,29,26)|BL(s,5,27)|BL(s,21,28)|BL(s,10,29)|BL(s,3,30)|BL(s,24,31))&M
def _qrc_des(inp,sched):
    s0,s1=_qrc_ip(inp)
    for i in range(15):
        prev=s1; s1=(_qrc_f(s1,sched[i])^s0)&_QRC_M32; s0=prev
    s0=(_qrc_f(s1,sched[15])^s0)&_QRC_M32
    return _qrc_ipinv(s0,s1)
def _qrc_ks(key,mode):
    sch=[[0,0,0,0,0,0] for _ in range(16)]; c=d=0
    for i in range(28):
        c|=_QRC_BN(key,_QRC_PERM_C[i],31-i); d|=_QRC_BN(key,_QRC_PERM_D[i],31-i)
    for i in range(16):
        sh=_QRC_SHIFT[i]
        c=((((c<<sh)&_QRC_M32)|(c>>(28-sh)))&0xfffffff0)
        d=((((d<<sh)&_QRC_M32)|(d>>(28-sh)))&0xfffffff0)
        tg=15-i if mode==0 else i
        for j in range(24): sch[tg][j//8]|=_QRC_BI(c,_QRC_COMPR[j],7-(j%8))
        for j in range(24,48): sch[tg][j//8]|=_QRC_BI(d,_QRC_COMPR[j]-27,7-(j%8))
    return sch
_QRC_SCHED=None
def _qrc_decrypt(hexstr):
    """解密 QRC：hex → 定制 3DES 分块解密 → zlib（容忍尾部不完整）。"""
    global _QRC_SCHED
    if not hexstr: return None
    h="".join(hexstr.split())
    if not h or len(h)%2 or any(ch not in "0123456789abcdefABCDEF" for ch in h): return None
    raw=bytes.fromhex(h)
    if not raw: return None
    if _QRC_SCHED is None:
        k=b"!@#)(*$%123ZXC!@!@#)(NHL"
        _QRC_SCHED=[_qrc_ks(k[16:24],0),_qrc_ks(k[8:16],1),_qrc_ks(k[0:8],0)]
    out=bytearray()
    for i in range(0,len(raw),8):
        blk=raw[i:i+8]
        if len(blk)<8: blk=blk+b"\x00"*(8-len(blk))
        res=list(blk)
        for s in _QRC_SCHED: res=_qrc_des(res,s)
        out.extend(res)
        if (i//8)%64==63: time.sleep(0)   # v1.46：让出 GIL，解密期间不拖慢渲染帧
    try:
        import zlib
        return zlib.decompressobj().decompress(bytes(out)).decode("utf-8","ignore")
    except Exception:
        return None
def _qrc_fetch_py(mid):
    """纯 Python 抓取 QRC 明文：POST musicu.fcg 的 PlayLyricInfo，再本地解密。
    不启动任何子进程，不受宿主环境影响；实测单首 0.5~1s，在后台线程执行。"""
    try:
        payload={"comm":{"ct":24,"cv":4747474,"platform":"yqq.json","chid":"0","uin":0,
                         "g_tk":5381,"g_tk_new_20200303":5381,"format":"json",
                         "inCharset":"utf-8","outCharset":"utf-8","notice":0,"need_new_code":1},
                 "req_0":{"module":"music.musichallSong.PlayLyricInfo","method":"GetPlayLyricInfo",
                          "param":{"crypt":1,"lrc_t":0,"qrc":1,"qrc_t":0,"roma":0,"roma_t":0,
                                   "trans":1,"trans_t":0,"type":1,"songMid":str(mid)}}}
        data=json.dumps(payload,separators=(",",":")).encode("utf-8")
        req=urllib.request.Request("https://u.y.qq.com/cgi-bin/musicu.fcg",data=data,headers={
            "Content-Type":"application/json;charset=utf-8",
            "User-Agent":"Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
            "Referer":"https://y.qq.com/","Origin":"https://y.qq.com"})
        raw=urllib.request.urlopen(req,timeout=6).read().decode("utf-8","ignore")
        d=(json.loads(raw).get("req_0") or {}).get("data") or {}
        ly=d.get("lyric") or ""
        if not ly: return ""
        if len(ly)>=16 and all(ch in "0123456789abcdefABCDEF \r\n\t" for ch in ly[:200]):
            ly=_qrc_decrypt(ly) or None
            if ly is None: return None
        if not ly: return ""
        m=re.search(r'LyricContent="([\s\S]*?)"',ly)
        if not m: return ""
        ly=m.group(1)
        return (ly.replace("&quot;",'"').replace("&lt;","<").replace("&gt;",">")
                  .replace("&#39;","'").replace("&apos;","'").replace("&amp;","&"))
    except Exception as ex:
        _diag("纯Python QRC 抓取失败 mid=%s: %r" % (mid, ex))
        return None
def fetch_qrc(mid):
    """QQ 音乐逐字 QRC：v1.45 起优先纯 Python 请求+解密（不依赖 node）。
    返回 "" 表示接口明确没有逐字数据（不再白走 node）；返回 None（网络/解密异常）才退回 node 兜底。"""
    if not mid: return ""
    txt=_qrc_fetch_py(mid)
    if txt is not None: return txt
    node=find_node()
    r=None
    try:
        for _att in range(2):
            r=subprocess.run([node,"fetch.mjs",mid], cwd=_QRC_DIR, env=_node_env(),
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=10,
                             creationflags=0x08000000)  # CREATE_NO_WINDOW: 不弹控制台窗口
            if r.returncode==0 and r.stdout: break
            time.sleep(0.25)
        if r.returncode!=0:
            _diag("QRC抓取失败 mid=%s rc=%s err=%r" % (mid, r.returncode, r.stderr[:120]))
            return ""
        return r.stdout.decode("utf-8","ignore")
    except Exception as ex:
        _diag("QRC抓取异常 mid=%s: %r" % (mid, ex))
        return ""

def parse_qrc(text):
    """把 QRC 行标签+字标签解析为 [秒, 文本, [(字起,字长)...], 行时长]。"""
    out=[]
    for line in (text or "").splitlines():
        m=re.match(r"^\s*\[(\d+),(\d+)\](.*)$", line)
        if not m: continue
        t=int(m.group(1))/1000.0
        dur=int(m.group(2))/1000.0
        body=m.group(3)
        # QRC 格式：文本块后紧跟 (起始ms,时长ms)，一个块可以是单字/一个英文词/标点。
        # 例：Another(0,77) (77,77)One(154,77) —— "Another"整词共享(0,77)。
        # 逐字符展开时，块内每个字符都继承该块的时间戳，避免字母与时间戳 zip 错位
        # （错位会让英文一个字母一个字母蹦，而非整词一起亮）。
        plain=[]; cts=[]; i=0
        while i < len(body):
            j=body.find("(",i)
            if j<0:
                plain.extend(body[i:]); cts.extend([(t,0.25)]*(len(body)-i)); break
            token=body[i:j]
            k=body.find(")",j+1)
            if k<0:
                plain.extend(body[i:]); cts.extend([(t,0.25)]*(len(body)-i)); break
            nums=body[j+1:k].split(",")
            try: st=int(nums[0])/1000.0; du=int(nums[1])/1000.0
            except Exception: st=t; du=0.25
            if token:
                for ch in token:
                    plain.append(ch); cts.append((st,du))
            i=k+1
        full="".join(plain); ly=full.strip()
        if not ly: continue
        if _is_credit_lyric(ly): continue
        if re.match(r"^[\s\W_]+$", ly): continue
        if t < 0.2 and re.search(r"\s[-\u2013\u2014]\s", ly): continue
        # 去掉空格字符及其时间戳，保留 QRC 原本的"词/字"时间单位：
        # 上面按 token 解析后，同一英文词的字母已共享时间戳 → 整词同步高亮；
        # 中文每字一个 token → 逐字高亮。无需再二次合并。
        ncts=[(st,du) for ch,(st,du) in zip(plain,cts) if not ch.isspace()]
        if not ncts: continue
        if dur<=0: dur=max(0.1, ncts[-1][0]+ncts[-1][1]-t)
        out.append([t, full, ncts, dur])
    return sorted(out, key=lambda x:x[0])

def analyze_style(lines):
    """用歌词的字密度推断歌曲气质：慢歌=长涌浪/缓涟漪；快歌=紧涌浪/密涟漪。"""
    dens=[]; accents=0
    for i,item in enumerate(lines):
        t=item[0]; txt=item[1]
        body="".join(c for c in txt if not c.isspace())
        n=len(body)
        if not n: continue
        dur=item[3] if len(item)>3 and item[3]>0 else ((lines[i+1][0]-t) if i+1<len(lines) else 4.0)
        if 0.5 <= dur <= 15.0: dens.append(n/dur)
        accents += sum(body.count(p) for p in ("！","？","!","?"))
    if not dens:
        return 0.45, 0.0, 2.5
    dens.sort()
    med = dens[len(dens)//2]
    style = max(0.0, min(1.0, (med-2.0)/3.2))
    accent = min(1.0, accents/max(1,len(lines))*1.5)
    return style, accent, med

# ================= 提前量（按歌曲保存） =================
LEAD_FILE=os.path.join(BASE_DIR,"lyric_lead.json")
# v1.18：实测纠正——QRC 歌词时间戳本来就对齐播放器(SMTC)时间轴，
# 逐字比对显示字 vs 应唱字发现旧默认 1.7s 使歌词整体快约 1.6s（这就是"一直快"的根因）。
# 自动/句尾微调只有 ±0.4s/±0.35s，抵消不了固定偏移。故默认提前量归零：
# 显示进度 = 本地时钟 ≈ SMTC 进度 = 歌词时间戳，天然逐字对齐；
# 剩余的系统/蓝牙/播放器抖动交给自动校准的小幅补偿处理。
DEFAULT_LEAD=0.0
# v1.29 显示提前量：伺服把位置对齐到 SMTC 后，显示再略提前一点点（卡拉OK观感）
DISPLAY_AHEAD=0.10
SERVO_DEAD=0.06
SERVO_RATE=0.22
SERVO_STEP=0.45
HARD_ERR=2.40
# ===== v1.15 自动校准提前量 =====
# 运行时持续采样 err=SMTC进度-本地时钟，取最近若干样本的中位数，
# 把本地时钟相对 SMTC 的真实偏移自动叠加到显示进度上（限幅 ±3s + 一次性调准）。
# 基准提前量为 0：歌词严格跟随播放器时间轴，自动补偿只修实时抖动，
# 不再人为把歌词整体推前，避免"一直快"。
AUTO_LAG_REF=0.0
# v1.20：补偿范围从 ±1.0~1.2s 扩到 ±3.0s。旧版大偏差会顶到限幅校不回来
# （档案里曾出现 off=-1.0 正好卡死），采样门槛 1.5s 也把大偏差直接丢掉。
AUTO_OFF_LO,AUTO_OFF_HI=-3.0,3.0
AUTO_ERR_MAX=3.2          # 采样门槛：±3.2s 内的偏差都可校准（原 1.5s，大偏差被丢弃）
# v1.20 一次性调准：每首歌第一次校准，样本够了直接吸附到中位数（一步到位并锁定），
# 不再一点点爬；锁定后若真实漂移超过 AUTO_UNLOCK，才解锁走小步微调。
AUTO_FAST_STEP=0.25       # 解锁后微调的单步上限
AUTO_DEAD=0.015           # 死区：偏差小于此值视为已到位
AUTO_LOCK_N=4             # 微调阶段连续多少次进入死区后锁定
AUTO_UNLOCK=0.12          # 锁定后目标漂移超过此值才重新调整
AUTO_APPLY_GAP=0.4        # 收敛更新间隔（原来是 1.0s）
AUTO_SAMPLE_GAP=0.25      # 采样间隔（原来 0.35s）
AUTO_MIN_SAMPLES=6        # 首次一次性调准所需最少样本（多取几个更稳）
AUTO_ANCHOR=1.2           # 切歌后稳定期（原来 2.0s）
def reset_auto_lock():
    """切歌/跳转/复位时清掉收敛锁定状态（auto_off 本身由调用方决定保留或归零）。"""
    _st["auto_target"]=0.0; _st["auto_lock_n"]=0; _st["auto_locked"]=False
    _st["auto_snapped"]=False
LEAD_STATE_FILE=os.path.join(BASE_DIR,"lead_auto_state.json")
LEAD_SONGS_FILE=os.path.join(BASE_DIR,"lead_auto_songs.json")
# v1.16：自动补偿量按歌曲分别保存，不再把上一首的偏差带进下一首
def load_auto_songs():
    try:
        with open(LEAD_SONGS_FILE,"r",encoding="utf-8") as f:
            d=json.load(f)
        return d if isinstance(d,dict) else {}
    except Exception: return {}
def save_auto_songs():
    try:
        with open(LEAD_SONGS_FILE,"w",encoding="utf-8") as f: json.dump(_auto_songs,f,ensure_ascii=False,indent=1)
    except Exception: pass
def prune_auto_songs():
    if len(_auto_songs)<=80: return
    items=sorted(_auto_songs.items(),key=lambda kv: float((kv[1] or {}).get("ts",0) or 0),reverse=True)[:80]
    _auto_songs.clear(); _auto_songs.update(dict(items))
_auto_songs=load_auto_songs()
def load_leads():
    try:
        with open(LEAD_FILE,"r",encoding="utf-8") as f: return json.load(f)
    except Exception: return {}
def save_leads():
    try:
        with open(LEAD_FILE,"w",encoding="utf-8") as f: json.dump(_leads,f,ensure_ascii=False,indent=1)
    except Exception: pass
_leads=load_leads()

# ================= 可持久化配置（设置面板） =================
SETTINGS_FILE=os.path.join(BASE_DIR,"lyric_settings.json")
THEMES={
    # —— 两套美术皮肤（v1.05 美术升级：月白墨韵 / 海面琉璃）——
    "deepblue":{"done":(200,232,255,255),"sing":(255,255,255,255),"unsung":(206,230,250,172),
                "hist":(236,246,255,246),"next":(224,240,255,236),"glow":(104,198,255),
                "stroke":(8,42,88,248),"halo":(112,192,255),"heart":(255,230,178),
                "accent":(255,226,168)},
    "ink":{"done":(6,6,8,255),"sing":(184,42,30,255),"unsung":(22,40,60,150),
           "hist":(10,10,12,242),"next":(24,42,62,232),"glow":(255,244,222),
           "stroke":(22,40,60,255),"halo":(255,248,236),"heart":(184,44,34),
           "accent":(184,44,34)},
    # —— 以下 7 套保留原有纯配色风格（经典渲染）——
    "ice":{"done":(176,226,255,255),"sing":(255,255,255,255),"unsung":(116,168,212,228),
           "hist":(140,190,228,205),"next":(126,178,218,195),"glow":(28,102,168),
           "stroke":(24,86,148,230),"halo":(120,200,245),"heart":(190,240,255)},
    "pearl":{"done":(238,246,252,255),"sing":(255,255,255,255),"unsung":(186,208,228,232),
             "hist":(204,222,238,205),"next":(196,216,234,195),"glow":(120,158,196),
             "stroke":(96,128,164,215),"halo":(200,224,246),"heart":(225,242,255)},
    "gold":{"done":(238,198,124,255),"sing":(255,252,235,255),"unsung":(178,142,78,230),
            "hist":(214,182,120,205),"next":(204,172,112,195),"glow":(132,92,32),
            "stroke":(112,76,28,225),"halo":(216,168,84),"heart":(255,226,160)},
    "emerald":{"done":(76,196,158,255),"sing":(226,255,240,255),"unsung":(46,138,116,230),
               "hist":(62,164,136,215),"next":(52,130,110,200),"glow":(12,92,68),
               "stroke":(6,58,44,245),"halo":(46,180,138),"heart":(138,240,198)},
    "sakura":{"done":(236,150,182,255),"sing":(255,242,248,255),"unsung":(174,96,130,228),
              "hist":(206,126,158,210),"next":(188,110,142,198),"glow":(122,36,72),
              "stroke":(94,28,56,240),"halo":(232,144,178),"heart":(255,188,210)},
    "twilight":{"done":(166,140,226,255),"sing":(246,238,255,255),"unsung":(100,82,164,230),
                "hist":(132,112,198,210),"next":(116,96,178,200),"glow":(58,34,118),
                "stroke":(44,24,92,245),"halo":(150,120,230),"heart":(210,186,255)},
    "sunset":{"done":(244,166,96,255),"sing":(255,246,226,255),"unsung":(174,106,52,228),
              "hist":(216,140,78,210),"next":(196,124,66,200),"glow":(132,62,18),
              "stroke":(104,46,14,240),"halo":(242,158,88),"heart":(255,206,150)},
}
THEME_LABELS={
    "ink":"月白墨韵 · 墨书朱砂（推荐）", "deepblue":"海面琉璃 · 水光倒影",
    "ice":"冰川蓝 · 冰晶霜雪", "pearl":"珍珠白 · 月华珠光", "gold":"鎏金黄 · 金辉流彩",
    "emerald":"翡翠绿 · 碧玉流光", "sakura":"樱花粉 · 落樱缤纷", "twilight":"暮光紫 · 星河暮色",
    "sunset":"落日橙 · 熔金晚霞",
}
# 九套主题全部走美术皮肤：ink=月白墨韵(moon)、deepblue=海面琉璃(glass)，
# 其余 7 套配色升级为完整主题（lumen：按主题配色绘制专属粒子/色调/抬头/印章）
SKIN_OF={"deepblue":"glass","ink":"moon","ice":"lumen","pearl":"lumen","gold":"lumen",
         "emerald":"lumen","sakura":"lumen","twilight":"lumen","sunset":"lumen"}
# lumen 七主题的美术规格：抬头/印章字/主墨色/点缀色/等待语/粒子母题/左侧底纹
LUMEN={
 "ice":{"eyebrow":"冰川蓝  ·  冰晶霜雪","seal":"霜","ink":(18,58,96),"accent":(64,152,214),
        "line":(146,210,250),"wait":"静候初雪…","motif":"snow","wash":(10,44,82),"amax":0.46,
        "star":(228,248,255),"dot":(104,188,242)},
 "pearl":{"eyebrow":"珍珠白  ·  月华珠光","seal":"珠","ink":(68,80,98),"accent":(176,146,102),
        "line":(228,214,186),"wait":"静候一曲…","motif":"pearl","wash":(42,44,58),"amax":0.42,
        "star":(255,252,244),"dot":(214,196,168)},
 "gold":{"eyebrow":"鎏金黄  ·  金辉流彩","seal":"金","ink":(92,56,10),"accent":(196,138,30),
        "line":(248,206,120),"wait":"静候金声…","motif":"gold","wash":(46,28,6),"amax":0.48,
        "star":(255,240,196),"dot":(240,190,88)},
 "emerald":{"eyebrow":"翡翠绿  ·  碧玉流光","seal":"玉","ink":(8,74,58),"accent":(28,150,112),
        "line":(122,228,186),"wait":"静候玉音…","motif":"jade","wash":(4,46,40),"amax":0.48,
        "star":(226,255,242),"dot":(120,226,184)},
 "sakura":{"eyebrow":"樱花粉  ·  落樱缤纷","seal":"樱","ink":(118,42,70),"accent":(224,104,148),
        "line":(255,196,216),"wait":"静候花开…","motif":"sakura","wash":(70,26,44),"amax":0.44,
        "star":(255,236,244),"dot":(248,168,198)},
 "twilight":{"eyebrow":"暮光紫  ·  星河暮色","seal":"星","ink":(44,30,98),"accent":(124,94,214),
        "line":(206,186,255),"wait":"静候星河…","motif":"star","wash":(20,12,58),"amax":0.42,
        "star":(244,234,255),"dot":(190,168,255)},
 "sunset":{"eyebrow":"落日橙  ·  熔金晚霞","seal":"霞","ink":(108,46,14),"accent":(226,114,46),
        "line":(255,196,132),"wait":"静候晚霞…","motif":"ember","wash":(58,24,8),"amax":0.48,
        "star":(255,234,196),"dot":(255,168,96)},
}
def _lumen_spec():
    return LUMEN.get(_cfg.get("theme",""), LUMEN["sakura"])
def _lumen_th(base):
    """lumen 主题在暗色主题底纹上统一用浅色字：已唱=主题浅色、当前=月白、未唱=浅色低透明。"""
    sp=_lumen_spec(); d=dict(base)
    d["done"]=sp["line"]+(255,); d["sing"]=(255,253,248,255)
    d["unsung"]=sp["line"]+(182,); d["hist"]=sp["star"]+(182,); d["next"]=sp["star"]+(168,)
    d["glow"]=sp["accent"]; d["stroke"]=sp["ink"]+(245,); d["halo"]=sp["accent"]
    d["heart"]=sp["accent"]
    return d
# 字体第三位是可变字体字重（wght），None 表示普通字体。
FONTS={
    "龙藏体":("LongCang_full.ttf",1.0,None),
    "漓雨手书":("LiyuShoushu.ttf",1.0,None),
    "玄宗行书":("XuanZongTi.otf",1.0,None),
    "霞鹜文楷":("LXGWWenKai-Medium.ttf",1.0,None),
    "志莽行书":("ZhiMangXing_full.ttf",1.0,None),
    "马善政楷书":("MaShanZheng_full.ttf",1.0,None),
    "柳公权楷书":("FZLiuGongQuanKai.ttf",1.0,None),
    # v1.79 方正「中华精品字库」22 款历代书法名家字库（方正字库客户端下载，个人非商用免费）
    # 楷书 6 款
    "颜真卿楷书":("FZYanZQKSJF.TTF",1.0,None),
    "欧阳询楷书":("FZOuYXKSJF.TTF",1.0,None),
    "褚遂良楷书":("FZChuSLKSJW.TTF",1.0,None),
    "赵孟頫楷书":("FZZhaoMFKSJF.TTF",1.0,None),
    "灵飞经小楷":("FZLingFJXKJW.TTF",1.0,None),
    "文征明小楷":("FZWenZMXKJW.TTF",1.0,None),
    # 宋四家等行书 6 款
    "苏轼行书":("FZSuSXSJF.TTF",1.0,None),
    "黄庭坚行书":("FZHuangTJXSJF.TTF",1.0,None),
    "米芾行书":("FZMiFXSJW.TTF",1.0,None),
    "赵佶瘦金书":("FZZhaoJSJSJF.TTF",1.0,None),
    "赵孟頫行书":("FZZhaoMFXSJF.TTF",1.0,None),
    "王献之小楷":("FZWangXZXKJW.TTF",1.0,None),
    # 行草 7 款（孙过庭/书体坊米芾两套为繁U字库，简体缺字会自动回退楷体）
    "董其昌行书":("FZDongQCXSJW.TTF",1.0,None),
    "王铎行草":("FZWangDXCJF.TTF",1.0,None),
    "文征明行草":("FZWenZMXCJF.TTF",1.0,None),
    "杨凝式行书":("FZYangNSXSJW.TTF",1.0,None),
    "李邕行书":("FZLiYXSJW.TTF",1.0,None),
    "孙过庭草书":("FZSunGTCSFU.TTF",1.0,None),
    "书体坊米芾行书":("STFMiFXSFU.TTF",1.0,None),
    # 行楷与碑楷 3 款
    "八大山人行楷":("FZBaDSRXKJW.TTF",1.0,None),
    "张猛龙碑楷书":("FZZhangMLBKSJW.TTF",1.0,None),
    "爨宝子碑楷书":("FZCuanBZBKSJF.TTF",1.0,None),
    # v1.78 仅保留九成宫欧楷（开源 OFL-1.1）；v1.77 的灵飞/瘦金/苏轼/啬庐 5 款已按用户要求移除
    "九成宫欧楷":("JiuchenggongOuyangKai_V8_Regular.ttf",1.0,None),
    "楷体":("C:/Windows/Fonts/simkai.ttf",1.05,None),
    "宋体":("C:/Windows/Fonts/simsun.ttc",1.05,None),
    "仿宋":("C:/Windows/Fonts/simfang.ttf",1.05,None),
    "黑体":("C:/Windows/Fonts/simhei.ttf",1.05,None),
    "等线":("C:/Windows/Fonts/Deng.ttf",1.05,None),
    "微软雅黑":("C:/Windows/Fonts/msyh.ttc",1.12,None),
    "思源黑体":("C:/Windows/Fonts/NotoSansSC-VF.ttf",1.05,600),
    "思源宋体":("C:/Windows/Fonts/NotoSerifSC-VF.ttf",1.05,600),
}
FONT_LABELS={
    "龙藏体":"龙藏体 · 手写行书", "漓雨手书":"漓雨手书 · 古风毛笔楷行",
    "玄宗行书":"玄宗行书 · 唐风笔墨行书",
    "霞鹜文楷":"霞鹜文楷 · 温润文艺",
    "志莽行书":"志莽行书 · 飘逸洒脱", "马善政楷书":"马善政楷书 · 清秀楷体",
    "柳公权楷书":"柳公权楷书 · 骨力清劲柳体",
    # v1.79 方正中华精品字库 22 款（顺序与 FONTS 一致）
    "颜真卿楷书":"颜真卿楷书 · 唐楷雄浑颜体",
    "欧阳询楷书":"欧阳询楷书 · 险劲峻拔欧体",
    "褚遂良楷书":"褚遂良楷书 · 空灵清雅褚体",
    "赵孟頫楷书":"赵孟頫楷书 · 圆润流美赵体",
    "灵飞经小楷":"灵飞经小楷 · 钟绍京小楷",
    "文征明小楷":"文征明小楷 · 明代精楷",
    "苏轼行书":"苏轼行书 · 东坡丰腴跌宕",
    "黄庭坚行书":"黄庭坚行书 · 山谷长枪大戟",
    "米芾行书":"米芾行书 · 襄阳痛快刷字",
    "赵佶瘦金书":"赵佶瘦金书 · 宋徽宗瘦金",
    "赵孟頫行书":"赵孟頫行书 · 子昂圆润行书",
    "王献之小楷":"王献之小楷 · 大令洛神小楷",
    "董其昌行书":"董其昌行书 · 香光淡雅行书",
    "王铎行草":"王铎行草 · 觉斯雄强行草",
    "文征明行草":"文征明行草 · 衡山清劲行草",
    "杨凝式行书":"杨凝式行书 · 韭花帖行书",
    "李邕行书":"李邕行书 · 北海碑版行书",
    "孙过庭草书":"孙过庭草书 · 书谱草书（繁）",
    "书体坊米芾行书":"书体坊米芾行书 · 米芾行书（繁）",
    "八大山人行楷":"八大山人行楷 · 八大冷逸行楷",
    "张猛龙碑楷书":"张猛龙碑楷书 · 魏碑方峻",
    "爨宝子碑楷书":"爨宝子碑楷书 · 爨碑古拙",
    "九成宫欧楷":"九成宫欧楷 · 欧阳询楷书",
    "楷体":"楷体 · 经典中文", "宋体":"宋体 · 传统印刷",
    "仿宋":"仿宋 · 公文清雅", "黑体":"黑体 · 简洁醒目",
    "等线":"等线 · 圆润现代", "微软雅黑":"微软雅黑 · 屏幕清晰",
    "思源黑体":"思源黑体 · 现代粗体", "思源宋体":"思源宋体 · 典雅宋体",
}
FONT_KEYS=list(FONTS.keys()); THEME_KEYS=list(THEMES.keys())
DEFAULT_CFG={
    # v1.56 系统默认字体改为柳公权楷书（方正柳公权楷书 简）；版式沿用 86/42 行距 112 的美术推荐值
    "main":86, "sub":42, "base_x":205, "base_y":72, "gap":112, "rows":6,
    "theme":"ink", "font":"柳公权楷书", "heart":True, "wave":1.0,
    "alpha":1.0, "lead":DEFAULT_LEAD, "lead_auto":True, "cfg_ver":10,
    # v1.27 主题套装：版式（classic 经典 / scroll 卷轴题签 / minimal 留白）与落款印文（1~2 字，空=主题默认）
    "layout":"classic", "seal":"",
    # v1.28：动效档位（high 全开 / mid 精简 / low 关闭回退 v1.27 外观）与点缀开关（引首章/折枝/题跋/行尾点）
    "fx_level":"high", "ornament":True,
    # v1.70：桌面歌词状态——win_locked 锁定鼠标穿透不可拖；lyric_mode=classic 经典多行 / two 两行式（QQ 音乐）；
    # two_x 是两行式的水平中线（1376 逻辑坐标），two_y 是两行式当前句顶部（768 逻辑坐标），与经典位置分开存
    "win_locked":False, "lyric_mode":"classic", "two_x":688.0, "two_y":141.0,
}
def load_cfg():
    try:
        with open(SETTINGS_FILE,"r",encoding="utf-8") as f: d=json.load(f)
        if not isinstance(d,dict): d={}
        c=dict(DEFAULT_CFG); c.update(d)
        if c.get("theme") not in THEMES: c["theme"]="ink"
        if c.get("font") not in FONTS: c["font"]="柳公权楷书"
        if c.get("layout") not in ("classic","scroll","minimal"): c["layout"]="classic"
        if c.get("fx_level") not in ("high","mid","low"): c["fx_level"]="high"
        c["ornament"]=bool(c.get("ornament",True))
        c["seal"]=str(c.get("seal") or "").strip()[:2].strip()
        try: ver=int(d.get("cfg_ver",1) or 1)
        except Exception: ver=1
        if ver<2:
            # v1.05 迁移：只替换旧默认值，用户自己改过的值保留
            if c.get("theme")=="deepblue": c["theme"]="ink"
            try:
                if int(c.get("gap",112) or 112)==96: c["gap"]=112
            except Exception: c["gap"]=112
            c["cfg_ver"]=2
        if ver<3:
            # v1.08 迁移：旧版大字（≥100 会把墨花压扁成小点）+ 偏细的龙藏体与水墨主题不搭，
            # 一次性收拢到美术推荐版式；位置 base_x/base_y 保留用户自己摆的位置。
            try:
                if int(c.get("main",86) or 86)>=100:
                    c["main"]=86; c["sub"]=42
            except Exception: pass
            try:
                if int(c.get("gap",112) or 112)<112: c["gap"]=112
            except Exception: c["gap"]=112
            if c.get("font")=="龙藏体": c["font"]="漓雨手书"
            c["cfg_ver"]=3
        if ver<4:
            # v1.12 迁移：默认提前量 1.2→1.7（抵消实测 0.55s 的慢半拍）。
            # 只替换仍是旧默认值 1.2 的；用户自己调过的值保留。
            try:
                if abs(float(c.get("lead",1.2))-1.2)<0.06: c["lead"]=1.7
            except Exception: c["lead"]=1.7
            c["cfg_ver"]=4
        if ver<5:
            # v1.15 迁移：新增"自动校准提前量"，默认开启（无需用户手调，运行中自动补偿滞后）
            c["lead_auto"]=bool(c.get("lead_auto",True))
            c["cfg_ver"]=5
        if ver<6:
            # v1.18 迁移：纠正 v1.12~v1.17 的错误基准。旧默认提前量 1.7s 使歌词整体快约 1.6s。
            # 只替换仍是旧默认值(1.7)的；用户自己拖滑块调过的非默认值保留。
            try:
                if abs(float(c.get("lead",1.7))-1.7)<0.06: c["lead"]=0.0
            except Exception: c["lead"]=0.0
            c["cfg_ver"]=6
        if ver<7:
            # v1.27 主题套装：新增版式与落款印文，旧配置补默认值（不动用户既有主题/字体）
            if c.get("layout") not in ("classic","scroll","minimal"): c["layout"]="classic"
            c["seal"]=str(c.get("seal") or "").strip()[:2].strip()
            c["cfg_ver"]=7
        if ver<8:
            # v1.28 歌词美术：新增动效档位与点缀开关，旧配置补默认（不动其他值）
            if c.get("fx_level") not in ("high","mid","low"): c["fx_level"]="high"
            c["ornament"]=bool(c.get("ornament",True))
            c["cfg_ver"]=8
        if ver<9:
            # v1.56 系统字体改为柳公权楷书：只迁移仍停在旧默认字体（龙藏体 / 漓雨手书）的配置；
            # 用户自己选过的其他字体（马善政/玄宗/霞鹜/楷体等）保留不动。
            if c.get("font") in ("龙藏体","漓雨手书"): c["font"]="柳公权楷书"
            c["cfg_ver"]=9
        if ver<10:
            # v1.70：桌面歌词增加「锁定/可拖动态」与「经典多行/两行式」两个状态，旧配置补默认值
            c["win_locked"]=bool(c.get("win_locked",False))
            if c.get("lyric_mode") not in ("classic","two"): c["lyric_mode"]="classic"
            try: c["two_x"]=float(c.get("two_x",688.0))
            except Exception: c["two_x"]=688.0
            try: c["two_y"]=float(c.get("two_y",141.0))
            except Exception: c["two_y"]=141.0
            c["cfg_ver"]=10
        # 无论版本，字段做一次合法性兜底（控制台/手改配置写进异常值时不至于崩）
        c["win_locked"]=bool(c.get("win_locked",False))
        if c.get("lyric_mode") not in ("classic","two"): c["lyric_mode"]="classic"
        try: c["two_x"]=float(c.get("two_x",688.0))
        except Exception: c["two_x"]=688.0
        try: c["two_y"]=float(c.get("two_y",141.0))
        except Exception: c["two_y"]=141.0
        return c
    except Exception: return dict(DEFAULT_CFG)
def save_cfg():
    try:
        with open(SETTINGS_FILE,"w",encoding="utf-8") as f: json.dump(_cfg,f,ensure_ascii=False,indent=1)
    except Exception: pass
_cfg=load_cfg()
try:
    with open(SETTINGS_FILE,"r",encoding="utf-8") as _mf: _md=json.load(_mf)
    # 磁盘版本落后于当前配置版本(10)时写回，让迁移真正落盘，
    # 控制台才能读到新值；已是最新版本则不写（保留用户调过的值）。
    if not (isinstance(_md,dict) and int(_md.get("cfg_ver",0) or 0)==10): save_cfg()
except Exception: pass

# ================= 控制台指令（由统一监测服务写入 _control.json） =================
CONTROL_FILE=os.path.join(BASE_DIR,"_control.json")
_control_seq=0
def poll_control():
    """消费外部控制指令：show/hide/reload/quit。返回 True 表示需要退出。"""
    global _control_seq, _cfg
    try:
        with open(CONTROL_FILE,"r",encoding="utf-8") as f: d=json.load(f)
    except Exception:
        return False
    seq=int(d.get("seq",0)); cmd=str(d.get("cmd",""))
    if not cmd or seq<=_control_seq: return False
    _control_seq=seq
    hwnd=_st.get("hwnd")
    if cmd=="show":
        if hwnd: user32.ShowWindow(hwnd,SW_SHOW)
    elif cmd=="hide":
        if hwnd: user32.ShowWindow(hwnd,SW_HIDE)
    elif cmd=="reload":
        _old_mode=_cfg.get("lyric_mode","classic"); _old_locked=bool(_cfg.get("win_locked",False))
        _cfg=load_cfg(); _reset_font_caches()
        _st["lead"]=float(_cfg.get("lead",DEFAULT_LEAD))
        _st["auto_err"]=[]; _st["auto_sample_t"]=0.0; _st["auto_apply_t"]=0.0
        _reset_line_micro()
        _st["auto_anchor_t"]=time.monotonic()
        if _old_mode!=_cfg.get("lyric_mode","classic"):
            _st["_fade_line"]=None; _st["line_wall"]=time.monotonic()
        if _old_locked!=bool(_cfg.get("win_locked",False)):
            try: apply_lock_style()
            except Exception: pass
        if _st.get("set_hwnd") and user32.IsWindowVisible(_st["set_hwnd"]):
            sync_settings()
    elif cmd=="quit":
        user32.PostQuitMessage(0); return True
    return False

def TH(): return THEMES.get(_cfg["theme"], THEMES["deepblue"])
_FONTPATH_CACHE={"font":None,"val":None}
def font_path():
    # 缓存字体路径：原实现每帧对每个字调用 os.path.exists（磁盘 IO），
    # 659 次/帧约 7ms，是掉帧热点。字体设置不变时直接返回缓存。
    cur=_cfg["font"]
    if _FONTPATH_CACHE["font"]==cur and _FONTPATH_CACHE["val"] is not None:
        return _FONTPATH_CACHE["val"]
    spec=FONTS.get(cur, FONTS["柳公权楷书"])
    fn,adj = spec[0],spec[1]
    var = spec[2] if len(spec)>2 else None
    if not os.path.isabs(fn): fn=os.path.join(BASE_DIR,fn)
    if not os.path.exists(fn): fn="C:/Windows/Fonts/simkai.ttf"; adj=1.05; var=None
    _FONTPATH_CACHE["font"]=cur; _FONTPATH_CACHE["val"]=(fn,adj,var)
    return fn,adj,var
FALLBACK_FONT="C:/Windows/Fonts/simkai.ttf"
_fc={}; _CMAP={}
def _cmap(path):
    """字体 cmap：精简字库缺字（如 啤/咙）时自动用楷体兜底。"""
    if path not in _CMAP:
        try:
            from fontTools.ttLib import TTFont as _TTFont
            f=_TTFont(path, lazy=True)
            c=set()
            for t in f["cmap"].tables: c.update(t.cmap.keys())
            _CMAP[path]=c
        except Exception:
            _CMAP[path]=None
    return _CMAP[path]
def _get_font(fn,sz,var=None):
    sz=int(sz); key=(fn,sz,var)
    if key not in _fc:
        try:
            f=ImageFont.truetype(fn,sz)
            if var is not None:
                try: f.set_variation_by_axes([int(var)])
                except Exception: pass
            _fc[key]=f
        except Exception:
            _fc[key]=ImageFont.truetype(FALLBACK_FONT,sz)
    return _fc[key]
def font(sz):
    fn,adj,var=font_path(); return _get_font(fn,int(sz*adj),var)
def font_for(ch,sz):
    fn,adj,var=font_path(); cmap=_cmap(fn)
    if cmap is None or ord(ch) in cmap:
        return _get_font(fn,int(sz*adj),var)
    return _get_font(FALLBACK_FONT,int(sz))

_cache={}; _lock=threading.Lock(); _fetch_at={}; _meta_cache={}; _fetch_dur={}; _cache_dur={}
_mid_cache={}; _qrc_try={}; _qrc_busy=set(); _qrc_done=set()   # v1.40：记住每首歌的 mid，供 QRC 逐字补全
_inflight=set()

# ===== v1.10 歌词磁盘缓存兜底 =====
# 取词链路偶发整段失败（实测 QQ 接口抖动时连续 9 分钟"取词为空"），
# 内存缓存一旦为空歌词就停在"静候一曲"。这里把成功取到的歌词(QRC 优先)
# 落盘，接口再次失败时读回缓存顶上，并保留后台重试，恢复后自动覆盖。
LYRIC_CACHE_FILE=os.path.join(BASE_DIR,"lyric_cache.json")
def _load_lyric_cache():
    try:
        with open(LYRIC_CACHE_FILE,"r",encoding="utf-8") as f:
            d=json.load(f)
        return d if isinstance(d,dict) else {}
    except Exception: return {}
def _scrub_credits(lines):
    """旧缓存里已解析好的歌词也可能带制作名单，读回时再过滤一次（不依赖重新联网）。
    v1.38：顺便给旧 LRC 缓存(cts=None)补上逐字时间轴，否则这些歌永远没有渐变。"""
    try:
        cleaned=[ln for ln in (lines or [])
                 if isinstance(ln,list) and len(ln)>=2 and not _is_credit_lyric(str(ln[1]).strip())]
        return _merge_word_cts(_ensure_cts(cleaned))
    except Exception:
        return lines or []

def _cache_version_ok(lines, hit_dur, cur_dur):
    """判断缓存歌词是否是当前歌曲的正确版本。
    v1.23：同名歌不同版本时长差很大（实测流沙 242s 原版 vs 291s Reimagined），
    缓存了错版会让歌词时间轴与实际进度对不上——听感就是"慢/快好几秒"。
    新缓存直接比 dur；旧缓存无 dur 时用歌词末行时间兜底（错版时间轴会远超真实时长）。
    """
    if not lines: return False
    if hit_dur>0 and cur_dur>0:
        return abs(hit_dur-cur_dur)<=8.0
    # 旧缓存无 dur：末行歌词时间不能超过真实时长太多（留 12s 余量给尾部留白）
    if cur_dur>0:
        try:
            last_t=max(float(x[0]) for x in lines if isinstance(x,list) and len(x)>=1)
            if last_t>cur_dur+12.0: return False
        except Exception:
            pass
    return True

def _save_lyric_cache(key, lines, dur=0.0, mid=None):
    try:
        with _lock:
            d=_load_lyric_cache()
            entry={"lines":_scrub_credits(lines),"ts":time.time(),"dur":round(float(dur or 0.0),1)}
            m=mid if mid is not None else _mid_cache.get(key)
            if m: entry["mid"]=m
            d[key]=entry
            # 只保留最近 80 首，避免文件无限增长
            if len(d)>80:
                for k in sorted(d,key=lambda k:d[k].get("ts",0))[:len(d)-80]: d.pop(k,None)
            with open(LYRIC_CACHE_FILE,"w",encoding="utf-8") as f:
                json.dump(d,f,ensure_ascii=False)
    except Exception: pass
# v1.21：启动时把磁盘缓存的歌词一次性预热进内存。
# 旧版内存缓存从空开始，切歌后必须先跑完整网络请求（搜索6s超时→重试→取QRC），
# 全部失败才回退读磁盘——磁盘明明存着几十首歌词却要等6秒。预热后切歌直接命中、秒出。
def _warm_cache():
    try:
        d=_load_lyric_cache(); n=0
        with _lock:
            for k,v in d.items():
                if isinstance(v,dict) and v.get("lines") and k not in _cache:
                    _cache[k]=_scrub_credits(v["lines"])
                    _cache_dur[k]=float(v.get("dur") or 0.0)
                    if v.get("mid"): _mid_cache[k]=str(v["mid"])
                    n+=1
        return n
    except Exception: return 0
# 诊断日志：GUI 进程没有控制台，取词失败原因写到文件便于排查（限频，避免刷盘）
_diag_at=[0.0]
def _diag(msg):
    try:
        now=time.time()
        if now-_diag_at[0]<3.0: return
        _diag_at[0]=now
        with open(os.path.join(BASE_DIR,"_lyric_diag.log"),"a",encoding="utf-8") as f:
            f.write("%s %s\n" % (time.strftime("%m-%d %H:%M:%S"), msg))
    except Exception: pass
def get_lyric_async(key, title, artist, dur=0.0):
    """失败重试：切歌时接口暂时返回空，2 秒后再拉，不永久缓存空结果。
    同一首歌只允许一个取词线程在跑（关键：以前没有在途保护，网络慢时每 2 秒
    又起一个新线程，每个线程各自再串行搜 2~3 次 node，进程越堆越多把 CPU 占满、
    所有搜索一起超时，歌词永远停在"静候一曲"，帧率掉到个位数）。
    时长消歧纠错：切歌瞬间 SMTC 的 end 常是上一首旧值或 0，用它选歌会选错同名版本
    （实测 182s 合唱版被错选成 208s 王小帅版，字级时间轴对不上→时前时后）。
    已缓存但发现当初用的时长明显偏差时，用更可靠的时长重新消歧一次。"""
    now=time.monotonic()
    try: dur=float(dur or 0.0)
    except Exception: dur=0.0
    with _lock:
        # v1.21：内存没有时先同步查一次磁盘缓存（含启动时预热的补充兜底）。
        # 命中就立刻填进内存——切歌瞬间歌词秒出，不再空等网络6秒。
        # v1.23：缓存里可能存着"同名不同版本"的错误歌词（实测流沙把 291s 的
        # Reimagined 制作名单版缓存给了 242s 原版，时间轴对不上→歌词慢好几秒）。
        # 缓存带 dur 的，与当前 SMTC 时长差 >8s 就判为错版作废，触发重新消歧。
        if not _cache.get(key):
            hit=_load_lyric_cache().get(key)
            if hit and hit.get("lines"):
                hd=float(hit.get("dur") or 0.0)
                if _cache_version_ok(hit["lines"], hd, dur):
                    _cache[key]=_scrub_credits(hit["lines"])
                    _cache_dur[key]=hd
                    if hit.get("mid"): _mid_cache[key]=str(hit["mid"])
                else:
                    _diag("缓存版本时长不符作废 key=%r 缓存=%.1f 当前=%.1f" % (key,hd,dur))
        old_dur=_fetch_dur.get(key,0.0)
        cached=bool(_cache.get(key))
        # v1.23：预热进内存的旧缓存同样要校验版本时长，否则绕过上面的作废逻辑。
        # 只有缓存已带 dur 且明确与当前时长冲突时才作废（老缓存无 dur 不误伤）。
        if cached and dur>0:
            cd=float(_cache_dur.get(key,0.0))
            if cd<=0.0:
                # v1.29：初次取词时还不知道时长（切歌瞬间 end=0），可能按默认排序选到同名错版本；
                # 拿到可信时长后按它重新消歧一次（旧歌词先留着显示，取到新版本再替换）。
                _diag("缓存缺时长指纹，按时长重取 key=%r 当前=%.1f" % (key,dur))
                cached=False
            elif not _cache_version_ok(_cache.get(key), cd, dur):
                _diag("内存缓存版本时长不符作废 key=%r 缓存=%.1f 当前=%.1f" % (key,cd,dur))
                _cache.pop(key,None); _cache_dur.pop(key,None)
                # 此处已持有 _lock，绝不能调 _save_lyric_cache（它内部还要拿同一把
                # 不可重入锁 → 主线程死锁，心跳/歌词全部停摆）。直接内联删磁盘 key。
                try:
                    _d=_load_lyric_cache()
                    if key in _d:
                        _d.pop(key,None)
                        with open(LYRIC_CACHE_FILE,"w",encoding="utf-8") as _f:
                            json.dump(_d,_f,ensure_ascii=False)
                except Exception:
                    pass
                cached=False
        # v1.21：只要内存/磁盘已有歌词，就直接用它秒出，不再因"时长差异"卡住重选。
        # 网络取词只作为后台补更好的逐字版本，绝不阻塞显示。
        if cached: return
        if now-_fetch_at.get(key,-1e9)<2.0: return       # 没缓存才做 2s 节流重试
        _fetch_at[key]=now
        _fetch_dur[key]=dur if dur>0 else old_dur
        _inflight.add(key)
    def w():
        try:
            # 搜索接口冷启动/限流时第一次常返回空：同线程内重试 1 次（新搜索会用新 mid，
            # 不复用旧的失败结果），避免切歌后长时间停在无歌词状态。
            lines,mid=fetch_lyric(title,artist,True,dur)
            if not lines and dur>0:
                # v1.46：切歌时 SMTC 的 end 可能是上一首旧值，带错时长消歧会选到同名错版；
                # 去掉时长指纹按歌名+歌手再选一次。
                lines,mid=fetch_lyric(title,artist,True,0.0)
            if not lines:
                time.sleep(0.6)
                lines,mid=fetch_lyric(title,artist,True,0.0 if dur>0 else dur)
            if not lines:
                _diag("取词为空 title=%r artist=%r dur=%s mid=%r" % (title,artist,dur,mid))
            # QRC 逐字时间轴（v1.45 起纯 Python 抓取+解密，单首约 0.5~1s）：
            # 先拿到再一次性写入内存。旧版先把"按字均分"的 LRC 写进内存，切歌瞬间
            # 会先按均分亮 1~2 秒再跳成真实 QRC（实测"字忽快忽慢闪一下"）＝闪烁。
            qlines=[]
            try:
                qraw=fetch_qrc(mid)
                qlines=parse_qrc(qraw)
                if not qlines:
                    _diag("QRC 无逐字数据 mid=%s title=%s rawlen=%d" % (mid,title,len(qraw)))
            except Exception as ex:
                _diag("QRC 解密/解析失败 mid=%s title=%s: %r" % (mid,title,ex))
            chosen=qlines if qlines else lines
            # v1.21：绝不用空结果覆盖已缓存的歌词（旧版这里把磁盘预热好的歌词覆盖成空，
            # 导致"预热了还是等6秒"）。只有取到新歌词才替换内存。
            with _lock: had=bool(_cache.get(key))
            if chosen:
                with _lock:
                    _cache[key]=chosen; _cache_dur[key]=float(dur or 0.0)
                    if mid: _mid_cache[key]=mid
                    if qlines: _qrc_done.add(key)
            # v1.10：成功取到歌词(QRC/LRC)后落盘；接口整段失败时用缓存回填内存，
            # 保证歌词不再停在"静候一曲"。后台仍会按 2s 节流重试，恢复后自动覆盖。
            with _lock:
                final_lines=list(_cache.get(key) or [])
                final_dur=float(_cache_dur.get(key,0.0))
                final_mid=_mid_cache.get(key) or mid
            if final_lines:
                _save_lyric_cache(key, final_lines, final_dur, final_mid)
            elif had:
                _diag("取词失败→保留已缓存歌词 title=%r" % title)
            else:
                hit=_load_lyric_cache().get(key)
                if hit and hit.get("lines"):
                    with _lock: _cache[key]=_scrub_credits(hit["lines"])
                    _diag("取词失败→命中磁盘缓存 title=%r" % title)
        except Exception as ex:
            _diag("取词线程异常 key=%r: %r" % (key,ex))
        finally:
            with _lock: _inflight.discard(key)
    threading.Thread(target=w, daemon=True).start()

# ================= Win32 分层窗 =================
user32=ctypes.WinDLL("user32", use_last_error=True)
gdi32=ctypes.WinDLL("gdi32", use_last_error=True)
WS_EX_LAYERED=0x00080000; WS_EX_TRANSPARENT=0x00000020
WS_EX_TOOLWINDOW=0x00000080; WS_POPUP=0x80000000; WS_EX_NOACTIVATE=0x08000000
WM_TIMER=0x0113; WM_HOTKEY=0x0312; WM_DESTROY=0x0002
WM_COMMAND=0x0111; WM_HSCROLL=0x0114; WM_CLOSE=0x0010; WM_SETFONT=0x0030
# v1.70：解锁态鼠标命中/拖动/悬停（消息驱动，不再用 16ms 轮询 GetAsyncKeyState）
WM_NCHITTEST=0x0084; WM_SETCURSOR=0x0020; WM_MOUSEMOVE=0x0200
WM_LBUTTONDOWN=0x0201; WM_LBUTTONUP=0x0202; WM_CAPTURECHANGED=0x0215
HTTRANSPARENT=-1; HTCLIENT=1; GWL_EXSTYLE=-20
SWP_NOSIZE=0x0001; SWP_NOMOVE=0x0002; SWP_NOZORDER=0x0004; SWP_NOACTIVATE=0x0010; SWP_FRAMECHANGED=0x0020
IDC_ARROW=32512; IDC_SIZEALL=32646; IDC_HAND=32649
ULW_ALPHA=0x00000002; AC_SRC_OVER=0x00; AC_SRC_ALPHA=0x01
MOD_CONTROL=0x0002; MOD_SHIFT=0x0004; VK_Q=0x51; VK_S=0x53; VK_M=0x4D; VK_L=0x4C
VK_LEFT=0x25; VK_RIGHT=0x27; VK_UP=0x26
HWND_NOTOPMOST=-2; SW_SHOWNA=8; SW_HIDE=0; SW_SHOW=5

class BITMAPINFOHEADER(ctypes.Structure):
    _fields_=[("biSize",w.DWORD),("biWidth",w.LONG),("biHeight",w.LONG),("biPlanes",w.WORD),
              ("biBitCount",w.WORD),("biCompression",w.DWORD),("biSizeImage",w.DWORD),
              ("biXPelsPerMeter",w.LONG),("biYPelsPerMeter",w.LONG),("biClrUsed",w.DWORD),("biClrImportant",w.DWORD)]
class BITMAPINFO(ctypes.Structure):
    _fields_=[("bmiHeader",BITMAPINFOHEADER),("bmiColors",w.DWORD*3)]
class BLENDFUNCTION(ctypes.Structure):
    _fields_=[("BlendOp",ctypes.c_ubyte),("BlendFlags",ctypes.c_ubyte),("SourceConstantAlpha",ctypes.c_ubyte),("AlphaFormat",ctypes.c_ubyte)]
class POINT(ctypes.Structure):
    _fields_=[("x",w.LONG),("y",w.LONG)]
class SIZE(ctypes.Structure):
    _fields_=[("cx",w.LONG),("cy",w.LONG)]
class RECT(ctypes.Structure):
    _fields_=[("left",w.LONG),("top",w.LONG),("right",w.LONG),("bottom",w.LONG)]
LRESULT=ctypes.c_ssize_t
WNDPROC=ctypes.WINFUNCTYPE(LRESULT, w.HWND, w.UINT, w.WPARAM, w.LPARAM)
class WNDCLASSW(ctypes.Structure):
    _fields_=[("style",w.UINT),("lpfnWndProc",WNDPROC),("cbClsExtra",ctypes.c_int),("cbWndExtra",ctypes.c_int),
              ("hInstance",w.HINSTANCE),("hIcon",w.HICON),("hCursor",w.HCURSOR),("hbrBackground",w.HBRUSH),
              ("lpszMenuName",w.LPCWSTR),("lpszClassName",w.LPCWSTR)]

user32.RegisterClassW.argtypes=[ctypes.POINTER(WNDCLASSW)]; user32.RegisterClassW.restype=w.ATOM
user32.CreateWindowExW.argtypes=[w.DWORD,w.LPCWSTR,w.LPCWSTR,w.DWORD,ctypes.c_int,ctypes.c_int,ctypes.c_int,ctypes.c_int,w.HWND,w.HMENU,w.HINSTANCE,w.LPVOID]
user32.CreateWindowExW.restype=w.HWND
user32.DefWindowProcW.argtypes=[w.HWND,w.UINT,w.WPARAM,w.LPARAM]; user32.DefWindowProcW.restype=LRESULT
user32.SetTimer.argtypes=[w.HWND,ctypes.c_uint,ctypes.c_uint,w.LPVOID]; user32.SetTimer.restype=ctypes.c_uint
user32.UpdateLayeredWindow.argtypes=[w.HWND,w.HDC,ctypes.POINTER(POINT),ctypes.POINTER(SIZE),w.HDC,ctypes.POINTER(POINT),w.DWORD,ctypes.POINTER(BLENDFUNCTION),w.DWORD]
user32.UpdateLayeredWindow.restype=w.BOOL
user32.RegisterHotKey.argtypes=[w.HWND,ctypes.c_int,w.UINT,w.UINT]; user32.RegisterHotKey.restype=w.BOOL
user32.GetSystemMetrics.argtypes=[ctypes.c_int]; user32.GetSystemMetrics.restype=ctypes.c_int
user32.ShowWindow.argtypes=[w.HWND,ctypes.c_int]; user32.ShowWindow.restype=w.BOOL
user32.IsIconic.argtypes=[w.HWND]; user32.IsIconic.restype=w.BOOL
user32.IsWindowVisible.argtypes=[w.HWND]; user32.IsWindowVisible.restype=w.BOOL
user32.SetWindowPos.argtypes=[w.HWND,w.HWND,ctypes.c_int,ctypes.c_int,ctypes.c_int,ctypes.c_int,w.UINT]
user32.SetWindowPos.restype=w.BOOL
user32.SetForegroundWindow.argtypes=[w.HWND]; user32.SetForegroundWindow.restype=w.BOOL
user32.GetForegroundWindow.restype=w.HWND
user32.GetWindowRect.argtypes=[w.HWND,ctypes.POINTER(RECT)]; user32.GetWindowRect.restype=w.BOOL
user32.SendMessageW.argtypes=[w.HWND,w.UINT,w.WPARAM,w.LPARAM]; user32.SendMessageW.restype=LRESULT
user32.GetDlgCtrlID.argtypes=[w.HWND]; user32.GetDlgCtrlID.restype=ctypes.c_int
user32.GetDlgItem.argtypes=[w.HWND,ctypes.c_int]; user32.GetDlgItem.restype=w.HWND
user32.SetWindowTextW.argtypes=[w.HWND,w.LPCWSTR]; user32.SetWindowTextW.restype=w.BOOL
user32.GetMessageW.argtypes=[ctypes.POINTER(w.MSG),w.HWND,w.UINT,w.UINT]; user32.GetMessageW.restype=LRESULT
user32.TranslateMessage.argtypes=[ctypes.POINTER(w.MSG)]; user32.TranslateMessage.restype=w.BOOL
user32.DispatchMessageW.argtypes=[ctypes.POINTER(w.MSG)]; user32.DispatchMessageW.restype=LRESULT
gdi32.CreateCompatibleDC.argtypes=[w.HDC]; gdi32.CreateCompatibleDC.restype=w.HDC
gdi32.CreateDIBSection.argtypes=[w.HDC,ctypes.POINTER(BITMAPINFO),w.UINT,ctypes.POINTER(ctypes.c_void_p),w.HANDLE,w.DWORD]
gdi32.CreateDIBSection.restype=w.HBITMAP
gdi32.SelectObject.argtypes=[w.HDC,w.HGDIOBJ]; gdi32.SelectObject.restype=w.HGDIOBJ
gdi32.GetStockObject.argtypes=[ctypes.c_int]; gdi32.GetStockObject.restype=w.HGDIOBJ
user32.GetCursorPos.argtypes=[ctypes.POINTER(POINT)]; user32.GetCursorPos.restype=w.BOOL
user32.GetClassNameW.argtypes=[w.HWND,w.LPWSTR,ctypes.c_int]; user32.GetClassNameW.restype=ctypes.c_int
user32.SetCapture.argtypes=[w.HWND]; user32.SetCapture.restype=w.HWND
user32.ReleaseCapture.argtypes=[]; user32.ReleaseCapture.restype=w.BOOL
user32.LoadCursorW.argtypes=[w.HINSTANCE,w.LPCWSTR]; user32.LoadCursorW.restype=w.HANDLE
user32.SetCursor.argtypes=[w.HANDLE]; user32.SetCursor.restype=w.HANDLE
try:
    user32.GetWindowLongPtrW.argtypes=[w.HWND,ctypes.c_int]; user32.GetWindowLongPtrW.restype=ctypes.c_ssize_t
    user32.SetWindowLongPtrW.argtypes=[w.HWND,ctypes.c_int,ctypes.c_ssize_t]; user32.SetWindowLongPtrW.restype=ctypes.c_ssize_t
except Exception: pass

SW = user32.GetSystemMetrics(0); SH = user32.GetSystemMetrics(1)
WIN_X, WIN_Y = 0, 0
# 画布覆盖整屏，滑块调到任何位置都不会被窗口边缘裁切
WIN_W, WIN_H = SW, SH
SCALE = SW/1376.0
def sx(x): return int((x)*SCALE) - WIN_X
def sy(y): return int(y*(SH/768.0)) - WIN_Y

def fullscreen_active():
    """前台全屏程序（游戏）盖住桌面时暂停歌词渲染，避免和游戏抢 CPU。
    v1.70：桌面/任务栏（Progman / WorkerW / Shell_TrayWnd）也是满屏窗口，但它是日常操作环境，
    不能当成全屏游戏——否则一回到桌面，解锁工具条的 hover 与拖动重绘都会停摆。"""
    try:
        h=user32.GetForegroundWindow()
        if not h: return False
        try:
            buf=ctypes.create_unicode_buffer(64)
            user32.GetClassNameW(h,buf,64)
            if buf.value.lower() in ("progman","workerw","shell_traywnd","syslistview32"): return False
        except Exception: pass
        r=RECT()
        if not user32.GetWindowRect(h,ctypes.byref(r)): return False
        return r.left<=0 and r.top<=0 and r.right>=SW and r.bottom>=SH
    except Exception:
        return False

# 样式变量：由 render 每帧从 _cfg 派生（设置面板改后即时生效）
_st={"hwnd":None,"hdc":None,"hbm":None,"bits":None,"hinst":None,"set_hwnd":None,
     "key":None,"lines":[],"pos":0.0,"wall":0.0,"rate":1.0,"playing":False,"last_smtc":0,"tick":0,
     "rate_pos":None,"play_votes":[],"meta":{},
     "song_end":0.0,"smtc_frozen_since":0.0,"runaway":False,
     "style":0.45,"accent":0.0,"density":2.5,"char_dur":0.36,"lead":float(_cfg.get("lead",DEFAULT_LEAD)),
     # v1.15 自动校准提前量状态：auto_off=自动补偿量(s)，auto_lag=实测滞后中位数，auto_err=滑窗样本
     # v1.16 逐句微调：line_bias=每句句首对齐产生的显示补偿(s)，line_fix_*=逐句微调统计
     "auto_off":0.0,"auto_lag":None,"auto_err":[],"auto_sample_t":0.0,"auto_anchor_t":0.0,"auto_apply_t":0.0,
     # v1.19：收敛锁定——auto_target=已锁定的精准目标，auto_lock_n=连续同向计数，auto_locked=是否已锁定
     # v1.20：auto_snapped=本首歌是否已做过「一次性调准」（之后只走小步微调）
     "auto_target":0.0,"auto_lock_n":0,"auto_locked":False,"auto_snapped":False,
     "line_bias":0.0,"line_fix_n":0,"line_fix_last":0.0,"line_fix_sum":0.0,"auto_save_t":0.0,
     # v1.17：句尾累计停留 hold_total、当前句待调量 line_pending
     "hold_total":0.0,"hold_until":0.0,"hold_pos":0.0,"hold_last":0.0,
     "line_pending":0.0,"line_pending_done":False,
     "sync_on":True,"sync_visible":False,"sync_err":[],"frame_ms":0.0,"src":"LRC","dbg_char":("",0.0,0.0),"last_log":0.0,
     "sync_adv_seq":None,"phrase_err":0.0,"phrase_rate":1.0,"phrase_idx":-1,
     "lyric_rects":[],"drag":None,"prev_ldown":False,
     # v1.70：解锁工具条按钮命中矩形 [(x0,y0,x1,y1,action),...] 与悬停刷新
     "ui_hits":[],
     "splash":{"key":None,"start":0.0,"from_x":None,"from_y":None,"last_x":None,"last_y":None}}

def eff_lead():
    """当前生效的歌词提前量（秒）。

    v1.29：同步主线改为伺服（见 refresh_smtc）——位置直接跟随 SMTC 实时进度；
    不再叠加 auto_off / line_bias / hold_total 这些历史补丁偏移（它们会互相叠加、
    累计出整句偏差，"很多时候不在同一句"）。自动模式只保留固定的小提前量；
    手动模式（lead_auto=False）用用户滑块/Ctrl+方向键的 lead 值。
    """
    base=float(_st.get("lead",_cfg.get("lead",DEFAULT_LEAD)))
    return base+DISPLAY_AHEAD if _cfg.get("lead_auto",True) else base

# ===== v1.17 逐句微调：句尾多停一会，再进下一句 =====
# v1.16 在句首直接挪显示进度，容易看到"刚进新句就跳一下/上一句又亮一下"。
# 现在改成：句首只算出本句要调多少（line_pending），不立刻动画面；
# 本句最后一个字唱完、即将进下一句时，在句尾多停（或略少停）这段时间，
# 同时把这段停留计入 hold_total；停完显示进度自然接上，镜头连续不跳字。
LINE_FIX_STEP=0.80       # v1.20：单句句尾微调上限，原 0.35s 太小，大偏差修不动
LINE_FIX_DEAD=0.10
def _reset_line_micro():
    """切歌/跳转/复位时清掉逐句微调 + 自动校准收敛锁定的全部状态。"""
    reset_auto_lock()
    _st["line_bias"]=0.0; _st["line_fix_n"]=0; _st["line_fix_last"]=0.0; _st["line_fix_sum"]=0.0
    _st["hold_total"]=0.0; _st["hold_until"]=0.0; _st["hold_pos"]=0.0; _st["hold_last"]=0.0
    _st["line_pending"]=0.0; _st["line_pending_done"]=False

def line_micro_adjust(disp, lines, idx):
    """v1.29：逐句 hold 微调停用（偏差交给 refresh_smtc 的位置伺服统一处理）。"""
    _st["line_pending"]=0.0; _st["line_pending_done"]=False
    return 0.0
    """句首只计算本句需要的微调量，存进 line_pending，不立即改变显示进度。"""
    if not _cfg.get("lead_auto",True) or not _st.get("playing"):
        return 0.0
    es=_st.get("auto_err") or []
    if len(es)<4: return 0.0
    recent=sorted(es[-12:]); err_fast=recent[len(recent)//2]
    # 已生效补偿 = 全局 auto_off + 句首微调 line_bias - 句尾累计停留 hold_total
    comp=float(_st.get("auto_off",0.0))+float(_st.get("line_bias",0.0))-float(_st.get("hold_total",0.0))
    delta=err_fast-comp          # >0 本地落后需提前；<0 本地超前需句尾多停
    if abs(delta)<LINE_FIX_DEAD: return 0.0
    delta=max(-LINE_FIX_STEP,min(LINE_FIX_STEP,delta))
    hold=-delta                  # 待在句尾停留的量：正=多停，负=少停
    if lines and 0<=idx<len(lines) and hold>0 and idx+1<len(lines):
        # 多停不能超过本句剩余长度，否则下一句会被挤没
        hold=min(hold,max(0.0,float(lines[idx+1][0])-0.05-disp))
    if abs(hold)<0.015: return 0.0
    _st["line_pending"]=round(hold,3)
    _st["line_fix_n"]=int(_st.get("line_fix_n",0))+1
    _st["line_fix_last"]=round(hold,3)
    _st["line_fix_sum"]=round(float(_st.get("line_fix_sum",0.0))+abs(hold),3)
    return hold

def apply_line_hold(disp, boundary, t):
    """v1.29：逐句 hold 微调停用，原样返回。"""
    return disp
    d=float(_st.get("line_pending",0.0))
    if not d or _st.get("line_pending_done") or not _cfg.get("lead_auto",True):
        return disp
    # 距下一句 0.25s 以内才动手，避免提前冻结中间的字
    if disp < boundary-0.25: return disp
    _st["line_pending_done"]=True
    _st["hold_total"]=round(max(-3.0,min(3.0,float(_st.get("hold_total",0.0))+d)),3)
    _st["hold_last"]=round(d,3)
    if d>0:
        # 句尾多停 d 秒：显示进度冻结，最后一个字继续亮着；停完自然接上，画面不跳。
        _st["hold_pos"]=min(disp,boundary-0.05)
        _st["hold_until"]=t+d
        return _st["hold_pos"]
    # 需要提前：句尾少停 |d| 秒，下一句提前一点进入
    _st["hold_until"]=t
    _st["hold_pos"]=0.0
    return disp-d

def _end_stale(e):
    """v1.46：切歌后 QQ 音乐通过 SMTC 上报的 end 会滞留在上一首时长（实测可持续整首），
    拿它做时长指纹消歧会选到同名错版/无歌词版本。新歌尚未拿到可信时长(song_end<=0)
    且上报值与上一首时长一致 → 判为旧值不可信。"""
    try:
        se=float(_st.get("song_end",0.0) or 0.0)
        ep=float(_st.get("end_prev",0.0) or 0.0)
        return se<=0.0 and ep>0.0 and abs(float(e)-ep)<0.6
    except Exception:
        return False

def refresh_smtc():
    """v1.29 同步主线：读 SMTC 快照 → 伺服本地进度 → 维护播放状态与歌词。

    核心变化（针对"很多时候不在同一句"）：
      1. SMTC 高频采样（0.12s）替代旧版 6~13s 一次；
      2. 误差按大小分级处理：小误差调速度平滑追平（不跳字）；中误差分步微调（每次 ≤0.3s）；
         大误差连续两次同向确认才硬对齐（防止单次误报把歌词拽飞）；SMTC 卡住不推进而音乐在响时
         忽略该读数（保住本地推进）；
      3. 暂停/恢复时冻结/续接基准，绝不把暂停时长累加进进度（旧版暂停后恢复会一口气飞到曲末）；
      4. 切歌时不再用可能还是上一首的 pos/end 锚定；时长稳定后才用于取词版本消歧。
    """
    pb=get_playback(); now=time.monotonic()
    if pb and pb.get("title"):
        key=pb["title"].strip().lower()
        prev_pos=_st.get("smtc_pos")
        dp=(pb["pos"]-prev_pos) if prev_pos is not None else None
        votes=_st["play_votes"]
        if prev_pos is not None:
            if dp>0.05:
                votes.append((now,1.0))          # 明确前进 → 投播放票
            elif dp<-0.5:
                votes.append((now,1.0))          # 回退=切歌/跳转 → 按播放处理
            elif dp is None or dp>=-0.5:
                votes.append((now,0.0))          # 停滞，不表态
        while votes and now-votes[0][0]>3.0: votes.pop(0)
        advanced=sum(v for _,v in votes)
        status=pb["status"]
        live=audio_is_live()
        if live is True:
            playing=True
            _st["live_off_since"]=0.0
        elif live is False:
            if not _st.get("live_off_since"): _st["live_off_since"]=now
        else:
            _st["live_off_since"]=0.0
        off_for=now-float(_st.get("live_off_since",0.0)) if _st.get("live_off_since") else 0.0
        # v1.53 暂停修复：SMTC 明确报 PAUSED(5) 时，以 SMTC 为准，立刻冻结；
        # 旧逻辑是 "live is True → playing=True" 一刀切，暂停时环回底噪（实测中位数 0.011、偶发 0.19）
        # 被当成在播，playing 恒 True，cur_pos() 继续累加 → 暂停后歌词继续走、海浪/墨迹还在动。
        # 这里只保留极短暂的防抖：连续两帧(≈0.24s)都是 PAUSED 才切到暂停，避免状态瞬时抖动。
        # PLAYING(4) 仍按能量优先：扬声器确实在响就继续推进（防 SMTC 卡死）。
        playing=bool(_st.get("playing",False))   # 默认沿用上一帧状态，下面按 SMTC 状态重判
        if status == 5:
            _st["pause_seen"] = int(_st.get("pause_seen", 0)) + 1
            if _st["pause_seen"] >= 2:
                playing = False
        else:
            _st["pause_seen"] = 0
            if status == 4:
                # 播放中：能量在响 → 在播；SMTC 报 PLAYING 但能量长时间静音(>3s)且进度没前进 → 视为暂停
                if live is True:
                    playing = True
                elif live is False and off_for >= 3.0 and advanced <= 0:
                    playing = False
                elif live is None:
                    playing = True if advanced > 0 else _st.get("playing", False)
                else:
                    playing = _st.get("playing", False) if advanced > 0 else (live is not False)
            elif status == 3:
                playing = True          # STOPPED 在新歌起播/切歌瞬间会出现，沿用旧逻辑
            elif advanced > 0:
                playing = True
            else:
                playing = False
        was_playing=bool(_st.get("playing",False))
        base=pb["wall"] if pb["wall"]>0 else now
        # ---------- 切歌 ----------
        if key!=_st["key"]:
            _cold=_st["key"] in (None,"","__none__")   # 冷启动（不是从别的歌切过来）
            # v1.48：切歌后 QQ 音乐 SMTC 的 title/end/position 是分步更新的，先报出的
            # 位置常是上一首的（如 87s/185s、或把旧位置当新歌时间轴的"伪刷新"），
            # 约 10~25s 后才给出新歌真实时间轴。非冷启动切歌一律先进入"时间轴未可信"
            # 状态：本地从 0 正常推进，只有上报位置通过合理性校验（见伺服分支）才采用。
            _st["tl_stale"]=not _cold
            _st["key"]=key; _st["lines"]=[]
            # 切歌瞬间的 pb.pos/pb.end 可能还是上一首的：只有明显像新歌开头的 pos 才采用；
            # 冷启动时 SMTC 已稳定，直接采用它当前的位置（暂停在中段也能正确显示所在句）。
            pos0=float(pb["pos"] or 0.0)
            e0=float(pb.get("end",0.0) or 0.0)
            if _st["tl_stale"]:
                _st["pos"]=0.0                       # 时间轴还是旧歌的：新歌从头本地推进
            elif _cold and 0.0<=pos0<=max(1.0,e0-1.0):
                _st["pos"]=pos0
            else:
                _st["pos"]=pos0 if 0.0<=pos0<=12.0 else 0.0
            _st["wall"]=base; _st["rate"]=1.0
            _st["smtc_pos"]=pos0; _st["smtc_wall"]=base
            _st["end_prev"]=float(_st.get("last_end",0.0) or _st.get("song_end",0.0) or 0.0)   # v1.46：记住上一首时长用于识别滞后旧值
            _st["song_end"]=0.0                    # 等时长稳定后再填（见下）
            _st["runaway"]=False
            _st["play_votes"]=[]                   # 不预投播放票（否则暂停态冷启动也会空走 3 秒）
            _st["key_t0"]=now
            _st["meta"]=dict(_meta_cache.get(key) or {})
            _st["auto_off"]=0.0; _st["auto_lag"]=None; _st["auto_err"]=[]
            _st["hard_sgn"]=0; _st["hard_t"]=0.0
            _st["last_snap_wall"]=pb["wall"]
            _st["splash"]["key"]=None
            _reset_line_micro()
        else:
            # ---------- 平时：只在有新 SMTC 快照时做伺服 ----------
            if pb["wall"] and pb["wall"]!=_st.get("last_snap_wall",0):
                _st["last_snap_wall"]=pb["wall"]
                e2=float(pb.get("end",0.0) or 0.0)
                if e2 and 20.0<=e2<=1800.0 and not _end_stale(e2):
                    se=float(_st.get("song_end",0.0) or 0.0)
                    if se<=0.0 or abs(se-e2)>0.5:
                        _st["song_end"]=e2
                        _st["end_prev"]=0.0     # v1.46：已拿到可信时长，清除旧值标记
                        if _st.get("runaway"):
                            try:
                                if _st["pos"]+(now-_st["wall"])*_st.get("rate",1.0)<e2-1.0:
                                    _st["runaway"]=False
                            except Exception: pass
                back=(prev_pos is not None and float(pb["pos"])<prev_pos-0.5)
                if playing and _st.get("tl_stale"):
                    # v1.48：合理性校验——新歌刚切过来，真实位置不可能超过"切歌后经过时长+6s"；
                    # 上一首的残留位置/伪刷新值都远大于该上限，直接拒收、本地继续匀速推进。
                    # 超过 30s 仍未通过则恢复信任（兜底：例如用户切歌后马上拖动进度条）。
                    el_sw=max(0.0, now-float(_st.get("key_t0",now)))
                    cur_pos=float(pb["pos"] or 0.0)
                    cur_raw=float(pb.get("raw_pos",cur_pos) or 0.0)
                    plausible=((cur_pos<=el_sw+6.0 and cur_raw<=el_sw+6.0) if el_sw<=30.0 else True)
                    if plausible:
                        pred_now=float(_st["pos"])+max(0.0, base-float(_st.get("wall",base)))*float(_st.get("rate",1.0))
                        _st["tl_stale"]=False
                        _st["pos"]=cur_pos; _st["wall"]=base
                        _st["rate"]=1.0; _st["hard_sgn"]=0
                        if abs(cur_pos-pred_now)>0.8 or abs(pred_now-cur_pos)>0.8:
                            _reset_line_micro()
                        _diag("时间轴生效 key=%r pos=%.1f 本地=%.1f 切歌后=%.1fs" % (_st["key"], cur_pos, pred_now, el_sw))
                    else:
                        elapsed=max(0.0, base-float(_st.get("wall",base)))
                        _st["pos"]=float(_st["pos"])+elapsed*float(_st.get("rate",1.0))
                        _st["wall"]=base; _st["rate"]=1.0
                elif playing:
                    # v1.40：SMTC 快照已按 last_updated_time 推导成"此刻"的真实位置
                    # （见 _smtc_true_pos/_smtc_refine），每 ~0.12s 一次且与新建 manager 一致到 ~10ms。
                    # 不再需要"等两次确认才敢对齐"：大偏差（拖进度/卡顿恢复/seek）立即对齐，
                    # 小偏差用 0.6 权重吸收抖动，两次快照之间由本地时钟按 1.0 插值。
                    elapsed=max(0.0, base-float(_st.get("wall",base)))
                    pred=float(_st["pos"])+elapsed*float(_st.get("rate",1.0))
                    err=float(pb["pos"])-pred
                    if abs(err)<1.0:
                        _st["sync_err"].append(abs(err))
                        if len(_st["sync_err"])>120: _st["sync_err"].pop(0)
                    if back or err>0.8 or err<-0.45:
                        # 明显错位：立刻回到精确位置（不跨句/不拖字）
                        _st["pos"]=float(pb["pos"]); _st["wall"]=base
                        _st["rate"]=1.0; _st["hard_sgn"]=0
                        if abs(err)>1.5 or back: _st["sync_err"]=[]; _reset_line_micro()
                    else:
                        _st["pos"]=pred+err*0.6; _st["wall"]=base
                        _st["rate"]=1.0; _st["hard_sgn"]=0
                else:
                    _st["hard_sgn"]=0
        # ---------- 播放/暂停切换：冻结/续接基准，暂停时长绝不累加 ----------
        if playing!=was_playing:
            if playing:
                curp=float(_st["pos"])
                if was_playing:
                    curp=curp+max(0.0,now-float(_st.get("wall",now)))*float(_st.get("rate",1.0))
                if prev_pos is not None and abs(float(pb["pos"])-curp)<1.0:
                    curp=float(pb["pos"])
                _st["pos"]=max(0.0,curp); _st["wall"]=now; _st["rate"]=1.0
            else:
                curp=float(_st["pos"])
                if was_playing:
                    curp=curp+max(0.0,now-float(_st.get("wall",now)))*float(_st.get("rate",1.0))
                # 暂停/停止时播放器上报的 pos 是静止可信的；用它回拨掉"静音判定粘性"多走的 1~2 秒
                pbp=float(pb["pos"] or 0.0)
                if status in (4,5) and abs(pbp-curp)<=4.0:
                    curp=pbp
                _st["pos"]=max(0.0,curp); _st["wall"]=now; _st["rate"]=1.0
            _reset_line_micro()
        elif not playing:
            _st["wall"]=now
            # v1.53：暂停期间若 SMTC 上报的位置发生跳变（用户拖进度条/点歌词跳转），跟随它，
            # 这样暂停时歌词停在新位置而不是继续用暂停前的旧位置。只有偏差>0.4s 才跟，防抖动。
            try:
                pbp2=float(pb["pos"] or 0.0)
                if status in (4,5) and pbp2>=0.0 and abs(pbp2-float(_st["pos"]))>0.4:
                    _st["pos"]=pbp2
            except Exception: pass
        _st["playing"]=playing
        _st["smtc_pos"]=float(pb["pos"] or 0.0)
        _st["last_lut"]=float(pb.get("lut",0.0) or 0.0)          # v1.46：供切歌时识别时间轴是否已刷新
        _st["last_raw"]=float(pb.get("raw_pos",pb.get("pos",0.0)) or 0.0)
        _e_last=float(pb.get("end",0.0) or 0.0)
        if 20.0<=_e_last<=1800.0: _st["last_end"]=_e_last
        # ---------- 取词 / 元信息 ----------
        apply_monitor_advance()
        # 切歌 0.8s 内不取词（此刻 pb 的 end 可能还是上一首时长，会把错版本写进缓存）；之后用稳定时长消歧
        if now-float(_st.get("key_t0",0.0))>=0.8:
            end_for_fetch=0.0
            e3=float(pb.get("end",0.0) or 0.0)
            if e3 and 20.0<=e3<=1800.0 and not _end_stale(e3): end_for_fetch=e3
            elif float(_st.get("song_end",0.0) or 0.0)>0: end_for_fetch=float(_st["song_end"])
            get_lyric_async(key, pb["title"], pb["artist"], end_for_fetch)
        _lines_now=None
        with _lock:
            m=dict(_meta_cache.get(key) or {})
            if _cache.get(key): _lines_now=_cache[key]
        m["title"]=m.get("title") or pb["title"]
        m["artist"]=m.get("artist") or pb["artist"]
        m["source"]=pb.get("source") or m.get("source") or ""
        _st["meta"]=m
        # v1.41：_cache 的读取与耗时/会再拿 _lock 的操作全部放到锁外（_lock 不可重入，
        # 在锁内调用 _qrc_upgrade_async 会自锁死主线程 → 画面停在最后一首歌不动）。
        if _lines_now:
            lines=_lines_now
            if lines is not _st["lines"]:
                _st["lines"]=lines
                sty,acc,den=analyze_style(lines)
                _st["style"],_st["accent"],_st["density"]=sty,acc,den
            _uni_raw=_cts_is_uniform(lines)
            _uniform=_uni_raw and key not in _qrc_done
            new_src="QRC" if (lines and not _uniform) else "LRC"
            if _st.get("src")!=new_src: _st["src"]=new_src
            if _uniform:
                # v1.40：缓存里只是"按字均分"的兜底时间轴 → 后台补抓 QRC 逐字时间并热替换
                _qrc_upgrade_async(key, pb["title"], pb["artist"],
                                   float(pb.get("end",0.0) or 0.0) or float(_st.get("song_end",0.0) or 0.0))
    else:
        _st["playing"]=False
        if _st["key"]!="__none__":
            _st["key"]="__none__"; _st["lines"]=[]
            _st["splash"]["key"]=None

def cur_pos():
    # 本地时钟匀速推进为主：SMTC 不逐字上报，两次上报之间的字靠这里按 QRC 时间轴自己排着亮。
    # rate 是对上报偏差的温和修正（默认1.0），不跳位置，只微调快慢。
    # phrase_rate 是句级微调：上一句结束时若发现偏差，下一句用略微加快/放慢的字速逐步追平，
    # 句首生效、句内恒定，避免句中跳字。
    p=_st["pos"]
    if _st["playing"]: p+=(time.monotonic()-_st["wall"])*_st["rate"]*_st.get("phrase_rate",1.0)
    # ===== v1.10 跑飞护栏 =====
    # 场景：QQ音乐 SMTC timeline 卡死(实测冻在134.3s不动)，但扬声器音频能量一直>0，
    # 于是 playing 恒为 True，"音频响时不信 SMTC 卡死值"的保护让本地时钟无限累加，
    # 几小时后 pos 冲到 448s(歌曲仅223s)，idx 越过全部歌词行→字散乱、进度条显示 7:53。
    # 修复：本地进度不得超过"歌曲时长+合理尾翻(3s)"。一旦越界即判定跑飞并锁定，
    # 本地基准冻结在曲末(不再累加)；直到 SMTC 上报恢复(进度前进/切歌)才解锁，
    # 避免在卡死的旧 pos 与曲末之间来回跳。
    end=_st.get("song_end",0.0)
    if end>0 and p>end+3.0:
        if not _st.get("runaway"):
            # 首次越界：锁定并把本地基准冻结在曲末前，避免越唱越远
            anchor=max(0.0,end-0.5)
            _st["pos"]=anchor
            _st["wall"]=time.monotonic()
            _st["rate"]=1.0
            _st["phrase_rate"]=1.0
            _reset_line_micro()
            _st["runaway"]=True
            try: _diag("进度跑飞已钳制 song_end=%.1f frozen_smtc=%.1f" % (end,_st.get("smtc_pos",0.0)))
            except Exception: pass
        return max(0.0,end-0.5)   # 锁定期间始终返回曲末，不再累加
    return p

def _snap_cts(ln):
    """v1.70：把某句的 QRC 逐字时间取成可 JSON 化的 [[起始秒, 时长秒], ...]，没有则 []。"""
    try:
        if ln is None or len(ln)<=2: return []
        cc=ln[2]
        if not cc: return []
        return [[round(float(st),2), round(float(du),2)] for st,du in cc]
    except Exception:
        return []

def lyric_snapshot(pos=None):
    """v1.68：给控制台「两行歌词」组件提供当前句 / 下一句 / 已唱字数 / 句内进度。
    返回字段：cur 当前句、next 下一句、idx 当前句序号、total 当前句字数（不含空格）、
    lit 已唱字数（整字）、prog 已唱进度（含当前字小数，用于 120ms 软填充）、cps 本句平均字速、
    t0/t1 本句起点与下一句起点、sing_end 本句最后一个字唱完的时刻、wait 距下一句秒数、
    phase=sing|interlude|outro|wait、playing、pos、ts（快照 Unix 时间，客户端据此外推）。
    v1.70：补 cts=当前句逐字绝对时间 [[st,du],...]、next_cts=下一句逐字时间、next2=下下句文本；
    控制台用它们按真实字时逐字连续渐变，并在 pos 跨过 t1 时本地即时接上下一句（不等 /state 轮询）。"""
    try:
        lines=_st.get("lines") or []
        if pos is None: pos=cur_pos()
        pos=float(pos or 0.0)
        playing=bool(_st.get("playing"))
        base={"cur":"","next":"","next2":"","idx":-1,"total":0,"lit":0,"prog":0.0,"cps":0.0,
              "t0":0.0,"t1":0.0,"sing_end":0.0,"wait":0.0,"phase":"wait",
              "cts":[],"next_cts":[],
              "playing":playing,"pos":round(pos,2),"ts":time.time()}
        if not lines:
            return base
        idx=-1
        for i,item in enumerate(lines):
            if float(item[0])<=pos: idx=i
            else: break
        # 第一句之前（前奏 / 暂停在开头）
        if idx<0:
            t1=float(lines[0][0])
            base.update({"next":str(lines[0][1] or ""),"next_cts":_snap_cts(lines[0]),
                         "next2":(str(lines[1][1] or "") if len(lines)>1 else ""),
                         "t1":round(t1,2),
                         "wait":round(max(0.0,t1-pos),1),
                         "phase":("interlude" if (playing and t1-pos>0.2) else "wait")})
            return base
        cur=lines[idx]; nxt=lines[idx+1] if idx+1<len(lines) else None
        nxt2=lines[idx+2] if idx+2<len(lines) else None
        txt=str(cur[1] or "")
        chars=[c for c in txt if not c.isspace()]
        cts=cur[2] if len(cur)>2 and cur[2] else None
        line_t=float(cur[0]); line_dur=float(cur[3]) if len(cur)>3 and cur[3] else 0.0
        nxt_t=float(nxt[0]) if nxt is not None else line_t+max(line_dur,4.0)
        if cts:
            lit=0; prog=0.0; sing_end=line_t
            for k,(st,du) in enumerate(cts):
                st=float(st); du=float(du) if du and float(du)>0 else 0.25
                sing_end=max(sing_end,st+du)
                if pos>=st+du: lit=k+1; prog=float(k+1)
                elif pos>=st:
                    lit=k; prog=k+(pos-st)/du; break
                else:
                    break
        else:
            span=max(nxt_t-line_t,0.5)
            sing_end=(line_t+line_dur) if line_dur>0 else nxt_t
            lit=int((pos-line_t)/span*len(chars)) if (pos>=line_t and chars) else 0
            prog=max(0.0,min(float(len(chars)),(pos-line_t)/span*len(chars))) if chars else 0.0
        total=len(chars)
        lit=max(0,min(int(lit),total)); prog=max(0.0,min(float(total),float(prog)))
        # 句间长空档（≥3.5s）才进入「间奏」，短气口仍保留上一句，避免每句唱完就闪空
        if nxt is not None and pos>=sing_end and (nxt_t-sing_end)>=3.5 and (nxt_t-pos)>0.35:
            base.update({"next":str(nxt[1] or ""),"next_cts":_snap_cts(nxt),
                         "next2":(str(nxt2[1] or "") if nxt2 is not None else ""),
                         "idx":idx,"t0":round(sing_end,2),"t1":round(nxt_t,2),
                         "sing_end":round(sing_end,2),"wait":round(max(0.0,nxt_t-pos),1),
                         "phase":"interlude"})
            return base
        if nxt is None and pos>=sing_end:
            base.update({"idx":idx,"t0":round(line_t,2),"t1":round(nxt_t,2),
                         "sing_end":round(sing_end,2),"phase":"outro"})
            return base
        cps=(float(total)/max(0.4,sing_end-line_t)) if total else 0.0
        base.update({"cur":txt,"next":(str(nxt[1] or "") if nxt is not None else ""),
                     "next2":(str(nxt2[1] or "") if nxt2 is not None else ""),
                     "idx":idx,"total":total,"lit":lit,"prog":round(prog,2),
                     "cts":_snap_cts(cur),
                     "next_cts":(_snap_cts(nxt) if nxt is not None else []),
                     "cps":round(cps,3),"t0":round(line_t,2),"t1":round(nxt_t,2),
                     "sing_end":round(sing_end,2),"wait":round(max(0.0,nxt_t-pos),1),
                     "phase":"sing"})
        return base
    except Exception:
        return {"cur":"","next":"","next2":"","idx":-1,"total":0,"lit":0,"prog":0.0,"cps":0.0,
                "t0":0.0,"t1":0.0,"sing_end":0.0,"wait":0.0,"phase":"wait","cts":[],"next_cts":[],
                "playing":bool(_st.get("playing")),"pos":0.0,"ts":time.time()}

def write_song_meta(_pb=None, fast=False):
    """v1.68：把歌曲元信息+进度+歌词快照写进 song_meta.json（供统一监测 /state 透传给控制台）。"""
    try:
        if _pb is None: _pb=get_playback() or {}
        _meta=dict(_st.get("meta") or {})
        ch=_st["dbg_char"][0] if _st.get("dbg_char") else ""
        _meta.update({
            "pos": round(cur_pos(),2),
            "duration": round(float(_pb.get("end",0.0) or 0.0),2),
            "playing": bool(_st.get("playing")),
            "char": ch,
            "ts": time.time(),
            "lyric": lyric_snapshot(),
        })
        tmp="song_meta.json.tmp"
        with open(tmp,"w",encoding="utf-8") as mf:
            json.dump(_meta,mf,ensure_ascii=False)
        os.replace(tmp,"song_meta.json")
    except Exception:
        pass

# ================= 海浪主时钟 =================
def sea_params(wave_scale=1.0):
    s=_st["style"]; cd=max(0.10,_st["char_dur"])
    return {
        "sw_amp":  (6.4-2.2*s)*SCALE*wave_scale,
        "mid_lam": (165.0-70.0*s)*SCALE,
        "mid_amp": (2.6-0.9*s)*SCALE*wave_scale,
        "mid_per": SEA_LOOP/(1.85+0.45*s),
        "rip_lam": (86.0-34.0*s)*SCALE,
        "rip_amp": (1.1+0.8*s)*SCALE*wave_scale,
        "rip_w":   max(5.0, min(16.0, TAU/(cd*1.8))),
        "step":    max(0.18, min(0.58, 0.16+cd*0.90)),
        "cd":      cd,
    }

def line_swell(row, t, p, surge):
    a=TAU*t/SEA_LOOP + row*0.58 + 0.35
    sw=math.sin(a)
    return sw*p["sw_amp"]*(0.80+0.35*surge), sw

def wave_at(x, row, j, t, p):
    ph = j*p["step"] + row*0.62
    mid = math.sin(x/p["mid_lam"] + TAU*t/p["mid_per"] + ph*0.77)
    rip = math.sin(x/p["rip_lam"] + t*p["rip_w"]      + ph*1.31)
    y = mid*p["mid_amp"] + rip*p["rip_amp"]
    crest = 0.52*mid + 0.48*rip
    return y, crest

_HALO_CACHE={}   # 低分辨率柔光带缓存，避免每帧全宽大模糊
def draw_sea_halo(img, base_y, swell, t, p, surge, breath, FM, halocol, x0=None, x1=None):
    # 在 1/5 分辨率上画并模糊，再放大合成：视觉几乎无差别，但快一个数量级。
    # 关键优化：光晕只需覆盖歌词文字所在横向带，不必铺满整个 WIN_W。
    # 全宽 2048 的 resize+alpha_composite 每帧约 21ms，是卡顿主因之一。
    DS=5
    HALO_H=int(FM*2.8)+90
    if x0 is None: x0=0
    if x1 is None: x1=WIN_W
    x0=max(0,int(x0)); x1=min(WIN_W,int(x1))
    if x1-x0<8: return
    band_w=x1-x0
    lw=max(1,band_w//DS); lh=max(1,HALO_H//DS)
    yy0=FM*0.7
    halo=Image.new("RGBA",(lw,lh),(0,0,0,0))
    hd=ImageDraw.Draw(halo)
    pts=[]
    for x in range(2, lw-2, 2):
        ax=x0+x*DS+WIN_X                 # 绝对屏幕 x，波形相位保持连续
        wv,_=wave_at(ax, 2, ax/(38.0*SCALE), t, p)
        pts.append((x, (yy0+swell+wv+FM*0.45)/DS))
    if len(pts)>2:
        hd.line(pts, fill=(halocol[0],halocol[1],halocol[2],int(38+20*surge+10*breath)), width=max(1,int(12*SCALE/DS)))
    halo=halo.filter(ImageFilter.GaussianBlur(max(1,int(14*SCALE/DS))))
    a=int(0.68+0.16*breath)
    halo.putalpha(halo.getchannel("A").point(lambda v: v*a//255))
    halo=halo.resize((band_w,HALO_H),Image.Resampling.BILINEAR)
    img.alpha_composite(halo,(x0,int(base_y-yy0)))

# ================= 绘制 =================
_CH_CACHE={}
_CH_CACHE_MAX=1800
def _render_char_patch(ch,fill,stroke,glowcol,glow,scale,d,base_sz):
    """把一个字(含辉光/描边)画到紧凑小贴图；缺字自动换楷体兜底。"""
    cf=font_for(ch,base_sz)
    use_f=cf; cx_off=0.0
    if scale!=1.0:
        use_f=font_for(ch,max(6,int(base_sz*scale)))
        cx_off=(d.textlength(ch,font=cf)-d.textlength(ch,font=use_f))/2.0
    # 按字体真实 bbox 计算 padding：书法字体(龙藏体)字形下沉很深，
    # 固定 0.70*size 的 padding 会在大字号时把字底/右侧硬裁掉。
    bb=d.textbbox((0,0),ch,font=use_f,stroke_width=stroke)
    gl=7 if glow>0 else 4
    pad=int(max(-(bb[0]+cx_off), bb[2]+cx_off, -bb[1], bb[3])+gl+4)
    tmp=Image.new("RGBA",(pad*2,pad*2),(0,0,0,0))
    td=ImageDraw.Draw(tmp)
    tx=pad+cx_off
    if glow>0:
        for dx,dy,a in [(-2,0,70),(2,0,70),(0,-2,70),(0,2,70),(-3,-3,35),(3,3,35)]:
            td.text((tx+dx,pad+dy),ch,font=use_f,
                    fill=(glowcol[0],glowcol[1],glowcol[2],int(a*glow)))
    td.text((tx,pad),ch,font=use_f,fill=fill,stroke_width=stroke,stroke_fill=stroke)
    return tmp,pad

_LINE_WS={}
def _line_ws(txt, size, d):
    """按字缓存一行文字的字宽（每帧省掉几十次 getlength）。"""
    key=(str(_cfg.get("font") or ""), txt, int(size))
    it=_LINE_WS.get(key)
    if it is None:
        try: it=[d.textlength(c,font=font_for(c,int(size))) for c in txt]
        except Exception: it=[0.0]*len(txt)
        if len(_LINE_WS)>160: _LINE_WS.clear()
        _LINE_WS[key]=it
    return it

_SUB_CH={}
def _draw_ch_cached(img,ch,x,y,fill,glowcol,base_sz,sw,d):
    """副行/历史行静态字：进字形贴图缓存后直接 composite（免去每帧走 draw_ch 的 key 构造/字体查表）。"""
    key=(ch,base_sz,str(_cfg.get("font") or ""),fill if len(fill)<=4 else fill[:4],tuple(int(v) for v in glowcol[:3]),int(sw))
    it=_SUB_CH.get(key)
    if it is None:
        raw,pad=_render_char_patch(ch,fill,int(sw),glowcol,0.0,1.0,d,base_sz)
        bb=raw.getbbox()
        it=(raw.crop(bb),pad-bb[0],pad-bb[1]) if bb else (raw,pad,pad)
        if len(_SUB_CH)>1600: _SUB_CH.clear()
        _SUB_CH[key]=it
    tmp,ox,oy=it
    img.alpha_composite(tmp,(int(x-ox),int(y-oy)))

def draw_ch(d,ch,x,y,f,fill,stroke,glowcol,glow=0.0,scale=1.0,base_sz=None,stroke_w=None):
    """静态字走缓存(只光栅化一次)，当前高亮放大字逐帧画(避免缓存组合爆炸)。"""
    img=_st.get("img")
    if base_sz is None: base_sz=f.size
    cf=font_for(ch,base_sz)
    if stroke_w is None:
        sw=2 if cf.size>int(_cfg["sub"]*SCALE*1.2) else 1
    else:
        sw=max(1,int(stroke_w))
    dynamic=(scale>1.06 or glow>0.62)
    if dynamic or img is None:
        # 当前字：连续变化，直接画到主图（用临时小图保持坐标一致）
        tmp,pad=_render_char_patch(ch,fill,sw,glowcol,glow,scale,d,base_sz)
        if img is not None: img.alpha_composite(tmp,(int(x-pad),int(y-pad)))
        else:
            use_f=cf
            if scale!=1.0:
                use_f=font_for(ch,max(6,int(base_sz*scale)))
                x=x-(d.textlength(ch,font=use_f)-d.textlength(ch,font=cf))/2.0
            if glow>0:
                for ox,oy,a in [(-2,0,70),(2,0,70),(0,-2,70),(0,2,70),(-3,-3,35),(3,3,35)]:
                    d.text((x+ox,y+oy),ch,font=use_f,fill=(glowcol[0],glowcol[1],glowcol[2],int(a*glow)))
            d.text((x,y),ch,font=use_f,fill=fill,stroke_width=sw,stroke_fill=stroke)
        return
    key=(ch,cf.path,cf.size,tuple(int(v)//6 for v in fill[:4]),sw,
         tuple(int(v)//6 for v in glowcol[:3]),int(glow*6+0.5))
    item=_CH_CACHE.get(key)
    if item is None:
        item=_render_char_patch(ch,fill,sw,glowcol,glow,1.0,d,base_sz)
        if len(_CH_CACHE)>=_CH_CACHE_MAX: _CH_CACHE.clear()
        _CH_CACHE[key]=item
    tmp,pad=item
    img.alpha_composite(tmp,(int(x-pad),int(y-pad)))

def heart_pts(cx,cy,r):
    pts=[]
    for i in range(48):
        a=TAU*i/48
        x=16*math.sin(a)**3
        y=13*math.cos(a)-5*math.cos(2*a)-2*math.cos(3*a)-math.cos(4*a)
        pts.append((cx+x*r/18.0, cy-y*r/18.0))
    return pts

def draw_heart(img,cx,cy,r,beat,tint):
    """最早版本爱心：双峰心跳 + 多层渐变 + 辉光 + 高光 + 星芒"""
    pad=int(r*3.2)+10
    patch=Image.new("RGBA",(pad*2,pad*2),(0,0,0,0))
    pd=ImageDraw.Draw(patch); pc=(pad,pad)
    c=tint
    layers=[(1.42,(c[0],c[1],c[2],55)),(1.18,(c[0],c[1],c[2],105)),
            (1.00,(c[0],c[1],c[2],205)),(0.80,(235,248,255,232)),(0.55,(255,255,255,250))]
    for sc,col in layers:
        pd.polygon(heart_pts(pc[0],pc[1],r*sc),fill=col)
    pd.ellipse([pc[0]-r*0.55,pc[1]-r*0.62,pc[0]-r*0.12,pc[1]-r*0.28],
               fill=(255,255,255,150))
    glow=patch.filter(ImageFilter.GaussianBlur(max(2,int(r*0.45))))
    glow.putalpha(glow.getchannel("A").point(lambda a:int(a*0.55)))
    img.alpha_composite(glow,(int(cx-pad),int(cy-pad)))
    img.alpha_composite(patch,(int(cx-pad),int(cy-pad)))
    d=ImageDraw.Draw(img)
    tw=0.5+0.5*math.sin(beat*3.0)
    for sgn in (-1,1):
        sx_=cx+sgn*r*1.8; sy_=cy-r*0.35; L=r*0.55*(0.7+0.3*tw)
        d.line([sx_-L,sy_,sx_+L,sy_],fill=(190,240,255,int(120+100*tw)),width=2)
        d.line([sx_,sy_-L,sx_,sy_+L],fill=(190,240,255,int(120+100*tw)),width=2)

# ================= 美术皮肤 v1.05（月白墨韵 / 海面琉璃） =================
_SKIN_HEADER={"key":None,"val":None}

def _ease_out_back(u):
    u=max(0.0,min(1.0,u)); c1=1.70158; c3=c1+1.0
    return 1.0+c3*(u-1.0)**3+c1*(u-1.0)**2

def _skin_header_patch(meta, skin, S):
    """歌曲信息头：眉题 + 歌名 + 歌手胶囊/朱砂印 + 词曲编曲，离屏预渲染后缓存。"""
    song=(meta.get("songname") or meta.get("title") or "").strip()
    artist=(meta.get("artist") or "").strip()
    credits=[]
    for k in ("作词","作曲","编曲"):
        if meta.get(k): credits.append(k+" "+str(meta[k]))
    cr="    ".join(credits)
    if not (song or artist): return None
    layout=_cfg.get("layout","classic")
    if layout not in ("classic","scroll","minimal"): layout="classic"
    seal_cfg=str(_cfg.get("seal") or "").strip()[:2]
    key=(song,artist,cr,skin,_cfg.get("font"),_cfg.get("theme"),layout,seal_cfg,round(float(S),2))
    if _SKIN_HEADER.get("key")==key: return _SKIN_HEADER.get("val")
    L=lambda v:int(round(v*S))
    pw,ph=max(8,L(1040)),max(8,L(210))
    patch=Image.new("RGBA",(pw,ph),(0,0,0,0))
    pd=ImageDraw.Draw(patch)
    # ---- v1.27 卷轴版式：左侧题签竖条（引首章位置），文字整体右移 ----
    ox=0
    if layout=="scroll":
        ox=L(54)
        bx0,by0,bx1,by1=L(8),L(2),L(46),L(176)
        if skin=="moon": sc_=(184,44,34,226); sc_t=(255,246,232,248); sc_l=(255,240,220,150)
        elif skin=="glass": sc_=(14,48,92,220); sc_t=(240,249,255,250); sc_l=(255,226,168,190)
        else:
            _sp=_lumen_spec(); sc_=_sp["accent"]+(236,); sc_t=(255,250,242,250); sc_l=_sp["star"]+(160,)
        pd.rounded_rectangle([bx0,by0,bx1,by1],radius=max(2,L(4)),fill=sc_)
        pd.rounded_rectangle([bx0+L(4),by0+L(4),bx1-L(4),by1-L(4)],radius=max(1,L(2)),outline=sc_l,width=max(1,int(round(1.2*S))))
        if skin=="moon": tname="月白墨韵"
        elif skin=="glass": tname="海面琉璃"
        else: tname=_lumen_spec()["eyebrow"].split("·")[0].strip()
        f_vn=font(21); vc=len(tname); ty=by0+L(14)
        for chx in tname:
            bb=pd.textbbox((0,0),chx,font=f_vn)
            pd.text(((bx0+bx1)/2.0-(bb[2]-bb[0])/2.0-bb[0], ty-bb[1]), chx, font=f_vn, fill=sc_t)
            ty+=L(24)
    # ---- 眉题 ----
    spec=_lumen_spec() if skin=="lumen" else None
    if skin=="lumen":
        eb=spec["eyebrow"]; eb_col=spec["line"]+(236,); eb_x=L(2)+ox
    elif skin=="glass":
        eb="正在播放  ·  NOW PLAYING"; eb_col=(255,228,182,234); eb_x=L(26)
        sx0,sy0,sr=L(12),L(16),L(6)
        pts=[]
        for i in range(8):
            ang=-math.pi/2+i*math.pi/4.0
            rr=sr if i%2==0 else sr*0.22
            pts.append((sx0+math.cos(ang)*rr, sy0+math.sin(ang)*rr))
        pd.polygon(pts,fill=(255,232,186,236))
    elif skin=="moon":
        eb="月白墨韵  ·  一纸江湖"; eb_col=(30,50,74,230); eb_x=L(2)+ox
    else:
        eb="NEON TIDE  ·  NOW PLAYING"; eb_col=(124,236,255,230); eb_x=L(4)
    f_eb=font(16)
    eb_sw=None if skin in ("moon","lumen") else max(1,int(round(0.9*S)))
    if layout!="minimal":
        if eb_sw:
            pd.text((eb_x,L(5)), eb, font=f_eb, fill=eb_col, stroke_width=eb_sw,
                    stroke_fill=(4,24,50,150) if skin=="glass" else (0,0,16,160))
        else:
            pd.text((eb_x,L(5)), eb, font=f_eb, fill=eb_col)
    # ---- 歌名 ----
    f_t=font(66); t_xy=(L(2),L(44))
    tl=Image.new("RGBA",(pw,ph),(0,0,0,0)); td=ImageDraw.Draw(tl)
    if skin=="glass":
        sw=max(1,int(round(2.2*S)))
        td.text(t_xy, song, font=f_t, fill=(246,252,255,255), stroke_width=sw, stroke_fill=(8,42,88,228))
        gl=tl.filter(ImageFilter.GaussianBlur(max(2,int(round(8*S)))))
        r_,g_,b_,a_=gl.split(); a_=a_.point(lambda v:int(v*0.55))
        gl=Image.merge("RGBA",(r_.point(lambda v:120),g_.point(lambda v:204),b_.point(lambda v:255),a_))
        patch.alpha_composite(gl); patch.alpha_composite(tl)
        title_w=td.textlength(song,font=f_t)
    elif skin in ("moon","lumen"):
        t_ink=(18,34,52,248) if skin=="moon" else spec["ink"]+(250,)
        t_glow=(255,247,232) if skin=="moon" else spec["star"]
        seal_col=(184,44,34,240) if skin=="moon" else spec["accent"]+(240,)
        seal_ch=seal_cfg or ("浪" if skin=="moon" else spec["seal"])
        t_xy=(L(2)+ox,L(44))
        if skin=="lumen":
            td.text(t_xy, song, font=f_t, fill=(255,252,246,250), stroke_width=max(1,int(round(2.0*S))),
                    stroke_fill=spec["ink"]+(235,))
        else:
            td.text(t_xy, song, font=f_t, fill=t_ink)
        gl=tl.filter(ImageFilter.GaussianBlur(max(2,int(round(9*S)))))
        r_,g_,b_,a_=gl.split(); a_=a_.point(lambda v:int(v*0.72))
        gl=Image.merge("RGBA",(r_.point(lambda v:t_glow[0]),g_.point(lambda v:t_glow[1]),b_.point(lambda v:t_glow[2]),a_))
        patch.alpha_composite(gl); patch.alpha_composite(tl)
        title_w=td.textlength(song,font=f_t)
        # 朱砂/主题色印章（印文可自定义 1~2 字）
        ss=L(46); sx0=int(L(2)+ox+title_w+L(16)); sy0=L(48)
        sp=Image.new("RGBA",(ss+16,ss+16),(0,0,0,0)); sd=ImageDraw.Draw(sp)
        sd.rounded_rectangle([8,8,8+ss,8+ss],radius=max(2,int(ss*0.16)),fill=seal_col)
        sd.rounded_rectangle([8+int(ss*0.12),8+int(ss*0.12),8+ss-int(ss*0.12),8+ss-int(ss*0.12)],
                             radius=max(2,int(ss*0.10)),outline=(255,250,242,165),width=max(1,int(round(1.4*S))))
        if len(seal_ch)>=2:
            f_seal=font(25); tb=sd.textbbox((0,0),seal_ch,font=f_seal)
            sd.text((8+ss/2-(tb[2]-tb[0])/2-tb[0], 8+ss/2-(tb[3]-tb[1])/2-tb[1]),seal_ch,font=f_seal,fill=(255,250,242,248))
        else:
            f_seal=font(34); tb=sd.textbbox((0,0),seal_ch or "浪",font=f_seal)
            sd.text((8+ss/2-(tb[2]-tb[0])/2-tb[0], 8+ss/2-(tb[3]-tb[1])/2-tb[1]),seal_ch or "浪",font=f_seal,fill=(255,250,242,248))
        sp=sp.rotate(-4,resample=Image.Resampling.BICUBIC,expand=False)
        if sx0-8>=0 and sx0-8+sp.width<=patch.size[0] and sy0-8>=0 and sy0-8+sp.height<=patch.size[1]:
            patch.alpha_composite(sp,(sx0-8,sy0-8))
    else:
        td.text((L(4),L(44)), song, font=f_t, fill=(255,86,214,155))
        td.text(t_xy, song, font=f_t, fill=(170,246,255,255))
        gl=tl.filter(ImageFilter.GaussianBlur(max(2,int(round(9*S)))))
        r_,g_,b_,a_=gl.split(); a_=a_.point(lambda v:int(v*0.55))
        gl=Image.merge("RGBA",(r_.point(lambda v:255),g_.point(lambda v:80),b_.point(lambda v:210),a_))
        patch.alpha_composite(gl); patch.alpha_composite(tl)
        title_w=td.textlength(song,font=f_t)
        # 两条霓虹细线
        pd.line([(L(4),L(132)),(L(4)+int(title_w*0.55),L(132))],fill=(110,238,255,215),width=max(1,int(round(1.6*S))))
        pd.line([(L(26),L(139)),(L(30)+int(title_w*0.72),L(139))],fill=(255,100,220,170),width=max(1,int(round(1.6*S))))
    # ---- 歌手胶囊 / 朱砂印旁署名 + 词曲编曲 ----
    f_pill=font(19); f_cr=font(17); py0=L(150); pill_h=L(36)
    if skin in ("moon","lumen"):
        u_ink=(26,46,68) if skin=="moon" else (238,240,250)
        u_acc=(184,44,34) if skin=="moon" else spec["accent"]
        if layout!="minimal":
            pd.line([(L(4)+ox,L(136)),(L(150)+ox,L(136))],fill=u_ink+(160,),width=max(1,int(round(1.4*S))))
            pd.ellipse([L(153)+ox,L(130),L(153)+ox+L(11),L(130)+L(11)],fill=u_acc+(232,))
        x=L(4)+ox; y=L(154)
        if artist:
            f_a=font(20)
            pd.text((x,y), artist, font=f_a, fill=u_ink+(246,)); x+=int(pd.textlength(artist,font=f_a)+L(16))
        if cr and layout!="minimal":
            pd.text((x,L(159)), cr, font=f_cr, fill=u_ink+(234,))
    else:
        ptw=pd.textlength(artist,font=f_pill) if artist else 0
        pill_w=int(ptw+L(34))
        if skin=="glass":
            pd.rounded_rectangle([L(4),py0,L(4)+pill_w,py0+pill_h],radius=pill_h//2,
                                 fill=(14,48,92,195),outline=(200,232,255,220),width=max(1,int(round(1.4*S))))
            p_fill=(240,249,255,250); c_fill=(216,236,252,240)
        else:
            pd.rounded_rectangle([L(4),py0,L(4)+pill_w,py0+pill_h],radius=pill_h//2,
                                 fill=(10,14,50,70),outline=(255,110,226,210),width=max(1,int(round(1.4*S))))
            p_fill=(255,226,250,250); c_fill=(178,222,252,232)
        if artist:
            pd.text((L(4)+L(17),py0+L(7)), artist, font=f_pill, fill=p_fill)
        if cr:
            if skin=="glass":
                pd.text((L(4)+pill_w+L(16),py0+L(8)), cr, font=f_cr, fill=c_fill,
                        stroke_width=max(1,int(round(1.0*S))), stroke_fill=(4,26,54,178))
            else:
                pd.text((L(4)+pill_w+L(16),py0+L(8)), cr, font=f_cr, fill=c_fill)
    if layout=="scroll":
        # 卷轴版式：底部一条装裱细线（金/朱砂）
        lc=(184,44,34,120) if skin=="moon" else (spec["accent"]+(120,) if skin=="lumen" else (255,226,168,120))
        pd.line([(L(8),L(190)),(L(1000),L(190))],fill=lc,width=max(1,int(round(1.2*S))))
    val=(patch,-L(2),-L(4))
    _SKIN_HEADER["key"]=key; _SKIN_HEADER["val"]=val
    return val

_GLYPH_BOT={}
def _glyph_bottom_px(base_sz):
    """当前字体字形实际墨迹底端（相对 draw 传入 y 的偏移，px）。带缓存。"""
    key=(_cfg.get("font"),int(base_sz))
    v=_GLYPH_BOT.get(key)
    if v is None:
        try:
            sz=int(base_sz); f=font_for("国",sz)
            y0=int(sz*0.22); im=Image.new("L",(sz*7,sz*3),0)
            ImageDraw.Draw(im).text((2,y0),"国缘诀轮回",font=f,fill=255)
            bb=im.getbbox(); v=((bb[3]-y0) if bb else sz*1.04)/float(sz)
        except Exception:
            v=1.04
        if len(_GLYPH_BOT)>24: _GLYPH_BOT.clear()
        _GLYPH_BOT[key]=v
    return v*base_sz


def _water_ripples(img,FM,S,ccx,base_y,local):
    """海面琉璃：脚下水波涟漪（5 圈 + 上浮水珠）。"""
    if FM<8: return
    ss=2
    gb=base_y+FM*0.70
    pcy_b=min(gb+FM*0.20, base_y+FM*1.0)
    left=int(ccx-FM*1.40); top=int(base_y+FM*0.30)
    pw=int(FM*2.8); ph=int(FM*1.25)
    if pw<8 or ph<8 or left<0 or top<0 or left+pw>WIN_W or top+ph>WIN_H:
        left=max(0,left); top=max(0,top); pw=min(pw,WIN_W-left); ph=min(ph,WIN_H-top)
        if pw<8 or ph<8: return
    layer=Image.new("RGBA",(pw*ss,ph*ss),(0,0,0,0)); ld=ImageDraw.Draw(layer)
    pcx=(ccx-left)*ss; pcy=(pcy_b-top)*ss
    for k,dl in enumerate((0.0,0.12,0.27,0.44,0.62)):
        phs=local/1.18-dl
        if 0.0<=phs<=1.0:
            rx=FM*(0.20+0.64*phs)*ss; ry=rx*0.30
            a=int((1.0-phs)**1.35*(176 if k<2 else 118))
            w=max(1,int(round((2.8-1.5*phs)*S*ss)))
            col=(224,246,255) if k==0 else (184,228,254)
            ld.ellipse([pcx-rx,pcy-ry,pcx+rx,pcy+ry],outline=col+(a,),width=w)
    rr=random.Random(int(ccx*7)%997+3)
    for k in range(6):
        ang=-math.pi/2+rr.uniform(-1.25,1.25); v=FM*rr.uniform(0.62,1.05)
        t=local-k*0.02
        if t<=0: continue
        life=1.0-t/0.82
        if life<=0: continue
        px=pcx+math.cos(ang)*v*t*ss
        py=pcy+math.sin(ang)*v*t*ss+0.5*FM*1.85*t*t*ss
        rad=max(0.8,FM*rr.uniform(0.012,0.026)*ss*(0.45+0.55*life))
        a=int(205*life**0.9)
        ld.ellipse([px-rad,py-rad,px+rad,py+rad],fill=(238,249,255,a))
    layer=layer.resize((pw,ph),Image.Resampling.LANCZOS)
    img.alpha_composite(layer,(left,top))


def _ink_splashes(img,FM,S,ccx,gb,local,seed,scl=1.0,scl_y=None):
    """月白墨韵：墨滴落纸——墨晕洇开 + 手绘涟漪墨圈 + 短甩墨 + 朱砂墨滴 + 墨点/细雾。
    横向按 scl 展开，纵向按 scl_y 压扁：行距紧时变成贴字脚的扁墨涟漪，不压下一行。"""
    if FM<8: return
    sx=max(0.35,min(1.08,float(scl)))
    sy=sx if scl_y is None else max(0.10,min(1.08,float(scl_y)))
    wx=FM*sx; wy=FM*sy
    half_w=int(wx*1.72+0.16*FM+14); up=int(wy*0.92+0.10*FM+10); down=int(wy*0.98+14)
    x0=max(0,int(ccx-half_w)); x1=min(WIN_W,int(ccx+half_w))
    y0=max(0,int(gb-up)); y1=min(WIN_H,int(gb+down))
    pw=x1-x0; ph=y1-y0
    if pw<10 or ph<10: return
    pcx=ccx-x0; pcy=gb-y0+wy*0.20
    p=max(0.0,min(1.0,local/1.28))
    ink=(18,36,56); cinn=(186,46,34)

    # ① 墨晕：淡墨在宣纸上横向洇开
    wash=Image.new("RGBA",(pw,ph),(0,0,0,0)); wd=ImageDraw.Draw(wash)
    wr=random.Random(seed*131+11)
    grow=p**0.55
    for k in range(7):
        ang=wr.uniform(0,TAU); d0=wr.uniform(0.03,0.13)
        drift=(0.18+0.16*wr.random())*grow
        bx=pcx+math.cos(ang)*(d0+drift)*wx
        by=pcy+math.sin(ang)*(d0+drift)*wy*0.46
        radx_w=wx*(0.11+(0.17+0.10*wr.random())*grow)
        rady_h=wy*(0.16+(0.24+0.12*wr.random())*grow)
        al=int((1.0-p)**1.35*88*(0.68+0.32*wr.random()))
        if al>2:
            wd.ellipse([bx-radx_w,by-rady_h,bx+radx_w,by+rady_h],fill=(30,50,72,al))
    wash=wash.filter(ImageFilter.GaussianBlur(max(1.4,min(wx,wy*2.6)*0.075)))
    img.alpha_composite(wash,(x0,y0))

    # ② 2x 超采样清晰层：短甩墨 + 涟漪墨圈 + 朱砂滴 + 墨点 + 细雾
    ss=2
    layer=Image.new("RGBA",(pw*ss,ph*ss),(0,0,0,0)); ld=ImageDraw.Draw(layer)
    cxs=pcx*ss; cys=pcy*ss
    wx_s=wx*ss; wy_s=wy*ss

    # 短甩墨：起字瞬间斜上方几道细墨丝（轻、短，不抢字）
    if local<0.30:
        fr=(1.0-local/0.30)**1.4
        fr2=random.Random(seed*47+9)
        for k in range(5):
            ang=(-math.pi/2)+fr2.uniform(-1.20,1.20)
            ln=fr2.uniform(0.30,0.62)*(0.55+0.45*min(1.0,local/0.07))
            ex=cxs+math.cos(ang)*ln*wx_s; ey=cys+math.sin(ang)*ln*wy_s*1.55
            w0=max(0.6*ss,FM*fr2.uniform(0.013,0.024)*ss*(0.30+0.70*fr))
            nx=-math.sin(ang); ny=math.cos(ang)
            col=cinn if k==4 else ink
            ld.polygon([(cxs+nx*w0,cys+ny*w0),(ex,ey),(cxs-nx*w0,cys-ny*w0)],fill=col+(int(160*fr),))

    # 手绘涟漪墨圈：外圈墨线（带飞白断笔）、内圈朱砂细线；椭圆随可用行距压扁
    for k in range(2):
        q=local/1.24-k*0.15
        if not (0.0<=q<=1.0): continue
        grow_r=0.34+0.72*q
        rx=wx*grow_r*(1.0-0.22*k)
        ry=wy*grow_r*0.62*(1.0-0.22*k)
        a=int((1.0-q)**1.30*(168 if k==0 else 92))
        if a<3 or rx<2 or ry<1.2: continue
        rr=random.Random(seed*61+k*13+5)
        ph1=rr.uniform(0,TAU); ph2=rr.uniform(0,TAU); ph3=rr.uniform(0,TAU)
        col=ink if k==0 else cinn
        N=80
        pts=[]; widths=[]
        wbase=min(wx,max(wy*4.0,wx*0.5))*ss
        for i in range(N+1):
            th=i/N*TAU
            wob=1.0+0.075*math.sin(3*th+ph1)+0.052*math.sin(5*th+ph2)+0.030*math.sin(7*th+ph3+q*1.5)
            pts.append((cxs+math.cos(th)*rx*ss*wob, cys+math.sin(th)*ry*ss*wob))
            bw=1.0+0.50*math.sin(th*2.0+ph2+0.6)
            widths.append(max(1.0,(0.028 if k==0 else 0.012)*wbase*(0.55+0.75*bw)*(1.0-0.25*q)))
        for i in range(N):
            if k==0 and rr.random()<0.085: continue        # 飞白
            wq=max(1,int(round((widths[i]+widths[i+1])*0.5)))
            ld.line([pts[i],pts[i+1]], fill=col+(a,), width=wq)

    # 朱砂小墨滴：落在字脚中心偏下，一点亮色
    dot_q=p**0.7
    if 0.04<dot_q<1.0:
        drad=max(1.2*S,FM*0.030*ss*(0.7+0.4*math.sin(dot_q*math.pi)))
        da=int((1.0-dot_q)**1.1*235)
        ld.ellipse([cxs+wx_s*0.02-drad,(cys+wy_s*0.16)-drad,
                    cxs+wx_s*0.02+drad,(cys+wy_s*0.16)+drad],fill=cinn+(da,))

    # 飞溅墨点：沿字脚横向铺开的扁椭圆轨迹（约三成为朱砂）
    for k in range(16):
        rr=random.Random(seed*173+k*29+3)
        ang=rr.uniform(0,TAU); spd=rr.uniform(0.55,1.32)
        delay=rr.uniform(0.0,0.06); t=local-delay
        if t<=0: continue
        life=1.0-t/1.05
        if life<=0: continue
        start=rr.uniform(0.03,0.10)
        dx=math.cos(ang)*(spd*t+start)
        dy=math.sin(ang)*(spd*t+start)*0.68+0.5*1.6*t*t
        px=cxs+dx*wx_s; py=cys+dy*wy_s
        rad=max(1.0,FM*rr.uniform(0.008,0.021)*ss*(0.55+0.45*life))
        if px<rad+2 or py<rad+2 or px>pw*ss-rad-2 or py>ph*ss-rad-2: continue
        a=int(232*(life**0.76))
        col=cinn if rr.random()<0.26 else ink
        ld.ellipse([px-rad,py-rad,px+rad,py+rad],fill=col+(a,))

    # 细雾微粒
    for k in range(10):
        rr=random.Random(seed*97+k*7+1)
        ang=rr.uniform(0,TAU); spd=rr.uniform(0.75,1.45)
        t=local-rr.uniform(0,0.04)
        if t<=0: continue
        life=1.0-t/0.74
        if life<=0: continue
        s0=rr.uniform(0.04,0.12)
        dx=math.cos(ang)*(spd*t+s0)
        dy=math.sin(ang)*(spd*t+s0)*0.60+0.5*1.7*t*t
        px=cxs+dx*wx_s; py=cys+dy*wy_s
        rad=max(0.6,FM*rr.uniform(0.005,0.011)*ss*(0.4+0.6*life))
        if px<rad+2 or py<rad+2 or px>pw*ss-rad-2 or py>ph*ss-rad-2: continue
        a=int(176*life**1.1)
        col=cinn if rr.random()<0.22 else (30,48,70)
        ld.ellipse([px-rad,py-rad,px+rad,py+rad],fill=col+(a,))
    layer=layer.resize((pw,ph),Image.Resampling.LANCZOS)
    img.alpha_composite(layer,(x0,y0))


def _lumen_motifs(img, FM, S, ccx, gb, local, seed=0, scl=1.0):
    """七套主题（lumen）的当前字母题：主题色扩散光环 + 冰晶/珠光/金屑/玉露/落樱/星芒/余烬。"""
    spec=_lumen_spec(); kind=spec["motif"]
    accent=spec["accent"]; star=spec["star"]; dot=spec["dot"]; linec=spec["line"]
    if FM<8 or local>1.32: return
    FM=FM*max(0.34,min(1.06,scl or 1.0))
    ss=2
    p=max(0.0,min(1.0,local/1.28))
    left=int(ccx-FM*1.70); top=int(gb-FM*1.20)
    pw=int(FM*3.40); ph=int(FM*2.60)
    if pw<10 or ph<10: return
    if left<0 or top<0 or left+pw>WIN_W or top+ph>WIN_H:
        left=max(0,left); top=max(0,top); pw=min(pw,WIN_W-left); ph=min(ph,WIN_H-top)
        if pw<10 or ph<10: return
    layer=Image.new("RGBA",(pw*ss,ph*ss),(0,0,0,0)); ld=ImageDraw.Draw(layer)
    pcx=(ccx-left)*ss; pcy=(gb-top)*ss

    # ── 字脚扩散的一圈主题色光环（先快后慢，渐隐） ──
    for k,dl in enumerate((0.0,0.16)):
        pp=p**0.62-dl
        if 0.02<=pp<=1.0:
            rx=FM*(0.20+0.62*pp)*ss; ry=rx*0.44
            a=int((1.0-pp)**1.35*(150 if k==0 else 96))
            w=max(1,int(round((2.6-1.2*pp)*S*ss)))
            ld.ellipse([pcx-rx,pcy-ry,pcx+rx,pcy+ry],outline=accent+(a,),width=w)

    rnd=random.Random(seed*173+29)
    def star4(x,y,r,a,col):
        if r<0.8 or a<=4: return
        pts=[]
        for i in range(8):
            ang=-math.pi/2+i*math.pi/4.0
            rr=r if i%2==0 else r*0.24
            pts.append((x+math.cos(ang)*rr,y+math.sin(ang)*rr))
        ld.polygon(pts,fill=col+(int(a),))

    if kind=="snow":
        for k in range(12):
            x=pcx+FM*rnd.uniform(-0.95,0.95)*ss
            y=pcy+FM*(rnd.uniform(-0.95,0.75)+0.55*p)*ss
            x+=math.sin(p*5.0+k)*FM*0.07*ss
            r=FM*rnd.uniform(0.030,0.064)*(0.55+0.55*p)*ss
            a=int((1.0-p)**0.9*225)
            if a<=4 or r<1.2: continue
            w=max(1,int(round(1.3*S*ss)))
            for j in range(3):
                ang=j*math.pi/3.0+k*0.15
                dx,dy=math.cos(ang)*r,math.sin(ang)*r
                ld.line([x-dx,y-dy,x+dx,y+dy],fill=star+(a,),width=w)
                for sgn in (-1,1):
                    bx,by=x+sgn*dx*0.62,y+sgn*dy*0.62
                    for br in (0.55,-0.55):
                        ld.line([bx,by,bx+math.cos(ang+br)*r*0.34,by+math.sin(ang+br)*r*0.34],fill=star+(int(a*0.85),),width=max(1,w-1))
        for k in range(8):
            star4(pcx+FM*rnd.uniform(-1.1,1.1)*ss,pcy+FM*rnd.uniform(-0.8,0.7)*ss,FM*rnd.uniform(0.018,0.034)*ss,(1-p)*220,star)
    elif kind=="sakura":
        for k in range(11):
            ang=rnd.uniform(-math.pi*0.95,-math.pi*0.05)
            spd=FM*rnd.uniform(0.42,0.86)
            x=pcx+math.cos(ang)*spd*p*ss+math.sin(p*6.0+k)*FM*0.09*ss
            y=pcy+math.sin(ang)*spd*p*ss+FM*rnd.uniform(0.02,0.30)*p*p*ss
            r=FM*rnd.uniform(0.036,0.070)*ss*(0.55+0.55*p)
            a=int((1.0-p)**0.85*228)
            if a<=4: continue
            spin=p*rnd.uniform(2.2,4.6)+k*1.3
            # 花瓣：两端收尖的椭圆（四点多边形）
            pts=[]
            for i in range(10):
                t_=i/10.0*TAU
                rr=r*(0.45+0.55*abs(math.cos(t_)))
                pts.append((x+math.cos(t_+spin)*rr,y+math.sin(t_+spin)*rr*0.62))
            ld.polygon(pts,fill=dot+(a,))
            ld.ellipse([x-r*0.28,y-r*0.20,x+r*0.28,y+r*0.20],fill=(255,240,246,int(a*0.55)))
    elif kind=="pearl":
        for k in range(10):
            ang=rnd.uniform(0,TAU); spd=FM*rnd.uniform(0.28,0.74)
            x=pcx+math.cos(ang)*spd*p*ss
            y=pcy+math.sin(ang)*spd*0.42*p*ss-FM*rnd.uniform(0.10,0.62)*p*ss
            r=FM*rnd.uniform(0.030,0.072)*ss*(0.5+0.5*p)
            a=int((1.0-p)**1.1*185)
            if a<=4 or r<1: continue
            ld.ellipse([x-r,y-r,x+r,y+r],fill=dot+(int(a*0.40),),outline=star+(a,),width=max(1,int(round(1.2*S*ss))))
            ld.ellipse([x-r*0.45,y-r*0.45,x+r*0.12,y+r*0.12],fill=(255,255,252,int(a*0.85)))
        for k in range(5):
            star4(pcx+FM*rnd.uniform(-1.0,1.0)*ss,pcy+FM*rnd.uniform(-0.9,0.5)*ss,FM*rnd.uniform(0.020,0.040)*ss,(1-p)*170,star)
    elif kind=="gold":
        for k in range(14):
            x0=FM*rnd.uniform(-1.0,1.0); v=FM*rnd.uniform(0.55,1.15)
            x=pcx+x0*ss+math.sin(p*5.0+k)*FM*0.08*ss
            y=pcy+(FM*rnd.uniform(-0.25,0.35)-v*p)*ss
            r=FM*rnd.uniform(0.014,0.034)*ss
            a=int((1.0-p)**0.85*230*(0.65+0.35*math.sin(local*14+k)))
            if a<=4: continue
            if k%3==0: star4(x,y,r*2.1,a,star)
            else: ld.ellipse([x-r,y-r,x+r,y+r],fill=dot+(a,))
        # 金色细环（双层）
        pp=p**0.7
        if 0.02<=pp<=1.0:
            rx=FM*(0.30+0.44*pp)*ss; ry=rx*0.44
            ld.ellipse([pcx-rx,pcy-ry,pcx+rx,pcy+ry],outline=dot+(int((1-pp)*150),),width=max(1,int(round(1.4*S*ss))))
    elif kind=="jade":
        for k in range(9):
            x=pcx+FM*rnd.uniform(-0.9,0.9)*ss+math.sin(p*4.0+k)*FM*0.06*ss
            y=pcy+FM*(rnd.uniform(-0.15,0.55)+0.42*p)*ss
            r=FM*rnd.uniform(0.032,0.060)*ss*(0.55+0.45*p)
            a=int((1.0-p)**0.95*210)
            if a<=4: continue
            ld.ellipse([x-r,y-r*1.08,x+r,y+r*1.08],fill=dot+(int(a*0.72),),outline=star+(int(a*0.9),),width=max(1,int(round(1.1*S*ss))))
            ld.ellipse([x-r*0.52,y-r*0.58,x-r*0.10,y-r*0.16],fill=(255,255,255,int(a*0.80)))
        for k in range(6):
            star4(pcx+FM*rnd.uniform(-1.0,1.0)*ss,pcy+FM*rnd.uniform(-0.8,0.5)*ss,FM*rnd.uniform(0.018,0.032)*ss,(1-p)*190,star)
    elif kind=="star":
        for k in range(10):
            ang=-math.pi/2+rnd.uniform(-2.4,2.4); spd=FM*rnd.uniform(0.35,0.95)
            x=pcx+math.cos(ang)*spd*p*ss
            y=pcy+math.sin(ang)*spd*0.62*p*ss
            tw=0.55+0.45*math.sin(local*13.0+k*2.1)
            r=FM*rnd.uniform(0.030,0.075)*ss*tw*(0.6+0.4*p)
            a=int((1.0-p)**0.8*240*tw)
            star4(x,y,r,a,star if k%3 else dot)
            if k%2==0:
                ld.ellipse([x-r*2.6,y-r*2.6,x+r*2.6,y+r*2.6],fill=accent+(int(a*0.16),))
        # 细碎星尘
        for k in range(8):
            x=pcx+FM*rnd.uniform(-1.15,1.15)*ss; y=pcy+FM*rnd.uniform(-0.95,0.65)*ss
            rr=max(0.8,FM*rnd.uniform(0.008,0.016)*ss)
            ld.ellipse([x-rr,y-rr,x+rr,y+rr],fill=dot+(int((1-p)*190),))
    else:  # ember 落日余烬
        for k in range(12):
            x0=FM*rnd.uniform(-1.0,1.0); v=FM*rnd.uniform(0.5,1.15)
            x=pcx+x0*ss+math.sin(p*4.2+k)*FM*0.10*ss
            y=pcy+(FM*rnd.uniform(-0.2,0.4)-v*p)*ss
            r=FM*rnd.uniform(0.020,0.048)*ss*(0.6+0.4*math.sin(local*11+k)**2)
            a=int((1.0-p)**0.9*225)
            if a<=4: continue
            ld.ellipse([x-r*2.1,y-r*2.1,x+r*2.1,y+r*2.1],fill=accent+(int(a*0.20),))
            ld.ellipse([x-r,y-r,x+r,y+r],fill=star if k%3==0 else dot+(a,))
        # 晚霞弧光（半轮暖阳光晕）
        pp=p**0.6
        if 0.02<=pp<=1.0:
            rx=FM*(0.34+0.58*pp)*ss; ry=rx*0.42
            ld.arc([pcx-rx,pcy-ry,pcx+rx,pcy+ry],200,340,fill=dot+(int((1-pp)*170),),width=max(1,int(round(2.0*S*ss))))
    layer=layer.resize((pw,ph),Image.Resampling.LANCZOS)
    img.alpha_composite(layer,(left,top))


def _skin_ripples(img, skin, FM, S, ccx, base_y, local, base_sz=None, seed=0, room_px=None):
    """当前字脚下的皮肤特效：月白墨韵=墨水溅开；海面琉璃=水波涟漪。"""
    if FM<8 or local>1.32: return
    if skin=="moon":
        gb=base_y+_glyph_bottom_px(base_sz if base_sz else FM)
        # 横向保持完整墨韵展开；纵向按行间可用空间压扁成贴字脚的扁涟漪。
        # v1.35：下限从 0.10 提到 0.32——旧下限在紧凑行距(gap77)下把墨晕压到几乎为零，
        # 只剩几个墨点，用户反馈"墨迹不像墨迹"。给墨晕留一点纵向洇开的质感，仍不压下一行。
        scl_y=1.0
        if room_px is not None:
            scl_y=max(0.32,min(1.06,float(room_px)/(FM*0.84)))
        _ink_splashes(img,FM,S,ccx,gb,local,seed,scl=1.0,scl_y=scl_y)
    elif skin=="lumen":
        gb=base_y+_glyph_bottom_px(base_sz if base_sz else FM)
        scl=1.0
        if room_px is not None:
            scl=max(0.36,min(1.05,float(room_px)/(FM*0.72)))
        _lumen_motifs(img,FM,S,ccx,gb,local,seed,scl)
    else:
        _water_ripples(img,FM,S,ccx,base_y,local)


def _skin_star_particles(img, skin, FM, S, ccx, base_y, local, ci):
    """当前字头顶的星芒 + 上浮光点（叠在正文上方）。"""
    if skin=="glass": star=(255,246,220); ptcol=(230,246,255)
    elif skin=="moon": star=(184,48,36); ptcol=(36,56,80)
    elif skin=="lumen":
        _ls=_lumen_spec(); star=_ls["star"]; ptcol=_ls["dot"]
    else: star=(255,232,250); ptcol=(140,240,255)
    left=int(ccx-FM*1.25); top=int(base_y-FM*0.78)
    pw=int(FM*2.5); ph=int(FM*1.7)
    if pw<4 or ph<4: return
    layer=Image.new("RGBA",(pw,ph),(0,0,0,0)); ld=ImageDraw.Draw(layer)
    scx=ccx-left; scy=(base_y-FM*0.02)-top
    grow=min(1.0,local/0.12)
    fade=1.0 if local<=0.42 else max(0.0,1.0-(local-0.42)/0.62)
    twk=0.72+0.28*math.sin(local*11.0+ci*1.7)
    r=FM*(0.085+0.045*grow)*twk*(0.55+0.45*fade)
    a=int(235*min(1.0,fade+0.12))
    if skin=="moon":
        # 朱砂墨滴（墨书朱砂气质的悬浮墨点，随当前字走，不再用四芒星）
        if r>1.2 and a>8:
            dr=max(1.4,r*0.60)
            ld.ellipse([scx-dr*2.9,scy-dr*2.9,scx+dr*2.9,scy+dr*2.9],fill=star+(int(a*0.10),))
            ld.ellipse([scx-dr*1.9,scy-dr*1.9,scx+dr*1.9,scy+dr*1.9],fill=star+(int(a*0.17),))
            ld.ellipse([scx-dr*1.05,scy-dr*0.86,scx+dr*0.98,scy+dr*0.90],fill=star+(a,))
            ld.ellipse([scx-dr*0.72,scy-dr*0.30,scx+dr*0.82,scy+dr*1.02],fill=(204,58,42,int(a*0.78)))
            ld.ellipse([scx-dr*0.42,scy-dr*0.34,scx-dr*0.10,scy+dr*0.02],fill=(255,222,198,int(a*0.34)))
    elif r>1.2 and a>8:
        pts=[]
        for i in range(8):
            ang=-math.pi/2+i*math.pi/4.0
            rr=r if i%2==0 else r*0.22
            pts.append((scx+math.cos(ang)*rr, scy+math.sin(ang)*rr))
        ld.polygon(pts,fill=star+(a,))
    rr=random.Random(ci*131+17)
    for k in range(6):
        bx=(rr.random()-0.5)*FM*0.9; by=-(0.05+0.45*rr.random())*FM
        p=local/0.95-k*0.045
        if 0.0<=p<=1.0:
            px=scx+bx*(0.7+0.5*p); py=scy+by-FM*0.30*p
            pr=max(1.0,FM*0.014*(1.0-0.45*p))
            pa=int(190*(1.0-p)**1.2)
            dotcol=ptcol if (skin!="cyber" or k%2==0) else (255,150,235)
            ld.ellipse([px-pr,py-pr,px+pr,py+pr],fill=dotcol+(pa,))
    img.alpha_composite(layer,(left,top))

def _skin_reflection_line(img, skin, start_x, total_w, base_y, base_y_draw, FM, S, gap_px, sub_px, prog, t, fade=1.0, base_sz=None, part="both", hole_cx=None, hole_r=0.0):
    """紧贴字脚的水面倒影（仅琉璃）+ 句内进度水波线；空间不足时自动省略，不压下一行。"""
    if not base_sz: base_sz=FM
    gb=base_y_draw+_glyph_bottom_px(base_sz)           # 字形墨迹底端
    row_limit=int(base_y+gap_px+sub_px*0.02-5*S)       # 下一行之前的可用底界
    room=int(row_limit-gb)
    if room<6*S: return
    band_h=0
    if skin=="glass":
        band_h=int(min(FM*0.30, max(0.0,room*0.52)))
    if part in ("refl","both") and skin=="glass" and band_h>4:
            x0=max(0,int(start_x-10*S)); x1=min(WIN_W,int(start_x+total_w+10*S))
            src_h=int(min(gb, max(4.0,band_h*2.0)))
            if x1-x0>12 and src_h>4:
                try:
                    band=img.crop((x0,int(gb)-src_h,x1,int(gb))).transpose(Image.Transpose.FLIP_TOP_BOTTOM)
                    band=band.resize((x1-x0,band_h),Image.Resampling.BILINEAR)
                    m=Image.new("L",(x1-x0,band_h),0)
                    base_a=int(120*(0.45+0.55*fade))
                    for yy in range(band_h):
                        aa=int(((1.0-yy/max(1,band_h))**1.45)*base_a)
                        m.paste(aa,(0,yy,x1-x0,yy+1))
                    band.putalpha(ImageChops.multiply(band.getchannel("A"),m))
                    band=band.filter(ImageFilter.GaussianBlur(max(0.6,1.0*S)))
                    img.alpha_composite(band,(x0,int(gb)+int(1*S)))
                except Exception:
                    band_h=0
    if part=="refl": return
    # 句内进度水波线：紧贴字脚（琉璃在倒影之下，墨韵直接贴字脚）
    y_line=int(gb+band_h+(7*S if band_h>0 else 8*S))
    y_max=row_limit-int(2*S)
    if y_line>y_max: y_line=y_max
    if total_w<20 or y_line<=gb+band_h+2*S: return
    amp=2.4*S; lam=58*S; phase=0.4+t*1.25
    if skin=="glass": line_rgb=(255,226,168); base_a=110; prog_a=238; drop=(255,242,206)
    elif skin=="lumen":
        _ls=_lumen_spec(); line_rgb=_ls["line"]; base_a=112; prog_a=240; drop=_ls["accent"]
    else: line_rgb=(24,42,64); base_a=118; prog_a=240; drop=(184,44,34)
    d2=ImageDraw.Draw(img)
    steps=max(8,int(total_w/(4*S)))
    pts=[]
    for i in range(steps+1):
        x=start_x+total_w*i/steps
        y=y_line+math.sin((x-start_x)/lam*TAU+phase)*amp
        pts.append((x,y))
    base_w=max(1,int(round(1.7*S))); base_c=line_rgb+(int(base_a*max(0.35,fade)),)
    if hole_cx is not None and hole_r>2:
        # 墨韵：当前字脚下的墨花处断开底纹水波线，像墨滴把线洇开了
        run=[]
        for (xx,yy) in pts:
            if abs(xx-hole_cx)<=hole_r:
                if len(run)>1: d2.line(run,fill=base_c,width=base_w)
                run=[]
            else:
                run.append((xx,yy))
        if len(run)>1: d2.line(run,fill=base_c,width=base_w)
    else:
        d2.line(pts,fill=base_c,width=base_w)
    cut=max(1,int(round(len(pts)*max(0.0,min(1.0,prog)))))
    if cut>1:
        pw_=max(1,int(round(2.8*S))); pc_=line_rgb+(int(prog_a*max(0.35,fade)),)
        if hole_cx is not None and hole_r>2:
            run=[]
            for (xx,yy) in pts[:cut]:
                if abs(xx-hole_cx)<=hole_r:
                    if len(run)>1: d2.line(run,fill=pc_,width=pw_)
                    run=[]
                else:
                    run.append((xx,yy))
            if len(run)>1: d2.line(run,fill=pc_,width=pw_)
        else:
            d2.line(pts[:cut],fill=pc_,width=pw_)
        px,py=pts[cut-1]; r0=5.5*S
        if skin=="glass": glowc=(255,236,190,46)
        elif skin=="lumen": glowc=_lumen_spec()["accent"]+(46,)
        else: glowc=(184,44,34,42)
        d2.ellipse([px-r0*2.1,py-r0*2.1,px+r0*2.1,py+r0*2.1],fill=glowc)
        d2.ellipse([px-r0*0.9,py-r0*0.9,px+r0*0.9,py+r0*0.9],fill=drop+(255,))


# ================= v1.27 歌词「句意」动效（第二季） =================
def _skin_pal(skin):
    if skin=="moon": return {"ink":(36,52,74),"acc":(184,44,34),"glow":(255,246,228),"line":(24,42,64),"dot":(184,48,36)}
    if skin=="glass": return {"ink":(8,42,88),"acc":(255,226,168),"glow":(180,230,255),"line":(255,226,168),"dot":(230,246,255)}
    ls=_lumen_spec()
    return {"ink":ls["ink"],"acc":ls["accent"],"glow":ls["star"],"line":ls["line"],"dot":ls["dot"]}

def _sprk4(d,x,y,r,col):
    if r<0.8: return
    pts=[]
    for i in range(8):
        ang=-math.pi/2+i*math.pi/4.0
        rr=r if i%2==0 else r*0.24
        pts.append((x+math.cos(ang)*rr,y+math.sin(ang)*rr))
    d.polygon(pts,fill=col)

def _skin_char_glory(img, skin, x_hl, w_hl, cy, FM, c_local, t, seed=0):
    """当前字高光：每套主题不同的字级光效（琉璃折射 / 墨韵暖晕 / 七主题专属）。1x 直绘，低开销。"""
    if FM<8: return
    kind=_lumen_spec()["motif"] if skin=="lumen" else skin
    left=int(x_hl-FM*0.30); top=int(cy-FM*0.10)
    pw=int(w_hl+FM*0.60); ph=int(FM*1.22)
    if pw<8 or ph<8: return
    if left<0 or top<0 or left+pw>WIN_W or top+ph>WIN_H:
        left=max(0,left); top=max(0,top); pw=min(pw,WIN_W-left); ph=min(ph,WIN_H-top)
        if pw<8 or ph<8: return
    e=min(1.0,max(0.0,c_local/0.20))
    fade=max(0.0,1.0-max(0.0,(c_local-0.55)/0.55))
    k=min(1.0,e)*(0.30+0.70*fade)
    if k<=0.02: return
    pal=_skin_pal(skin)
    layer=Image.new("RGBA",(pw,ph),(0,0,0,0)); d=ImageDraw.Draw(layer)
    cx=(x_hl+w_hl*0.5)-left; cyc=(cy+FM*0.48)-top
    w=float(w_hl); h=float(FM)
    A=lambda a:max(0,min(255,int(a*k)))
    acc=pal["acc"]; glow=pal["glow"]; dot=pal["dot"]
    if kind=="moon":
        for f,a in ((0.98,24),(0.72,28),(0.50,32)):
            d.ellipse([cx-w*f,cyc-h*0.52*f,cx+w*f,cyc+h*0.52*f],fill=glow+(A(a),))
        d.line([(cx+w*0.30,cyc-h*0.48),(cx+w*0.50,cyc-h*0.54)],fill=acc+(A(190),),width=max(2,int(round(2.4*SCALE))))
        d.line([(cx+w*0.36,cyc-h*0.40),(cx+w*0.47,cyc-h*0.43)],fill=acc+(A(130),),width=max(1,int(round(1.6*SCALE))))
    elif kind=="glass":
        pos=(c_local*0.85)%1.0
        xb=cx-w*0.65+w*1.30*pos; bw=w*0.22
        d.polygon([(xb-bw,cyc-h*0.52),(xb+bw*0.15,cyc-h*0.52),(xb+bw*1.3,cyc+h*0.52),(xb-bw*0.55,cyc+h*0.52)],
                  fill=(214,242,255,A(112)))
        d.arc([cx-w*0.60,cyc-h*0.50,cx+w*0.60,cyc+h*0.50],200,340,fill=(255,232,186,A(130)),width=max(1,int(round(2.0*SCALE))))
    elif kind=="snow":
        d.ellipse([cx-w*0.64,cyc-h*0.52,cx+w*0.64,cyc+h*0.52],outline=(226,248,255,A(120)),width=max(1,int(round(1.6*SCALE))))
        sx_=cx+w*0.44; sy_=cyc-h*0.38; r=h*0.13
        for j in range(3):
            ang=j*math.pi/3.0+0.35
            dx,dy=math.cos(ang)*r,math.sin(ang)*r
            d.line([(sx_-dx,sy_-dy),(sx_+dx,sy_+dy)],fill=(240,252,255,A(225)),width=max(1,int(round(1.4*SCALE))))
            for sg in (-1,1):
                bx,by=sx_+sg*dx*0.62,sy_+sg*dy*0.62
                for br in (0.6,-0.6):
                    d.line([(bx,by),(bx+math.cos(ang+br)*r*0.36,by+math.sin(ang+br)*r*0.36)],fill=(240,252,255,A(190)),width=1)
        _sprk4(d,cx-w*0.40,cyc+h*0.28,h*0.065,(255,255,255,A(200)))
    elif kind=="pearl":
        d.arc([cx-w*0.64,cyc-h*0.52,cx+w*0.64,cyc+h*0.52],188,330,fill=(255,252,244,A(180)),width=max(2,int(round(2.4*SCALE))))
        d.arc([cx-w*0.50,cyc-h*0.42,cx+w*0.50,cyc+h*0.42],200,310,fill=(226,206,178,A(140)),width=max(1,int(round(1.4*SCALE))))
        d.ellipse([cx-w*0.38,cyc-h*0.38,cx-w*0.14,cyc-h*0.16],fill=(255,255,252,A(190)))
    elif kind=="gold":
        for f,a in ((0.92,24),(0.60,28)):
            d.ellipse([cx-w*f,cyc-h*0.50*f,cx+w*f,cyc+h*0.50*f],fill=(255,222,150,A(a)))
        pos=((c_local*1.05)%1.0)
        xb=cx-w*0.70+w*1.40*pos
        d.polygon([(xb-w*0.15,cyc-h*0.52),(xb,cyc-h*0.52),(xb+w*0.32,cyc+h*0.52),(xb+w*0.17,cyc+h*0.52)],fill=(255,244,204,A(140)))
        _sprk4(d,cx+w*0.42,cyc-h*0.38,h*0.10,(255,240,186,A(235)))
        _sprk4(d,cx-w*0.44,cyc+h*0.22,h*0.07,(255,240,186,A(190)))
    elif kind=="jade":
        d.ellipse([cx-w*0.64,cyc-h*0.52,cx+w*0.64,cyc+h*0.52],outline=(128,232,190,A(150)),width=max(2,int(round(2.2*SCALE))))
        d.ellipse([cx-w*0.50,cyc-h*0.42,cx+w*0.50,cyc+h*0.42],outline=(214,255,238,A(105)),width=max(1,int(round(1.3*SCALE))))
        d.ellipse([cx-w*0.42,cyc-h*0.40,cx-w*0.22,cyc-h*0.22],fill=(255,255,255,A(185)))
    elif kind=="sakura":
        for f,a in ((0.98,22),(0.64,26)):
            d.ellipse([cx-w*f,cyc-h*0.50*f,cx+w*f,cyc+h*0.50*f],fill=(255,190,214,A(a)))
        for (dx,dy,rr,rot) in ((0.42,-0.36,0.10,0.5),(-0.40,0.26,0.078,1.4),(0.28,0.32,0.055,2.2)):
            bx=cx+w*dx; by=cyc+h*dy; r=h*rr
            for j in range(5):
                ang=rot+j*TAU/5.0
                px=bx+math.cos(ang)*r*0.55; py=by+math.sin(ang)*r*0.55
                d.ellipse([px-r*0.45,py-r*0.38,px+r*0.45,py+r*0.38],fill=(255,214,230,A(205)))
            d.ellipse([bx-r*0.22,by-r*0.22,bx+r*0.22,by+r*0.22],fill=(255,246,214,A(225)))
    elif kind=="star":
        for f,a in ((0.90,22),(0.58,26)):
            d.ellipse([cx-w*f,cyc-h*0.50*f,cx+w*f,cyc+h*0.50*f],fill=(166,140,255,A(a)))
        tw=0.6+0.4*math.sin(t*11.0+seed)
        rx_=cx+w*0.42; ry_=cyc-h*0.36; r=h*(0.12+0.05*tw)
        _sprk4(d,rx_,ry_,r*1.25,(244,234,255,A(230*tw)))
        d.line([(rx_-r*1.9,ry_),(rx_+r*1.9,ry_)],fill=(220,206,255,A(150*tw)),width=1)
        d.line([(rx_,ry_-r*1.9),(rx_,ry_+r*1.9)],fill=(220,206,255,A(150*tw)),width=1)
        d.ellipse([cx-w*0.44,cyc+h*0.24,cx-w*0.38,cyc+h*0.30],fill=(206,186,255,A(190)))
    else:  # ember
        for f,a in ((0.98,24),(0.60,28)):
            d.ellipse([cx-w*f,cyc-h*0.44*f,cx+w*f,cyc+h*0.52*f],fill=(255,160,92,A(a)))
        for j in range(3):
            ph=(t*0.9+j*0.33)%1.0
            px=cx+w*(0.24-0.24*j)+math.sin(t*2.0+j*2.1)*w*0.06
            py=cyc+h*(0.38-ph*0.66)
            rr=h*(0.032+0.018*(1-ph))
            d.ellipse([px-rr,py-rr,px+rr,py+rr],fill=(255,214,150,A(220*(1-ph*0.6))))
    img.alpha_composite(layer,(left,top))

def _skin_char_trail(img, skin, x_hl, w_hl, cy, FM, hold, t, seed=0):
    """长音拖尾：唱到长音（拖腔）时从当前字脚下拉出的墨尾/水光/流苏粒子。1x 直绘。"""
    if hold<=0.03 or FM<8: return
    pal=_skin_pal(skin); kind=_lumen_spec()["motif"] if skin=="lumen" else skin
    left=int(x_hl+w_hl*0.35); top=int(cy+FM*0.34)
    pw=int(FM*(1.0+0.5*hold)); ph=int(FM*0.66)
    if pw<8 or ph<8: return
    if left<0 or top<0 or left+pw>WIN_W or top+ph>WIN_H:
        left=max(0,left); top=max(0,top); pw=min(pw,WIN_W-left); ph=min(ph,WIN_H-top)
        if pw<8 or ph<8: return
    layer=Image.new("RGBA",(pw,ph),(0,0,0,0)); d=ImageDraw.Draw(layer)
    sx0=(x_hl+w_hl*0.58)-left; sy0=(cy+FM*0.74)-top
    tail=FM*(0.40+0.40*hold)
    N=16; pts=[]
    for i in range(N):
        u=i/(N-1.0)
        xx=sx0+tail*u
        yy=sy0+(FM*0.15)*math.sin(u*4.8+t*3.6+seed)*u+(FM*0.10)*u*u
        pts.append((xx,yy,u))
    k=min(1.0,hold*1.7)
    if kind=="moon":
        d.line([(px,py) for px,py,_ in pts],fill=(40,58,80,int(105*k)),width=max(1,int(round(2.0*SCALE))))
        for px,py,u in pts:
            rr=(FM*0.050)*(1.0-u)+1.0
            d.ellipse([px-rr,py-rr,px+rr,py+rr],fill=(36,54,76,int(160*k*(1.0-u)**1.2)))
        ex,ey,_=pts[-1]; rr=FM*0.034
        d.ellipse([ex-rr,ey-rr,ex+rr,ey+rr],fill=(184,44,34,int(225*k)))
    elif kind=="glass":
        d.line([(px,py) for px,py,_ in pts],fill=(204,238,255,int(145*k)),width=max(1,int(round(1.8*SCALE))))
        for j,(px,py,u) in enumerate(pts):
            if j%2: continue
            rr=FM*(0.028)*(1.0-u)+1.0
            d.ellipse([px-rr,py-rr,px+rr,py+rr],fill=(255,240,204,int(190*k*(1-u))))
    else:
        d.line([(px,py) for px,py,_ in pts],fill=pal["line"]+(int(105*k),),width=max(1,int(round(1.6*SCALE))))
        for j,(px,py,u) in enumerate(pts):
            col=pal["dot"] if j%3 else pal["glow"]
            rr=FM*(0.036*(1.0-u)+0.010)
            d.ellipse([px-rr,py-rr,px+rr,py+rr],fill=col+(int(205*k*(1.0-u*0.7)),))
    img.alpha_composite(layer,(left,top))

def _skin_accent_burst(img, skin, ccx, gb, FM, local, t, seed=0):
    """重音/标点（！？等）触发更大一圈主题色溅射。1x 直绘。"""
    if FM<8 or local<0.0 or local>0.95: return
    pal=_skin_pal(skin)
    p=local/0.95
    left=int(ccx-FM*1.40); top=int(gb-FM*1.05)
    pw=int(FM*2.80); ph=int(FM*2.25)
    if pw<10 or ph<10: return
    if left<0 or top<0 or left+pw>WIN_W or top+ph>WIN_H:
        left=max(0,left); top=max(0,top); pw=min(pw,WIN_W-left); ph=min(ph,WIN_H-top)
        if pw<10 or ph<10: return
    layer=Image.new("RGBA",(pw,ph),(0,0,0,0)); d=ImageDraw.Draw(layer)
    pcx=ccx-left; pcy=gb-top
    acc=pal["acc"]; glow=pal["glow"]
    for k,dl in enumerate((0.0,0.18)):
        q=p**0.72-dl
        if 0.03<=q<=1.0:
            rx=FM*(0.42+1.02*q); ry=rx*0.44
            a=int((1.0-q)**1.25*(175 if k==0 else 105))
            d.ellipse([pcx-rx,pcy-ry,pcx+rx,pcy+ry],outline=acc+(a,),width=max(1,int(round((2.6-0.9*q)*SCALE))))
    rnd=random.Random(seed*31+7)
    for k in range(12):
        ang=-math.pi+rnd.random()*math.pi*2.0
        dist=FM*(0.55+0.85*p)*rnd.uniform(0.55,1.0)
        px=pcx+math.cos(ang)*dist; py=pcy+math.sin(ang)*dist*0.46
        a=int((1.0-p)**1.1*225)
        if k%4==0: _sprk4(d,px,py,FM*0.07*(0.6+0.4*(1-p)),glow+(a,))
        else:
            rr=FM*0.028*(0.5+0.6*(1-p))
            d.ellipse([px-rr,py-rr,px+rr,py+rr],fill=(glow if k%2 else acc)+(a,))
    img.alpha_composite(layer,(left,top))

def _skin_line_wisps(img, skin, geo, age, FM, t):
    """旧句淡出：上一句离场时化作墨烟/水汽/花尘向上飘散（约 0.7 秒）。"""
    if not geo or age<0 or age>0.72 or FM<8: return
    pal=_skin_pal(skin)
    fade=(1.0-age/0.72)**1.4
    x0=geo.get("x",0); y0=geo.get("y",0); wd=max(40.0,geo.get("w",200.0))
    d=ImageDraw.Draw(img)
    for k in range(26):
        u=(k+0.5)/26.0
        px=x0+u*wd+math.sin(t*2.2+k*1.7+age*4.0)*FM*0.06
        py=y0+FM*0.58-age*FM*(0.55+0.45*((k*37)%7)/7.0)+math.cos(k*2.3)*FM*0.06
        rr=FM*(0.030+0.028*((k*13)%5)/5.0)*(0.7+age*0.9)
        a=int(fade*155)
        if a<=3: continue
        if skin=="moon": col=(46,62,84)+(a,)
        elif skin=="glass": col=(204,238,255)+(a,)
        else: col=(pal["dot"] if k%3 else pal["glow"])+(a,)
        d.ellipse([px-rr,py-rr,px+rr,py+rr],fill=col)

# ---------- 壁纸浮层光影（只作用歌词区，不修改人像与壁纸文件） ----------
_AMBIENT_FULL={"key":None,"val":None,"t":-9.0}
_AMBIENT_MASK={}
def _build_ambient(skin, t, boost=1.0):
    """低分辨率主题色光斑 → 放大到左侧歌词区（右缘羽化到 0），约 0.75 秒刷新一次；boost 随音乐能量呼吸。"""
    lw=max(40,WIN_W//14); lh=max(24,WIN_H//14)
    layer=Image.new("RGBA",(lw,lh),(0,0,0,0)); d=ImageDraw.Draw(layer)
    pal=_skin_pal(skin)
    if skin=="moon": cols=[(255,244,220,44),(184,44,34,22)]
    elif skin=="glass": cols=[(150,214,255,48),(255,226,168,30)]
    else: cols=[pal["dot"]+(44,),pal["acc"]+(28,)]
    for k,c in enumerate(cols):
        bx=lw*(0.15+0.12*k)+math.sin(t*(0.21+0.07*k)+k*1.7)*lw*0.10
        by=lh*(0.28+0.26*k)+math.cos(t*(0.17+0.05*k)+k*0.9)*lh*0.16
        rx=lw*(0.32+0.06*k); ry=lh*(0.26+0.08*k)
        for j in range(4,0,-1):
            f=j/4.0
            d.ellipse([bx-rx*f,by-ry*f,bx+rx*f,by+ry*f],fill=c[:3]+(min(255,int(c[3]*boost*0.34)),))
    layer=layer.filter(ImageFilter.GaussianBlur(max(2,lw*0.055)))
    ow=max(8,int(WIN_W*0.60))
    layer=layer.resize((ow,WIN_H),Image.Resampling.BILINEAR)
    mk=(WIN_W,WIN_H,ow)
    m=_AMBIENT_MASK.get(mk)
    if m is None:
        import numpy as _np
        xs=_np.linspace(0,1,ow,dtype=_np.float32)
        prof=_np.clip(1.0-xs/0.92,0.0,1.0)**1.4
        m=Image.fromarray(_np.tile((prof*255).astype(_np.uint8)[None,:],(WIN_H,1)),"L")
        _AMBIENT_MASK[mk]=m
    layer.putalpha(ImageChops.multiply(layer.getchannel("A"),m))
    return layer

def _skin_frame_base(skin, t):
    """皮肤底图 + 环境光影：整张「底图+光影」缓存约 1.1 秒，逐帧只做一次 copy（与旧版底图开销相同）。
    v1.53：暂停时 t 冻结，且环境光斑能量也取冻结值，画面不再随音量/底噪呼吸；播放时缓存逻辑不变。"""
    ck=(skin,(_cfg.get("theme","") if skin=="lumen" else ""),WIN_W,WIN_H,bool(_st.get("playing")))
    if _AMBIENT_FULL["key"]!=ck or _AMBIENT_FULL["val"] is None or (t-float(_AMBIENT_FULL["t"]))>=1.1:
        base=_skin_base(skin).copy()
        ov=_build_ambient(skin,t,0.70+0.66*_v28_energy())
        if ov is not None:
            base.alpha_composite(ov,(0,0))
        _AMBIENT_FULL.update(key=ck,val=base,t=t)
    return _AMBIENT_FULL["val"].copy()

# ---------- 切歌题签晕开 ----------
def _song_bloom(img, skin, hx, hy, reveal, S):
    """切歌时歌名背后晕开的主题色题签墨晕；reveal 0→1 逐渐收拢淡去。"""
    if reveal>=1.0: return
    pal=_skin_pal(skin)
    bw=int(620*S); bh=int(170*S)
    left=max(0,int(hx-10*S)); top=max(0,int(hy+6*S))
    if left+bw>WIN_W: bw=WIN_W-left
    if top+bh>WIN_H: bh=WIN_H-top
    if bw<16 or bh<16: return
    layer=Image.new("RGBA",(bw,bh),(0,0,0,0)); d=ImageDraw.Draw(layer)
    f=0.55+0.60*reveal
    a=int((1.0-reveal)**1.2*78)
    cx=bw*0.42; cy=bh*0.46
    if skin=="moon": col=(60,46,28)
    elif skin=="glass": col=(170,220,255)
    else: col=pal["dot"]
    d.ellipse([cx-bw*0.38*f,cy-bh*0.40*f,cx+bw*0.38*f,cy+bh*0.40*f],fill=col+(a,))
    d.ellipse([cx-bw*0.24*f,cy-bh*0.26*f,cx+bw*0.24*f,cy+bh*0.26*f],fill=pal["acc"]+(int(a*0.45),))
    layer=layer.filter(ImageFilter.GaussianBlur(max(2,int(10*S))))
    img.alpha_composite(layer,(left,top))

# ---------- 空闲主题主动画（等待态） ----------
def _skin_idle_scene(img, skin, t, S):
    pal=_skin_pal(skin); kind=_lumen_spec()["motif"] if skin=="lumen" else skin
    left=max(0,int(sx(150)-78*S)); top=max(0,int(sy(292)-64*S))
    w=int(620*S); h=int(190*S)
    if left+w>WIN_W: w=WIN_W-left
    if top+h>WIN_H: h=WIN_H-top
    if w<30 or h<30: return
    ss=2
    layer=Image.new("RGBA",(w*ss,h*ss),(0,0,0,0)); d=ImageDraw.Draw(layer)
    W=w*ss; H=h*ss
    rnd=random.Random(91+sum(ord(c) for c in skin))
    # 主题底色微光（左亮右淡，不碰人像）
    glow=pal["dot"]
    for f,a in ((1.0,16),(0.72,18),(0.48,16)):
        d.ellipse([W*0.26-W*0.42*f,H*0.5-H*0.44*f,W*0.26+W*0.42*f,H*0.5+H*0.44*f],fill=glow+(a,))
    def drift(n, colfn, rmin, rmax, rise=0.0):
        for i in range(n):
            fx=rnd.random(); fy=rnd.random(); rr=rnd.random(); sp=0.5+rnd.random()*0.8
            ph=(fy+t*0.055*sp*(1.0 if rise>=0 else -1.0))%1.0
            if rise>0: yy=H*(0.12+0.80*(1-ph))
            else: yy=H*(0.08+0.84*ph)
            xx=W*(0.03+0.86*fx)+math.sin(t*0.6+i*1.9)*W*0.012
            r=(rmin+(rmax-rmin)*rr)*S*ss
            a=int(130*(0.35+0.65*math.sin(math.pi*ph)))
            d.ellipse([xx-r,yy-r,xx+r,yy+r],fill=colfn(i)+(a,))
    if kind=="moon":
        for k in range(3):
            p=(t*0.34+k/3.0)%1.0
            rx=W*(0.07+0.20*p); ry=rx*0.36
            d.ellipse([W*0.20-rx,H*0.56-ry,W*0.20+rx,H*0.56+ry],outline=(40,58,80,int((1-p)*145)),width=max(2,int(2.0*S*ss)))
        drift(16, lambda i:(184,44,34) if i%5==0 else (40,58,80), 1.6, 4.2)
    elif kind=="glass":
        for k in range(3):
            p=(t*0.30+k/3.0)%1.0
            rx=W*(0.07+0.22*p); ry=rx*0.34
            d.ellipse([W*0.22-rx,H*0.58-ry,W*0.22+rx,H*0.58+ry],outline=(214,242,255,int((1-p)*150)),width=max(2,int(2.0*S*ss)))
        drift(14, lambda i:(214,242,255), 2.0, 5.0, rise=1.0)
    elif kind=="snow":
        for i in range(20):
            fx=rnd.random(); fy=rnd.random(); sp=0.6+rnd.random()*0.8
            ph=(fy+t*0.05*sp)%1.0
            xx=W*(0.04+0.86*fx)+math.sin(t*0.7+i)*W*0.02
            yy=H*(0.06+0.86*ph)
            r=(2.2+rnd.random()*2.6)*S*ss
            a=int(190*(0.4+0.6*math.sin(math.pi*ph)))
            w1=max(1,int(1.1*S*ss))
            for j in range(3):
                ang=j*math.pi/3.0+i
                dx,dy=math.cos(ang)*r,math.sin(ang)*r
                d.line([(xx-dx,yy-dy),(xx+dx,yy+dy)],fill=(232,248,255,a),width=w1)
    elif kind=="pearl":
        for i in range(14):
            fx=rnd.random(); fy=rnd.random(); r=(5+rnd.random()*9)*S*ss
            ph=(fy+t*0.03)%1.0
            xx=W*(0.05+0.80*fx)+math.sin(t*0.4+i)*W*0.015
            yy=H*(0.12+0.74*ph)
            a=int(95*(0.35+0.65*math.sin(math.pi*ph)))
            d.ellipse([xx-r,yy-r,xx+r,yy+r],fill=(255,246,232,a),outline=(214,196,168,min(200,a+60)),width=max(1,S*ss))
    elif kind=="gold":
        drift(20, lambda i:(255,240,186) if i%3 else (240,190,88), 1.4, 4.0, rise=1.0)
        for i in range(5):
            ph=(t*0.45+i*0.2)%1.0
            xx=W*(0.10+0.68*((i*31)%10)/10.0); yy=H*(0.20+0.45*((i*17)%7)/7.0)
            _sprk4(d,xx,yy,(2.6+2.4*math.sin(ph*math.pi))*S*ss,(255,240,186,int(200*math.sin(ph*math.pi))))
    elif kind=="jade":
        drift(16, lambda i:(120,226,184) if i%2 else (214,255,238), 2.2, 5.4, rise=1.0)
    elif kind=="sakura":
        for i in range(16):
            fx=rnd.random(); fy=rnd.random(); sp=0.6+rnd.random()*0.7
            ph=(fy+t*0.055*sp)%1.0
            xx=W*(0.04+0.86*fx)+math.sin(t*0.8+i*1.3)*W*0.028
            yy=H*(0.05+0.88*ph)
            r=(3.4+rnd.random()*3.0)*S*ss
            rot=t*0.9*sp+i*1.7
            a=int(205*(0.45+0.55*math.sin(math.pi*ph)))
            pts=[]
            for j in range(10):
                an=j/10.0*TAU
                rr=r*(0.45+0.55*abs(math.cos(an)))
                pts.append((xx+math.cos(an+rot)*rr,yy+math.sin(an+rot)*rr*0.62))
            d.polygon(pts,fill=(255,190,214,a))
    elif kind=="star":
        for i in range(20):
            xx=W*(0.03+0.86*rnd.random()); yy=H*(0.08+0.84*rnd.random())
            tw=0.4+0.6*abs(math.sin(t*(0.7+rnd.random()*1.2)+i*1.3))
            r=(1.4+rnd.random()*2.0)*S*ss*tw
            a=int(215*tw)
            if i%4==0: _sprk4(d,xx,yy,r*2.2,(240,230,255,a))
            else: d.ellipse([xx-r,yy-r,xx+r,yy+r],fill=(220,204,255,a))
        ph=(t*0.12)%1.0
        if ph<0.28:
            u=ph/0.28
            x0=W*(0.72-u*0.34); y0=H*(0.12+u*0.30)
            d.line([(x0,y0),(x0-W*0.07,y0+H*0.058)],fill=(255,250,255,int(220*(1-u))),width=max(2,int(2.0*S*ss)))
    else:  # ember
        drift(18, lambda i:(255,214,150) if i%3 else (255,168,96), 1.6, 4.6, rise=1.0)
        for i in range(4):
            ph=(t*0.4+i*0.25)%1.0
            xx=W*(0.12+0.64*((i*29)%9)/9.0); yy=H*(0.62-ph*0.45)
            r=(8+6*((i*13)%5)/5.0)*S*ss
            d.ellipse([xx-r,yy-r*0.9,xx+r,yy+r*0.9],fill=(255,160,92,int(38*(1-ph))))
    layer=layer.resize((w,h),Image.Resampling.LANCZOS)
    img.alpha_composite(layer,(left,top))

def _skin_wait_capsule(img, skin, t, S):
    """等待态：玻璃胶囊 + 呼吸水波点（替代原来几乎看不清的一行浅字）。"""
    L=lambda v:int(round(v*S))
    if skin=="moon": txt="静候一曲…"
    elif skin=="lumen": txt=_lumen_spec()["wait"]
    else: txt="正在等待播放…"
    f=font(24)
    probe=ImageDraw.Draw(img)
    tw=probe.textlength(txt,font=f)
    pw=int(tw+L(70)); ph=int(L(58))
    patch=Image.new("RGBA",(max(8,pw),max(8,ph)),(0,0,0,0)); pd=ImageDraw.Draw(patch)
    if skin=="glass": fill=(10,34,68,158); outline=(190,228,255,198); tcol=(238,248,255,246); dcol=(255,226,168)
    elif skin=="moon": fill=(250,246,236,205); outline=(60,80,104,155); tcol=(26,42,62,244); dcol=(184,44,34)
    elif skin=="lumen":
        _ls=_lumen_spec()
        fill=_ls["wash"]+(212,); outline=_ls["accent"]+(215,); tcol=_ls["star"]+(250,); dcol=_ls["accent"]
    else: fill=(8,12,42,178); outline=(255,110,226,205); tcol=(214,244,255,246); dcol=(255,120,230)
    pd.rounded_rectangle([0,0,pw-1,ph-1],radius=ph//2,fill=fill,outline=outline,width=max(1,int(round(1.6*S))))
    tb=pd.textbbox((0,0),txt,font=f)
    pd.text((L(22), (ph-(tb[3]-tb[1]))/2-tb[1]), txt, font=f, fill=tcol)
    bx=int(L(22)+tw+L(12)); by=ph//2
    for k in range(3):
        phs=(t*1.5-k*0.18)%1.0
        s_=max(0.0,math.sin(phs*TAU))
        r=L(4.2)*(0.55+0.55*s_)
        a=int(65+170*s_)
        pd.ellipse([bx+k*L(14)-r,by-r,bx+k*L(14)+r,by+r],fill=dcol+(a,))
    img.alpha_composite(patch,(max(0,sx(150)),max(0,sy(292))))


_SKIN_BASE={}
def _skin_base(skin):
    """皮肤专用底层：左侧羽化暗场（只作用歌词区，向右渐隐至 62% 宽，人像区域不动）。"""
    key=(skin,_cfg.get("theme") if skin=="lumen" else "",WIN_W,WIN_H)
    if key in _SKIN_BASE: return _SKIN_BASE[key]
    if skin not in ("glass","cyber","lumen","moon"):
        base=Image.new("RGBA",(WIN_W,WIN_H),(0,0,0,0))
    else:
        if skin=="moon":
            # 宣纸暖底：只铺左侧并向右羽化归零，墨迹更沉、朱砂更亮，人像区不受影响
            col=(58,45,28); amax=0.21
            import numpy as _np
            xs=_np.arange(WIN_W,dtype=_np.float32)/(WIN_W*0.62)
            prof=_np.clip(1.0-xs,0.0,1.0)**1.65
            ys=_np.arange(WIN_H,dtype=_np.float32)/WIN_H
            yp=_np.clip(ys/0.10,0.0,1.0)*_np.clip((0.965-ys)/0.24,0.0,1.0)
            grain=1.0+0.05*_np.sin(_np.arange(WIN_H,dtype=_np.float32)*0.9)[:,None]
            a=(prof[None,:]*yp[:,None]*grain*amax*255.0).astype(_np.uint8)
            arr=_np.zeros((WIN_H,WIN_W,4),dtype=_np.uint8)
            arr[:,:,0]=col[0]; arr[:,:,1]=col[1]; arr[:,:,2]=col[2]; arr[:,:,3]=a
            base=Image.fromarray(arr,"RGBA")
            _SKIN_BASE[key]=base
            return base
        if skin=="lumen":
            _ls=_lumen_spec()
            if _ls["wash"] is None or _ls["amax"]<=0:
                base=Image.new("RGBA",(WIN_W,WIN_H),(0,0,0,0))
                _SKIN_BASE[key]=base
                return base
            col=_ls["wash"]; amax=_ls["amax"]
        else:
            col=(8,28,60) if skin=="glass" else (5,8,36)
            amax=0.36 if skin=="glass" else 0.64
        import numpy as _np
        xs=_np.arange(WIN_W,dtype=_np.float32)/(WIN_W*0.62)
        prof=_np.clip(1.0-xs,0.0,1.0)**1.55
        ys=_np.arange(WIN_H,dtype=_np.float32)/WIN_H
        yp=_np.clip(ys/0.10,0.0,1.0)*_np.clip((0.965-0.0-ys)/0.24,0.0,1.0)
        a=(prof[None,:]*yp[:,None]*amax*255.0).astype(_np.uint8)
        arr=_np.zeros((WIN_H,WIN_W,4),dtype=_np.uint8)
        arr[:,:,0]=col[0]; arr[:,:,1]=col[1]; arr[:,:,2]=col[2]; arr[:,:,3]=a
        base=Image.fromarray(arr,"RGBA")
    if len(_SKIN_BASE)>6: _SKIN_BASE.clear()
    _SKIN_BASE[key]=base
    return base

# ================= v1.28 歌词美术升级（材质 / 字内填墨 / 逐字落笔 / 点缀 / 落墨余韵） =================
_V28_FX={"high":1.0,"mid":0.55,"low":0.0}
_V28_CACHE={}; _V28_PAL={}; _V28_GRAD={}; _V28_SEAL={}; _V28_BRANCH={}; _V28_PILLAR={}


def _reset_font_caches():
    """切换字体 / 重载配置时清空所有字形贴图缓存。
    v1.57 修复：此前只清 _fc 与字体路径缓存，主行材质字(_V28_CACHE/_V28_GRAD)、
    印章(_V28_SEAL)、题跋(_COLOPHON)、行宽(_V28_ORNC) 仍复用旧字体贴图，
    导致「正在播放」大字、印章等仍显示旧字体直到重启或缓存自然淘汰。"""
    _fc.clear()
    _FONTPATH_CACHE["font"]=None; _FONTPATH_CACHE["val"]=None
    for _d in (_CH_CACHE,_LINE_WS,_SUB_CH,_GLYPH_BOT,_V28_CACHE,_V28_GRAD,_V28_SEAL,_V28_ORNC,_COLOPHON):
        try: _d.clear()
        except Exception: pass
    _SKIN_HEADER["key"]=None; _SKIN_HEADER["val"]=None
_ENERGY_C={"t":-9.0,"v":0.0}

def _v28_level():
    return _V28_FX.get(str(_cfg.get("fx_level","high")),1.0)

def _v28_orn_on():
    return bool(_cfg.get("ornament",True))

def _v28_energy():
    now=time.monotonic()
    if not _st.get("playing"):
        # v1.53：暂停时能量冻结在暂停前的值，不让底噪/爆音继续驱动光斑、墨迹和器物呼吸
        if _ENERGY_C.get("frozen") is not None: return _ENERGY_C["frozen"]
        _ENERGY_C["frozen"]=float(_ENERGY_C.get("v",0.0))
        return _ENERGY_C["frozen"]
    _ENERGY_C["frozen"]=None
    if now-_ENERGY_C["t"]<0.35: return _ENERGY_C["v"]
    _ENERGY_C["t"]=now; v=0.0
    try:
        with open(_AUDIO_STATE,"r",encoding="utf-8") as f: dd=json.load(f)
        if time.time()-float(dd.get("t",0))<1.2: v=max(0.0,min(1.0,float(dd.get("energy",0))*3.2))
    except Exception:
        v=0.0
    _ENERGY_C["v"]=v
    return v

def _v28_lc(c,k):
    return tuple(int(round(min(255,v+(255-v)*(k-1)))) for v in c[:3])

def _v28_dk(c,k):
    return tuple(int(round(max(0,v*k))) for v in c[:3])

def _v28_pal(skin,th):
    """v1.28 材质调色板：已唱渐变 / 当前字填墨渐变 / 未唱淡色 / 描边 / 点缀主题。"""
    key=(skin,_cfg.get("theme",""),str(_cfg.get("seal") or ""))
    p=_V28_PAL.get(key)
    if p: return p
    if skin=="moon":
        # v1.35：未填层从淡朱砂改成"墨色"——淡朱砂本身是红的，当前字一出现整字就红，
        # 唱的过程中颜色几乎不变，唱完瞬间跳墨色，观感上"从左往右逐渐变红"完全看不出来。
        # 改成墨色底 + 朱砂红按进度从左往右裁剪，才是用户要的"慢慢洇红"。
        p={"done_grad":[(0.02,(18,18,20)),(0.50,(8,8,10)),(0.96,(0,0,0))],
           "sing_grad":[(0.0,(236,100,68)),(0.40,(186,44,30)),(1.0,(128,22,16))],
           "und":(22,40,60),"und_a":0.62,"sing_hi":(255,214,190),
           "unsung":(22,40,60),"unsung_a":0.60,
           "stroke":(16,32,52),"stroke_a":0.0,
           "dot":(184,48,36),"acc":(184,44,34),"star":(255,250,238),
           "seal_col":(184,44,34),"seal_txt":str(_cfg.get("seal") or "墨"),"orn":"plum"}
    elif skin=="glass":
        p={"done_grad":[(0.02,(240,250,255)),(0.40,(200,232,255)),(1.0,(116,176,232))],
           "sing_grad":[(0.0,(255,255,255)),(0.5,(236,248,255)),(1.0,(164,216,255))],
           "und":(120,172,222),"und_a":0.50,"sing_hi":(255,250,236),
           "unsung":(206,230,250),"unsung_a":0.55,
           "stroke":(8,42,88),"stroke_a":0.30,
           "dot":(230,246,255),"acc":(255,226,168),"star":(255,246,222),
           "seal_col":(46,96,152),"seal_txt":str(_cfg.get("seal") or "澜"),"orn":"dew"}
    else:
        ls=_lumen_spec(); mo=ls["motif"]; done=ls["line"]; ac=ls["accent"]; st=ls["star"]
        if mo=="gold":
            dg=[(0.02,(255,246,212)),(0.36,(250,210,126)),(0.70,(206,148,54)),(1.0,(156,96,28))]
            sg=[(0.0,(255,255,252)),(0.5,(255,244,214)),(1.0,(248,210,140))]
        elif mo=="sakura":
            dg=[(0.02,(255,242,248)),(0.40,(255,196,216)),(1.0,(230,128,168))]
            sg=[(0.0,(255,255,255)),(0.55,(255,244,250)),(1.0,(255,208,228))]
        else:
            dg=[(0.02,_v28_lc(done,1.35)),(0.40,done),(1.0,_v28_dk(done,0.70))]
            sg=[(0.0,(255,255,255)),(0.5,_v28_lc(done,1.25)),(1.0,done)]
        orn={"gold":"foil","sakura":"sakura","ice":"snow","pearl":"pearl","emerald":"jade","twilight":"star","sunset":"ember"}.get(mo,"sakura")
        p={"done_grad":dg,"sing_grad":sg,"und":done,"und_a":0.52,"sing_hi":_v28_lc(sg[0][1],1.04),
           "unsung":done,"unsung_a":0.55,
           "stroke":ls["ink"],"stroke_a":0.32,
           "dot":ls["dot"],"acc":ac,"star":st,
           "seal_col":ac,"seal_txt":str(_cfg.get("seal") or ls["seal"]),"orn":orn}
    if len(_V28_PAL)>12: _V28_PAL.clear()
    _V28_PAL[key]=p
    return p

def _v28_vgrad(w,h,stops,y0=0,y1=None):
    if y1 is None: y1=h
    ys=np.arange(h,dtype=np.float32)
    pos=np.clip((ys-float(y0))/max(1.0,float(y1-y0)),0.0,1.0)
    arr=np.zeros((h,3),np.float32)
    ps=[s[0] for s in stops]
    for i in range(3):
        arr[:,i]=np.interp(pos,ps,[s[1][i] for s in stops])
    return np.repeat(arr[:,None,:],w,axis=1).astype(np.uint8)

def _v28_char_patch(ch, base_sz, sw, fill, stroke, glow_rgb, glow_k, d):
    """v1.28 材质字贴图：柔光 + 描边 + 渐变/纯色填充。fill=("grad",stops,alpha)|("solid",(r,g,b),alpha)"""
    cf=font_for(ch,base_sz)
    bb=d.textbbox((0,0),ch,font=cf,stroke_width=sw)
    gl=7 if glow_k>0 else 4
    pad=int(max(-bb[0],bb[2],-bb[1],bb[3])+gl+4)
    W=pad*2
    tmp=Image.new("RGBA",(W,W),(0,0,0,0))
    if glow_k>0.01:
        g=Image.new("L",(W,W),0)
        ImageDraw.Draw(g).text((pad,pad),ch,font=cf,fill=255,stroke_width=sw,stroke_fill=255)
        g=g.filter(ImageFilter.GaussianBlur(2.6)).point(lambda v:int(min(255,v*glow_k)))
        gl_l=Image.new("RGBA",(W,W),tuple(glow_rgb[:3])+(0,)); gl_l.putalpha(g)
        tmp.alpha_composite(gl_l)
    if stroke is not None and stroke[3]>0:
        sm=Image.new("L",(W,W),0)
        ImageDraw.Draw(sm).text((pad,pad),ch,font=cf,fill=255,stroke_width=sw,stroke_fill=255)
        sa=stroke[3]/255.0
        sm=sm if sa>=0.999 else sm.point(lambda v:int(v*sa))
        sl=Image.new("RGBA",(W,W),tuple(stroke[:3])+(0,)); sl.putalpha(sm)
        tmp.alpha_composite(sl)
    fm=Image.new("L",(W,W),0)
    ImageDraw.Draw(fm).text((pad,pad),ch,font=cf,fill=255)
    fa=fill[2]/255.0
    if fa<0.999: fm=fm.point(lambda v:int(v*fa))
    if fill[0]=="grad":
        bb2=Image.new("L",(W,W),0)
        ImageDraw.Draw(bb2).text((pad,pad),ch,font=cf,fill=255)
        bx=bb2.getbbox() or (0,0,W,W)
        g_arr=_v28_vgrad(W,W,fill[1],bx[1],bx[3])
        fl=Image.fromarray(g_arr,"RGB").convert("RGBA")
    else:
        fl=Image.new("RGBA",(W,W),tuple(fill[1][:3])+(0,))
    fl.putalpha(fm)
    tmp.alpha_composite(fl)
    return tmp,pad

def _v28_static_patch(ch, base_sz, sw, fill, stroke, glow_rgb, glow_k, d):
    """缓存裁剪后的字形贴图 (patch, ox, oy)：ox/oy 为字形原点 (x,y) 到贴图左上角的偏移。"""
    if fill[0]=="grad":
        fk=("g",tuple((round(s[0],2),tuple(s[1])) for s in fill[1]),fill[2])
    else:
        fk=("s",tuple(fill[1][:3]),fill[2])
    key=(ch,base_sz,sw,fk,tuple(stroke) if stroke else None,tuple(glow_rgb[:3]),round(glow_k,2),str(_cfg.get("font") or ""))
    it=_V28_CACHE.get(key)
    if it is None:
        raw,pad=_v28_char_patch(ch,base_sz,sw,fill,stroke,glow_rgb,glow_k,d)
        bb=raw.getbbox()
        if bb:
            it=(raw.crop(bb),pad-bb[0],pad-bb[1])
        else:
            it=(raw,pad,pad)
        if len(_V28_CACHE)>1500: _V28_CACHE.clear()
        _V28_CACHE[key]=it
    return it

def _v28_put_static(img, ch, x, y, base_sz, sw, fill, stroke, glow_rgb, glow_k, d, alpha=1.0, dy=0.0):
    qa=min(1.0,max(0.04,alpha))
    if qa<0.985:
        qa=round(qa*10)/10.0
        fill=(fill[0],fill[1],max(1,int(round(fill[2]*qa))))
        if stroke is not None:
            stroke=(stroke[0],stroke[1],stroke[2],max(1,int(round(stroke[3]*qa))))
        glow_k=glow_k*qa
    patch,ox,oy=_v28_static_patch(ch,base_sz,sw,fill,stroke,glow_rgb,glow_k,d)
    img.alpha_composite(patch,(int(round(x-ox)),int(round(y-oy+dy))))

def _v28_fill_data(ch, base_sz, sw, pal, glow_rgb, d):
    key=(ch,base_sz,sw,tuple(pal["sing_grad"][0][1]),tuple(pal["und"]),pal["und_a"],tuple(pal["stroke"]),tuple(glow_rgb[:3]),str(_cfg.get("font") or ""))
    fd=_V28_GRAD.get(key)
    if fd: return fd
    st=(pal["stroke"][0],pal["stroke"][1],pal["stroke"][2],int(round(255*pal["stroke_a"])))
    # v1.34：恢复 v1.28 用户认可的"淡朱砂打底 + 红色顺笔画洇开"动画。
    # v1.33 曾把未填层改成墨灰、并加 12% 软边，用户明确否掉（墨迹不像墨迹、渐变不像渐变）。
    # 这里回到 v1.28 的淡朱砂未填层，反差虽小但观感是水墨洇红，不是硬切。
    u_raw,pad=_v28_char_patch(ch,base_sz,sw,("solid",pal["und"],int(round(255*pal["und_a"]))),st,glow_rgb,0.85,d)
    f_raw,pad2=_v28_char_patch(ch,base_sz,sw,("grad",pal["sing_grad"],255),st,glow_rgb,0.85,d)
    bb=u_raw.getbbox() or (0,0,pad*2,pad*2)
    # 贴图统一裁剪到字形内容框（坐标原点 = 字形 (x,y) 相对裁剪框左上角的偏移 ox/oy）
    ox=pad-bb[0]; oy=pad-bb[1]; W=bb[2]-bb[0]; Hh=bb[3]-bb[1]
    under=u_raw.crop(bb); full=f_raw.crop(bb)
    cf=font_for(ch,base_sz)
    fm=Image.new("L",(W,Hh),0); ImageDraw.Draw(fm).text((ox,oy),ch,font=cf,fill=255)
    mask_np=np.frombuffer(fm.tobytes(),dtype=np.uint8).reshape(Hh,W).copy()
    ys_=np.where(mask_np.max(axis=1)>24)[0]
    top=int(ys_.min()) if len(ys_) else 0; bot=int(ys_.max())+1 if len(ys_) else Hh
    adv=d.textlength(ch,font=cf)
    # v1.35：去掉烘焙斜向高光带——白色高光让字发亮、不像水墨洇红，用户反馈"渐变不像渐变"。
    # 现在是干净的"墨色底 → 朱砂红从左往右推进"，配前沿柔光条，观感是毛笔字慢慢洇红。
    fd={"ox":ox,"oy":oy,"under":under,"full":full,"adv":adv,"w":W,"h":Hh,"top":top,"bot":bot}
    if len(_V28_GRAD)>260: _V28_GRAD.clear()
    _V28_GRAD[key]=fd
    return fd

_V28_EDGE={}
def _v28_edge_bar(pal, base_sz, h):
    key=(tuple(pal["sing_hi"]),base_sz,h)
    b=_V28_EDGE.get(key)
    if b: return b
    bw=max(8,int(base_sz*0.24))
    xs=np.linspace(-1,1,bw,dtype=np.float32)
    prof=np.exp(-(xs/0.45)**2)
    yy=np.arange(h,dtype=np.float32)
    fade=np.clip(np.minimum(yy,yy[::-1])/max(3.0,h*0.09),0.0,1.0)
    arr=(prof[None,:]*fade[:,None]*190.0).astype(np.uint8)
    lay=Image.new("RGBA",(bw,h),tuple(pal["sing_hi"])+(0,)); lay.putalpha(Image.fromarray(arr,"L"))
    if len(_V28_EDGE)>18: _V28_EDGE.clear()
    _V28_EDGE[key]=lay
    return lay

def _v28_draw_fill(img, ch, x, y, base_sz, sw, pal, glow_rgb, prog, heart_on, d, band=True):
    """当前字字内填墨（裁剪贴图版）：未填层 + 已填渐变（烘焙高光）按进度裁剪 + 前沿柔光条。
    v1.34：恢复 v1.28 原版观感——淡朱砂打底、红顺笔画一点点染过去、笔锋处一线柔光。"""
    fd=_v28_fill_data(ch,base_sz,sw,pal,glow_rgb,d)
    ox=int(round(x-fd["ox"])); oy=int(round(y-fd["oy"])); W=fd["w"]; Hh=fd["h"]
    if prog>=0.995:
        img.alpha_composite(fd["full"],(ox,oy)); return
    img.alpha_composite(fd["under"],(ox,oy))
    if prog<=0.002: return
    xa=fd["ox"]; xb=xa+fd["adv"]; xcut=xa+prog*(xb-xa)
    cut=max(0,min(W,int(round(xcut+max(1.5,base_sz*0.022)))))
    if cut>0:
        img.alpha_composite(fd["full"].crop((0,0,cut,Hh)),(ox,oy))
    # v1.37：去掉填墨前沿柔光条——那条亮红色竖线唱到 75%/98% 时停在字右缘，很突兀。
    # 只保留干净的"墨色底 → 朱砂红从左往右推进"，其余（墨圈飞白/红点追字/渐变）不变。

# ---------- 点缀：引首章 / 折枝 / 题跋 / 行尾小点 ----------
def _v28_bez(p0,p1,p2,p3,n=22):
    pts=[]
    for i in range(n+1):
        t=i/n; u=1-t
        pts.append((u*u*u*p0[0]+3*u*u*t*p1[0]+3*u*t*t*p2[0]+t*t*t*p3[0],
                    u*u*u*p0[1]+3*u*u*t*p1[1]+3*u*t*t*p2[1]+t*t*t*p3[1]))
    return pts

def _v28_seal_patch(pal, FM):
    txt=(pal.get("seal_txt") or "").strip()[:2].strip() or "印"
    s=max(18,int(FM*0.56)); key=(txt,tuple(pal["seal_col"]),s,str(_cfg.get("font") or ""))
    p=_V28_SEAL.get(key)
    if p: return p
    W=s*2+16
    lay=Image.new("RGBA",(W,W),(0,0,0,0)); d=ImageDraw.Draw(lay)
    d.rounded_rectangle([8,8,W-8,W-8],radius=int(W*0.11),fill=tuple(pal["seal_col"])+(236,))
    ins=int(W*0.045)
    d.rounded_rectangle([8+ins,8+ins,W-8-ins,W-8-ins],radius=int(W*0.075),outline=(255,250,244,205),width=max(2,int(W*0.020)))
    try: f=font(int(s*2*(0.60 if len(txt)==1 else 0.40)))
    except Exception: f=font(int(s*2*0.5))
    bb=d.textbbox((0,0),txt,font=f)
    d.text(((W-(bb[2]-bb[0]))/2-bb[0],(W-(bb[3]-bb[1]))/2-bb[1]),txt,font=f,fill=(255,250,244,250))
    lay=lay.filter(ImageFilter.GaussianBlur(0.4)).resize((s+8,s+8),Image.Resampling.LANCZOS)
    p=(lay,4)
    if len(_V28_SEAL)>14: _V28_SEAL.clear()
    _V28_SEAL[key]=p
    return p

def _v28_branch_patch(orn, pal, FM):
    key=(orn,tuple(pal["dot"]),tuple(pal["acc"]),tuple(pal["star"]),FM)
    b=_V28_BRANCH.get(key)
    if b: return b
    W0,H0=320,120
    w=max(40,int(FM*2.15)); h=max(15,int(round(w*H0/W0)))
    lay=Image.new("RGBA",(w*2,h*2),(0,0,0,0)); d=ImageDraw.Draw(lay)
    kx=w*2.0/W0; ky=h*2.0/H0
    def LN(pts,color,width): d.line([(x*kx,y*ky) for x,y in pts],fill=color,width=max(1,int(round(width*kx))),joint="curve")
    def DOT(x,y,r,color): d.ellipse([x*kx-r*kx,y*ky-r*ky,x*kx+r*kx,y*ky+r*ky],fill=color)
    def BLOSSOM(fx,fy,fr,petal,center):
        cx_,cy_=fx*kx,fy*ky; r=fr*kx
        for k in range(5):
            a=-math.pi/2+k*TAU/5
            px=cx_+math.cos(a)*r*0.60; py=cy_+math.sin(a)*r*0.60*0.92
            pts=[]
            for i in range(14):
                th_=TAU*i/14
                ex=math.cos(th_)*r*0.62; ey=math.sin(th_)*r*0.62*0.72
                pts.append((px+ex*math.cos(a)-ey*math.sin(a),py+ex*math.sin(a)+ey*math.cos(a)))
            d.polygon(pts,fill=petal)
        d.ellipse([cx_-r*0.24,cy_-r*0.24,cx_+r*0.24,cy_+r*0.24],fill=center)
    if orn=="plum":
        br=(40,52,70,215)
        LN(_v28_bez((10,100),(84,62),(166,84),(240,48)),br,3); LN(_v28_bez((166,84),(206,96),(264,88),(304,64)),br,2)
        LN(_v28_bez((110,74),(122,60),(132,52),(142,44)),br,2); LN(_v28_bez((204,68),(214,78),(222,86),(228,94)),br,2); LN(_v28_bez((254,70),(264,60),(272,52),(280,42)),br,2)
        for (fx,fy,fr) in [(106,70,17),(186,60,14),(256,82,13),(302,60,9)]:
            BLOSSOM(fx,fy,fr,(192,52,38,242),(255,238,218,252))
        for (bx_,by_) in [(56,88),(142,42),(230,48),(276,46)]: DOT(bx_,by_,4.6,(192,52,38,218))
        DOT(62,30,3.5,(190,50,36,150)); DOT(286,24,3.0,(190,50,36,140))
    elif orn=="foil":
        LN(_v28_bez((8,96),(80,46),(170,58),(300,28)),(238,172,64,230),2)
        LN(_v28_bez((120,72),(190,88),(250,82),(296,60)),(238,172,64,190),2)
        for (fx,fy,fs,fr) in [(70,72,8,0.25),(122,44,13,-0.3),(180,66,9,0.45),(236,40,11,0.15),(282,64,7,-0.2),(30,92,6,0.3)]:
            pts=[]
            for (px,py) in [(1,0),(0,0.62),(-1,0),(0,-0.62)]:
                rx_=px*fs*math.cos(fr)-py*fs*math.sin(fr); ry_=px*fs*math.sin(fr)+py*fs*math.cos(fr)
                pts.append((fx+rx_,fy+ry_))
            d.polygon([(x*kx,y*ky) for x,y in pts],fill=(246,184,72,250))
            d.polygon([(fx*kx,(fy-fs*0.62)*ky),((fx+fs*0.55)*kx,(fy-fs*0.05)*ky),((fx+fs*0.1)*kx,(fy-fs*0.05)*ky)],fill=(255,246,214,255))
        _sprk4(d,156*kx,30*ky,9*kx,(255,236,172,240)); _sprk4(d,212*kx,86*ky,5.5*kx,(255,236,172,215))
        for (dx,dy) in [(94,94),(262,34),(198,44)]: DOT(dx,dy,2.2,(255,236,180,220))
    elif orn=="sakura":
        br=(112,58,80,220)
        LN(_v28_bez((8,102),(80,64),(162,78),(238,48)),br,3); LN(_v28_bez((238,48),(262,42),(284,38),(304,34)),br,2)
        LN(_v28_bez((118,72),(128,58),(138,50),(148,42)),br,2); LN(_v28_bez((214,58),(226,68),(236,78),(244,90)),br,2)
        for (fx,fy,fr) in [(102,74,17),(168,52,15),(252,64,12)]:
            BLOSSOM(fx,fy,fr,(255,176,204,242),(255,242,247,252))
        for (bx_,by_) in [(56,92),(146,42),(222,46),(292,52)]: DOT(bx_,by_,4.6,(255,170,200,225))
        DOT(60,28,3.5,(255,170,200,170)); DOT(288,86,3.0,(255,170,200,140))
    else:
        col=tuple(pal["dot"]); stara=tuple(pal["star"]); acc=tuple(pal["acc"])
        LN(_v28_bez((10,96),(88,52),(206,62),(304,38)),col+(150,),2)
        if orn=="snow":
            for (fx,fy,fr) in [(96,70,12),(182,52,15),(264,64,10)]:
                cx_,cy_=fx*kx,fy*ky; r=fr*kx
                for j in range(3):
                    ang=j*math.pi/3+0.4; dx,dy=math.cos(ang)*r,math.sin(ang)*r
                    d.line([(cx_-dx,cy_-dy),(cx_+dx,cy_+dy)],fill=stara+(235,),width=max(2,int(kx*1.6)))
                d.ellipse([cx_-kx*1.6,cy_-kx*1.6,cx_+kx*1.6,cy_+kx*1.6],fill=(255,255,255,250))
            for (dx,dy) in [(56,88),(228,36),(300,70)]: DOT(dx,dy,2.2,stara+(200,))
        elif orn=="pearl":
            LN(_v28_bez((14,98),(90,56),(200,58),(300,36)),(246,232,206,170),2)
            for (fx,fy,fr) in [(100,74,11),(186,52,13),(262,58,9)]:
                cx_,cy_=fx*kx,fy*ky; r=fr*kx
                d.ellipse([cx_-r,cy_-r,cx_+r,cy_+r],fill=tuple(acc)+(235,))
                d.ellipse([cx_-r*0.62,cy_-r*0.66,cx_-r*0.05,cy_-r*0.10],fill=(255,252,244,225))
            for (dx,dy) in [(56,92),(226,34),(300,66)]: DOT(dx,dy,2.4,(255,250,236,210))
        elif orn=="jade":
            LN(_v28_bez((14,98),(90,56),(200,58),(300,36)),(120,220,180,160),2)
            for (fx,fy,fr,rot) in [(96,74,13,0.5),(182,52,15,-0.3),(262,60,10,0.7)]:
                cx_,cy_=fx*kx,fy*ky; r=fr*kx; pts=[]
                for i in range(14):
                    a=TAU*i/14; ex=math.cos(a)*r; ey=math.sin(a)*r*0.46
                    pts.append((cx_+ex*math.cos(rot)-ey*math.sin(rot),cy_+ex*math.sin(rot)+ey*math.cos(rot)))
                d.polygon(pts,fill=(126,228,188,235)); d.line([pts[0],pts[7]],fill=(214,255,238,190),width=max(1,int(kx)))
            for (dx,dy) in [(56,92),(226,34),(300,68)]: DOT(dx,dy,2.2,(210,255,236,200))
        elif orn=="star":
            LN(_v28_bez((14,98),(90,56),(200,58),(300,36)),(200,180,255,140),2)
            _sprk4(d,100*kx,72*ky,11*kx,stara+(240,)); _sprk4(d,186*kx,50*ky,14*kx,stara+(245,)); _sprk4(d,266*kx,60*ky,9*kx,stara+(220,))
            for (dx,dy) in [(56,90),(232,32),(300,68),(150,88)]: DOT(dx,dy,2.2,col+(210,))
        elif orn=="ember":
            LN(_v28_bez((14,98),(90,56),(200,58),(300,36)),acc+(150,),2)
            for (fx,fy,fr) in [(96,74,9),(184,52,12),(262,60,8)]:
                cx_,cy_=fx*kx,fy*ky
                d.ellipse([cx_-fr*kx*1.6,cy_-fr*kx*0.8,cx_+fr*kx*1.6,cy_+fr*kx*0.8],fill=acc+(70,))
                d.ellipse([cx_-fr*kx*0.6,cy_-fr*kx*0.6,cx_+fr*kx*0.6,cy_+fr*kx*0.6],fill=(255,236,190,230))
            _sprk4(d,150*kx,36*ky,7*kx,(255,226,170,230))
            for (dx,dy) in [(56,90),(230,32),(300,66)]: DOT(dx,dy,2.2,(255,220,160,210))
        else:
            LN(_v28_bez((14,98),(90,56),(200,58),(300,36)),acc+(150,),2)
            for (fx,fy,fr) in [(100,74,10),(188,52,12),(264,60,9)]:
                cx_,cy_=fx*kx,fy*ky; r=fr*kx
                d.ellipse([cx_-r,cy_-r*1.06,cx_+r,cy_+r*1.06],fill=(190,232,255,215))
                d.ellipse([cx_-r*0.45,cy_-r*0.5,cx_-r*0.02,cy_-r*0.08],fill=(255,255,255,240))
            _sprk4(d,152*kx,34*ky,8*kx,(255,246,222,235))
            for (dx,dy) in [(56,92),(232,34),(300,66)]: DOT(dx,dy,2.2,(230,246,255,215))
    lay=lay.resize((w,h),Image.Resampling.LANCZOS)
    if len(_V28_BRANCH)>16: _V28_BRANCH.clear()
    _V28_BRANCH[key]=(lay,w,h)
    return _V28_BRANCH[key]

_TDOT={}
def _v28_tail_dot(img, cx, cy, r, col, a=155):
    r=max(2.0,r); q=r*1.7
    key=(round(r,1),tuple(col[:3]),int(a))
    it=_TDOT.get(key)
    if it is None:
        s=int(q*2)+2
        lay=Image.new("RGBA",(s,s),(0,0,0,0)); dd=ImageDraw.Draw(lay)
        c_=s/2.0
        dd.polygon([(c_,c_-r),(c_+r*0.62,c_),(c_,c_+r),(c_-r*0.62,c_)],fill=tuple(col[:3])+(int(a),))
        it=(lay,s,q)
        if len(_TDOT)>60: _TDOT.clear()
        _TDOT[key]=it
    lay,s,q=it
    x0=int(cx-q); y0=int(cy-q)
    if x0<0 or y0<0 or x0+s>WIN_W or y0+s>WIN_H: return
    img.alpha_composite(lay,(x0,y0))

_COLOPHON={}
def _v28_colophon(img, pal, text, x, y, fs):
    if not text: return
    fs_i=max(12,int(fs))
    key=(text,fs_i,tuple(pal["dot"][:3]),str(_cfg.get("font") or ""))
    it=_COLOPHON.get(key)
    if it is None:
        try: f=font(fs_i)
        except Exception: return
        tw=int(f.getlength(text))+6; thh=int(fs*1.45)+4
        lay=Image.new("RGBA",(tw,thh),(0,0,0,0)); dd=ImageDraw.Draw(lay)
        dd.text((1,1),text,font=f,fill=tuple(pal["dot"])+(200,))
        it=(lay,tw,thh)
        if len(_COLOPHON)>24: _COLOPHON.clear()
        _COLOPHON[key]=it
    lay,tw,thh=it
    x=int(x); y=int(y)
    if x<0 or y<0 or x+tw>WIN_W or y+thh>WIN_H: return
    img.alpha_composite(lay,(x,y))

def _v28_pillar(img, skin, pal, x_hl, w_hl, cy, FM, t, strength=1.0):
    """当前字背后柔光柱：暗晕 + 主题柔光，随海浪/音量呼吸（4 档缓存贴图）。"""
    k=(0.42+0.58*(0.5+0.5*math.sin(TAU*t/SEA_LOOP+0.6))*(0.55+0.45*_v28_energy()))*strength
    kq=max(1,min(4,int(round(k*4))))
    key=(skin,tuple(pal["acc"]),tuple(pal["star"]),FM,kq)
    p=_V28_PILLAR.get(key)
    if p is None:
        tw=max(8,int(FM*2.25)); th=max(8,int(FM*2.75))
        dk_l=Image.new("RGBA",(tw,th),(0,0,0,0))
        ImageDraw.Draw(dk_l).ellipse([tw*0.16,th*0.13,tw*0.84,th*0.88],fill=(10,18,34,40))
        dk_l=dk_l.filter(ImageFilter.GaussianBlur(max(2.5,tw*0.065)))
        lt_l=Image.new("RGBA",(tw,th),(0,0,0,0)); dl=ImageDraw.Draw(lt_l)
        q=kq/4.0
        dl.ellipse([tw*0.19,th*0.13,tw*0.81,th*0.87],fill=tuple(pal["acc"])+(int(44*q),))
        dl.ellipse([tw*0.29,th*0.20,tw*0.71,th*0.78],fill=tuple(pal["star"])+(int(50*q),))
        lt_l=lt_l.filter(ImageFilter.GaussianBlur(max(2.0,tw*0.060)))
        p=Image.alpha_composite(dk_l,lt_l)
        if len(_V28_PILLAR)>28: _V28_PILLAR.clear()
        _V28_PILLAR[key]=p
    tw,th=p.size
    left=int(x_hl+w_hl*0.5-tw/2.0); top=int(cy-FM*0.98)
    if left<0 or top<0 or left+tw>WIN_W or top+th>WIN_H: return
    img.alpha_composite(p,(left,top))

def _v28_foot_ripple(img, pal, cx, y_ring, adv, age, strength=1.0):
    """已唱字脚下的余韵涟漪：扩散一圈 + 内圈，淡出。"""
    if age<0.0 or age>1.05: return
    u=age/1.05
    rx=adv*(0.40+0.52*u); ry=max(3.0,rx*0.20)
    a=int((1.0-u)**1.4*92*strength)
    if a<6: return
    pad=int(rx*0.22)+4
    wdt=int(rx*2)+pad*2; hgt=int(ry*2)+pad*2
    if wdt<8 or hgt<8: return
    lay=Image.new("RGBA",(wdt,hgt),(0,0,0,0)); dd=ImageDraw.Draw(lay)
    dd.ellipse([pad,pad,wdt-pad,hgt-pad],outline=tuple(pal["dot"])+(a,),width=max(1,int(round(1.5*SCALE))))
    if u<0.45:
        a2=int((0.45-u)/0.45*a*0.62)
        ox=int(rx*0.26); oy=int(ry*0.26)
        dd.ellipse([pad+ox,pad+oy,wdt-pad-ox,hgt-pad-oy],outline=tuple(pal["dot"])+(a2,),width=1)
    img.alpha_composite(lay,(int(cx-rx-pad),int(y_ring-ry-pad)))

def _v28_row_w(txt, size, d):
    """缓存的一行文字像素宽（按字求和，与渲染一致）。"""
    if not txt: return 0.0
    key=(txt,int(size),str(_cfg.get("font") or "")); w=_V28_ORNC.get(key)
    if w is None:
        try: w=sum(d.textlength(c,font=font_for(c,int(size))) for c in txt)
        except Exception: w=0.0
        if len(_V28_ORNC)>80: _V28_ORNC.clear()
        _V28_ORNC[key]=w
    return w

def _v28_draw_ornaments(img, skin, th, pal, d, meta, start_x, base_y, total_w, FM, idx, lines, mid, RW, BX, BY, GP):
    """主行旁的装饰：左侧引首章 + 副行右侧折枝 + 折枝下题跋小字。
    v1.30：折枝只放在副行（及下下行）文字末端之外的空白列，绝不压到歌词；
    右侧空间不够时等比缩小，仍放不下就省略。"""
    S=SCALE
    try:
        seal,spad=_v28_seal_patch(pal,FM)
        sw_=seal.size[0]-2*spad
        sx0=int(start_x-sw_-0.16*FM); sy0=int(base_y-FM*0.86)
        if sx0>=4 and sy0>=4 and sx0+seal.size[0]<=WIN_W and sy0+seal.size[1]<=WIN_H+spad:
            img.alpha_composite(seal,(sx0-spad,sy0-spad))
    except Exception: pass
    if mid+1>=RW or idx+1>=len(lines): return
    stxt=lines[idx+1][1] if lines[idx+1] and len(lines[idx+1])>1 else ""
    if not stxt: return
    # v1.30：字号与渲染保持一致——主/副行实际用逻辑字号（不乘 SCALE），只有布局坐标乘缩放。
    ms=int(_cfg["main"]); sub_sz=int(_cfg["sub"])
    try:
        sub_total=_v28_row_w(stxt,sub_sz,d)
    except Exception: return
    if sub_total<=0: return
    SX=float(sx(BX))                    # 副行实际左端（与渲染副行同一坐标）
    if SX+sub_total>WIN_W-20: SX=max(8,WIN_W-20-sub_total)
    try: sub_by=sy(BY+(mid+1)*GP)+int(10*S)
    except Exception: return
    guard=int(WIN_W*0.54)              # 人像区起点：点缀不出这个界
    try:
        br,bw,bh=_v28_branch_patch(pal["orn"],pal,ms)
    except Exception:
        return
    # 安全左边界 = 副行末尾 与 下下行末尾 的较大值 + 间距（折枝纵向会跨到下一行的高度，不能压到它）
    right_sub=SX+sub_total
    right_next=right_sub
    if idx+2<len(lines) and lines[idx+2] and len(lines[idx+2])>1:
        ntxt=lines[idx+2][1]
        nx=float(sx(BX))
        ntw=_v28_row_w(ntxt,sub_sz,d)
        if nx+ntw>WIN_W-20: nx=max(8,WIN_W-20-ntw)
        right_next=nx+ntw
    x_left=max(right_sub,right_next)+0.16*FM
    avail=guard-x_left
    k=min(1.0,avail/float(max(1,bw)))
    fs=max(13.0,0.40*sub_sz)
    if k>=0.55:
        # A. 副行右侧空白列（文字末端之外）
        bx=int(round(x_left)); dw=max(24,int(round(bw*k))); dh=max(10,int(round(bh*k)))
        by_=int(round(sub_by-dh*0.80))
    else:
        # B. 右侧被长句/人像区占满：退到歌词块左下的落款位（所有行下方，不碰任何字）
        li_last=min(len(lines)-1, idx-mid+RW-1)
        rr_last=li_last-(idx-mid)
        if rr_last<0: return
        try: y_last=sy(BY+rr_last*GP)+int(10*S)
        except Exception: return
        top=y_last+int(sub_sz*0.78)
        avail_h=(WIN_H-14)-top-int(fs*1.55)
        k=min(1.0,avail_h/float(max(1,bh)))
        if k<0.42: return
        bx=max(8,int(sx(BX))); dw=max(24,int(round(bw*k))); dh=max(10,int(round(bh*k)))
        by_=int(top)
    if k<0.42: return
    br_k=br if (dw==bw and dh==bh) else br.resize((dw,dh),Image.Resampling.LANCZOS)
    if bx>=0 and by_>=0 and bx+dw<=WIN_W and by_+dh<=WIN_H:
        img.alpha_composite(br_k,(bx,by_))
        song=(meta.get("songname") or meta.get("title") or "").strip()
        artist=(meta.get("artist") or "").strip()
        if song and _v28_level()>=0.9:
            txt=(song[:10]+(" · "+artist[:8] if artist else "")).strip()
            _v28_colophon(img,pal,txt,bx+int(0.03*ms*k),by_+dh+max(1,int(0.02*FM)),fs)

_V28_ORNC={}
_V28_FADE={"theme":None,"t0":-9.0,"prev":None,"last":None}
def _v28_theme_fade(img, t):
    """换肤转场：主题切换后 0.55s 内把旧画面与新画面交叉淡化（PIL Image.blend，C 级混合）。"""
    tk=(_cfg.get("theme",""),bool(_cfg.get("heart",True)))
    if _V28_FADE["theme"] is None:
        _V28_FADE["theme"]=tk
    elif _V28_FADE["theme"]!=tk:
        _V28_FADE["theme"]=tk; _V28_FADE["t0"]=t
        _V28_FADE["prev"]=_V28_FADE["last"]
        _V28_FADE["last"]=None
    pv=_V28_FADE["prev"]
    if pv is not None:
        u=min(1.0,(t-float(_V28_FADE["t0"]))/0.55)
        if u>=1.0:
            _V28_FADE["prev"]=None; pv=None
        elif u>0.0:
            e=u*u*(3.0-2.0*u)
            try:
                img=Image.blend(pv,img,e)
            except Exception:
                _V28_FADE["prev"]=None
    _V28_FADE["last"]=img
    return img


# ================= v1.70 解锁态工具条（锁定 / 经典多行 / 两行式 / 设置） =================
def _tb_metrics():
    """工具条尺寸度量：逻辑字号 19 随 SCALE 放大，4 个胶囊按钮 + 2 条分隔线。"""
    sc=SCALE if SCALE>1e-6 else 1.0
    f=font(int(19*sc))
    mode=_cfg.get("lyric_mode","classic")
    items=[("lock","锁定",False),("mode:classic","经典多行",mode=="classic"),
           ("mode:two","两行式",mode=="two"),("settings","设置",False)]
    pad=int(13*sc); gap=int(4*sc); sep=int(10*sc); op=int(6*sc); h=int(34*sc)
    widths=[]
    for act,label,active in items:
        try: tw=float(f.getlength(label))
        except Exception:
            try: tw=float(ImageDraw.Draw(Image.new("RGBA",(8,8))).textlength(label,font=f))
            except Exception: tw=len(label)*h*0.5
        widths.append(int(round(tw))+pad*2)
    total=sum(widths)+gap*(len(items)-1)+sep*2+op*2
    return f,items,widths,h,total,gap,sep,op

def _tb_geom():
    """锚定在歌词块上方：经典模式对齐 base_x，两行式对齐 two_x 中线；顶边放不下时挪到歌词下方。"""
    f,items,widths,h,total,gap,sep,op=_tb_metrics()
    sc=SCALE if SCALE>1e-6 else 1.0
    mode=_cfg.get("lyric_mode","classic")
    try:
        if mode=="two":
            ax=sx(float(_cfg.get("two_x",688.0))); ay=sy(float(_cfg.get("two_y",141.0)))
        else:
            ax=sx(float(_cfg.get("base_x",205.0))); ay=sy(float(_cfg.get("base_y",72.0)))
    except Exception:
        ax,ay=0,0
    g=int(8*sc)
    if mode=="two":
        x=int(round(ax-total/2.0)); y=ay-h-g
    else:
        x=ax; y=ay-h-g
    if y<6:
        try:
            if mode=="two":
                bot=sy(float(_cfg.get("two_y",141.0))+float(_cfg.get("gap",112)))+int(float(_cfg.get("sub",42))*sc)+int(14*sc)
            else:
                bot=sy(float(_cfg.get("base_y",72.0))+min(int(_cfg.get("rows",6))-1,3)*float(_cfg.get("gap",112)))+int(float(_cfg.get("main",86))*sc)+int(14*sc)
            y=max(6,min(WIN_H-h-6,bot))
        except Exception:
            y=6
    x=max(6,min(WIN_W-total-6,x)); y=max(6,min(WIN_H-h-6,y))
    return x,y,total,h,widths,gap,sep,op,f,items

def _draw_toolbar(img):
    """在解锁态把操作条画到帧上；命中矩形（屏幕像素）存 _st["ui_hits"]，锁定时清空。"""
    if _cfg.get("win_locked",False):
        _st["ui_hits"]=[]; return img
    sc=SCALE if SCALE>1e-6 else 1.0
    x,y,tw,th_,widths,gap,sep,op,f,items=_tb_geom()
    try: d2=ImageDraw.Draw(img,"RGBA")
    except Exception: d2=ImageDraw.Draw(img)
    rad=th_//2
    try: d2.rounded_rectangle([x+1,y+2,x+tw+1,y+th_+2],radius=rad,fill=(0,0,0,64))
    except Exception: pass
    try: d2.rounded_rectangle([x,y,x+tw,y+th_],radius=rad,fill=(15,21,33,212),outline=(255,255,255,44),width=max(1,int(round(sc*0.7))))
    except Exception: pass
    hx=hy=-99999
    try:
        cp=POINT()
        if user32.GetCursorPos(ctypes.byref(cp)): hx,hy=cp.x,cp.y
    except Exception: pass
    hits=[]; cx=x+op; pad_y=int(5*sc)
    for i,(act,label,active) in enumerate(items):
        bw=widths[i]; bx0=cx; by0=y+pad_y; bx1=cx+bw; by1=y+th_-pad_y
        hovered=(bx0<=hx<=bx1 and by0<=hy<=by1)
        try:
            if active:
                d2.rounded_rectangle([bx0,by0,bx1,by1],radius=(by1-by0)//2,fill=(112,166,255,100),outline=(160,202,255,126),width=max(1,int(round(sc*0.6))))
            elif hovered:
                d2.rounded_rectangle([bx0,by0,bx1,by1],radius=(by1-by0)//2,fill=(255,255,255,34))
        except Exception: pass
        col=(255,255,255,246) if (active or hovered) else (216,226,241,198)
        try: d2.text(((bx0+bx1)/2.0,(by0+by1)/2.0-0.5),label,font=f,fill=col,anchor="mm")
        except Exception:
            try: d2.text((bx0+int(4*sc),by0+int(2*sc)),label,font=f,fill=col)
            except Exception: pass
        hits.append((bx0,by0,bx1,by1,act))
        if i==0 or i==2:
            sx_=bx1+gap+sep//2
            try: d2.line([sx_,y+int(10*sc),sx_,y+th_-int(10*sc)],fill=(255,255,255,44),width=max(1,int(round(sc*0.7))))
            except Exception: pass
            cx=bx1+gap+sep+gap
        else:
            cx=bx1+gap
    _st["ui_hits"]=hits
    return img


def render_wave_layer(pos):
    # v1.17：句尾停留期间冻结显示进度，最后一个字多亮一会；停完自然接上，不跳字。
    _hold=float(_st.get("hold_total",0.0)) if _cfg.get("lead_auto",True) else 0.0
    pos=pos+eff_lead()-_hold
    _hold_now=time.monotonic()
    if _cfg.get("lead_auto",True) and _hold_now < float(_st.get("hold_until",0.0) or 0.0):
        pos=float(_st.get("hold_pos",pos))
    skin=SKIN_OF.get(_cfg.get("theme",""),"")
    # v1.53 暂停冻结：暂停时所有动画时钟（海浪/光斑/粒子/墨迹/飞白）都停在暂停瞬间，画面完全静止；
    # 继续播放时从同一时刻接着走，不会跳变。渲染仍继续跑（让用户拖进度条/切歌时能立即重绘）。
    _t_real=time.monotonic()
    # 只有「已加载歌词且暂停」才冻结动画时钟；等待点歌的空闲画面仍保持呼吸/等待动效。
    if _st.get("playing") or not _st.get("lines"):
        _st["anim_t"]=_t_real
    elif _st.get("anim_t") is None:
        _st["anim_t"]=_t_real
    t=float(_st.get("anim_t"))
    if skin and _cfg.get("heart",True):
        img=_skin_frame_base(skin,t)
    else:
        img=_skin_base(skin).copy() if skin else Image.new("RGBA",(WIN_W,WIN_H),(0,0,0,0))
    d=ImageDraw.Draw(img)
    _st["img"]=img                 # 供 draw_ch 贴图复用（字形缓存）
    _rows_rects=[]                 # 供鼠标拖动命中的歌词文字矩形（屏幕像素）
    _st["lyric_rects"]=_rows_rects
    lines=_st["lines"]
    th=TH()
    if skin=="lumen": th=_lumen_th(th)
    _v28lv=_v28_level() if skin else 0.0
    _v28orn=(_v28lv>0.3) and _v28_orn_on()
    pal=_v28_pal(skin,th) if skin else None
    FM=int(_cfg["main"]*SCALE); FSB=int(_cfg["sub"]*SCALE)
    BX=_cfg["base_x"]; BY=_cfg["base_y"]; GP=_cfg["gap"]; RW=int(_cfg["rows"])
    _two_bl=(_cfg.get("lyric_mode","classic")=="two")
    if _two_bl:
        # v1.70 两行式（QQ 音乐）：BX 是水平中线（1376 逻辑），BY 是当前句顶部（768 逻辑）；只画当前句 + 下一句
        try: BX=float(_cfg.get("two_x",688.0))
        except Exception: BX=688.0
        try: BY=float(_cfg.get("two_y",141.0))
        except Exception: BY=141.0
        RW=2
    wave_scale=float(_cfg["wave"])
    p=None
    breath=0.5+0.5*math.sin(TAU*t/SEA_LOOP+0.9)
    main_splash=None
    if not lines:
        if skin:
            _skin_idle_scene(img,skin,t,SCALE)
            _skin_wait_capsule(img,skin,t,SCALE)
            _rows_rects.append((sx(150),sy(292),sx(150)+int(font(24).getlength((_lumen_spec()["wait"] if skin=="lumen" else ("静候一曲…" if skin=="moon" else "正在等待播放…")))*1.2)+150*SCALE, sy(292)+70*SCALE))
        else:
            hint="♫  歌词加载中…" if _st["key"] not in (None,"","__none__") else "♫  等待 QQ 音乐播放…"
            d.text((sx(150),sy(300)),hint,font=font(FSB),fill=(150,200,235,210))
    else:
        idx=0
        for i,item in enumerate(lines):
            if item[0]<=pos: idx=i
            else: break
        # ===== 句级微调：进入新句的一瞬间，用累积误差设定本句字速 =====
        # 先把 phrase_rate 造成的位置偏移固化进基准，再换速率，保证画面连续不跳字。
        if idx!=_st.get("phrase_idx",-1):
            prev_pi=_st.get("phrase_idx",-1)
            _st["line_wall"]=time.monotonic()
            if skin and prev_pi>=0 and _st.get("_main_geo"):
                _mg=_st["_main_geo"]
                _st["_fade_line"]={"x":float(_mg.get("x",0)),"y":float(_mg.get("y",0)),
                                   "w":float(_mg.get("w",200)),"fm":int(_mg.get("fm",FM)),"t":time.monotonic()}
            if prev_pi>=0 and _st["playing"]:
                # 把上一句用 phrase_rate 走出的位置折算回 rate=1 基准
                elapsed=max(0.0,time.monotonic()-_st["wall"])
                _st["pos"]=_st["pos"]+elapsed*_st["rate"]*_st.get("phrase_rate",1.0)
                _st["wall"]=time.monotonic()
            _st["phrase_idx"]=idx
            err=_st.get("phrase_err",0.0)
            # 落后(err>0)→字速略快；超前(err<0)→略慢。限幅 ±12%，几句话内温和追平。
            _st["phrase_rate"]=1.0   # v1.29：字速恒定（进度纠偏由 refresh_smtc 伺服负责）
            # 用完后清掉，避免下一句重复套用同一误差
            _st["phrase_err"]=0.0
            # v1.17：句首只算出本句要调多少，真正调整放到本句句尾（最后一个字后多停一会）
            if idx>prev_pi and prev_pi>=0:
                line_micro_adjust(pos,lines,idx)
        # 主行固定在第 4 排（0-indexed 的 3），不随 idx 上移。
        # 前面几排(li<0)用于展示歌曲信息(歌名/歌手/作词/作曲/编曲)+已唱歌词；
        # 这样唱第一句时第一句也在第 4 排，最上面是歌曲信息，符合 QQ 音乐习惯。
        if _two_bl:
            # v1.70 两行式：第 0 行=当前句（主行渲染），第 1 行=下一句（副行渲染），不显示歌名/歌手/其它行
            mid=0
            start=idx
            row_items=[(0,idx,lines[idx])]
            if idx+1<len(lines): row_items.append((1,idx+1,lines[idx+1]))
        else:
            mid=3 if RW>3 else RW-1
            start=idx-mid
            row_items=[]
            for rr in range(RW):
                li=start+rr
                if li>=len(lines): break
                row_items.append((rr,li,lines[li] if li>=0 else None))
        cur=lines[idx]
        line_t=cur[0]; txt=cur[1]
        cts=cur[2] if len(cur)>2 else None
        line_dur=cur[3] if len(cur)>3 else 0.0
        nxt=lines[idx+1][0] if idx+1<len(lines) else line_t+max(line_dur,4.0)
        # v1.17：本句最后一个字唱完、下一句开始前，把算好的微调量在句尾停掉
        pos=apply_line_hold(pos,nxt,t)
        chars=[c for c in txt if not c.isspace()]
        if cts:
            # QRC 逐字时间轴：每个字的起止都是精确的，句尾不再被拖长
            lit_chars=sum(1 for st,du in cts if st<=pos)
            prog=0.0
            for k,(st,du) in enumerate(cts):
                if pos>=st+du: prog=float(k+1)
                elif pos>=st: prog=k+(pos-st)/du; break
                else: break
            sing_end=max(st+du for st,du in cts)
            span=max(sing_end-line_t,0.5)
            char_dur=sum(du for _,du in cts)/max(1,len(cts))
        else:
            span=max(nxt-line_t,0.5)
            lit_chars=int(math.floor((pos-line_t)/span*len(chars))) if chars else 0
            prog=max(0.0,min(float(len(chars)),(pos-line_t)/span*len(chars))) if chars else 0.0
            char_dur=span/max(len(chars),1)
        lit_chars=max(0,min(lit_chars,len(chars)))
        # 当前高亮字索引：即使行首空窗/句间停顿(lit_chars=0)也至少亮第一个字，
        # 保证任何时候都能看出"唱到哪一句、哪一个字"，不会出现整行全暗。
        hl=max(0,min(lit_chars-1,max(0,len(chars)-1)))
        line_phase=(pos-line_t)/span
        surge=math.exp(-((line_phase-0.20)/0.34)**2)
        local_den=len(chars)/span
        line_energy=max(0.72,min(1.32,local_den/max(_st["density"],0.1)))
        _st["char_dur"]=char_dur
        p=sea_params(wave_scale)

        meta=_st.get("meta") or {}
        # 歌曲信息行：把 li<0 的排做成歌曲名/歌手/词曲编曲的固定展示
        # 吟唱前几句时这些行占据主行上方，唱到第4句后自动被已唱歌词取代。
        meta_rows=[]
        song=meta.get("songname") or meta.get("title") or ""
        artist=meta.get("artist") or ""
        credits=[]
        if meta.get("作词"): credits.append("作词 "+meta["作词"])
        if meta.get("作曲"): credits.append("作曲 "+meta["作曲"])
        if meta.get("编曲"): credits.append("编曲 "+meta["编曲"])
        meta_rows.append(song)
        meta_rows.append(("演唱  "+artist) if artist else "")
        meta_rows.append("   ".join(credits))
        # v1.27 切歌仪式：歌名题签淡入 + 背后墨晕晕开
        _sk=(song+"|"+artist)
        if _st.get("hdr_song") is None:
            _st["hdr_song"]=_sk; _st["song_wall"]=t
        elif _st.get("hdr_song")!=_sk:
            _st["hdr_song"]=_sk; _st["song_wall"]=t
        song_reveal=min(1.0,max(0.0,(t-float(_st.get("song_wall",t-9.0)))/0.78))
        header_done=False
        skin_fade=1.0; skin_slide=0.0
        for (rr,li,item) in row_items:
            if li<0:
                if skin:
                    if not header_done:
                        hp=_skin_header_patch(meta,skin,SCALE)
                        if hp:
                            _hx=int(sx(BX)+hp[1]); _hy=int(sy(BY)+hp[2])
                            if song_reveal<0.999:
                                _hy+=int((1.0-song_reveal)*-16*SCALE)
                                _song_bloom(img,skin,_hx,_hy,song_reveal,SCALE)
                                _tp=hp[0].copy()
                                _al=_tp.getchannel("A").point(lambda v:int(v*(0.12+0.88*song_reveal)))
                                _tp.putalpha(_al)
                                img.alpha_composite(_tp,(_hx,_hy))
                            else:
                                img.alpha_composite(hp[0],(_hx,_hy))
                        header_done=True
                    continue
                info=meta_rows[rr] if rr<len(meta_rows) else ""
                if info:
                    f2=font(int(_cfg["sub"]*SCALE))
                    ix=sx(BX)-26*abs(rr-mid)*SCALE
                    # 信息行过长时自动左移，避免右侧被裁（与歌词行同样处理）
                    iw=d.textlength(info,font=f2)
                    if ix+iw>WIN_W-40: ix=max(8,WIN_W-40-iw)
                    iy=sy(BY+rr*GP)+int(10*SCALE)
                    swell_r,_=line_swell(rr,t,p,surge*0.4)
                    _rows_rects.append((ix-8,iy-6,ix+iw+10,iy+int(_cfg["sub"]*SCALE*1.25)))
                    d.text((ix,iy+swell_r*0.5),info,font=f2,fill=th["hist"])
                continue
            tt=item[0]; txt=item[1]
            is_main=(li==idx)
            if is_main:
                base_sz=int(_cfg["main"])
                f=font(base_sz)
                ws=_line_ws(txt,base_sz,d)
                total_w=sum(ws)
                right_limit=WIN_W-40
                if _two_bl:
                    # v1.70 两行式：当前句水平居中于 two_x；超宽自动缩字号（最低 58%）并夹在左右 28*SCALE 边距内
                    _edge=int(28*SCALE)
                    _avail=max(120, WIN_W-2*_edge)
                    if total_w>_avail:
                        _fit=max(0.58, float(_avail)/max(1.0,total_w))
                        base_sz=max(34, int(round(base_sz*_fit)))
                        f=font(base_sz)
                        ws=_line_ws(txt,base_sz,d)
                        total_w=sum(ws)
                        FM=int(base_sz*SCALE)
                    start_x=int(round(sx(BX)-total_w/2.0))
                    start_x=max(_edge, min(start_x, max(_edge, WIN_W-_edge-int(total_w))))
                else:
                    start_x=sx(BX)
                    if start_x+total_w>right_limit:
                        start_x=max(8, right_limit-total_w)
                cx=float(start_x)
                base_y=sy(BY+rr*GP)
                swell,_=line_swell(rr,t,p,surge)
                # ---- 当前高亮字几何（供皮肤特效定位）----
                j_hl=0; seen_=0
                for jj,chh in enumerate(txt):
                    if chh.isspace(): continue
                    if seen_>=hl: j_hl=jj; break
                    seen_+=1
                x_hl=start_x+sum(ws[:j_hl]); w_hl=ws[j_hl] if j_hl<len(ws) else 40.0
                ccx=x_hl+w_hl/2.0
                if cts and 0<=hl<len(cts):
                    c_local=max(0.0,pos-cts[hl][0])
                else:
                    _stepdur=span/max(1,len(chars))
                    c_local=max(0.0,pos-(line_t+hl*_stepdur))
                skin_slide=0.0; skin_fade=1.0; skin_scale=1.0; skin_lift=0.0
                skin_sw=max(2,int(round(FM*0.028))) if skin else None
                _v28sw=max(1,int(round(skin_sw*0.45))) if skin_sw else None
                if skin:
                    # 句间过渡（v1.27）：新句像笔锋书写一样自左向右展开，上滑 + 淡入约 0.42s
                    _lw=t-float(_st.get("line_wall",t-9.0))
                    lf=min(1.0,max(0.0,_lw/0.40))
                    lf=1.0-(1.0-lf)**3
                    skin_slide=(1.0-lf)*0.14*FM
                    skin_fade=0.24+0.76*lf
                    _rv=min(1.0,max(0.0,_lw/0.42))
                    reveal_x=start_x-2.0+(total_w+6.0)*(1.0-(1.0-_rv)**2.2)
                    # 逐字弹性起字：当前字上浮 10% 字高、放大 8.5%，带回弹并缓慢落定
                    e1=min(1.0,c_local/0.34)
                    back=_ease_out_back(e1)
                    settle=0.60+0.40*max(0.0,1.0-max(0.0,c_local-0.45)/1.3)
                    skin_lift=0.105*FM*back*settle
                    if _v28lv<=0.3:
                        skin_scale=1.0+0.085*min(1.0,c_local/0.20)
                base_y_draw=base_y+swell+skin_slide
                _rows_rects.append((start_x-12,base_y_draw-FM*1.05,start_x+total_w+14,base_y_draw+FM*1.10))
                if skin:
                    _st["_main_geo"]={"x":float(start_x),"y":float(base_y_draw),"w":float(total_w),"fm":FM}
                # 光晕带（moon 用更柔和的纸白光；cyber 用蓝紫）
                if skin!="moon":
                    draw_sea_halo(img,base_y,swell,t,p,surge,breath,FM,th["halo"],
                                  start_x-int(40*SCALE), start_x+total_w+int(70*SCALE))
                if not skin:
                    ind_y=base_y+FM*0.42
                    for k in (7,4):
                        d.ellipse([start_x-22-k,ind_y-k,start_x-22+k,ind_y+k],
                                  fill=(80,200,255,40 if k==7 else 150))
                # 皮肤：先画句内进度线，再画涟漪/墨花衬底（墨点自然盖在线上）
                if skin:
                    if mid+1<RW:
                        gap_px=sy(BY+(mid+1)*GP)-sy(BY+mid*GP)
                    else:
                        gap_px=int(GP*(SH/768.0))
                    sub_px=int(_cfg["sub"])*SCALE
                    # 进度线红点按字宽定位：当前字起笔时落在字心（与墨花重合），随唱字滑到字右缘，
                    # 不再用整句时间比（长音/宽字会让红点落后墨迹半个字）。
                    if cts and 0<=hl<len(cts):
                        _sd,_dd=cts[hl]
                        _cf=0.0 if _dd<=0 else max(0.0,min(1.0,(pos-_sd)/_dd))
                    else:
                        _stepd=span/max(1,len(chars))
                        _cf=max(0.0,min(1.0,(pos-(line_t+hl*_stepd))/max(_stepd,1e-3))) if _stepd>0 else 0.0
                    _xprog=x_hl+w_hl*(0.5+0.5*_cf)
                    prog_span=max(0.0,min(1.0,(_xprog-start_x)/max(1.0,total_w)))
                    _skin_reflection_line(img,skin,start_x,total_w,base_y,base_y_draw,FM,SCALE,
                                          gap_px,sub_px,prog_span,t,skin_fade,base_sz=base_sz,part="line",
                                          hole_cx=(ccx if skin=="moon" else None), hole_r=(FM*0.50 if skin=="moon" else 0.0))
                    if _cfg.get("heart",True):
                        gb_now=base_y_draw+_glyph_bottom_px(base_sz)
                        # 下一行墨迹上缘 = 下一行起点 + 10*S 偏移 + 字符上方留白；比按基线算更贴近实际行间
                        next_top=base_y+gap_px+int(10*SCALE)+int(sub_px*0.16)-int(4*SCALE)
                        room_now=int(next_top-gb_now)
                        _skin_ripples(img,skin,FM,SCALE,ccx,base_y_draw,c_local,base_sz=base_sz,seed=hl+1,
                                      room_px=room_now)
                if skin:
                    # v1.27 句意动效：长音拖尾 + 当前字专属高光 + 标点重音爆发
                    _cdur=(cts[hl][1] if (cts and 0<=hl<len(cts)) else char_dur)
                    _holdv=0.0
                    if c_local>0.36 and c_local<_cdur+0.22 and _cfg.get("heart",True):
                        _holdv=max(0.0,min(1.0,(c_local-0.36)/max(0.26,min(0.55,_cdur*0.5))))
                    _cy_hl=base_y_draw-skin_lift
                    # v1.30：high/mid 档不再叠长音拖尾（像尾巴）与字级高光/扫光，保持字面干净；
                    # low 档（经典外观）才保留 v1.27 的这两样。
                    if _holdv>0.03 and _v28lv<=0.3:
                        _skin_char_trail(img,skin,x_hl,w_hl,_cy_hl,FM,_holdv,t,hl)
                    if _cfg.get("heart",True) and _v28lv<=0.3:
                        _skin_char_glory(img,skin,x_hl,w_hl,_cy_hl,FM,c_local,t,hl)
                    _ch_hl=txt[j_hl] if j_hl<len(txt) else ""
                    if _ch_hl in "！？!?…—～~" and c_local<0.92 and _cfg.get("heart",True):
                        _skin_accent_burst(img,skin,ccx,base_y_draw+_glyph_bottom_px(base_sz),FM,c_local,t,hl)
                ci=0
                centers=[]
                _v28_chars=[]
                _step_all=span/max(1,len(chars))
                _fill_prog=1.0
                if skin:
                    if cts and 0<=hl<len(cts):
                        _dd=cts[hl][1]
                        _fill_prog=0.0 if _dd<=0 else max(0.0,min(1.0,c_local/max(_dd,1e-3)))
                    elif char_dur>0:
                        _fill_prog=max(0.0,min(1.0,c_local/char_dur))
                for j,ch in enumerate(txt):
                    if ch.isspace():
                        cx+=ws[j]; continue
                    _ch_alpha=1.0; _ch_rise=0.0
                    if skin:
                        if _v28lv>0.3:
                            _re=min(1.0,max(0.0,(reveal_x-(cx-ws[j]*0.25))/max(ws[j]*0.95,1.0)))
                            if _re<1.0:
                                _eb=_ease_out_back(_re)
                                _ch_alpha=0.20+0.80*_re
                                _ch_rise=(1.0-_eb)*0.085*FM*(0.55+0.45*_v28lv)
                        elif (cx+ws[j]*0.34)>reveal_x:
                            cx+=ws[j]; ci+=1; continue
                    xw=cx+WIN_X
                    wv,crest=wave_at(xw, rr, ci, t, p)
                    accent=(1.0+0.5*_st["accent"]) if ch in "！？!?" else 1.0
                    wave=wv*(0.82+0.38*surge)*line_energy*accent
                    cy=base_y_draw+wave+_ch_rise
                    focus=prog-ci-1.0
                    if focus<0:
                        wfollow=math.exp(-((focus+0.15)/0.30)**2) * 0.55
                    else:
                        wfollow=math.exp(-((focus-0.35)/0.42)**2)
                    wfollow=max(0.0,min(1.0,wfollow))
                    st_code=2
                    # 逐字高亮：有 QRC 时按该字符自身时间判断——同一英文单词字母时间戳
                    # 已合并，整词会一起进入"正在唱"态；无 QRC 时退回单一 hl 索引。
                    if cts and ci<len(cts):
                        c_st,c_du=cts[ci]
                        if pos>=c_st+c_du:
                            col=th["done"]; glow=0.22; st_code=0
                        elif pos>=c_st:
                            col=th["sing"]; glow=0.85; st_code=1
                        else:
                            col=th["unsung"]; glow=0.08; st_code=2
                    elif ci<hl:
                        col=th["done"]; glow=0.22; st_code=0
                    elif ci>hl:
                        col=th["unsung"]; glow=0.08; st_code=2
                    else:
                        col=th["sing"]; glow=0.85; st_code=1
                    gl_scale=1.0; stroke_col=th["stroke"]
                    if skin:
                        glow={("glass",0):0.18,("glass",1):0.96,("glass",2):0.04,
                              ("moon",0):0.0,("moon",1):0.78,("moon",2):0.0,
                              ("lumen",0):0.14,("lumen",1):0.86,("lumen",2):0.05,
                              ("cyber",0):0.26,("cyber",1):1.0,("cyber",2):0.06}[(skin,st_code)]
                        if ci==hl:
                            cy-=skin_lift
                            gl_scale=skin_scale
                            if skin=="cyber" and _cfg.get("heart",True):
                                # 霓虹色散：青 / 品红各偏 2px
                                for off_,dcol in ((-2.2*SCALE,(0,235,255,170)),(2.2*SCALE,(255,60,200,170))):
                                    draw_ch(d,ch,cx+off_,cy,f,dcol,dcol,th["glow"],glow=0.0,scale=gl_scale,base_sz=base_sz,stroke_w=skin_sw)
                        if skin=="moon":
                            stroke_col=(col[0],col[1],col[2],255)
                        elif skin=="lumen":
                            stroke_col=_lumen_spec()["ink"]+(242,)
                        if skin_fade<0.999:
                            col=(col[0],col[1],col[2],int(col[3]*skin_fade))
                            glow=glow*skin_fade
                    if skin and _v28lv>0.3 and pal is not None:
                        if st_code==1:
                            _v28_draw_fill(img,ch,cx,cy,base_sz,_v28sw,pal,th["glow"],_fill_prog,
                                           bool(_cfg.get("heart",True)) and skin_fade>0.5,d,band=(_v28lv>=0.9))
                        elif st_code==0:
                            _v28_put_static(img,ch,cx,cy,base_sz,_v28sw,("grad",pal["done_grad"],255),
                                            (pal["stroke"][0],pal["stroke"][1],pal["stroke"][2],int(round(255*pal["stroke_a"]))),
                                            th["glow"],0.06,d,alpha=_ch_alpha*skin_fade,dy=_ch_rise)
                        else:
                            _v28_put_static(img,ch,cx,cy,base_sz,_v28sw,("solid",pal["unsung"],int(round(255*pal["unsung_a"]))),
                                            (pal["stroke"][0],pal["stroke"][1],pal["stroke"][2],int(round(255*0.34))),
                                            th["glow"],0.05,d,alpha=_ch_alpha*skin_fade,dy=_ch_rise)
                    else:
                        draw_ch(d,ch,cx,cy,f,col,stroke_col,th["glow"],glow=glow,scale=gl_scale,base_sz=base_sz,stroke_w=skin_sw)
                    centers.append((cx+ws[j]/2.0,cy,crest,j,ch))
                    _v28_chars.append((ci,cx+ws[j]*0.5,ws[j]))
                    char_end=(cts[ci][0]+cts[ci][1]) if cts and ci<len(cts) else nxt
                    if ci==hl:
                        if cts and ci<len(cts): _st["dbg_char"]=(ch,cts[ci][0],cts[ci][1])
                        else:
                            step=span/max(1,len(chars))
                            _st["dbg_char"]=(ch,line_t+ci*step,step)
                    if not skin:
                        if ci==hl and pos<char_end:
                            ph=(t*1.7)%1.0
                            lub=math.exp(-((ph-0.10)/0.075)**2)
                            dub=0.55*math.exp(-((ph-0.30)/0.085)**2)
                            beat=min(1.0,lub+dub)
                            hr=(8.0+beat*3.0)*SCALE
                            hx=cx+ws[j]/2.0
                            hy=cy-(24+beat*14)*SCALE
                            main_splash=(hx,hy,hr,beat)
                    cx+=ws[j]; ci+=1
                for px_,py_,cr,k,ch in centers:
                    if cr>0.42 and (k*7+int(t*4))%5==0:
                        if skin=="cyber": puff=(255,150,235,int(55+70*cr))
                        elif skin=="moon": puff=(30,50,72,int(50+60*cr))
                        elif skin=="lumen": puff=_lumen_spec()["dot"]+(int(55+70*cr),)
                        else: puff=(200,245,255,int(55+70*cr))
                        d.ellipse([px_-1.3*SCALE,py_-8*SCALE,px_+1.3*SCALE,py_-5*SCALE],fill=puff)
                # 皮肤：星芒粒子 + 水面倒影（倒影需取字形像素，放在正文之后）
                if skin:
                    if _cfg.get("heart",True):
                        _skin_star_particles(img,skin,FM,SCALE,ccx,base_y_draw,c_local,hl)
                    _skin_reflection_line(img,skin,start_x,total_w,base_y,base_y_draw,FM,SCALE,
                                          gap_px,sub_px,prog_span,t,skin_fade,base_sz=base_sz,part="refl")
                    if _v28orn and pal is not None:
                        if _two_bl:
                            # v1.70 两行式：副行（下一句）水平居中，落款/题跋跟随副行左端对齐
                            _nsub=(lines[idx+1][1] if idx+1<len(lines) else "")
                            _ssz=int(_cfg["sub"])
                            _stw=sum(_line_ws(_nsub,_ssz,d))
                            _e2=int(28*SCALE)
                            _sx0=max(_e2, min(int(round(sx(BX)-_stw/2.0)), max(_e2, WIN_W-_e2-int(_stw))))
                            _orn_BX=(_sx0/SCALE) if SCALE>1e-6 else BX
                        else:
                            _orn_BX=BX
                        _v28_draw_ornaments(img,skin,th,pal,d,meta,start_x,base_y_draw,total_w,FM,idx,lines,mid,RW,_orn_BX,BY,GP)
            else:
                base_sz=int(_cfg["sub"])
                dist_=abs(rr-mid)
                if skin:
                    # 越远的行字号略小、略淡，形成纵深层次
                    if dist_>=2: base_sz=int(base_sz*(0.90 if dist_==2 else 0.78))
                f=font(base_sz)
                if skin:
                    off=(-4*dist_)*SCALE if dist_>0 else 0
                else:
                    off=(26*abs(rr-mid))*SCALE if rr!=mid else 0
                col=th["hist"] if li<idx else th["next"]
                if skin:
                    fac=(0.96 if dist_==1 else (0.80 if dist_==2 else 0.62))
                    col=(col[0],col[1],col[2],int(col[3]*fac*(0.5+0.5*skin_fade)))
                ws=_line_ws(txt,base_sz,d)
                total_w=sum(ws)
                if _two_bl:
                    # v1.70 两行式：下一句与当前句同一条水平中线居中
                    _edge=int(28*SCALE)
                    cx=float(max(_edge, min(int(round(sx(BX)-total_w/2.0)), max(_edge, WIN_W-_edge-int(total_w)))))
                else:
                    cx=float(sx(BX)-off)
                    if cx+total_w>WIN_W-20:
                        cx=max(8, WIN_W-20-total_w)
                by=sy(BY+rr*GP)+int(10*SCALE)
                if skin: by+=skin_slide*0.5
                _rows_rects.append((cx-8,by-base_sz*0.90,cx+total_w+10,by+base_sz*1.20))
                ci2=0
                swell_r,_=line_swell(rr,t,p,surge*0.5)
                st_col=th["stroke"]
                if skin=="moon": st_col=(col[0],col[1],col[2],255)
                sub_sw=max(1,int(round(base_sz*0.030))) if skin else None
                if skin and img is not None:
                    for j,ch in enumerate(txt):
                        wv,_=wave_at(cx+WIN_X, rr, ci2*0.55, t, p)
                        _draw_ch_cached(img,ch,cx,by+swell_r*0.55+wv*0.35,col,th["glow"],base_sz,sub_sw if sub_sw else 1,d)
                        cx+=ws[j]; ci2+=1
                else:
                    for j,ch in enumerate(txt):
                        wv,_=wave_at(cx+WIN_X, rr, ci2*0.55, t, p)
                        draw_ch(d,ch,cx,by+swell_r*0.55+wv*0.35,f,col,st_col,th["glow"],glow=0,base_sz=base_sz,stroke_w=sub_sw)
                        cx+=ws[j]; ci2+=1
                if skin and _v28orn and pal is not None:
                    _v28_tail_dot(img,cx+0.24*base_sz,by-0.38*base_sz,max(3.0,0.032*base_sz),pal["dot"],150)

        if skin:
            _fl=_st.get("_fade_line")
            if _fl:
                _age=t-float(_fl.get("t",0.0))
                if 0.0<=_age<=0.72:
                    _skin_line_wisps(img,skin,_fl,_age,int(_fl.get("fm",FM)),t)
                else:
                    _st["_fade_line"]=None
        if main_splash is not None and _cfg.get("heart",True):
            hx,hy,hr,beat=main_splash
            draw_heart(img,hx,hy,hr,beat,th["heart"])

    # 同步监测：统计与 CSV 始终在后台运行；屏幕上的监测框默认不显示，
    # 需要时按 Ctrl+Shift+M 临时调出。
    if _st["sync_on"]:
        # v1.68：歌曲元信息+进度+歌词快照 0.3s 快速落盘（CSV 仍 1s 一行），让控制台两行歌词紧跟换句/换字
        if _t_real-float(_st.get("last_meta_wr",0.0))>=0.3:
            _st["last_meta_wr"]=_t_real
            write_song_meta()
        errs=_st["sync_err"]
        recent=errs[-60:]
        rate=(100.0*sum(1 for e in recent if e<0.15)/len(recent)) if recent else 0.0
        avg=(1000.0*sum(recent)/len(recent)) if recent else 0.0
        fm=_st["frame_ms"]
        fps=(1000.0/fm) if fm>0 else 0.0
        ch,cst,cdur=_st["dbg_char"]
        # 每秒写一行到 CSV，便于事后分析（后台，不依赖是否显示）
        if _t_real-_st["last_log"]>1.0:
            _st["last_log"]=_t_real
            try:
                path="lyric_sync_monitor.csv"
                new=not os.path.exists(path)
                with open(path,"a",encoding="utf-8") as f:
                    if new: f.write("time,src,track_rate_pct,avg_err_ms,frame_ms,fps,char,local_pos,smtc_pos,playing,rate\n")
                    _pb=get_playback()
                    f.write("%.1f,%s,%.1f,%.1f,%.1f,%.1f,%s,%.1f,%.1f,%d,%.2f\n" %
                            (t,_st["src"],rate,avg,fm,fps,ch,
                             cur_pos(),_pb.get("pos",0.0),1 if _st.get("playing") else 0,
                             _st.get("rate",1.0)))
            except Exception: pass
            # v1.68：歌曲元信息+歌词快照已改由上方 0.3s 快速落盘（write_song_meta），此处不再重复写
            # v1.15：自动校准实时状态落盘，供控制台显示"自动 · 当前生效提前量/实测偏差"
            try:
                _ls={"ts":time.time(),"available":True,
                     "auto":bool(_cfg.get("lead_auto",True)),
                     "base":round(float(_st["lead"]),2),
                     "offset":round(float(_st.get("auto_off",0.0)),2),
                     "eff":round(float(eff_lead()),2),
                     "line_bias":round(float(_st.get("line_bias",0.0)),2),
                     "line_fix_n":int(_st.get("line_fix_n",0)),
                     "line_fix_last":round(float(_st.get("line_fix_last",0.0)),2),
                     "hold_total":round(float(_st.get("hold_total",0.0)),2),
                     "hold_last":round(float(_st.get("hold_last",0.0)),2),
                     "lag":(round(float(_st["auto_lag"]),2) if _st.get("auto_lag") is not None else None),
                     "locked":bool(_st.get("auto_locked",False)),
                     "snapped":bool(_st.get("auto_snapped",False)),
                     "samples":len(_st.get("auto_err",[]))}
                with open(LEAD_STATE_FILE,"w",encoding="utf-8") as lf:
                    json.dump(_ls,lf,ensure_ascii=False)
            except Exception: pass
        if _st["sync_visible"]:
            lines_mon=[
                "同步监测 (Ctrl+Shift+M 隐藏)",
                "歌词源: %s   跟踪率: %.0f%%" % (_st["src"],rate),
                "SMTC误差: 当前 %dms / 均值 %dms" % (int((errs[-1] if errs else 0)*1000),int(avg)),
                "渲染: %dms/帧  %.0ffps   提前量: %.2fs%s" % (int(fm),fps,eff_lead()," (自动)" if _cfg.get("lead_auto",True) else ""),
                "当前字: %s  [%d-%d ms]" % (ch,int(cst*1000),int((cst+cdur)*1000)),
            ]
            fmon=font(20)
            tw=max(d.textlength(s,font=fmon) for s in lines_mon)+24
            thmon=22*len(lines_mon)+16
            d.rounded_rectangle([10,10,10+tw,10+thmon],radius=8,fill=(4,22,44,205),outline=(80,170,235,180),width=1)
            for k,s in enumerate(lines_mon):
                d.text((22,18+k*22),s,font=fmon,fill=(170,225,255,255))

    _out=_v28_theme_fade(img,t)
    if not _cfg.get("win_locked",False):
        try: _draw_toolbar(_out)
        except Exception: _st["ui_hits"]=[]
    else:
        _st["ui_hits"]=[]
    return _out

_PUSH_BUF=None
_PUSH_W={"w":0,"hdc":0,"hbm":0,"bits":0}
def _ensure_push_dib(pw):
    """按推送宽度创建/复用 DIB（宽度只在歌词被拖到很右边时才变大，正常固定左侧内容列）。"""
    if _PUSH_W["w"]==pw and _PUSH_W["hdc"]:
        return _PUSH_W
    if _PUSH_W["hdc"]:
        try:
            gdi32.DeleteObject(_PUSH_W["hbm"]); gdi32.DeleteDC(_PUSH_W["hdc"])
        except Exception: pass
    hdc=gdi32.CreateCompatibleDC(0)
    bmi=BITMAPINFO()
    bmi.bmiHeader.biSize=ctypes.sizeof(BITMAPINFOHEADER)
    bmi.bmiHeader.biWidth=pw; bmi.bmiHeader.biHeight=-WIN_H
    bmi.bmiHeader.biPlanes=1; bmi.bmiHeader.biBitCount=32; bmi.bmiHeader.biCompression=0
    bits=ctypes.c_void_p()
    hbm=gdi32.CreateDIBSection(hdc,ctypes.byref(bmi),0,ctypes.byref(bits),None,0)
    gdi32.SelectObject(hdc,hbm)
    _PUSH_W.update(w=pw,hdc=hdc,hbm=hbm,bits=bits.value)
    _st["hdc"]=hdc; _st["hbm"]=hbm; _st["bits"]=bits.value
    return _PUSH_W

def _push_width():
    """需要推送的列宽：右侧人像区恒为透明，只推到歌词/环境光实际覆盖的最右列。"""
    need=1228
    try:
        # v1.70 两行式水平居中，可能横跨屏幕中部，直接推整屏，避免被「左侧内容列」裁掉
        if _cfg.get("lyric_mode","classic")=="two":
            return WIN_W
        bxp=float(sx(_cfg["base_x"]))
        if bxp>420 or bxp<0:
            return WIN_W
        fm=int(_cfg["main"])
        for r in (_st.get("lyric_rects") or []):
            rr=int(r[2])+int(fm*1.25)+56
            if rr>need: need=rr
    except Exception:
        return WIN_W
    need=min(WIN_W, need)
    need=(need+7)//8*8
    cur=_PUSH_W["w"]
    if cur and cur>=need and cur-need<192:
        return cur
    return max(need, 1228) if need<=1228 else need

def _pil_to_premul_bytes(im, ga):
    """PIL RGBA → 预乘 BGRA 字节串。ga=全局透明度（非 1 时走 numpy 慢路径）。"""
    if ga==1.0:
        try:
            return im.tobytes("raw","BGRa")
        except Exception:
            pass
    arr=np.asarray(im)
    a=arr[:,:,3].astype(np.float32)*(ga/255.0)
    out=np.empty((arr.shape[0],arr.shape[1],4),dtype=np.uint8)
    out[:,:,0]=(arr[:,:,2].astype(np.float32)*a+0.5).astype(np.uint8)
    out[:,:,1]=(arr[:,:,1].astype(np.float32)*a+0.5).astype(np.uint8)
    out[:,:,2]=(arr[:,:,0].astype(np.float32)*a+0.5).astype(np.uint8)
    out[:,:,3]=(a+0.5).astype(np.uint8)
    return out.tobytes()

def push_layer(img_rgba):
    """把渲染结果推到分层窗口。接受 PIL RGBA Image（主路径）或 numpy RGBA 数组（兼容旧调用）。"""
    ga=float(_cfg.get("alpha",1.0))
    if isinstance(img_rgba,Image.Image):
        pw=_push_width()
        im=img_rgba if pw>=WIN_W else img_rgba.crop((0,0,pw,WIN_H))
        buf=_pil_to_premul_bytes(im,ga)
    else:
        global _PUSH_BUF
        arr=img_rgba; pw=WIN_W
        a=arr[:,:,3]
        if ga!=1.0:
            a=(a.astype(np.uint16)*int(round(ga*255))//255).astype(np.uint8)
        if _PUSH_BUF is None: _PUSH_BUF=np.empty((WIN_H,WIN_W,4),dtype=np.uint8)
        out=_PUSH_BUF
        t=np.empty((WIN_H,WIN_W),dtype=np.uint16)
        np.multiply(arr[:,:,2],a,out=t,dtype=np.uint16); np.floor_divide(t,255,out=t); out[:,:,0]=t
        np.multiply(arr[:,:,1],a,out=t,dtype=np.uint16); np.floor_divide(t,255,out=t); out[:,:,1]=t
        np.multiply(arr[:,:,0],a,out=t,dtype=np.uint16); np.floor_divide(t,255,out=t); out[:,:,2]=t
        out[:,:,3]=a
        buf=out.tobytes()
    dib=_ensure_push_dib(pw)
    ctypes.memmove(dib["bits"], buf, len(buf))
    pt=POINT(WIN_X,WIN_Y); sz=SIZE(pw,WIN_H); src=POINT(0,0)
    blend=BLENDFUNCTION(AC_SRC_OVER,0,255,AC_SRC_ALPHA)
    user32.UpdateLayeredWindow(_st["hwnd"],0,ctypes.byref(pt),ctypes.byref(sz),
                               dib["hdc"],ctypes.byref(src),0,ctypes.byref(blend),ULW_ALPHA)

def init_gdi():
    _ensure_push_dib(WIN_W)

# ================= 设置面板 =================
WS_CHILD=0x40000000; WS_VISIBLE=0x10000000; WS_BORDER=0x00800000
WS_CAPTION=0x00C00000; WS_SYSMENU=0x00080000; WS_TABSTOP=0x00010000
BS_PUSHBUTTON=0x00000000; BS_AUTOCHECKBOX=0x00000003
CBS_DROPDOWNLIST=0x00000003; CBS_SORT=0x00000100; WS_VSCROLL=0x00200000
SS_LEFT=0x00000000; SS_CENTER=0x00000001
TBM_SETRANGEMIN=0x0407; TBM_SETRANGEMAX=0x0408; TBM_SETPOS=0x0405; TBM_GETPOS=0x0400; TBM_SETTICFREQ=0x0414
CB_ADDSTRING=0x0143; CB_SETCURSEL=0x014E; CB_GETCURSEL=0x0147; CBN_SELCHANGE=1
BM_SETCHECK=0x00F1; BM_GETCHECK=0x00F0; BST_CHECKED=1
DEFAULT_GUI_FONT=17

# 控件 ID
ID_MAIN,ID_SUB,ID_BX,ID_BY,ID_GAP,ID_ROWS,ID_LEAD,ID_WAVE,ID_ALPHA=200,201,202,203,204,205,206,207,208
ID_FONT,ID_THEME,ID_HEART=300,301,302
# v1.70：锁定歌词（鼠标穿透）、两行式歌词（QQ音乐）
ID_LOCK,ID_TWO=303,304
ID_CLOSE,ID_RESET=400,401
ID_INFO=913
LABELS={ID_MAIN:500,ID_SUB:501,ID_BX:502,ID_BY:503,ID_GAP:504,ID_ROWS:505,
        ID_LEAD:506,ID_WAVE:507,ID_ALPHA:508}
CTRLS={}   # id -> hwnd

def _ctl(cls,text,style,x,y,cw,ch,cid,parent,hfont):
    h=user32.CreateWindowExW(0,cls,text,WS_CHILD|WS_VISIBLE|style,x,y,cw,ch,parent,cid,_st["hinst"],None)
    if h and hfont: user32.SendMessageW(h,WM_SETFONT,hfont,1)
    if h: CTRLS[cid]=h
    return h

def _label(text,x,y,cw,ch,cid,parent,hfont,align=SS_LEFT):
    return _ctl("Static",text,align,x,y,cw,ch,cid,parent,hfont)

def _trackbar(cid,x,y,cw,lo,hi,val,parent,hfont):
    h=_ctl("msctls_trackbar32","",WS_TABSTOP,x,y,cw,26,cid,parent,hfont)
    if h:
        user32.SendMessageW(h,TBM_SETRANGEMIN,1,lo)
        user32.SendMessageW(h,TBM_SETRANGEMAX,1,hi)
        user32.SendMessageW(h,TBM_SETTICFREQ,max(1,(hi-lo)//10),0)
        user32.SendMessageW(h,TBM_SETPOS,1,val)
    return h

def _set_label(cid,text):
    h=CTRLS.get(LABELS.get(cid))
    if h: user32.SetWindowTextW(h,text)

def sync_settings():
    c=_cfg
    # v1.70：滑条显示当前模式的位置——经典模式调 base_x/base_y，两行式调 two_x/two_y
    _two=(c.get("lyric_mode","classic")=="two")
    _bx=c.get("two_x",688.0) if _two else c.get("base_x",205.0)
    _by=c.get("two_y",141.0) if _two else c.get("base_y",72.0)
    vals={ID_MAIN:(c["main"],"%d"%c["main"]),ID_SUB:(c["sub"],"%d"%c["sub"]),
          ID_BX:(int(round(float(_bx))),"%d"%int(round(float(_bx)))),
          ID_BY:(int(round(float(_by))),"%d"%int(round(float(_by)))),
          ID_GAP:(c["gap"],"%d"%c["gap"]),ID_ROWS:(c["rows"],"%d 行"%c["rows"]),
          ID_LEAD:(int(round(eff_lead()*100)),"%.2f 秒%s"%(eff_lead()," · 自动" if _cfg.get("lead_auto",True) else "")),
          ID_WAVE:(int(round(float(c["wave"])*100)),"%.2f"%float(c["wave"])),
          ID_ALPHA:(int(round(float(c["alpha"])*100)),"%d%%"%int(round(float(c["alpha"])*100)))}
    for cid,(v,txt) in vals.items():
        h=CTRLS.get(cid)
        if h: user32.SendMessageW(h,TBM_SETPOS,1,v)
        _set_label(cid,txt)
    fn=CTRLS.get(ID_FONT)
    if fn:
        idx=FONT_KEYS.index(c["font"]) if c["font"] in FONT_KEYS else 0
        user32.SendMessageW(fn,CB_SETCURSEL,idx,0)
    th=CTRLS.get(ID_THEME)
    if th:
        idx=THEME_KEYS.index(c["theme"]) if c["theme"] in THEME_KEYS else 0
        user32.SendMessageW(th,CB_SETCURSEL,idx,0)
    hb=CTRLS.get(ID_HEART)
    if hb: user32.SendMessageW(hb,BM_SETCHECK,BST_CHECKED if c.get("heart",True) else 0,0)
    hl=CTRLS.get(ID_LOCK)
    if hl: user32.SendMessageW(hl,BM_SETCHECK,BST_CHECKED if c.get("win_locked",False) else 0,0)
    ht=CTRLS.get(ID_TWO)
    if ht: user32.SendMessageW(ht,BM_SETCHECK,BST_CHECKED if _two else 0,0)
    info=CTRLS.get(ID_INFO)
    if info:
        f=FONT_LABELS.get(c["font"],c["font"])
        t=THEME_LABELS.get(c["theme"],c["theme"])
        user32.SetWindowTextW(info,"当前：%s ｜ %s ｜ %s" % (t,f,"两行式 · QQ音乐" if _two else "经典多行"))

def on_track(cid,pos):
    if cid==ID_MAIN: _cfg["main"]=int(pos); _set_label(cid,str(int(pos)))
    elif cid==ID_SUB: _cfg["sub"]=int(pos); _set_label(cid,str(int(pos)))
    elif cid in (ID_BX,ID_BY):
        # v1.70：滑条按当前歌词状态写对应坐标（经典 base_x/base_y；两行式 two_x/two_y）
        _two=(_cfg.get("lyric_mode","classic")=="two")
        k=((("two_x" if _two else "base_x")) if cid==ID_BX else (("two_y" if _two else "base_y")))
        _cfg[k]=float(int(pos)); _set_label(cid,str(int(pos)))
    elif cid==ID_GAP: _cfg["gap"]=int(pos); _set_label(cid,str(int(pos)))
    elif cid==ID_ROWS:
        _cfg["rows"]=int(pos); _set_label(cid,"%d 行"%int(pos))
    elif cid==ID_LEAD:
        v=pos/100.0; _st["lead"]=v; _cfg["lead"]=v; _cfg["lead_auto"]=False  # 手动拖动 = 切回手动模式
        if _st["key"] and _st["key"]!="__none__": _leads[_st["key"]]=v; save_leads()
        _set_label(cid,"%.2f 秒"%v)
    elif cid==ID_WAVE:
        v=pos/100.0; _cfg["wave"]=v; _set_label(cid,"%.2f"%v)
    elif cid==ID_ALPHA:
        v=pos/100.0; _cfg["alpha"]=v; _set_label(cid,"%d%%"%int(round(v*100)))
    else: return
    save_cfg()

def settings_proc(hwnd,msg,wp,lp):
    if msg==WM_HSCROLL:
        cid=user32.GetDlgCtrlID(lp)
        pos=user32.SendMessageW(lp,TBM_GETPOS,0,0)
        on_track(cid,pos)
        return 0
    if msg==WM_COMMAND:
        cid=wp & 0xffff; code=(wp>>16) & 0xffff
        if cid==ID_CLOSE:
            user32.ShowWindow(hwnd,SW_HIDE); return 0
        if cid==ID_RESET:
            _cfg.update(DEFAULT_CFG)
            _st["lead"]=float(DEFAULT_LEAD)
            _st["auto_err"]=[]; _st["auto_lag"]=None; _st["auto_off"]=0.0
            _st["auto_sample_t"]=0.0; _st["auto_apply_t"]=0.0; _st["auto_anchor_t"]=time.monotonic()
            _reset_line_micro()
            if _st["key"] and _st["key"]!="__none__":
                _leads[_st["key"]]=DEFAULT_LEAD; save_leads()
                if _st["key"] in _auto_songs: _auto_songs.pop(_st["key"],None); save_auto_songs()
            _reset_font_caches(); save_cfg(); sync_settings()
            # v1.70：恢复默认会把歌词状态重置回「经典多行 + 可拖动」，窗口穿透样式要同步应用
            try: apply_lock_style()
            except Exception: pass
            return 0
        if cid==ID_HEART and code==0:
            h=CTRLS.get(ID_HEART)
            _cfg["heart"]=bool(user32.SendMessageW(h,BM_GETCHECK,0,0)==BST_CHECKED)
            save_cfg(); return 0
        if cid==ID_LOCK and code==0:
            h=CTRLS.get(ID_LOCK)
            _cfg["win_locked"]=bool(user32.SendMessageW(h,BM_GETCHECK,0,0)==BST_CHECKED)
            save_cfg()
            try: apply_lock_style()
            except Exception: pass
            return 0
        if cid==ID_TWO and code==0:
            h=CTRLS.get(ID_TWO)
            nm="two" if user32.SendMessageW(h,BM_GETCHECK,0,0)==BST_CHECKED else "classic"
            if _cfg.get("lyric_mode","classic")!=nm:
                _cfg["lyric_mode"]=nm
                _st["_fade_line"]=None; _st["line_wall"]=time.monotonic()
                save_cfg(); sync_settings()
                try: _live_render_push()
                except Exception: pass
            return 0
        if code==CBN_SELCHANGE and cid in (ID_FONT,ID_THEME):
            h=CTRLS.get(cid)
            sel=user32.SendMessageW(h,CB_GETCURSEL,0,0)
            keys=FONT_KEYS if cid==ID_FONT else THEME_KEYS
            if 0<=sel<len(keys):
                if cid==ID_FONT:
                    _cfg["font"]=keys[sel]; _reset_font_caches()
                else:
                    _cfg["theme"]=keys[sel]
                save_cfg(); sync_settings()
            return 0
        return 0
    if msg==WM_CLOSE:
        user32.ShowWindow(hwnd,SW_HIDE); return 0
    if msg==WM_DESTROY:
        return 0
    return user32.DefWindowProcW(hwnd,msg,wp,lp)

def create_settings(hinst):
    global _SETTINGS_WNDPROC
    wc=WNDCLASSW(); _SETTINGS_WNDPROC=WNDPROC(settings_proc); wc.lpfnWndProc=_SETTINGS_WNDPROC; wc.hInstance=hinst
    wc.lpszClassName="WaveLyricSettingsClass"; wc.hbrBackground=w.HBRUSH(6)
    atom=user32.RegisterClassW(ctypes.byref(wc))
    if not atom and ctypes.get_last_error()!=1410: raise ctypes.WinError(ctypes.get_last_error())
    W,H=520,606
    hwnd=user32.CreateWindowExW(WS_EX_TOOLWINDOW,"WaveLyricSettingsClass","歌词设置",
        WS_CAPTION|WS_SYSMENU, SW//2-W//2, SH//2-H//2, W,H,0,0,hinst,None)
    if not hwnd: raise ctypes.WinError(ctypes.get_last_error())
    hfont=gdi32.GetStockObject(DEFAULT_GUI_FONT)
    X,Y=16,16
    _label("QQ 音乐风格 · 歌词设置（Ctrl + Shift + S 开关）",X,Y,480,22,900,hwnd,hfont); Y+=32
    rows=[(ID_MAIN,"主行字号",24,180),(ID_SUB,"副行字号",12,120),(ID_BX,"水平位置",0,1400),
          (ID_BY,"垂直位置",0,900),(ID_GAP,"行间距",40,260),(ID_ROWS,"显示行数",1,12),
          (ID_LEAD,"歌词提前量",-300,800),(ID_WAVE,"海浪起伏强度",0,300),(ID_ALPHA,"整体透明度",10,100)]
    for cid,name,lo,hi in rows:
        _label(name,X,Y+4,92,20,800+cid,hwnd,hfont)
        _trackbar(cid,X+96,Y,220,lo,hi,0,hwnd,hfont)
        _label("",X+322,Y+4,90,20,LABELS[cid],hwnd,hfont)
        Y+=38
    Y+=6
    _label("字体",X,Y+4,60,20,910,hwnd,hfont)
    cb=_ctl("ComboBox","",CBS_DROPDOWNLIST|WS_VSCROLL|WS_TABSTOP,
            X+64,Y,200,220,ID_FONT,hwnd,hfont)
    # 必须持有 c_wchar_p 引用到 SendMessageW 调用结束，否则临时对象提前释放，列表会变乱码。
    _font_strings=[ctypes.c_wchar_p(FONT_LABELS.get(k,k)) for k in FONT_KEYS]
    for s in _font_strings:
        user32.SendMessageW(cb,CB_ADDSTRING,0,ctypes.cast(s,ctypes.c_void_p).value)
    _label("配色",X+290,Y+4,60,20,911,hwnd,hfont)
    cb=_ctl("ComboBox","",CBS_DROPDOWNLIST|WS_VSCROLL|WS_TABSTOP,
            X+356,Y,132,220,ID_THEME,hwnd,hfont)
    _theme_strings=[ctypes.c_wchar_p(THEME_LABELS.get(k,k)) for k in THEME_KEYS]
    for s in _theme_strings:
        user32.SendMessageW(cb,CB_ADDSTRING,0,ctypes.cast(s,ctypes.c_void_p).value)
    Y+=40
    _ctl("Button","显示爱心特效",BS_AUTOCHECKBOX|WS_TABSTOP,X,Y,150,26,ID_HEART,hwnd,hfont)
    _ctl("Button","关闭",BS_PUSHBUTTON|WS_TABSTOP,X+180,Y,100,26,ID_CLOSE,hwnd,hfont)
    _ctl("Button","恢复默认",BS_PUSHBUTTON|WS_TABSTOP,X+292,Y,120,26,ID_RESET,hwnd,hfont)
    Y+=32
    _ctl("Button","锁定歌词（鼠标穿透，不可拖动）",BS_AUTOCHECKBOX|WS_TABSTOP,X,Y,250,26,ID_LOCK,hwnd,hfont)
    _ctl("Button","两行式歌词（QQ音乐）",BS_AUTOCHECKBOX|WS_TABSTOP,X+262,Y,220,26,ID_TWO,hwnd,hfont)
    Y+=32
    _label("当前：深海蓝 · 沉静海面 ｜ 龙藏体 · 手写行书",X,Y,480,22,ID_INFO,hwnd,hfont)
    Y+=25
    _label("切换歌曲歌词已自动识别｜Ctrl+←/→ 微调提前量｜Ctrl+Shift+L 锁定/解锁",X,Y,480,20,912,hwnd,hfont)
    sync_settings()
    return hwnd

# ================= v1.70 锁定/解锁与丝滑拖动（消息驱动，替代 16ms 轮询） =================
_drag_api=[None]
_CURSORS={}
def _init_drag_api():
    if _drag_api[0] is not None: return _drag_api[0]
    try:
        u=user32
        u.GetCursorPos.argtypes=[ctypes.POINTER(POINT)]; u.GetCursorPos.restype=w.BOOL
        u.WindowFromPoint.argtypes=[POINT]; u.WindowFromPoint.restype=w.HWND
        u.GetClassNameW.argtypes=[w.HWND,w.LPWSTR,ctypes.c_int]; u.GetClassNameW.restype=ctypes.c_int
        u.GetWindowThreadProcessId.argtypes=[w.HWND,ctypes.POINTER(w.DWORD)]; u.GetWindowThreadProcessId.restype=w.DWORD
        u.SetCapture.argtypes=[w.HWND]; u.SetCapture.restype=w.HWND
        u.ReleaseCapture.argtypes=[]; u.ReleaseCapture.restype=w.BOOL
        u.LoadCursorW.argtypes=[w.HINSTANCE,w.LPCWSTR]; u.LoadCursorW.restype=w.HANDLE
        u.SetCursor.argtypes=[w.HANDLE]; u.SetCursor.restype=w.HANDLE
        _drag_api[0]=True
    except Exception:
        _drag_api[0]=False
    return _drag_api[0]

def _sys_cursor(cid):
    if cid in _CURSORS: return _CURSORS[cid]
    try: h=user32.LoadCursorW(None,ctypes.cast(ctypes.c_void_p(cid),w.LPCWSTR))
    except Exception: h=None
    _CURSORS[cid]=h
    return h

def _lyric_hit(x,y):
    for (x0,y0,x1,y1) in (_st.get("lyric_rects") or []):
        if x0-10<=x<=x1+10 and y0-8<=y<=y1+8: return True
    return False

def _ui_hit(x,y):
    for (x0,y0,x1,y1,act) in (_st.get("ui_hits") or []):
        if x0<=x<=x1 and y0<=y<=y1: return act
    return None

def _live_render_push():
    """立即重绘并推一帧（拖动/悬停/切模式用，不等下一次 WM_TIMER）。"""
    try: push_layer(render_wave_layer(cur_pos()))
    except Exception: pass

def apply_lock_style():
    """锁定=加 WS_EX_TRANSPARENT 整窗穿透；解锁=去掉该样式，仅在歌词/工具条矩形返回 HTCLIENT。
    切换后立即重绘一帧：解锁时工具条出现，锁定时工具条与命中区清空。"""
    hwnd=_st.get("hwnd")
    if not hwnd: return
    locked=bool(_cfg.get("win_locked",False))
    try:
        getter=getattr(user32,"GetWindowLongPtrW",None) or user32.GetWindowLongW
        setter=getattr(user32,"SetWindowLongPtrW",None) or user32.SetWindowLongW
        ex=getter(hwnd,GWL_EXSTYLE)
        ex2=(ex|WS_EX_TRANSPARENT) if locked else (ex&~WS_EX_TRANSPARENT)
        if ex2!=ex: setter(hwnd,GWL_EXSTYLE,ex2)
        user32.SetWindowPos(hwnd,0,0,0,0,0,SWP_NOMOVE|SWP_NOSIZE|SWP_NOZORDER|SWP_NOACTIVATE|SWP_FRAMECHANGED)
    except Exception: pass
    if locked:
        _st["drag"]=None; _st["ui_hits"]=[]
        try: user32.ReleaseCapture()
        except Exception: pass
    _live_render_push()

def _on_toolbar_action(act):
    if act=="lock":
        _cfg["win_locked"]=True
        save_cfg()
        if _st.get("set_hwnd") and user32.IsWindowVisible(_st["set_hwnd"]):
            try: sync_settings()
            except Exception: pass
        apply_lock_style()
        return
    if act in ("mode:classic","mode:two"):
        nm=act.split(":",1)[1]
        if _cfg.get("lyric_mode","classic")==nm: return
        _cfg["lyric_mode"]=nm
        _st["_fade_line"]=None; _st["line_wall"]=time.monotonic()
        save_cfg()
        if _st.get("set_hwnd") and user32.IsWindowVisible(_st["set_hwnd"]):
            try: sync_settings()
            except Exception: pass
        _live_render_push()
        return
    if act=="settings":
        h=_st.get("set_hwnd")
        if h:
            user32.ShowWindow(h,SW_SHOW); user32.SetForegroundWindow(h)
            try: sync_settings()
            except Exception: pass
        return

def _drag_begin(hwnd,cp):
    two=(_cfg.get("lyric_mode","classic")=="two")
    kx,ky=("two_x","two_y") if two else ("base_x","base_y")
    _st["drag"]={"mx":cp.x,"my":cp.y,
                 "bx":float(_cfg.get(kx,688.0 if two else 205.0)),
                 "by":float(_cfg.get(ky,141.0 if two else 72.0)),
                 "kx":kx,"ky":ky,"xmax":(1376.0 if two else 1400.0),
                 "moved":False}
    try: user32.SetCapture(hwnd)
    except Exception: pass

def _drag_update(cp):
    """按光标位移更新当前模式的坐标（sx/SCALE 与 sy/(SH/768) 换算逻辑坐标）；每次 WM_MOUSEMOVE 即改即画。"""
    dg=_st.get("drag")
    if not dg: return False
    dx=cp.x-dg["mx"]; dy=cp.y-dg["my"]
    if not dg.get("moved"):
        if abs(dx)+abs(dy)<2: return False
        dg["moved"]=True
    fs=SCALE if SCALE>1e-6 else 1.0
    fb=(SH/768.0) if SH else 1.0
    nx=max(0.0,min(dg["xmax"],dg["bx"]+dx/fs))
    ny=max(0.0,min(900.0,dg["by"]+dy/max(fb,1e-3)))
    _cfg[dg["kx"]]=round(nx,1); _cfg[dg["ky"]]=round(ny,1)
    return True

def _drag_finish():
    dg=_st.get("drag")
    if dg is None: return False
    _st["drag"]=None
    try: user32.ReleaseCapture()
    except Exception: pass
    if dg.get("moved"):
        try: save_cfg()
        except Exception: pass
    return bool(dg.get("moved"))

def _fullscreen_keepalive():
    """v1.70：全屏游戏期间只保活不渲染——写 song_meta（/state 实时歌词不中断）与监控 CSV 心跳行。"""
    now=time.monotonic()
    if now-float(_st.get("last_meta_wr",0.0) or 0.0)>=0.3:
        _st["last_meta_wr"]=now
        try: write_song_meta()
        except Exception: pass
    if now-float(_st.get("last_log",0.0) or 0.0)>1.0:
        _st["last_log"]=now
        try:
            path="lyric_sync_monitor.csv"
            new=not os.path.exists(path)
            ch=_st["dbg_char"][0] if _st.get("dbg_char") else ""
            with open(path,"a",encoding="utf-8") as f:
                if new: f.write("time,src,track_rate_pct,avg_err_ms,frame_ms,fps,char,local_pos,smtc_pos,playing,rate\n")
                f.write("%.1f,%s,%.1f,%.1f,%.1f,%.1f,%s,%.1f,%.1f,%d,%.2f\n" % (
                    now,_st.get("src","-"),0.0,0.0,0.0,0.0,ch,cur_pos(),
                    float(_st.get("smtc_pos",0.0) or 0.0),1 if _st.get("playing") else 0,
                    float(_st.get("rate",1.0))))
        except Exception: pass

def wnd_proc(hwnd,msg,wp,lp):
    if msg==WM_TIMER:
        if user32.IsIconic(hwnd): user32.ShowWindow(hwnd,SW_SHOWNA)
        # 控制台指令：约每 10 帧(0.33s)检查一次，避免频繁磁盘 IO
        _st["_poll_tick"]=_st.get("_poll_tick",0)+1
        if _st["_poll_tick"]>=10:
            _st["_poll_tick"]=0
            try:
                if poll_control(): return 0
            except Exception: pass
        refresh_smtc()
        if fullscreen_active():
            # v1.70：全屏游戏时跳过渲染，但仍要刷心跳（CSV + song_meta），
            # 否则统一监测守护会把「心跳过期」误判成歌词进程挂了并自愈重启。
            try: _fullscreen_keepalive()
            except Exception: pass
            return 0   # 全屏游戏时不和游戏抢 CPU
        t0=time.perf_counter()
        frame=render_wave_layer(cur_pos())
        dt=(time.perf_counter()-t0)*1000.0
        _st["frame_ms"]=_st["frame_ms"]*0.75+dt*0.25 if _st["frame_ms"]>0 else dt
        push_layer(frame)
        return 0
    if msg==WM_NCHITTEST:
        # v1.70 解锁态：只有歌词矩形和工具条按钮区域接收鼠标，其余整屏返回 HTTRANSPARENT 穿透到桌面/下层窗口
        if _cfg.get("win_locked",False): return HTTRANSPARENT
        cp=POINT()
        if not user32.GetCursorPos(ctypes.byref(cp)): return HTTRANSPARENT
        if _ui_hit(cp.x,cp.y) or _lyric_hit(cp.x,cp.y): return HTCLIENT
        return HTTRANSPARENT
    if msg==WM_SETCURSOR:
        if _cfg.get("win_locked",False): return 0
        cp=POINT()
        if user32.GetCursorPos(ctypes.byref(cp)):
            hc=None
            if _ui_hit(cp.x,cp.y): hc=_sys_cursor(IDC_HAND)
            elif _lyric_hit(cp.x,cp.y): hc=_sys_cursor(IDC_SIZEALL)
            else: hc=_sys_cursor(IDC_ARROW)
            if hc:
                try: user32.SetCursor(hc); return 1
                except Exception: pass
        return user32.DefWindowProcW(hwnd,msg,wp,lp)
    if msg==WM_LBUTTONDOWN:
        if _cfg.get("win_locked",False): return 0
        cp=POINT()
        if not user32.GetCursorPos(ctypes.byref(cp)): return 0
        act=_ui_hit(cp.x,cp.y)
        if act:
            _on_toolbar_action(act)
            return 0
        if _lyric_hit(cp.x,cp.y):
            _drag_begin(hwnd,cp)
        return 0
    if msg==WM_MOUSEMOVE:
        dg=_st.get("drag")
        if dg is not None:
            cp=POINT()
            if user32.GetCursorPos(ctypes.byref(cp)) and _drag_update(cp):
                _live_render_push()
                if _st.get("set_hwnd") and user32.IsWindowVisible(_st["set_hwnd"]):
                    try: sync_settings()
                    except Exception: pass
            return 0
        return 0
    if msg==WM_LBUTTONUP:
        dg=_st.get("drag")
        if dg is not None:
            cp=POINT()
            moved=False
            if user32.GetCursorPos(ctypes.byref(cp)) and _drag_update(cp): moved=True
            _drag_finish()
            if moved: _live_render_push()
        return 0
    if msg==WM_CAPTURECHANGED:
        dg=_st.get("drag")
        if dg is not None:
            _st["drag"]=None
            if dg.get("moved"):
                try: save_cfg()
                except Exception: pass
        return 0
    if msg==WM_HOTKEY:
        if wp==1:
            user32.PostQuitMessage(0)
        elif wp in (2,3,4):
            # v1.15：方向键手动微调会从"当前生效值"接着调并切到手动模式；↑ 复位回默认并重新开启自动校准
            if wp==4:
                v=float(DEFAULT_LEAD); _cfg["lead_auto"]=True
                _st["auto_err"]=[]; _st["auto_sample_t"]=0.0; _st["auto_apply_t"]=0.0
                _st["auto_anchor_t"]=time.monotonic()
                _st["auto_off"]=0.0; _st["auto_lag"]=None; _reset_line_micro()
                _st["line_fix_n"]=0; _st["line_fix_last"]=0.0; _st["line_fix_sum"]=0.0
                if _st.get("key") and _st["key"]!="__none__" and _st["key"] in _auto_songs:
                    _auto_songs.pop(_st["key"],None); save_auto_songs()
            else:
                base=eff_lead() if _cfg.get("lead_auto",True) else _st["lead"]
                v=max(-2.0,min(5.0,base+(-0.25 if wp==2 else 0.25)))
                _cfg["lead_auto"]=False
            _st["lead"]=v; _cfg["lead"]=v
            if (not _cfg.get("lead_auto",True)) and _st["key"] and _st["key"]!="__none__":
                _leads[_st["key"]]=v; save_leads()
            save_cfg()
            if _st["set_hwnd"] and user32.IsWindowVisible(_st["set_hwnd"]):
                sync_settings()
        elif wp==5:
            h=_st["set_hwnd"]
            if h:
                if user32.IsWindowVisible(h): user32.ShowWindow(h,SW_HIDE)
                else:
                    user32.ShowWindow(h,SW_SHOW); user32.SetForegroundWindow(h)
                    sync_settings()
        elif wp==6:
            _st["sync_visible"]=not _st["sync_visible"]
        elif wp==7:
            # v1.70：Ctrl+Shift+L 在「锁定（鼠标穿透）/ 解锁（工具条+可拖动）」之间切换
            _cfg["win_locked"]=not bool(_cfg.get("win_locked",False))
            save_cfg()
            if _st.get("set_hwnd") and user32.IsWindowVisible(_st["set_hwnd"]):
                try: sync_settings()
                except Exception: pass
            apply_lock_style()
        return 0
    elif msg==WM_DESTROY:
        user32.PostQuitMessage(0); return 0
    return user32.DefWindowProcW(hwnd,msg,wp,lp)

def main():
    hinst=ctypes.windll.kernel32.GetModuleHandleW(None)
    _st["hinst"]=hinst
    _init_drag_api()
    # 加载 TrackBar / ComboBox 所需的 common controls
    try:
        ctypes.windll.comctl32.InitCommonControlsEx(ctypes.byref(
            type("ICC",(ctypes.Structure,),{"_fields_":[("dwSize",w.DWORD),("dwICC",w.DWORD)]})(8,0x0008)))
    except Exception: pass
    global _MAIN_WNDPROC
    wc=WNDCLASSW(); _MAIN_WNDPROC=WNDPROC(wnd_proc); wc.lpfnWndProc=_MAIN_WNDPROC; wc.hInstance=hinst
    wc.lpszClassName="WaveLyricLiveClass"; wc.hbrBackground=0; wc.style=0
    atom=user32.RegisterClassW(ctypes.byref(wc))
    if not atom and ctypes.get_last_error()!=1410: raise ctypes.WinError(ctypes.get_last_error())
    hwnd=user32.CreateWindowExW(
        WS_EX_LAYERED|WS_EX_TRANSPARENT|WS_EX_TOOLWINDOW|WS_EX_NOACTIVATE,
        "WaveLyricLiveClass","Wave Lyric Live",WS_POPUP,
        WIN_X,WIN_Y,WIN_W,WIN_H,0,0,hinst,None)
    if not hwnd: raise ctypes.WinError(ctypes.get_last_error())
    _st["hwnd"]=hwnd
    user32.SetWindowPos(hwnd, HWND_NOTOPMOST, WIN_X,WIN_Y,WIN_W,WIN_H, 0x0010)
    user32.ShowWindow(hwnd,5)
    init_gdi()
    try: _st["set_hwnd"]=create_settings(hinst)
    except Exception as ex: print("设置面板创建失败:",ex)
    user32.RegisterHotKey(hwnd,1,MOD_CONTROL|MOD_SHIFT,VK_Q)
    user32.RegisterHotKey(hwnd,2,MOD_CONTROL,VK_LEFT)
    user32.RegisterHotKey(hwnd,3,MOD_CONTROL,VK_RIGHT)
    user32.RegisterHotKey(hwnd,4,MOD_CONTROL,VK_UP)
    user32.RegisterHotKey(hwnd,5,MOD_CONTROL|MOD_SHIFT,VK_S)
    user32.RegisterHotKey(hwnd,6,MOD_CONTROL|MOD_SHIFT,VK_M)
    user32.RegisterHotKey(hwnd,7,MOD_CONTROL|MOD_SHIFT,VK_L)
    _nw=_warm_cache()            # v1.21：启动时预热磁盘歌词到内存，切歌秒出
    print("歌词缓存预热：%d 首" % _nw)
    start_smtc_thread()          # SMTC 读取放入后台线程，主线程不再被 1~3s 阻塞
    refresh_smtc()
    try:
        ctypes.windll.winmm.timeBeginPeriod(1)
    except Exception: pass
    # v1.70：按配置应用锁定/解锁（穿透样式、工具条显示），内部会立即渲染并推首帧
    try: apply_lock_style()
    except Exception: push_layer(render_wave_layer(cur_pos()))
    user32.SetTimer(hwnd,1,16,None)
    print("实时歌词联动已启动（QQ 音乐）")
    print("桌面歌词：解锁时歌词上方有工具条（锁定｜经典多行｜两行式｜设置），按住歌词可直接拖动；Ctrl+Shift+L 锁定/解锁")
    print("设置面板：Ctrl + Shift + S 打开/关闭（字号/位置/行距/行数/字体/配色/特效/提前量）")
    print("歌词提前量：默认自动校准（实时补偿滞后，无需手调）；Ctrl+← 提前0.25s / Ctrl+→ 延后0.25s 切手动 / Ctrl+↑ 复位自动")
    print("同步监测：后台运行并写 lyric_sync_monitor.csv；Ctrl + Shift + M 临时显示/隐藏监测框")
    print("退出：Ctrl + Shift + Q")
    msg=w.MSG()
    while user32.GetMessageW(ctypes.byref(msg),0,0,0)>0:
        user32.TranslateMessage(ctypes.byref(msg)); user32.DispatchMessageW(ctypes.byref(msg))
    user32.KillTimer(hwnd,1)
    try:
        ctypes.windll.winmm.timeEndPeriod(1)
    except Exception: pass

if __name__=="__main__":
    main()
