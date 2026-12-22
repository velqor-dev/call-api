"""Tests ohne echten Anruf: ein Schein-baresip spricht dasselbe ctrl_tcp-Protokoll.

Start: python -m unittest discover -s tests
"""

import json
import socket
import sys
import tempfile
import threading
import time
import unittest
import wave
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from call_api import telefon  # noqa: E402
from call_api.__main__ import text_lesen  # noqa: E402
from call_api.sprache import RATE, einordnen  # noqa: E402


def laute_abschnitte(audio):
    """Einfache Pausenerkennung: alles über einer Schwelle ist Sprache."""
    i = np.flatnonzero(np.abs(audio) > 0.1)
    return [(i[0] / RATE, i[-1] / RATE)] if len(i) else []


class ScheinBaresip:
    """plan: Liste (Sekunden nach dem Abnehmen, Ereignis, Parameter)."""

    def __init__(self, lauf, plan=(), abnehmen=True, laut=None):
        self.lauf, self.plan, self.abnehmen, self.laut = lauf, plan, abnehmen, laut
        self.befehle = []
        self.server = socket.create_server(("127.0.0.1", 0))
        self.port = self.server.getsockname()[1]
        threading.Thread(target=self._lauf, daemon=True).start()

    def close(self):
        self.server.close()
        self.s.close()

    def _senden(self, typ, param=""):
        d = json.dumps({"event": True, "type": typ, "param": param}).encode()
        try:
            self.s.sendall(str(len(d)).encode() + b":" + d + b",")
        except OSError:
            pass

    def _lauf(self):
        self.s, _ = self.server.accept()
        puffer = b""
        while True:
            try:
                teil = self.s.recv(4096)
            except OSError:
                return
            if not teil:
                return
            puffer += teil
            while b":" in puffer:
                n, rest = puffer.split(b":", 1)
                if len(rest) < int(n) + 1:
                    break
                b, puffer = json.loads(rest[:int(n)]), rest[int(n) + 1:]
                self.befehle.append((b["command"], b["params"]))
                if b["command"] == "dial" and self.abnehmen:
                    threading.Thread(target=self._gespraech, daemon=True).start()

    def _gespraech(self):
        self._senden("CALL_ESTABLISHED")
        start = time.monotonic()
        threading.Thread(target=self._aufnehmen, args=(start,), daemon=True).start()
        for wann, typ, param in self.plan:
            time.sleep(max(0, start + wann - time.monotonic()))
            self._senden(typ, param)

    def _aufnehmen(self, start):
        with open(self.lauf / "aufnahmen" / "dump-test-dec.wav", "wb") as f:
            with wave.open(f, "wb") as w:
                w.setparams((1, 2, RATE, 0, "NONE", ""))
                w.writeframes(b"")
            f.seek(44)
            geschrieben = 0
            while time.monotonic() - start < 6:
                time.sleep(0.05)
                t = time.monotonic() - start
                n = int(t * RATE) - geschrieben
                geschrieben += n
                laut = self.laut and self.laut[0] <= t <= self.laut[1]
                f.write((np.full(n, 12000 if laut else 0, "<i2")).tobytes())
                f.flush()


class Anruf(unittest.TestCase):
    def anruf(self, **kw):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as d:
            lauf = Path(d)
            (lauf / "aufnahmen").mkdir()
            self.b = ScheinBaresip(lauf, **kw)
            cfg = {"ctrl_port": self.b.port, "ziel": "sip:test@example.org", "klingel_timeout_s": 0.6,
                   "annahme_pause_s": 0.1, "antwort_start_timeout_s": 1.5, "antwort_pause_s": 0.6,
                   "antwort_max_s": 4, "tasten_timeout_s": 0.6, "tasten_entprellen_s": 0.1}
            pcm = bytes(2 * int(RATE * 0.5))  # 0,5 s Ansage, endet rund 0,7 s nach dem Abnehmen
            try:
                return telefon.anrufen(cfg, lauf, pcm, laute_abschnitte, log=lambda *_: None)
            finally:
                self.reste = [p.name for p in lauf.rglob("*.wav")]
                self.b.close()

    def hat_aufgelegt(self):
        return ("hangup", "") in self.b.befehle

    def test_ziffer_waehrend_ansage_stoppt_ansage(self):
        e = self.anruf(plan=[(0.3, "CALL_DTMF_START", "1"), (0.35, "CALL_DTMF_END", "")])
        self.assertEqual((e["ziffern"], e["audio"]), ("1", None))
        self.assertTrue(self.b.befehle[-2][0] == "hangup" and self.hat_aufgelegt())
        namen = [Path(p).name for c, p in self.b.befehle if c == "ausrc"]
        self.assertEqual(namen, ["stille.wav", "ansage.wav", "stille.wav", "stille.wav"])

    def test_mehrere_ziffern_mit_raute(self):
        e = self.anruf(plan=[(1.0, "CALL_DTMF_START", "0"), (1.3, "CALL_DTMF_START", "4"),
                             (1.6, "CALL_DTMF_START", "4"), (1.8, "CALL_DTMF_START", "#")])
        self.assertEqual(e["ziffern"], "044")

    def test_doppeltes_ereignis_zaehlt_einmal(self):
        e = self.anruf(plan=[(1.0, "CALL_DTMF_START", "2"), (1.02, "CALL_DTMF_START", "2")])
        self.assertEqual(e["ziffern"], "2")

    def test_ziffer_schlaegt_sprache(self):
        e = self.anruf(laut=(0.9, 1.3), plan=[(1.4, "CALL_DTMF_START", "7")])
        self.assertEqual((e["ziffern"], e["audio"]), ("7", None))

    def test_sprache_bis_pause(self):
        e = self.anruf(laut=(1.0, 1.8))
        self.assertEqual(e["ziffern"], "")
        self.assertGreater(len(e["audio"]) / RATE, 0.8)
        self.assertTrue(self.hat_aufgelegt())
        self.assertNotIn("dump-test-dec.wav", self.reste if sys.platform != "win32" else [])

    def test_sprache_dann_aufgelegt(self):
        e = self.anruf(laut=(1.0, 1.6), plan=[(1.7, "CALL_CLOSED", "")])
        self.assertIsNotNone(e["audio"])
        self.assertEqual(e["grund"], "aufgelegt")
        self.assertFalse(self.hat_aufgelegt())

    def test_stille(self):
        e = self.anruf()
        self.assertTrue(e["abgenommen"])
        self.assertEqual((e["ziffern"], e["audio"]), ("", None))
        self.assertTrue(self.hat_aufgelegt())

    def test_nicht_abgenommen(self):
        e = self.anruf(abnehmen=False)
        self.assertEqual((e["abgenommen"], e["grund"]), (False, "nicht abgenommen"))
        self.assertTrue(self.hat_aufgelegt())


class Eingabe(unittest.TestCase):
    def test_text_lesen(self):
        self.assertEqual(text_lesen('{"text": " Grüß dich "}'.encode(), "application/json"), ("Grüß dich", True))
        self.assertEqual(text_lesen(b'{"text": "Hi", "warten": false}', "application/json"), ("Hi", False))
        self.assertEqual(text_lesen(b'"Hi"', "application/json"), ("Hi", True))
        self.assertEqual(text_lesen(b"Hi", "text/plain"), ("Hi", True))
        for falsch in (b"{}", b'{"text": 5}', b'{"text": "  "}', b'{"text": "..."}', b"kaputt"):
            with self.assertRaises(ValueError):
                text_lesen(falsch, "application/json")
        with self.assertRaises(ValueError):
            text_lesen(b"a" * 1001, "text/plain")

    def test_einordnen(self):
        self.assertEqual(einordnen("42."), ("nummer", "42"))
        self.assertEqual(einordnen("0 1 7"), ("nummer", "017"))
        self.assertEqual(einordnen("Ja, mach das."), ("text", "Ja, mach das."))
        self.assertEqual(einordnen("um 14 Uhr"), ("text", "um 14 Uhr"))
        self.assertEqual(einordnen(" "), ("keine", ""))


if __name__ == "__main__":
    unittest.main()
