# Instructions for AI agents

Goal: a service on a Raspberry Pi that takes a text, calls the user through Linphone, speaks the text and
returns the pressed digits or the spoken answer. Everything is already implemented. Your job is usually to
install it, not to rewrite it. [README.md](README.md) has the full reference.

## Only the user can do this

Ask for these first, all at once:

1. Create **two** free accounts at https://subscribe.linphone.org/register/email, one for the Pi and one for the
   phone. Do not create accounts on the user's behalf.
2. Install the **Linphone** app
   ([iPhone](https://apps.apple.com/app/linphone/id360065638),
   [Android](https://play.google.com/store/apps/details?id=org.linphone)), sign in with the phone account, allow
   notifications and microphone.
3. Tell you both usernames (not the password), the spoken language, and how to reach the Pi (e.g. SSH).
4. Type the password of the Pi account into `config.json` on the Pi. Do not ask for it in the chat and do not
   print `config.json`.

## Installation

Run on the Pi (64-bit Ubuntu or Raspberry Pi OS, user with sudo, internet access). Every step has a check; do
not continue while it fails.

1. `git clone https://github.com/velqor-dev/call-api.git && cd call-api`
2. `bash setup.sh --voice <voice>` with a voice for the user's language, e.g. `en_US-ljspeech-medium` or
   `de_DE-thorsten-medium`. Others: https://huggingface.co/rhasspy/piper-voices.
   Check: it ends with `Setup finished`.
3. Set `sip_user` and `target` in `config.json`; the user enters `sip_password`.
   `target` is `sip:<phone username>@sip.linphone.org`. Keep the generated `token`.
4. `./venv/bin/python -m call_api --check`
   Check: `All checks passed.`
5. `sudo systemctl enable --now call-api`, wait 10 s, then request `/status`:
   ```bash
   TOKEN=$(./venv/bin/python -c 'import json; print(json.load(open("config.json"))["token"])')
   curl -s http://127.0.0.1:8792/status -H "Authorization: Bearer $TOKEN"
   ```
   Check: `"baresip_running": true` and `"sip_registered": true`.
6. **Ask the user before every test call**, their phone will ring. Then:
   ```bash
   curl -s http://127.0.0.1:8792/call -H "Authorization: Bearer $TOKEN" \
     -H "Content-Type: application/json" -d '{"text": "Test call. Please press 1 2 3."}'
   ```
   Check: `"type": "number"`, `"answer": "123"`. Repeat with a spoken answer and expect `"type": "text"`.

If something fails, see "Troubleshooting" in the README and `journalctl -u call-api -n 50`.

## Code map

| File | Content |
|---|---|
| `call_api/__main__.py` | HTTP API, call queue, `--check` |
| `call_api/phone.py` | baresip process and configuration, state machine of one call |
| `call_api/speech.py` | Piper, Whisper, pause detection, number or text |
| `call_api/config.py` | loads and validates `config.json` |
| `config.example.json` | all settings with their defaults |
| `setup.sh` | packages, models, `config.json`, systemd service |
| `tests/test_call_api.py` | tests with a fake baresip, no call |

Flow: `POST /call` → queue → Piper creates the audio → baresip dials → message and beep → digits or speech until
a pause → Whisper → JSON.

## Rules when changing code

- Run `./venv/bin/python -m unittest discover -s tests` afterwards.
- Never commit `config.json`, `runtime/`, `voices/` or recordings. Never log digits, texts or answers.
- baresip accepts only one control connection; a second one cuts off the first. Hold `Calls.phone_lock`.
- Create the audio before dialing, so a failure never leads to a silent call.
- The call target comes from `config.json` only. Do not let API clients choose it.
- Piper is GPL-3.0: keep running it as a separate program instead of importing it.
