"""Tests without a real call: a fake baresip speaks the same ctrl_tcp protocol.

Run: python -m unittest discover -s tests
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
from call_api import config, phone  # noqa: E402
from call_api.__main__ import read_text  # noqa: E402
from call_api.speech import RATE, classify  # noqa: E402


def loud_segments(audio):
    """Simple pause detection: everything above a threshold is speech."""
    i = np.flatnonzero(np.abs(audio) > 0.1)
    return [(i[0] / RATE, i[-1] / RATE)] if len(i) else []


class FakeBaresip:
    """plan: list of (seconds after pickup, event, parameter)."""

    def __init__(self, run=None, plan=(), pick_up=True, loud=None, reginfo=""):
        self.run, self.plan, self.pick_up, self.loud, self.reginfo = run, plan, pick_up, loud, reginfo
        self.commands = []
        self.server = socket.create_server(("127.0.0.1", 0))
        self.port = self.server.getsockname()[1]
        threading.Thread(target=self._serve, daemon=True).start()

    def close(self):
        self.server.close()
        self.s.close()

    def _send(self, message):
        d = json.dumps(message).encode()
        try:
            self.s.sendall(str(len(d)).encode() + b":" + d + b",")
        except OSError:
            pass

    def _event(self, kind, param=""):
        self._send({"event": True, "type": kind, "param": param})

    def _serve(self):
        self.s, _ = self.server.accept()
        buffer = b""
        while True:
            try:
                chunk = self.s.recv(4096)
            except OSError:
                return
            if not chunk:
                return
            buffer += chunk
            while b":" in buffer:
                n, rest = buffer.split(b":", 1)
                if len(rest) < int(n) + 1:
                    break
                c, buffer = json.loads(rest[:int(n)]), rest[int(n) + 1:]
                self.commands.append((c["command"], c["params"]))
                if c["command"] == "reginfo":
                    self._send({"response": True, "ok": True, "data": self.reginfo})
                if c["command"] == "dial" and self.pick_up:
                    threading.Thread(target=self._conversation, daemon=True).start()

    def _conversation(self):
        self._event("CALL_ESTABLISHED")
        start = time.monotonic()
        threading.Thread(target=self._record, args=(start,), daemon=True).start()
        for when, kind, param in self.plan:
            time.sleep(max(0, start + when - time.monotonic()))
            self._event(kind, param)

    def _record(self, start):
        with open(self.run / "recordings" / "dump-test-dec.wav", "wb") as f:
            with wave.open(f, "wb") as w:
                w.setparams((1, 2, RATE, 0, "NONE", ""))
                w.writeframes(b"")
            f.seek(44)
            written = 0
            while time.monotonic() - start < 6:
                time.sleep(0.05)
                t = time.monotonic() - start
                n = int(t * RATE) - written
                written += n
                loud = self.loud and self.loud[0] <= t <= self.loud[1]
                f.write((np.full(n, 12000 if loud else 0, "<i2")).tobytes())
                f.flush()


class CallTest(unittest.TestCase):
    def call(self, **kw):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as d:
            run = Path(d)
            (run / "recordings").mkdir()
            self.b = FakeBaresip(run, **kw)
            cfg = {"ctrl_port": self.b.port, "target": "sip:test@example.org", "ring_timeout_s": 0.6,
                   "pickup_delay_s": 0.1, "speech_start_timeout_s": 1.5, "speech_pause_s": 0.6,
                   "speech_max_s": 4, "digit_timeout_s": 0.6, "digit_debounce_s": 0.1}
            pcm = bytes(2 * int(RATE * 0.5))  # 0.5 s message, ends about 0.7 s after pickup
            try:
                return phone.call(cfg, run, pcm, loud_segments, log=lambda *_: None)
            finally:
                self.leftovers = [p.name for p in run.rglob("*.wav")]
                self.b.close()

    def hung_up(self):
        return ("hangup", "") in self.b.commands

    def test_digit_during_message_stops_it(self):
        r = self.call(plan=[(0.3, "CALL_DTMF_START", "1"), (0.35, "CALL_DTMF_END", "")])
        self.assertEqual((r["digits"], r["audio"]), ("1", None))
        self.assertTrue(self.hung_up())
        played = [Path(p).name for c, p in self.b.commands if c == "ausrc"]
        self.assertEqual(played[:3], ["silence.wav", "message.wav", "silence.wav"])

    def test_several_digits_with_hash(self):
        r = self.call(plan=[(1.0, "CALL_DTMF_START", "0"), (1.3, "CALL_DTMF_START", "4"),
                            (1.6, "CALL_DTMF_START", "4"), (1.8, "CALL_DTMF_START", "#")])
        self.assertEqual(r["digits"], "044")

    def test_repeated_event_counts_once(self):
        r = self.call(plan=[(1.0, "CALL_DTMF_START", "2"), (1.02, "CALL_DTMF_START", "2")])
        self.assertEqual(r["digits"], "2")

    def test_digit_beats_speech(self):
        r = self.call(loud=(0.9, 1.3), plan=[(1.4, "CALL_DTMF_START", "7")])
        self.assertEqual((r["digits"], r["audio"]), ("7", None))

    def test_speech_until_pause(self):
        r = self.call(loud=(1.0, 1.8))
        self.assertEqual(r["digits"], "")
        self.assertGreater(len(r["audio"]) / RATE, 0.8)
        self.assertTrue(self.hung_up())
        self.assertEqual(self.leftovers, [])

    def test_speech_then_hung_up(self):
        r = self.call(loud=(1.0, 1.6), plan=[(1.7, "CALL_CLOSED", "")])
        self.assertIsNotNone(r["audio"])
        self.assertEqual(r["reason"], "hung up")
        self.assertFalse(self.hung_up())

    def test_silence(self):
        r = self.call()
        self.assertTrue(r["answered"])
        self.assertEqual((r["digits"], r["audio"]), ("", None))
        self.assertTrue(self.hung_up())

    def test_not_answered(self):
        r = self.call(pick_up=False)
        self.assertEqual((r["answered"], r["reason"]), (False, "not answered"))
        self.assertTrue(self.hung_up())


class RegistrationTest(unittest.TestCase):
    def test_registered(self):
        for data, expected in (("> sip:a@b  \x1b[32mOK \x1b[;m Server Expires 600s", True),
                               ("> sip:a@b  \x1b[31mERR\x1b[;m", False), ("> sip:a@b  zzz", False)):
            b = FakeBaresip(reginfo=data)
            self.assertEqual(phone.registered(b.port), expected)
            b.close()


class InputTest(unittest.TestCase):
    def test_read_text(self):
        self.assertEqual(read_text('{"text": " Olé "}'.encode(), "application/json"), ("Olé", True))
        self.assertEqual(read_text(b'{"text": "Hi", "wait": false}', "application/json"), ("Hi", False))
        self.assertEqual(read_text(b'"Hi"', "application/json"), ("Hi", True))
        self.assertEqual(read_text(b"Hi", "text/plain"), ("Hi", True))
        for bad in (b"{}", b'{"text": 5}', b'{"text": "  "}', b'{"text": "..."}', b"broken"):
            with self.assertRaises(ValueError):
                read_text(bad, "application/json")
        with self.assertRaises(ValueError):
            read_text(b"a" * 1001, "text/plain")

    def test_classify(self):
        self.assertEqual(classify("42."), ("number", "42"))
        self.assertEqual(classify("0 1 7"), ("number", "017"))
        self.assertEqual(classify("Yes, do that."), ("text", "Yes, do that."))
        self.assertEqual(classify("at 2 pm"), ("text", "at 2 pm"))
        self.assertEqual(classify(" "), ("none", ""))

    def test_config(self):
        good = {"token": "x" * 20, "sip_user": "pi", "sip_password": "pw", "target": "sip:me@example.org"}
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "config.json"
            path.write_text(json.dumps(good))
            self.assertEqual(config.load(path)["port"], 8792)
            for change in ({"token": "short"}, {"sip_password": "a;b"}, {"target": "me"}, {"sip_user": "my-pi"},
                           {"typo": 1}):
                path.write_text(json.dumps({**good, **change}))
                with self.assertRaises(ValueError):
                    config.load(path)


if __name__ == "__main__":
    unittest.main()
