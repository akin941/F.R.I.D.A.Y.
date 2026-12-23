# Runbook — local voice (speech server, models, env, verification)

Phase 6 branch 1 (`feat/p6-speech-gateway`, ADR-011). Speech-to-text
(faster-whisper) and text-to-speech (Piper) run **on the owner's Mac, next
to Ollama**, behind one OpenAI-compatible HTTP server. The backend imports
no speech library; it talks to the server through the gateway's
`openai_compatible` adapter (`/v1/audio/transcriptions`,
`/v1/audio/speech`). Audio is never written to disk by Friday.

Later branches extend this runbook: wake-word models (`make voice-models`,
branch 4) and recording/running the Turkish evaluation set (branch 3a).

## 1. Install and run the speech server (host, not Docker)

Preferred server: **speaches** (formerly `faster-whisper-server`), which
serves faster-whisper for STT and Piper (and Kokoro) for TTS. Confirm the
current release, licence and whether Piper voices are still served before
installing (brief, step 0 spike — owner step).

```bash
# On the Mac (not in the Django image). Pinned and measured 2026-11-27
# (Phase 6 brief, "Step 0 on the Mac"): speaches v0.9.0-rc.3, MIT.
D="$HOME/Library/Application Support/Friday/speaches"
git clone --depth 1 --branch v0.9.0-rc.3 https://github.com/speaches-ai/speaches.git "$D"
cd "$D" && uvx --from 'uv~=0.8.14' uv sync --frozen --no-dev --python 3.12

# Loopback only; keyed with the VOICE_API_KEY placeholder; no web UI;
# CoreML off (onnxruntime's CoreML provider segfaults in Piper on the Mac).
# Docker Desktop still reaches it as host.docker.internal:8000.
mkdir -p "$HOME/Library/Logs/Friday"
cd "$D" && API_KEY=voice-local ENABLE_UI=false \
  UNSTABLE_ORT_OPTS__EXCLUDE_PROVIDERS='["TensorrtExecutionProvider","CoreMLExecutionProvider"]' \
  nohup .venv/bin/uvicorn --factory --host 127.0.0.1 --port 8000 speaches.main:create_app \
  > "$HOME/Library/Logs/Friday/speaches.log" 2>&1 &
```

It does not start at login; start it again after a reboot (a launchd
agent is a later owner choice). `make friday` starts it the same way
(`docs/runbooks/friday-start.md`).

Pull the models through the server (speaches downloads from Hugging Face on
first use or via its model API):

- STT: a faster-whisper model, e.g. `Systran/faster-whisper-small`
  (`medium` for better Turkish WER at higher latency).
- TTS: a Turkish Piper voice, e.g. `tr_TR-dfki-medium`, and an English one,
  e.g. `en_US-lessac-medium`.

Measured 2026-11-27: STT `Systran/faster-whisper-small`; TTS
`speaches-ai/piper-tr_TR-dfki-medium` and `speaches-ai/piper-en_US-lessac-medium`.
Pull them once:

```bash
for m in Systran/faster-whisper-small speaches-ai/piper-tr_TR-dfki-medium speaches-ai/piper-en_US-lessac-medium; do
  curl -s -X POST -H "Authorization: Bearer voice-local" "http://127.0.0.1:8000/v1/models/$m"; echo
done
```

speaches picks the Piper voice from the **model id** and ignores the
request's `voice`, so English has its own provider row
(`voice-tts-local-en`, `VOICE_TTS_EN_MODEL_ID`) and the `en` route points at
it.

**Fallback** if speaches no longer serves Piper or misbehaves: the
`deploy/voice/` FastAPI sidecar (≈150 lines wrapping `faster-whisper` and
`piper-tts`, same two endpoints) — built only if the spike says so.

### Licences

- faster-whisper / CTranslate2: MIT. Whisper weights: MIT (OpenAI).
- Piper: MIT (engine); each voice has its own licence on its model card
  (`tr_TR-dfki-medium` is derived from the DFKI dataset — check the card).
- openWakeWord pre-trained models (branch 4): non-commercial — downloaded,
  never committed.

## 2. Environment (`.env`)

```bash
VOICE_API_KEY=voice-local          # placeholder opt-in, not a secret
VOICE_BASE_URL=http://host.docker.internal:8000/v1
VOICE_STT_MODEL_ID=Systran/faster-whisper-small
VOICE_TTS_MODEL_ID=speaches-ai/piper-tr_TR-dfki-medium
VOICE_TTS_EN_MODEL_ID=speaches-ai/piper-en_US-lessac-medium
VOICE_STT_LANGUAGE=tr              # "" = auto-detect (unreliable on short clips)
VOICE_TTS_ROUTE_TR_VOICE=tr_TR-dfki-medium
VOICE_TTS_ROUTE_EN_VOICE=en_US-lessac-medium
```

Then reseed (idempotent): `make up` runs `seed_ai_defaults`, or
`uv run python manage.py seed_ai_defaults` from `backend/`. With
`VOICE_API_KEY` set it creates `voice-stt-local`, `voice-tts-local` and
`voice-tts-local-en` (`personal_data_allowed=True`, cost 0). Existing rows are never overwritten:
to change a model id later, edit the row in the admin.

### 2a. Extra voices and the owner's voice choice (Phase 19 D8, ADR-023)

speaches picks the Piper voice by **model id**, so every extra local voice is
its own `ModelProvider` row. Friday downloads nothing: pulling a voice into
speaches is the owner's step.

1. Pick a voice from the speaches/Piper voice list and **read its model
   card's licence** (Piper voices carry per-voice licences; some are
   non-commercial). Record it below.
2. Pull it into speaches (host, not Docker) through its model API, as in
   section 1:
   `curl -s -X POST -H "Authorization: Bearer voice-local" "http://127.0.0.1:8000/v1/models/speaches-ai/piper-tr_TR-fahrettin-medium"`.
3. `.env`: `VOICE_TTS_EXTRA_VOICES=tr:speaches-ai/piper-tr_TR-fahrettin-medium`
   (comma list of `<lang>:<model id>`; `VOICE_API_KEY` must be set), then
   reseed. Each entry becomes `voice-tts-<slug>` (here
   `voice-tts-tr-tr-fahrettin-medium`): local, personal-data-allowed, cost 0,
   priority 7+, `tts_language` from the entry. Created once; edit it in the
   admin afterwards.
4. Choose it on **`/settings/voice`** (owner, web session only): per
   language, the rows the gateway could use right now, a preview button (a
   fixed sentence, a normal `voice.tts` call against the `audio` budget) and
   the choice. Every change writes one `voice.preference_changed` audit row.
   A spoken request, a channel, a PAT or a tool can never change it.
5. `manage.py preflight --no-model-calls`: `voice_catalogue` warns about a
   malformed entry, a missing/ineligible row or a preference that names a
   row that can no longer serve its language.

Rules: a preference can only pick among eligible rows (it never widens the
set); an ineligible preference falls back to the route; a **local**
preferred voice never falls back to a cloud row (L2). Unset = the route.
Cloud voice ids for `openrouter-tts` are the closed list
`OPENROUTER_TTS_VOICES` (default: `OPENROUTER_TTS_VOICE`), offered only
while that row is active and personal-data-allowed (the d2 step below).

| Voice (model id) | Language | Licence (model card) | Pulled on | Notes |
|---|---|---|---|---|
| | | | | |

### Language routing (A2)

`settings.VOICE_TTS_ROUTES` maps a language to a provider row and voice
(`tr` → `voice-tts-local`, `en` → `voice-tts-local-en` by default). The routed provider is used
only if it is active, keyed and `personal_data_allowed`; otherwise the
gateway falls back to priority order among eligible rows. The client never
chooses the provider.

### Cloud audio (OpenRouter, decision d2) — off by default

`openrouter-stt` and `openrouter-tts` are always seeded **disabled** and
**not personal-data-allowed**. To use one (e.g. Turkish TTS after the Piper
listening test scores below 4/5):

```bash
# .env: OPENROUTER_API_KEY=<owner key>; optionally VOICE_TTS_ROUTE_TR_PROVIDER=openrouter-tts
uv run python manage.py set_provider_personal_data openrouter-tts --allow --activate
# and to turn it off again:
uv run python manage.py set_provider_personal_data openrouter-tts --deny --deactivate
```

Both flips are audited (`ai_core.provider_personal_data_set`). OpenRouter's
`/audio/speech` returns raw PCM (or MP3), never WAV; the adapter wraps PCM
into WAV using the rate in the `Content-Type`. It returns no cost, so the
usage row carries the configured price and a Celery task
(`ai_core.tasks.correct_usage_cost`) replaces it from OpenRouter's
generation lookup. Reply **text** (not mic audio) leaves the device when TTS
is routed there; STT stays local unless the STT row is also enabled.

**Phase 19 branch 2 (ADR-023 L2) — declared behaviour change.** A
personal-data call (every audio call is one) whose primary is a **local**
row never falls back to a cloud row. So with the `tr` route on
`voice-tts-local` and `openrouter-tts` enabled behind it, a failing local
voice now fails the sentence instead of sending its text to OpenRouter.
Routing `tr` **to** `openrouter-tts` (a cloud primary) still falls back to
the local row as before. To have a cloud voice serve Turkish, route to it
explicitly.

### Budgets (A3)

The `audio` `AIBudget` row (admin → Ai core → AI budgets) caps
`voice.stt`/`voice.tts` spend: monthly 20 USD and 1 USD per voice session by
default (`AI_BUDGET_AUDIO_*` seed values). The evaluation set's
`voice.eval_stt`/`voice.eval_tts` have their own `voice_eval` row (§8.3),
so an eval run never eats this cap. Local providers cost 0 and never
trip it. A refused call is a `ModelUsage` row with
`error_type="budget_exceeded"`.

## 3. Verify through the gateway (`manage.py shell`)

```python
import io, wave
from ai_core.gateway import InferenceGateway
from workspaces.models import Workspace

ws = Workspace.objects.filter(type="personal").first()  # the owner's workspace
gw = InferenceGateway()

speech = gw.synthesize("voice.tts", "Merhaba, ben Friday.", params={"language": "tr"}, workspace=ws)
print(speech.content_type, speech.audio_seconds, speech.usage.provider)

# STT needs 16 kHz mono PCM16; resample the TTS output first if needed, or
# record one with: sox -d -r 16000 -c 1 -b 16 utterance.wav trim 0 4
wav = open("utterance.wav", "rb").read()
result = gw.transcribe("voice.stt", wav, params={"language": "tr"}, workspace=ws)
print(result.text, result.audio_seconds, result.usage.routing_reason)
```

Done when (branch 1, owner step): a Turkish sentence round-trips with one
`ModelUsage` row per call (`ModelUsage.objects.filter(purpose__startswith="voice.")`),
`routing_reason` names the local provider and `estimated_cost` is 0.

Troubleshooting: `NoProviderAvailable` with `routing_reason=
"personal_data_required"` means no active, keyed, personal-data-allowed
STT/TTS row exists (is `VOICE_API_KEY` set in the backend's environment and
was the seed rerun?). `invalid_audio` in the usage row's attempts means the
input was not 16 kHz mono PCM16 WAV, or the server's output was not a valid
PCM16 WAV within `VOICE_TTS_MAX_SECONDS`.

## 4. The voice API (Phase 6 branch 2)

Two web-only endpoints (owner, trusted device session; a PAT gets 403):

- `POST /api/v1/voice/transcriptions` — multipart `audio` (16 kHz mono PCM16
  WAV, at most `VOICE_MAX_UTTERANCE_SECONDS`) + `conversation` →
  `{text, audio_seconds, language}`. The upload is held in request memory only
  (no temp-file handler is installed). Errors: 413 `voice.upload_too_large`,
  415 `voice.unsupported_audio`, 503 `voice.no_local_provider`, 502
  `voice.stt_failed`, 429 `voice.budget_exceeded` (or `throttled`).
- `POST /api/v1/voice/speech` — JSON `{conversation, text (≤ VOICE_TTS_MAX_CHARS),
  language?, timings?}` → `audio/wav`. Same error codes with `voice.tts_failed`.

The browser goes through the BFF (`/api/voice/transcriptions`,
`/api/voice/speech`). The transcript is sent on as an ordinary chat message
with `input_mode: "voice"`; a voice turn can read and propose only (ADR-015).
An optional `X-Friday-Trace: <uuid>` on all three requests ties the turn's
`ModelUsage` rows together and fills one `voice.VoiceTurnTrace` row (timings
only, pruned after `VOICE_TRACE_RETENTION_DAYS`). The per-session audio budget
is keyed on the conversation (`voice:<conversation id>`), never on a request
field.

Quick check from the Mac once the stack runs (replace the ids; the access
token is the web session's — normally the browser does this):

```bash
curl -s -X POST http://localhost:3001/api/voice/transcriptions \
  -H "Origin: http://localhost:3001" -b cookies.txt \
  -F conversation=<conversation-uuid> -F audio=@utterance.wav
```

## 5. Push-to-talk on `/voice` (Phase 6 branch 3)

Open **Sesli** in the sidebar (needs HTTPS or `localhost` for the mic; on the
LAN use the Phase 4 Tailscale/TLS recipe). Then:

- **Hold** the mic button (or hold **Space** outside a text field) while you
  speak and let go; or **click** once to start and once to stop. `Escape` /
  **Durdur** stops listening, the reply stream's audio and every pending
  synthesis request.
- After you let go Friday waits `NEXT_PUBLIC_VOICE_FINISH_MS` (900 ms): press
  again within it and the next piece is **appended** to the same turn.
- **Göndermeden önce göster** (per device) shows the transcript for editing
  before it is sent.
- Deterministic voice routes run before the brain: `dur` / `bekle` / `stop`
  (stop audio, send nothing), `sessize al` (mute), `hatırla ki …` (a memory
  **proposal** — `pending_approval`, approve it on **Hafıza**), `bu ne kadar
  tuttu?` (the previous spoken turn's `ModelUsage` receipt via
  `GET /api/v1/voice/receipt`, plus today's workspace total). A spoken
  `evet` / `onayla` confirms nothing: decisions are made on screen.
- Task and tool-request drafts from a voice turn are the same cards as chat;
  only a click creates the task / approval request, and only then does Friday
  say so (a confirmation needs the created row's id).
- The shell's **Sesi kapat** toggle (or opening a tab with `?mute=1`) is read
  inside the capture path and the speak function: nothing is captured or
  played. If the setting cannot be read (blocked storage) the mic is closed.

Measuring latency (owner step): open the browser devtools, speak one Turkish
sentence, and read the turn's `voice.VoiceTurnTrace` row (`playback_start_ms`
= end of speech → first audio) in the Django shell:

```python
from voice.models import VoiceTurnTrace
VoiceTurnTrace.objects.order_by("-created_at").values()[:5]
```


## 6. Wake word "Hey Friday" (Phase 6 branch 4)

Push-to-talk stays the default (owner decision d3). Wake mode is an in-tab
option: the wake word is detected **in the browser** (openWakeWord ONNX
graphs + Silero VAD on `onnxruntime-web`, single-threaded WASM, in a Worker);
audio before the wake word never leaves the tab, and the uploaded utterance
starts at the first sample *after* the detection frame (no pre-roll).

### 6.1 Models (`make voice-models`)

The manifest `frontend/src/lib/voice/model-manifest.json` is the single
source of truth: file names, pinned release URLs, sha256 and licences.

| Model | Source | Licence |
|---|---|---|
| `melspectrogram.onnx` | openWakeWord v0.5.1 release | CC BY-NC-SA 4.0 (openWakeWord pre-trained models; non-commercial, R3) |
| `embedding_model.onnx` | openWakeWord v0.5.1 release | same (re-implementation of Google's Apache-2.0 speech_embedding) |
| `hey_friday.onnx` | **owner-trained** (6.2) | the owner's own model; trained on openWakeWord's pipeline |
| `silero_vad.onnx` | silero-vad v5.1.2 | MIT |

```bash
# Downloads, verifies sha256, writes frontend/public/voice-models/ (gitignored)
# and copies the onnxruntime-web WASM runtime to public/voice-models/ort/.
VOICE_WAKE_MODEL_SRC=/path/to/hey_friday.onnx make voice-models
```

The browser refuses to arm wake mode if any file is missing, unpinned (empty
sha256) or its hash differs; every model URL is same-origin (no CDN). Until
`hey_friday.onnx` is trained and pinned, the toggle explains that and
push-to-talk keeps working.

### 6.2 Training `hey_friday` (owner step, offline)

openWakeWord ships `hey_jarvis` but no "hey friday". Train a keyword head with
openWakeWord's synthetic-data pipeline (its `automatic_model_training`
notebook / `train.py`: generated TTS clips of "hey friday" in Turkish and
English accents, plus negative data), export ONNX, then pin it:

```bash
sha256sum hey_friday.onnx      # put the hash into model-manifest.json ("keyword")
VOICE_WAKE_MODEL_SRC=$PWD/hey_friday.onnx make voice-models
```

Swapping or retraining the phrase is a manifest change (`wakePhrase`, the
keyword `file` and `sha256`), not a code change.

### 6.3 Using it

On **Sesli**, the "Uyandırma sözcüğü" panel arms wake mode with a click (a
user gesture; never restored after a reload). While armed: a persistent
indicator in the bottom-right corner, the tab title prefix "● Dinliyor", and
the mic open in this tab only. Navigating between pages keeps it armed (the
shell's `VoiceProvider`); a detection on another page opens `/voice`.

- After "Hey Friday", speak; the turn ends after `NEXT_PUBLIC_VOICE_FINISH_MS`
  of silence (VAD), at 30 s, or — if you say nothing within 5 s — nothing is
  uploaded and wake mode re-arms.
- While Friday speaks, the detector receives no audio (half-duplex). A
  detection within 1.5 s after playback whose transcript repeats Friday's
  own words is discarded (self-trigger rule).
- More than 3 activations in 60 s without a dispatched turn mutes voice and
  disarms (wake storm). Unmute with the shell's toggle.
- Disarmed by: the toggle or the indicator, logout or a hard 401 (revoked
  device), the shell mute, `NEXT_PUBLIC_VOICE_WAKE_IDLE_MINUTES` (default 60,
  editable per device) without a detection, the mic track ending.
- The detection threshold (default 0.5) is a per-device slider; raise it if
  the TV wakes Friday, lower it if "Hey Friday" is missed.

Browser support: Chromium and Safari (16.4+) with `AudioWorklet`, module
Workers and WASM SIMD; HTTPS or `localhost` (Permissions-Policy
`microphone=(self)` is sent in production). Background-tab throttling can
starve the worklet (R2); keep the tab visible or use push-to-talk.

### 6.4 Parity and CPU (manual / nightly, real models)

```bash
D=$(mktemp -d); cp frontend/public/voice-models/*.onnx "$D"/
# Python reference (throwaway venv, see the script's docstring)
/tmp/oww/bin/python -I frontend/scripts/oww-parity.py "$D" hey_friday.onnx
cd frontend && VOICE_PARITY_DIR="$D" npx vitest run \
  src/lib/voice/wakeword/parity.nightly.test.ts --reporter=verbose
```

It prints the max embedding/score delta (target ≤ 0.02) and ms per 80 ms
chunk in Node. The browser figure (Chromium and Safari, the always-on Worker
in Activity Monitor; target < 5% of one core) and the false-accept count over
the A4 negative set (target FAR ≤ 0.5/h, FRR ≤ 10%) are measured on the Mac
and recorded in the Phase 6 brief.

## 7. Preflight voice checks (Phase 6 closeout)

`manage.py preflight` (`make preflight`) checks the voice layer of the
running stack (brief A7):

| Check | Passes when | Warns when | Fails when |
|---|---|---|---|
| `provider:<stt row>` | the row transcribes the in-memory fixture WAV (1 s tone, 16 kHz mono PCM16) through the gateway, pinned, purpose `ops.preflight` | the row is disabled, unkeyed, not `personal_data_allowed`, or `--no-model-calls` | the call errors |
| `provider:<tts row>` | the row synthesizes "Friday preflight." and the audio passes D3's output rule (the route's voice is used when a route names the row) | as above | the call errors or the audio is not a usable PCM16 WAV |
| `voice_providers` | at least one eligible STT and one eligible TTS row (an eligible priced cloud row is named) | no eligible row (no `VOICE_API_KEY` / `AI_FAKE_PROVIDER`) | no STT or no TTS rows at all (run `seed_ai_defaults`) |
| `voice_routes` | every `VOICE_TTS_ROUTES` language names an eligible TTS row | a route names a missing or ineligible row (the gateway falls back to priority order) | — |
| `voice_budget` | an active `AIBudget` with a monthly cap covers `voice.stt` and `voice.tts` | a cover has no monthly cap | an audio purpose has no active budget |
| `voice_eval_budget` | an active budget covers `voice.eval_stt` and `voice.eval_tts` (the seeded `voice_eval` row, §8.3) | none does (`voice_eval` then refuses to run) | — |
| `voice_mute` | `PREFLIGHT_VOICE_MUTE_CMD` exits 0 | the command is not set | it exits non-zero, times out or cannot start |

Each speech call is a `ModelUsage` row like the chat rows' (paid only for
an enabled cloud row; `--no-model-calls` skips all of them). Nothing
personal is sent and neither the transcript nor the audio is printed.

**Phase 19 (ADR-023): cloud rows are an owner step.** `make preflight`
calls only rows whose effective locality is local (the fake rows and the
speech server on `host.docker.internal`/loopback). An enabled cloud audio
row (`openrouter-stt`, `openrouter-tts`) prints `WARN
provider:openrouter-tts  owner step: cloud call skipped` and is not called
— not a failure. Its PASS, and the cost it records, come from
`make preflight-owner` (owner only, on a terminal: it sets
`FRIDAY_OWNER_PROBE=1`, lists the cloud rows and the possible cost, and
calls them only after you type `yes`). Record that run's
`provider:openrouter-*` lines as the evidence wherever this runbook asks
for a cloud row's preflight result.

`voice_mute` is browser behaviour, so it runs a real browser: the
Playwright spec `frontend/e2e/voice-mute.e2e.ts` opens `/voice?mute=1`,
holds push-to-talk and sends a typed turn, and asserts no microphone was
opened, no `/api/voice/*` request was made and nothing was played. It
enrolls its own browser as a device (a pairing code through
`E2E_MANAGE_CMD`), so on the real stack revoke the "e2e voice-mute browser"
device afterwards under Cihazlar. Playwright is not in the `web` image:
run this preflight from the host checkout, e.g.

```bash
cd backend
PREFLIGHT_VOICE_MUTE_CMD="npm --prefix ../frontend run test:e2e -- e2e/voice-mute.e2e.ts" \
E2E_BROWSER_CHANNEL=chrome \
E2E_MANAGE_CMD="docker compose -f ../deploy/docker/compose.yml exec -T web uv run python manage.py" \
uv run python manage.py preflight
```

(`E2E_BROWSER_CHANNEL=chrome` uses the installed Chrome instead of
Playwright's own download.) Inside `make preflight` the check stays a
warning.

## 8. The Turkish evaluation set (Phase 6 branch 3a, owner step C2 A4)

`manage.py voice_eval` measures speech-to-text WER per condition, the
Turkish TTS listening test and the latency baseline (brief A4/A5). The
recordings are the owner's own biometric data: they stay **outside the
repository and outside Friday's database**. Only the manifest
`docs/voice/eval-manifest.md` (file name, sha256, condition, reference
text) is committed. Wake-word FRR/FAR is measured separately with the
Phase 11 harness (`docs/voice/live-eval.md`, `friday-voice wake-eval`),
on the same negative audio.

| Target (A4, initial) | Measured by |
|---|---|
| WER ≤ 12% `tr-quiet`, ≤ 18% `tr-noise`, ≤ 15% code-switched (`cs-quiet` + `cs-noise`) | `voice_eval --set …` |
| Turkish TTS ≥ 4/5 intelligibility **and** naturalness | `voice_eval --tts-sheet`, then `--score-tts` |
| End of speech → first audio p50 ≤ 1.5 s, p95 ≤ 2.5 s (A5) | `voice_eval --traces` (live turns' `VoiceTurnTrace`) |
| Replay latency: p50 per stage within +20% of the stored baseline | `voice_eval --set …` (nightly rule) |
| Wake FRR ≤ 10%, FAR ≤ 0.5/h (in-tab, A4) | `friday-voice wake-eval` (Phase 11) |

### 8.1 Write the script, then record

1. Edit the table in `docs/voice/eval-manifest.md`: one row per utterance
   (about 100 Turkish, 50 code-switched, 50 English; each in a quiet room
   and with room noise — TV, fan — and with firm and project names). Leave
   `sha256` empty. Condition: `tr-quiet`, `tr-noise`, `cs-quiet`,
   `cs-noise`, `en-quiet`, `en-noise`.
2. Create the private set directory and record each row's file there as
   16 kHz mono 16-bit PCM WAV (at most 30 s; a little silence before and
   after is fine):

   ```bash
   mkdir -p ~/FridayEval/asr && chmod 700 ~/FridayEval ~/FridayEval/asr
   cd ~/FridayEval/asr
   sox -d -r 16000 -c 1 -b 16 tr-quiet-001.wav trim 0 8   # say the row's reference
   ```

   The command refuses a directory others can read, symlinks and any
   other format (`invalid_audio:wrong_sample_rate` in the report).
   How to write numbers, times and hyphenated words in a reference:
   `docs/voice/eval-manifest.md`.
   Record the 2 h of negative audio (TV, podcasts, calls) for the wake
   word under `~/FridayEval/` too — see `docs/voice/live-eval.md`.
3. Write the hashes into the manifest and commit **only the manifest**:

   ```bash
   cd backend
   DJANGO_SETTINGS_MODULE=config.settings.test DATABASE_URL=postgres://x:x@localhost:1/x \
     uv run python manage.py voice_eval --fill-hashes --set ~/FridayEval/asr
   git add ../docs/voice/eval-manifest.md
   ```

   An existing hash is never overwritten: a re-recorded clip fails the run
   (`sha256 differs`) until its hash is cleared in the manifest.

### 8.2 Run the WER set

The run needs the real stack's database and speech server (each clip is
one `voice.eval_stt` gateway call and, unless `--stt-only`, one
`voice.eval_tts` call for the first sentence — a `ModelUsage` row each in
the owner's personal workspace, cost 0 locally). The seeded speech rows
point at `host.docker.internal:8000`, which resolves inside the
containers only, so the default is to run it in a one-off `web`
container. The live stack here is `make up-local-tls`, i.e. compose
project `friday` with `compose.yml` + `compose.local-tls.yml` (the
Makefile's `COMPOSE_LOCAL_TLS`; `make preflight` itself only passes
`compose.yml` to `exec` into the running `web`). Pass the same two files,
`--no-deps` (the database and Redis are already up), and mount the set
and the docs. Run it from the repository root.

**Step 1 — dry run (no database, no model call).** Confirm the bind mount
passes the 0700 check and every recorded hash matches:

```bash
COMPOSE="docker compose -f deploy/docker/compose.yml -f deploy/docker/compose.local-tls.yml"
$COMPOSE run --rm --no-deps -T -e DATABASE_URL=postgres://x:x@localhost:1/x \
  -v "$HOME/FridayEval:/FridayEval" -v "$PWD/docs:/docs:ro" web \
  uv run python manage.py voice_eval --check-set /FridayEval/asr \
    --manifest /docs/voice/eval-manifest.md
```

It prints only the directory mode and uid (and the process's uid),
whether the private check passes, the WAV count and the hash status per
row (ok / differs / missing / unrecorded / unreadable / unlisted) — no
file contents, no reference text — and exits non-zero if a real run would
be refused. The `DATABASE_URL` override makes sure it cannot write a row.
Measured on this Mac (Docker Desktop, 2026-11-27): a host directory with
mode 0700 owned by uid 501 shows inside the container as **mode 0700,
uid 0**, and the process runs as uid 0, so the check passes; a 0755
directory shows as 0755 and is refused. The uid check is skipped for a
root process for exactly this reason (the mode check still applies).

**Step 2 — the run:**

```bash
$COMPOSE run --rm --no-deps -T \
  -v "$HOME/FridayEval:/FridayEval" -v "$PWD/docs:/docs:ro" web \
  uv run python manage.py voice_eval --set /FridayEval/asr \
    --manifest /docs/voice/eval-manifest.md \
    --results-dir /FridayEval/results --baseline /FridayEval/latency-baseline.json \
    --write-baseline
```

**From the host checkout instead.** `VOICE_EVAL_*` default to
`~/FridayEval/…`, `DATABASE_URL`/`REDIS_URL` point at `127.0.0.1:5433` /
`:6380`, but the seeded rows' `host.docker.internal` does not resolve on
the Mac. Two ways, both owner choices:

- Add two rows in the admin (Ai core → Model providers), e.g.
  `voice-stt-host` and `voice-tts-host`: copies of `voice-stt-local` /
  `voice-tts-local` with `base_url` `http://127.0.0.1:8000/v1`, active,
  `personal_data_allowed` on, priority 99 (so live voice in the containers
  only ever reaches them after the seeded rows fail). Then pin them:
  `voice_eval --set ~/FridayEval/asr --stt-provider voice-stt-host
  --tts-provider voice-tts-host`. `seed_ai_defaults` never overwrites or
  deletes an existing row, so they survive reseeds (and editing the seeded
  rows' `base_url` instead would break live voice in the containers).
- Or map the name on the host: `127.0.0.1 host.docker.internal` in
  `/etc/hosts` (a system file; containers use Docker's own DNS and are not
  affected).

**What it prints.** WER per condition and per target group, the latency
p50/p95 of `stt_ms`, `tts_first_ms` and `turn_ms`, and the report path;
no transcript or reference is printed. The full report (0600, per-clip
errors and hypotheses) goes to `--results-dir`; report, TTS sheet and
baseline paths inside the repository are refused. Exit status is non-zero
on a `fail` verdict (a group above its target or a > 20% p50 regression
against the stored baseline); `incomplete` means a target group has no
clips yet (or a clip failed).

**A failed clip** (invalid WAV, an STT error, an unusable TTS reply)
stays in the WER with an **empty hypothesis**: every reference word counts
as a deletion, so it raises the group's WER and the group is at best
`incomplete`. The report and the stdout `failed:` lines name it and the
error code. A missing provider or an exhausted budget aborts the whole
run instead, before any report is written.

**Options.** `--stt-provider` / `--tts-provider` pin one row (e.g. to
compare Whisper `small` and `medium` rows), `--limit N`, `--allow-missing`,
`--stt-only`. `--write-baseline` replaces the stored baseline only from a
complete, passing run: it is refused (and says why) for a `fail` verdict,
for a run that regressed, and with `--limit` or `--stt-only`; `--force`
overrides that. Write it from a run on the settled local stack; later runs
(the nightly replay) compare against it.

### 8.3 TTS listening test (A2)

```bash
$COMPOSE run --rm --no-deps -T -v "$HOME/FridayEval:/FridayEval" -v "$PWD/docs:/docs:ro" web \
  uv run python manage.py voice_eval --tts-sheet \
    --manifest /docs/voice/eval-manifest.md --results-dir /FridayEval/results
```

synthesizes up to 20 Turkish references (`--tts-limit`) through
`voice.eval_tts` on the `tr` route (`--tts-provider openrouter-tts` to
rate the cloud voice, which needs the d2 toggle) into
`~/FridayEval/results/tts-<run>/`, with `ratings.csv`. Listen, fill in
`intelligibility` and `naturalness` (1–5) per row, then
`voice_eval --score-tts /FridayEval/results/tts-<run>/ratings.csv`. Below
4.0 on either mean: route `tr` to OpenRouter (§2, A2) or record the gap.

**Budget.** The eval purposes (`voice.eval_stt`, `voice.eval_tts`) have
their **own** A3 budget row, `voice_eval` (seeded once: 5 USD a month,
2 USD per `voice_eval` run; `AI_BUDGET_VOICE_EVAL_MONTHLY_USD`,
`AI_BUDGET_VOICE_EVAL_RUN_USD`; owner-editable in the admin). They are
**not** under live voice's 20 USD/month `audio` row, so a long eval run
against an enabled cloud row (e.g. rating `openrouter-tts`) can never
exhaust the budget live voice runs on: it stops at its own cap with a
`budget_exceeded` usage row and the run aborts. Local rows cost 0 and
never touch either cap. `voice_eval --set` and `--tts-sheet` refuse to
start when no active budget covers both eval purposes (run
`seed_ai_defaults`, or re-activate the row); `--check-set`,
`--fill-hashes` and `--score-tts` make no model call and need none.

### 8.4 Latency of live turns (A5)

After some push-to-talk turns on `/voice` with local models:
`voice_eval --traces [--days 30] [--source web|node]` prints p50/p95 of
every `VoiceTurnTrace` stage in the owner's workspace and judges
`playback_start_ms` (end of speech → first audio) against p50 ≤ 1.5 s /
p95 ≤ 2.5 s.

Record the numbers (WER per group, TTS means, latency, the TTS choice) in
the Phase 6 brief, "A9 — exit criteria record"; re-set a target there
with its reason if needed.
