"""精選股影片:把每日前 10 名績優股做成一支短片(每個市場一支,MP4,附中文旁白)。

一頁一檔:名次、名稱、綜合分數、技術 / 財務 / 籌碼分數、關鍵指標、建議進出場點位、消息面與訊號;
開頭是日期與評分方式,結尾是 10 檔總表與免責聲明。畫面用 Pillow 繪製,ffmpeg 合成(每頁淡入淡出)。

需要:ffmpeg(含 libx264)與中文字型(Noto Sans CJK 或文泉驛;GitHub Actions 由 workflow 安裝)。
旁白見 narration.py(Kokoro 離線語音,兩人對話);語音套件不在時,影片改為無聲。
"""

from __future__ import annotations

import hashlib
import json
import logging
import shutil
import subprocess
import tempfile
import wave
from pathlib import Path

log = logging.getLogger(__name__)

W, H = 1280, 720
FPS = 30
SECONDS = {"title": 4.0, "pick": 5.0, "outro": 6.0}
FADE = 0.4
LEAD, TAIL = 0.5, 0.7   # 每頁旁白前後留白(秒)

# Console 主題的石墨色(與網頁深色模式一致);台股慣例:漲紅、跌綠
C = {
    "bg": (22, 25, 29), "panel": (31, 35, 40), "deep": (16, 19, 22), "rule": (52, 57, 63), "rule2": (75, 81, 88),
    "ink": (238, 240, 243), "ink2": (204, 208, 213), "muted": (163, 168, 175),
    "accent": (246, 190, 78), "accent_ink": (36, 28, 10), "cool": (125, 190, 245),
    "ok": (110, 211, 140), "ok_bg": (27, 46, 34), "bad": (240, 120, 110), "bad_bg": (52, 30, 29),
    "warn_bg": (60, 48, 22), "track": (52, 57, 63),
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


# ------------------------------------------------------------------ drawing

class Slide:
    def __init__(self, fonts: Fonts):
        from PIL import Image, ImageDraw

        self.img = Image.new("RGB", (W, H), C["bg"])
        self.d = ImageDraw.Draw(self.img)
        self.f = fonts

    def text(self, xy, s, size=24, kind="sans", fill="ink", anchor="la"):
        self.d.text(xy, str(s), font=self.f(kind, size), fill=C[fill] if isinstance(fill, str) else fill, anchor=anchor)

    def width(self, s, size=24, kind="sans"):
        return self.d.textlength(str(s), font=self.f(kind, size))

    def panel(self, box, fill="panel"):
        self.d.rounded_rectangle(box, radius=12, fill=C[fill], outline=C["rule"], width=1)

    def chip(self, x, y, label, kind="na", size=22):
        bg = {"ok": C["ok_bg"], "bad": C["bad_bg"], "warn": C["warn_bg"]}.get(kind, C["deep"])
        fg = {"ok": C["ok"], "bad": C["bad"], "warn": C["accent"]}.get(kind, C["ink2"])
        w = self.width(label, size) + 24
        self.d.rounded_rectangle((x, y, x + w, y + size + 16), radius=6, fill=bg, outline=fg, width=1)
        self.text((x + 12, y + 8 + size // 2), label, size, fill=fg, anchor="lm")
        return x + w

    def bar(self, x, y, w, label, v):
        self.text((x, y + 9), label, 22, fill="muted", anchor="lm")
        self.text((x + 120, y + 9), "—" if v is None else f"{v:.0f}", 24, "mono", anchor="rm")
        bx = x + 140
        self.d.rounded_rectangle((bx, y + 5, bx + w, y + 13), radius=4, fill=C["track"])
        if v:
            self.d.rounded_rectangle((bx, y + 5, bx + w * max(0, min(100, v)) / 100, y + 13), radius=4, fill=C["cool"])

    def footer(self, left, right):
        self.d.line((60, H - 58, W - 60, H - 58), fill=C["rule"], width=1)
        self.text((60, H - 32), left, 20, fill="muted", anchor="lm")
        self.text((W - 60, H - 32), right, 20, fill="muted", anchor="rm")

    def save(self, path: Path):
        self.img.save(path)


def wrap(slide: Slide, s: str, size: int, width: int, lines: int = 2) -> list[str]:
    out, cur = [], ""
    for ch in s:
        if slide.width(cur + ch, size) > width:
            out.append(cur)
            cur = ch
            if len(out) == lines:
                break
        else:
            cur += ch
    else:
        out.append(cur)
        return out
    out[-1] = out[-1][:-1] + "…"
    return out


def title_slide(f: Fonts, m: dict, date: str, settings: dict) -> Slide:
    s = Slide(f)
    s.text((60, 70), f"{m['name']}績優選股", 30, fill="muted")
    s.text((60, 140), f"精選前 {len(m['picks'])} 名", 76, "bold")
    s.text((60, 250), date, 40, "mono", fill="cool")
    w = m.get("weights") or {}
    names = {"technical": "技術", "fundamental": "財務", "chip": "籌碼"}
    formula = " + ".join(f"{names[k]} {v * 100:.0f}%" for k, v in w.items() if v > 0 and k in names)
    s.panel((60, 360, 620, 560))
    s.text((90, 395), "綜合分數", 24, fill="muted")
    s.text((90, 440), formula, 30)
    ms = settings.get("min_score", 60)
    s.text((90, 500), f"通過必要條件且 ≥ {int(ms) if float(ms).is_integer() else ms} 分才入選", 22, fill="muted")
    s.panel((660, 360, 1220, 560))
    s.text((690, 395), f"大盤 {m.get('benchmark', '')} 近 3 個月", 24, fill="muted")
    r = m.get("benchmark_ret_3m")
    s.text((690, 475), pct(r), 64, "mono", fill=tone(r), anchor="lm")
    s.footer("每日依技術、財務、籌碼指標自動評分", "僅供研究參考,不構成投資建議")
    return s


def pick_slide(f: Fonts, m: dict, r: dict, i: int, date: str) -> Slide:
    s = Slide(f)
    t, fu, ch = r["technical"]["metrics"], r["fundamental"]["metrics"], (r.get("chip") or {})
    # 左欄:名次、名稱、綜合分數
    s.text((60, 60), f"{i + 1:02d}", 40, "mono", fill="accent")
    s.text((60 + s.width(f"{i + 1:02d}", 40, "mono") + 12, 74), f"/ {len(m['picks'])}", 24, "mono", fill="muted")
    name = r["name"]
    size = 60 if s.width(name, 60) <= 380 else 44 if s.width(name, 44) <= 380 else 34
    s.text((60, 120), name, size, "bold")
    s.text((60, 210), r["symbol"], 26, "mono", fill="muted")
    s.text((60, 250), (r.get("industry") or r.get("sector") or "")[:16], 24, fill="muted")
    s.text((60, 300), "綜合分數", 24, fill="muted")
    s.text((60, 330), num(r["score"]), 96, "mono")
    lvl = (r.get("diagnosis") or {}).get("level")
    if lvl:
        s.chip(60, 460, lvl, "ok" if lvl == "績優股" else "warn")
    # 中欄:分數條與指標
    x = 470
    s.bar(x, 70, 200, "技術", r["technical"].get("score"))
    s.bar(x, 110, 200, "財務", r["fundamental"].get("score"))
    if ch.get("score") is not None:
        s.bar(x, 150, 200, "籌碼", ch["score"])
    facts = [("股價", price(t.get("price")), None), ("6 個月", pct(t.get("ret_6m")), t.get("ret_6m")),
             ("ROE", pct(fu.get("roe"), 1, False), None), ("營收年增", pct(fu.get("revenue_growth")), fu.get("revenue_growth")),
             ("本益比", num(fu.get("pe")), None), ("殖利率", pct(fu.get("dividend_yield"), 2, False), None)]
    for k, (label, val, sign) in enumerate(facts):
        cx, cy = x + (k % 2) * 200, 220 + (k // 2) * 84
        s.text((cx, cy), label, 22, fill="muted")
        s.text((cx, cy + 32), val, 30, "mono", fill=tone(sign) if sign is not None else "ink")
    # 右欄:點位、消息面
    px = 880
    has_news = any(x.get("news") for x in m["rows"])
    s.panel((px - 30, 50, W - 60, 520 if has_news else 420))
    L = r.get("levels")
    s.text((px, 80), "建議點位", 22, fill="muted")
    if L:
        label, kind = ST.get(L.get("status"), (L.get("status") or "", "na"))
        s.chip(px, 110, label, kind, 22)
        y = 178
        s.text((px, y), "進場區間", 20, fill="muted")
        lo = price(L.get("entry_low"))
        s.text((px, y + 28), lo, 28, "mono")
        x2 = px + s.width(lo, 28, "mono") + 10
        s.text((x2, y + 32), "至", 24, fill="muted")
        s.text((x2 + s.width("至", 24) + 10, y + 28), price(L.get("entry_high")), 28, "mono")
        for k, (lab, val, col) in enumerate([("停損", price(L.get("stop")), DOWN), ("參考目標", price(L.get("target")), UP)]):
            cx = px + k * 160
            s.text((cx, y + 84), lab, 20, fill="muted")
            s.text((cx, y + 112), val, 28, "mono", fill=col)
    else:
        s.text((px, 130), "無點位資料", 24, fill="muted")
    nw = r.get("news")
    if has_news:
        s.d.line((px, 380, W - 90, 380), fill=C["rule"], width=1)
        s.text((px, 400), "消息面", 22, fill="muted")
        if nw:
            s.chip(px, 432, f"{nw['label']} {num(nw.get('score'), 0)}" if nw.get("score") is not None else nw["label"],
                   NEWS.get(nw["label"], "na"), 20)
            s.text((px, 486), f"近 {nw.get('days', 3)} 日 {nw.get('count', 0)} 則新聞", 18, fill="muted")
        else:
            s.text((px, 440), "無新聞資料", 22, fill="muted")
    # 底部:訊號
    sigs = [*(r["technical"].get("signals") or []), *(ch.get("signals") or [])]
    if sigs:
        s.text((60, 568), "訊號", 22, fill="muted")
        for k, line in enumerate(wrap(s, "、".join(sigs), 24, W - 220, 2)):
            s.text((140, 566 + k * 36), line, 24, fill="ink2")
    s.footer(f"{m['name']}績優選股 {date}", "僅供研究參考,不構成投資建議")
    return s


def outro_slide(f: Fonts, m: dict, rows: dict, date: str, url: str) -> Slide:
    s = Slide(f)
    s.text((60, 60), f"{m['name']}前 {len(m['picks'])} 名總覽", 40, "bold")
    s.panel((60, 130, W - 60, 560))
    for k, sym in enumerate(m["picks"]):
        r = rows[sym]
        col, row = k // 5, k % 5
        x, y = 100 + col * 560, 165 + row * 78
        s.text((x, y + 14), f"{k + 1:02d}", 28, "mono", fill="accent", anchor="lm")
        s.text((x + 60, y + 14), r["name"][:12], 28, anchor="lm")
        s.text((x + 470, y + 14), num(r["score"]), 28, "mono", anchor="rm")
        L = r.get("levels") or {}
        label, kind = ST.get(L.get("status"), ("", "na"))
        if label:
            s.text((x + 60, y + 48), label, 18, fill={"ok": "ok", "bad": "bad", "warn": "accent"}[kind], anchor="lm")
    s.text((60, 600), f"完整排名、進出場點位與個股診斷:{url}" if url else "完整排名、進出場點位與個股診斷請見網站", 22, fill="ink2")
    s.footer(f"資料日期 {date}", "本影片由程式依公開資料自動產生,僅供研究參考,不構成投資建議")
    return s


# ------------------------------------------------------------------ assembly

def _encode(frames: list[tuple[Path, float]], out: Path, audio: Path | None = None) -> None:
    """Each still becomes a clip with a fade in / out; the clips are joined into one H.264 MP4."""
    tmp = out.parent / (out.stem + "_parts")
    tmp.mkdir(exist_ok=True)
    clips = []
    for k, (png, sec) in enumerate(frames):
        clip = tmp / f"{k:02d}.mp4"
        vf = f"fade=t=in:st=0:d={FADE},fade=t=out:st={sec - FADE}:d={FADE},format=yuv420p"
        subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-loop", "1", "-t", str(sec), "-i", str(png),
                        "-vf", vf, "-r", str(FPS), "-c:v", "libx264", "-preset", "veryfast", "-tune", "stillimage",
                        "-crf", "26", str(clip)], check=True)
        clips.append(clip)
    lst = tmp / "list.txt"
    lst.write_text("".join(f"file '{c.name}'\n" for c in clips), encoding="utf-8")
    cmd = ["ffmpeg", "-y", "-loglevel", "error", "-f", "concat", "-safe", "0", "-i", str(lst)]
    if audio:
        cmd += ["-i", str(audio), "-map", "0:v", "-map", "1:a", "-c:a", "aac", "-b:a", "64k", "-shortest"]
    subprocess.run([*cmd, "-c:v", "copy", "-movflags", "+faststart", str(out)], check=True)
    shutil.rmtree(tmp, ignore_errors=True)


def _vtt_time(t: float) -> str:
    return f"{int(t // 3600):02d}:{int(t % 3600 // 60):02d}:{t % 60:06.3f}"


def _voice_track(narrator, scripts: list[list[tuple[str, str]]], base: list[float], path: Path
                 ) -> tuple[list[float], str]:
    """Speaks each slide's dialogue line by line. Stretches slides to fit the speech, writes one WAV track and
    returns (slide lengths, WebVTT captions with one cue per line, tagged with the speaker)."""
    import numpy as np

    from .narration import RATE

    secs, track, cues, t0 = [], [], [], 0.0
    gap = np.zeros(int(0.3 * RATE), np.float32)     # 換人說話的停頓
    for lines, sec in zip(scripts, base):
        parts, at = [], LEAD
        for who, text in lines:
            a = narrator.say(text, who)
            cues.append((t0 + at, t0 + at + len(a) / RATE, who, text))
            parts += [a, gap]
            at += (len(a) + len(gap)) / RATE
        speech = np.concatenate(parts) if parts else np.zeros(0, np.float32)
        sec = round(max(sec, LEAD + len(speech) / RATE + TAIL) * FPS) / FPS
        clip = np.zeros(int(round(sec * RATE)), np.float32)
        a = int(LEAD * RATE)
        clip[a:a + len(speech)] = speech[:len(clip) - a]
        secs.append(sec)
        track.append(clip)
        t0 += sec
    pcm = (np.clip(np.concatenate(track), -1, 1) * 32767).astype("<i2")
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(RATE)
        w.writeframes(pcm.tobytes())
    vtt = "WEBVTT\n\n" + "".join(f"{_vtt_time(a)} --> {_vtt_time(b)}\n<v {who}>{who}:{t}\n\n" for a, b, who, t in cues)
    return secs, vtt


def make_market_video(snapshot: dict, m: dict, out_dir: Path, url: str = "", fonts: Fonts | None = None,
                      narrator=None) -> dict | None:
    """Writes ``<key>.mp4`` and ``<key>.jpg`` (poster). Returns the page entry, or None without picks."""
    if not m.get("picks"):
        return None
    from . import narration as nar

    fonts = fonts or Fonts()
    rows = {r["symbol"]: r for r in m["rows"]}
    date = snapshot.get("date", "")
    # 同一份內容已經做過(例如 /stocks/ 第二次建置)就直接沿用
    meta = out_dir / f"{m['key']}.json"
    scripts = [nar.title_script(m, date), *(nar.pick_script(m, rows[s], i, ST) for i, s in enumerate(m["picks"])),
               nar.outro_script(m)]
    sig = hashlib.sha256(json.dumps([date, url, narrator is not None and [nar.MODEL, nar.SPEAKERS, nar.SPEED], scripts, m["picks"],
                                     [rows[s] for s in m["picks"]]],
                                    sort_keys=True, default=str).encode()).hexdigest()[:16]
    if meta.exists():
        try:
            old = json.loads(meta.read_text(encoding="utf-8"))
            if old.pop("sig", None) == sig and (out_dir / f"{m['key']}.mp4").exists():
                log.info("影片沿用:%s", out_dir / f"{m['key']}.mp4")
                return old
        except ValueError:
            pass
    with tempfile.TemporaryDirectory() as td:
        td = Path(td)
        slides = [(title_slide(fonts, m, date, snapshot.get("settings") or {}), SECONDS["title"], scripts[0])]
        slides += [(pick_slide(fonts, m, rows[s], i, date), SECONDS["pick"], scripts[i + 1])
                   for i, s in enumerate(m["picks"])]
        slides.append((outro_slide(fonts, m, rows, date, url), SECONDS["outro"], scripts[-1]))
        secs = [sec for _, sec, _ in slides]
        audio, vtt = None, None
        if narrator is not None:
            audio = td / "voice.wav"
            secs, vtt = _voice_track(narrator, [t for _, _, t in slides], secs, audio)
        frames = []
        for k, ((sl, _, _), sec) in enumerate(zip(slides, secs)):
            p = td / f"s{k:02d}.png"
            sl.save(p)
            frames.append((p, sec))
        out_dir.mkdir(parents=True, exist_ok=True)
        video = out_dir / f"{m['key']}.mp4"
        _encode(frames, video, audio)
        slides[0][0].img.save(out_dir / f"{m['key']}.jpg", quality=85)
        (out_dir / f"{m['key']}.txt").write_text("\n\n".join(nar.as_text(t) for _, _, t in slides) + "\n",
                                                  encoding="utf-8")
        if vtt:
            (out_dir / f"{m['key']}.vtt").write_text(vtt, encoding="utf-8")
    total = sum(secs)
    log.info("影片:%s(%d 頁,%.0f 秒,%s,%.1f MB)", video, len(slides), total, "有旁白" if audio else "無聲",
             video.stat().st_size / 1e6)
    entry = {"src": f"video/{m['key']}.mp4", "poster": f"video/{m['key']}.jpg", "script": f"video/{m['key']}.txt",
            "captions": f"video/{m['key']}.vtt" if vtt else None, "seconds": round(total), "date": date,
            "picks": len(m["picks"]), "voice": audio is not None}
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
