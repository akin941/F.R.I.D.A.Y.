"""Base settings — everything configurable comes from the environment (12-factor)."""

from datetime import timedelta
from decimal import Decimal, InvalidOperation
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

import environ
from django.core.exceptions import ImproperlyConfigured

from core import error_reports, legacy_env
from core.sidecar_url import SidecarUrlRefused, sidecar_base_url

BASE_DIR = Path(__file__).resolve().parent.parent.parent

env = environ.Env(DJANGO_DEBUG=(bool, False))
# Read .env from the repo root if present (local development convenience).
environ.Env.read_env(BASE_DIR.parent / ".env")


def _compose_secret(name):
    """One value from the Docker Compose stack's gitignored
    `deploy/docker/.env` (written by `make secrets`), or "" when absent.

    Only used to build the HOST-side development defaults for DATABASE_URL
    and REDIS_URL below, so `make test`, `make harness-runner` and host-side
    `manage.py` commands reach the compose Postgres/Redis (published on
    127.0.0.1) with the generated passwords without copying them anywhere.
    Deliberately reads single keys rather than loading the whole file into
    the process environment (it also holds provider keys and stack-only
    toggles). Inside a container the file does not exist -- compose passes
    the real URLs as env vars -- and production settings require them
    explicitly (config/settings/prod.py).
    """
    path = BASE_DIR.parent / "deploy" / "docker" / ".env"
    try:
        lines = path.read_text().splitlines()
    except OSError:
        return ""
    value = ""
    for line in lines:
        key, sep, raw = line.strip().partition("=")
        if sep and key == name:
            value = raw.strip().strip("'\"")
    return value


DEBUG = env("DJANGO_DEBUG")

# `or` fallbacks: a copied .env.example leaves vars set-but-empty; treat empty as unset.
# The hard-coded fallback is a development convenience only: without DEBUG
# (config/settings/dev.py turns it on) a missing key fails hard instead of
# silently signing sessions/tokens with a publicly known value.
DEV_FALLBACK_SECRET_KEY = "dev-insecure-key-change-me-0123456789abcdef"
SECRET_KEY = env("DJANGO_SECRET_KEY", default="")
if not SECRET_KEY:
    if not DEBUG:
        raise ImproperlyConfigured("DJANGO_SECRET_KEY is required when DEBUG is off.")
    SECRET_KEY = DEV_FALLBACK_SECRET_KEY
ALLOWED_HOSTS = [h for h in env.list("DJANGO_ALLOWED_HOSTS", default=[]) if h] or [
    "localhost",
    "127.0.0.1",
]

INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    # Third party
    "rest_framework",
    # Refresh-token blacklist (Phase 4 branch 1): rotation blacklists the
    # previous refresh token and POST /api/v1/auth/logout blacklists the
    # current one; `flushexpiredtokens` runs from beat (config/celery.py).
    "rest_framework_simplejwt.token_blacklist",
    "corsheaders",
    # Friday kernel
    "core",
    "accounts",
    "workspaces",
    "audit",
    "ai_core",
    "assistant",
    "memory",
    "knowledge",
    "tasks",
    "approvals",
    "tools",
    # "skills" must be listed after "tools": SkillsConfig.ready() validates
    # every skill's tool_request references against tools.registry at boot
    # time, which only sees every tool if ToolsConfig.ready() already ran
    # (Django calls ready() in INSTALLED_APPS order) -- MVP 8 §2, brief.
    "skills",
    "agents",
    "integrations",
    "harness",
    # Phase 5 (ADR-010): outside-world bridges and deploys. Kernel apps,
    # registered empty in branch 1 so their import contracts bite first.
    "connectors",
    "deploys",
    # Phase 5 closeout: operations tooling (`manage.py preflight`). A leaf:
    # no app imports it (import-linter).
    "ops",
    # Phase 6 branch 2 (ADR-011 decision 6): the voice transport, a leaf app.
    "voice",
    # Phase 6 branch 5 (brief A8): the HUD's read-only event stream, a leaf.
    "hud",
    # Phase 9 (ADR-013, brief D2): the Friday Node server side. Only tools,
    # hud, ops and config may import it (import-linter).
    "nodes",
    # Phase 12 (ADR-016, brief D1-D5): owner schedules, proactive runs and
    # notices. Only assistant, hud and ops may import it (import-linter).
    "proactive",
    # Phase 14 (ADR-019 Proposed): owner-authored automation flows.
    "flows",
    # Phase 16 (ADR-020 Proposed): outbound-only chat channels and sender
    # pairing. Only ops and hud may import it (import-linter).
    "channels",
    # Phase 17 D8 (ADR-021 decision 9): the gated `code_run` and its
    # network-less runner sidecar. Nothing but ops imports it (import-linter).
    "sandbox",
    # Phase 17 D9 (ADR-021 decision 10): Friday as an MCP server for a local
    # coding agent. Nothing imports it; config routes it (import-linter).
    "mcp_server",
    # Phase 18 D6 (ADR-022 decision 5): standing intents -- one-shot,
    # event-scoped, notice only. Only assistant, tools.purge and ops may
    # import it (import-linter).
    "intents",
    # Phase 18 D7 (ADR-022): the learning timeline (`/journey`) -- reads and
    # delegating actions only, no model. Only ops may import it.
    "journey",
    # Phase 19 D7 (ADR-023): generated images and the gated image_generate
    # tool. Only tools.purge and ops import it; config routes it.
    "media",
    # Phase 22 D1 (ADR-028): files attached to a chat turn. Only assistant,
    # tools.purge and ops may import it (import-linter).
    "attachments",
]

# --- Module packs (ADR-002, ADR-026) ---
# Optional `apps.modules.*` packs, off by default. The pack is appended HERE,
# where the list is built; `config/urls.py` and `config/celery.py` key on the
# app being in INSTALLED_APPS (not on the flag), so whichever settings module
# installs it also mounts its URLs and beat entries. `config/settings/test.py`
# runs after this list exists, so it appends the pack itself;
# `test_kernel_only.py` filters every `apps.modules.*` app back out.
# Phase 7 (ADR-026): Workshop -- declarative 3D builds (`/workshop`).
WORKSHOP_ENABLED = env.bool("WORKSHOP_ENABLED", default=False)
if WORKSHOP_ENABLED:
    INSTALLED_APPS.append("apps.modules.workshop")

AUTH_USER_MODEL = "accounts.User"

MIDDLEWARE = [
    "core.middleware.RequestIDMiddleware",
    "corsheaders.middleware.CorsMiddleware",
    "django.middleware.security.SecurityMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]

ROOT_URLCONF = "config.urls"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
            ],
        },
    },
]

WSGI_APPLICATION = "config.wsgi.application"
ASGI_APPLICATION = "config.asgi.application"

# Postgres is the source of truth (ADR-001); sqlite fallback was removed in MVP 1.
# Default points at the Compose postgres (host port 5433) with the password
# `make secrets` generated into deploy/docker/.env -- never a committed one.
_compose_pg_password = _compose_secret("POSTGRES_PASSWORD")
# The Compose database keeps its pre-rename user/name `jarvis` (an existing
# data volume was initialized with them; see deploy/docker/compose.yml).
_DEFAULT_DATABASE_URL = (
    f"postgres://jarvis:{_compose_pg_password}@localhost:5433/jarvis"
    if _compose_pg_password
    else "postgres://jarvis@localhost:5433/jarvis"
)
DATABASES = {"default": env.db_url_config(env("DATABASE_URL", default="") or _DEFAULT_DATABASE_URL)}
# Parallel test runs (one per git worktree) against the same Postgres would
# otherwise all create/destroy the same `test_<name>` database.
_TEST_DATABASE_NAME = env("DJANGO_TEST_DATABASE_NAME", default="")
if _TEST_DATABASE_NAME:
    DATABASES["default"]["TEST"] = {"NAME": _TEST_DATABASE_NAME}

# Phase 19 D4 (ADR-023): the gateway's budget reservations run on their own
# connection -- a second alias that is a COPY of `default`'s settings (same
# database, user and host), so every write to a metered attempt row commits
# independently of a caller's open transaction on `default`, and the
# reserve step's advisory lock is released before the provider call. Under
# test the alias MIRRORS `default` (no second test database: the
# DJANGO_TEST_DATABASE_NAME name stays the only one), and
# config/settings/test.py points AI_RESERVATION_DB_ALIAS back at `default`
# for ordinary tests. Migrations never run on it (ai_core.db_router).
# Settings modules that rebuild DATABASES (prod.py, eval.py) call
# `with_reservation_alias()` again so the copy follows `default`.
# Each web/worker thread making a metered call holds up to TWO Postgres
# connections: size max_connections as workers x threads x 2 + headroom.
AI_RESERVATION_DB_ALIAS = env("AI_RESERVATION_DB_ALIAS", default="ai_reservations")


def with_reservation_alias(databases, alias="ai_reservations"):
    """`databases` plus `alias` as an autocommit copy of `default` that
    mirrors it under test. Returns the same dict (mutated)."""
    if alias and alias != "default":
        copy = {key: value for key, value in databases["default"].items() if key != "TEST"}
        copy["OPTIONS"] = dict(databases["default"].get("OPTIONS") or {})
        copy["AUTOCOMMIT"] = True
        copy["ATOMIC_REQUESTS"] = False
        copy["TEST"] = {"MIRROR": "default"}
        databases[alias] = copy
    return databases


DATABASES = with_reservation_alias(DATABASES, AI_RESERVATION_DB_ALIAS)
DATABASE_ROUTERS = ["ai_core.db_router.ReservationRouter"]

DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

LANGUAGE_CODE = "en-us"
TIME_ZONE = "Europe/Istanbul"
USE_I18N = True
USE_TZ = True

STATIC_URL = "static/"
STATIC_ROOT = BASE_DIR / "staticfiles"

# Celery. Host-side default: the compose Redis (host port 6380) with the
# `make secrets` password from deploy/docker/.env (Redis requires AUTH).
_compose_redis_password = _compose_secret("REDIS_PASSWORD")
_DEFAULT_REDIS_URL = (
    f"redis://:{_compose_redis_password}@localhost:6380/0"
    if _compose_redis_password
    else "redis://localhost:6380/0"
)
REDIS_URL = env("REDIS_URL", default="") or _DEFAULT_REDIS_URL
CELERY_BROKER_URL = REDIS_URL
CELERY_RESULT_BACKEND = REDIS_URL
# Environment-backed (MVP 2 §4): default off, so `make up`'s worker container
# genuinely processes tasks out-of-process. The backend test suite and the
# e2e CI job set both of these true (see backend/conftest.py) so a
# transaction.on_commit dispatch runs the task inline instead of requiring a
# live broker; EAGER_PROPAGATES=true makes an eager task's own exceptions
# surface in tests rather than being swallowed.
CELERY_TASK_ALWAYS_EAGER = env.bool("CELERY_TASK_ALWAYS_EAGER", default=False)
CELERY_TASK_EAGER_PROPAGATES = env.bool("CELERY_TASK_EAGER_PROPAGATES", default=False)

# Harness runner queue (Phase 3 branch 8, ADR-008 decision 7's runner
# abstraction): every `harness.tasks.*` task -- job execution AND the
# recovery scans, which also call `docker` -- is routed to its own queue,
# consumed only by a worker running on a registered runner host that has
# Docker and the harness images (first runner: the owner's Mac, `make
# harness-runner`). The compose worker has no Docker socket and consumes
# only the default queue, so it can never pick up a harness task and fail
# it. With no runner running, harness jobs simply wait `pending`.
HARNESS_CELERY_QUEUE = env("HARNESS_CELERY_QUEUE", default="harness")
# Deploy runner queue (Phase 5 branch 6, brief D10): every `deploys.tasks.*`
# task -- the SSH deploy run, the target `status` refresh and the recovery
# scan -- goes to its own queue, consumed by the same runner process as the
# harness queue (`make harness-runner`, `-Q harness,deploy`), so the deploy
# SSH key lives only on the runner host, like HARNESS_GIT_SSH_KEY_PATH.
# With no runner up, deploys wait `pending`.
DEPLOY_CELERY_QUEUE = env("DEPLOY_CELERY_QUEUE", default="deploy")
CELERY_TASK_ROUTES = {
    "harness.tasks.*": {"queue": HARNESS_CELERY_QUEUE},
    "deploys.tasks.*": {"queue": DEPLOY_CELERY_QUEUE},
}


def redis_cache_location(redis_url):
    """REDIS_CACHE_URL's default: the broker's Redis, database 1, so cache
    keys never mix with Celery's queues in database 0."""
    parts = urlsplit(redis_url)
    return urlunsplit((parts.scheme, parts.netloc, "/1", parts.query, parts.fragment))


# Cache (Phase 4 branch 1). DRF throttles and the Telegram relay limiter
# (integrations/tasks.py) count in the default cache; with per-process
# LocMem, web and worker (and every gunicorn worker) each counted
# separately. Django's built-in RedisCache (no extra dependency) makes the
# counters shared. Used only when REDIS_CACHE_URL or REDIS_URL is actually
# set in the environment (compose web/worker, production); a bare host
# process without them -- CI's e2e runserver, an ad-hoc shell -- keeps
# LocMem. The test settings (config/settings/test.py) always use LocMem.
_REDIS_CACHE_URL = env("REDIS_CACHE_URL", default="") or (
    redis_cache_location(REDIS_URL) if env("REDIS_URL", default="") else ""
)
if _REDIS_CACHE_URL:
    CACHES = {
        "default": {
            "BACKEND": "django.core.cache.backends.redis.RedisCache",
            "LOCATION": _REDIS_CACHE_URL,
        }
    }
else:
    CACHES = {"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"}}

# --- API / auth ---

REST_FRAMEWORK = {
    # The web session of a trusted device -- the only authenticator that
    # yields CHANNEL_WEB (Phase 4 branch 2). PAT auth is allowlisted per view.
    "DEFAULT_AUTHENTICATION_CLASSES": ("accounts.authentication.DeviceJWTAuthentication",),
    "DEFAULT_PERMISSION_CLASSES": ("rest_framework.permissions.IsAuthenticated",),
    # Phase 4 branch 3: every error body carries a stable `code`
    # (core/api_errors.py, vocabulary in core/error_codes.py) -- the handler
    # for raised exceptions, the renderer as the backstop for error
    # responses views build by hand.
    "EXCEPTION_HANDLER": "core.api_errors.exception_handler",
    "DEFAULT_RENDERER_CLASSES": (
        "core.api_errors.CodedJSONRenderer",
        "rest_framework.renderers.BrowsableAPIRenderer",
    ),
    # Scoped rates (ScopedRateThrottle, counted in the default cache):
    # - "chat": provider-cost message send (assistant/views.py).
    # - "refresh": the anonymous session endpoints (refresh, logout, device
    #   session mint; accounts/urls.py). Django only ever sees the BFF's
    #   address as REMOTE_ADDR, so these are effectively GLOBAL rates, not
    #   per client -- correct for a single-owner system (ADR-008): they bound
    #   refresh-token replay for the whole install. `/auth/enroll` has its
    #   own two-tier throttle (ENROLL_RATE_* below).
    # - "cost": the remaining cost-bearing creates -- agent creation
    #   (synchronous planner LLM call), harness discovery/implementation
    #   jobs (each up to HARNESS_MAX_JOB_COST) and knowledge documents
    #   (embeddings). One shared per-user budget across all of them.
    # - "voice_stt" / "voice_tts" (Phase 6 D9): the two voice endpoints,
    #   per user; TTS is per sentence, hence the higher rate.
    "DEFAULT_THROTTLE_RATES": {
        "chat": "30/min",
        "refresh": "30/min",
        "cost": "60/hour",
        "voice_stt": env("VOICE_STT_RATE", default="20/min"),
        "voice_tts": env("VOICE_TTS_RATE", default="120/min"),
        # Phase 6 branch 3: the "bu ne kadar tuttu?" receipt read.
        "voice_receipt": env("VOICE_RECEIPT_RATE", default="30/min"),
        # Phase 19 D8: the owner's voice settings -- the preview (one TTS
        # call per click, a short fixed sentence) and the catalogue/choice.
        "voice_preview": env("VOICE_PREVIEW_RATE", default="10/min"),
        "voice_settings": env("VOICE_SETTINGS_RATE", default="60/min"),
        # Phase 6 branch 5: HUD event-stream (re)connects; one stream lives
        # at most HUD_STREAM_MAX_SECONDS, so ~1/min per open HUD tab.
        "hud_events": env("HUD_EVENTS_RATE", default="20/min"),
        # Phase 10 branch 5: terminal-panel output streams (one per
        # execution opened in the panel, reconnecting at most once a minute).
        "hud_terminal": env("HUD_TERMINAL_RATE", default="30/min"),
        # Phase 23 D9: the HUD and every open chat read it once a minute.
        "hud_brain": env("HUD_BRAIN_RATE", default="60/min"),
        # Phase 8A branch 3: Claude Code hook-event batches from
        # `friday-hook`, per hook token (one POST per hook invocation).
        "hook_ingest": env("HOOK_INGEST_RATE", default="240/min"),
        # Phase 9 branch 1: node credential rotation, per node owner (a node
        # rotates every NODE_CREDENTIAL_ROTATE_AFTER_DAYS; this only bounds
        # a stolen secret hammering the endpoint).
        "node_rotate": env("NODE_ROTATE_RATE", default="10/hour"),
        # Phase 9 branch 2 (D4): anonymous node pairing (`POST
        # /api/v1/nodes/pair`). Like "refresh" this is effectively global
        # (one owner, one or two Macs); it bounds code guessing on top of
        # the per-code PIN attempt burn. Fails closed when Redis is down.
        "node_pair": env("NODE_PAIR_RATE", default="10/hour"),
        # Phase 11 D3: node voice credential mints, per node owner (the host
        # mints one per child start and <= 60 s before each expiry).
        "node_voice_mint": env("NODE_VOICE_MINT_RATE", default="30/hour"),
        # Phase 11 D5: live-session opens, per owner, so a misbehaving voice
        # child cannot mint empty conversations in a loop.
        "node_voice_session": env("NODE_VOICE_SESSION_RATE", default="60/hour"),
    },
}

SIMPLE_JWT = {
    "ACCESS_TOKEN_LIFETIME": timedelta(minutes=30),
    "REFRESH_TOKEN_LIFETIME": timedelta(days=7),
    "ROTATE_REFRESH_TOKENS": True,
    # A rotated-out refresh token is blacklisted, so a stolen-and-replayed
    # older token stops working after the legitimate client's next refresh.
    "BLACKLIST_AFTER_ROTATION": True,
    "UPDATE_LAST_LOGIN": True,
}

# Django's four stock validators; 12 characters minimum. Enforced wherever
# a password is set through a human-facing path (`bootstrap_owner`). The
# owner's password is only a Django-admin break-glass credential: no API
# endpoint accepts it (Phase 4 branch 2).
AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {
        "NAME": "django.contrib.auth.password_validation.MinimumLengthValidator",
        "OPTIONS": {"min_length": 12},
    },
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]

# CLI personal access tokens (MVP 9 §1) expire (Phase 4 branch 1): the mint
# request may choose a lifetime in days, capped at PAT_MAX_TTL_DAYS;
# omitted, it gets PAT_DEFAULT_TTL_DAYS.
PAT_DEFAULT_TTL_DAYS = env.int("PAT_DEFAULT_TTL_DAYS", default=90)
PAT_MAX_TTL_DAYS = env.int("PAT_MAX_TTL_DAYS", default=365)

# --- Device trust (Phase 4 branch 2, ADR-008 decision 2) ---
#
# There is no signup and no password login: the owner enrolls devices at
# /enroll with a pairing code (`manage.py issue_pairing_code`, or "Yeni cihaz
# eşleştir" on a trusted session) or the remote access key, and each trusted
# device mints its own JWT sessions (accounts/devices.py).

# A device unused for this long can no longer authenticate or mint a
# session (re-enroll it).
DEVICE_IDLE_EXPIRY_DAYS = env.int("DEVICE_IDLE_EXPIRY_DAYS", default=90)
# Friday Node credentials (Phase 9 spike S9.0, ADR-013 decision 2): a
# `kind=node` TrustedDevice holds a `jnd_` secret in the Mac's Keychain and
# never mints a JWT. No browser idle expiry; instead:
# - a hard age cap counted from the last rotation (refused afterwards);
NODE_CREDENTIAL_MAX_AGE_DAYS = env.int("NODE_CREDENTIAL_MAX_AGE_DAYS", default=90)
# - the rotation age the server advertises to the node (`hello.ack`);
NODE_CREDENTIAL_ROTATE_AFTER_DAYS = env.int("NODE_CREDENTIAL_ROTATE_AFTER_DAYS", default=30)
# - a node with no successful connection for this long is expired;
NODE_IDLE_EXPIRY_DAYS = env.int("NODE_IDLE_EXPIRY_DAYS", default=30)
# - after a rotation the previous secret stays valid this long, or until the
#   new secret is first used, whichever comes first.
NODE_ROTATION_GRACE_SECONDS = env.int("NODE_ROTATION_GRACE_SECONDS", default=600)
# Phase 13 D6 ("which PC"): among several online nodes that can serve a
# request nobody named, the one the owner used last wins only if that use
# is this recent (seconds); otherwise Friday asks which PC.
NODE_LAST_ACTIVE_WINDOW_SECONDS = env.int("NODE_LAST_ACTIVE_WINDOW_SECONDS", default=900)

# Friday Node protocol signing (Phase 9 brief D4). NODE_SIGNING_KEY is an
# Ed25519 private key, base64 of its raw 32 bytes, from the environment only
# (`deploy/docker/gen-secrets.sh` writes one); its key id is derived (first
# 16 hex of sha256 of the public key). NODE_SIGNING_KEYS_RETIRED lists
# base64 raw PUBLIC keys that still verify but never sign (rollover is
# re-pairing in Phase 9). A missing or malformed key refuses node pairing
# and invokes (and fails preflight); nothing else is affected.
NODE_SIGNING_KEY = env("NODE_SIGNING_KEY", default="")
NODE_SIGNING_KEYS_RETIRED = env.list("NODE_SIGNING_KEYS_RETIRED", default=[])
# A read `invoke` envelope's lifetime (expires_at - issued_at), at most the
# protocol's 30 s ceiling (nodes.protocol.messages).
NODE_READ_INVOKE_TTL_SECONDS = env.int("NODE_READ_INVOKE_TTL_SECONDS", default=30)
# The largest canonical `result.output` a node may return (64 KiB, D5).
NODE_MAX_RESULT_BYTES = env.int("NODE_MAX_RESULT_BYTES", default=64 * 1024)
# Phase 9 branch 4 (brief D6): the invoke bus. A read waits at most
# NODE_INVOKE_TIMEOUT_SECONDS for its result (below the envelope TTL); a
# result nobody waits for expires from Redis after NODE_RESULT_TTL_SECONDS;
# at most NODE_MAX_INFLIGHT reads per node run at once, counted in Redis
# across web, worker and the gateway (beyond it: `busy`).
NODE_INVOKE_TIMEOUT_SECONDS = env.int("NODE_INVOKE_TIMEOUT_SECONDS", default=10)
NODE_RESULT_TTL_SECONDS = env.int("NODE_RESULT_TTL_SECONDS", default=30)
NODE_MAX_INFLIGHT = env.int("NODE_MAX_INFLIGHT", default=4)
# Phase 10 branch 3 (brief D2, D6, D7). A gate-class grant lives
# NODE_GRANT_TTL_SECONDS (delivery plus the node's 60 s confirmation window;
# refused at boot above the 120 s protocol ceiling). An approved node action
# not dispatched within NODE_ACTION_DISPATCH_MAX_DELAY_SECONDS of its
# decision fails `stale_dispatch` (nothing queued to run later). The
# server-scrubbed output tail is cleared after NODE_ACTION_TAIL_RETENTION_DAYS.
NODE_GRANT_TTL_SECONDS = env.int("NODE_GRANT_TTL_SECONDS", default=90)
NODE_ACTION_DISPATCH_MAX_DELAY_SECONDS = env.int(
    "NODE_ACTION_DISPATCH_MAX_DELAY_SECONDS", default=60
)
NODE_ACTION_TAIL_RETENTION_DAYS = env.int("NODE_ACTION_TAIL_RETENTION_DAYS", default=14)
# PIN pairing codes are accepted only from these networks (LAN gating):
# loopback, RFC 1918, IPv6 ULA and the CGNAT range Tailscale uses. Strong
# codes and the remote key work from any network. Defense in depth, not the
# boundary: codes are issuable only by a trusted principal, single-use,
# short-lived, attempt-burned and hashed.
DEVICE_PAIRING_NETWORKS = [
    net.strip()
    for net in env.list(
        "DEVICE_PAIRING_NETWORKS",
        default=[
            "127.0.0.0/8",
            "::1/128",
            "10.0.0.0/8",
            "172.16.0.0/12",
            "192.168.0.0/16",
            "fc00::/7",
            "100.64.0.0/10",
        ],
    )
    if net.strip()
]
# Django only ever sees the BFF's address. The BFF forwards the browser's IP
# (taken ONLY from its TRUSTED_CLIENT_IP_HEADER, set by the owner's reverse
# proxy) as X-Friday-Client-IP together with X-Friday-BFF-Key; Django
# ignores the IP header unless the key matches this shared secret. Empty =
# no client IP is ever trusted.
# Falls back to the deprecated pre-rename JARVIS_BFF_SHARED_SECRET.
FRIDAY_BFF_SHARED_SECRET = legacy_env.getenv("FRIDAY_BFF_SHARED_SECRET")
# Without a validated client IP (no trusted proxy, e.g. bare `next start`),
# a PIN is accepted only when this is on ("LAN gating off"). Dev default
# true (config/settings/dev.py), production default false: pair with a
# strong code or the remote key instead.
DEVICE_PAIRING_ALLOW_UNKNOWN_IP = env.bool("DEVICE_PAIRING_ALLOW_UNKNOWN_IP", default=False)
# Django admin is the owner password's only use (break-glass, Phase 4 Q3):
# `admin/` is routed only when this is on. Dev default true
# (config/settings/dev.py), production default false.
DJANGO_ADMIN_ENABLED = env.bool("DJANGO_ADMIN_ENABLED", default=False)
# Two-tier enrollment throttle (accounts/throttling.py): a tight limit per
# validated client IP plus a much looser install-wide ceiling, so a flood
# from one source cannot exhaust the bucket the owner needs. Without a
# validated client IP only the global ceiling applies (accepted, documented
# residual risk; the host-shell `issue_pairing_code` path is never
# throttled). Format "<count>/<n><s|m|h|d>", e.g. "5/10m".
ENROLL_RATE_PER_SOURCE = env("ENROLL_RATE_PER_SOURCE", default="5/10m")
ENROLL_RATE_GLOBAL = env("ENROLL_RATE_GLOBAL", default="60/h")

# --- OpenAI-compatible facade (Phase 4 branch 6, ADR-008 decision 6) ---
# `/v1/chat/completions` + `/v1/models` for Open WebUI-class clients, with a
# PAT of kind `openai`: chat only, low trust. Per token: FACADE_RATE requests
# ("<count>/<n><s|m|h|d>"), at most FACADE_MAX_CONCURRENT_STREAMS completions
# in flight (a slot expires after FACADE_STREAM_SLOT_TTL_SECONDS if a worker
# dies mid-stream), and a new user turn (or, for `friday-lite`, the whole
# message list) of at most FACADE_MAX_REQUEST_CHARS characters.
FACADE_RATE = env("FACADE_RATE", default="20/min")
FACADE_MAX_CONCURRENT_STREAMS = env.int("FACADE_MAX_CONCURRENT_STREAMS", default=2)
FACADE_STREAM_SLOT_TTL_SECONDS = env.int("FACADE_STREAM_SLOT_TTL_SECONDS", default=300)
FACADE_MAX_REQUEST_CHARS = env.int("FACADE_MAX_REQUEST_CHARS", default=32000)

# --- Trash (ADR-009) ---
# Soft-deleted knowledge documents and tasks are purged permanently this
# many days after deletion (daily beat task); an explicit earlier purge is
# the gate-class `purge_trash` tool.
TRASH_RETENTION_DAYS = env.int("TRASH_RETENTION_DAYS", default=30)

# --- Continuous-learning ingestion (Phase 8A, ADR-012) ---
# Raw episodes expire this many days after ingestion (owner decision d10):
# 30 in a personal workspace, 14 in a company workspace; a daily beat
# hard-deletes expired rows. Each source gets a daily token budget for
# extraction (D13; the gateway's purpose budgets are the hard stop).
# MEMORY_OWNER_GIT_EMAILS: comma-separated author e-mails whose commits
# (without an agent trailer) count as owner-authored text (D5, branch 4).
MEMORY_EPISODE_TTL_DAYS_PERSONAL = env.int("MEMORY_EPISODE_TTL_DAYS_PERSONAL", default=30)
MEMORY_EPISODE_TTL_DAYS_FIRM = env.int("MEMORY_EPISODE_TTL_DAYS_FIRM", default=14)
MEMORY_INGESTION_DEFAULT_DAILY_TOKEN_BUDGET = env.int(
    "MEMORY_INGESTION_DEFAULT_DAILY_TOKEN_BUDGET", default=40000
)
MEMORY_OWNER_GIT_EMAILS = [
    e.strip().lower() for e in env.list("MEMORY_OWNER_GIT_EMAILS", default=[]) if e.strip()
]
# Claude Code hook relay (Phase 8A branch 3, D6/D12): a coding session with
# no hook event for this many hours shows as `stale` in the sessions API.
# The ingest endpoint's per-token rate is HOOK_INGEST_RATE (throttle scope
# `hook_ingest`, REST_FRAMEWORK above).
MEMORY_CODING_SESSION_STALE_HOURS = env.int("MEMORY_CODING_SESSION_STALE_HOURS", default=24)
# Branch 4 (D5): the git producer's first run (no cursor yet) looks back
# this many days; later runs start an hour before the cursor's committer
# date. The calendar producer reads yesterday and today.
MEMORY_GIT_INGEST_LOOKBACK_DAYS = env.int("MEMORY_GIT_INGEST_LOOKBACK_DAYS", default=2)
# Branch 5 (D10): the morning card lists pending learned proposals created
# in the last this-many days (the caps themselves are code constants in
# memory.ingestion.consolidation, not settings).
MEMORY_LEARNING_DIGEST_DAYS = env.int("MEMORY_LEARNING_DIGEST_DAYS", default=2)
# Phase 8B branch 8 (D13): the transcript pull's beat interval (worker beat,
# `tools.tasks.pull_transcripts_task`; config/celery.py reads the same env).
MEMORY_TRANSCRIPT_PULL_MINUTES = env.int("MEMORY_TRANSCRIPT_PULL_MINUTES", default=15)

# --- Hybrid retrieval (Phase 8B branch 4, brief D8) ---
# `legacy` (default): `memory.context.select_context_memories`, unchanged.
# `hybrid`: full text + vector lists fused with RRF, recency decay and graph
# hops (`memory.retrieval.hybrid`), with a `<memory_fact>` block. The
# closeout flips the default only if the eval set shows hybrid >= legacy.
MEMORY_RETRIEVAL_MODE = env("MEMORY_RETRIEVAL_MODE", default="legacy")
if MEMORY_RETRIEVAL_MODE not in ("legacy", "hybrid"):
    raise ImproperlyConfigured("MEMORY_RETRIEVAL_MODE must be 'legacy' or 'hybrid'.")
# Recency half-life for episodic/work_log memories and learned facts.
MEMORY_RETRIEVAL_HALF_LIFE_DAYS = env.int("MEMORY_RETRIEVAL_HALF_LIFE_DAYS", default=45)
# Graph hops from the top facts (1 or 2; 0 disables the expansion).
MEMORY_RETRIEVAL_HOPS = env.int("MEMORY_RETRIEVAL_HOPS", default=1)
if not 0 <= MEMORY_RETRIEVAL_HOPS <= 2:
    raise ImproperlyConfigured("MEMORY_RETRIEVAL_HOPS must be 0, 1 or 2.")

# --- Memory eval set (Phase 8B branch 3, brief D9) ---
# `memory_eval run|baseline|compare` run only under the eval settings module
# (`config.settings.eval`, its own database), which flips this to True; the
# live settings keep it False, and `memory_eval record` refuses True.
MEMORY_EVAL_MODE = False
# The owner's private, never-committed case set (mode 0700, outside the
# repo). Its results go to `<dir>/results/`.
MEMORY_EVAL_PRIVATE_DIR = env("MEMORY_EVAL_PRIVATE_DIR", default="~/friday-evals")
# Where public-set result files go (CI points it at a temporary directory).
# Kept outside the private directory, which may hold only case files and
# `results/` (`check_private_dir` refuses anything else).
MEMORY_EVAL_RESULTS_DIR = env("MEMORY_EVAL_RESULTS_DIR", default="~/friday-evals-public-results")

CORS_ALLOWED_ORIGINS = [o for o in env.list("CORS_ALLOWED_ORIGINS", default=[]) if o] or [
    "http://localhost:3001"
]
# Phase 17 D9: the MCP endpoint sends no CORS headers, whatever the Origin
# (it also refuses any request carrying an Origin header): CORS applies to
# every path except `/api/v1/mcp`.
CORS_URLS_REGEX = r"^(?!/api/v1/mcp(?:/|$)).*$"

# --- AI gateway (ADR-003) ---

# When on, the deterministic fake provider is selectable (dev/tests/e2e).
# It is filtered out of provider selection entirely when off.
AI_FAKE_PROVIDER = env.bool("AI_FAKE_PROVIDER", default=False)
AI_TIMEOUT_CONNECT = env.int("AI_TIMEOUT_CONNECT", default=10)
AI_TIMEOUT_READ = env.int("AI_TIMEOUT_READ", default=60)
AI_MAX_RETRIES = env.int("AI_MAX_RETRIES", default=2)
AI_RETRY_BACKOFF_SECONDS = env.float("AI_RETRY_BACKOFF_SECONDS", default=0.5)
# Phase 19 D4 (ADR-023): a metered attempt row left `in_flight` this long
# (a lost worker) is closed `lost` by the `ai-close-stale-attempts` beat
# (every 5 min); preflight `ai_in_flight` FAILs on one older than
# AI_IN_FLIGHT_ALERT_MINUTES (the beat is behind).
AI_STALE_ATTEMPT_MINUTES = env.int("AI_STALE_ATTEMPT_MINUTES", default=20)
AI_IN_FLIGHT_ALERT_MINUTES = env.int("AI_IN_FLIGHT_ALERT_MINUTES", default=60)
# Phase 19 D10: the date (YYYY-MM-DD) preflight `ai_budget_overrun` counts
# from. An OWNER step (docs/runbooks/providers-media.md): the day Phase 19
# (branch 1b, budget reservations, merged 2026-12-06) was deployed on this
# install -- never earlier, windows before it predate reservations. Empty =
# not counting yet (the row WARNs); a future date WARNs until it arrives.
AI_BUDGET_OVERRUN_SINCE = env("AI_BUDGET_OVERRUN_SINCE", default="")
# Phase 19 branch 2 (ADR-023 D5/D6): per-purpose routing. Owner-edited env
# only (a UI/DB editor is deferred); validated at startup by
# `AiCoreConfig.ready()` (structure) and by preflight `routing_chains`
# (every name an existing row of the purpose's capability).
# - AI_ROUTING_CHAINS_JSON: {"purpose": ["provider-name", ...]} -- an ordered
#   fallback chain of at most AI_ROUTING_MAX_CHAIN rows, walked in order and
#   filtered by eligibility (active, keyed, personal-data / local-only rules,
#   ceiling for budgeted purposes, not cooling down). A purpose with no
#   chain keeps today's selection (primary + one fallback).
# - AI_ROUTING_HINTS_JSON: {"purpose": "cost" | "latency" | "quality"} --
#   orders the candidates of a purpose WITHOUT a chain, inside the tier-first
#   ordering; never adds a provider eligibility removed.
# - AI_PROVIDER_FAILURE_THRESHOLD consecutive retryable failures cool a
#   provider down for AI_PROVIDER_COOLDOWN_SECONDS (a cache key, no DB
#   write) -- applied to purposes with a chain or hint. Without Redis the
#   cache is LocMem and cooldowns are per process (preflight WARNs).
# - AI_LOCAL_ONLY_PURPOSES: comma list of purposes that may reach only
#   (effectively) local rows, primary included, failing closed (L3).
# - AI_MODEL_CONTEXT_WINDOWS_JSON: {"model_id": tokens}, optional; preflight
#   WARNs when a later chain entry's known window is smaller than the first's.
AI_ROUTING_MAX_CHAIN = 4
AI_ROUTING_CHAINS = env.json("AI_ROUTING_CHAINS_JSON", default={})
AI_ROUTING_HINTS = env.json("AI_ROUTING_HINTS_JSON", default={})
AI_PROVIDER_FAILURE_THRESHOLD = env.int("AI_PROVIDER_FAILURE_THRESHOLD", default=3)
AI_PROVIDER_COOLDOWN_SECONDS = env.int("AI_PROVIDER_COOLDOWN_SECONDS", default=60)
AI_LOCAL_ONLY_PURPOSES = frozenset(
    purpose.strip() for purpose in env.list("AI_LOCAL_ONLY_PURPOSES", default=[]) if purpose.strip()
)
AI_MODEL_CONTEXT_WINDOWS = env.json("AI_MODEL_CONTEXT_WINDOWS_JSON", default={})
# Tier routing map (phase 0 skeleton, MASTER_PLAN §J; full map Phase 5 D11,
# docs/cost/token-optimization.md layer 4): purpose -> tier name
# ("cheap"/"mid"/"strong", ai_core.ModelTier). A purpose's tier only
# REORDERS eligible providers (tier members first, then priority); with no
# ModelTier rows for that tier the gateway keeps plain priority order, so
# the map is inert until `seed_ai_defaults` (or the admin) adds tier rows.
# Deliberately a settings dict, not env/DB, until it needs runtime editing
# (phase-0 brief §4). Every `purpose=` literal in production code must be
# either mapped here or listed in AI_UNTIERED_PURPOSES below -- a CI test
# (ai_core/tests/test_purpose_coverage.py) fails otherwise.
AI_PURPOSE_TIERS = {
    # cheap: classification, argument extraction, short structured summaries
    "router.intent": "cheap",
    "router.task_draft": "cheap",
    "router.connector_args": "cheap",  # Phase 5 branch 4 (D4)
    # Phase 10 D13: the node action argument step (untrusted, re-validated).
    "router.node_action_args": "cheap",
    # Phase 10 D9: the node action trust check (the `control` budget).
    "control.trust_check": "cheap",
    # Phase 12 D6/D18: the morning digest's one spoken summary per run
    # (personal data, local provider, the `proactive` budget).
    "proactive.digest": "cheap",
    # Phase 14 branch 2b (ADR-019): a flow's `llm` step (fenced data,
    # personal-data providers only, the `flows` budget).
    "flows.llm": "cheap",
    # Phase 14 branch 5: the flow drafter (owner present, structured JSON
    # out, re-validated; personal-data providers only, the `flows` budget).
    "flows.draft": "mid",
    # Phase 12 D15/D18: the per-turn instruction-skill matcher (the `skills`
    # budget; a timeout or refusal means "no skill").
    "skills.match": "cheap",
    # Phase 12 D16/D18: the weekly skill curator's one proposal call (the
    # `skills` budget plus `skills_curate_weekly`; a refusal skips the run).
    "skills.curate": "mid",
    # Phase 12 D17/D18: the nightly playbook distillation (one call per repo
    # with enough unused sources; provenance is checked in code).
    "skills.playbook_distill": "mid",
    # Phase 18 D3: the daily experience review's one proposal call per
    # workspace (the `skills` budget plus `skills_propose_daily`; a refusal
    # skips the day and leaves the sources unused).
    "skills.propose": "mid",
    # Phase 18 D4: one `/öğren` knowledge-skill build per learn job (the
    # `skills` budget plus `skills_learn_daily`; the model writes only the
    # index SKILL.md, the page text stays verbatim references).
    "skills.learn": "mid",
    # Phase 18 D6: the chat drafter of a standing intent (owner present; the
    # model only picks a kind, a listed subject and a closed condition; the
    # `intents` budget; the owner confirms the card on the web).
    "intents.draft": "cheap",
    "agent.skill_match": "cheap",
    "harness.briefing": "cheap",
    "harness.diff_summary": "cheap",
    "harness.review_summary": "cheap",
    "facade.ephemeral": "cheap",
    # mid: conversation, extraction, retrieval-grounded steps
    "chat": "mid",
    # Phase 12 D11/D18: the one completion of an async read's follow-up
    # (fenced result, no tools; personal per the read tool's data class).
    "chat.followup": "mid",
    "memory.extraction": "mid",
    "agent.read_step": "mid",
    # Phase 17 D7: the delegate child's next-read planner and its one
    # summary (fenced untrusted pages in, no tools out).
    "agent.delegate": "mid",
    "agent.delegate_summary": "mid",
    # Phase 8A learning loop (brief D9/D10): owner-text episode extraction is
    # a short structured pass; consolidation dedupes, merges and ranks.
    "memory.episode_extraction": "cheap",
    "memory.consolidation": "mid",
    # Phase 8B learning (brief D4/D5/D15): the supersede judgement needs the
    # current facts in view; the weekly reflection finds patterns.
    "memory.fact_reconciliation": "mid",
    "memory.reflection": "mid",
    # Phase 8B branch 3 (D9, D15): eval-set answer generation (eval runs only).
    "memory.eval_answer": "mid",
    # strong: planning
    "agent.plan": "strong",
    # Phase 7 D5 (ADR-026): the Workshop module pack's three purposes. Set
    # whether or not the pack is enabled (strings only; the coverage scan
    # reads `apps/` too). classify routes `auto` mode, change returns patch
    # ops, build returns a whole part stream.
    "workshop.classify": "cheap",
    "workshop.change": "mid",
    "workshop.build": "strong",
    # Phase 7b D9 (ADR-027 decision 5): a new build from one attached
    # picture (a vision call: only `supports_vision` rows are selected).
    "workshop.build_from_image": "strong",
    # Phase 22 D5 (ADR-028 decision 5): a chat turn with an attachment.
    "chat.vision": "mid",
    "chat.document": "mid",
}
# The brief's `UNTIERED_PURPOSES` (D11): purposes that deliberately have no
# tier. Embeddings are pinned by their stored vector dimension (a tier swap
# would silently orphan every stored vector), and external-CLI usage rows
# (`record_external_usage`) have no provider for the gateway to route.
AI_UNTIERED_PURPOSES = frozenset(
    {
        # embeddings
        "memory.retrieval",
        "knowledge.embedding",
        "knowledge.retrieval",
        # external CLI usage (harness containers, ADR-008 decision 1)
        "harness.discovery",
        "harness.implementation",
        "harness.review",
        # speech (Phase 6 D5): capability, not tier, selects audio providers
        "voice.stt",
        "voice.tts",
        # Phase 6 branch 3a (brief "3a"): the Turkish evaluation set's own
        # STT/TTS calls (`manage.py voice_eval`), untiered like the above.
        "voice.eval_stt",
        "voice.eval_tts",
        # `manage.py preflight` (Phase 5 closeout): pinned to one provider at
        # a time (`only_provider`), so a tier would never apply.
        "ops.preflight",
        # Phase 19 D7: image generation -- the capability selects the row.
        "image.generate",
    }
)

# --- Gateway budgets (Phase 6 A3, ADR-003 amendment 2026-11-20) ---
# Phase 23 D3 (ADR-023): the `total_monthly` cap over EVERY gateway call
# (purposes `["*"]`; external harness CLI runs use other keys and are left
# out). Seed value of the row (ai_core migration 0028 and seed_ai_defaults,
# created once); afterwards `manage.py set_total_budget <usd>` changes it.
# Unlike the caps below, an empty or unreadable value means the default, not
# "no cap".
AI_BUDGET_TOTAL_MONTHLY_USD = env("AI_BUDGET_TOTAL_MONTHLY_USD", default="10")
# Seed values for the `audio` ai_core.AIBudget row (`seed_ai_defaults`
# creates it once; afterwards the owner edits the row in the admin, and a
# reseed never overwrites it). The budget covers AI_AUDIO_PURPOSES; local
# speech providers cost 0 and never trip it. Empty = no cap for that window.
AI_AUDIO_PURPOSES = ("voice.stt", "voice.tts")
AI_BUDGET_AUDIO_MONTHLY_USD = env("AI_BUDGET_AUDIO_MONTHLY_USD", default="20")
AI_BUDGET_AUDIO_SESSION_USD = env("AI_BUDGET_AUDIO_SESSION_USD", default="1")
AI_BUDGET_AUDIO_DAILY_USD = env("AI_BUDGET_AUDIO_DAILY_USD", default="")
# Phase 6 branch 3a: the evaluation set's audio calls have their OWN A3 row
# (`voice_eval`, seeded once, owner-editable), so an eval run can never
# exhaust live voice's `audio` cap. The session window is one
# `voice_eval` run (`voice_eval:<run id>`).
AI_VOICE_EVAL_PURPOSES = ("voice.eval_stt", "voice.eval_tts")
AI_BUDGET_VOICE_EVAL_MONTHLY_USD = env("AI_BUDGET_VOICE_EVAL_MONTHLY_USD", default="5")
AI_BUDGET_VOICE_EVAL_RUN_USD = env("AI_BUDGET_VOICE_EVAL_RUN_USD", default="2")
# Phase 8A D13: the learning loop's gateway caps. `learning` is the shared
# monthly cap over both learning purposes (20 USD, ADR-012); each purpose
# also gets its own daily cap. Seeded once by `seed_ai_defaults`
# (`learning`, `learning_extraction_daily`, `learning_consolidation_daily`
# AIBudget rows), owner-editable afterwards. Empty = no cap.
# Phase 8B D15 adds fact reconciliation and the weekly reflection to the
# shared monthly cap, each with its own cap too (`learning_reconciliation_daily`,
# `learning_reflection_weekly`). The reflection runs at most once per
# workspace per ISO week, on Sunday, so its "weekly" cap is enforced as a
# daily window on that one day (AIBudget has no weekly window).
AI_LEARNING_PURPOSES = (
    "memory.episode_extraction",
    "memory.consolidation",
    "memory.fact_reconciliation",
    "memory.reflection",
)
AI_BUDGET_LEARNING_MONTHLY_USD = env("AI_BUDGET_LEARNING_MONTHLY_USD", default="20")
AI_BUDGET_EPISODE_EXTRACTION_DAILY_USD = env("AI_BUDGET_EPISODE_EXTRACTION_DAILY_USD", default="1")
AI_BUDGET_CONSOLIDATION_DAILY_USD = env("AI_BUDGET_CONSOLIDATION_DAILY_USD", default="0.5")
AI_BUDGET_RECONCILIATION_DAILY_USD = env("AI_BUDGET_RECONCILIATION_DAILY_USD", default="0.5")
AI_BUDGET_REFLECTION_WEEKLY_USD = env("AI_BUDGET_REFLECTION_WEEKLY_USD", default="1")
# Phase 8B D9/D15: the `learning_eval` monthly cap over the eval-set answer
# calls, seeded once by `seed_ai_defaults` (owner-editable afterwards). Not in
# AI_LEARNING_PURPOSES: eval spend never eats the nightly learning cap. The
# eval settings module may widen the purposes (the D11 compression compare).
AI_LEARNING_EVAL_PURPOSES = ("memory.eval_answer",)
AI_BUDGET_LEARNING_EVAL_MONTHLY_USD = env("AI_BUDGET_LEARNING_EVAL_MONTHLY_USD", default="5")
# Phase 10 D9: the `control` monthly cap over the node action trust check,
# created once by the ai_core data migration 0008 (and `seed_ai_defaults`),
# owner-editable afterwards. A refused call degrades the verdict to
# `warn:trust_check_unavailable`; it never blocks or approves anything.
AI_CONTROL_PURPOSES = ("control.trust_check",)
AI_BUDGET_CONTROL_MONTHLY_USD = env("AI_BUDGET_CONTROL_MONTHLY_USD", default="5")
# Phase 12 D18: the `proactive` cap over the morning digest's composition
# (3 USD/month, 0.25 USD/day), created once by the ai_core data migration
# 0009 (and `seed_ai_defaults`), owner-editable afterwards. A refused call
# degrades the digest to its template text; the run still succeeds.
AI_PROACTIVE_PURPOSES = ("proactive.digest",)
AI_BUDGET_PROACTIVE_MONTHLY_USD = env("AI_BUDGET_PROACTIVE_MONTHLY_USD", default="3")
AI_BUDGET_PROACTIVE_DAILY_USD = env("AI_BUDGET_PROACTIVE_DAILY_USD", default="0.25")
# Phase 14 branch 2b (ADR-019 decision 7): the `flows` cap over flow `llm`
# steps, created once by the ai_core data migration 0014 (and
# `seed_ai_defaults`), owner-editable afterwards. A refused call fails the
# step (`budget_exceeded`).
# Branch 5 adds the attended drafter (`flows.draft`) to the same row.
AI_FLOWS_PURPOSES = ("flows.llm", "flows.draft")
AI_BUDGET_FLOWS_MONTHLY_USD = env("AI_BUDGET_FLOWS_MONTHLY_USD", default="3")
AI_BUDGET_FLOWS_DAILY_USD = env("AI_BUDGET_FLOWS_DAILY_USD", default="0.25")
# Phase 12 D18: the `skills` cap over the instruction-skill purposes (5 USD
# a month), created once by the ai_core data migration 0010 (and
# `seed_ai_defaults`), owner-editable afterwards. Branches 6/7 add the
# curator and distiller purposes to the row. A refused match means "no
# skill"; the turn is answered without one.
AI_SKILLS_PURPOSES = (
    "skills.match",
    "skills.curate",
    "skills.playbook_distill",
    # Phase 18 D3 (ai_core 0017).
    "skills.propose",
    # Phase 18 D4 (ai_core 0018).
    "skills.learn",
)
AI_BUDGET_SKILLS_MONTHLY_USD = env("AI_BUDGET_SKILLS_MONTHLY_USD", default="5")
# Phase 12 D16/D18: the curator's own cap, 0.5 USD a week. The curator runs
# once per workspace per ISO week, on Sunday, so the weekly cap is a daily
# window on that day (the 8B reflection pattern; AIBudget has no weekly
# window). Created once by the ai_core data migration 0012 (and
# `seed_ai_defaults`) as the `skills_curate_weekly` row; a refusal skips
# that week's proposals (stale marking still runs).
AI_BUDGET_SKILLS_CURATE_WEEKLY_USD = env("AI_BUDGET_SKILLS_CURATE_WEEKLY_USD", default="0.5")
# Phase 12 D17/D18: the playbook distiller's own daily cap inside the
# `skills` cap (the `skills_playbook_daily` row, ai_core migration 0013).
# A refused call skips that repo for the night (counted on the run row).
AI_BUDGET_SKILLS_PLAYBOOK_DAILY_USD = env("AI_BUDGET_SKILLS_PLAYBOOK_DAILY_USD", default="0.5")
# Phase 18 D3: the experience review's own daily cap inside the `skills` cap
# (the `skills_propose_daily` row, ai_core migration 0017). A refused call
# skips that workspace's review for the day (counted on the run row).
AI_BUDGET_SKILLS_PROPOSE_DAILY_USD = env("AI_BUDGET_SKILLS_PROPOSE_DAILY_USD", default="0.3")
# Phase 18 D4: the `/öğren` learn jobs' own daily cap inside the `skills` cap
# (the `skills_learn_daily` row, ai_core migration 0018). A refused call ends
# that job `skipped_budget` (nothing proposed; the text is deleted).
AI_BUDGET_SKILLS_LEARN_DAILY_USD = env("AI_BUDGET_SKILLS_LEARN_DAILY_USD", default="0.3")
# Phase 18 D6: the `intents` cap over the standing-intent drafter (1 USD a
# month; the `intents` row, ai_core migration 0019). A refused draft call
# answers with Friday's template; nothing is drafted.
AI_BUDGET_INTENTS_MONTHLY_USD = env("AI_BUDGET_INTENTS_MONTHLY_USD", default="1")
# Phase 19 D7 (ADR-023): the `image` cap over `image.generate` (the `image`
# row, ai_core migration 0023; seed_ai_defaults creates it too). A refused
# image job ends `budget_exceeded` with nothing stored. Local images cost 0,
# so IMAGE_MAX_PER_DAY caps their count instead.
AI_BUDGET_IMAGE_MONTHLY_USD = env("AI_BUDGET_IMAGE_MONTHLY_USD", default="3")
AI_BUDGET_IMAGE_DAILY_USD = env("AI_BUDGET_IMAGE_DAILY_USD", default="0.5")
# Phase 22 D5 (ADR-028 decision 5): the `attachments` cap over `chat.vision`
# and `chat.document` (the `attachments` row, ai_core migration 0026;
# seed_ai_defaults creates it too). An all-local call is never refused.
AI_BUDGET_ATTACHMENTS_MONTHLY_USD = env("AI_BUDGET_ATTACHMENTS_MONTHLY_USD", default="10")
AI_BUDGET_ATTACHMENTS_DAILY_USD = env("AI_BUDGET_ATTACHMENTS_DAILY_USD", default="2")

# --- Generated images (Phase 19 D7, ADR-023; `media` app) ---
# Output checks are stdlib only (`ai_core.images`): PNG/JPEG/WebP by
# signature, at most IMAGE_MAX_BYTES, each side within IMAGE_MIN_SIDE..
# IMAGE_MAX_SIDE (providers round sizes; the actual size is recorded). The
# requested size is one of IMAGE_SIZES (a closed set). Images live in Postgres
# (no files on disk); one not marked `kept` moves to the trash after
# IMAGE_RETENTION_DAYS (restorable for TRASH_RETENTION_DAYS more). A
# workspace's images (trashed included, until purged) may use at most
# IMAGE_STORAGE_MAX_MB: a new card is refused `storage_full` and Friday never
# deletes to make room.
IMAGE_MAX_BYTES = env.int("IMAGE_MAX_BYTES", default=8 * 1024 * 1024)
IMAGE_MIN_SIDE = 256
IMAGE_MAX_SIDE = 2048
IMAGE_SIZES = ("512x512", "1024x1024", "1024x1536", "1536x1024")
IMAGE_DEFAULT_SIZE = "1024x1024"
IMAGE_RETENTION_DAYS = env.int("IMAGE_RETENTION_DAYS", default=90)
IMAGE_STORAGE_MAX_MB = env.int("IMAGE_STORAGE_MAX_MB", default=512)
IMAGE_MAX_PER_DAY = env.int("IMAGE_MAX_PER_DAY", default=20)
# Image servers are slow: the read timeout of one image request (seconds).
IMAGE_TIMEOUT_READ = env.int("IMAGE_TIMEOUT_READ", default=180)
# The path under a row's base_url the OpenAI-compatible adapter posts to:
# the OpenAI shape `images/generations` (a local image server), except rows
# named here. OpenRouter documents `POST /api/v1/images` (same request and
# response shape; fixture ai_core/tests/fixtures/openrouter_images.json).
IMAGE_ENDPOINT_PATHS = {"openrouter-image": "images"}
if not 1 <= IMAGE_MAX_PER_DAY <= 1000:
    raise ImproperlyConfigured("IMAGE_MAX_PER_DAY must be between 1 and 1000.")
if not 1 <= IMAGE_MAX_BYTES <= 32 * 1024 * 1024:
    raise ImproperlyConfigured("IMAGE_MAX_BYTES must be between 1 byte and 32 MB.")

# --- Media reference images (Phase 7b branch 4, brief D10, ADR-027 d6) ---
# A sanitised reference picture an `image_generate` card may carry
# (`media.ImageReference`). It counts toward IMAGE_STORAGE_MAX_MB with the
# generated images. One that no pending card or unfinished job needs moves to
# the trash IMAGE_REFERENCE_RETENTION_DAYS after it was stored and is purged
# TRASH_RETENTION_DAYS later; a job keeps the reference's sha256 after the
# purge.
IMAGE_REFERENCE_RETENTION_DAYS = env.int("IMAGE_REFERENCE_RETENTION_DAYS", default=30)
if not 1 <= IMAGE_REFERENCE_RETENTION_DAYS <= 365:
    raise ImproperlyConfigured("IMAGE_REFERENCE_RETENTION_DAYS must be between 1 and 365.")

# --- Gateway image inputs (Phase 7b branch 2, brief D5-D7, ADR-027 d3/d4) ---
# `complete(..., images=...)` (vision) and `generate_image(...,
# reference_image=...)` reach ONLY rows flagged `supports_vision` /
# `supports_image_reference` (owner step: `manage.py
# set_provider_image_inputs`); none -> NoProviderAvailable, never a silent
# text-only call. At most AI_VISION_MAX_IMAGES pictures per call. Each picture
# adds an input-token ESTIMATE (not a guaranteed ceiling) of
# min(AI_VISION_TOKENS_PER_IMAGE_MAX, max(AI_VISION_TOKENS_PER_IMAGE,
# ceil(w x h / 750))) to the reservation. Input images are PNG/JPEG only,
# sanitised stdlib-only (`ai_core.images.sanitize_input`), at most
# AI_VISION_MAX_BYTES, each side within AI_VISION_MIN_SIDE..AI_VISION_MAX_SIDE
# and at most AI_VISION_MAX_PIXELS. IMAGE_EDIT_ENDPOINT_PATHS: per row name,
# the PATH (never a host) under the row's own base_url a reference-image
# request is posted to (default `images/edits`).
AI_VISION_MAX_IMAGES = env.int("AI_VISION_MAX_IMAGES", default=4)
AI_VISION_TOKENS_PER_IMAGE = env.int("AI_VISION_TOKENS_PER_IMAGE", default=1600)
AI_VISION_TOKENS_PER_IMAGE_MAX = env.int("AI_VISION_TOKENS_PER_IMAGE_MAX", default=8000)
AI_VISION_MAX_BYTES = env.int("AI_VISION_MAX_BYTES", default=4 * 1024 * 1024)
AI_VISION_MIN_SIDE = env.int("AI_VISION_MIN_SIDE", default=32)
AI_VISION_MAX_SIDE = env.int("AI_VISION_MAX_SIDE", default=8000)
AI_VISION_MAX_PIXELS = env.int("AI_VISION_MAX_PIXELS", default=40_000_000)
IMAGE_EDIT_ENDPOINT_PATHS = {}


def _vision_bounds():
    ranges = (
        ("AI_VISION_MAX_IMAGES", AI_VISION_MAX_IMAGES, 1, 8),
        ("AI_VISION_TOKENS_PER_IMAGE", AI_VISION_TOKENS_PER_IMAGE, 256, 10_000),
        ("AI_VISION_TOKENS_PER_IMAGE_MAX", AI_VISION_TOKENS_PER_IMAGE_MAX, 1600, 50_000),
        ("AI_VISION_MAX_BYTES", AI_VISION_MAX_BYTES, 64 * 1024, 5 * 1024 * 1024),
        ("AI_VISION_MIN_SIDE", AI_VISION_MIN_SIDE, 16, 1024),
        ("AI_VISION_MAX_SIDE", AI_VISION_MAX_SIDE, 512, 16_384),
        ("AI_VISION_MAX_PIXELS", AI_VISION_MAX_PIXELS, 1_000_000, 100_000_000),
    )
    for name, value, low, high in ranges:
        if not low <= value <= high:
            raise ImproperlyConfigured(f"{name} must be between {low} and {high}.")
    if AI_VISION_TOKENS_PER_IMAGE_MAX < AI_VISION_TOKENS_PER_IMAGE:
        raise ImproperlyConfigured(
            "AI_VISION_TOKENS_PER_IMAGE_MAX must be at least AI_VISION_TOKENS_PER_IMAGE."
        )
    if AI_VISION_MIN_SIDE > AI_VISION_MAX_SIDE:
        raise ImproperlyConfigured("AI_VISION_MIN_SIDE must not exceed AI_VISION_MAX_SIDE.")
    for name, path in IMAGE_EDIT_ENDPOINT_PATHS.items():
        text = str(path or "")
        # Mirrors `openai_compat.EDIT_PATH_REFUSED` (settings import no app):
        # no host, parent step, query, fragment, backslash or percent-encoding.
        refused = (":", "..", "?", "#", "%", "\\", "//")
        if (
            not text.strip("/")
            or text.startswith("//")
            or any(c in text.strip("/") for c in refused)
        ):
            raise ImproperlyConfigured(
                f"IMAGE_EDIT_ENDPOINT_PATHS[{name!r}] must be a relative path (no host)."
            )


_vision_bounds()

# --- Chat attachments (Phase 22, ADR-028; brief D13) ---
# ATTACHMENTS_ENABLED=false: every attachment route answers 404, retention
# keeps emptying the store. Text files (.txt, .md) up to
# ATTACHMENT_TEXT_MAX_BYTES; stored text is cut at ATTACHMENT_TEXT_MAX_CHARS
# (pictures: AI_VISION_MAX_BYTES above). At most ATTACHMENTS_PER_DAY uploads
# per workspace per local day; live and trashed content together within
# ATTACHMENT_STORAGE_MAX_MB (Friday never deletes to make room). Not used in
# a message for ATTACHMENT_UNATTACHED_HOURS, or first used more than
# ATTACHMENT_RETENTION_DAYS ago: to the trash, deleted TRASH_RETENTION_DAYS
# later. Every name here is forwarded by deploy/docker/compose.yml.
# PDF (D8): text only, read by a child process limited in wall clock (its CPU
# time is 2 s less), memory and pages. ATTACHMENT_PDF_ENABLED=false: a .pdf is
# refused as an unsupported type.
ATTACHMENTS_ENABLED = env.bool("ATTACHMENTS_ENABLED", default=True)
ATTACHMENT_TEXT_MAX_BYTES = env.int("ATTACHMENT_TEXT_MAX_BYTES", default=1_000_000)
ATTACHMENT_TEXT_MAX_CHARS = env.int("ATTACHMENT_TEXT_MAX_CHARS", default=200_000)
ATTACHMENTS_PER_DAY = env.int("ATTACHMENTS_PER_DAY", default=100)
ATTACHMENT_STORAGE_MAX_MB = env.int("ATTACHMENT_STORAGE_MAX_MB", default=256)
ATTACHMENT_UNATTACHED_HOURS = env.int("ATTACHMENT_UNATTACHED_HOURS", default=24)
ATTACHMENT_RETENTION_DAYS = env.int("ATTACHMENT_RETENTION_DAYS", default=90)
# One message (branch 2): how many attachments (pictures also within
# AI_VISION_MAX_IMAGES), how many characters of its documents reach the model
# together, and the read timeout in seconds of the model call (a local model
# can take minutes over a picture; AI_TIMEOUT_READ still applies if longer).
ATTACHMENT_MAX_PER_TURN = env.int("ATTACHMENT_MAX_PER_TURN", default=4)
ATTACHMENT_TURN_MAX_CHARS = env.int("ATTACHMENT_TURN_MAX_CHARS", default=24_000)
ATTACHMENT_VISION_TIMEOUT_READ = env.int("ATTACHMENT_VISION_TIMEOUT_READ", default=180)
ATTACHMENT_PDF_ENABLED = env.bool("ATTACHMENT_PDF_ENABLED", default=True)
ATTACHMENT_PDF_MAX_BYTES = env.int("ATTACHMENT_PDF_MAX_BYTES", default=10_485_760)
ATTACHMENT_PDF_MAX_PAGES = env.int("ATTACHMENT_PDF_MAX_PAGES", default=100)
ATTACHMENT_PDF_TIMEOUT_SECONDS = env.int("ATTACHMENT_PDF_TIMEOUT_SECONDS", default=15)
ATTACHMENT_PDF_MEMORY_MB = env.int("ATTACHMENT_PDF_MEMORY_MB", default=512)


def _attachment_bounds():
    ranges = (
        ("ATTACHMENT_TEXT_MAX_BYTES", ATTACHMENT_TEXT_MAX_BYTES, 1_000, 5_000_000),
        ("ATTACHMENT_TEXT_MAX_CHARS", ATTACHMENT_TEXT_MAX_CHARS, 10_000, 250_000),
        ("ATTACHMENTS_PER_DAY", ATTACHMENTS_PER_DAY, 1, 500),
        ("ATTACHMENT_STORAGE_MAX_MB", ATTACHMENT_STORAGE_MAX_MB, 16, 4_096),
        ("ATTACHMENT_UNATTACHED_HOURS", ATTACHMENT_UNATTACHED_HOURS, 1, 168),
        ("ATTACHMENT_RETENTION_DAYS", ATTACHMENT_RETENTION_DAYS, 1, 3_650),
        ("ATTACHMENT_MAX_PER_TURN", ATTACHMENT_MAX_PER_TURN, 1, 8),
        ("ATTACHMENT_TURN_MAX_CHARS", ATTACHMENT_TURN_MAX_CHARS, 2_000, 200_000),
        ("ATTACHMENT_VISION_TIMEOUT_READ", ATTACHMENT_VISION_TIMEOUT_READ, 30, 600),
        ("ATTACHMENT_PDF_MAX_BYTES", ATTACHMENT_PDF_MAX_BYTES, 65_536, 20_971_520),
        ("ATTACHMENT_PDF_MAX_PAGES", ATTACHMENT_PDF_MAX_PAGES, 1, 300),
        ("ATTACHMENT_PDF_TIMEOUT_SECONDS", ATTACHMENT_PDF_TIMEOUT_SECONDS, 5, 30),
        ("ATTACHMENT_PDF_MEMORY_MB", ATTACHMENT_PDF_MEMORY_MB, 256, 1_024),
    )
    for name, value, low, high in ranges:
        if not low <= value <= high:
            raise ImproperlyConfigured(f"{name} must be between {low} and {high}.")


_attachment_bounds()

# --- Workshop module pack (Phase 7, ADR-026; `apps.modules.workshop`) ---
# Read whether or not the pack is installed (WORKSHOP_ENABLED above): plain
# numbers, no secret, no URL. Caps in USD are per build (the receipt total,
# and the `workshop` budget's session window), per workspace per local day,
# and the `workshop` budget's own daily/monthly windows (the effective daily
# bound is the LOWER of that installation-wide window and the per-workspace
# WORKSHOP_DAILY_CAP_USD). The validator limits bound a model's output
# (brief D3); hard ceilings below refuse a boot outside them.
WORKSHOP_BUILD_CAP_USD = env.float("WORKSHOP_BUILD_CAP_USD", default=1.50)
WORKSHOP_DAILY_CAP_USD = env.float("WORKSHOP_DAILY_CAP_USD", default=3.00)
WORKSHOP_CALLS_PER_DAY = env.int("WORKSHOP_CALLS_PER_DAY", default=60)
AI_BUDGET_WORKSHOP_MONTHLY_USD = env("AI_BUDGET_WORKSHOP_MONTHLY_USD", default="15")
AI_BUDGET_WORKSHOP_DAILY_USD = env("AI_BUDGET_WORKSHOP_DAILY_USD", default="3")
WORKSHOP_MAX_PARTS = env.int("WORKSHOP_MAX_PARTS", default=120)
WORKSHOP_MAX_DEPTH = env.int("WORKSHOP_MAX_DEPTH", default=8)
WORKSHOP_MAX_TRIANGLES = env.int("WORKSHOP_MAX_TRIANGLES", default=150_000)
WORKSHOP_MAX_SPEC_BYTES = env.int("WORKSHOP_MAX_SPEC_BYTES", default=65_536)
WORKSHOP_MAX_OUTPUT_BYTES = env.int("WORKSHOP_MAX_OUTPUT_BYTES", default=98_304)
WORKSHOP_MAX_LABEL_CHARS = env.int("WORKSHOP_MAX_LABEL_CHARS", default=60)
WORKSHOP_MAX_PATCH_OPS = env.int("WORKSHOP_MAX_PATCH_OPS", default=50)
WORKSHOP_MAX_PROMPT_CHARS = env.int("WORKSHOP_MAX_PROMPT_CHARS", default=2000)
WORKSHOP_MAX_VERSIONS_PER_BUILD = env.int("WORKSHOP_MAX_VERSIONS_PER_BUILD", default=200)
WORKSHOP_CALL_TIMEOUT_S = env.int("WORKSHOP_CALL_TIMEOUT_S", default=300)
WORKSHOP_UNSAVED_RETENTION_DAYS = env.int("WORKSHOP_UNSAVED_RETENTION_DAYS", default=14)


def _workshop_bounds():
    """Brief D6: the hard ceilings. Every other WORKSHOP_* value only has to
    be a positive count (it can only make the pack stricter)."""
    import math as _math

    ranges = (
        ("WORKSHOP_BUILD_CAP_USD", WORKSHOP_BUILD_CAP_USD, 0.01, 10),
        ("WORKSHOP_DAILY_CAP_USD", WORKSHOP_DAILY_CAP_USD, 0.01, 50),
        ("WORKSHOP_CALL_TIMEOUT_S", WORKSHOP_CALL_TIMEOUT_S, 120, 900),
        ("WORKSHOP_CALLS_PER_DAY", WORKSHOP_CALLS_PER_DAY, 1, 500),
        ("WORKSHOP_MAX_PARTS", WORKSHOP_MAX_PARTS, 1, 500),
        ("WORKSHOP_MAX_TRIANGLES", WORKSHOP_MAX_TRIANGLES, 1000, 500_000),
        ("WORKSHOP_MAX_PROMPT_CHARS", WORKSHOP_MAX_PROMPT_CHARS, 100, 8000),
    )
    for name, value, low, high in ranges:
        if not (_math.isfinite(value) and low <= value <= high):
            raise ImproperlyConfigured(f"{name} must be between {low} and {high}.")
    for name in (
        "WORKSHOP_MAX_DEPTH",
        "WORKSHOP_MAX_SPEC_BYTES",
        "WORKSHOP_MAX_OUTPUT_BYTES",
        "WORKSHOP_MAX_LABEL_CHARS",
        "WORKSHOP_MAX_PATCH_OPS",
        "WORKSHOP_MAX_VERSIONS_PER_BUILD",
        "WORKSHOP_UNSAVED_RETENTION_DAYS",
    ):
        if globals()[name] < 1:
            raise ImproperlyConfigured(f"{name} must be at least 1.")


_workshop_bounds()

# --- Phase 7b branch 1: pack wake routes and Workshop voice drafts ---
# (ADR-027 decision 2.) The kernel logs (route name and milliseconds only) a
# module-pack wake-route handler slower than ASSISTANT_PACK_ROUTE_SLOW_MS; a
# log threshold only, a handler is never interrupted. WORKSHOP_VOICE_ROUTE
# registers the pack's `workshop.design` route (only while the pack is
# installed); a voice draft lives WORKSHOP_DRAFT_TTL_HOURS and at most
# WORKSHOP_MAX_LIVE_DRAFTS are live per workspace. Read whether or not the
# pack is installed; no secret, no URL.
ASSISTANT_PACK_ROUTE_SLOW_MS = env.int("ASSISTANT_PACK_ROUTE_SLOW_MS", default=200)
WORKSHOP_VOICE_ROUTE = env.bool("WORKSHOP_VOICE_ROUTE", default=True)
WORKSHOP_DRAFT_TTL_HOURS = env.int("WORKSHOP_DRAFT_TTL_HOURS", default=24)
WORKSHOP_MAX_LIVE_DRAFTS = env.int("WORKSHOP_MAX_LIVE_DRAFTS", default=20)
for _name, _value, _low, _high in (
    ("ASSISTANT_PACK_ROUTE_SLOW_MS", ASSISTANT_PACK_ROUTE_SLOW_MS, 10, 5000),
    ("WORKSHOP_DRAFT_TTL_HOURS", WORKSHOP_DRAFT_TTL_HOURS, 1, 168),
    ("WORKSHOP_MAX_LIVE_DRAFTS", WORKSHOP_MAX_LIVE_DRAFTS, 1, 100),
):
    if not _low <= _value <= _high:
        raise ImproperlyConfigured(f"{_name} must be between {_low} and {_high}.")
del _name, _value, _low, _high

# --- Phase 7b branch 3: Workshop picture-in (ADR-027 decision 5) ---
# A picture the owner attaches on /workshop (sanitised, stored in Postgres):
# at most WORKSHOP_REFERENCES_PER_DAY uploads per workspace per local day;
# the workspace's live + trashed pictures together stay within
# WORKSHOP_REFERENCE_STORAGE_MAX_MB (Friday never deletes to make room); a
# picture no call used moves to the trash after
# WORKSHOP_REFERENCE_UNATTACHED_HOURS (purged TRASH_RETENTION_DAYS later).
# Read whether or not the pack is installed; no secret, no URL.
WORKSHOP_REFERENCES_PER_DAY = env.int("WORKSHOP_REFERENCES_PER_DAY", default=30)
WORKSHOP_REFERENCE_STORAGE_MAX_MB = env.int("WORKSHOP_REFERENCE_STORAGE_MAX_MB", default=200)
WORKSHOP_REFERENCE_UNATTACHED_HOURS = env.int("WORKSHOP_REFERENCE_UNATTACHED_HOURS", default=24)
for _name, _value, _low, _high in (
    ("WORKSHOP_REFERENCES_PER_DAY", WORKSHOP_REFERENCES_PER_DAY, 1, 200),
    ("WORKSHOP_REFERENCE_STORAGE_MAX_MB", WORKSHOP_REFERENCE_STORAGE_MAX_MB, 10, 2000),
    ("WORKSHOP_REFERENCE_UNATTACHED_HOURS", WORKSHOP_REFERENCE_UNATTACHED_HOURS, 1, 720),
):
    if not _low <= _value <= _high:
        raise ImproperlyConfigured(f"{_name} must be between {_low} and {_high}.")
del _name, _value, _low, _high

# --- Phase 7b branch 5: Workshop studio finish (ADR-027 decision 6) ---
# "Stüdyo fotoğrafı" on a version: the owner's optional note, appended to
# Friday's fixed style template, is at most WORKSHOP_FINISH_NOTE_MAX_CHARS
# (0-1000; 0 turns the note off). The card itself is media's
# `image_generate` (IMAGE_* settings). Read whether or not the pack is
# installed; no secret, no URL.
WORKSHOP_FINISH_NOTE_MAX_CHARS = env.int("WORKSHOP_FINISH_NOTE_MAX_CHARS", default=300)
if not 0 <= WORKSHOP_FINISH_NOTE_MAX_CHARS <= 1000:
    raise ImproperlyConfigured("WORKSHOP_FINISH_NOTE_MAX_CHARS must be between 0 and 1000.")

# --- Pre-send compression stage (Phase 8B branch 6, brief D11) ---
# `ai_core/compression.py`: shortens long prior assistant replies through
# the `compressor` sidecar (Headroom, deploy/compressor/, internal network,
# no egress). Off by default, per purpose, with a hard code-level bypass set
# (`COMPRESSION_BYPASS`) that wins over this list. A purpose is added here
# only with a recorded `memory_eval compare --compression <purpose>` result
# that is not `inconclusive`, <= 1 point accuracy loss and zero extra leaks
# (the brief's go/no-go table). `chat` is the only candidate today.
AI_COMPRESSION_ENABLED = env.bool("AI_COMPRESSION_ENABLED", default=False)
AI_COMPRESSION_PURPOSES = frozenset(env.list("AI_COMPRESSION_PURPOSES", default=[]))
AI_COMPRESSION_URL = env("AI_COMPRESSION_URL", default="http://compressor:8080/compress")
# On a timeout or error the original messages are sent (fail open).
AI_COMPRESSION_TIMEOUT_MS = env.int("AI_COMPRESSION_TIMEOUT_MS", default=300)

# --- Voice / speech gateway (Phase 6 branch 1, ADR-011) ---
# Utterance cap (D2/D3): 30 s of 16 kHz mono PCM16 = 960 KB, below Django's
# 2.5 MB in-memory upload threshold, so audio never touches disk.
VOICE_MAX_UTTERANCE_SECONDS = env.int("VOICE_MAX_UTTERANCE_SECONDS", default=30)
# TTS caps (D3/D7): text per /voice/speech request and the synthesized
# audio's maximum duration (longer output is rejected, never passed on).
VOICE_TTS_MAX_CHARS = env.int("VOICE_TTS_MAX_CHARS", default=400)
VOICE_TTS_MAX_SECONDS = env.int("VOICE_TTS_MAX_SECONDS", default=60)
# STT language hint passed as `params["language"]` by the voice app (Q7);
# "" = provider auto-detect.
VOICE_STT_LANGUAGE = env("VOICE_STT_LANGUAGE", default="tr")
# Default TTS voice for a provider with no route/provider-specific voice.
VOICE_TTS_VOICE = env("VOICE_TTS_VOICE", default="tr_TR-dfki-medium")
# A2: language -> provider row name + voice (+ optional response_format /
# pcm_sample_rate). The routed provider is used only if it is eligible
# (active, keyed, personal_data_allowed); otherwise the gateway falls back
# to priority order among eligible rows. Switching `tr` to OpenRouter after
# the branch-3a listening test is VOICE_TTS_ROUTE_TR_PROVIDER=openrouter-tts
# plus the owner's d2 toggle on that row.
VOICE_TTS_ROUTES = {
    "tr": {
        "provider": env("VOICE_TTS_ROUTE_TR_PROVIDER", default="voice-tts-local"),
        "voice": env("VOICE_TTS_ROUTE_TR_VOICE", default="tr_TR-dfki-medium"),
    },
    "en": {
        "provider": env("VOICE_TTS_ROUTE_EN_PROVIDER", default="voice-tts-local-en"),
        "voice": env("VOICE_TTS_ROUTE_EN_VOICE", default="en_US-lessac-medium"),
    },
}
# Per-provider TTS defaults (voice id, wire format). OpenRouter's
# /audio/speech returns `pcm` or `mp3` only (spike A1); the adapter wraps
# PCM into WAV.
VOICE_TTS_PROVIDER_PARAMS = {
    "openrouter-tts": {
        "voice": env("OPENROUTER_TTS_VOICE", default="alloy"),
        "response_format": "pcm",
    },
}
# Phase 19 D8 (ADR-023): extra local voices. A comma list of
# `<lang>:<model id>` (e.g. `tr:speaches-ai/piper-tr_TR-fahrettin-medium`);
# `seed_ai_defaults` creates one TTS row per entry (`voice-tts-<slug>`: local,
# personal-data-allowed, cost 0, priority 7+, on the VOICE_BASE_URL server,
# keyed by the VOICE_API_KEY placeholder), because speaches picks the voice by
# model id. Pulling the voice into speaches is an owner step
# (docs/runbooks/voice-setup.md section 2a); Friday downloads nothing.
VOICE_TTS_EXTRA_VOICES = env("VOICE_TTS_EXTRA_VOICES", default="")
# The closed list of voice ids the owner may pick for `openrouter-tts`
# (usable only while that row is active and personal-data-allowed, the d2
# step). Default: the current OPENROUTER_TTS_VOICE only.
OPENROUTER_TTS_VOICES = [
    v.strip() for v in env("OPENROUTER_TTS_VOICES", default="").split(",") if v.strip()
] or [VOICE_TTS_PROVIDER_PARAMS["openrouter-tts"]["voice"]]
# The fixed sentence the voice preview speaks, per language (never owner
# text: the preview is a short, known call).
VOICE_PREVIEW_TEXTS = {
    "tr": "Merhaba, ben Friday. Bu sesle konuşmamı ister misin?",
    "en": "Hello, I am Friday. Would you like me to speak with this voice?",
}
# A5: `voice.VoiceTurnTrace` rows (stage timings only) are pruned daily
# after this many days (config/celery.py).
VOICE_TRACE_RETENTION_DAYS = env.int("VOICE_TRACE_RETENTION_DAYS", default=30)
# --- Turkish evaluation set (Phase 6 branch 3a, brief A4/A5) ---
# `manage.py voice_eval`. The owner's recordings live OUTSIDE the repo
# (biometric data) in a mode-0700 directory; only the manifest
# (`docs/voice/eval-manifest.md`: file names, sha256, reference text,
# condition) is committed. Result files (0600) and the latency baseline are
# written outside the repo too.
VOICE_EVAL_SET_DIR = env("VOICE_EVAL_SET_DIR", default="~/FridayEval/asr")
VOICE_EVAL_RESULTS_DIR = env("VOICE_EVAL_RESULTS_DIR", default="~/FridayEval/results")
VOICE_EVAL_BASELINE = env("VOICE_EVAL_BASELINE", default="~/FridayEval/latency-baseline.json")
# Empty = `<repo>/docs/voice/eval-manifest.md` (BASE_DIR's parent).
VOICE_EVAL_MANIFEST = env("VOICE_EVAL_MANIFEST", default="")
# --- Live voice on the node (Phase 11 D3/D5) ---
# Hard lifetime of a `node_voice` token (minted by the node secret, handed
# to the voice child). Refused at boot above one hour: a leaked child
# credential must stay short-lived.
VOICE_LIVE_TOKEN_TTL_SECONDS = env.int("VOICE_LIVE_TOKEN_TTL_SECONDS", default=900)
if not 60 <= VOICE_LIVE_TOKEN_TTL_SECONDS <= 3600:
    raise ImproperlyConfigured("VOICE_LIVE_TOKEN_TTL_SECONDS must be between 60 and 3600.")
# A newer mint shortens the device's previous token to now + this grace
# (instead of revoking it), so a request in flight during rotation succeeds.
VOICE_LIVE_ROTATION_GRACE_SECONDS = env.int("VOICE_LIVE_ROTATION_GRACE_SECONDS", default=30)
if not 0 <= VOICE_LIVE_ROTATION_GRACE_SECONDS <= 300:
    raise ImproperlyConfigured("VOICE_LIVE_ROTATION_GRACE_SECONDS must be between 0 and 300.")
# `POST /api/v1/voice/live/sessions` reuses the latest live conversation
# whose last activity is younger than this; otherwise it opens a new one.
VOICE_LIVE_CONVERSATION_REUSE_MINUTES = env.int("VOICE_LIVE_CONVERSATION_REUSE_MINUTES", default=30)
# Phase 11 D11 (roadmap d3): always-on wake mode on the node is permitted
# only while this is on AND, for the wake model the child loaded, the latest
# `household` evaluation (>= 24 h) has a FAR per hour <= the budget and the
# latest `positives` evaluation an FRR <= the budget, both measured at the
# threshold and refractory period the child runs at. The server can only
# say no: it never turns always-on on when the Mac chose push-to-talk.
VOICE_LIVE_ALWAYS_ON_ENABLED = env.bool("VOICE_LIVE_ALWAYS_ON_ENABLED", default=False)
VOICE_LIVE_MAX_FAR_PER_HOUR = env("VOICE_LIVE_MAX_FAR_PER_HOUR", default="0.2")
VOICE_LIVE_MAX_FRR = env("VOICE_LIVE_MAX_FRR", default="0.10")
try:
    _far_budget = Decimal(VOICE_LIVE_MAX_FAR_PER_HOUR)
    _frr_budget = Decimal(VOICE_LIVE_MAX_FRR)
except InvalidOperation as _exc:
    raise ImproperlyConfigured(
        "VOICE_LIVE_MAX_FAR_PER_HOUR / VOICE_LIVE_MAX_FRR: decimals."
    ) from _exc
if not (_far_budget.is_finite() and _far_budget >= 0 and _frr_budget.is_finite()):
    raise ImproperlyConfigured("VOICE_LIVE_MAX_FAR_PER_HOUR / VOICE_LIVE_MAX_FRR: finite, >= 0.")
if not 0 <= _frr_budget <= 1:
    raise ImproperlyConfigured("VOICE_LIVE_MAX_FRR must be between 0 and 1.")
# Phase 11 D12: the storm backstop -- more transcriptions than this per node
# device in a sliding 60 s window engage `accounts.VoiceLiveMute` (423 on
# every node voice route until the owner releases it on screen).
VOICE_LIVE_STORM_MAX_STT_PER_MINUTE = env.int("VOICE_LIVE_STORM_MAX_STT_PER_MINUTE", default=8)
if VOICE_LIVE_STORM_MAX_STT_PER_MINUTE < 1:
    raise ImproperlyConfigured("VOICE_LIVE_STORM_MAX_STT_PER_MINUTE must be at least 1.")
# The voice upload cap (VOICE_MAX_UTTERANCE_SECONDS, 960 KB at 30 s) must
# stay below FILE_UPLOAD_MAX_MEMORY_SIZE (Django default 2.5 MB, unset
# here): the transcription view installs only the in-memory upload handler,
# so audio never touches disk (D2).

# --- Preflight (Phase 5 closeout, `manage.py preflight`) ---
# Live checks of the running stack. Each URL left empty makes its check a
# warning ("not configured"), never a failure.
# Backend liveness URL, e.g. http://localhost:8000/healthz inside `web`.
PREFLIGHT_WEB_URL = env("PREFLIGHT_WEB_URL", default="")
# The Next.js BFF's base URL (served page, its scripts, its build id).
PREFLIGHT_BFF_URL = env("PREFLIGHT_BFF_URL", default="")
# The built frontend's `.next/BUILD_ID`, compared with the served build.
PREFLIGHT_FRONTEND_BUILD_ID_FILE = env("PREFLIGHT_FRONTEND_BUILD_ID_FILE", default="")
PREFLIGHT_TIMEOUT_SECONDS = env.int("PREFLIGHT_TIMEOUT_SECONDS", default=10)
# Phase 23 D10: what the owner told `make friday` to leave off
# (deploy/host/friday_start.py), so that `/kurulum` does not call it a fault.
# Kept as text: `config.setup_page` reads the same words as the script does.
FRIDAY_START_VOICE = env("FRIDAY_START_VOICE", default="true")
FRIDAY_START_MAC_APP = env("FRIDAY_START_MAC_APP", default="true")
# Phase 6 closeout (brief A7): "a `?mute=1` voice tab is silent" is browser
# behaviour, so the `voice_mute` check runs a real browser -- normally
#   npm --prefix ../frontend run test:e2e -- e2e/voice-mute.e2e.ts
# against the running BFF (split with shlex, run without a shell, output
# dropped). Empty = the check is a warning.
PREFLIGHT_VOICE_MUTE_CMD = env("PREFLIGHT_VOICE_MUTE_CMD", default="")
PREFLIGHT_VOICE_MUTE_TIMEOUT_SECONDS = env.int("PREFLIGHT_VOICE_MUTE_TIMEOUT_SECONDS", default=180)
# Phase 8A closeout: the `learning_scrubber` check runs the scrubber over the
# labelled corpus. Empty = the committed `memory/tests/scrubber_corpus/`
# shipped with the backend; a missing directory makes the check a warning.
PREFLIGHT_SCRUBBER_CORPUS_DIR = env("PREFLIGHT_SCRUBBER_CORPUS_DIR", default="")
# Phase 9 closeout: the node checks. PREFLIGHT_NODE_GATEWAY_URL is the
# node-gateway's liveness URL (`http://node-gateway:8002/healthz` inside the
# compose network); empty = `node_gateway` is a warning and the gateway's key
# id is not compared. NODE_TLS_PIN_SHA256 (base64 or hex sha256 of the
# served certificate's SubjectPublicKeyInfo) and PREFLIGHT_NODE_TLS_URL (the
# public https/wss URL the proxy serves `/ws/node/v1` on): when both are
# set, `node_tls_pin` compares the served SPKI with the pin.
PREFLIGHT_NODE_GATEWAY_URL = env("PREFLIGHT_NODE_GATEWAY_URL", default="")
NODE_TLS_PIN_SHA256 = env("NODE_TLS_PIN_SHA256", default="")
PREFLIGHT_NODE_TLS_URL = env("PREFLIGHT_NODE_TLS_URL", default="")
# Phase 10 closeout: the date (ISO, YYYY-MM-DD) the owner recorded the
# ADR-014 evidence run of the escape suite under macOS `srt` (Mac session M3)
# in ADR-014's implementation notes. Empty = pending owner evaluation: the
# `node_escape_suite` preflight check is then a warning, never a failure.
NODE_ESCAPE_EVIDENCE_RECORDED_ON = env("NODE_ESCAPE_EVIDENCE_RECORDED_ON", default="")
# Phase 11 closeout: the one-line JSON result the nightly self-trigger run on
# the Mac writes (`friday-voice selftest --nightly --result-file`, Mac
# session M3), read by `voice_live_selftest`. Empty or missing = pending owner
# evaluation (a warning); a failed last run is a failure.
VOICE_LIVE_SELFTEST_RESULT_PATH = env("VOICE_LIVE_SELFTEST_RESULT_PATH", default="")
# The `node/friday-voice` checkout `friday_voice_conformance` hashes against
# its `conformance.lock`. Empty = `<repo>/node/friday-voice` next to the
# backend; absent (the backend image ships no `node/`) = a warning.
PREFLIGHT_FRIDAY_VOICE_DIR = env("PREFLIGHT_FRIDAY_VOICE_DIR", default="")
# Phase 13 branch 7 (ADR-017, brief D14/D15): the home-server rows
# (`check_home`). The two status files the host's backup and drill scripts
# write (deploy/home/; deploy/docker/compose.home.yml binds them read-only
# into web). Empty = the row warns (not configured); a configured path with
# no readable file fails. Preflight reads only these files, never a dump.
HOME_BACKUP_STATUS_PATH = env("HOME_BACKUP_STATUS_PATH", default="")
HOME_RESTORE_DRILL_STATUS_PATH = env("HOME_RESTORE_DRILL_STATUS_PATH", default="")
# `home_backup_fresh`: pass <= warn hours, warn up to fail hours, then fail.
HOME_BACKUP_WARN_HOURS = env.int("HOME_BACKUP_WARN_HOURS", default=26)
HOME_BACKUP_FAIL_HOURS = env.int("HOME_BACKUP_FAIL_HOURS", default=72)
# `home_restore_drill_age`: pass <= warn days with `result: pass`, warn up to
# fail days, then fail (or at once when the last drill failed).
HOME_DRILL_WARN_DAYS = env.int("HOME_DRILL_WARN_DAYS", default=35)
HOME_DRILL_FAIL_DAYS = env.int("HOME_DRILL_FAIL_DAYS", default=90)
# The owner's attestation (ISO date) that the server's disk is LUKS
# encrypted (runbook step 1); a container cannot see the host's disks.
# Empty = `home_disk_encryption` warns.
HOME_FDE_CONFIRMED_ON = env("HOME_FDE_CONFIRMED_ON", default="")
# Phase 13b D1 (ADR-017 amendment 1): the host platform the owner DECLARES
# (`linux` | `macos`; a container cannot tell Docker Desktop's or OrbStack's
# Linux VM from a Linux host). `macos` = the interim server on the MacBook:
# `home_server_platform` warns (Friday is down while the Mac sleeps) and
# `home_disk_encryption` reads HOME_FDE_CONFIRMED_ON as the FileVault
# attestation (always a warning there). Any other value fails the row.
HOME_SERVER_PLATFORM = env("HOME_SERVER_PLATFORM", default="linux")
# Phase 13b D2 (ADR-017 amendment 2): the NON-SECRET identifier of the
# off-site restic repository (e.g. `s3:https://<account-id>.r2.
# cloudflarestorage.com/<bucket>`, the host's RESTIC_REPOSITORY value, never
# a key). Set = `home_backup_fresh` also requires the last backup's
# recorded `repository` to equal it. Empty = the age rules only ("off-site
# pending"). A value with userinfo (`@`) or a query (`?`) fails the row.
HOME_BACKUP_OFFSITE_REPOSITORY = env("HOME_BACKUP_OFFSITE_REPOSITORY", default="")
# Phase 13 closeout (brief D15): the `node/friday-node-linux` checkout
# `linux_node_vendor` hashes against its `vendor.lock`. Empty =
# `<repo>/node/friday-node-linux` next to the backend; absent (the backend
# image ships no `node/`) = a warning.
PREFLIGHT_LINUX_NODE_DIR = env("PREFLIGHT_LINUX_NODE_DIR", default="")

# --- Knowledge/RAG (MVP 3) ---

# Chunking (knowledge.chunking): fixed-size character chunks with overlap,
# paragraph/sentence boundary aware where possible.
KNOWLEDGE_CHUNK_SIZE = env.int("KNOWLEDGE_CHUNK_SIZE", default=1000)
KNOWLEDGE_CHUNK_OVERLAP = env.int("KNOWLEDGE_CHUNK_OVERLAP", default=150)
# Upload size cap for pasted_text/file_upload (branch 2 sources only).
KNOWLEDGE_MAX_UPLOAD_BYTES = env.int("KNOWLEDGE_MAX_UPLOAD_BYTES", default=1_000_000)

# Django's DATA_UPLOAD_MAX_MEMORY_SIZE gates the raw JSON request body before
# any view code runs. JSON `\uXXXX`-escaping can inflate non-ASCII pasted text
# up to ~3x its decoded UTF-8 size on the wire, so a document within
# KNOWLEDGE_MAX_UPLOAD_BYTES could otherwise be rejected by Django's global
# body-size check before create_pasted_text_document's definitive decoded-size
# check ever runs (review finding). Scale the ceiling off the actual accepted
# content size — with headroom for the escaping ratio plus the request's other
# fields — rather than hand-picking an unrelated number.
DATA_UPLOAD_MAX_MEMORY_SIZE = env.int(
    "DATA_UPLOAD_MAX_MEMORY_SIZE", default=max(2_621_440, KNOWLEDGE_MAX_UPLOAD_BYTES * 4)
)

# `url` source ingestion (branch 3): each redirect hop is independently
# re-resolved and re-validated (knowledge.url_fetch), never followed natively
# by the HTTP client — capped so a malicious or misconfigured server can't
# force an unbounded chain of hops.
KNOWLEDGE_URL_MAX_REDIRECTS = env.int("KNOWLEDGE_URL_MAX_REDIRECTS", default=3)

# Obsidian vault (human-readable memory mirror — ADR-005). Filesystem export
# is the `vault_export` gated tool (MVP 5 §3, tools/export.py) — the first
# write/delete action to go through the approval gate (CLAUDE.md rule 4).
# Tier 1 (tools.vault_paths.validate_vault_root_string) validates this
# string with zero filesystem access; tier 2 (only meaningful in the worker
# container, where the vault is actually bind-mounted) checks it exists as
# a real directory.
OBSIDIAN_VAULT_PATH = env("OBSIDIAN_VAULT_PATH", default="")

# Approval gate (ADR-004, MVP 5 §1). A `pending` ApprovalRequest older than
# this is expired — by the periodic sweep (approvals.tasks) and, as a
# backstop, by the decision endpoints themselves regardless of the sweep's
# timing.
APPROVAL_REQUEST_TTL_HOURS = env.int("APPROVAL_REQUEST_TTL_HOURS", default=24)

# --- HUD (Phase 6 branch 5, brief A8) ---
# `GET /api/v1/hud/events`: one bounded SSE stream per HUD tab. It re-reads
# its sections every HUD_STREAM_INTERVAL_SECONDS and closes itself after
# HUD_STREAM_MAX_SECONDS (the client reconnects after HUD_STREAM_RETRY_MS,
# re-running auth and every permission check), so a sync worker is never
# held indefinitely.
HUD_STREAM_INTERVAL_SECONDS = env.int("HUD_STREAM_INTERVAL_SECONDS", default=5)
HUD_STREAM_MAX_SECONDS = env.int("HUD_STREAM_MAX_SECONDS", default=55)
HUD_STREAM_RETRY_MS = env.int("HUD_STREAM_RETRY_MS", default=3000)
# Items per HUD list (pending approvals, today's tasks).
HUD_LIST_LIMIT = env.int("HUD_LIST_LIMIT", default=8)
# A request approved this recently counts as "tool running" on the HUD.
HUD_TOOL_RUNNING_SECONDS = env.int("HUD_TOOL_RUNNING_SECONDS", default=30)
# A provider's last call within this window decides its health status
# (ok / down); older or none is "unknown".
HUD_PROVIDER_WINDOW_MINUTES = env.int("HUD_PROVIDER_WINDOW_MINUTES", default=30)
# Where `manage.py preflight` leaves its last summary for the health panel
# (the shared cache; `ops` is a leaf no app imports, the key is the only
# coupling). Kept for HUD_PREFLIGHT_CACHE_SECONDS.
HUD_PREFLIGHT_CACHE_KEY = "ops:preflight:last"
HUD_PREFLIGHT_CACHE_SECONDS = env.int("HUD_PREFLIGHT_CACHE_SECONDS", default=7 * 24 * 3600)
# Phase 10 D12: `GET /api/v1/hud/terminal/<execution_id>/stream` polls the
# node output Redis stream this often (it never blocks on Redis); it shares
# HUD_STREAM_MAX_SECONDS / HUD_STREAM_RETRY_MS with the event stream.
HUD_TERMINAL_POLL_SECONDS = env.float("HUD_TERMINAL_POLL_SECONDS", default=0.5)

# --- Connectors (Phase 5 branch 4, ADR-010, brief D1-D6) ---

# Manifests are code (`connectors/manifests/`); these are only the runtime
# bounds. Server URLs and credentials are never settings: each manifest names
# its own env vars (URL on the Friday side, credential in the sidecar only).
# A read runs in the chat request thread, bounded by this timeout (D4).
CONNECTOR_READ_TIMEOUT_SECONDS = env.int("CONNECTOR_READ_TIMEOUT_SECONDS", default=10)
# What survives of a read (text + structuredContent), in characters -- the
# harness transcript cap. Anything longer is truncated and flagged (D4).
CONNECTOR_RESULT_MAX_CHARS = env.int("CONNECTOR_RESULT_MAX_CHARS", default=8000)
# Hard cap on the bytes of any single MCP HTTP response body, enforced while
# it streams in -- before parsing -- so a runaway server cannot exhaust the
# web or worker process within the timeout (D4). Over it: protocol_error.
CONNECTOR_RESPONSE_MAX_BYTES = env.int("CONNECTOR_RESPONSE_MAX_BYTES", default=1_048_576)
# A gated write's single send (D6), and the pin/health check before it.
CONNECTOR_WRITE_TIMEOUT_SECONDS = env.int("CONNECTOR_WRITE_TIMEOUT_SECONDS", default=30)
CONNECTOR_HEALTH_TIMEOUT_SECONDS = env.int("CONNECTOR_HEALTH_TIMEOUT_SECONDS", default=10)
# A write's claim lease: longer than the send timeout plus the pin check, so
# a live worker never loses its lease mid-call. A lease that expires anyway
# means the worker was lost -> `unknown_outcome`, never a re-send (D6).
CONNECTOR_WRITE_LEASE_SECONDS = env.int("CONNECTOR_WRITE_LEASE_SECONDS", default=120)
# n8n (Phase 12 D9-D12, docs/mcp/n8n.md). The relay sidecar's internal URL is
# NOT a setting: the manifest names `N8N_MCP_URL`, read from the environment
# at call time; the bearer lives only in the `n8n-relay` sidecar
# (`RELAY_BEARER_TOKEN`). The one tunable: how long an async read's one
# call may take (D11; the worker never retries it).
N8N_ASYNC_READ_TIMEOUT_SECONDS = env.int("N8N_ASYNC_READ_TIMEOUT_SECONDS", default=120)
# Phase 12 closeout: the relay sidecar's tool ceiling (`BRIDGE_ALLOWED_TOOLS`
# there), names only. Compose hands the same variable with the same default
# to the sidecar and to web/worker, so `manage.py preflight` (`n8n_allowlist`)
# can compare it with the manifest. Never read by any request path.
N8N_RELAY_ALLOWED_TOOLS = env(
    "N8N_RELAY_ALLOWED_TOOLS", default="wf_Ab12Cd34Ef56Gh78,wf_Hb34Kd56Mf78Np90"
)
# Google bridge (Phase 5 branch 8, brief D9). Credentials are NOT settings:
# `GOOGLE_OAUTH_CLIENT_ID` / `_CLIENT_SECRET` / `_REFRESH_TOKEN` are read from
# the environment at call time by `connectors.bridges.google` only (never
# stored, cached, audited or logged). The one tunable: how much of a mail's
# text body `mail_read` keeps (the whole read is still bounded by
# CONNECTOR_RESULT_MAX_CHARS).
GOOGLE_MAIL_BODY_MAX_CHARS = env.int("GOOGLE_MAIL_BODY_MAX_CHARS", default=6000)

# Home Assistant native bridge (Phase 5 branch 7, brief D8, R5). The base URL
# and the token are NOT settings: `connectors.bridges.home_assistant` reads
# `HA_BASE_URL` / `HA_TOKEN` from the environment at call time only. These
# two can only narrow the code-defined maximum (`bridges/home_assistant.py`
# `SERVICES`): unset/empty = the code maximum; names outside it are ignored.
HA_ALLOWED_DOMAINS = env.list("HA_ALLOWED_DOMAINS", default=[])
# Wake-on-LAN targets; empty = `wake_on_lan.send_magic_packet` is refused.
HA_WOL_ALLOWED_MACS = env.list("HA_WOL_ALLOWED_MACS", default=[])
# Phase 13b (ADR-018, brief D6/D8): the direct-execute home media class.
# Nothing is direct until the owner flags an entity on /connectors (and
# branch 1c's executor is merged). The env kill switch turns every
# would-be direct call back into an approval card, whatever the owner's
# /connectors toggle says. Rate limits are direct calls per sliding minute
# for the owner (global) and per entity; over a limit -> the card. 0
# disables the class. `HA_DIRECT_VOLUME_MAX` is the initial owner maximum
# for a direct `volume_set` (0..1; the owner changes it on /connectors).
HA_DIRECT_MEDIA_KILL_SWITCH = env.bool("HA_DIRECT_MEDIA_KILL_SWITCH", default=False)
HA_DIRECT_RATE_GLOBAL_PER_MINUTE = env.int("HA_DIRECT_RATE_GLOBAL_PER_MINUTE", default=30)
HA_DIRECT_RATE_ENTITY_PER_MINUTE = env.int("HA_DIRECT_RATE_ENTITY_PER_MINUTE", default=10)
HA_DIRECT_VOLUME_MAX = env.float("HA_DIRECT_VOLUME_MAX", default=0.6)
if not 0.0 <= HA_DIRECT_VOLUME_MAX <= 1.0:
    raise ImproperlyConfigured("HA_DIRECT_VOLUME_MAX must be between 0 and 1.")
if HA_DIRECT_RATE_GLOBAL_PER_MINUTE < 0 or HA_DIRECT_RATE_ENTITY_PER_MINUTE < 0:
    raise ImproperlyConfigured("HA_DIRECT_RATE_*_PER_MINUTE must be 0 or more (0 disables).")

# --- Agent runtime (MVP 7) ---

# Plan step-count bound (brief §1, user-mandated brake #1): a planner call
# returning more steps than this rejects the whole plan (Agent.status =
# failed) rather than truncating it. Proposed default, adjustable.
AGENT_MAX_PLAN_STEPS = env.int("AGENT_MAX_PLAN_STEPS", default=10)

# Per-step execution window (brief §3, brake #2a) -- the Celery step-advance
# task's own soft/hard time limit, covering one step's actual work (a read
# step's embed+summarize calls; a gate-worthy step's local transition).
# Not the human approval/confirmation wait, which is unbounded up to
# ApprovalRequest's own expiry sweep.
AGENT_STEP_TIMEOUT_SECONDS = env.int("AGENT_STEP_TIMEOUT_SECONDS", default=60)

# Consecutive-failure halt (brief §3, brake #2b): zero internal retries --
# a step fails once and counts toward this bound, full stop.
AGENT_MAX_CONSECUTIVE_FAILURES = env.int("AGENT_MAX_CONSECUTIVE_FAILURES", default=2)

# Resource/token budget (brief §3, brake #2c): a per-Agent gateway-call
# ceiling (Agent.gateway_calls_used), checked before starting a NEW read
# step -- a step already in flight is allowed to finish, so this is a soft
# start-condition ceiling with a deliberate bounded one-step overshoot, not
# a hard never-exceed cap.
AGENT_MAX_GATEWAY_CALLS = env.int("AGENT_MAX_GATEWAY_CALLS", default=20)

# Recovery scan (Codex round-2 fix, branch 3): mirrors memory/knowledge/
# tools' identical recovery-grace convention. A `read`-kind AgentStep still
# `running` past this long since its own last update was never finalized by
# its own worker (crash, OOM-kill, or Celery's hard `time_limit` SIGKILLing
# the child before the soft-limit handler could run) -- must exceed
# AGENT_STEP_TIMEOUT_SECONDS + the Celery hard-limit buffer (asserted in
# agents/tasks.py) or the scan could reclaim a step still legitimately
# in flight.
AGENT_STEP_RECOVERY_GRACE_SECONDS = env.int("AGENT_STEP_RECOVERY_GRACE_SECONDS", default=180)

# An Agent stuck `running` this long since its own last update, with no
# currently-running step, suggests its on_commit dispatch to the next
# pending step was lost (e.g. broker down at commit time) -- mirrors
# knowledge's/tools' identical `PENDING_RECOVERY_GRACE_SECONDS`.
AGENT_DISPATCH_RECOVERY_GRACE_SECONDS = env.int("AGENT_DISPATCH_RECOVERY_GRACE_SECONDS", default=60)

# A third distinct "lost on_commit callback" gap (Codex round-4 fix): the
# approval-resume signal (agents/signals.py) also registers its resume via
# an in-memory `transaction.on_commit` callback -- if the process exits
# after the ApprovalRequest's own decision commits but before that callback
# runs, the decision is durable but the Agent/AgentStep are never told
# about it. An AgentStep still `blocked_on_approval` this long after its
# linked ApprovalRequest was actually decided (`decided_at`) means that
# callback was lost -- reconciled by calling `resume_after_approval_decision`
# directly.
AGENT_APPROVAL_RESUME_RECOVERY_GRACE_SECONDS = env.int(
    "AGENT_APPROVAL_RESUME_RECOVERY_GRACE_SECONDS", default=60
)

# --- Delegate sub-agent (Phase 17 D7, ADR-021 decision 8) ---
# `agent_delegate(task)`: a bounded child run (depth 1) that may call only
# web_search / web_fetch / browser_read. At most this many reads, this many
# gateway calls in total (planner calls + the one summary), this wall clock
# in seconds before the summary, and this many prompt+completion tokens in
# total (the cost budget: reads stop once it is spent). At most this many
# delegates per workspace per day (one running per conversation, always).
AGENT_DELEGATE_MAX_STEPS = env.int("AGENT_DELEGATE_MAX_STEPS", default=6)
AGENT_DELEGATE_MAX_GATEWAY_CALLS = env.int("AGENT_DELEGATE_MAX_GATEWAY_CALLS", default=8)
AGENT_DELEGATE_WALL_SECONDS = env.int("AGENT_DELEGATE_WALL_SECONDS", default=120)
AGENT_DELEGATE_MAX_TOKENS = env.int("AGENT_DELEGATE_MAX_TOKENS", default=60000)
AGENT_DELEGATE_PER_DAY = env.int("AGENT_DELEGATE_PER_DAY", default=20)
# Each read result is cut to this many characters before it enters the
# child's prompt (fenced), so six reads cannot blow the context window.
AGENT_DELEGATE_READ_MAX_CHARS = env.int("AGENT_DELEGATE_READ_MAX_CHARS", default=4000)

# --- Harness runner (Phase 2 branch 2, brief §2) ---

# Runtime brake (brief §2, brake #1) -- the Celery job task's own soft time
# limit, covering the container's whole run (clone + CLI invocation).
HARNESS_MAX_JOB_SECONDS = env.int("HARNESS_MAX_JOB_SECONDS", default=1800)

# Cost/budget ceiling (brief §2, brake #2), checked against the CLI's own
# reported cost after the run completes -- an agent without a reliable
# reported cost figure is simply not offered as a choice at all (brief,
# Codex round-1 MEDIUM), so this ceiling is never silently unenforced.
# A plain string, not a float -- consumers wrap it in `Decimal(str(...))`
# so cost comparisons never pick up binary-float rounding error.
HARNESS_MAX_JOB_COST = env("HARNESS_MAX_JOB_COST", default="1.00")

# Kill switch (brief §2, brake #3): grace period between `docker stop`
# (SIGTERM, lets the CLI exit cleanly) and `docker kill` (SIGKILL) when
# tearing a container down, whether via cancellation or brake enforcement.
HARNESS_KILL_GRACE_SECONDS = env.int("HARNESS_KILL_GRACE_SECONDS", default=10)

# How often the owning Celery task polls `HarnessJob.cancel_requested`
# while its container is running (brief, Codex round-4 MEDIUM fix: a
# non-blocking wait loop around the whole container lifetime, not just a
# check "between phases" -- a cancel during the one long-running phase,
# the CLI invocation itself, must be observed before it exits on its own).
HARNESS_CANCEL_POLL_SECONDS = env.int("HARNESS_CANCEL_POLL_SECONDS", default=2)

# The Celery task's own soft_time_limit must exceed HARNESS_MAX_JOB_SECONDS
# by this much (Codex code-review P2, branch 2 round 5: an earlier draft
# set soft_time_limit == HARNESS_MAX_JOB_SECONDS exactly, racing the wait
# loop's own internal timeout check -- if Celery's limit fired while the
# loop was still mid-teardown/capture/finalize, the interrupted work was
# abandoned and the outer safety net could duplicate or lose the outcome).
# Covers capturing logs, tearing the container down, and writing the
# terminal ModelUsage/HarnessJob state -- all Docker-control calls the
# wait loop's own timeout branch already runs before returning. Must cover
# the worst-case sum of every Docker-control call this path can make
# (Codex code-review P2, branch 2 round 7: the old default of 30s covered
# barely one of these calls, let alone all of them; round 8: the round-7
# fix's own math missed `_teardown_container()`'s `container_is_running()`
# inspect call between `stop_container` and `kill_container`, one more
# full `_DOCKER_CONTROL_TIMEOUT_SECONDS` the 150s draft didn't cover):
#   capture_logs      _DOCKER_CONTROL_TIMEOUT_SECONDS                 = 30
#   stop_container    HARNESS_KILL_GRACE_SECONDS + _DOCKER_CONTROL_...= 10 + 30 = 40
#   container_is_running (inspect, before kill)  _DOCKER_CONTROL_...  = 30
#   kill_container     _DOCKER_CONTROL_TIMEOUT_SECONDS (if running)   = 30
#   remove_container   _DOCKER_CONTROL_TIMEOUT_SECONDS                = 30
#                                                              total   = 160
# 180s leaves headroom above that worst case without drifting out of sync
# every time one of those timeouts changes.
HARNESS_CELERY_FINALIZATION_BUFFER_SECONDS = env.int(
    "HARNESS_CELERY_FINALIZATION_BUFFER_SECONDS", default=180
)

# Recovery scan (brief §2, brake #4): mirrors agents'/memory's/knowledge's/
# tools' identical recovery-grace convention. A job still `running` past
# HARNESS_MAX_JOB_SECONDS plus this buffer, never finalized by its own
# worker (crash/OOM/hard-kill), is swept -- the sweep uses the job's own
# `container_id` to run the same stop/kill/rm sequence, rather than
# assuming a dead worker means a dead container.
HARNESS_RECOVERY_GRACE_SECONDS = env.int("HARNESS_RECOVERY_GRACE_SECONDS", default=300)

# A second, distinct recovery case (Codex code-review P2, branch 2 round
# 2; mirrors agents' identical AGENT_DISPATCH_RECOVERY_GRACE_SECONDS): a
# HarnessJob still `pending` this long since creation had its
# transaction.on_commit-scheduled dispatch lost (e.g. the broker was down
# at commit time -- the exact swallowed-exception path in
# harness.services.dispatch_harness_job). Simply re-dispatched; the
# execution engine's own `_claim_job` fencing makes this safe even if the
# original dispatch actually does arrive later.
HARNESS_DISPATCH_RECOVERY_GRACE_SECONDS = env.int(
    "HARNESS_DISPATCH_RECOVERY_GRACE_SECONDS", default=60
)

# A third, distinct recovery case (Codex code-review P2, branch 2 round 7):
# a job that already finalized as `failed`/`cancelled`/`succeeded` can still
# carry a non-empty `container_id` if its own `_safe_remove_container` call
# genuinely failed (as opposed to "already gone") -- that container is then
# leaked on the host with nothing left to ever revisit it, since the first
# recovery case above only ever sweeps `status=running` jobs. Swept once a
# terminal job has sat this long since its last update, to avoid racing an
# in-flight finalize that is still legitimately retrying removal itself.
HARNESS_LEAKED_CONTAINER_RECOVERY_GRACE_SECONDS = env.int(
    "HARNESS_LEAKED_CONTAINER_RECOVERY_GRACE_SECONDS", default=300
)

# Per-agent container image (brief: "a single Friday-owned Dockerfile per
# supported agent, pinned to a specific, recorded base-image digest --
# never `latest`" -- see harness/docker/*.Dockerfile). Image *tags* are
# configured here rather than hardcoded so a reviewed digest bump
# (the brief's own "reviewed bump/rebuild cadence") is an env change, not
# a code change.
HARNESS_IMAGE_CLAUDE_CODE = env(
    "HARNESS_IMAGE_CLAUDE_CODE", default="friday-harness-claude-code:unbuilt"
)
HARNESS_IMAGE_CODEX_CLI = env("HARNESS_IMAGE_CODEX_CLI", default="friday-harness-codex-cli:unbuilt")
# Phase 8B branch 5 (brief D10): the Graphify AST-only image
# (harness/docker/graphify.Dockerfile, `graphifyy` hash-pinned). It runs
# with `--network none`, a read-only root and a size-capped tmpfs `/work`.
HARNESS_IMAGE_GRAPHIFY = env("HARNESS_IMAGE_GRAPHIFY", default="friday-harness-graphify:0.9.103")
HARNESS_GRAPHIFY_TMPFS_SIZE = env("HARNESS_GRAPHIFY_TMPFS_SIZE", default="1g")

# Docker network implementing the container policy's egress allowlist
# (brief: "no general internet access... enforced via Docker network
# policy"). Provisioning the actual restricted-egress network is runner
# setup, not application code -- this only names which network a launched
# container joins.
HARNESS_DOCKER_NETWORK = env("HARNESS_DOCKER_NETWORK", default="friday-harness-egress")

# Resource limits applied to every launched container (brief: "a runaway or
# hostile process inside the container cannot exhaust the runner").
HARNESS_CONTAINER_MEMORY = env("HARNESS_CONTAINER_MEMORY", default="2g")
HARNESS_CONTAINER_CPUS = env("HARNESS_CONTAINER_CPUS", default="1.0")
HARNESS_CONTAINER_PIDS_LIMIT = env.int("HARNESS_CONTAINER_PIDS_LIMIT", default=256)

# --- Harness writable runner (Phase 3 branch 1, brief §boundary) ---

# The push/clean-clone credential for HarnessImplementationJob, resolved
# from env only -- never stored on HarnessRepo (Phase 2 branch 1's "no
# credentials field" rule stands; CLAUDE.md "secrets only via env"). A
# single SSH deploy key shared across every registered repo, mirroring
# harness.execution._resolve_cli_env's identical one-credential-per-
# capability simplicity -- a per-repo credential matrix is a real feature
# this phase doesn't need yet. Empty by default: a repo needing
# implementation/push (not just discovery) genuinely can't be used for
# that until this is configured -- fails closed, not a silent no-auth
# attempt.
HARNESS_GIT_SSH_KEY_PATH = env("HARNESS_GIT_SSH_KEY_PATH", default="")

# --- Harness implementation jobs (Phase 3 branch 2, brief §boundary) ---

# Self-modification hard-block (ADR-004: "agents can never modify their own
# definitions or permissions"): remote URLs recognized as "this Friday
# installation itself", compared via core.repo_identity's canonical
# normalizer, not exact string match -- so the https/ssh/scp-like forms of
# the same remote are all correctly recognized. Empty by default -- and since
# Phase 3 branch 5 an empty list REFUSES every implementation job (fail
# closed): the guard cannot tell whether a repo is Friday itself until the
# owner configures this installation's own remote(s) here.
HARNESS_SELF_REPO_IDENTIFIERS = [
    value.strip()
    for value in env.list("HARNESS_SELF_REPO_IDENTIFIERS", default=[])
    if value.strip()
]

# Harness job-distribution policy (Phase 5 D11; replaces the Phase 3
# `_SELECTABLE_*_AGENTS` sets in harness/services.py). Per job kind: the
# `default` agent used when the owner names none (agent_routing_reason
# "policy:default"), the owner-`selectable` agents ("owner_selected"), and
# for implementation the cross-vendor `reviewers` pairing implementer ->
# reviewer (review rows record "policy:cross_vendor"). The `codex_cli`
# implementation slot exists (its image and write-mode wrapper ship) but
# stays off until its write-mode vendor terms are verified -- add it to
# `selectable` AND give it a reviewer to turn it on. ADR-008 decision 3:
# a Django system check (harness.checks, `harness.E001`...) refuses to boot
# on any self-pairing, a selectable implementer without a reviewer, or an
# unknown agent. Not env-configurable: this is policy, changed in code
# review, not per deployment.
HARNESS_AGENT_POLICY = {
    "discovery": {
        "default": "claude_code",
        "selectable": ["claude_code"],
    },
    "implementation": {
        "default": "claude_code",
        "selectable": ["claude_code"],  # "codex_cli" slot: off
        "reviewers": {"claude_code": "codex_cli"},
    },
}

# How long a finished-but-undecided implementation worktree is kept on disk
# waiting for a Gate B (push approval) decision, across however long the
# owner takes and across a possible worker restart (brief §boundary,
# "worktree lifetime across the Gate-B wait"). The recovery scan (branch 4)
# sweeps and fails closed any worktree past this deadline whose job never
# reached a terminal state -- a backstop, not the primary cleanup path
# (every terminal transition cleans up its own worktree immediately).
HARNESS_WORKTREE_RETENTION_HOURS = env.int("HARNESS_WORKTREE_RETENTION_HOURS", default=72)
# Phase 12 D17: where attached skill versions appear inside an
# implementation container -- the agent's user-level skills directory
# (`HOME=/home/harness` in both wrapper images), mounted read-only from
# `{workspace_dir}/skills` (outside the clone).
HARNESS_CONTAINER_SKILLS_PATH = env(
    "HARNESS_CONTAINER_SKILLS_PATH", default="/home/harness/.claude/skills"
)

# --- Harness v3 drivers (Phase 10 brief D10, branch 6) ---
#
# A driver replaces only the "run the CLI once" step of an implementation
# run with a long-lived, bidirectional session (Codex app-server JSON-RPC
# over the container's stdio). Off by default on both switches: a non-`cli`
# driver needs HARNESS_DRIVERS_ENABLED=true (system check harness.E002) AND
# the owner's third-party terms check (d4) recorded as a date in
# HARNESS_DRIVER_TERMS_CHECKED_ON (harness.E003). Discovery and review keep
# the CLI path in this phase. Allowed values per agent live in
# `harness.drivers.DRIVER_CHOICES`.
HARNESS_DRIVERS_ENABLED = env.bool("HARNESS_DRIVERS_ENABLED", default=False)
HARNESS_DRIVER_CODEX = env("HARNESS_DRIVER_CODEX", default="cli")
# Branch 7: cli | agent_sdk (the Claude Agent SDK through the in-image
# bridge, harness/docker/claude_agent_bridge.py).
HARNESS_DRIVER_CLAUDE = env("HARNESS_DRIVER_CLAUDE", default="cli")
HARNESS_DRIVER_TERMS_CHECKED_ON = env("HARNESS_DRIVER_TERMS_CHECKED_ON", default="")
# The one pin of the Codex app-server driver: must equal the Dockerfile
# `ARG CODEX_CLI_VERSION` and the schema snapshot's recorded version under
# harness/drivers/codex_schema/<version>/ (system check harness.E004).
HARNESS_CODEX_APP_SERVER_VERSION = env("HARNESS_CODEX_APP_SERVER_VERSION", default="0.1.0")
# The one pin of the Claude Agent SDK driver: must equal the Dockerfile
# `ARG CLAUDE_AGENT_SDK_VERSION` and the SDK surface snapshot's version under
# harness/drivers/claude_sdk_surface/<version>/ (harness.E004); the bridge
# reports the installed SDK version and the driver refuses a mismatch.
HARNESS_CLAUDE_AGENT_SDK_VERSION = env("HARNESS_CLAUDE_AGENT_SDK_VERSION", default="0.1.0")
# How often a driver waiting on a `harness_agent_action` approval re-reads
# the ApprovalRequest row (the source of truth); the Redis wake-up hint
# written on approve only shortens the wait.
HARNESS_AGENT_ACTION_POLL_SECONDS = env.int("HARNESS_AGENT_ACTION_POLL_SECONDS", default=2)
# Escalation cards per job (brief R5, approval fatigue): beyond this the
# driver declines without creating another ApprovalRequest.
HARNESS_DRIVER_MAX_ESCALATIONS = env.int("HARNESS_DRIVER_MAX_ESCALATIONS", default=20)
# Token brake for driver runs: the Codex app-server reports tokens but no
# cost, so HARNESS_MAX_JOB_COST cannot bound it; a run whose summed turn
# tokens exceed this fails `budget_exceeded`.
HARNESS_DRIVER_MAX_TOKENS = env.int("HARNESS_DRIVER_MAX_TOKENS", default=2_000_000)

# --- Deploys (Phase 5 branch 6, ADR-010 decision 7, brief D10) ---

# The private key the runner uses for the forced-command deploy account on
# every DeployTarget, resolved from env only (never on a row, a payload or a
# log). Empty by default: with no key configured every deploy run and status
# refresh fails closed (`ssh_key_missing`) -- there is no ambient fallback
# (no SSH agent, no ~/.ssh default key; see deploys/ssh.py).
DEPLOY_SSH_KEY_PATH = env("DEPLOY_SSH_KEY_PATH", default="")
# Per-invocation timeouts of the system `ssh` client. The deploy/rollback
# verbs run the target's own build + restart commands, hence the long one.
DEPLOY_SSH_CONNECT_TIMEOUT_SECONDS = env.int("DEPLOY_SSH_CONNECT_TIMEOUT_SECONDS", default=10)
DEPLOY_SSH_STATUS_TIMEOUT_SECONDS = env.int("DEPLOY_SSH_STATUS_TIMEOUT_SECONDS", default=60)
DEPLOY_SSH_HEALTH_TIMEOUT_SECONDS = env.int("DEPLOY_SSH_HEALTH_TIMEOUT_SECONDS", default=30)
DEPLOY_SSH_DEPLOY_TIMEOUT_SECONDS = env.int("DEPLOY_SSH_DEPLOY_TIMEOUT_SECONDS", default=900)
# The optional `health_url` GET (no redirects, no proxies from env).
DEPLOY_HEALTH_URL_TIMEOUT_SECONDS = env.int("DEPLOY_HEALTH_URL_TIMEOUT_SECONDS", default=10)
# Health checks are spaced evenly across a target's health window: window /
# this many. At least 3, so three consecutive failures always span most of
# the window (ADR-010: one blip never rolls back).
DEPLOY_HEALTH_CHECKS_PER_WINDOW = env.int("DEPLOY_HEALTH_CHECKS_PER_WINDOW", default=4)
# A claimed run's lease, renewed at every step. Must exceed the longest
# single step (the deploy verb's timeout) with room to spare, or the
# recovery scan could declare a live run lost (asserted in deploys.tasks).
DEPLOY_RUN_LEASE_SECONDS = env.int("DEPLOY_RUN_LEASE_SECONDS", default=1200)
# A `pending` run still unclaimed this long after its last update is
# re-dispatched by the recovery scan (its on_commit publish was lost).
DEPLOY_PENDING_RECOVERY_GRACE_SECONDS = env.int("DEPLOY_PENDING_RECOVERY_GRACE_SECONDS", default=60)

# --- Telegram bot (MVP 9 §4) ---

# Bot API token from @BotFather -- the fallback when the credential vault
# holds no `channel_telegram/bot_token` (Phase 16 D1); used only server-side
# to call the Bot API. Never the same value as TELEGRAM_WEBHOOK_SECRET below.
TELEGRAM_BOT_TOKEN = env("TELEGRAM_BOT_TOKEN", default="")
# Phase 16 D3 (ADR-020 decision 6): `poll` (default) -- `manage.py
# run_channels` long-polls getUpdates, nothing listens, and the webhook view
# answers 404; `webhook` -- only for a future VPS: the webhook view accepts
# Telegram's calls (secret header) and nothing polls.
TELEGRAM_MODE = env("TELEGRAM_MODE", default="poll")
if TELEGRAM_MODE not in ("poll", "webhook"):
    raise ImproperlyConfigured("TELEGRAM_MODE must be 'poll' or 'webhook'.")

# --- Signal channel (Phase 16 D5, ADR-020) ---
# The local `signal-cli` daemon's base URL (`daemon --http`, JSON-RPC at
# /api/v1/rpc): http:// on 127.0.0.1 / ::1 / localhost or the compose
# service `signal-cli` only (the adapter refuses any other host). Empty =
# the Signal adapter is not configured. Friday stores no Signal key: the
# daemon holds the linked device (docs/runbooks/channels.md).
SIGNAL_CLI_URL = env("SIGNAL_CLI_URL", default="")
# Friday's own Signal number the daemon is linked as (E.164, e.g. +4915...;
# a second account, not the owner's); sent to the daemon only, never logged.
SIGNAL_ACCOUNT = env("SIGNAL_ACCOUNT", default="")

# --- Proactive runs (Phase 12 D2-D5, ADR-016) ---
# A probe slower than this is flagged in its run row and in preflight
# (measured, not interrupted: probes are DB reads).
PROACTIVE_PROBE_TIMEOUT_MS = env.int("PROACTIVE_PROBE_TIMEOUT_MS", default=2000)
# The hard bound: every statement of a probe's transaction is cancelled
# after this long (Postgres `SET LOCAL statement_timeout`); the probe is
# recorded as `probe_timeout` and the run continues. 0 disables it.
PROACTIVE_PROBE_STATEMENT_TIMEOUT_MS = env.int(
    "PROACTIVE_PROBE_STATEMENT_TIMEOUT_MS", default=10000
)
# Read or dismissed notices are hard-deleted after this many days
# (`proactive.tasks.prune`, daily).
PROACTIVE_NOTICE_RETENTION_DAYS = env.int("PROACTIVE_NOTICE_RETENTION_DAYS", default=30)
# The D5 delta baseline keeps at most this many item keys per probe.
PROACTIVE_PROBE_MAX_KEYS = env.int("PROACTIVE_PROBE_MAX_KEYS", default=200)
# The only Celery tasks an unattended run may dispatch (D2): the proactive
# tasks themselves. Not a capability allow list -- no setting widens what a
# run may do.
PROACTIVE_UNATTENDED_TASKS = tuple(
    env.list(
        "PROACTIVE_UNATTENDED_TASKS",
        default=["proactive.tasks.heartbeat", "proactive.tasks.prune"],
    )
)
# Phase 12 D6: the spoken digest text is bounded (characters, after the
# Markdown/invisible-formatting strip); the template fallback obeys it too.
PROACTIVE_DIGEST_MAX_CHARS = env.int("PROACTIVE_DIGEST_MAX_CHARS", default=900)
# The `ai_core.budgets` probe reports a budget window at or above this
# share of its limit (D1: "any budget >= 80 %").
PROACTIVE_BUDGET_WARN_PERCENT = env.int("PROACTIVE_BUDGET_WARN_PERCENT", default=80)

# --- SKILL.md instruction skills (Phase 12 D13-D15, ADR-016 decision 4) ---
# A skill body is plain text up to this many characters (after invisible
# formatting is stripped); a longer one is refused (`body_too_large`).
SKILLS_BODY_MAX_CHARS = env.int("SKILLS_BODY_MAX_CHARS", default=16000)
# One upload (a SKILL.md or a .zip bundle) is at most this many bytes; also
# enforced on the request body before the upload is parsed.
SKILLS_BUNDLE_MAX_BYTES = env.int("SKILLS_BUNDLE_MAX_BYTES", default=1024 * 1024)
# At most this many active (or stale) skills per workspace (D14).
SKILLS_MAX_ACTIVE = env.int("SKILLS_MAX_ACTIVE", default=50)
# Pending proposals at any time, per workspace and proposer (D14, D16, D17).
SKILLS_MAX_PENDING_CURATOR = env.int("SKILLS_MAX_PENDING_CURATOR", default=5)
SKILLS_MAX_PENDING_PLAYBOOK = env.int("SKILLS_MAX_PENDING_PLAYBOOK", default=3)
# The `skills.match` call's gateway timeout (D15): a voice turn's budget is
# small (it adds to the spoken reply's latency); a timeout means "no skill".
SKILLS_MATCH_TIMEOUT_MS = env.int("SKILLS_MATCH_TIMEOUT_MS", default=1500)
SKILLS_MATCH_VOICE_TIMEOUT_MS = env.int("SKILLS_MATCH_VOICE_TIMEOUT_MS", default=600)
# The injected skill block (body plus the references the body names) is
# bounded to this many characters.
SKILLS_CONTEXT_MAX_CHARS = env.int("SKILLS_CONTEXT_MAX_CHARS", default=8000)
# The weekly curator (D16): an active skill unused for this many days (since
# its last use, or since its version was approved when never used) is marked
# `stale` -- metadata only, it is still offered to the matcher; a stale skill
# used again is `active` again.
SKILLS_STALE_DAYS = env.int("SKILLS_STALE_DAYS", default=45)
# The curator call's input (names, descriptions, bodies, usage) is bounded:
# each body is cut to SKILLS_CURATE_BODY_MAX_CHARS and the whole skills block
# to SKILLS_CURATE_INPUT_MAX_CHARS (skills past it are listed without a body
# and cannot be the subject of an edit or merge that week).
SKILLS_CURATE_BODY_MAX_CHARS = env.int("SKILLS_CURATE_BODY_MAX_CHARS", default=4000)
SKILLS_CURATE_INPUT_MAX_CHARS = env.int("SKILLS_CURATE_INPUT_MAX_CHARS", default=24000)
# Procedural playbooks from harness runs (D17). A repo needs at least this
# many unused playbook sources (successful, approved, tested, owner-typed
# jobs) before the nightly distiller makes its one call; at most
# SKILLS_PLAYBOOK_MAX_SOURCES (the most recent) go into one call.
SKILLS_PLAYBOOK_MIN_SOURCES = env.int("SKILLS_PLAYBOOK_MIN_SOURCES", default=3)
SKILLS_PLAYBOOK_MAX_SOURCES = env.int("SKILLS_PLAYBOOK_MAX_SOURCES", default=10)
# At most this many playbook proposals per workspace per rolling week.
SKILLS_PLAYBOOK_WEEKLY_CAP = env.int("SKILLS_PLAYBOOK_WEEKLY_CAP", default=3)
# A draft needs at least this many provenance-verified steps (and keeps at
# most SKILLS_PLAYBOOK_MAX_STEPS); a verified quote is at least
# SKILLS_PLAYBOOK_MIN_QUOTE_CHARS long (or the whole quoted field).
SKILLS_PLAYBOOK_MIN_STEPS = env.int("SKILLS_PLAYBOOK_MIN_STEPS", default=2)
SKILLS_PLAYBOOK_MAX_STEPS = env.int("SKILLS_PLAYBOOK_MAX_STEPS", default=12)
SKILLS_PLAYBOOK_MIN_QUOTE_CHARS = env.int("SKILLS_PLAYBOOK_MIN_QUOTE_CHARS", default=8)
# At most this many skill versions attached to one implementation job.
SKILLS_ATTACH_MAX = env.int("SKILLS_ATTACH_MAX", default=5)
# Phase 18 D2 (ADR-022): the static skill scanner refuses (`oversized`,
# dangerous) any SKILL.md or reference with more than this many lines; the
# byte caps stay the bundle reader's.
SKILLS_SCAN_MAX_LINES = env.int("SKILLS_SCAN_MAX_LINES", default=2000)
# Phase 18 D3: skill proposals from experience. The collector
# (`assistant.tasks.collect_experience`, every 15 min) records a personal
# web conversation of the owner's once it is idle this many minutes, not
# private, with at least SKILLS_EXPERIENCE_MIN_TOOL_TURNS tool/read/delegate
# turns: a bounded summary (the owner's own words, scrubbed, at most
# SKILLS_EXPERIENCE_OWNER_TEXT_MAX_CHARS; Friday-made step names) -- never a
# reply or tool output.
SKILLS_EXPERIENCE_IDLE_MINUTES = env.int("SKILLS_EXPERIENCE_IDLE_MINUTES", default=30)
SKILLS_EXPERIENCE_MIN_TOOL_TURNS = env.int("SKILLS_EXPERIENCE_MIN_TOOL_TURNS", default=2)
SKILLS_EXPERIENCE_OWNER_TEXT_MAX_CHARS = env.int(
    "SKILLS_EXPERIENCE_OWNER_TEXT_MAX_CHARS", default=4000
)
# The daily review (04:55) runs for a workspace with at least
# SKILLS_EXPERIENCE_MIN_SOURCES unused sources and sends at most
# SKILLS_EXPERIENCE_MAX_SOURCES (the most recent) to its one call.
SKILLS_EXPERIENCE_MIN_SOURCES = env.int("SKILLS_EXPERIENCE_MIN_SOURCES", default=2)
SKILLS_EXPERIENCE_MAX_SOURCES = env.int("SKILLS_EXPERIENCE_MAX_SOURCES", default=8)
SKILLS_MAX_PENDING_EXPERIENCE = env.int("SKILLS_MAX_PENDING_EXPERIENCE", default=3)
# Sources are deleted after this many days (`skills.tasks.prune`).
SKILLS_EXPERIENCE_RETENTION_DAYS = env.int("SKILLS_EXPERIENCE_RETENTION_DAYS", default=30)
# Phase 18 D4: `/öğren <url>` and "Dosyadan öğren" (knowledge skills). One
# page's extracted text is read up to SKILLS_LEARN_SOURCE_MAX_CHARS (the
# web_fetch opt-in cap, never a chat prompt); at most SKILLS_LEARN_PER_DAY
# learn jobs per workspace in 24 h and SKILLS_MAX_PENDING_LEARN pending
# learned versions. The job's source text is deleted when the job ends, or
# after SKILLS_LEARN_TEXT_RETENTION_HOURS (`skills.tasks.prune`).
SKILLS_LEARN_SOURCE_MAX_CHARS = env.int("SKILLS_LEARN_SOURCE_MAX_CHARS", default=40000)
if not 1000 <= SKILLS_LEARN_SOURCE_MAX_CHARS <= 40000:
    raise ImproperlyConfigured("SKILLS_LEARN_SOURCE_MAX_CHARS must be between 1000 and 40000.")
SKILLS_LEARN_PER_DAY = env.int("SKILLS_LEARN_PER_DAY", default=5)
SKILLS_MAX_PENDING_LEARN = env.int("SKILLS_MAX_PENDING_LEARN", default=3)
SKILLS_LEARN_TEXT_RETENTION_HOURS = env.int("SKILLS_LEARN_TEXT_RETENTION_HOURS", default=24)
# Phase 18 D5 (ADR-022 decision 4): `core.events` runs each subscriber after
# commit in its own atomic block, under a PostgreSQL `statement_timeout` of
# this many milliseconds; a handler that overruns it in wall-clock time is
# logged `events.handler_slow`. Handlers do one indexed bookkeeping update.
EVENTS_HANDLER_TIMEOUT_MS = env.int("EVENTS_HANDLER_TIMEOUT_MS", default=2000)
if not 50 <= EVENTS_HANDLER_TIMEOUT_MS <= 30000:
    raise ImproperlyConfigured("EVENTS_HANDLER_TIMEOUT_MS must be between 50 and 30000.")
# Phase 18 D6 (ADR-022 decision 5): standing intents ("tell me when X
# happens"). One-shot, event-scoped, notice only. An intent lives
# INTENTS_DEFAULT_TTL_HOURS unless the owner picks another TTL (at most
# INTENTS_MAX_TTL_HOURS); at most INTENTS_MAX_ACTIVE active intents per
# workspace, and at most INTENTS_MAX_FIRED_PER_DAY intents fire per
# workspace in a rolling 24 h (a flood guard on top of one-shot: a storm of
# `nodes.came_online` reconnects can never fire more than that).
INTENTS_DEFAULT_TTL_HOURS = env.int("INTENTS_DEFAULT_TTL_HOURS", default=168)
INTENTS_MAX_TTL_HOURS = env.int("INTENTS_MAX_TTL_HOURS", default=720)
if not 1 <= INTENTS_MAX_TTL_HOURS <= 720:
    raise ImproperlyConfigured("INTENTS_MAX_TTL_HOURS must be between 1 and 720.")
if not 1 <= INTENTS_DEFAULT_TTL_HOURS <= INTENTS_MAX_TTL_HOURS:
    raise ImproperlyConfigured(
        "INTENTS_DEFAULT_TTL_HOURS must be between 1 and INTENTS_MAX_TTL_HOURS."
    )
INTENTS_MAX_ACTIVE = env.int("INTENTS_MAX_ACTIVE", default=20)
INTENTS_MAX_FIRED_PER_DAY = env.int("INTENTS_MAX_FIRED_PER_DAY", default=20)

# A value WE choose and register with Telegram via `setWebhook`
# (`manage.py register_telegram_webhook`) -- Telegram echoes it back on
# every webhook call as the X-Telegram-Bot-Api-Secret-Token header, which
# the webhook view verifies before touching the database or enqueuing
# anything. Empty by default: an unconfigured secret must never match an
# empty/missing header (fail closed, not fail open).
TELEGRAM_WEBHOOK_SECRET = env("TELEGRAM_WEBHOOK_SECRET", default="")

# Phase 16 D1: inbound turns per channel account per hour (on top of the
# per-peer `chat` throttle); beyond it a message is dropped silently.
CHANNEL_INBOUND_PER_HOUR = env.int("CHANNEL_INBOUND_PER_HOUR", default=60)
# Messages from unknown senders per channel account per hour -- a budget of
# their own, so a stranger flood never spends the paired peers' one.
CHANNEL_STRANGER_PER_HOUR = env.int("CHANNEL_STRANGER_PER_HOUR", default=30)
# Pairing-code notices sent per channel account per hour; beyond it an
# unknown sender's request is still recorded but nothing is sent.
CHANNEL_PAIRING_NOTICES_PER_HOUR = env.int("CHANNEL_PAIRING_NOTICES_PER_HOUR", default=10)
# Phase 16 D7: approved `channel_send` messages per paired peer per 24 hours
# (counted at request and again at send time; beyond it the card is refused
# or its execution ends `rate_limited`).
CHANNEL_SEND_PER_PEER_PER_DAY = env.int("CHANNEL_SEND_PER_PEER_PER_DAY", default=20)
# Phase 20 D6 (ADR-024 decision 6): approved email `channel_send` messages per
# email account per 24 hours (mail reputation), on top of the per-peer cap;
# counted at request and again at send time under a lock on the account row.
CHANNEL_EMAIL_SEND_PER_ACCOUNT_PER_DAY = env.int(
    "CHANNEL_EMAIL_SEND_PER_ACCOUNT_PER_DAY", default=10
)

# Error tracking — active only when a DSN is configured.
SENTRY_DSN = env("SENTRY_DSN", default="")
# No content in any report (ADR-028 decision 9), install-wide: no local
# variables (a frame can hold an attachment's bytes, text or file name), no
# request body (it holds the chat message; the SDK attaches small JSON bodies
# even with send_default_pii off), and `core.error_reports` drops query
# strings, outgoing URLs, command lines and log arguments.
SENTRY_OPTIONS = {
    "traces_sample_rate": 0.1,
    "send_default_pii": False,
    "include_local_variables": False,
    "max_request_body_size": "never",
    "before_send": error_reports.before_send,
    "before_send_transaction": error_reports.before_send_transaction,
    "before_breadcrumb": error_reports.before_breadcrumb,
}
if SENTRY_DSN:
    import sentry_sdk

    sentry_sdk.init(dsn=SENTRY_DSN, **SENTRY_OPTIONS)

# TODO(MVP 1): structlog JSON logging configuration bound to request_id.
LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "handlers": {"console": {"class": "logging.StreamHandler"}},
    "root": {"handlers": ["console"], "level": "INFO"},
    # httpx logs every request URL at INFO -- for the Google bridge that is
    # the owner's mail search query, message ids and calendar windows
    # (Phase 5 branch 8). Warnings and errors only.
    "loggers": {
        "httpx": {"level": "WARNING"},
        "httpcore": {"level": "WARNING"},
    },
}

# --- Flows (Phase 14 D8, ADR-019 Proposed) ---
# Static and runtime bounds of one flow definition / run.
FLOWS_MAX_STEPS = env.int("FLOWS_MAX_STEPS", default=50)
FLOWS_FOREACH_MAX_ITEMS = env.int("FLOWS_FOREACH_MAX_ITEMS", default=100)
FLOWS_MAX_EXECUTED_STEPS = env.int("FLOWS_MAX_EXECUTED_STEPS", default=500)
FLOWS_STEP_OUTPUT_MAX_BYTES = env.int("FLOWS_STEP_OUTPUT_MAX_BYTES", default=16384)
FLOWS_RUN_OUTPUT_MAX_BYTES = env.int("FLOWS_RUN_OUTPUT_MAX_BYTES", default=262144)
FLOWS_RUN_TIMEOUT_S = env.int("FLOWS_RUN_TIMEOUT_S", default=300)
# Runs per workspace per rolling day; more is refused with 429.
FLOWS_RUNS_PER_DAY = env.int("FLOWS_RUNS_PER_DAY", default=200)
# ADR-019 decision 4: pending approval cards proposed by flows, per
# workspace; a run that would exceed it fails (`card_limit`).
FLOWS_MAX_PENDING_CARDS = env.int("FLOWS_MAX_PENDING_CARDS", default=5)
# Branch 3: finished runs are deleted after this many days.
FLOWS_RUN_RETENTION_DAYS = env.int("FLOWS_RUN_RETENTION_DAYS", default=30)
# Branch 3 (ADR-019 decision 10): webhook triggers -- body cap, the replay
# window of the signed timestamp, and accepted calls per flow per minute.
FLOWS_WEBHOOK_MAX_BYTES = env.int("FLOWS_WEBHOOK_MAX_BYTES", default=65536)
FLOWS_WEBHOOK_REPLAY_SECONDS = env.int("FLOWS_WEBHOOK_REPLAY_SECONDS", default=300)
FLOWS_WEBHOOK_PER_MINUTE = env.int("FLOWS_WEBHOOK_PER_MINUTE", default=30)
# Phase 20 D2 (ADR-024 decision 1): step retries (reads and model calls
# only) -- the longest single backoff and the total backoff of one run.
FLOWS_RETRY_MAX_DELAY_S = env.int("FLOWS_RETRY_MAX_DELAY_S", default=30)
FLOWS_RETRY_MAX_TOTAL_S = env.int("FLOWS_RETRY_MAX_TOTAL_S", default=60)
# Phase 20 D3 (ADR-024 decisions 2-3): event triggers -- the deepest chain
# of event-started runs, the flows one event may enqueue, event runs per
# flow per hour and per day, pending queue rows per workspace and rows the
# tick drains per minute.
FLOWS_EVENT_MAX_DEPTH = env.int("FLOWS_EVENT_MAX_DEPTH", default=3)
FLOWS_EVENT_FANOUT_MAX = env.int("FLOWS_EVENT_FANOUT_MAX", default=10)
FLOWS_EVENT_RUNS_PER_HOUR = env.int("FLOWS_EVENT_RUNS_PER_HOUR", default=20)
FLOWS_EVENT_RUNS_PER_DAY_PER_FLOW = env.int("FLOWS_EVENT_RUNS_PER_DAY_PER_FLOW", default=50)
FLOWS_TRIGGER_QUEUE_MAX = env.int("FLOWS_TRIGGER_QUEUE_MAX", default=200)
FLOWS_TRIGGER_DRAIN_PER_TICK = env.int("FLOWS_TRIGGER_DRAIN_PER_TICK", default=50)
# Phase 20 D5 (ADR-024 decision 5): poll triggers -- new items one poll run
# carries and their scrubbed size, the seen-digest set per flow (at least
# 10x every pollable read's largest list: a boot check), consecutive
# failures before preflight warns and before the interval starts doubling.
FLOWS_POLL_MAX_ITEMS = env.int("FLOWS_POLL_MAX_ITEMS", default=20)
FLOWS_POLL_INPUT_MAX_BYTES = env.int("FLOWS_POLL_INPUT_MAX_BYTES", default=16384)
FLOWS_POLL_SEEN_MAX = env.int("FLOWS_POLL_SEEN_MAX", default=1000)
FLOWS_POLL_FAILURE_WARN = env.int("FLOWS_POLL_FAILURE_WARN", default=3)
FLOWS_POLL_FAILURE_BACKOFF = env.int("FLOWS_POLL_FAILURE_BACKOFF", default=10)
# Phase 21 D2/D5 (ADR-025 decisions 1-3): subflows -- `subflow` steps per
# definition, and the scrubbed size of a child's input and of the output it
# returns to its parent (a larger output returns null + output_truncated).
FLOWS_SUBFLOW_STEPS_MAX = env.int("FLOWS_SUBFLOW_STEPS_MAX", default=5)
FLOWS_SUBFLOW_INPUT_MAX_BYTES = env.int("FLOWS_SUBFLOW_INPUT_MAX_BYTES", default=8192)
FLOWS_SUBFLOW_OUTPUT_MAX_BYTES = env.int("FLOWS_SUBFLOW_OUTPUT_MAX_BYTES", default=8192)
# The Fernet key (urlsafe base64, 32 bytes) that encrypts stored credentials
# such as flow webhook secrets. Never in the database; back it up with the
# age key. Empty = webhook secrets cannot be created.
FRIDAY_CREDENTIAL_KEY = env("FRIDAY_CREDENTIAL_KEY", default="")
# Phase 15 D2: the previous key during a rotation (values made with it still
# decrypt until `manage.py rotate_credential_key` re-encrypts them).
FRIDAY_CREDENTIAL_KEY_PREVIOUS = env("FRIDAY_CREDENTIAL_KEY_PREVIOUS", default="")
# Phase 15 D3: declarative HTTP connectors. The User-Agent every request
# sends (public APIs such as Wikimedia ask for a descriptive one; add a
# contact if you like -- never set by Friday to the owner's name or email)
# and calls per connector per minute (shared across workspaces).
FRIDAY_HTTP_USER_AGENT = env(
    "FRIDAY_HTTP_USER_AGENT", default="FridayOS/1.0 (self-hosted personal assistant)"
)
CONNECTOR_HTTP_PER_MINUTE = env.int("CONNECTOR_HTTP_PER_MINUTE", default=30)
# Branch 5: drafts the assistant may write per workspace per day (each is
# one `flows.draft` gateway call); more is refused with 429.
FLOWS_DRAFTS_PER_DAY = env.int("FLOWS_DRAFTS_PER_DAY", default=20)
# Phase 21 D7 (ADR-025 decisions 4-5): GitHub poll sources -- how long a
# poll the provider rate-limited waits before reading again (GitHub's
# primary window is one hour; not a failure, never doubled), and the clock
# skew allowed when an unseen item's creation time is compared with the
# poll's baseline (older items that slide into the window never fire).
FLOWS_POLL_RATE_LIMIT_BACKOFF_MINUTES = env.int("FLOWS_POLL_RATE_LIMIT_BACKOFF_MINUTES", default=60)
FLOWS_POLL_CREATED_SKEW_S = env.int("FLOWS_POLL_CREATED_SKEW_S", default=300)

# --- Web search (Phase 17 D2, ADR-021) ---
# The `web` connector's `web_search` read asks a local SearXNG sidecar
# (compose profile `search`, off by default). Only http:// on loopback or
# the compose service `searxng` is accepted (the Signal D5 rule): any other
# host would carry every search query somewhere the owner did not choose.
WEB_SEARCH_URL = env("WEB_SEARCH_URL", default="http://searxng:8080")
try:
    sidecar_base_url(WEB_SEARCH_URL, service="searxng", default_port=8080)
except SidecarUrlRefused as exc:
    raise ImproperlyConfigured(
        f"WEB_SEARCH_URL must be http:// on loopback or the `searxng` service ({exc})."
    ) from None
# The search backend: only `searxng` in v1. A keyed provider (Brave, Tavily
# through the credential vault) is deferred; adding one is a reviewed change.
WEB_SEARCH_PROVIDER = env("WEB_SEARCH_PROVIDER", default="searxng")
if WEB_SEARCH_PROVIDER not in ("searxng",):
    raise ImproperlyConfigured("WEB_SEARCH_PROVIDER must be 'searxng'.")
# Searches per workspace per hour (fixed window; more fail `rate_limited`).
WEB_SEARCH_PER_HOUR = env.int("WEB_SEARCH_PER_HOUR", default=60)
if WEB_SEARCH_PER_HOUR < 1:
    raise ImproperlyConfigured("WEB_SEARCH_PER_HOUR must be at least 1.")
# One search's deadline in seconds (SearXNG's own engine timeouts are
# shorter; deploy/searxng/settings.yml).
WEB_SEARCH_TIMEOUT_SECONDS = env.int("WEB_SEARCH_TIMEOUT_SECONDS", default=10)

# --- Web fetch (Phase 17 D3, ADR-021) ---
# The `web` connector's `web_fetch` read: one guarded GET of a public page
# (caps and URL rules are code, pinned in `connectors/bridges/web_fetch.py`).
# Fetches per workspace per hour (fixed window; more fail `rate_limited`,
# and a cache outage refuses).
WEB_FETCH_PER_HOUR = env.int("WEB_FETCH_PER_HOUR", default=60)
if WEB_FETCH_PER_HOUR < 1:
    raise ImproperlyConfigured("WEB_FETCH_PER_HOUR must be at least 1.")

# --- Browser (Phase 17 D4, ADR-021 decision 6) ---
# The `browser` connector's async reads ask the `browser` sidecar (compose
# profile `browser`, off by default) over the internal `browser` network;
# the browser's only way out is the `egress-proxy` sidecar, which enforces
# the owner allowlist per call. Both URLs: http:// on loopback or their own
# compose service only (the Signal D5 rule).
BROWSER_URL = env("BROWSER_URL", default="http://browser:8080")
try:
    sidecar_base_url(BROWSER_URL, service="browser", default_port=8080)
except SidecarUrlRefused as exc:
    raise ImproperlyConfigured(
        f"BROWSER_URL must be http:// on loopback or the `browser` service ({exc})."
    ) from None
BROWSER_PROXY_URL = env("BROWSER_PROXY_URL", default="http://egress-proxy:3128")
try:
    sidecar_base_url(BROWSER_PROXY_URL, service="egress-proxy", default_port=3128)
except SidecarUrlRefused as exc:
    raise ImproperlyConfigured(
        f"BROWSER_PROXY_URL must be http:// on loopback or the `egress-proxy` service ({exc})."
    ) from None
# Shared secrets, env only (`make secrets`), set for the worker and their
# own sidecar only (compose): the browser service's bearer and the proxy's
# call-registration bearer. Empty -> the browser reads fail `not_configured`.
BROWSER_SERVICE_TOKEN = env("BROWSER_SERVICE_TOKEN", default="")
BROWSER_PROXY_TOKEN = env("BROWSER_PROXY_TOKEN", default="")
# One browser call's deadline in seconds (the shape caps it at 30).
BROWSER_TIMEOUT_SECONDS = env.int("BROWSER_TIMEOUT_SECONDS", default=30)
if not 1 <= BROWSER_TIMEOUT_SECONDS <= 30:
    raise ImproperlyConfigured("BROWSER_TIMEOUT_SECONDS must be between 1 and 30.")
# Browser calls per workspace per hour (fixed window; more fail
# `rate_limited`, and a cache outage refuses).
BROWSER_PER_HOUR = env.int("BROWSER_PER_HOUR", default=30)
if BROWSER_PER_HOUR < 1:
    raise ImproperlyConfigured("BROWSER_PER_HOUR must be at least 1.")

# --- Code sandbox (Phase 17 D8, ADR-021 decision 9) ---
# An approved `code_run` card runs once in the `code-runner` sidecar
# (compose profile `sandbox`, off by default) over the internal `sandbox`
# network -- no route out. Only the worker calls it. URL: http:// on
# loopback or the `code-runner` service only. Caps (code size, input size,
# output, CPU, memory, wall clock) are code (`sandbox.code_run`,
# `sandbox/docker/code_runner.py`), not settings.
CODE_RUNNER_URL = env("CODE_RUNNER_URL", default="http://code-runner:8080")
try:
    sidecar_base_url(CODE_RUNNER_URL, service="code-runner", default_port=8080)
except SidecarUrlRefused as exc:
    raise ImproperlyConfigured(
        f"CODE_RUNNER_URL must be http:// on loopback or the `code-runner` service ({exc})."
    ) from None
# The runner's bearer, env only (`make secrets`), set for the worker and the
# sidecar only (compose). Empty -> `code_run` cards are refused
# `not_configured` and the preflight row reports the sandbox off.
CODE_RUNNER_TOKEN = env("CODE_RUNNER_TOKEN", default="")

# --- Friday as an MCP server (Phase 17 D9, ADR-021 decision 10) ---
# One Streamable HTTP endpoint, `POST /api/v1/mcp`, on the existing web port
# (127.0.0.1:8001 only), for a local coding agent (Claude Code, Codex).
# Off by default: the route answers 404 until the owner turns it on.
MCP_SERVER_ENABLED = env.bool("MCP_SERVER_ENABLED", default=False)
# Per `mcp` token, fail-closed (`parse_rate` format).
MCP_RATE = env("MCP_RATE", default="60/min")
# Hard lifetime cap of an `mcp` token (also its default lifetime).
MCP_TOKEN_MAX_TTL_DAYS = env.int("MCP_TOKEN_MAX_TTL_DAYS", default=90)
# Size cap of one tool result's text handed back to the MCP client.
MCP_RESULT_MAX_CHARS = env.int("MCP_RESULT_MAX_CHARS", default=16000)
# At most this many pending `mcp`-origin cards per workspace.
MCP_MAX_PENDING_CARDS = env.int("MCP_MAX_PENDING_CARDS", default=10)
