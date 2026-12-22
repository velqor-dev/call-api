# Call API

Ein Raspberry Pi ruft dich über [Linphone](https://www.linphone.org) an, spricht einen beliebigen Text
und gibt deine Antwort zurück: als **Nummer** (Tasten) oder als **Text** (gesprochen).

Sprachausgabe (Piper) und Spracherkennung (Whisper) laufen lokal auf dem Pi. Nur der Anruf selbst geht
über einen SIP-Anbieter, hier `sip.linphone.org`.

```
Programm ──"Soll ich weitermachen?"──► Pi: Piper ► baresip ──► Linphone-App klingelt
Programm ◄──{"typ": "text", "antwort": "Ja, mach weiter."}── Pi: Tasten oder Whisper ◄── du
```

## Benutzen

```bash
curl http://<pi>:8792/anruf \
  -H "Authorization: Bearer <token>" \
  -H "Content-Type: application/json" \
  -d '{"text": "Der Server ist neu gestartet. Soll ich weitermachen?"}'
```

Der Text darf auch ohne JSON als `text/plain` kommen. Die Anfrage wartet, bis der Anruf vorbei ist:

```json
{"id": "…", "status": "fertig", "abgenommen": true, "typ": "nummer", "antwort": "1"}
```

| `typ` | `antwort` |
|---|---|
| `nummer` | Gedrückte Ziffern. Auch gesprochene Zahlen, wenn Whisper nur Ziffern erkennt. Immer als String, damit führende Nullen bleiben. |
| `text` | Was gesagt wurde |
| `keine` | leer: nicht abgenommen, aufgelegt oder nichts gesagt (`grund` nennt mehr, falls bekannt) |

**Im Anruf:** Nach dem Piepton sprechen, eine Pause beendet die Aufnahme. Oder Tasten drücken, auch schon
während der Ansage. `#` schließt die Eingabe sofort ab.

**Nicht warten:** Mit `"warten": false` kommt sofort eine `id`, das Ergebnis gibt es unter `GET /anruf/<id>`
(eine Stunde lang). Sinnvoll hinter Proxys mit kurzem Zeitlimit. `GET /status` zeigt den Dienststand.

Es läuft immer nur ein Anruf, weitere warten. Angerufen wird ausschließlich das `ziel` aus `config.json`.

## Einrichten

Gebaut für einen Raspberry Pi 5 mit Ubuntu 24.04 (64 Bit) und baresip 1.0.0.
Die automatischen Tests laufen dort durch, ein echter Anruf mit dieser Version steht noch aus.

1. Zwei kostenlose Linphone-Konten anlegen: eines für den Pi, eines für die App auf dem Handy.
2. Auf dem Pi:
   ```bash
   git clone https://github.com/velqor-dev/call-api.git
   cd call-api
   bash setup.sh
   nano config.json    # sip_user, sip_passwort, ziel
   sudo systemctl enable --now call-api
   ```
3. Der Token steht in `config.json`. Protokoll: `journalctl -u call-api -f`

Das Whisper-Modell wird beim ersten Start einmalig von Hugging Face geladen. Schneller, aber ungenauer:
`"whisper_modell": "base"`. Andere Stimmen gibt es bei
[piper-voices](https://huggingface.co/rhasspy/piper-voices): `.onnx` und `.onnx.json` nach `voices/` legen und
`stimme` anpassen.

## Sicherheit

- `config.json` enthält Token und SIP-Passwort und ist per `.gitignore` ausgeschlossen.
- Die API spricht unverschlüsseltes HTTP. Nur im Heimnetz, über ein VPN oder hinter einem HTTPS-Tunnel nutzen.
- Aufnahmen werden nach jedem Anruf gelöscht. Texte und Antworten stehen nicht im Protokoll.

## Tests

```bash
./venv/bin/python -m unittest discover -s tests
```

Ohne echten Anruf, mit einem nachgestellten baresip.

## Verwendete Software

Nichts davon liegt in diesem Repository, `setup.sh` lädt es von den jeweiligen Anbietern:
[Piper](https://github.com/OHF-voice/piper1-gpl) (GPL-3.0, läuft als eigenes Programm),
Stimme [Thorsten](https://github.com/thorstenMueller/Thorsten-Voice) (Datensatz CC0),
[faster-whisper](https://github.com/SYSTRAN/faster-whisper) (MIT),
[baresip](https://github.com/baresip/baresip) (BSD-3-Clause).

## Lizenz

MIT mit [Commons Clause](https://commonsclause.com): Jeder darf den Code nutzen, ändern und weitergeben, aber
nicht verkaufen. Der genaue Text steht in [LICENSE](LICENSE).
