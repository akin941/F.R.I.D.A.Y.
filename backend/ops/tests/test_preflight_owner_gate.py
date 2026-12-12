"""Phase 19 (ADR-023 implementation policy): `manage.py preflight` calls a
CLOUD provider row only on the owner's opt-in -- `FRIDAY_OWNER_PROBE=1` AND
an interactive TTY AND a typed `yes`. Local/fake rows are called by
default as before; `--no-model-calls` keeps its text; `run_preflight()` /
`check_providers()` called directly keep their defaults. The gateway is a
mock: nothing is ever sent anywhere."""

import functools
import io
from io import StringIO

import pytest
from django.core.management import call_command

from ai_core.models import ModelProvider
from ops import preflight
from ops.preflight import PASS, WARN

pytestmark = pytest.mark.django_db

KEY_ENV = "FRIDAY_TEST_PREFLIGHT_CLOUD_KEY"


class FakeStdin(io.StringIO):
    def __init__(self, text, *, tty):
        super().__init__(text)
        self._tty = tty

    def isatty(self):
        return self._tty


class RecordingGateway:
    def __init__(self):
        self.pinned = []

    def complete(self, purpose, messages, *, only_provider, **kwargs):
        self.pinned.append(only_provider)

    def embed(self, purpose, texts, *, only_provider, **kwargs):
        self.pinned.append(only_provider)


@pytest.fixture
def rows(settings, monkeypatch):
    settings.AI_FAKE_PROVIDER = True
    monkeypatch.setenv(KEY_ENV, "test-not-a-real-key")
    monkeypatch.delenv("FRIDAY_OWNER_PROBE", raising=False)
    ModelProvider.objects.create(
        name="fake-chat", provider_type=ModelProvider.ProviderType.FAKE, model_id="fake-1"
    )
    ModelProvider.objects.create(
        name="ollama-chat",
        provider_type=ModelProvider.ProviderType.OPENAI_COMPATIBLE,
        model_id="llama",
        base_url="http://host.docker.internal:11434/v1",
        api_key_env_var=KEY_ENV,
        locality="local",
    )
    ModelProvider.objects.create(
        name="cloud-chat",
        provider_type=ModelProvider.ProviderType.OPENAI_COMPATIBLE,
        model_id="gpt-x",
        base_url="",  # the vendor's cloud endpoint
        api_key_env_var=KEY_ENV,
    )
    # A row declared local whose host is not loopback is cloud (D3).
    ModelProvider.objects.create(
        name="lan-chat",
        provider_type=ModelProvider.ProviderType.OPENAI_COMPATIBLE,
        model_id="llama",
        base_url="http://studio.local:11434/v1",
        api_key_env_var=KEY_ENV,
        locality="local",
    )
    gateway = RecordingGateway()
    monkeypatch.setattr(preflight, "gateway_factory", lambda: gateway)
    monkeypatch.setattr(
        preflight,
        "run_preflight",
        functools.partial(
            preflight.run_preflight, checks=(("providers", preflight.check_providers),)
        ),
    )
    return gateway


def _run(*args):
    out = StringIO()
    call_command("preflight", *args, stdout=out)
    return out.getvalue().splitlines()


def test_cloud_rows_are_owner_steps_by_default(rows, monkeypatch):
    monkeypatch.setattr("sys.stdin", FakeStdin("yes\n", tty=True))
    lines = _run()
    assert "WARN  provider:cloud-chat  owner step: cloud call skipped" in lines
    assert "WARN  provider:lan-chat  owner step: cloud call skipped" in lines
    assert "PASS  provider:fake-chat  model fake-1 answered" in lines
    assert "PASS  provider:ollama-chat  model llama answered" in lines
    assert sorted(rows.pinned) == ["fake-chat", "ollama-chat"]


def test_the_variable_without_a_tty_still_skips(rows, monkeypatch):
    monkeypatch.setenv("FRIDAY_OWNER_PROBE", "1")
    monkeypatch.setattr("sys.stdin", FakeStdin("yes\n", tty=False))
    lines = _run()
    assert "WARN  provider:cloud-chat  owner step: cloud call skipped" in lines
    assert "cloud-chat" not in rows.pinned


@pytest.mark.parametrize("answer", ["no\n", "y\n", "", "YES please\n"])
def test_anything_but_yes_skips(rows, monkeypatch, answer):
    monkeypatch.setenv("FRIDAY_OWNER_PROBE", "1")
    monkeypatch.setattr("sys.stdin", FakeStdin(answer, tty=True))
    lines = _run()
    assert "WARN  provider:cloud-chat  owner step: cloud call skipped" in lines
    assert sorted(rows.pinned) == ["fake-chat", "ollama-chat"]


def test_the_owner_opt_in_calls_the_cloud_rows(rows, monkeypatch):
    monkeypatch.setenv("FRIDAY_OWNER_PROBE", "1")
    monkeypatch.setattr("sys.stdin", FakeStdin("yes\n", tty=True))
    lines = _run()
    prompt = "\n".join(lines)
    assert "cloud-chat" in prompt and "lan-chat" in prompt and "billed" in prompt
    assert "PASS  provider:cloud-chat  model gpt-x answered" in lines
    assert sorted(rows.pinned) == ["cloud-chat", "fake-chat", "lan-chat", "ollama-chat"]


def test_no_model_calls_keeps_its_text_and_calls_nothing(rows, monkeypatch):
    monkeypatch.setenv("FRIDAY_OWNER_PROBE", "1")
    monkeypatch.setattr("sys.stdin", FakeStdin("yes\n", tty=True))
    lines = _run("--no-model-calls")
    assert "WARN  provider:cloud-chat  skipped (--no-model-calls)" in lines
    assert "WARN  provider:fake-chat  skipped (--no-model-calls)" in lines
    assert rows.pinned == []
    assert not any("Type yes" in line for line in lines)


def test_run_preflight_called_directly_keeps_its_defaults(rows):
    results = preflight.check_providers()
    statuses = {r.name: r.status for r in results}
    assert statuses["provider:cloud-chat"] == PASS
    assert "cloud-chat" in rows.pinned
    rows.pinned.clear()
    narrowed = preflight.check_providers(allow_cloud_calls=False)
    assert {r.name: r.status for r in narrowed}["provider:cloud-chat"] == WARN
    assert "cloud-chat" not in rows.pinned


def test_cloud_call_rows_use_the_one_locality_rule(rows):
    assert [row.name for row in preflight.cloud_call_rows()] == ["cloud-chat", "lan-chat"]
