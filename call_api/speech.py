"""Local text-to-speech (Piper) and speech recognition (faster-whisper)."""

import re
import subprocess
import sys
import threading
import wave
from pathlib import Path

import numpy as np

RATE = 16000


# ------------------------------------------------------------------ text -> audio
def synthesize(text: str, voice: Path) -> bytes:
    """Returns PCM (16 kHz, 16 bit, mono). Piper runs as a separate program."""
    text = " ".join(text.split())
    piper = subprocess.run([sys.executable, "-m", "piper", "-m", str(voice), "-f", "-", "--", text],
                           capture_output=True, timeout=180)
    if piper.returncode or not piper.stdout:
        raise RuntimeError("Piper: " + piper.stderr.decode(errors="replace")[-300:])
    # Most Piper voices use 22.05 kHz, the phone side runs at 16 kHz.
    ff = subprocess.run(["ffmpeg", "-loglevel", "error", "-i", "pipe:0", "-ar", str(RATE), "-ac", "1",
                         "-f", "s16le", "pipe:1"], input=piper.stdout, capture_output=True, timeout=60)
    if ff.returncode or len(ff.stdout) < RATE // 5:
        raise RuntimeError("No audio produced: " + ff.stderr.decode(errors="replace")[-300:])
    return ff.stdout


def beep() -> bytes:
    """0.3 s of silence + 0.2 s tone: speak now."""
    t = np.arange(int(0.2 * RATE)) / RATE
    tone = 0.3 * np.sin(2 * np.pi * 880 * t)
    edge = int(0.01 * RATE)
    tone[:edge] *= np.linspace(0, 1, edge)
    tone[-edge:] *= np.linspace(1, 0, edge)
    return (np.concatenate([np.zeros(int(0.3 * RATE)), tone]) * 32767).astype("<i2").tobytes()


def write_wav(path: Path, pcm: bytes, tail_s: float = 0) -> float:
    """Writes a WAV with trailing silence, returns the duration without that silence."""
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(RATE)
        w.writeframes(pcm + bytes(2 * int(RATE * tail_s)))
    return len(pcm) / (2 * RATE)


# ------------------------------------------------------------------ audio -> text
def speech_segments(audio: np.ndarray) -> list[tuple[float, float]]:
    """Detected speech as (start, end) in seconds."""
    from faster_whisper.vad import VadOptions, get_speech_timestamps
    if len(audio) < RATE // 2:
        return []
    ts = get_speech_timestamps(audio, VadOptions(threshold=0.5, min_speech_duration_ms=150,
                                                 min_silence_duration_ms=300, speech_pad_ms=0))
    return [(t["start"] / RATE, t["end"] / RATE) for t in ts]


class Whisper:
    def __init__(self, model: str, language: str):
        self.name, self.language = model, language
        self._model = None
        self._lock = threading.Lock()

    def load(self):
        with self._lock:
            if self._model is None:
                from faster_whisper import WhisperModel
                self._model = WhisperModel(self.name, device="cpu", compute_type="int8", cpu_threads=4)

    def transcribe(self, audio: np.ndarray) -> str:
        self.load()
        segments, _ = self._model.transcribe(audio, language=self.language, beam_size=1, vad_filter=True,
                                             condition_on_previous_text=False)
        return " ".join(s.text.strip() for s in segments).strip()


def classify(text: str) -> tuple[str, str]:
    """-> (type, answer). If the transcript consists of digits only ("42."), it is a number."""
    text = text.strip()
    if not text:
        return "none", ""
    core = text.rstrip(".!?").strip()
    if re.fullmatch(r"[0-9]+(?: [0-9]+)*", core):
        return "number", core.replace(" ", "")
    return "text", text
