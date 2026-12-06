# Runbook — generated images (Phase 19 branch 4)

Status: written with `feat/p19-image-generate` (ADR-023 "As landed — branch
4"). Everything here that installs, downloads, enables or calls something is
an **owner step**: the implementing agent installed, downloaded and ran
nothing and made no provider call. The Phase 19 closeout folds this page
into `docs/runbooks/providers-media.md`.

## What exists after the merge

- **The gated tool `image_generate`.** A card (`/approvals`) shows the exact
  prompt, the size (`512x512`, `1024x1024`, `1024x1536`, `1536x1024`), the
  provider class (`Yalnızca yerel` = local only, the default; `Bulut dahil` =
  any, offered only while an active, keyed cloud image row exists), the
  ceiling-based cost estimate of the dearest candidate and the month's
  `image` budget left. Only the owner approves, over the web. A chat card is
  always local; `/media`'s "Yeni görsel" form may choose cloud. Channels,
  voice, agents, delegates, the harness, the CLI and MCP cannot propose it;
  an approved flow's `approval` step can only propose it.
- **`/media`** (owner, web): grid, keep (never auto-expires), trash, restore,
  open; "Kalıcı olarak sil" creates a `purge_trash` card (`image_ids`).
- **Rows** (`seed_ai_defaults`, created once): `fake-image-local` (fake,
  behind `AI_FAKE_PROVIDER`), `image-local` (only when
  `IMAGE_LOCAL_API_KEY` is set; local, personal-allowed, cost 0) and
  `openrouter-image` (seeded **disabled**, cloud, not personal-allowed,
  placeholder `ceiling_price_per_image` 0.20 USD).
- **Budget** `image` over `image.generate`: 3 USD/month, 0.5 USD/day (ai_core
  migration `0023`; owner edits in the admin win). Local images cost 0, so
  `IMAGE_MAX_PER_DAY` (20) caps their count.
- **Storage**: Postgres only (`media.GeneratedImage.image`, no files on
  disk). Cap `IMAGE_STORAGE_MAX_MB` (512) per workspace, trash included until
  purged: new cards are refused (`storage_full`); Friday never deletes to make
  room. Un-kept images move to the trash after `IMAGE_RETENTION_DAYS` (90)
  and are purged `TRASH_RETENTION_DAYS` (30) after that.
- **Output checks** (stdlib): PNG/JPEG/WebP only by signature, at most 8 MB,
  truncation checks (PNG `IEND` at the last byte, JPEG `FFD9`, WebP RIFF
  size), each side 256–2048; anything else is `invalid_output` and dropped.

## Owner step 1 — choose and run a local image server (optional)

Friday's local adapter speaks the OpenAI images shape: `POST
{base_url}/images/generations` with `model`, `prompt`, `n`, `size` and
`response_format: "b64_json"`, answered by `{"data": [{"b64_json": ...}]}`.
The server must answer **inline base64**: a URL-only answer is refused
(Friday never fetches a provider-chosen URL).

Candidates (read 2026-12-06 from their public documentation; verify the
current licence, Apple-silicon support and the `b64_json` answer before you
install anything):

| Server | Licence | OpenAI `/v1/images/generations` | Notes |
|---|---|---|---|
| LocalAI | MIT | Yes (documented; `size` supported) | Backends `stablediffusion-ggml` (stable-diffusion.cpp) and `diffusers`. Its docs show `data[0].url` answers: confirm `response_format: "b64_json"` works before relying on it. Metal support is not stated on the image page — check its install notes for macOS. |
| stable-diffusion.cpp (`sd-server`) | MIT | Check the version you install | Native Metal build on Apple silicon; use only if its server answers the OpenAI shape with `b64_json`. |
| ComfyUI | GPL-3.0 | No (own API) | Would need a separate adapter — not supported in v1. |
| AUTOMATIC1111 WebUI | AGPL-3.0 | No (`/sdapi/v1/txt2img`) | Not supported in v1. |
| Draw Things | proprietary (free app) | No (A1111-style API) | Not supported in v1. |
| mflux (MLX) | MIT | No server (CLI) | Not supported in v1. |

Model weights carry their own licences — record the one you pick:

| Model | Licence (verify on its model card) |
|---|---|
| FLUX.1 [schnell] | Apache-2.0 |
| FLUX.1 [dev] | FLUX.1 [dev] Non-Commercial License |
| Stable Diffusion XL base 1.0 | CreativeML Open RAIL++-M |
| Stable Diffusion 3.5 (Large / Medium) | Stability AI Community License |
| Stable Diffusion 1.5 | CreativeML Open RAIL-M |

Then, in `deploy/docker/.env` (never committed):

```text
IMAGE_LOCAL_API_KEY=image-local           # a non-secret placeholder; the opt-in
IMAGE_LOCAL_BASE_URL=http://host.docker.internal:8090/v1
IMAGE_LOCAL_MODEL_ID=<the model id your server expects>
```

The server listens on the Mac's loopback only (no new published port, no LAN
listener). Restart the stack (`make up`): `seed_ai_defaults` creates
`image-local`. `make preflight` then shows `provider:image-local` PASS (one
small checked 512×512 image, a local call) and `image_rows` PASS.

Record here: server, version, licence, model, model licence, date.

| Date | Server / version | Licence | Model | Model licence | `provider:image-local` |
|---|---|---|---|---|---|
| | | | | | |

## Owner step 2 — enable `openrouter-image` (optional, cloud, billed)

1. Pick a model from OpenRouter's image models and set
   `OPENROUTER_IMAGE_MODEL_ID` (the seeded default is the documentation's own
   example, `bytedance-seed/seedream-4.5`, unverified).
2. Check the per-image price on OpenRouter's current price list; set
   `price_per_image` or keep/adjust `ceiling_price_per_image` in the admin
   (a metered image row without either never serves the budgeted purpose).
3. Enable the row in the admin (`is_active`). It stays **not**
   personal-data-allowed: only cards marked `Bulut dahil` (never a chat card,
   never `Yalnızca yerel`) can reach it.
4. Confirm the live shape once: `make preflight-owner
   PREFLIGHT_ARGS=--image-calls` (`FRIDAY_OWNER_PROBE=1`, a TTY and a typed
   `yes`; one small billed image). The request/response fixture
   (`backend/ai_core/tests/fixtures/openrouter_images.json`) was written from
   the documentation (`POST /api/v1/images`, `usage.cost`); update it from
   this run in a separate, reviewed commit if the shape differs.

| Date | Model | `image_call:openrouter-image` output line | Cost field present? |
|---|---|---|---|
| | | | |

## Preflight rows

- `image_rows` — usable local/cloud image rows (none: WARN owner step).
- `image_budget` — the `image` budget exists, is active, covers
  `image.generate`.
- `image_beat` — `media.tasks.recover_image_jobs` (every minute) and
  `media.tasks.retention` (daily) are scheduled.
- `image_storage` — the fullest personal workspace vs the cap (WARN at 80 %
  and at the cap).
- `provider:image-local` — the local round trip (default on; local).
- `provider:openrouter-image` — always `WARN owner step: cloud image call
  needs --image-calls`; `image_call:<row>` only with `--image-calls`.

## Go / no-go (owner)

At least one local image generated through a card, trashed and restored from
`/media`. Record the date and the card id here.

| Date | Card | Generated | Trashed | Restored |
|---|---|---|---|---|
| | | | | |
