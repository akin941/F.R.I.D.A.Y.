"""Phase 19 (ADR-023 implementation policy): tests run without provider keys.
`ai_core.PROVIDER_KEY_ENV_VARS` is the fixed tuple the autouse fixture in
`backend/conftest.py` unsets; these tests keep it complete."""

import os
import re
from pathlib import Path

import pytest
from django.core.management import call_command

from ai_core import POOL_SLOT_SUFFIXES, PROVIDER_KEY_ENV_VARS, SLOT0_KEY_ENV_VARS, pools
from ai_core.models import ModelProvider

SEED = Path(__file__).resolve().parents[1] / "management" / "commands" / "seed_ai_defaults.py"
# Every provider-key env var NAME the seed mentions: `"api_key_env_var":
# "X"`, `os.environ.get("X")` checks and module constants such as
# OPENROUTER_KEY_ENV = "OPENROUTER_API_KEY". All of them end in _API_KEY.
_KEY_NAME = re.compile(r'"([A-Z][A-Z0-9_]*_API_KEY)"')


def test_tuple_is_fixed_unique_and_names_only():
    assert isinstance(PROVIDER_KEY_ENV_VARS, tuple)
    assert len(set(PROVIDER_KEY_ENV_VARS)) == len(PROVIDER_KEY_ENV_VARS)
    for name in SLOT0_KEY_ENV_VARS:
        assert re.fullmatch(r"[A-Z][A-Z0-9_]*_API_KEY", name)
    # Phase 19 D6: every pool slot name of every slot-0 name, and nothing
    # else -- names only, each one a valid pool slot name.
    expected = set(SLOT0_KEY_ENV_VARS) | {
        f"{name}{suffix}" for name in SLOT0_KEY_ENV_VARS for suffix in POOL_SLOT_SUFFIXES
    }
    assert set(PROVIDER_KEY_ENV_VARS) == expected
    assert POOL_SLOT_SUFFIXES == tuple(f"_{n}" for n in range(1, 9))
    for name in PROVIDER_KEY_ENV_VARS:
        assert pools.name_error(name) == "", name


def test_the_conventional_pool_names_cover_a_full_pool():
    """A full pool (8 slots) of any seeded key, numbered either way, is
    unset by the guard."""
    for name in SLOT0_KEY_ENV_VARS:
        for n in range(1, pools.MAX_POOL_SLOTS + 1):
            assert f"{name}_{n}" in PROVIDER_KEY_ENV_VARS


def test_every_key_name_the_seed_reads_is_in_the_tuple():
    names = set(_KEY_NAME.findall(SEED.read_text()))
    assert names, "the seed names no provider key env var?"
    assert names <= set(SLOT0_KEY_ENV_VARS), names - set(SLOT0_KEY_ENV_VARS)


def test_every_provider_key_is_unset_inside_tests():
    for name in PROVIDER_KEY_ENV_VARS:
        assert name not in os.environ, name


@pytest.mark.django_db
def test_every_seeded_rows_key_names_are_covered(monkeypatch, settings):
    """Slot 0 (`api_key_env_var`) and every pool slot
    (`api_key_env_vars`, Phase 19 D6) of every row the seed can create --
    with every key set to a fake value so every optional row is seeded."""
    for name in PROVIDER_KEY_ENV_VARS:
        monkeypatch.setenv(name, "test-not-a-real-key")
    call_command("seed_ai_defaults")
    rows = [
        row
        for row in ModelProvider.objects.all()
        if row.provider_type != ModelProvider.ProviderType.FAKE
    ]
    names = {row.api_key_env_var for row in rows}
    assert "" not in names
    for row in rows:
        # The seed creates no pool (default pool size 1) ...
        assert row.api_key_env_vars == []
        # ... and every slot the gateway could read is covered.
        names |= {name for _, name in pools.slot_names(row)}
    assert names <= set(PROVIDER_KEY_ENV_VARS), names - set(PROVIDER_KEY_ENV_VARS)
