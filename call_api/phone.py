"""One call with baresip: dial, play the message, collect digits or speech.

baresip runs as a child process and is controlled through ctrl_tcp (JSON in netstrings). Its sndfile
module writes the received audio to dump-*-dec.wav; that file is read while the call is running.
"""

import json
import os
import re
import socket
import struct
import subprocess
import threading
import time
from pathlib import Path

import numpy as np

from .speech import RATE, write_wav

MODULES = ("opus", "g722", "g711", "aufile", "sndfile", "alsa", "srtp")
OPTIONAL_MODULES = ("auconv", "auresamp")  # separate modules in newer baresip versions
APP_MODULES = ("account", "menu", "ctrl_tcp")
BARESIP_CONFIG = """\
poll_method		epoll
sip_listen		0.0.0.0:{sip_port}
call_local_timeout	120
call_max_calls		1
audio_player		alsa,null
audio_source		aufile,{run}/silence.wav
audio_alert		alsa,null
ausrc_srate		16000
auplay_srate		16000
ausrc_channels		1
auplay_channels		1
jitter_buffer_delay	5-10
rtp_ports		{rtp_ports}
rtp_timeout		0
module_path		{baresip_modules}
{modules}
ctrl_tcp_listen		127.0.0.1:{ctrl_port}
snd_path		{run}/recordings
"""
ACCOUNT = ("<sip:{sip_user}@{sip_domain};transport=tcp>;auth_pass={sip_password};"
           "audio_codecs=opus/48000/2,G722/16000/1,PCMU/8000/1,PCMA/8000/1;regint=600;mediaenc=srtp-mand\n")


def missing_modules(module_dir: str) -> list[str]:
    return [m for m in MODULES + APP_MODULES if not (Path(module_dir) / f"{m}.so").exists()]


class BaresipService:
    """Writes the baresip configuration and keeps the process running."""

    def __init__(self, cfg: dict, run: Path, log=print):
        self.cfg, self.run, self.log = cfg, run, log
        self.process = None
        self._stop = threading.Event()

    def start(self):
        (self.run / "recordings").mkdir(parents=True, exist_ok=True)
        os.chmod(self.run, 0o700)
        if not (self.run / "silence.wav").exists():
            write_wav(self.run / "silence.wav", b"", 600)
        optional = [m for m in OPTIONAL_MODULES if (Path(self.cfg["baresip_modules"]) / f"{m}.so").exists()]
        modules = "\n".join([f"module\t\t\t{m}.so" for m in (*MODULES, *optional)]
                            + [f"module_app\t\t{m}.so" for m in APP_MODULES])
        (self.run / "config").write_text(BARESIP_CONFIG.format(run=self.run, modules=modules, **self.cfg),
                                         encoding="utf-8")
        account = self.run / "accounts"
        account.touch(mode=0o600)
        account.write_text(ACCOUNT.format(**self.cfg), encoding="utf-8")
        threading.Thread(target=self._keep_running, daemon=True).start()

    def _keep_running(self):
        while not self._stop.is_set():
            self.process = subprocess.Popen(["baresip", "-f", str(self.run)], stdin=subprocess.DEVNULL,
                                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            code = self.process.wait()
            if not self._stop.is_set():
                self.log(f"baresip exited (code {code}), restarting in 5 s")
                self._stop.wait(5)

    def running(self) -> bool:
        return self.process is not None and self.process.poll() is None

    def stop(self):
        self._stop.set()
        if self.running():
            self.process.terminate()


class Control:
    """Minimal ctrl_tcp client. baresip supports only one connection at a time."""

    def __init__(self, port: int):
        self.s = socket.create_connection(("127.0.0.1", port), timeout=5)
        self.s.settimeout(0.05)
        self.buffer = b""

    def command(self, name: str, params: str = ""):
        d = json.dumps({"command": name, "params": params}).encode()
        self.s.sendall(str(len(d)).encode() + b":" + d + b",")

    def messages(self) -> list[dict]:
        try:
            chunk = self.s.recv(65536)
            if not chunk:
                raise ConnectionError("baresip closed the connection")
            self.buffer += chunk
        except socket.timeout:
            pass
        out = []
        while b":" in self.buffer:
            n, rest = self.buffer.split(b":", 1)
            if not n.isdigit():
                raise ConnectionError("unreadable reply from baresip")
            if len(rest) < int(n) + 1:
                break
            raw, self.buffer = rest[:int(n)], rest[int(n) + 1:]
            try:
                out.append(json.loads(raw))
            except ValueError:
                pass
        return out

    def close(self):
        self.s.close()


def registered(port: int) -> bool:
    """Asks baresip whether the SIP account is registered. Never call this during a call."""
    try:
        ctl = Control(port)
    except OSError:
        return False
    try:
        ctl.command("reginfo")
        end = time.monotonic() + 2
        while time.monotonic() < end:
            for m in ctl.messages():
                if m.get("response"):
                    plain = re.sub(r"\x1b\[[0-9;]*m", "", str(m.get("data", "")))
                    return bool(re.search(r"\bOK\b", plain))
        return False
    except OSError:
        return False
    finally:
        ctl.close()


class GrowingWav:
    """Reads a WAV file that is still being written and returns 16 kHz mono float32."""

    def __init__(self, path: Path):
        self.f = open(path, "rb")
        self.header_ok = False
        self.channels, self.rate, self.rest = 1, RATE, b""

    def _header(self) -> bool:
        if self.header_ok:
            return True
        self.f.seek(0)
        head = self.f.read(4096)
        i, j = head.find(b"fmt "), head.find(b"data")
        if i < 0 or j < 0:
            return False
        _, self.channels, self.rate = struct.unpack("<HHI", head[i + 8:i + 16])
        self.f.seek(j + 8)
        self.header_ok = True
        return True

    def new(self) -> np.ndarray:
        if not self._header():
            return np.zeros(0, np.float32)
        raw = self.rest + self.f.read()
        n = len(raw) // (2 * self.channels) * (2 * self.channels)
        raw, self.rest = raw[:n], raw[n:]
        a = np.frombuffer(raw, "<i2").astype(np.float32) / 32768
        if self.channels > 1:
            a = a.reshape(-1, self.channels).mean(axis=1)
        if self.rate != RATE and len(a):
            a = np.interp(np.arange(0, len(a), self.rate / RATE), np.arange(len(a)), a).astype(np.float32)
        return a

    def close(self):
        self.f.close()


def delete_recordings(run: Path):
    for p in (run / "recordings").glob("dump-*.wav"):
        p.unlink(missing_ok=True)


def call(cfg: dict, run: Path, pcm: bytes, segments, log=print) -> dict:
    """Makes one call.

    Returns {"answered": bool, "digits": str, "audio": numpy | None, "reason": str | None}
    - Any digit, even during the message, switches to digit input. It ends with # or
      digit_timeout_s after the last key.
    - Without a digit, speech is recorded after the message until speech_pause_s of silence.
    segments(audio) returns the detected speech segments (pause detection).
    """
    delete_recordings(run)
    tail = cfg["speech_start_timeout_s"] + cfg["speech_max_s"] + 30
    duration = write_wav(run / "message.wav", pcm, tail)
    result = {"answered": False, "digits": "", "audio": None, "reason": None}
    ctl = Control(cfg["ctrl_port"])
    reader, audio, speech = None, np.zeros(0, np.float32), []
    state, open_call = "ringing", True
    start = time.monotonic()
    message_at = message_end = listening_since = last_vad = digit_deadline = 0.0
    last_key, last_key_time = "", -10.0
    try:
        ctl.command("ausrc", f"aufile,{run}/silence.wav")
        time.sleep(0.2)
        ctl.command("dial", cfg["target"])
        log("dialing")
        while state != "done":
            for m in ctl.messages():
                now, kind = time.monotonic(), m.get("type")
                if kind == "CALL_ESTABLISHED" and state == "ringing":
                    log("answered")
                    result["answered"] = True
                    state, message_at = "pause", now + cfg["pickup_delay_s"]
                elif kind == "CALL_DTMF_START" and state != "ringing":
                    key = str(m.get("param", ""))[:1]
                    gap = now - last_key_time
                    # Never log the digit itself (it could be a PIN), only the timing.
                    log(f"key ({'same' if key == last_key else 'different'}, gap {gap:.2f} s)")
                    repeated = key == last_key and gap < cfg["digit_debounce_s"]
                    last_key, last_key_time = key, now
                    if repeated:
                        continue
                    if key == "#" and (result["digits"] or state == "listening"):
                        state = "done"
                    elif key.isdigit():
                        if state in ("pause", "message"):
                            ctl.command("ausrc", f"aufile,{run}/silence.wav")
                        result["digits"] += key
                        state, digit_deadline = "digits", now + cfg["digit_timeout_s"]
                elif kind == "CALL_CLOSED":
                    open_call = False
                    result["reason"] = "hung up" if result["answered"] else (m.get("param") or "not reached")
                    state = "done"
                if state == "done":
                    break

            now = time.monotonic()
            if state == "ringing" and now - start > cfg["ring_timeout_s"]:
                result["reason"] = "not answered"
                state = "done"
            elif state == "pause" and now >= message_at:
                ctl.command("ausrc", f"aufile,{run}/message.wav")
                state, message_end = "message", now + duration + 0.1
            elif state == "message" and now >= message_end:
                files = sorted((run / "recordings").glob("dump-*dec*.wav"), key=os.path.getmtime)
                if not files:
                    if now > message_end + 3:
                        raise RuntimeError("no recording from baresip found (is the sndfile module loaded?)")
                else:
                    reader = GrowingWav(files[-1])
                    reader.new()  # skip everything up to the beep
                    state, listening_since, last_vad = "listening", now, now
                    log("listening")
            elif state == "digits" and now >= digit_deadline:
                state = "done"
            elif state == "listening" and now - last_vad >= 0.4:
                last_vad = now
                audio = np.concatenate([audio, reader.new()])
                speech = segments(audio)
                length = len(audio) / RATE
                if speech and length - speech[-1][1] >= cfg["speech_pause_s"]:
                    state = "done"
                elif not speech and now - listening_since >= cfg["speech_start_timeout_s"]:
                    state = "done"
                elif now - listening_since >= cfg["speech_max_s"]:
                    state = "done"
        if reader and not result["digits"]:
            audio = np.concatenate([audio, reader.new()])
            speech = segments(audio)
            if speech:
                result["audio"] = audio[:int((speech[-1][1] + 0.5) * RATE)]
        return result
    finally:
        try:
            if open_call:
                ctl.command("hangup")
                time.sleep(0.3)
            ctl.command("ausrc", f"aufile,{run}/silence.wav")
        except OSError:
            pass
        ctl.close()
        if reader:
            reader.close()
        delete_recordings(run)
        (run / "message.wav").unlink(missing_ok=True)
