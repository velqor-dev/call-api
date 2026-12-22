"""HTTP-API: Text rein, Anruf, Antwort raus.  Start: python -m call_api

POST /anruf        {"text": "..."} oder reiner Text  -> wartet auf das Ergebnis
POST /anruf        {"text": "...", "warten": false}  -> liefert sofort eine id
GET  /anruf/{id}   Stand oder Ergebnis
GET  /status       Dienststand
Jede Anfrage braucht den Header  Authorization: Bearer <token>
"""

import asyncio
import contextlib
import hmac
import json
import queue
import threading
import time
import uuid

import uvicorn
from starlette.applications import Starlette
from starlette.responses import JSONResponse
from starlette.routing import Route

from . import konfig, sprache, telefon

MAX_TEXT = 1000
MAX_WARTEND = 10
FERTIG = ("fertig", "fehler")


def log(*a):
    print(time.strftime("%H:%M:%S"), *a, flush=True)


class Anrufe:
    """Warteschlange: es läuft immer nur ein Anruf."""

    def __init__(self, cfg: dict):
        self.cfg = cfg
        self.whisper = sprache.Whisper(cfg["whisper_modell"], cfg["sprache"])
        self.auftraege: dict[str, dict] = {}
        self.schlange: queue.Queue[str] = queue.Queue(MAX_WARTEND)

    def neu(self, text: str) -> str:
        aid = uuid.uuid4().hex
        self.auftraege[aid] = {"id": aid, "status": "wartet", "text": text}
        try:
            self.schlange.put_nowait(aid)
        except queue.Full:
            del self.auftraege[aid]
            raise
        return aid

    def ansicht(self, aid: str) -> dict:
        return {k: v for k, v in self.auftraege[aid].items() if k not in ("text", "beendet")}

    def ausfuehren(self, a: dict) -> dict:
        a["status"] = "erzeugt sprache"
        pcm = sprache.sprechen(a["text"], konfig.BASIS / self.cfg["stimme"]) + sprache.piepton()
        a["status"] = "ruft an"
        e = telefon.anrufen(self.cfg, konfig.LAUFZEIT, pcm, sprache.sprachabschnitte, log)
        typ, antwort = "keine", ""
        if e["ziffern"]:
            typ, antwort = "nummer", e["ziffern"]
        elif e["audio"] is not None:
            a["status"] = "erkennt sprache"
            t = time.monotonic()
            typ, antwort = sprache.einordnen(self.whisper.erkennen(e["audio"]))
            log(f"Whisper: {len(e['audio']) / sprache.RATE:.1f} s Ton in {time.monotonic() - t:.1f} s")
        erg = {"abgenommen": e["abgenommen"], "typ": typ, "antwort": antwort}
        if e["grund"]:
            erg["grund"] = e["grund"]
        return erg

    def arbeiter(self):
        while True:
            a = self.auftraege[self.schlange.get()]
            try:
                erg = self.ausfuehren(a)
                a.update(erg)
                a["status"] = "fertig"
                log(f"Anruf {a['id'][:8]}: abgenommen={erg['abgenommen']} typ={erg['typ']}")
            except Exception as ex:  # noqa: BLE001 - der Arbeiter darf nie sterben
                log(f"Anruf {a['id'][:8]} fehlgeschlagen: {type(ex).__name__}: {ex}")
                a["fehler"] = f"{type(ex).__name__}: {ex}"
                a["status"] = "fehler"
            a["beendet"] = time.monotonic()
            grenze = time.monotonic() - 3600
            for k in [k for k, v in self.auftraege.items() if v.get("beendet", grenze) < grenze]:
                del self.auftraege[k]


def text_lesen(roh: bytes, inhaltstyp: str) -> tuple[str, bool]:
    """-> (text, warten). Nimmt JSON {"text": ...}, einen JSON-String oder reinen Text."""
    inhalt = roh.decode("utf-8")
    warten = True
    if "json" in inhaltstyp:
        inhalt = json.loads(inhalt)
        if isinstance(inhalt, dict):
            warten = inhalt.get("warten", True) is not False
            inhalt = inhalt.get("text")
    if not isinstance(inhalt, str) or not any(z.isalnum() for z in inhalt):
        raise ValueError("text fehlt oder ist leer")
    if len(inhalt) > MAX_TEXT:
        raise ValueError(f"text ist zu lang (höchstens {MAX_TEXT} Zeichen)")
    return inhalt.strip(), warten


def app_bauen(cfg: dict, anrufe: Anrufe, baresip=None) -> Starlette:
    def geschuetzt(f):
        async def huelle(request):
            kopf = request.headers.get("authorization", "").encode()
            if not hmac.compare_digest(kopf, f"Bearer {cfg['token']}".encode()):
                return JSONResponse({"fehler": "nicht autorisiert"}, status_code=401)
            return await f(request)
        return huelle

    @geschuetzt
    async def neu(request):
        roh = b""
        async for teil in request.stream():
            roh += teil
            if len(roh) > 20_000:
                return JSONResponse({"fehler": "Anfrage zu groß"}, status_code=413)
        try:
            text, warten = text_lesen(roh, request.headers.get("content-type", ""))
        except ValueError as ex:
            return JSONResponse({"fehler": str(ex)}, status_code=400)
        try:
            aid = anrufe.neu(text)
        except queue.Full:
            return JSONResponse({"fehler": "zu viele wartende Anrufe"}, status_code=429)
        while warten and anrufe.auftraege[aid]["status"] not in FERTIG:
            await asyncio.sleep(0.2)
        a = anrufe.ansicht(aid)
        return JSONResponse(a, status_code=500 if a["status"] == "fehler" else 200 if warten else 202)

    @geschuetzt
    async def stand(request):
        aid = request.path_params["aid"]
        if aid not in anrufe.auftraege:
            return JSONResponse({"fehler": "unbekannte id"}, status_code=404)
        return JSONResponse(anrufe.ansicht(aid))

    @geschuetzt
    async def status(_):
        return JSONResponse({"baresip": bool(baresip and baresip.laeuft()),
                             "wartend": anrufe.schlange.qsize()})

    @contextlib.asynccontextmanager
    async def lebenszeit(_):
        if baresip:
            baresip.start()
        threading.Thread(target=anrufe.arbeiter, daemon=True).start()
        yield
        if baresip:
            baresip.stop()

    return Starlette(lifespan=lebenszeit, routes=[
        Route("/anruf", neu, methods=["POST"]),
        Route("/anruf/{aid}", stand),
        Route("/status", status),
    ])


def main():
    cfg = konfig.laden()
    if not (konfig.BASIS / cfg["stimme"]).exists():
        raise SystemExit(f"Stimme fehlt: {cfg['stimme']} (setup.sh ausführen)")
    anrufe = Anrufe(cfg)
    threading.Thread(target=anrufe.whisper.laden, daemon=True).start()
    app = app_bauen(cfg, anrufe, telefon.BaresipDienst(cfg, konfig.LAUFZEIT, log))
    uvicorn.run(app, host=cfg["host"], port=cfg["port"], log_level="warning")


if __name__ == "__main__":
    main()
