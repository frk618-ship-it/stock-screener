"""精選股影片的中文旁白:用 Piper 離線語音合成(不需要任何 API 金鑰)。

中文用 zh_CN-chaowen(男聲),英文公司名稱改用音色相近的 en_US-ryan,兩段接起來。
語音模型第一次使用時從 Hugging Face 下載到 ``~/.cache/stock-screener/voices``
(可用環境變數 ``STOCK_SCREENER_VOICES`` 改位置),之後重複使用。

需要:``pip install "piper-tts[zh]"``。缺少時影片照樣產生,只是沒有旁白。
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
VOICES = {"zh": "zh/zh_CN/chaowen/medium/zh_CN-chaowen-medium", "en": "en/en_US/ryan/medium/en_US-ryan-medium"}
RATE = 22050
LATIN = re.compile(r"[A-Za-z][A-Za-z0-9&'.\- ]*[A-Za-z0-9.]|[A-Za-z]")
DIGITS = "零一二三四五六七八九"


def voice_dir() -> Path:
    return Path(os.environ.get("STOCK_SCREENER_VOICES") or Path.home() / ".cache/stock-screener/voices")


def available() -> str | None:
    """None when narration can run, else the reason it cannot."""
    try:
        import piper  # noqa: F401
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
    """``say(text)`` returns mono float32 audio at ``RATE`` Hz."""

    def __init__(self, d: Path | None = None):
        from piper import PiperVoice, SynthesisConfig

        d = d or voice_dir()
        self.voices = {k: PiperVoice.load(_fetch(rel, d), download_dir=d) for k, rel in VOICES.items()}
        self.cfg = SynthesisConfig(length_scale=0.9, normalize_audio=False)
        for v in self.voices.values():
            if v.config.sample_rate != RATE:
                raise ValueError(f"語音取樣率 {v.config.sample_rate} ≠ {RATE}")

    def _synth(self, lang: str, text: str) -> np.ndarray:
        parts = [c.audio_float_array for c in self.voices[lang].synthesize(text, self.cfg)]
        return np.concatenate(parts) if parts else np.zeros(0, np.float32)

    def say(self, text: str) -> np.ndarray:
        out, pos = [], 0
        for m in LATIN.finditer(text):
            if text[pos:m.start()].strip(" ,、,"):
                out.append(self._synth("zh", text[pos:m.start()]))
            out.append(self._synth("en", m.group(0)))
            pos = m.end()
        if text[pos:].strip(" ,、,。"):
            out.append(self._synth("zh", text[pos:]))
        audio = np.concatenate(out) if out else np.zeros(0, np.float32)
        peak = float(np.abs(audio).max()) if audio.size else 0.0
        return (audio * (0.8 / peak) if peak > 0 else audio).astype(np.float32)


# ------------------------------------------------------------------ script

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


def title_script(m: dict, date: str) -> str:
    w = m.get("weights") or {}
    names = {"technical": "技術", "fundamental": "財務", "chip": "籌碼"}
    mix = "、".join(f"{names[k]}百分之{_n(v * 100, 0)}" for k, v in w.items() if v > 0 and k in names)
    s = f"{m['name']}績優選股,{say_date(date)}。今天精選前{len(m['picks'])}名。"
    if mix:
        s += f"綜合分數由{mix}組成。"
    r = m.get("benchmark_ret_3m")
    if r is not None:
        s += f"大盤近三個月{change(r)}。"
    return s


def pick_script(m: dict, r: dict, i: int, status: dict) -> str:
    tw = m.get("key") == "tw"
    unit = "元" if tw else "美元"
    s = f"第{i + 1}名,{r['name']}"
    s += f",代號{code(r['symbol'])}。" if tw else "。"
    ind = r.get("industry") or r.get("sector")
    if ind and tw:
        s += f"{ind}。"
    s += f"綜合分數{_n(r['score'])}分"
    lvl = (r.get("diagnosis") or {}).get("level")
    s += f",{lvl}。" if lvl else "。"
    L = r.get("levels") or {}
    if L.get("entry_low") is not None and L.get("entry_high") is not None:
        label = status.get(L.get("status"), ("", ""))[0].replace("(", ",").replace(")", "")
        if label:
            s += f"{label}。"
        s += f"進場區間{money(L['entry_low'], unit)}到{money(L['entry_high'], unit)}"
        if L.get("stop") is not None:
            s += f",停損{money(L['stop'], unit)}"
        s += "。"
    nw = r.get("news")
    if nw and nw.get("label"):
        s += f"消息面{nw['label']}。"
    return s


def outro_script(m: dict) -> str:
    return (f"以上是今天的{len(m['picks'])}檔精選。完整排名、進出場點位與個股診斷,請上網站查看。"
            "本影片僅供研究參考,不構成投資建議。")
