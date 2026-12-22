"""HTTP API: text in, phone call, answer out.

python -m call_api           start the service
python -m call_api --check   test everything except the call itself

POST /call        {"text": "..."} or plain text   -> waits for the result
POST /call        {"text": "...", "wait": false}  -> returns an id immediately
GET  /call/{id}   state or result
GET  /status      service state
Every request needs the header  Authorization: Bearer <token>
"""

import asyncio
import contextlib
import hmac
import json
import queue
import shutil
import sys
import threading
import time
import uuid

import numpy as np
import uvicorn
from starlette.applications import Starlette
from starlette.responses import JSONResponse
from starlette.routing import Route

from . import config, phone, speech

MAX_TEXT = 1000
MAX_QUEUED = 10
FINAL = ("done", "error")


def log(*a):
    print(time.strftime("%H:%M:%S"), *a, flush=True)


class Calls:
    """Queue: only one call runs at a time."""

    def __init__(self, cfg: dict):
        self.cfg = cfg
        self.whisper = speech.Whisper(cfg["whisper_model"], cfg["language"])
        self.jobs: dict[str, dict] = {}
        self.queue: queue.Queue[str] = queue.Queue(MAX_QUEUED)
        self.phone_lock = threading.Lock()  # baresip accepts only one control connection

    def add(self, text: str) -> str:
        cid = uuid.uuid4().hex
        self.jobs[cid] = {"id": cid, "status": "queued", "text": text}
        try:
            self.queue.put_nowait(cid)
        except queue.Full:
            del self.jobs[cid]
            raise
        return cid

    def view(self, cid: str) -> dict:
        return {k: v for k, v in self.jobs[cid].items() if k not in ("text", "finished")}

    def registered(self) -> bool | None:
        """None while a call is running."""
        if not self.phone_lock.acquire(blocking=False):
            return None
        try:
            return phone.registered(self.cfg["ctrl_port"])
        finally:
            self.phone_lock.release()

    def run(self, job: dict) -> dict:
        job["status"] = "synthesizing"
        pcm = speech.synthesize(job["text"], config.BASE / self.cfg["voice"]) + speech.beep()
        job["status"] = "calling"
        with self.phone_lock:
            r = phone.call(self.cfg, config.RUNTIME, pcm, speech.speech_segments, log)
        kind, answer = "none", ""
        if r["digits"]:
            kind, answer = "number", r["digits"]
        elif r["audio"] is not None:
            job["status"] = "transcribing"
            t = time.monotonic()
            kind, answer = speech.classify(self.whisper.transcribe(r["audio"]))
            log(f"Whisper: {len(r['audio']) / speech.RATE:.1f} s of audio in {time.monotonic() - t:.1f} s")
        result = {"answered": r["answered"], "type": kind, "answer": answer}
        if r["reason"]:
            result["reason"] = r["reason"]
        return result

    def worker(self):
        while True:
            job = self.jobs[self.queue.get()]
            try:
                result = self.run(job)
                job.update(result)
                job["status"] = "done"
                log(f"call {job['id'][:8]}: answered={result['answered']} type={result['type']}")
            except Exception as ex:  # noqa: BLE001 - the worker must never die
                log(f"call {job['id'][:8]} failed: {type(ex).__name__}: {ex}")
                job["error"] = f"{type(ex).__name__}: {ex}"
                job["status"] = "error"
            job["finished"] = time.monotonic()
            limit = time.monotonic() - 3600
            for k in [k for k, v in self.jobs.items() if v.get("finished", limit) < limit]:
                del self.jobs[k]


def read_text(raw: bytes, content_type: str) -> tuple[str, bool]:
    """-> (text, wait). Accepts JSON {"text": ...}, a JSON string or plain text."""
    body = raw.decode("utf-8")
    wait = True
    if "json" in content_type:
        body = json.loads(body)
        if isinstance(body, dict):
            wait = body.get("wait", True) is not False
            body = body.get("text")
    if not isinstance(body, str) or not any(c.isalnum() for c in body):
        raise ValueError("text is missing or empty")
    if len(body) > MAX_TEXT:
        raise ValueError(f"text is too long (at most {MAX_TEXT} characters)")
    return body.strip(), wait


def build_app(cfg: dict, calls: Calls, baresip=None) -> Starlette:
    def protected(f):
        async def wrapper(request):
            header = request.headers.get("authorization", "").encode()
            if not hmac.compare_digest(header, f"Bearer {cfg['token']}".encode()):
                return JSONResponse({"error": "unauthorized"}, status_code=401)
            return await f(request)
        return wrapper

    @protected
    async def new_call(request):
        raw = b""
        async for chunk in request.stream():
            raw += chunk
            if len(raw) > 20_000:
                return JSONResponse({"error": "request too large"}, status_code=413)
        try:
            text, wait = read_text(raw, request.headers.get("content-type", ""))
        except ValueError as ex:
            return JSONResponse({"error": str(ex)}, status_code=400)
        try:
            cid = calls.add(text)
        except queue.Full:
            return JSONResponse({"error": "too many queued calls"}, status_code=429)
        while wait and calls.jobs[cid]["status"] not in FINAL:
            await asyncio.sleep(0.2)
        job = calls.view(cid)
        return JSONResponse(job, status_code=500 if job["status"] == "error" else 200 if wait else 202)

    @protected
    async def get_call(request):
        cid = request.path_params["cid"]
        if cid not in calls.jobs:
            return JSONResponse({"error": "unknown id"}, status_code=404)
        return JSONResponse(calls.view(cid))

    @protected
    async def status(_):
        return JSONResponse({"baresip_running": bool(baresip and baresip.running()),
                             "sip_registered": await asyncio.to_thread(calls.registered),
                             "queued": calls.queue.qsize()})

    @contextlib.asynccontextmanager
    async def lifespan(_):
        if baresip:
            baresip.start()
        threading.Thread(target=calls.worker, daemon=True).start()
        yield
        if baresip:
            baresip.stop()

    return Starlette(lifespan=lifespan, routes=[
        Route("/call", new_call, methods=["POST"]),
        Route("/call/{cid}", get_call),
        Route("/status", status),
    ])


def check() -> int:
    """Tests config, programs, voice and speech recognition without making a call."""
    failed = 0

    def step(name, f):
        nonlocal failed
        try:
            print(f"PASS  {name}: {f()}", flush=True)
        except Exception as ex:  # noqa: BLE001
            failed += 1
            print(f"FAIL  {name}: {ex}", flush=True)

    cfg = {**json.loads((config.BASE / "config.example.json").read_text(encoding="utf-8"))}

    def step_config():
        cfg.update(config.load())
        return "complete"

    def step_programs():
        missing = [p for p in ("baresip", "ffmpeg") if not shutil.which(p)]
        if missing:
            raise RuntimeError("not installed: " + ", ".join(missing))
        return "baresip and ffmpeg found"

    def step_modules():
        missing = phone.missing_modules(cfg["baresip_modules"])
        if missing:
            raise RuntimeError(f"missing in {cfg['baresip_modules']}: {', '.join(missing)}")
        return "all found"

    pcm = b""

    def step_voice():
        nonlocal pcm
        t = time.monotonic()
        pcm = speech.synthesize("1 2 3 4 5", config.BASE / cfg["voice"])
        return f"{cfg['voice']}, {time.monotonic() - t:.1f} s"

    def step_whisper():
        if not pcm:
            raise RuntimeError("skipped, no audio from the voice")
        audio = np.frombuffer(pcm, "<i2").astype(np.float32) / 32768
        whisper = speech.Whisper(cfg["whisper_model"], cfg["language"])
        whisper.load()
        t = time.monotonic()
        text = whisper.transcribe(audio)
        if not text:
            raise RuntimeError("nothing recognized")
        return f"{cfg['whisper_model']} heard {text!r} (spoken: 1 2 3 4 5), {time.monotonic() - t:.1f} s"

    step("config.json", step_config)
    step("programs", step_programs)
    step("baresip modules", step_modules)
    step("voice (Piper)", step_voice)
    step("speech recognition (Whisper)", step_whisper)
    print("All checks passed." if not failed else f"{failed} check(s) failed.")
    return 1 if failed else 0


def main():
    if sys.argv[1:] == ["--check"]:
        raise SystemExit(check())
    if sys.argv[1:]:
        raise SystemExit(__doc__)
    try:
        cfg = config.load()
    except (OSError, ValueError) as ex:
        raise SystemExit(f"Cannot start: {ex}") from None
    if not (config.BASE / cfg["voice"]).exists():
        raise SystemExit(f"Voice is missing: {cfg['voice']} (run setup.sh)")
    calls = Calls(cfg)
    threading.Thread(target=calls.whisper.load, daemon=True).start()
    app = build_app(cfg, calls, phone.BaresipService(cfg, config.RUNTIME, log))
    uvicorn.run(app, host=cfg["host"], port=cfg["port"], log_level="warning")


if __name__ == "__main__":
    main()
