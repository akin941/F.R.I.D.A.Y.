"""Branch 2a test helpers: priced provider rows, a mocked gateway adapter
(`ai_core.gateway.get_adapter`, never a real provider: the suite's network
guard stays on) and shortcuts over `builder.request_call` / `run_call`.

Fixtures defined here are imported by name into each branch 2a test module
(branch 1's `conftest.py` stays untouched)."""

import json
from decimal import Decimal
from unittest import mock

import pytest

from ai_core.adapters.base import AdapterResult
from ai_core.models import AIBudget, ModelProvider
from apps.modules.workshop import builder
from apps.modules.workshop.tests.conftest import clock_spec, part
from core.channels import CHANNEL_WEB

KEY_ENV = "FRIDAY_TEST_WORKSHOP_KEY"


@pytest.fixture(name="gateway_env")
def gateway_env_fixture(settings, monkeypatch, db):
    """No seeded provider rows, no fake provider, no backoff sleeps; a
    placeholder key so keyed rows are eligible (never sent anywhere: every
    adapter is a mock)."""
    settings.AI_FAKE_PROVIDER = False
    settings.AI_RETRY_BACKOFF_SECONDS = 0
    settings.AI_ROUTING_CHAINS = {}
    settings.AI_ROUTING_HINTS = {}
    monkeypatch.setenv(KEY_ENV, "placeholder-key")
    ModelProvider.objects.all().delete()
    return settings


def cloud(name, *, priority, price_in="3", price_out="15", ceiling=None, **extra):
    """An OpenAI-compatible cloud chat row priced per million tokens."""
    fields = {
        "provider_type": ModelProvider.ProviderType.OPENAI_COMPATIBLE,
        "model_id": f"{name}-model",
        "api_key_env_var": KEY_ENV,
        "base_url": "https://cloud.example.test/v1",
        "locality": ModelProvider.Locality.CLOUD,
        "input_price_per_mtok": Decimal(price_in),
        "output_price_per_mtok": Decimal(price_out),
        "max_output_tokens": 4096,
    }
    if ceiling is not None:
        fields["input_price_per_mtok"] = Decimal("0")
        fields["output_price_per_mtok"] = Decimal("0")
        fields["ceiling_input_price_per_mtok"] = Decimal(ceiling[0])
        fields["ceiling_output_price_per_mtok"] = Decimal(ceiling[1])
    fields.update(extra)
    return ModelProvider.objects.create(
        name=name, priority=priority, capability=ModelProvider.Capability.CHAT, **fields
    )


def ok(text, *, cost=None, input_tokens=1200, output_tokens=900):
    return AdapterResult(
        text=text,
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        finish_reason="stop",
        reported_cost=None if cost is None else Decimal(cost),
    )


def adapter(*results):
    """A mock adapter answering `results` in order (an exception is raised)."""
    fake = mock.Mock()
    fake.complete.side_effect = list(results)
    return fake


def adapters(mapping):
    return mock.patch("ai_core.gateway.get_adapter", side_effect=lambda p, **kw: mapping[p.name])


def spec_text(spec=None):
    return json.dumps(spec or clock_spec(), ensure_ascii=False)


def patch_text(ops=None, title=None):
    return json.dumps(
        {
            "schema": "friday.workshop.patch/v1",
            "title": title,
            "ops": ops
            if ops is not None
            else [
                {
                    "op": "add",
                    "part": part(
                        "minute_shaft",
                        kind="cylinder",
                        params={"radius": 1, "height": 20},
                        parent="base_plate",
                    ),
                }
            ],
        }
    )


def request(owner, workspace, text="iki dişlili bir saat", mode="new", build=None, **kw):
    return builder.request_call(
        actor=owner,
        workspace=workspace,
        channel=CHANNEL_WEB,
        text=text,
        mode=mode,
        build=build,
        **kw,
    )


def budget():
    return AIBudget.objects.get(name="workshop")


def built(owner, workspace, mapping_name="cheap"):
    """A build with version 1 made through a real (mocked-adapter) build call."""
    call = request(owner, workspace)
    with adapters({mapping_name: adapter(ok(spec_text()))}):
        builder.run_call(call.pk)
    call.refresh_from_db()
    return call.build
