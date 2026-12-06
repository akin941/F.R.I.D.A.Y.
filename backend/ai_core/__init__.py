"""The AI gateway kernel app (ADR-003).

`PROVIDER_KEY_ENV_VARS` (Phase 19, ADR-023 implementation policy): the
fixed, reviewed tuple of every env var NAME `seed_ai_defaults` reads for a
provider key. The test suite's autouse fixture (`backend/conftest.py`)
unsets each of them, so no test can reach a provider with the owner's key;
a test that needs a key sets a fake value with `monkeypatch.setenv`. No
regex: a new provider key name joins this tuple in a reviewed change, and
`ai_core/tests/test_provider_key_env_vars.py` fails until it does.
"""

PROVIDER_KEY_ENV_VARS = (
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
)
