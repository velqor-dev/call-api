"""Lokale Sprachausgabe (Piper) und Spracherkennung (faster-whisper)."""

import re
import subprocess
import sys
import threading
import wave
from pathlib import Path

import numpy as np

RATE = 16000


# ------------------------------------------------------------------ Text -> Ton
def sprechen(text: str, stimme: Path) -> bytes:
    """Erzeugt PCM (16 kHz, 16 Bit, mono). Piper läuft als eigenes Programm."""
    text = " ".join(text.split())
    piper = subprocess.run([sys.executable, "-m", "piper", "-m", str(stimme), "-f", "-", "--", text],
                           capture_output=True, timeout=180)
    if piper.returncode or not piper.stdout:
        raise RuntimeError("Piper: " + piper.stderr.decode(errors="replace")[-300:])
    # Piper liefert meist 22,05 kHz, das Telefon läuft mit 16 kHz.
    ff = subprocess.run(["ffmpeg", "-loglevel", "error", "-i", "pipe:0", "-ar", str(RATE), "-ac", "1",
                         "-f", "s16le", "pipe:1"], input=piper.stdout, capture_output=True, timeout=60)
    if ff.returncode or len(ff.stdout) < RATE // 5:
        raise RuntimeError("Kein Ton erzeugt: " + ff.stderr.decode(errors="replace")[-300:])
    return ff.stdout


def piepton() -> bytes:
    """0,3 s Pause + 0,2 s Ton: ab jetzt sprechen."""
    t = np.arange(int(0.2 * RATE)) / RATE
    ton = 0.3 * np.sin(2 * np.pi * 880 * t)
    rand = int(0.01 * RATE)
    ton[:rand] *= np.linspace(0, 1, rand)
    ton[-rand:] *= np.linspace(1, 0, rand)
    return (np.concatenate([np.zeros(int(0.3 * RATE)), ton]) * 32767).astype("<i2").tobytes()


def wav_schreiben(pfad: Path, pcm: bytes, nachlauf_s: float = 0) -> float:
    """Schreibt eine WAV mit angehängter Stille, gibt die Dauer ohne Stille zurück."""
    with wave.open(str(pfad), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(RATE)
        w.writeframes(pcm + bytes(2 * int(RATE * nachlauf_s)))
    return len(pcm) / (2 * RATE)


# ------------------------------------------------------------------ Ton -> Text
def sprachabschnitte(audio: np.ndarray) -> list[tuple[float, float]]:
    """Erkannte Sprechabschnitte als (Start, Ende) in Sekunden."""
    from faster_whisper.vad import VadOptions, get_speech_timestamps
    if len(audio) < RATE // 2:
        return []
    ts = get_speech_timestamps(audio, VadOptions(threshold=0.5, min_speech_duration_ms=150,
                                                 min_silence_duration_ms=300, speech_pad_ms=0))
    return [(t["start"] / RATE, t["end"] / RATE) for t in ts]


class Whisper:
    def __init__(self, modell: str, sprache: str):
        self.name, self.sprache = modell, sprache
        self._modell = None
        self._lock = threading.Lock()

    def laden(self):
        with self._lock:
            if self._modell is None:
                from faster_whisper import WhisperModel
                self._modell = WhisperModel(self.name, device="cpu", compute_type="int8", cpu_threads=4)

    def erkennen(self, audio: np.ndarray) -> str:
        self.laden()
        segmente, _ = self._modell.transcribe(audio, language=self.sprache, beam_size=1, vad_filter=True,
                                              condition_on_previous_text=False)
        return " ".join(s.text.strip() for s in segmente).strip()


def einordnen(text: str) -> tuple[str, str]:
    """-> (typ, antwort). Besteht der erkannte Text nur aus Ziffern ("42."), ist es eine Nummer."""
    text = text.strip()
    if not text:
        return "keine", ""
    kern = text.rstrip(".!?").strip()
    if re.fullmatch(r"[0-9]+(?: [0-9]+)*", kern):
        return "nummer", kern.replace(" ", "")
    return "text", text
