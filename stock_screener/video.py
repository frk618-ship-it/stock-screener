"""精選股影片:把每日精選股做成一支動畫短片(每個市場一支,MP4,附兩人對話旁白)。

畫面分兩區:
- 上方是資訊動畫,跟著對話的節奏出場:開場的選股公式與大盤表現;每一檔的名次與名稱、綜合分數環、
  技術 / 財務 / 籌碼分數條、關鍵指標,近 6 個月股價走勢線上再標出進場區間、停損與參考目標;結尾是總覽。
- 下方是主持人小雅(左)與小晴(右):說話的人嘴型跟著語音音量動,會眨眼,對話框逐字打出台詞。

每一格用 Pillow 繪製,直接送進 ffmpeg 編碼(H.264 + AAC)。
需要:ffmpeg(含 libx264)與中文字型(Noto Sans CJK 或文泉驛;GitHub Actions 由 workflow 安裝)。
旁白見 narration.py(Kokoro 離線語音);語音套件不在時,影片照樣產生(無聲,台詞仍顯示在對話框)。
"""

from __future__ import annotations

import hashlib
import json
import logging
import math
import shutil
import subprocess
import tempfile
import wave
from dataclasses import dataclass, field
from pathlib import Path

log = logging.getLogger(__name__)

W, H = 1280, 720
FPS = 25
SECONDS = {"title": 4.0, "pick": 5.0, "outro": 6.0}   # 每段最短秒數(旁白較長時自動拉長)
LEAD, TAIL, GAP = 0.5, 0.8, 0.3                      # 每段旁白前後留白、換人說話的停頓(秒)
FADE = 0.35                                          # 換段時資訊區淡出
STAGE_Y = 500                                        # 主持人區的上緣
VERSION = 2                                          # 畫面設計改版時加一,讓舊影片重做

# Console 主題的石墨色(與網頁深色模式一致);台股慣例:漲紅、跌綠
C = {
    "bg": (22, 25, 29), "panel": (31, 35, 40), "deep": (16, 19, 22), "rule": (52, 57, 63), "rule2": (75, 81, 88),
    "ink": (238, 240, 243), "ink2": (204, 208, 213), "muted": (163, 168, 175),
    "accent": (246, 190, 78), "accent_ink": (36, 28, 10), "cool": (125, 190, 245),
    "ok": (110, 211, 140), "ok_bg": (27, 46, 34), "bad": (240, 120, 110), "bad_bg": (52, 30, 29),
    "warn_bg": (60, 48, 22), "track": (52, 57, 63), "stage": (27, 31, 36), "bubble": (244, 241, 234),
    "bubble_ink": (34, 34, 38),
}
UP, DOWN = C["bad"], C["ok"]

ST = {"buy": ("可分批進場", "ok"), "wait": ("可買進(追價風險較高)", "warn"), "below": ("可買進(低於月線)", "warn"),
      "weak": ("趨勢偏弱", "bad")}
NEWS = {"偏多": "ok", "偏空": "bad"}

CJK_FONTS = [   # (路徑, TTC 索引);第一個存在的為準
    ("/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc", 3),       # Noto Sans CJK TC
    ("/usr/share/fonts/opentype/noto/NotoSansCJK-Medium.ttc", 3),
    ("/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc", 0),
    ("/usr/share/fonts/truetype/wqy/wqy-microhei.ttc", 0),
    ("/System/Library/Fonts/PingFang.ttc", 2),
]
CJK_BOLD = [("/usr/share/fonts/opentype/noto/NotoSansCJK-Medium.ttc", 3),
            ("/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc", 3)]
MONO_FONTS = [("/usr/share/fonts/truetype/jetbrains-mono/JetBrainsMono-Regular.ttf", 0),
              ("/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf", 0)]


def available() -> str | None:
    """None when videos can be made, otherwise why not."""
    if not shutil.which("ffmpeg"):
        return "找不到 ffmpeg"
    try:
        import PIL  # noqa: F401
    except ImportError:
        return "沒有安裝 Pillow"
    if not _find(CJK_FONTS):
        return "找不到中文字型(請安裝 fonts-noto-cjk)"
    return None


def _find(cands):
    for path, idx in cands:
        if Path(path).exists():
            return path, idx
    return None


class Fonts:
    def __init__(self):
        from PIL import ImageFont

        cjk = _find(CJK_FONTS)
        bold = _find(CJK_BOLD) or cjk
        mono = _find(MONO_FONTS) or cjk
        self._f = {}
        self._src = {"sans": cjk, "bold": bold, "mono": mono}
        self._load = ImageFont.truetype

    def __call__(self, kind: str, size: int):
        key = (kind, size)
        if key not in self._f:
            path, idx = self._src[kind]
            self._f[key] = self._load(path, size, index=idx)
        return self._f[key]


# ------------------------------------------------------------------ formatting

def pct(v, d=1, sign=True):
    if v is None:
        return "—"
    return f"{'+' if sign and v > 0 else ''}{v * 100:.{d}f}%"


def num(v, d=1):
    return "—" if v is None else f"{v:,.{d}f}"


def price(v):
    if v is None:
        return "—"
    return f"{v:,.2f}".rstrip("0").rstrip(".") if v < 1000 else f"{v:,.0f}"


def tone(v):
    return C["ink"] if v is None or v == 0 else UP if v > 0 else DOWN


# ------------------------------------------------------------------ timing

def clamp(x: float, lo: float = 0.0, hi: float = 1.0) -> float:
    return lo if x < lo else hi if x > hi else x


def ease(p: float) -> float:
    """Ease-out cubic on 0..1."""
    p = clamp(p)
    return 1 - (1 - p) ** 3


def back(p: float) -> float:
    """Ease-out with a small overshoot, for things that pop in."""
    p = clamp(p)
    c = 1.70158
    return 1 + (c + 1) * (p - 1) ** 3 + c * (p - 1) ** 2


@dataclass
class Cue:
    start: float          # 秒,相對於該段開頭
    end: float
    who: str
    text: str


@dataclass
class Scene:
    kind: str             # title / pick / outro
    dur: float
    cues: list[Cue]
    data: dict = field(default_factory=dict)

    def beat(self, k: int, fallback: float | None = None) -> float:
        """Start of the k-th line of dialogue (the animation follows the conversation)."""
        if k < len(self.cues):
            return self.cues[k].start
        return fallback if fallback is not None else self.dur * 0.6


# ------------------------------------------------------------------ drawing

def mix(a, b, t: float):
    t = clamp(t)
    return tuple(int(a[i] + (b[i] - a[i]) * t) for i in range(3))


class Canvas:
    """One frame. Colours are blended toward the surface they sit on, so fades need no alpha channel."""

    def __init__(self, base, fonts: Fonts):
        from PIL import ImageDraw

        self.img = base.copy()
        self.d = ImageDraw.Draw(self.img)
        self.f = fonts
        self.fade = 1.0                       # 資訊區整體的淡出

    def c(self, color, a: float = 1.0, under: str = "bg"):
        color = C[color] if isinstance(color, str) else color
        return mix(C[under], color, a * self.fade)

    def text(self, xy, s, size=24, kind="sans", fill="ink", anchor="la", a=1.0, under="bg"):
        if a * self.fade <= 0.01:
            return
        self.d.text(xy, str(s), font=self.f(kind, size), fill=self.c(fill, a, under), anchor=anchor)

    def width(self, s, size=24, kind="sans"):
        return self.d.textlength(str(s), font=self.f(kind, size))

    def panel(self, box, a=1.0, fill="panel", radius=14):
        if a * self.fade <= 0.01:
            return
        self.d.rounded_rectangle(box, radius=radius, fill=self.c(fill, a), outline=self.c("rule", a))

    def chip(self, x, y, label, kind="na", size=22, a=1.0, under="bg"):
        bg = {"ok": "ok_bg", "bad": "bad_bg", "warn": "warn_bg"}.get(kind, "deep")
        fg = {"ok": "ok", "bad": "bad", "warn": "accent"}.get(kind, "ink2")
        w = self.width(label, size) + 26
        if a * self.fade > 0.01:
            self.d.rounded_rectangle((x, y, x + w, y + size + 16), radius=8, fill=self.c(bg, a, under),
                                     outline=self.c(fg, a, under))
            self.text((x + 13, y + 8 + size // 2), label, size, fill=fg, anchor="lm", a=a, under=bg)
        return x + w


def fit(cv: Canvas, s: str, size: int, width: float, kind: str = "sans") -> str:
    """Trims ``s`` with an ellipsis so it fits ``width`` pixels."""
    s = str(s)
    if cv.width(s, size, kind) <= width:
        return s
    while s and cv.width(s + "…", size, kind) > width:
        s = s[:-1]
    return s.rstrip(" &,-") + "…"


def short(v) -> str:
    """Compact price for chart labels."""
    if v is None:
        return "—"
    return f"{v:,.2f}".rstrip("0").rstrip(".") if v < 100 else f"{v:,.1f}".rstrip("0").rstrip(".") if v < 1000 \
        else f"{v:,.0f}"


NO_START = set(",.、。!?:;)」』,。!?:;)%")   # 不放在行首的標點


def wrap(cv: Canvas, s: str, size: int, width: int) -> list[str]:
    out, cur = [], ""
    for ch in s:
        if cur and ch not in NO_START and cv.width(cur + ch, size) > width:
            out.append(cur)
            cur = ch
        else:
            cur += ch
    if cur:
        out.append(cur)
    return out


# ------------------------------------------------------------------ hosts

SKIN = (243, 206, 178)
HOSTS = {   # 原創的簡單扁平人物:小雅長髮、琥珀色上衣;小晴鮑伯頭、眼鏡、藍色上衣
    "小雅": {"x": 118, "hair": (62, 42, 38), "shirt": (232, 168, 64), "hair_style": "long", "glasses": False,
           "blink": 0.0},
    "小晴": {"x": W - 118, "hair": (110, 70, 52), "shirt": (78, 140, 200), "hair_style": "bob", "glasses": True,
           "blink": 1.7},
}


def draw_host(cv: Canvas, who: str, t: float, mouth: float, active: bool):
    h = HOSTS[who]
    d = cv.d
    cx = h["x"]
    bob = -2.5 * mouth if active else 1.2 * math.sin(t * 1.6 + h["blink"])
    hy = 606 + bob                                        # 頭的中心
    # 名牌
    tag = who
    tw = cv.width(tag, 20) + 24
    d.rounded_rectangle((cx - tw / 2, 508, cx + tw / 2, 538), radius=15,
                        fill=C["accent"] if active else C["deep"], outline=C["accent"] if active else C["rule2"])
    d.text((cx, 523), tag, font=cv.f("bold", 20), fill=C["accent_ink"] if active else C["muted"], anchor="mm")
    # 身體與脖子
    d.rounded_rectangle((cx - 78, 668 + bob * 0.4, cx + 78, 760), radius=46, fill=h["shirt"])
    d.rectangle((cx - 13, hy + 34, cx + 13, 676 + bob * 0.4), fill=SKIN)
    # 頭髮(後)
    style = h["hair_style"]
    if style == "long":
        d.rounded_rectangle((cx - 52, hy - 50, cx + 52, hy + 70), radius=34, fill=h["hair"])
    elif style == "bob":
        d.rounded_rectangle((cx - 54, hy - 56, cx + 54, hy + 34), radius=30, fill=h["hair"])
    # 臉
    d.ellipse((cx - 44, hy - 50, cx + 44, hy + 44), fill=SKIN)
    # 頭髮(前)
    if style == "long":
        d.chord((cx - 50, hy - 62, cx + 50, hy + 10), 180, 360, fill=h["hair"])
        d.pieslice((cx - 54, hy - 60, cx + 6, hy + 2), 180, 270, fill=h["hair"])
    elif style == "bob":                                  # 齊瀏海
        d.chord((cx - 50, hy - 64, cx + 50, hy - 4), 180, 360, fill=h["hair"])
        d.rectangle((cx - 50, hy - 34, cx + 50, hy - 22), fill=h["hair"])
    else:
        d.chord((cx - 47, hy - 60, cx + 47, hy + 6), 185, 355, fill=h["hair"])
        d.rectangle((cx - 46, hy - 30, cx - 38, hy - 6), fill=h["hair"])
        d.rectangle((cx + 38, hy - 30, cx + 46, hy - 6), fill=h["hair"])
    # 眼睛(每 3.6 秒眨一次)
    ey = hy - 4
    blink = ((t + h["blink"]) % 3.6) < 0.13
    for ex in (cx - 17, cx + 17):
        if blink:
            d.line((ex - 6, ey, ex + 6, ey), fill=(40, 32, 30), width=3)
        else:
            d.ellipse((ex - 5, ey - 7, ex + 5, ey + 7), fill=(40, 32, 30))
            d.ellipse((ex - 1, ey - 5, ex + 3, ey - 1), fill=(255, 255, 255))
    if h["glasses"]:
        for ex in (cx - 17, cx + 17):
            d.rounded_rectangle((ex - 13, ey - 11, ex + 13, ey + 11), radius=6, outline=(40, 40, 46), width=3)
        d.line((cx - 4, ey - 2, cx + 4, ey - 2), fill=(40, 40, 46), width=3)
    # 腮紅
    if style in ("long", "bob"):
        d.ellipse((cx - 34, hy + 8, cx - 20, hy + 16), fill=(240, 170, 160))
        d.ellipse((cx + 20, hy + 8, cx + 34, hy + 16), fill=(240, 170, 160))
    # 嘴:音量越大張越開
    my = hy + 22
    if mouth > 0.08:
        mh, mw = 3 + 13 * mouth, 9 + 4 * mouth
        d.ellipse((cx - mw, my - mh / 2, cx + mw, my + mh / 2), fill=(150, 56, 58))
        if mh > 9:
            d.ellipse((cx - mw * 0.55, my + mh / 2 - 5, cx + mw * 0.55, my + mh / 2 - 1), fill=(225, 120, 120))
    else:
        d.arc((cx - 11, my - 9, cx + 11, my + 5), 20, 160, fill=(150, 56, 58), width=3)


def draw_stage(cv: Canvas, t_abs: float, t_scene: float, scene: Scene, env: dict, frame: int):
    """Hosts and the speech bubble with the current line, typed out over the line's duration."""
    d = cv.d
    cue = None
    for c in scene.cues:
        if c.start <= t_scene:
            cue = c
    speaking = cue and t_scene <= cue.end + 0.05
    for who in HOSTS:
        m = env.get(who)
        level = float(m[frame]) if m is not None and frame < len(m) else 0.0
        draw_host(cv, who, t_abs, level, bool(speaking and cue.who == who))
    if not cue:
        return
    left = cue.who == "小雅"
    x0, x1, y0, y1 = 236, W - 236, 536, 684
    p = ease((t_scene - cue.start) / 0.25)
    if p <= 0.01:
        return
    d.rounded_rectangle((x0, y0 + 8 * (1 - p), x1, y1), radius=22, fill=mix(C["stage"], C["bubble"], p))
    tx = x0 if left else x1
    d.polygon([(tx + (2 if left else -2), 586), (tx + (0 if left else 0), 620),
               (tx + (-34 if left else 34), 612)], fill=mix(C["stage"], C["bubble"], p))
    # 逐字打出:說完前 85% 的時間打完
    span = max(0.3, (cue.end - cue.start) * 0.85)
    n = len(cue.text) if not speaking else int(len(cue.text) * clamp((t_scene - cue.start) / span))
    lines = wrap(cv, cue.text, 27, x1 - x0 - 60)
    shown, left_n = [], n
    for ln in lines:
        shown.append(ln[:max(0, left_n)])
        left_n -= len(ln)
    if len(shown) > 3:                                  # 長句只顯示正在打的最後三行
        k = max(i for i, s in enumerate(shown) if s) if any(shown) else 0
        shown = shown[max(0, min(k - 2, len(shown) - 3)):][:3]
    y = y0 + 22 + (3 - len(shown)) * 19
    for ln in shown:
        d.text((x0 + 30, y), ln, font=cv.f("sans", 27), fill=mix(C["bubble"], C["bubble_ink"], p))
        y += 40


# ------------------------------------------------------------------ scenes

def header(cv: Canvas, t: float, m: dict, date: str):
    cv.text((W - 60, 30), f"{m['name']}績優選股 · {date}", 18, fill="muted", anchor="ra", a=ease(t / 0.6))


def draw_title(cv: Canvas, t: float, sc: Scene):
    m, date = sc.data["m"], sc.data["date"]
    p = ease(t / 0.7)
    cv.text((60 - 30 * (1 - p), 30), f"{m['name']}績優選股", 28, fill="muted", a=p)
    p2 = back((t - 0.2) / 0.7)
    cv.text((60, 150 + 24 * (1 - p2)), f"精選前 {len(m['picks'])} 名", 80, "bold", anchor="ls", a=clamp(p2))
    cv.text((60, 172), date, 34, "mono", fill="cool", a=ease((t - 0.5) / 0.6))
    # 右上:這次入選的名字一個個跳出
    b1 = sc.beat(1, 1.0)
    rows = sc.data["rows"]
    for k, sym in enumerate(m["picks"][:10]):
        q = back((t - b1 - 0.12 * k) / 0.45)
        if q <= 0:
            continue
        col, row = k // 5, k % 5
        x, y = 700 + col * 270, 50 + row * 40
        cv.text((x, y + 14 + 10 * (1 - clamp(q))), f"{k + 1:02d}", 20, "mono", fill="accent", anchor="lm", a=clamp(q))
        cv.text((x + 40, y + 14 + 10 * (1 - clamp(q))), fit(cv, rows[sym]["name"], 22, 220), 22, anchor="lm", a=clamp(q))
    # 公式:三段權重條依序長出
    b2 = sc.beat(2, sc.dur * 0.35)
    a = ease((t - b2) / 0.5)
    cv.panel((60, 250, 620, 470), a)
    cv.text((90, 280), "綜合分數怎麼算", 22, fill="muted", a=a, under="panel")
    w = m.get("weights") or {}
    names = [("technical", "技術", "cool"), ("fundamental", "財務", "accent"), ("chip", "籌碼", "ok")]
    x = 90
    for k, (key, label, col) in enumerate(names):
        v = w.get(key) or 0
        if v <= 0:
            continue
        q = ease((t - b2 - 0.4 - 0.35 * k) / 0.6)
        seg = 500 * v
        if q > 0:
            cv.d.rounded_rectangle((x, 330, x + max(6, seg * q - 4), 372), radius=8, fill=cv.c(col, 1, "panel"))
            cv.text((x, 395), f"{label} {v * 100:.0f}%", 24, fill=col, a=q, under="panel")
        x += seg
    ms = (sc.data.get("settings") or {}).get("min_score", 60)
    cv.text((90, 440), f"通過必要條件且 ≥ {int(ms) if float(ms).is_integer() else ms} 分才入選", 20, fill="muted",
            a=ease((t - b2 - 1.6) / 0.6), under="panel")
    # 大盤:數字從 0 跳到實際漲跌幅
    b3 = sc.beat(4, sc.dur * 0.65)
    a = ease((t - b3) / 0.5)
    cv.panel((660, 250, 1220, 470), a)
    cv.text((690, 280), f"大盤 {m.get('benchmark', '')} 近 3 個月", 22, fill="muted", a=a, under="panel")
    r = m.get("benchmark_ret_3m")
    if r is not None and a > 0:
        q = ease((t - b3 - 0.3) / 1.2)
        cv.text((690, 395), pct(r * q), 72, "mono", fill=tone(r), anchor="ls", a=a, under="panel")
        ax, ay = 1150, 360
        tri = [(ax - 22, ay - 14), (ax + 22, ay - 14), (ax, ay + 18)] if r < 0 else \
              [(ax - 22, ay + 14), (ax + 22, ay + 14), (ax, ay - 18)]
        cv.d.polygon([(px, py + 8 * (1 - q)) for px, py in tri], fill=cv.c(tone(r), q, "panel"))


def draw_chart(cv: Canvas, t: float, sc: Scene, r: dict, box, b_line: float, b_lv: float):
    x0, y0, x1, y1 = box
    a = ease((t - b_line + 0.3) / 0.5)
    cv.panel(box, a)
    closes = [float(v) for v in (r.get("spark") or []) if v is not None]
    L = r.get("levels") or {}
    cv.text((x0 + 24, y0 + 22), "近 6 個月股價" if closes else "建議點位", 20, fill="muted", a=a, under="panel")
    px0, px1, py0, py1 = x0 + 24, x1 - 160, y0 + 60, y1 - 26
    pr = (r["technical"].get("metrics") or {}).get("price")
    vals = closes + [v for v in (L.get("stop"), L.get("target"), L.get("entry_low"), L.get("entry_high"), pr)
                     if v is not None]
    if not vals:
        return
    lo, hi = min(vals), max(vals)
    pad = (hi - lo) * 0.08 or 1
    lo, hi = lo - pad, hi + pad

    def Y(v):
        return py1 - (v - lo) / (hi - lo) * (py1 - py0)

    # 點位:進場區間(色帶)、停損、目標,從左往右畫出;右側標籤彼此至少隔 24px
    q = ease((t - b_lv) / 0.8)
    if q > 0 and L.get("entry_low") is not None and L.get("entry_high") is not None:
        xe = px0 + (px1 - px0) * q
        cv.d.rectangle((px0, Y(L["entry_high"]), xe, Y(L["entry_low"])), fill=cv.c("accent", 0.22 * q, "panel"))
        labels = [(Y((L["entry_low"] + L["entry_high"]) / 2), f"進場 {short(L['entry_low'])}–{short(L['entry_high'])}",
                   "accent")]
        for key, label, col in (("target", "目標", UP), ("stop", "停損", DOWN)):
            v = L.get(key)
            if v is None:
                continue
            yy = Y(v)
            for xs in range(int(px0), int(xe), 14):
                cv.d.line((xs, yy, min(xs + 8, xe), yy), fill=cv.c(col, q, "panel"), width=2)
            labels.append((yy, f"{label} {short(v)}", col))
        labels.sort()
        ys = [y for y, _, _ in labels]
        for k in range(1, len(ys)):
            ys[k] = max(ys[k], ys[k - 1] + 24)
        shift = max(0, ys[-1] - (y1 - 16))
        for (_, s_, col), yy in zip(labels, ys):
            cv.text((px1 + 10, yy - shift), s_, 17, fill=col, anchor="lm", a=q, under="panel")
    # 股價走勢線逐步畫出,最後一點閃爍
    if closes and a > 0:
        n = len(closes)
        pts = [(px0 + (px1 - px0) * i / max(1, n - 1), Y(v)) for i, v in enumerate(closes)]
        k = int(n * ease((t - b_line) / 1.6))
        if k >= 2:
            cv.d.line(pts[:k], fill=cv.c("cool", 1, "panel"), width=3, joint="curve")
        if k >= n:
            x, y = pts[-1]
            rad = 5 + 3 * (0.5 + 0.5 * math.sin(t * 5))
            cv.d.ellipse((x - rad, y - rad, x + rad, y + rad), fill=cv.c("cool", 1, "panel"))
    elif pr is not None and a > 0:                         # 沒有走勢資料:只標現價
        y = Y(pr)
        cv.d.line((px0, y, px1, y), fill=cv.c("cool", a, "panel"), width=3)
        cv.text((px0, y + 8), f"現價 {price(pr)}", 19, fill="cool", anchor="la", a=a, under="panel")


def draw_pick(cv: Canvas, t: float, sc: Scene):
    m, r, i, date = sc.data["m"], sc.data["r"], sc.data["i"], sc.data["date"]
    header(cv, t, m, date)
    # 名次先出來,名稱等小雅回答時揭曉
    p = back(t / 0.5)
    cv.text((60, 74 + 10 * (1 - clamp(p))), f"{i + 1:02d}", 46, "mono", fill="accent", anchor="ls", a=clamp(p))
    cv.text((60 + cv.width(f"{i + 1:02d}", 46, "mono") + 8, 74), f"/ {len(m['picks'])}", 22, "mono", fill="muted",
            anchor="ls", a=clamp(p))
    b1 = sc.beat(1, 0.6)
    q = ease((t - b1) / 0.5)
    name = r["name"]
    size = 44 if cv.width(name, 44, "bold") <= 520 else 34
    nx = 190
    cv.text((nx - 24 * (1 - q), 76), name, size, "bold", anchor="ls", a=q)
    sub = r["symbol"].split(".")[0] + (f" · {r.get('industry') or r.get('sector') or ''}"
                                       if (r.get("industry") or r.get("sector")) else "")
    sx = nx + cv.width(name, size, "bold") + 18
    cv.text((sx, 74), fit(cv, sub, 21, W - 60 - sx), 21, fill="muted", anchor="ls",
            a=ease((t - b1 - 0.3) / 0.5))
    # 左:股價圖與點位
    b3 = sc.beat(3, sc.dur * 0.6)
    draw_chart(cv, t, sc, r, (60, 104, 640, 478), b1 + 0.2, b3 + 0.3)
    # 右上:綜合分數環
    a = ease((t - b1 - 0.2) / 0.5)
    cx, cy, rad = 784, 214, 82
    if a > 0:
        cv.d.ellipse((cx - rad, cy - rad, cx + rad, cy + rad), outline=cv.c("track", a), width=14)
        q = ease((t - b1 - 0.3) / 1.4)
        sc_ = (r.get("score") or 0) * q
        if sc_ > 0.5:
            cv.d.arc((cx - rad, cy - rad, cx + rad, cy + rad), -90, -90 + 360 * sc_ / 100, fill=cv.c("accent", a),
                     width=14)
        cv.text((cx, cy - 4), f"{sc_:.1f}", 46, "mono", anchor="mm", a=a)
        cv.text((cx, cy + 36), "綜合分數", 18, fill="muted", anchor="mm", a=a)
    lvl = (r.get("diagnosis") or {}).get("level")
    if lvl:
        q = back((t - b1 - 1.6) / 0.5)
        w = cv.width(lvl, 20) + 26
        cv.chip(cx - w / 2, cy + rad + 22 - 6 * (1 - clamp(q)), lvl, "ok" if lvl == "績優股" else "warn", 20,
                a=clamp(q))
    # 右:三項分數條依序長出
    ch = r.get("chip") or {}
    bars = [("技術", r["technical"].get("score")), ("財務", r["fundamental"].get("score"))]
    if ch.get("score") is not None:
        bars.append(("籌碼", ch["score"]))
    bx = 916
    for k, (label, v) in enumerate(bars):
        q = ease((t - b1 - 0.6 - 0.3 * k) / 0.9)
        y = 140 + k * 46
        cv.text((bx, y), label, 21, fill="muted", anchor="lm", a=ease(q * 3))
        cv.d.rounded_rectangle((bx + 56, y - 5, bx + 248, y + 5), radius=5, fill=cv.c("track", ease(q * 3)))
        if v and q > 0:
            cv.d.rounded_rectangle((bx + 56, y - 5, bx + 56 + max(10, 192 * clamp(v / 100) * q), y + 5), radius=5,
                                   fill=cv.c("cool", 1))
        cv.text((bx + 304, y), "—" if v is None else f"{(v or 0) * q:.0f}", 22, "mono", anchor="rm",
                a=ease(q * 3))
    # 右下:關鍵指標卡
    tm, fu = r["technical"].get("metrics") or {}, r["fundamental"].get("metrics") or {}
    facts = [("股價", price(tm.get("price")), None), ("6 個月", pct(tm.get("ret_6m")), tm.get("ret_6m")),
             ("ROE", pct(fu.get("roe"), 1, False), None), ("殖利率", pct(fu.get("dividend_yield"), 2, False), None)]
    for k, (label, val, sign) in enumerate(facts):
        q = back((t - b1 - 1.2 - 0.18 * k) / 0.5)
        if q <= 0:
            continue
        x, y = 916 + (k % 2) * 154, 300 + (k // 2) * 84 + 10 * (1 - clamp(q))
        cv.panel((x, y, x + 142, y + 72), clamp(q), radius=10)
        cv.text((x + 14, y + 22), label, 17, fill="muted", anchor="lm", a=clamp(q), under="panel")
        cv.text((x + 14, y + 50), val, 24, "mono", fill=tone(sign) if sign is not None else "ink", anchor="lm",
                a=clamp(q), under="panel")
    # 建議與消息面:小雅講到點位時出現
    L = r.get("levels") or {}
    if L.get("status"):
        label, kind = ST.get(L.get("status"), (L.get("status") or "", "na"))
        q = back((t - b3) / 0.5)
        cv.chip(676, 410 + 8 * (1 - clamp(q)), label, kind, 20, a=clamp(q))
        nw = r.get("news")
        if nw and nw.get("label"):
            q2 = back((t - b3 - 1.2) / 0.5)
            cv.chip(676, 450 + 8 * (1 - clamp(q2)), f"消息面 {nw['label']}", NEWS.get(nw["label"], "na"), 18,
                    a=clamp(q2))


def draw_outro(cv: Canvas, t: float, sc: Scene):
    m, rows, url = sc.data["m"], sc.data["rows"], sc.data["url"]
    p = ease(t / 0.6)
    cv.text((60 - 20 * (1 - p), 62), f"{m['name']}前 {len(m['picks'])} 名總覽", 36, "bold", anchor="ls", a=p)
    for k, sym in enumerate(m["picks"][:10]):
        r = rows[sym]
        q = ease((t - 0.3 - 0.14 * k) / 0.5)
        if q <= 0:
            continue
        col, row = k // 5, k % 5
        x, y = 60 + col * 590 + 30 * (1 - q), 92 + row * 66
        cv.panel((x, y, x + 560, y + 56), q, radius=10)
        cv.text((x + 18, y + 28), f"{k + 1:02d}", 22, "mono", fill="accent", anchor="lm", a=q, under="panel")
        cv.text((x + 64, y + 28), fit(cv, r["name"], 24, 250), 24, anchor="lm", a=q, under="panel")
        s = r.get("score") or 0
        cv.d.rounded_rectangle((x + 330, y + 24, x + 330 + 130 * clamp(s / 100) * q, y + 32), radius=4,
                               fill=cv.c("accent", q, "panel"))
        cv.text((x + 540, y + 28), f"{s:.1f}", 22, "mono", anchor="rm", a=q, under="panel")
    cv.text((60, 448), f"完整排名、進出場點位與個股診斷:{url}" if url else "完整排名、進出場點位與個股診斷請見網站",
            21, fill="ink2", anchor="lm", a=ease((t - sc.beat(1, 1.5)) / 0.6))
    cv.text((60, 478), "本影片由程式依公開資料自動產生,僅供研究參考,不構成投資建議", 18, fill="muted", anchor="lm",
            a=ease((t - sc.beat(3, 3.0)) / 0.6))


DRAW = {"title": draw_title, "pick": draw_pick, "outro": draw_outro}


def base_frame():
    from PIL import Image, ImageDraw

    img = Image.new("RGB", (W, H), C["bg"])
    d = ImageDraw.Draw(img)
    d.rectangle((0, STAGE_Y, W, H), fill=C["stage"])
    d.line((0, STAGE_Y, W, STAGE_Y), fill=C["rule"], width=1)
    return img


def render(scenes: list[Scene], env: dict, fonts: Fonts, out_raw, poster: Path | None = None,
           poster_at: tuple[int, float] = (0, -1.0)):
    """Draws every frame and writes raw RGB to ``out_raw`` (ffmpeg's stdin)."""
    base = base_frame()
    frame, t0 = 0, 0.0
    for si, sc in enumerate(scenes):
        n = int(round(sc.dur * FPS))
        for f in range(n):
            t = f / FPS
            cv = Canvas(base, fonts)
            cv.fade = clamp((sc.dur - t) / FADE) if si < len(scenes) - 1 else 1.0
            DRAW[sc.kind](cv, t, sc)
            cv.fade = 1.0
            draw_stage(cv, t0 + t, t, sc, env, frame)
            out_raw.write(cv.img.tobytes())
            if poster and si == poster_at[0] and f == min(n - 1, int((poster_at[1] if poster_at[1] >= 0 else
                                                                         sc.dur - FADE - 0.1) * FPS)):
                cv.img.save(poster, quality=85)
            frame += 1
        t0 += n / FPS


# ------------------------------------------------------------------ voice

def _vtt_time(t: float) -> str:
    return f"{int(t // 3600):02d}:{int(t % 3600 // 60):02d}:{t % 60:06.3f}"


def plan(scripts: list[list[tuple[str, str]]], base: list[float], narrator=None):
    """Times every line. With a narrator, speaks each line; returns (cue lists, scene lengths, audio track or None,
    mouth envelopes per speaker at FPS). Without one, lines get a reading-speed estimate and a fake envelope."""
    import numpy as np

    rate = 24000
    if narrator is not None:
        from .narration import RATE as rate
    all_cues, secs, track = [], [], []
    clips: list[tuple[float, str, "np.ndarray"]] = []   # (絕對開始秒數, 說話者, 音訊)
    t0 = 0.0
    for lines, sec in zip(scripts, base):
        at, cues = LEAD, []
        for who, text in lines:
            if narrator is not None:
                a = narrator.say(text, who)
                dur = len(a) / rate
                clips.append((t0 + at, who, a))
            else:
                dur = 0.6 + 0.21 * len(text)
            cues.append(Cue(at, at + dur, who, text))
            at += dur + GAP
        sec = round(max(sec, at - GAP + TAIL) * FPS) / FPS
        all_cues.append(cues)
        secs.append(sec)
        t0 += sec
    total = sum(secs)
    nfr = int(round(total * FPS)) + 1
    env = {}
    audio = None
    if narrator is not None:
        audio = np.zeros(int(round(total * rate)) + rate, np.float32)
        hop = rate // FPS
        for start, who, a in clips:
            i = int(start * rate)
            audio[i:i + len(a)] += a[:max(0, len(audio) - i)]
            e = env.setdefault(who, np.zeros(nfr, np.float32))
            f0 = int(round(start * FPS))
            for k in range(len(a) // hop):
                if f0 + k < nfr:
                    e[f0 + k] = float(np.sqrt(np.mean(a[k * hop:(k + 1) * hop] ** 2)))
        for who, e in env.items():
            ref = float(np.percentile(e[e > 0], 90)) if (e > 0).any() else 1.0
            e = np.clip(e / (ref or 1.0), 0, 1)
            env[who] = np.convolve(e, [0.25, 0.5, 0.25], mode="same")        # 嘴型別抖得太快
        audio = audio[:int(round(total * rate))]
    else:
        t0 = 0.0
        for cues, sec in zip(all_cues, secs):
            for c in cues:
                e = env.setdefault(c.who, np.zeros(nfr, np.float32))
                for f in range(int((t0 + c.start) * FPS), min(nfr, int((t0 + c.end) * FPS))):
                    e[f] = 0.55 + 0.45 * math.sin(f * 1.9) * math.sin(f * 0.7)
            t0 += sec
    return all_cues, secs, (audio, rate) if audio is not None else None, env


def write_wav(path: Path, audio, rate: int):
    import numpy as np

    pcm = (np.clip(audio, -1, 1) * 32767).astype("<i2")
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(pcm.tobytes())


def vtt_of(all_cues: list[list[Cue]], secs: list[float]) -> str:
    out, t0 = ["WEBVTT\n"], 0.0
    for cues, sec in zip(all_cues, secs):
        for c in cues:
            out.append(f"{_vtt_time(t0 + c.start)} --> {_vtt_time(t0 + c.end)}\n<v {c.who}>{c.who}:{c.text}\n")
        t0 += sec
    return "\n".join(out) + "\n"


# ------------------------------------------------------------------ assembly

def make_market_video(snapshot: dict, m: dict, out_dir: Path, url: str = "", fonts: Fonts | None = None,
                      narrator=None) -> dict | None:
    """Writes ``<key>.mp4``, ``<key>.jpg`` (poster), captions and script. Returns the page entry, or None
    without picks."""
    if not m.get("picks"):
        return None
    from . import narration as nar

    fonts = fonts or Fonts()
    rows = {r["symbol"]: r for r in m["rows"]}
    date = snapshot.get("date", "")
    scripts = [nar.title_script(m, date), *(nar.pick_script(m, rows[s], i, ST) for i, s in enumerate(m["picks"])),
               nar.outro_script(m)]
    # 同一份內容已經做過(例如 /stocks/ 第二次建置)就直接沿用
    meta = out_dir / f"{m['key']}.json"
    sig = hashlib.sha256(json.dumps([VERSION, date, url, narrator is not None and [nar.MODEL, nar.SPEAKERS, nar.SPEED],
                                     scripts, m["picks"], [rows[s] for s in m["picks"]]],
                                    sort_keys=True, default=str).encode()).hexdigest()[:16]
    if meta.exists():
        try:
            old = json.loads(meta.read_text(encoding="utf-8"))
            if old.pop("sig", None) == sig and (out_dir / f"{m['key']}.mp4").exists():
                log.info("影片沿用:%s", out_dir / f"{m['key']}.mp4")
                return old
        except ValueError:
            pass
    base = [SECONDS["title"], *[SECONDS["pick"]] * len(m["picks"]), SECONDS["outro"]]
    all_cues, secs, sound, env = plan(scripts, base, narrator)
    common = {"m": m, "date": date, "rows": rows, "url": url, "settings": snapshot.get("settings") or {}}
    scenes = [Scene("title", secs[0], all_cues[0], common)]
    scenes += [Scene("pick", secs[i + 1], all_cues[i + 1], {**common, "r": rows[s], "i": i})
               for i, s in enumerate(m["picks"])]
    scenes.append(Scene("outro", secs[-1], all_cues[-1], common))
    out_dir.mkdir(parents=True, exist_ok=True)
    video = out_dir / f"{m['key']}.mp4"
    with tempfile.TemporaryDirectory() as td:
        cmd = ["ffmpeg", "-y", "-loglevel", "error", "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{W}x{H}",
               "-r", str(FPS), "-i", "-"]
        if sound:
            wav = Path(td) / "voice.wav"
            write_wav(wav, *sound)
            cmd += ["-i", str(wav), "-map", "0:v", "-map", "1:a", "-c:a", "aac", "-b:a", "80k", "-shortest"]
        cmd += ["-c:v", "libx264", "-preset", "veryfast", "-crf", "24", "-pix_fmt", "yuv420p",
                "-movflags", "+faststart", str(video)]
        proc = subprocess.Popen(cmd, stdin=subprocess.PIPE)
        try:
            # 封面:第一檔的畫面全部出場後
            render(scenes, env, fonts, proc.stdin, out_dir / f"{m['key']}.jpg",
                   (1, min(secs[1] - FADE - 0.1, scenes[1].beat(3, 3.0) + 3.0)))
        finally:
            proc.stdin.close()
            if proc.wait() != 0:
                raise subprocess.CalledProcessError(proc.returncode, cmd)
    (out_dir / f"{m['key']}.txt").write_text("\n\n".join(nar.as_text(t) for t in scripts) + "\n", encoding="utf-8")
    vtt = vtt_of(all_cues, secs) if sound else None
    if vtt:
        (out_dir / f"{m['key']}.vtt").write_text(vtt, encoding="utf-8")
    total = sum(secs)
    log.info("影片:%s(%d 段,%.0f 秒,%s,%.1f MB)", video, len(scenes), total, "有旁白" if sound else "無聲",
             video.stat().st_size / 1e6)
    entry = {"src": f"video/{m['key']}.mp4", "poster": f"video/{m['key']}.jpg", "script": f"video/{m['key']}.txt",
             "captions": f"video/{m['key']}.vtt" if vtt else None, "seconds": round(total), "date": date,
             "picks": len(m["picks"]), "voice": sound is not None}
    meta.write_text(json.dumps({**entry, "sig": sig}, ensure_ascii=False), encoding="utf-8")
    return entry


def make_videos(snapshot: dict | None, site_dir: Path, url: str = "", voice: bool = True) -> dict[str, dict]:
    """One video per market into ``site_dir/video``. Returns {market key: page entry}; empty when unavailable."""
    if not snapshot:
        return {}
    why = available()
    if why:
        log.warning("略過精選股影片:%s", why)
        return {}
    fonts = Fonts()
    narrator = None
    if voice:
        from . import narration

        why = narration.available()
        try:
            narrator = None if why else narration.Narrator()
        except Exception as exc:  # 模型下載或載入失敗:改做無聲影片
            why = str(exc)
        if why:
            log.warning("精選股影片不加旁白:%s", why)
    out = {}
    for m in snapshot.get("markets", []):
        try:
            e = make_market_video(snapshot, m, site_dir / "video", url, fonts, narrator)
        except (subprocess.CalledProcessError, OSError) as exc:
            log.warning("%s 影片產生失敗:%s", m.get("name"), exc)
            continue
        if e:
            out[m["key"]] = e
    return out
