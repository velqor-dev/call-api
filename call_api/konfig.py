"""Lädt config.json und ergänzt Standardwerte aus config.example.json."""

import json
import re
from pathlib import Path

BASIS = Path(__file__).resolve().parent.parent
LAUFZEIT = BASIS / "laufzeit"
PFLICHT = ("token", "sip_user", "sip_passwort", "ziel")


def laden(pfad: Path = BASIS / "config.json") -> dict:
    beispiel = json.loads((BASIS / "config.example.json").read_text(encoding="utf-8"))
    eigene = json.loads(pfad.read_text(encoding="utf-8"))
    for k in PFLICHT:
        if not eigene.get(k) or eigene[k] == beispiel[k]:
            raise ValueError(f"config.json: '{k}' ist noch nicht eingetragen")
    if len(eigene["token"]) < 20:
        raise ValueError("config.json: 'token' muss mindestens 20 Zeichen haben")
    cfg = {**beispiel, **eigene}
    for k in ("sip_user", "sip_passwort", "sip_domain", "ziel"):
        # Diese Werte landen in der baresip-Kontozeile bzw. im Wählbefehl.
        if re.search(r"[\s;<>\"]", cfg[k]):
            raise ValueError(f"config.json: '{k}' enthält ein nicht erlaubtes Zeichen")
    return cfg
