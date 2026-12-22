#!/usr/bin/env bash
# Einrichtung auf Raspberry Pi OS / Ubuntu (64 Bit). Mehrfach ausführbar.
set -euo pipefail
cd "$(dirname "$0")"
ORDNER="$PWD"

sudo apt-get update
sudo apt-get install -y baresip-core ffmpeg python3-venv curl

[ -d venv ] || python3 -m venv venv
./venv/bin/pip install -r requirements.txt

STIMME=de_DE-thorsten-medium
URL=https://huggingface.co/rhasspy/piper-voices/resolve/main/de/de_DE/thorsten/medium
mkdir -p voices
for datei in "$STIMME.onnx" "$STIMME.onnx.json"; do
  if [ ! -f "voices/$datei" ]; then
    curl -fL -o "voices/$datei.teil" "$URL/$datei"
    mv "voices/$datei.teil" "voices/$datei"
  fi
done

if [ ! -f config.json ]; then
  (umask 077; ./venv/bin/python - <<'PY'
import json, secrets
c = json.load(open("config.example.json", encoding="utf-8"))
c["token"] = secrets.token_urlsafe(32)
json.dump(c, open("config.json", "w", encoding="utf-8"), indent=2, ensure_ascii=False)
PY
  )
  echo "config.json angelegt (mit zufälligem Token)."
fi

sudo tee /etc/systemd/system/call-api.service >/dev/null <<UNIT
[Unit]
Description=Call API (Text rein, Linphone-Anruf, Antwort raus)
After=network-online.target
Wants=network-online.target

[Service]
User=$(id -un)
WorkingDirectory=$ORDNER
ExecStart="$ORDNER/venv/bin/python" -m call_api
Environment=PYTHONUNBUFFERED=1
Restart=on-failure
RestartSec=10
TimeoutStopSec=10

[Install]
WantedBy=multi-user.target
UNIT
sudo systemctl daemon-reload

echo
echo "Fertig. Jetzt in config.json sip_user, sip_passwort und ziel eintragen, dann:"
echo "  sudo systemctl enable --now call-api"
