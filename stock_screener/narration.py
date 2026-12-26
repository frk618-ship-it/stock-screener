"""精選股影片的旁白:兩人一問一答,用台灣口音的離線語音模型合成,不需要任何 API 金鑰。

- 中文:聯發科 Breeze2-VITS(由 BreezyVoice 蒸餾的繁體中文模型,台灣口音),小雅(主講,女生)用它的原聲。
- 讀音:g2pW 依上下文判斷破音字,採台灣讀法(例如「長榮」的長唸 ㄔㄤˊ、「綜合」的綜唸 ㄗㄨㄥˋ),
  轉成注音後直接餵給模型;數字先轉成國字讀法(249.5 → 兩百四十九點五)。
- 英文公司名稱:Breeze2 不會唸英文,改用 Kokoro v1.1 的英文聲音,詞典沒有的字由 espeak-ng 補發音。
- 小凱的真人聲音:小凱的台詞都是固定句子(``guest_lines()``),由 ``guest_voice.py`` 用 CosyVoice 3 複製一段
  真人錄音(經本人同意)的音色預先產生,存在 ``voices/guest/``。原始錄音不放進 repo,只有產生好的台詞片段
  (與公開影片裡聽到的聲音相同)。小凱是男生,找得到對應片段就用真人聲音,找不到(例如台詞改了)時改用 Breeze2,由 ffmpeg 的 rubberband
  把音高降低。

模型第一次使用時下載到 ``~/.cache/stock-screener/voices``(可用環境變數 ``STOCK_SCREENER_VOICES`` 改位置):
Breeze2 約 120 MB、g2pW 約 150 MB(Hugging Face),Kokoro 約 360 MB(sherpa-onnx 的 GitHub release)。
需要:``pip install "piper-tts[zh]" sherpa-onnx``(g2pW 與 onnxruntime 隨 piper-tts 安裝)。缺少時影片照樣產生,只是沒有旁白。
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

KOKORO = "kokoro-multi-lang-v1_1"
URL = f"https://github.com/k2-fsa/sherpa-onnx/releases/download/tts-models/{KOKORO}.tar.bz2"
BREEZE = "https://huggingface.co/MediaTek-Research/Breeze2-VITS-onnx/resolve/main/"
G2PW = "https://huggingface.co/datasets/rhasspy/piper-checkpoints/resolve/main/zh/zh_CN/_resources/g2pw.tar.gz"
MODEL = "breeze2-vits+g2pw+kokoro-en"
RATE = 22050                          # Breeze2 的取樣率
KOKORO_RATE = 24000
EN_SID = 0                            # Kokoro v1.1 的英文女聲
HOST, GUEST = "小雅", "小凱"          # 主講(女聲)、提問(男聲)
SPEAKERS = {HOST: {"speed": 1.05, "pitch": 1.0}, GUEST: {"speed": 1.15, "pitch": 0.8}}   # 小凱缺片段時才用 Breeze2(降音高)
SPEED = 1.0
NOISE = (0.33, 0.5)                   # VITS 的隨機程度;預設 0.667 / 0.8 偶爾會把字唸糊,調低較穩定
WORD = re.compile(r"[A-Za-z][A-Za-z']*")
LATIN = re.compile(r"[A-Za-z][A-Za-z0-9&'.\- ]*[A-Za-z0-9.]|[A-Za-z]")
DIGITS = "零一二三四五六七八九"


def guest_dir() -> Path:
    return Path(os.environ.get("GUEST_VOICE_DIR") or Path(__file__).with_name("voices") / "guest")


def clip_name(text: str) -> str:
    """File name of the pre-made clip of one line: changes with the words, so an edited line falls back to Breeze2."""
    import hashlib

    return hashlib.sha1(text.encode()).hexdigest()[:16] + ".wav"


def read_clip(path: Path) -> np.ndarray:
    import wave

    with wave.open(str(path)) as w:
        rate, a = w.getframerate(), np.frombuffer(w.readframes(w.getnframes()), "<i2").astype(np.float32) / 32767
    if rate != RATE and a.size:
        n = int(len(a) * RATE / rate)
        a = np.interp(np.linspace(0, len(a) - 1, n), np.arange(len(a)), a).astype(np.float32)
    return a


def voice_dir() -> Path:
    return Path(os.environ.get("STOCK_SCREENER_VOICES") or Path.home() / ".cache/stock-screener/voices")


def available() -> str | None:
    """None when narration can run, else the reason it cannot."""
    import shutil

    try:
        import onnxruntime  # noqa: F401
        import piper_tts.g2pw_onnx  # noqa: F401
        import sherpa_onnx  # noqa: F401
        import transformers  # noqa: F401
    except ImportError as exc:
        return f"缺少語音合成套件({exc.name});請執行 pip install \"piper-tts[zh]\" sherpa-onnx"
    if not shutil.which("ffmpeg"):
        return "找不到 ffmpeg(小凱的聲音需要)"
    return None


def _download(url: str, dest: Path) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(dest.name + ".part")
    log.info("下載語音模型 %s", url)
    with urllib.request.urlopen(url, timeout=300) as r, open(tmp, "wb") as out:
        while chunk := r.read(1 << 20):
            out.write(chunk)
    tmp.replace(dest)


def fetch_breeze(d: Path) -> Path:
    m = d / "breeze2-vits"
    for f in ("breeze2-vits.onnx", "tokens.txt"):
        if not (m / f).exists():
            _download(BREEZE + f, m / f)
    return m


def fetch_g2pw(d: Path) -> Path:
    m = d / "g2pW"
    if not (m / "g2pw.onnx").exists():
        tgz = d / "g2pw.tar.gz"
        _download(G2PW, tgz)
        with tarfile.open(tgz, "r:gz") as tar:
            tar.extractall(m, filter="data")
        tgz.unlink()
    return m


def fetch_model(d: Path) -> Path:
    """Downloads and unpacks the Kokoro model once; returns its directory."""
    m = d / KOKORO
    if (m / "model.onnx").exists():
        return m
    d.mkdir(parents=True, exist_ok=True)
    tmp = d / f"{KOKORO}.tar.bz2.part"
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


class Kokoro:
    """English only here: ``say(text)`` returns mono float32 audio at ``KOKORO_RATE`` Hz (company names)."""

    def __init__(self, d: Path | None = None):
        import tempfile

        self.dir = fetch_model(d or voice_dir())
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

    def say(self, text: str) -> np.ndarray:
        text = text.replace("&", " and ")
        self.learn(text)
        a = self.tts.generate(self.english(text), sid=EN_SID, speed=1.0)
        return np.asarray(a.samples, np.float32)



# ------------------------------------------------------------------ Taiwanese Mandarin

TONE = {"1": "ˉ", "2": "ˊ", "3": "ˇ", "4": "ˋ", "5": "˙"}
PUNCT = {",": "，", ".": "。", "!": "！", "?": "？", "、": "，", ";": "，", ":": "，", "；": "，", "：": "，"}
ZH_DIGITS = "零一二三四五六七八九"
NUMBER = re.compile(r"\d+(?:\.\d+)?")


def zh_int(n: int) -> str:
    """Integer in Chinese words as people say it: 249 → 兩百四十九, 12 → 十二, 1050 → 一千零五十."""
    if n == 0:
        return "零"
    if n >= 100_000_000:
        hi, lo = divmod(n, 100_000_000)
        return ("兩" if hi == 2 else zh_int(hi)) + "億" + (("零" if lo < 10_000_000 else "") + zh_int(lo) if lo else "")
    if n >= 10_000:
        hi, lo = divmod(n, 10_000)
        return ("兩" if hi == 2 else zh_int(hi)) + "萬" + (("零" if lo < 1000 else "") + zh_int(lo) if lo else "")
    out, zero = "", False
    for unit, v in ((1000, "千"), (100, "百"), (10, "十"), (1, "")):
        dgt, n = divmod(n, unit)
        if dgt:
            if zero:
                out += "零"
            word = "兩" if dgt == 2 and unit >= 100 else ZH_DIGITS[dgt]
            out += ("" if unit == 10 and dgt == 1 and not out else word) + v
            zero = False
        elif out:
            zero = True
    return out


def zh_number(s: str) -> str:
    """'249.5' → 兩百四十九點五 (decimals read digit by digit)."""
    whole, _, frac = s.partition(".")
    return zh_int(int(whole)) + ("點" + "".join(ZH_DIGITS[int(c)] for c in frac) if frac else "")


class Breeze:
    """Breeze2-VITS fed with g2pW bopomofo: ``say(text, speed)`` → float32 audio at ``RATE`` Hz."""

    def __init__(self, d: Path):
        import onnxruntime as ort
        from piper_tts.g2pw_onnx import G2PWOnnxConverter

        m = fetch_breeze(d)
        self.g2p = G2PWOnnxConverter(model_dir=fetch_g2pw(d), style="bopomofo", enable_non_tradional_chinese=True)
        self.tok = {}
        with open(m / "tokens.txt", encoding="utf-8") as fh:
            for line in fh:
                sym, i = line.rstrip("\n").rsplit(" ", 1)
                self.tok[sym] = int(i)
        opts = ort.SessionOptions()
        opts.intra_op_num_threads = min(4, os.cpu_count() or 1)
        self.sess = ort.InferenceSession(str(m / "breeze2-vits.onnx"), opts, providers=["CPUExecutionProvider"])

    def ids(self, text: str) -> list[int]:
        text = NUMBER.sub(lambda mt: zh_number(mt.group(0)), text)
        seq = []
        for ch, b in zip(text, self.g2p(text)[0]):
            if b and b[-1] in TONE and all(c in self.tok for c in b[:-1]):
                seq += [self.tok[c] for c in b[:-1]] + [self.tok[TONE[b[-1]]]]
            elif (p := PUNCT.get(ch, ch)) in self.tok and p.strip():
                seq.append(self.tok[p])
        out = [0]                                   # 模型訓練時 token 之間插空白(add_blank)
        for i in seq:
            out += [i, 0]
        return out

    def say(self, text: str, speed: float = 1.0) -> np.ndarray:
        x = np.array([self.ids(text)], np.int64)
        if x.shape[1] < 3:
            return np.zeros(0, np.float32)
        y = self.sess.run(None, {"x": x, "x_length": np.array([x.shape[1]], np.int64),
                                 "noise_scale": np.array([NOISE[0]], np.float32),
                                 "length_scale": np.array([1 / speed], np.float32),
                                 "noise_scale_w": np.array([NOISE[1]], np.float32), "sid": np.array([0], np.int64)})[0]
        return np.asarray(y, np.float32).reshape(-1)


def pitch(audio: np.ndarray, factor: float) -> np.ndarray:
    """Lowers or raises the voice without changing its length (ffmpeg's rubberband filter)."""
    import subprocess

    if factor == 1.0 or not audio.size:
        return audio
    pcm = (np.clip(audio, -1, 1) * 32767).astype("<i2").tobytes()
    r = subprocess.run(["ffmpeg", "-loglevel", "error", "-f", "s16le", "-ar", str(RATE), "-ac", "1", "-i", "-",
                        "-af", f"rubberband=pitch={factor}", "-f", "s16le", "-"], input=pcm, capture_output=True)
    if r.returncode != 0 or not r.stdout:
        log.warning("無法調整音高(ffmpeg 沒有 rubberband?),小凱改用原聲")
        return audio
    return np.frombuffer(r.stdout, "<i2").astype(np.float32) / 32767


class Narrator:
    """``say(text, speaker)`` returns mono float32 audio at ``RATE`` Hz."""

    def __init__(self, d: Path | None = None):
        d = d or voice_dir()
        self.zh = Breeze(d)
        try:
            self.en = Kokoro(d)
        except Exception as exc:                    # 英文聲音不是必要:缺少時英文名稱略過不唸
            log.warning("英文語音無法使用:%s", exc)
            self.en = None
        g = guest_dir()
        self.clips = {p.name: p for p in g.glob("*.wav")} if g.is_dir() else {}
        if self.clips:
            log.info("小凱使用真人聲音片段:%d 句", len(self.clips))

    def signature(self) -> list:
        """What the voices depend on, for the video cache: the guest clips that exist."""
        return sorted((k, p.stat().st_size) for k, p in self.clips.items())

    def _english(self, text: str) -> np.ndarray:
        if self.en is None:
            return np.zeros(0, np.float32)
        a = self.en.say(text)
        if not a.size:
            return a
        n = int(len(a) * RATE / KOKORO_RATE)
        a = np.interp(np.linspace(0, len(a) - 1, n), np.arange(len(a)), a).astype(np.float32)
        peak = float(np.abs(a).max()) or 1.0
        return a * (0.7 / peak)

    def say(self, text: str, who: str = HOST) -> np.ndarray:
        sp = SPEAKERS[who]
        clip = self.clips.get(clip_name(text)) if who == GUEST else None
        if clip is not None:
            audio = read_clip(clip)
            peak = float(np.abs(audio).max()) if audio.size else 0.0
            return (audio * (0.8 / peak) if peak > 0 else audio).astype(np.float32)
        out, pos = [], 0
        for mt in LATIN.finditer(text):
            if text[pos:mt.start()].strip(" ,、,"):
                out.append(self.zh.say(text[pos:mt.start()], sp["speed"]))
            out.append(self._english(mt.group(0)))
            pos = mt.end()
        if text[pos:].strip(" ,、,。!?"):
            out.append(self.zh.say(text[pos:], sp["speed"]))
        audio = np.concatenate([a for a in out if a.size]) if any(a.size for a in out) else np.zeros(0, np.float32)
        audio = pitch(audio, sp["pitch"])
        peak = float(np.abs(audio).max()) if audio.size else 0.0
        return (audio * (0.8 / peak) if peak > 0 else audio).astype(np.float32)


# ------------------------------------------------------------------ script
# 每頁是一段對話:[(說話者, 台詞), ...]。小凱提問,小雅回答。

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


SPOKEN = {"趨勢偏弱": "目前走勢偏弱"}   # 唸起來較清楚的說法(畫面標籤不變)
ASK_NEXT = ["第{n}名是哪一檔?", "那第{n}名呢?", "接下來,第{n}名是?", "第{n}名又是誰?"]
ASK_BUY = ["現在可以買嗎?", "那進場點位怎麼看?", "要怎麼操作?", "現在價位適合進場嗎?"]


def title_script(m: dict, date: str) -> list[tuple[str, str]]:
    w = m.get("weights") or {}
    names = {"technical": "技術", "fundamental": "財務", "chip": "籌碼"}
    mix = "、".join(f"{names[k]}百分之{_n(v * 100, 0)}" for k, v in w.items() if v > 0 and k in names)
    lines = [(GUEST, f"{HOST},今天的{m['name']}績優股出爐了嗎?"),          # 小凱只說固定句子(預先錄好)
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
        label = SPOKEN.get(label, label)
        ans = f"{label}。" if label else ""
        ans += f"進場區間在{money(L['entry_low'], unit)}到{money(L['entry_high'], unit)}"
        ans += f",跌破{money(L['stop'], unit)}就停損。" if L.get("stop") is not None else "。"
        nw = r.get("news")
        if nw and nw.get("label"):
            ans += f"另外,近期消息面{nw['label']}。"
        lines += [(GUEST, ASK_BUY[i % len(ASK_BUY)]), (HOST, ans)]
    return lines


def outro_script(m: dict) -> list[tuple[str, str]]:
    return [(GUEST, "今天的精選都介紹完了,哪裡可以看更完整的資料?"),
            (HOST, "完整排名、進出場點位和個股診斷,都在我們的網站上喔!"),
            (GUEST, "最後提醒大家?"),
            (HOST, "本影片僅供研究參考,不構成投資建議,我們下次見!")]


def guest_lines(markets=("台股", "美股"), picks: int = 20) -> list[str]:
    """Every line 小凱 can say, for pre-making his clips: the scripts with any data give only these."""
    out: dict[str, None] = {}
    for name in markets:
        m = {"name": name, "picks": [""] * picks, "weights": {"technical": 1.0}, "benchmark_ret_3m": 0.0}
        for who, text in title_script(m, "") + outro_script(m):
            if who == GUEST:
                out[text] = None
    for i in range(picks):
        out[ASK_NEXT[i % len(ASK_NEXT)].format(n=i + 1)] = None
        out[ASK_BUY[i % len(ASK_BUY)]] = None
    return list(out)


def as_text(lines: list[tuple[str, str]]) -> str:
    return "\n".join(f"{who}:{text}" for who, text in lines)
