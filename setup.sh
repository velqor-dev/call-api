#!/usr/bin/env bash
# Setup for Ubuntu / Raspberry Pi OS (64 bit). Safe to run more than once.
#
#   bash setup.sh                                  English voice
#   bash setup.sh --voice de_DE-thorsten-medium    another Piper voice (also sets the language)
#   bash setup.sh --no-service                     do not install the systemd service
set -euo pipefail
cd "$(dirname "$0")"
DIR="$PWD"

VOICE=""
SERVICE=1
while [ $# -gt 0 ]; do
  case "$1" in
    --voice) VOICE="${2:?--voice needs a name}"; shift 2 ;;
    --no-service) SERVICE=0; shift ;;
    *) echo "Unknown option: $1" >&2; exit 2 ;;
  esac
done
if [ -n "$VOICE" ] && ! [[ "$VOICE" =~ ^[a-z]+_[A-Z]+-[A-Za-z0-9_]+-(x_low|low|medium|high)$ ]]; then
  echo "Voice must look like en_US-ljspeech-medium" >&2; exit 2
fi

echo "== System packages"
sudo apt-get update -q
sudo apt-get install -y -q baresip-core ffmpeg python3-venv curl

echo "== Python packages"
[ -d venv ] || python3 -m venv venv
./venv/bin/pip install -q -r requirements.txt

echo "== config.json"
MODULES="$(dirname "$(dpkg -L baresip-core | grep '/ctrl_tcp\.so$' | head -n 1)")"
(umask 077; VOICE="$VOICE" MODULES="$MODULES" ./venv/bin/python - <<'PY'
import json, os, secrets
new = not os.path.exists("config.json")
c = json.load(open("config.example.json" if new else "config.json", encoding="utf-8"))
if new:
    c["token"] = secrets.token_urlsafe(32)
    c["baresip_modules"] = os.environ["MODULES"]
if os.environ["VOICE"]:
    c["voice"] = f"voices/{os.environ['VOICE']}.onnx"
    c["language"] = os.environ["VOICE"].split("_")[0]
with open("config.json", "w", encoding="utf-8") as f:
    json.dump(c, f, indent=2, ensure_ascii=False)
print("created with a random token" if new else "kept existing file")
PY
)

echo "== Voice (Piper)"
setting() { ./venv/bin/python -c 'import json,sys; e=json.load(open("config.example.json")); e.update(json.load(open("config.json"))); print(e[sys.argv[1]])' "$1"; }
NAME="$(basename "$(setting voice)" .onnx)"
LOCALE="${NAME%%-*}"; REST="${NAME#*-}"; SPEAKER="${REST%-*}"; QUALITY="${REST##*-}"
URL="https://huggingface.co/rhasspy/piper-voices/resolve/main/${LOCALE%%_*}/$LOCALE/$SPEAKER/$QUALITY"
mkdir -p voices
for file in "$NAME.onnx" "$NAME.onnx.json"; do
  if [ ! -f "voices/$file" ]; then
    curl -fsSL -o "voices/$file.part" "$URL/$file"
    mv "voices/$file.part" "voices/$file"
  fi
done
echo "$NAME"

echo "== Speech recognition (Whisper)"
./venv/bin/python -c 'import sys; from faster_whisper import download_model; download_model(sys.argv[1])' "$(setting whisper_model)"
setting whisper_model

if [ "$SERVICE" = 1 ]; then
  echo "== systemd service"
  sudo tee /etc/systemd/system/call-api.service >/dev/null <<UNIT
[Unit]
Description=Call API (text in, Linphone call, answer out)
After=network-online.target
Wants=network-online.target

[Service]
User=$(id -un)
WorkingDirectory=$DIR
ExecStart="$DIR/venv/bin/python" -m call_api
Environment=PYTHONUNBUFFERED=1
Restart=on-failure
RestartSec=10
TimeoutStopSec=10

[Install]
WantedBy=multi-user.target
UNIT
  sudo systemctl daemon-reload
fi

cat <<'TXT'

Setup finished. Next:
  1. Enter sip_user, sip_password and target in config.json
  2. ./venv/bin/python -m call_api --check
  3. sudo systemctl enable --now call-api
TXT
