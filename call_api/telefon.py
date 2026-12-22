"""Ein Anruf mit baresip: wählen, Ansage abspielen, Tasten oder Sprache einsammeln.

baresip läuft als Kindprozess und wird über ctrl_tcp (JSON in Netstrings) gesteuert. Das Modul
sndfile schreibt den empfangenen Ton als dump-*-dec.wav; die Datei wird während des Anrufs mitgelesen.
"""

import json
import os
import socket
import struct
import subprocess
import threading
import time
from pathlib import Path

import numpy as np

from .sprache import RATE, wav_schreiben

BARESIP_CONFIG = """\
poll_method		epoll
sip_listen		0.0.0.0:{sip_port}
call_local_timeout	120
call_max_calls		1
audio_player		alsa,null
audio_source		aufile,{lauf}/stille.wav
audio_alert		alsa,null
ausrc_srate		16000
auplay_srate		16000
ausrc_channels		1
auplay_channels		1
jitter_buffer_delay	5-10
rtp_ports		{rtp_ports}
rtp_timeout		0
module_path		{baresip_module}
module			opus.so
module			g722.so
module			g711.so
module			aufile.so
module			sndfile.so
module			alsa.so
module			srtp.so
module_app		account.so
module_app		menu.so
module_app		ctrl_tcp.so
ctrl_tcp_listen		127.0.0.1:{ctrl_port}
snd_path		{lauf}/aufnahmen
"""
KONTO = ("<sip:{sip_user}@{sip_domain};transport=tcp>;auth_pass={sip_passwort};"
         "audio_codecs=opus/48000/2,G722/16000/1,PCMU/8000/1,PCMA/8000/1;regint=600;mediaenc=srtp-mand\n")


class BaresipDienst:
    """Schreibt die baresip-Konfiguration und hält den Prozess am Laufen."""

    def __init__(self, cfg: dict, lauf: Path, log=print):
        self.cfg, self.lauf, self.log = cfg, lauf, log
        self.prozess = None
        self._ende = threading.Event()

    def start(self):
        (self.lauf / "aufnahmen").mkdir(parents=True, exist_ok=True)
        os.chmod(self.lauf, 0o700)
        if not (self.lauf / "stille.wav").exists():
            wav_schreiben(self.lauf / "stille.wav", b"", 600)
        (self.lauf / "config").write_text(BARESIP_CONFIG.format(lauf=self.lauf, **self.cfg), encoding="utf-8")
        konto = self.lauf / "accounts"
        konto.touch(mode=0o600)
        konto.write_text(KONTO.format(**self.cfg), encoding="utf-8")
        threading.Thread(target=self._halten, daemon=True).start()

    def _halten(self):
        while not self._ende.is_set():
            self.prozess = subprocess.Popen(["baresip", "-f", str(self.lauf)], stdin=subprocess.DEVNULL,
                                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            code = self.prozess.wait()
            if not self._ende.is_set():
                self.log(f"baresip beendet (Code {code}), Neustart in 5 s")
                self._ende.wait(5)

    def laeuft(self) -> bool:
        return self.prozess is not None and self.prozess.poll() is None

    def stop(self):
        self._ende.set()
        if self.laeuft():
            self.prozess.terminate()


class Steuerung:
    """Minimaler ctrl_tcp-Client."""

    def __init__(self, port: int):
        self.s = socket.create_connection(("127.0.0.1", port), timeout=5)
        self.s.settimeout(0.05)
        self.puffer = b""

    def befehl(self, name: str, params: str = ""):
        d = json.dumps({"command": name, "params": params}).encode()
        self.s.sendall(str(len(d)).encode() + b":" + d + b",")

    def ereignisse(self) -> list[dict]:
        try:
            teil = self.s.recv(65536)
            if not teil:
                raise ConnectionError("baresip hat die Verbindung geschlossen")
            self.puffer += teil
        except socket.timeout:
            pass
        liste = []
        while b":" in self.puffer:
            n, rest = self.puffer.split(b":", 1)
            if not n.isdigit():
                raise ConnectionError("unlesbare Antwort von baresip")
            if len(rest) < int(n) + 1:
                break
            roh, self.puffer = rest[:int(n)], rest[int(n) + 1:]
            try:
                liste.append(json.loads(roh))
            except ValueError:
                pass
        return liste

    def close(self):
        self.s.close()


class Mitleser:
    """Liest eine noch wachsende WAV-Datei und liefert 16 kHz mono float32."""

    def __init__(self, pfad: Path):
        self.f = open(pfad, "rb")
        self.kopf_ok = False
        self.kanaele, self.rate, self.rest = 1, RATE, b""

    def _kopf(self) -> bool:
        if self.kopf_ok:
            return True
        self.f.seek(0)
        kopf = self.f.read(4096)
        i, j = kopf.find(b"fmt "), kopf.find(b"data")
        if i < 0 or j < 0:
            return False
        _, self.kanaele, self.rate = struct.unpack("<HHI", kopf[i + 8:i + 16])
        self.f.seek(j + 8)
        self.kopf_ok = True
        return True

    def neu(self) -> np.ndarray:
        if not self._kopf():
            return np.zeros(0, np.float32)
        roh = self.rest + self.f.read()
        n = len(roh) // (2 * self.kanaele) * (2 * self.kanaele)
        roh, self.rest = roh[:n], roh[n:]
        a = np.frombuffer(roh, "<i2").astype(np.float32) / 32768
        if self.kanaele > 1:
            a = a.reshape(-1, self.kanaele).mean(axis=1)
        if self.rate != RATE and len(a):
            a = np.interp(np.arange(0, len(a), self.rate / RATE), np.arange(len(a)), a).astype(np.float32)
        return a

    def close(self):
        self.f.close()


def aufnahmen_loeschen(lauf: Path):
    for p in (lauf / "aufnahmen").glob("dump-*.wav"):
        p.unlink(missing_ok=True)


def anrufen(cfg: dict, lauf: Path, pcm: bytes, abschnitte, log=print) -> dict:
    """Führt einen Anruf durch.

    Rückgabe: {"abgenommen": bool, "ziffern": str, "audio": numpy | None, "grund": str | None}
    - Eine Taste, auch schon während der Ansage, schaltet auf Zifferneingabe um. Sie endet mit #
      oder tasten_timeout_s nach der letzten Taste.
    - Ohne Taste wird nach der Ansage aufgenommen, bis antwort_pause_s lang Stille ist.
    abschnitte(audio) liefert die Sprechabschnitte (Pausenerkennung).
    """
    aufnahmen_loeschen(lauf)
    nachlauf = cfg["antwort_start_timeout_s"] + cfg["antwort_max_s"] + 30
    dauer = wav_schreiben(lauf / "ansage.wav", pcm, nachlauf)
    erg = {"abgenommen": False, "ziffern": "", "audio": None, "grund": None}
    st = Steuerung(cfg["ctrl_port"])
    leser, ton, sprache_da = None, np.zeros(0, np.float32), []
    zustand, offen = "klingelt", True
    start = time.monotonic()
    ansage_ab = ansage_ende = hoert_seit = letzte_vad = tasten_frist = 0.0
    letzte_taste, letzte_taste_zeit = "", -10.0
    try:
        st.befehl("ausrc", f"aufile,{lauf}/stille.wav")
        time.sleep(0.2)
        st.befehl("dial", cfg["ziel"])
        log("wähle")
        while zustand != "fertig":
            for e in st.ereignisse():
                jetzt, typ = time.monotonic(), e.get("type")
                if typ == "CALL_ESTABLISHED" and zustand == "klingelt":
                    log("abgenommen")
                    erg["abgenommen"] = True
                    zustand, ansage_ab = "pause", jetzt + cfg["annahme_pause_s"]
                elif typ == "CALL_DTMF_START" and zustand != "klingelt":
                    taste = str(e.get("param", ""))[:1]
                    abstand = jetzt - letzte_taste_zeit
                    # Die gedrückte Ziffer nicht loggen (könnte eine PIN sein), nur den Abstand.
                    log(f"Taste ({'gleiche' if taste == letzte_taste else 'andere'}, Abstand {abstand:.2f} s)")
                    doppelt = taste == letzte_taste and abstand < cfg["tasten_entprellen_s"]
                    letzte_taste, letzte_taste_zeit = taste, jetzt
                    if doppelt:
                        continue
                    if taste == "#" and (erg["ziffern"] or zustand == "hoert"):
                        zustand = "fertig"
                    elif taste.isdigit():
                        if zustand in ("pause", "ansage"):
                            st.befehl("ausrc", f"aufile,{lauf}/stille.wav")
                        erg["ziffern"] += taste
                        zustand, tasten_frist = "ziffern", jetzt + cfg["tasten_timeout_s"]
                elif typ == "CALL_CLOSED":
                    offen = False
                    erg["grund"] = "aufgelegt" if erg["abgenommen"] else (e.get("param") or "nicht erreicht")
                    zustand = "fertig"
                if zustand == "fertig":
                    break

            jetzt = time.monotonic()
            if zustand == "klingelt" and jetzt - start > cfg["klingel_timeout_s"]:
                erg["grund"] = "nicht abgenommen"
                zustand = "fertig"
            elif zustand == "pause" and jetzt >= ansage_ab:
                st.befehl("ausrc", f"aufile,{lauf}/ansage.wav")
                zustand, ansage_ende = "ansage", jetzt + dauer + 0.1
            elif zustand == "ansage" and jetzt >= ansage_ende:
                dateien = sorted((lauf / "aufnahmen").glob("dump-*dec*.wav"), key=os.path.getmtime)
                if not dateien:
                    if jetzt > ansage_ende + 3:
                        raise RuntimeError("keine Aufnahme von baresip gefunden (Modul sndfile aktiv?)")
                else:
                    leser = Mitleser(dateien[-1])
                    leser.neu()  # alles bis zum Piepton überspringen
                    zustand, hoert_seit, letzte_vad = "hoert", jetzt, jetzt
                    log("höre zu")
            elif zustand == "ziffern" and jetzt >= tasten_frist:
                zustand = "fertig"
            elif zustand == "hoert" and jetzt - letzte_vad >= 0.4:
                letzte_vad = jetzt
                ton = np.concatenate([ton, leser.neu()])
                sprache_da = abschnitte(ton)
                lang = len(ton) / RATE
                if sprache_da and lang - sprache_da[-1][1] >= cfg["antwort_pause_s"]:
                    zustand = "fertig"
                elif not sprache_da and jetzt - hoert_seit >= cfg["antwort_start_timeout_s"]:
                    zustand = "fertig"
                elif jetzt - hoert_seit >= cfg["antwort_max_s"]:
                    zustand = "fertig"
        if leser and not erg["ziffern"]:
            ton = np.concatenate([ton, leser.neu()])
            sprache_da = abschnitte(ton)
            if sprache_da:
                erg["audio"] = ton[:int((sprache_da[-1][1] + 0.5) * RATE)]
        return erg
    finally:
        try:
            if offen:
                st.befehl("hangup")
                time.sleep(0.3)
            st.befehl("ausrc", f"aufile,{lauf}/stille.wav")
        except OSError:
            pass
        st.close()
        if leser:
            leser.close()
        aufnahmen_loeschen(lauf)
        (lauf / "ansage.wav").unlink(missing_ok=True)
