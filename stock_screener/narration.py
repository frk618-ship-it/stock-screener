"""精選股影片的旁白:兩人一問一答,用 Piper 離線語音合成(不需要任何 API 金鑰)。

- 小雅(女聲,主講):zh_CN-xiao_ya,音高略升、語速略快、語調起伏較大,聽起來較活潑;英文公司名稱用 en_US-lessac。
- 阿哲(男聲,提問):zh_CN-chaowen;英文用 en_US-ryan。

語音模型第一次使用時從 Hugging Face 下載到 ``~/.cache/stock-screener/voices``
(可用環境變數 ``STOCK_SCREENER_VOICES`` 改位置),之後重複使用。
讀音由 g2pW 依台灣用法判斷。需要:``pip install "piper-tts[zh]"``;缺少時影片照樣產生,只是沒有旁白。
"""

from __future__ import annotations

import logging
import os
import re
import urllib.request
from pathlib import Path

import numpy as np

log = logging.getLogger(__name__)

HF = "https://huggingface.co/rhasspy/piper-voices/resolve/main/"
RATE = 22050
HOST, GUEST = "小雅", "阿哲"          # 主講(女)、提問(男)
SPEAKERS = {
    HOST: {"zh": "zh/zh_CN/xiao_ya/medium/zh_CN-xiao_ya-medium", "en": "en/en_US/lessac/medium/en_US-lessac-medium",
           "length": 0.9, "noise": 0.8, "noise_w": 1.0, "pitch": 1.05},
    GUEST: {"zh": "zh/zh_CN/chaowen/medium/zh_CN-chaowen-medium", "en": "en/en_US/ryan/medium/en_US-ryan-medium",
            "length": 0.9, "noise": 0.667, "noise_w": 0.8, "pitch": 1.0},
}
LATIN = re.compile(r"[A-Za-z][A-Za-z0-9&'.\- ]*[A-Za-z0-9.]|[A-Za-z]")
DIGITS = "零一二三四五六七八九"


def voice_dir() -> Path:
    return Path(os.environ.get("STOCK_SCREENER_VOICES") or Path.home() / ".cache/stock-screener/voices")


def available() -> str | None:
    """None when narration can run, else the reason it cannot."""
    try:
        import piper_tts  # noqa: F401
        import sentence_stream  # noqa: F401
        import unicode_rbnf  # noqa: F401
    except ImportError as exc:
        return f"缺少語音合成套件({exc.name});請執行 pip install \"piper-tts[zh]\""
    return None


def _fetch(rel: str, d: Path) -> Path:
    model = d / (rel.rsplit("/", 1)[1] + ".onnx")
    for f, url in ((model, HF + rel + ".onnx"), (model.with_name(model.name + ".json"), HF + rel + ".onnx.json")):
        if f.exists():
            continue
        d.mkdir(parents=True, exist_ok=True)
        log.info("下載語音模型 %s", f.name)
        tmp = f.with_name(f.name + ".part")
        with urllib.request.urlopen(url, timeout=120) as r, open(tmp, "wb") as out:
            while chunk := r.read(1 << 20):
                out.write(chunk)
        tmp.replace(f)
    return model


class Narrator:
    """``say(text, speaker)`` returns mono float32 audio at ``RATE`` Hz."""

    def __init__(self, d: Path | None = None):
        from piper_tts import PiperVoice, SynthesisConfig

        d = d or voice_dir()
        self.voices, self.cfg = {}, {}
        for who, sp in SPEAKERS.items():
            self.cfg[who] = SynthesisConfig(length_scale=sp["length"], noise_scale=sp["noise"],
                                            noise_w_scale=sp["noise_w"], normalize_audio=False)
            for lang in ("zh", "en"):
                v = PiperVoice.load(_fetch(sp[lang], d), download_dir=d)
                if v.config.sample_rate != RATE:
                    raise ValueError(f"語音取樣率 {v.config.sample_rate} ≠ {RATE}")
                self.voices[who, lang] = v

    def _synth(self, who: str, lang: str, text: str) -> np.ndarray:
        parts = [c.audio_float_array for c in self.voices[who, lang].synthesize(text, self.cfg[who])]
        return np.concatenate(parts) if parts else np.zeros(0, np.float32)

    def say(self, text: str, who: str = HOST) -> np.ndarray:
        out, pos = [], 0
        for m in LATIN.finditer(text):
            if text[pos:m.start()].strip(" ,、,"):
                out.append(self._synth(who, "zh", text[pos:m.start()]))
            out.append(self._synth(who, "en", m.group(0)))
            pos = m.end()
        if text[pos:].strip(" ,、,。!?"):
            out.append(self._synth(who, "zh", text[pos:]))
        audio = np.concatenate(out) if out else np.zeros(0, np.float32)
        shift = SPEAKERS[who]["pitch"]
        if shift != 1.0 and audio.size > 1:             # 重取樣:音高升高、語速同步加快
            audio = np.interp(np.arange(0, len(audio) - 1, shift), np.arange(len(audio)), audio)
        peak = float(np.abs(audio).max()) if audio.size else 0.0
        return (audio * (0.8 / peak) if peak > 0 else audio).astype(np.float32)


# ------------------------------------------------------------------ script
# 每頁是一段對話:[(說話者, 台詞), ...]。阿哲提問,小雅回答。

def _n(v, d: int = 1) -> str:
    """Number for speech: no thousands separators, trailing zeros dropped."""
    s = f"{float(v):.{d}f}"
    return s.rstrip("0").rstrip(".") if "." in s else s


def code(sym: str) -> str:
    """2330.TW → 二三三零 (Taiwan codes are read digit by digit)."""
    return "".join(DIGITS[int(c)] if c.isdigit() else c for c in sym.split(".")[0])


def change(v) -> str:
    if v is None:
        return ""
    return f"{'上漲' if v >= 0 else '下跌'}百分之{_n(abs(v) * 100)}"


def say_date(date: str) -> str:
    try:
        _, mo, dd = date.split("-")
        return f"{int(mo)}月{int(dd)}日"
    except ValueError:
        return date


def money(v, unit: str) -> str:
    return f"{_n(v, 2 if v < 100 else 1 if v < 1000 else 0)}{unit}"


ASK_NEXT = ["第{n}名是哪一檔?", "那第{n}名呢?", "接下來,第{n}名是?", "第{n}名又是誰?"]
ASK_BUY = ["現在可以買嗎?", "那進場點位怎麼看?", "要怎麼操作?", "現在價位適合進場嗎?"]


def title_script(m: dict, date: str) -> list[tuple[str, str]]:
    w = m.get("weights") or {}
    names = {"technical": "技術", "fundamental": "財務", "chip": "籌碼"}
    mix = "、".join(f"{names[k]}百分之{_n(v * 100, 0)}" for k, v in w.items() if v > 0 and k in names)
    lines = [(GUEST, f"{HOST},{say_date(date)}的{m['name']}績優股出爐了嗎?"),
             (HOST, f"出爐囉!這次一共精選出{len(m['picks'])}檔!")]
    if mix:
        lines += [(GUEST, "分數是怎麼算的?"), (HOST, f"綜合分數由{mix}組成,而且要先通過必要條件才能入選。")]
    r = m.get("benchmark_ret_3m")
    if r is not None:
        tail = "這時候更要挑體質好的公司!" if r < 0 else "趨勢不錯,但還是要挑體質好的公司!"
        lines += [(GUEST, "大盤最近表現如何?"), (HOST, f"大盤近三個月{change(r)},{tail}")]
    return lines


def pick_script(m: dict, r: dict, i: int, status: dict) -> list[tuple[str, str]]:
    tw = m.get("key") == "tw"
    unit = "元" if tw else "美元"
    first = f"是{r['name']}"
    first += f",代號{code(r['symbol'])}" if tw else ""
    ind = r.get("industry") or r.get("sector")
    if ind and tw:
        first += f",屬於{ind}"
    lvl = (r.get("diagnosis") or {}).get("level")
    first += f"!綜合分數{_n(r['score'])}分" + (f",是{lvl}。" if lvl else "。")
    lines = [(GUEST, ASK_NEXT[i % len(ASK_NEXT)].format(n=i + 1)), (HOST, first)]
    L = r.get("levels") or {}
    if L.get("entry_low") is not None and L.get("entry_high") is not None:
        label = status.get(L.get("status"), ("", ""))[0].replace("(", ",").replace(")", "")
        ans = f"{label}。" if label else ""
        ans += f"進場區間在{money(L['entry_low'], unit)}到{money(L['entry_high'], unit)}"
        ans += f",跌破{money(L['stop'], unit)}就停損。" if L.get("stop") is not None else "。"
        nw = r.get("news")
        if nw and nw.get("label"):
            ans += f"另外,近期消息面{nw['label']}。"
        lines += [(GUEST, ASK_BUY[i % len(ASK_BUY)]), (HOST, ans)]
    return lines


def outro_script(m: dict) -> list[tuple[str, str]]:
    return [(GUEST, f"今天{len(m['picks'])}檔都介紹完了,哪裡可以看更完整的資料?"),
            (HOST, "完整排名、進出場點位和個股診斷,都在我們的網站上喔!"),
            (GUEST, "最後提醒大家?"),
            (HOST, "本影片僅供研究參考,不構成投資建議,我們下次見!")]


def as_text(lines: list[tuple[str, str]]) -> str:
    return "\n".join(f"{who}:{text}" for who, text in lines)
