# Call API

A Raspberry Pi calls you on your phone, speaks any text you send it and returns your answer: as a **number**
(keys you pressed) or as **text** (what you said).

Text-to-speech and speech recognition run locally on the Pi. Only the call itself goes through a SIP provider,
the free service `sip.linphone.org`. No phone number and no SIM card are needed, the call arrives in the
Linphone app.

```
your program --"Shall I continue?"--> Pi: Piper > baresip --> Linphone app rings
your program <-{"type": "text", "answer": "Yes, go on."}- Pi: keys or Whisper <-- you
```

> **Building this with an AI assistant?** Give it this repository. [AGENTS.md](AGENTS.md) contains the exact
> steps, checks and the few things only you can do.

## What you need

| What | Which one | Where |
|---|---|---|
| Computer | Raspberry Pi 5 with a 64-bit system (built on Ubuntu 24.04, 16 GB RAM) | |
| Phone app | **Linphone** (free) | [iPhone](https://apps.apple.com/app/linphone/id360065638) · [Android](https://play.google.com/store/apps/details?id=org.linphone) |
| Two SIP accounts | Free Linphone accounts: one for the Pi, one for your phone | [subscribe.linphone.org/register/email](https://subscribe.linphone.org/register/email) |
| Voice model | **Piper**, default voice `en_US-ljspeech-medium` | downloaded by `setup.sh` |
| Speech recognition model | **Whisper `small`** (via faster-whisper) | downloaded by `setup.sh` |
| SIP client on the Pi | **baresip** | installed by `setup.sh` |

No API key and no Hugging Face account are needed. No large language model is involved.

## Setup

### 1. Create two Linphone accounts

Open [subscribe.linphone.org/register/email](https://subscribe.linphone.org/register/email) and register twice,
for example `my-home-pi` and `my-phone`. Usernames are lowercase. If the site does not accept the same email
address twice, use a second one. If you receive a confirmation email, confirm it.

An account named `my-phone` has the SIP address `sip:my-phone@sip.linphone.org`.

### 2. Set up the app on your phone

Install Linphone from the table above, sign in with the **phone** account and allow **notifications** and the
**microphone**. Without notifications the phone does not ring while the app is closed.

### 3. Install on the Pi

```bash
git clone https://github.com/velqor-dev/call-api.git
cd call-api
bash setup.sh
```

For another language, name a Piper voice. This also sets the language for speech recognition:

```bash
bash setup.sh --voice de_DE-thorsten-medium
```

### 4. Enter the accounts

`setup.sh` created `config.json` with a random `token`. Open it with `nano config.json` and fill in:

| Key | Value |
|---|---|
| `sip_user` | username of the **Pi** account, e.g. `my-home-pi` |
| `sip_password` | password of the **Pi** account (without spaces, `;`, `"`, `<` or `>`) |
| `target` | address of the **phone** account, e.g. `sip:my-phone@sip.linphone.org` |

### 5. Check and start

```bash
./venv/bin/python -m call_api --check
sudo systemctl enable --now call-api
```

`--check` tests the configuration, voice and speech recognition without making a call.

### 6. First call

```bash
TOKEN=$(./venv/bin/python -c 'import json; print(json.load(open("config.json"))["token"])')
curl http://127.0.0.1:8792/status -H "Authorization: Bearer $TOKEN"
curl http://127.0.0.1:8792/call -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" -d '{"text": "Hello, this is your Raspberry Pi. Can you hear me?"}'
```

`/status` must show `"sip_registered": true` before you call.

**During the call:** speak after the beep, a pause ends the recording. Or press keys, even while the message is
still playing; `#` finishes the input immediately.

## API

Every request needs the header `Authorization: Bearer <token>`.

### `POST /call`

Body: `{"text": "..."}` as JSON, or the bare text as `text/plain`. At most 1000 characters.
The request waits until the call is over:

```json
{"id": "...", "status": "done", "answered": true, "type": "number", "answer": "1"}
```

| `type` | `answer` |
|---|---|
| `number` | Digits pressed, or a spoken number if Whisper writes it as digits only. Always a string, so leading zeros survive. |
| `text` | What was said |
| `none` | Empty: not answered or nothing said |

`reason` is added when the call was not answered or was hung up on the phone.

With `{"text": "...", "wait": false}` you get an `id` immediately (HTTP 202) and fetch the result from
`GET /call/<id>`. Use this behind proxies with a short time limit.

`status` is one of `queued`, `synthesizing`, `calling`, `transcribing`, `done`, `error`.
Results are kept for one hour after the call, in memory only.

| HTTP | Meaning |
|---|---|
| 400 | text missing, empty or too long |
| 401 | wrong or missing token |
| 404 | unknown id |
| 429 | more than 10 calls waiting |
| 500 | the call failed, see `error` |

### `GET /status`

```json
{"baresip_running": true, "sip_registered": true, "queued": 0}
```

`sip_registered` is `null` while a call is running.

### Python example

```python
import json, urllib.request

def ask(text, url="http://192.0.2.10:8792/call", token="<token>"):
    request = urllib.request.Request(url, json.dumps({"text": text}).encode(),
                                     {"Authorization": f"Bearer {token}", "Content-Type": "application/json"})
    with urllib.request.urlopen(request, timeout=600) as response:
        return json.load(response)

result = ask("The backup failed. Press 1 to retry or 2 to skip.")
if result["type"] == "number" and result["answer"] == "1":
    print("retrying")
```

Only one call runs at a time, further ones wait. The API can only call the `target` from `config.json`.

## Models

**Voice (Piper).** Listen to the voices at [piper-samples](https://rhasspy.github.io/piper-samples/), then run
`bash setup.sh --voice <name>` and `sudo systemctl restart call-api`. Names look like
`<locale>-<speaker>-<quality>`; `medium` is a good choice for a Pi. Files come from
[rhasspy/piper-voices](https://huggingface.co/rhasspy/piper-voices). To use your own Piper model, put
`name.onnx` and `name.onnx.json` into `voices/` and set `voice` and `language` in `config.json`.

**Speech recognition (Whisper).** Set `whisper_model` in `config.json`:

| Model | |
|---|---|
| `tiny`, `base` | faster, less accurate |
| `small` | default. Took 9 to 12 s for a short answer on a Raspberry Pi 5 |
| `medium` and larger | not tested on a Pi, expect long waits |

`language` is the two-letter code of the spoken language, e.g. `en` or `de`.

## Troubleshooting

Logs: `journalctl -u call-api -f`. After changing `config.json`: `sudo systemctl restart call-api`.

| Problem | What to do |
|---|---|
| `sip_registered` is `false` | Wait 10 s after starting. Then check `sip_user` and `sip_password` by signing in at [subscribe.linphone.org](https://subscribe.linphone.org) |
| The phone does not ring | Is the app signed in with the account in `target`? Are notifications allowed? Open the app once and try again |
| The call ends immediately | In the Linphone app, set media encryption to SRTP. The Pi only accepts encrypted calls |
| Baresip modules missing | Set `baresip_modules` to the folder shown by `dpkg -L baresip-core \| grep ctrl_tcp.so` |
| A key is counted twice | Raise `digit_debounce_s`; the log shows the gap between keys |
| Address already in use | Change `port`, `sip_port` or `ctrl_port` |

## Security

- `config.json` contains the token and the SIP password. It is excluded by `.gitignore`; never publish it.
- The API uses plain HTTP. Use it only in your home network, over a VPN or behind an HTTPS tunnel.
- Recordings are deleted after every call. Texts and answers are not logged.

## Tests

```bash
./venv/bin/python -m unittest discover -s tests
```

They use a fake baresip and make no call. They pass on the Pi; a real call with this version is still pending.

## Third-party software

None of it is part of this repository, `setup.sh` downloads it from the respective sources:
[Piper](https://github.com/OHF-voice/piper1-gpl) (GPL-3.0, runs as a separate program),
the voice [LJ Speech](https://keithito.com/LJ-Speech-Dataset/) (public domain) or
[Thorsten](https://github.com/thorstenMueller/Thorsten-Voice) (CC0),
[faster-whisper](https://github.com/SYSTRAN/faster-whisper) (MIT),
[baresip](https://github.com/baresip/baresip) (BSD-3-Clause). Other voices have their own licenses, see their
`MODEL_CARD`.

## License

MIT with the [Commons Clause](https://commonsclause.com): everyone may use, change and share the code, but not
sell it. See [LICENSE](LICENSE) for the exact terms.
