"""The AI gateway kernel app (ADR-003).

`PROVIDER_KEY_ENV_VARS` (Phase 19, ADR-023 implementation policy): the
fixed, reviewed tuple of every env var NAME `seed_ai_defaults` reads for a
provider key, plus (Phase 19 branch 3, D6) the conventional key-pool slot
names of each: `<NAME>_1` .. `<NAME>_8` (e.g. `ANTHROPIC_API_KEY_2`; the
pool name rule, `ai_core.pools.NAME_PATTERN`, allows that suffix). The test
suite's autouse fixture (`backend/conftest.py`) unsets each of them, so no
test can reach a provider with the owner's key; a test that needs a key sets
a fake value with `monkeypatch.setenv`. No regex: a new provider key name
joins `SLOT0_KEY_ENV_VARS` in a reviewed change, and
`ai_core/tests/test_provider_key_env_vars.py` fails until it does. Pool
names outside this convention are accepted by `set_provider_key_pool` (it
prints a note) but are not unset in tests -- the runbook recommends the
convention.
"""

SLOT0_KEY_ENV_VARS = (
    "ANTHROPIC_API_KEY",
    "OPENAI_API_KEY",
    "NVIDIA_API_KEY",
    "DEEPSEEK_API_KEY",
    "OLLAMA_API_KEY",
    "VOICE_API_KEY",
    "OPENROUTER_API_KEY",
    # Phase 19 branch 4 (`image-local`, D7) seeds this one; listed from the
    # start so the guard never lags the seed.
    "IMAGE_LOCAL_API_KEY",
    # Phase 23 D13: the token of the Mac's own model (`apple-local`).
    "APPLE_LOCAL_API_KEY",
)
# Pool slots 1..7 (at most 8 slots with slot 0); `_1`..`_8` covers both
# "the second key is _2" and "slot 1 is _1" numbering.
POOL_SLOT_SUFFIXES = tuple(f"_{n}" for n in range(1, 9))

PROVIDER_KEY_ENV_VARS = SLOT0_KEY_ENV_VARS + tuple(
    f"{name}{suffix}" for name in SLOT0_KEY_ENV_VARS for suffix in POOL_SLOT_SUFFIXES
)
