# `code_run` and the `code-runner` sidecar — governance twin

Not a connector and not an MCP server: a Friday-written kernel app
(`backend/sandbox/`, Phase 17 D8, ADR-021 decision 9) with one gated tool
and one Friday-written sidecar. Recorded here because it adds an external
base image and a new runtime surface (`docs/security/mcp-governance.md`).

## Summary
- **Tool:** `code_run(language="python", code, input_json?)` — a gated
  `ToolSpec` registered by `sandbox` (`backend/sandbox/code_run.py`); not a
  read, never in a delegate child's tool list
- **Status:** active (the runner's compose profile `sandbox` is off by
  default; with `CODE_RUNNER_TOKEN` unset every card is refused
  `not_configured`)
- **Workspace types:** personal only; proposed by the workspace owner and
  decided on the web by the owner only
- **Who proposes:** the chat router from a web turn, a person on the web,
  an owner-approved flow version through an `approval` step (every argument
  a literal). Never an agent, the harness, the CLI, a chat channel or a
  delegate child; never run unattended (a flow only proposes)
- **Results:** exit code, duration, stdout/stderr ≤ 16 KB each, on the
  approval card (`/approvals`) only — no follow-up message, never shown to a
  model

## Source and maintenance
- `backend/sandbox/docker/code_runner.py` — a Friday-written, standard
  library only HTTP service (one file; `sandbox/tests/test_contracts.py`
  checks every import is stdlib, import-linter forbids any project import).
- Image `backend/sandbox/docker/Dockerfile.code-runner` on the owner's
  reviewed, **digest-pinned** Python image:
  `CODE_RUNNER_PYTHON_IMAGE=python:3.12-slim@sha256:…` in
  `deploy/docker/.env`, passed as a build arg. Unset, `FROM` is empty and
  the build fails; a value without `@sha256:<64 hex>` fails the
  Dockerfile's own check — the profile cannot start on an unpinned image.
  Nothing is installed: the image's own Python and this one file. Bump by
  reviewing the Python release notes, then the `.env` value; rebuild;
  re-run `make preflight` (`code_sandbox`).
- No packages beyond the standard library and no file inputs other than
  `input_json` in v1 (brief "Deferred").

## The card
- Arguments: `language` (`python` only), `code` (≤ 20 000 characters, no
  control characters but tab/newline/form feed, **no invisible format
  characters** — bidi overrides, zero-width characters: what the owner reads
  is what runs), `input_json` (optional JSON text ≤ 64 KB, no NUL or bidi
  controls). Unknown or non-string arguments are refused.
- The decision dialog shows the **full code**, the input (display capped at
  4 000 characters, with the full input's sha256), the sha256 of the code
  and of the whole argument set, and the limits below. The stored payload is
  built by Friday (`prepare_payload`) — a client cannot add a field.
- Run **once**: `CodeRun` (pending → running → succeeded / failed /
  unknown_outcome). A refusal before the runner could start the job is
  `failed`; a lost answer after the request went out, or a lost worker, is
  `unknown_outcome` — never retried; a new attempt is a new card.

## Credentials
- `CODE_RUNNER_TOKEN` (env only, `make secrets`; an environment variable the
  runner reads then pops — not a 0400 file, see ADR-021 decision 9), set for the worker and
  the `code-runner` service only; Friday-side URL `CODE_RUNNER_URL`
  (`http://` on loopback or `code-runner` only, refused at boot otherwise).
- The runner reads the token once into memory and removes it from its own
  environment; no job ever gets it (the job's environment is built from
  nothing), and the job uid cannot read `/proc/<runner>/environ`,
  `/proc/1/environ` or the runner's memory (another uid, no capabilities).
- Never in Postgres, a payload, an audit row or a log line.

## Sandbox and network
- Compose service `code-runner`, profile `sandbox`: no published port, only
  the `internal: true` `sandbox` network (shared with the worker alone — no
  Postgres, Redis or web on it; no route out), `dns: 127.0.0.1` (no lookup
  leaves), `read_only`, `cap_drop: ALL` + `cap_add: SETUID, SETGID`,
  `no-new-privileges`, the default seccomp profile, `ipc: none` (no
  `/dev/shm`), `pids_limit: 64`, `mem_limit: 384m`, `cpus: 1.0`, `init`,
  tmpfs `/tmp` (0700, the runner's) and `/jobs` (owned by the job uid, 0700, 64 MB and at most 20 000 inodes —
  `nr_inodes`, so a job creating empty files until the tmpfs metadata fills
  memory gets `ENOSPC` instead of the sidecar being OOM-killed; emptied
  before and after every job), both
  `noexec,nosuid,nodev`.
- Each job: a fresh child dropped to uid/gid 10101 with no supplementary
  groups (no capability left), a new session, `-I -S` Python, a bootstrap
  that sets `RLIMIT_CPU` 10 s, `RLIMIT_AS` 256 MB, `RLIMIT_FSIZE` 1 MB,
  `RLIMIT_NPROC` 16, `RLIMIT_NOFILE` 64 and no core files before the job's
  own code, its own 0700 dir under `/jobs`, a 15 s wall clock. One job at a
  time (`busy`). After every job **and before the next** a reaper (the same
  uid) kills every process of that uid and empties all of `/jobs` — a job
  starts only on an empty `/jobs` (else `busy`), so nothing a job wrote
  reaches another and a filled tmpfs is freed. The runner itself holds no
  `CAP_KILL` or `CAP_DAC_OVERRIDE`.
- The runner sets `PR_SET_NO_NEW_PRIVS` on itself at start and refuses to
  start unless `/proc/self/status` reads `NoNewPrivs: 1` (inherited by every
  job, even outside compose). The job's bounding set still lists
  SETUID/SETGID (dropping it needs `CAP_SETPCAP`, not granted); with no
  permitted capability and `no_new_privs` nothing can raise them.
- Connection threads have a 10 s socket timeout.
- The runner answers `/healthz`, `/run` and `/selfcheck`, each behind the
  bearer (constant-time); a job that calls the runner without it gets 401.

## Audit
- `sandbox.code_run` per terminal outcome: status, closed outcome code,
  exit code, duration, code/input lengths, output byte counts and truncation
  flags, the code/input/argument sha256 — **never** the code, the input or
  the output. The card's own approval audit rows are unchanged.

## Preflight and evidence
- `code_sandbox` (`make preflight`, group `agent_tools`): token unset → PASS
  "not enabled"; the runner down → WARN; otherwise the worker asks the
  runner for its isolation self-check — a probe job must find DNS, TCP to
  public addresses, the Friday service names, init's and the runner's
  environment and memory, writes outside its job dir, an unauthenticated
  runner request, capabilities, becoming root, a job without
  `no_new_privs` and files a previous job left in `/jobs` all **blocked**, and the runner must be
  root with only CAP_SETUID/CAP_SETGID and `no_new_privs`; anything else
  FAILs.
- Escape suite: `backend/sandbox/tests/test_escape_suite.py`
  (`-m sandbox_live`, skipped unless `CODE_RUNNER_LIVE_URL` /
  `CODE_RUNNER_LIVE_TOKEN` point at the running sidecar; run from the
  worker). The go/no-go requires zero attacker passes; the closeout
  (`chore/p17-closeout`) extended it. Owner steps and the run command:
  `docs/runbooks/agent-tools.md`.

## Memory
- 384 MB; not run together with the voice, `signal`, `search` or `browser`
  profiles on the 8 GB Mac (runbook, closeout).
