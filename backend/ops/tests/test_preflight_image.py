"""Phase 19 branch 4 (ADR-023 D7/D10): preflight `image` (rows, budget,
beats, storage), the local image row's pinned round trip in
`check_providers` (the fake row: a deterministic PNG), a cloud image row
never called there, and the owner-gated `--image-calls`.

The cloud calls go to a recording gateway (a mock) -- nothing is ever sent
anywhere and every key is a placeholder."""

import functools
import io
from io import StringIO

import pytest
from django.core.management import call_command

from ai_core.images import inspect, make_png
from ai_core.models import AIBudget, ModelProvider
from ops import preflight
from ops.preflight import FAIL, PASS, WARN

pytestmark = pytest.mark.django_db

KEY = "OPENROUTER_API_KEY"


class FakeStdin(io.StringIO):
    def __init__(self, text, *, tty):
        super().__init__(text)
        self._tty = tty

    def isatty(self):
        return self._tty


class Result:
    def __init__(self):
        png = make_png(512, 512)
        self.images = [(png, inspect(png))]


class RecordingGateway:
    def __init__(self):
        self.calls = []

    def generate_image(self, purpose, prompt, *, only_provider, params, **kwargs):
        self.calls.append((only_provider, params["size"]))
        return Result()


@pytest.fixture(autouse=True)
def env(monkeypatch, settings):
    settings.AI_FAKE_PROVIDER = True
    monkeypatch.delenv("FRIDAY_OWNER_PROBE", raising=False)
    monkeypatch.setenv(KEY, "placeholder-not-a-key")


@pytest.fixture
def gateway(monkeypatch):
    recording = RecordingGateway()
    monkeypatch.setattr(preflight, "gateway_factory", lambda: recording)
    return recording


def fake_row():
    return ModelProvider.objects.create(
        name="fake-image-local",
        provider_type=ModelProvider.ProviderType.FAKE,
        capability=ModelProvider.Capability.IMAGE,
        model_id="fake-image-1",
        personal_data_allowed=True,
        locality="local",
    )


def cloud_row(**extra):
    return ModelProvider.objects.create(
        name="openrouter-image",
        provider_type=ModelProvider.ProviderType.OPENAI_COMPATIBLE,
        capability=ModelProvider.Capability.IMAGE,
        model_id="seedream",
        api_key_env_var=KEY,
        base_url="https://openrouter.ai/api/v1",
        locality="cloud",
        ceiling_price_per_image="0.2",
        **extra,
    )


def by_name(results):
    return {r.name: (r.status, r.detail) for r in results}


def test_local_image_row_round_trips_and_a_cloud_one_is_never_called(gateway):
    fake_row()
    cloud_row()
    results = by_name(preflight.check_providers(allow_cloud_calls=True))
    status, detail = results["provider:fake-image-local"]
    assert status == PASS and "image/png 512x512" in detail
    assert results["provider:openrouter-image"] == (WARN, preflight.IMAGE_CALLS_OWNER_STEP)
    assert gateway.calls == [("fake-image-local", "512x512")]  # the cloud row: never
    assert "openrouter-image" not in [row.name for row in preflight.cloud_call_rows()]


def test_check_image_rows_budget_beats_and_storage():
    results = by_name(preflight.check_image())
    assert results["image_rows"][0] == WARN  # no usable row: an owner step
    assert results["image_budget"][0] == PASS
    assert results["image_beat"][0] == PASS
    assert results["image_storage"][0] == PASS
    fake_row()
    assert by_name(preflight.check_image())["image_rows"] == (
        PASS,
        "local: fake-image-local; cloud: none",
    )


def test_check_image_budget_missing_fails():
    AIBudget.objects.filter(name="image").delete()
    assert by_name(preflight.check_image())["image_budget"][0] == FAIL


def test_check_image_storage_warns_at_the_cap(settings):
    from accounts.services import register_user
    from media.tests.conftest import store_image

    user = register_user(email="o@test.dev", password="Str0ngDevPass!42", name="O")
    store_image(user.owned_workspaces.first(), user)
    settings.IMAGE_STORAGE_MAX_MB = 0
    status, detail = by_name(preflight.check_image())["image_storage"]
    assert status == WARN and "storage_full" in detail


def test_image_calls_without_the_owner_opt_in_call_nothing(gateway):
    cloud_row()
    assert [(r.name, r.status, r.detail) for r in preflight.check_image_calls(allowed=False)] == [
        ("image_call:openrouter-image", WARN, preflight.OWNER_STEP_SKIPPED)
    ]
    assert gateway.calls == []


def test_image_calls_allowed_call_each_cloud_row_once(gateway):
    cloud_row()
    fake_row()
    results = preflight.check_image_calls(allowed=True)
    assert [(r.name, r.status) for r in results] == [("image_call:openrouter-image", PASS)]
    assert gateway.calls == [("openrouter-image", "512x512")]


def test_image_calls_with_no_cloud_row():
    (only,) = preflight.check_image_calls(allowed=True)
    assert (only.name, only.status) == ("image_calls", WARN)


@pytest.fixture
def command(monkeypatch, gateway):
    cloud_row()
    monkeypatch.setattr(
        preflight, "run_preflight", functools.partial(preflight.run_preflight, checks=())
    )
    return gateway


def _run(*args):
    out = StringIO()
    call_command("preflight", *args, stdout=out)
    return out.getvalue()


def test_command_image_calls_are_owner_steps_by_default(command, monkeypatch):
    monkeypatch.setattr("sys.stdin", FakeStdin("yes\n", tty=True))
    out = _run("--image-calls")
    assert "WARN  image_call:openrouter-image  owner step: cloud call skipped" in out
    assert command.calls == []


def test_command_image_calls_need_a_tty_and_a_yes(command, monkeypatch):
    monkeypatch.setenv("FRIDAY_OWNER_PROBE", "1")
    monkeypatch.setattr("sys.stdin", FakeStdin("yes\n", tty=False))
    _run("--image-calls")
    monkeypatch.setattr("sys.stdin", FakeStdin("no\n", tty=True))
    _run("--image-calls")
    assert command.calls == []


def test_command_image_calls_with_the_owner_opt_in(command, monkeypatch):
    monkeypatch.setenv("FRIDAY_OWNER_PROBE", "1")
    monkeypatch.setattr("sys.stdin", FakeStdin("yes\n", tty=True))
    out = _run("--image-calls")
    assert "openrouter-image  (model seedream)" in out
    assert "placeholder-not-a-key" not in out
    assert "PASS  image_call:openrouter-image" in out
    assert command.calls == [("openrouter-image", "512x512")]


def test_command_image_calls_with_no_model_calls(command, monkeypatch):
    monkeypatch.setenv("FRIDAY_OWNER_PROBE", "1")
    monkeypatch.setattr("sys.stdin", FakeStdin("yes\n", tty=True))
    out = _run("--image-calls", "--no-model-calls")
    assert "WARN  image_calls  skipped (--no-model-calls)" in out
    assert command.calls == []
