"""Phase 19 (ADR-023 implementation policy): tests run without provider keys.
`ai_core.PROVIDER_KEY_ENV_VARS` is the fixed tuple the autouse fixture in
`backend/conftest.py` unsets; these tests keep it complete."""

import os
import re
from pathlib import Path

import pytest
from django.core.management import call_command

from ai_core import PROVIDER_KEY_ENV_VARS
from ai_core.models import ModelProvider

SEED = Path(__file__).resolve().parents[1] / "management" / "commands" / "seed_ai_defaults.py"
# Every provider-key env var NAME the seed mentions: `"api_key_env_var":
# "X"`, `os.environ.get("X")` checks and module constants such as
# OPENROUTER_KEY_ENV = "OPENROUTER_API_KEY". All of them end in _API_KEY.
_KEY_NAME = re.compile(r'"([A-Z][A-Z0-9_]*_API_KEY)"')


def test_tuple_is_fixed_unique_and_names_only():
    assert isinstance(PROVIDER_KEY_ENV_VARS, tuple)
    assert len(set(PROVIDER_KEY_ENV_VARS)) == len(PROVIDER_KEY_ENV_VARS)
    for name in PROVIDER_KEY_ENV_VARS:
        assert re.fullmatch(r"[A-Z][A-Z0-9_]*_API_KEY", name)


def test_every_key_name_the_seed_reads_is_in_the_tuple():
    names = set(_KEY_NAME.findall(SEED.read_text()))
    assert names, "the seed names no provider key env var?"
    assert names <= set(PROVIDER_KEY_ENV_VARS), names - set(PROVIDER_KEY_ENV_VARS)


def test_every_provider_key_is_unset_inside_tests():
    for name in PROVIDER_KEY_ENV_VARS:
        assert name not in os.environ, name


@pytest.mark.django_db
def test_every_seeded_rows_key_names_are_covered(monkeypatch, settings):
    """Slot 0 (`api_key_env_var`) of every row the seed can create -- with
    every key set to a fake value so every optional row is seeded. (Pool
    slots join this check when Phase 19 branch 3 adds them.)"""
    for name in PROVIDER_KEY_ENV_VARS:
        monkeypatch.setenv(name, "test-not-a-real-key")
    call_command("seed_ai_defaults")
    names = {
        row.api_key_env_var
        for row in ModelProvider.objects.all()
        if row.provider_type != ModelProvider.ProviderType.FAKE
    }
    assert "" not in names
    assert names <= set(PROVIDER_KEY_ENV_VARS), names - set(PROVIDER_KEY_ENV_VARS)
