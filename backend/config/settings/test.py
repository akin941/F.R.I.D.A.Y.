"""Test settings (pytest, backend/pyproject.toml): dev settings with a
process-local cache, whatever REDIS_URL the environment happens to carry --
throttle counters and the Telegram relay limiter must never reach a real
Redis from the test suite (root conftest.py clears this cache per test)."""

import base64
import secrets

from .dev import *  # noqa: F403

CACHES = {"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"}}

# Phase 9 branch 2: a per-process random node signing key, so pairing and
# invoke signing work in tests without any key in the repository. Tests of
# the missing/invalid-key paths override NODE_SIGNING_KEY themselves.
NODE_SIGNING_KEY = base64.b64encode(secrets.token_bytes(32)).decode("ascii")
NODE_SIGNING_KEYS_RETIRED = []

# Phase 16 D3: a channel adapter built without its own transport refuses
# every call under test (channels.adapters.telegram.default_transport).
CHANNELS_BLOCK_NETWORK = True

# Phase 19 D4 (ADR-023): ordinary tests run the gateway's reservation steps
# on `default` -- the test's own connection, inside its transaction -- so
# fixture rows stay visible and no pytest-django `databases` restriction
# trips. They exercise the ACCOUNTING only, not the production isolation
# (an independent commit on a second connection, the lock released before
# the provider call, survival of a caller's rollback): that is covered only
# by the dedicated `transaction=True, databases=["default",
# "ai_reservations"]` tests (ai_core/tests/test_reservations_db.py), which
# switch this back to the real alias. `DATABASES["ai_reservations"]` still
# exists (it mirrors `default`: no second test database), so they can.
AI_RESERVATION_DB_ALIAS = "default"
