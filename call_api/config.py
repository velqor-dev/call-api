"""Loads config.json and fills in defaults from config.example.json."""

import json
import re
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
RUNTIME = BASE / "runtime"
REQUIRED = ("token", "sip_user", "sip_password", "target")


def load(path: Path = BASE / "config.json") -> dict:
    example = json.loads((BASE / "config.example.json").read_text(encoding="utf-8"))
    own = json.loads(path.read_text(encoding="utf-8"))
    unknown = sorted(set(own) - set(example))
    if unknown:
        raise ValueError(f"config.json: unknown keys: {', '.join(unknown)}")
    for k in REQUIRED:
        if not own.get(k) or own[k] == example[k]:
            raise ValueError(f"config.json: '{k}' has not been filled in yet")
    if len(own["token"]) < 20:
        raise ValueError("config.json: 'token' must have at least 20 characters")
    cfg = {**example, **own}
    for k in ("sip_user", "sip_password", "sip_domain", "target"):
        # These values end up in the baresip account line or the dial command.
        if re.search(r"[\s;<>\"]", cfg[k]):
            raise ValueError(f"config.json: '{k}' contains a character that is not allowed")
    if not re.fullmatch(r"sips?:[^@]+@.+", cfg["target"]):
        raise ValueError("config.json: 'target' must look like sip:name@sip.linphone.org")
    return cfg
