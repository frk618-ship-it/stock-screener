"""精選股影片的旁白:兩人一問一答,用 Kokoro(v1.1 中英多語)離線語音合成,不需要任何 API 金鑰。

- 小雅(女聲,主講):Kokoro 說話者 20。
- 阿哲(男聲,提問):Kokoro 說話者 58。

模型(約 360 MB)第一次使用時從 sherpa-onnx 的 GitHub release 下載並解壓到 ``~/.cache/stock-screener/voices``
(可用環境變數 ``STOCK_SCREENER_VOICES`` 改位置),之後重複使用。模型的中文詞典是簡體,
所以台詞先轉成簡體再合成(字幕與文字稿仍是繁體)。詞典查不到的英文字(多是公司名稱)用 espeak-ng
補上發音;沒有 espeak-ng 時改成逐字母唸。
需要:``pip install sherpa-onnx opencc-python-reimplemented``;缺少時影片照樣產生,只是沒有旁白。
"""

from __future__ import annotations

import logging
import os
import re
import tarfile
import urllib.request
from pathlib import Path

import numpy as np

log = logging.getLogger(__name__)

MODEL = "kokoro-multi-lang-v1_1"
URL = f"https://github.com/k2-fsa/sherpa-onnx/releases/download/tts-models/{MODEL}.tar.bz2"
RATE = 24000
SPEED = 1.1
HOST, GUEST = "小雅", "阿哲"          # 主講(女)、提問(男)
SPEAKERS = {HOST: 20, GUEST: 58}      # Kokoro v1.1 說話者編號(試聽後選定的第一組)
WORD = re.compile(r"[A-Za-z][A-Za-z']*")
DIGITS = "零一二三四五六七八九"


def voice_dir() -> Path:
    return Path(os.environ.get("STOCK_SCREENER_VOICES") or Path.home() / ".cache/stock-screener/voices")


def available() -> str | None:
    """None when narration can run, else the reason it cannot."""
    try:
        import opencc  # noqa: F401
        import sherpa_onnx  # noqa: F401
    except ImportError as exc:
        return f"缺少語音合成套件({exc.name});請執行 pip install sherpa-onnx opencc-python-reimplemented"
    return None


def fetch_model(d: Path) -> Path:
    """Downloads and unpacks the Kokoro model once; returns its directory."""
    m = d / MODEL
    if (m / "model.onnx").exists():
        return m
    d.mkdir(parents=True, exist_ok=True)
    tmp = d / f"{MODEL}.tar.bz2.part"
    log.info("下載語音模型 %s", URL)
    with urllib.request.urlopen(URL, timeout=300) as r, open(tmp, "wb") as out:
        while chunk := r.read(1 << 20):
            out.write(chunk)
    with tarfile.open(tmp, "r:bz2") as tar:
        tar.extractall(d, filter="data")
    tmp.unlink()
    return m


# espeak-ng 的 IPA → Kokoro 詞典的寫法(雙母音與塞擦音各用一個符號)
ESPEAK = [("tʃ", "ʧ"), ("dʒ", "ʤ"), ("eɪ", "A"), ("aɪ", "I"), ("oʊ", "O"), ("əʊ", "O"), ("aʊ", "W"), ("ɔɪ", "Y"),
          ("ɚ", "əɹ"), ("ɝ", "ɜɹ"), ("ː", ""), ("r", "ɹ"), ("ɐ", "ə"), ("ᵻ", "ɪ"), ("ɬ", "l")]


def espeak_ipa(word: str) -> str | None:
    """English pronunciation from espeak-ng (None when it is not installed)."""
    import shutil
    import subprocess

    if not shutil.which("espeak-ng"):
        return None
    out = subprocess.run(["espeak-ng", "-q", "--ipa", "-v", "en-us", word], capture_output=True, text=True,
                         timeout=30).stdout
    return out.strip() or None


class Narrator:
    """``say(text, speaker)`` returns mono float32 audio at ``RATE`` Hz."""

    def __init__(self, d: Path | None = None):
        import tempfile

        from opencc import OpenCC

        self.dir = fetch_model(d or voice_dir())
        self.t2s = OpenCC("t2s").convert
        with open(self.dir / "lexicon-us-en.txt", encoding="utf-8") as fh:
            self.en = {line.split(" ", 1)[0] for line in fh}
        with open(self.dir / "tokens.txt", encoding="utf-8") as fh:
            self.tokens = {line.rstrip("\n").rsplit(" ", 1)[0] for line in fh}
        self.extra: dict[str, str] = {}          # 詞典沒有、由 espeak-ng 補上的英文字
        self.extra_file = Path(tempfile.mkdtemp(prefix="kokoro-")) / "lexicon-extra.txt"
        self._load()

    def _load(self) -> None:
        import sherpa_onnx

        f = lambda name: str(self.dir / name)  # noqa: E731
        lex = [f("lexicon-us-en.txt"), f("lexicon-zh.txt")]
        if self.extra:
            self.extra_file.write_text("".join(f"{w} {p}\n" for w, p in self.extra.items()), encoding="utf-8")
            lex.insert(0, str(self.extra_file))
        cfg = sherpa_onnx.OfflineTtsConfig(
            model=sherpa_onnx.OfflineTtsModelConfig(
                kokoro=sherpa_onnx.OfflineTtsKokoroModelConfig(
                    model=f("model.onnx"), voices=f("voices.bin"), tokens=f("tokens.txt"),
                    data_dir=f("espeak-ng-data"), dict_dir=f("dict"), lexicon=",".join(lex)),
                num_threads=min(4, os.cpu_count() or 1)),
            rule_fsts=f"{f('date-zh.fst')},{f('phone-zh.fst')},{f('number-zh.fst')}")
        self.tts = sherpa_onnx.OfflineTts(cfg)
        if self.tts.sample_rate != RATE:
            raise ValueError(f"語音取樣率 {self.tts.sample_rate} ≠ {RATE}")

    def phones(self, ipa: str) -> str:
        for a, b in ESPEAK:
            ipa = ipa.replace(a, b)
        return " ".join(c for c in ipa if c in self.tokens and not c.isspace())

    def learn(self, text: str) -> None:
        """Adds espeak-ng pronunciations for English words the lexicon lacks, then reloads the model once."""
        new = {}
        for w in {m.group(0).lower() for m in WORD.finditer(text)}:
            if w in self.en or w in self.extra or len(w) < 2:
                continue
            ipa = espeak_ipa(w)
            if ipa and (p := self.phones(ipa)):
                new[w] = p
        if new:
            self.extra.update(new)
            self.en.update(new)
            self._load()

    def english(self, text: str) -> str:
        """Lower-cases English words the lexicon knows; unknown ones are spelled out letter by letter."""
        def fix(mt: re.Match) -> str:
            w = mt.group(0).lower()
            if w in self.en:
                return w
            return " ".join(c for c in w if c.isalpha())
        return WORD.sub(fix, text.replace("&", " and "))

    def say(self, text: str, who: str = HOST) -> np.ndarray:
        text = self.t2s(text).replace("&", " and ")
        self.learn(text)
        a = self.tts.generate(self.english(text), sid=SPEAKERS[who], speed=SPEED)
        audio = np.asarray(a.samples, np.float32)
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
