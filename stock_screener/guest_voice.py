"""預先產生小晴的台詞片段:用 CosyVoice 3 複製一段真人錄音的音色(零樣本聲音複製)。

小晴的台詞都是固定句子(``narration.guest_lines()``),所以只要產生一次,存進 ``stock_screener/voices/guest/``
給每天的影片拼接,每天建置不必跑這個 7 GB 的模型。改了小晴的台詞時在本機重跑一次(只會補做新的句子)。
參考錄音不要放進 repo:任何人拿到都能複製這個聲音;repo 裡只有產生好的台詞片段。

用法(需要 CosyVoice 的程式碼與 Fun-CosyVoice3-0.5B 模型,以及 torch / torchaudio)::

    python -m stock_screener.guest_voice --cosyvoice CosyVoice --model Fun-CosyVoice3-0.5B \\
        --ref ref.wav --text "錄音的逐字稿"
"""

from __future__ import annotations

import argparse
import logging
import subprocess
import sys
import time
from pathlib import Path

import numpy as np

from . import narration as nar

log = logging.getLogger(__name__)

SPEED = 1.1        # CosyVoice 本身的語速:再快,短句容易含糊
TEMPO = 1.36       # 再由 ffmpeg 加快(不變音高):錄音本身講得慢,合起來約是原本語速的 1.5 倍


def tempo(audio: np.ndarray, rate: int, factor: float) -> np.ndarray:
    if factor == 1.0 or not audio.size:
        return audio
    pcm = (np.clip(audio, -1, 1) * 32767).astype("<i2").tobytes()
    r = subprocess.run(["ffmpeg", "-loglevel", "error", "-f", "s16le", "-ar", str(rate), "-ac", "1", "-i", "-",
                        "-af", f"atempo={factor}", "-f", "s16le", "-"], input=pcm, capture_output=True, check=True)
    return np.frombuffer(r.stdout, "<i2").astype(np.float32) / 32767


def trim(audio: np.ndarray, rate: int, floor: float = 0.02, pad: float = 0.05) -> np.ndarray:
    """Cuts the silence before and after the words, keeping ``pad`` seconds."""
    loud = np.flatnonzero(np.abs(audio) > floor * (np.abs(audio).max() or 1))
    if not loud.size:
        return audio
    p = int(pad * rate)
    return audio[max(0, loud[0] - p):loud[-1] + p]


def spoken(text: str) -> str:
    """Numbers in the reading that the scripts use (第10名 → 第十名)."""
    return nar.NUMBER.sub(lambda mt: nar.zh_number(mt.group(0)), text)


def write(path: Path, audio: np.ndarray, rate: int):
    import wave

    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes((np.clip(audio, -1, 1) * 32767).astype("<i2").tobytes())


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--cosyvoice", required=True, help="CosyVoice 程式碼的資料夾(github.com/FunAudioLLM/CosyVoice)")
    ap.add_argument("--model", required=True, help="Fun-CosyVoice3-0.5B 模型資料夾")
    ap.add_argument("--ref", required=True, help="參考錄音(10 到 30 秒,16 kHz 以上)")
    ap.add_argument("--text", required=True, help="參考錄音的逐字稿")
    ap.add_argument("-o", "--out", type=Path, default=nar.guest_dir())
    ap.add_argument("--speed", type=float, default=SPEED)
    ap.add_argument("--tempo", type=float, default=TEMPO)
    ap.add_argument("--force", action="store_true", help="已經有的片段也重做")
    ap.add_argument("--seed", type=int, default=1, help="唸得不好的句子刪掉後換一個 seed 重做")
    a = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(message)s")

    root = Path(a.cosyvoice).resolve()
    sys.path[:0] = [str(root), str(root / "third_party" / "Matcha-TTS")]
    import torch
    import torchaudio
    from cosyvoice.cli.cosyvoice import AutoModel

    cv = AutoModel(model_dir=str(Path(a.model).resolve()))
    prompt = "You are a helpful assistant.<|endofprompt|>" + a.text
    a.out.mkdir(parents=True, exist_ok=True)
    lines = nar.guest_lines()
    keep = {nar.clip_name(t) for t in lines}
    for old in a.out.glob("*.wav"):            # 已經不用的台詞
        if old.name not in keep:
            old.unlink()
    for k, text in enumerate(lines, 1):
        path = a.out / nar.clip_name(text)
        if path.exists() and not a.force:
            continue
        t0 = time.time()
        torch.manual_seed(a.seed)               # 同一個 seed 每次產生的結果相同
        wav = None
        for o in cv.inference_zero_shot(spoken(text), prompt, a.ref, stream=False, speed=a.speed):
            wav = o["tts_speech"] if wav is None else torch.cat([wav, o["tts_speech"]], dim=1)
        wav = torchaudio.functional.resample(wav, cv.sample_rate, nar.RATE)[0].numpy()
        audio = trim(tempo(wav, nar.RATE, a.tempo), nar.RATE)
        write(path, audio, nar.RATE)
        log.info("%d/%d %s(%.1f 秒,花 %.0f 秒)", k, len(lines), text, len(audio) / nar.RATE, time.time() - t0)
    return 0


if __name__ == "__main__":
    sys.exit(main())
