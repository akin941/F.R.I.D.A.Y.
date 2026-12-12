"""Phase 19 branch 4 review follow-up: a chat draft can never choose a
cloud image row. End to end -- the router's argument step returns a
smuggled `provider_class: "any"` (as a model could), `draft_tool_payload`
cleans it through the tool's draft serializer, the card is created from
that payload, approved and run: the card says `local`, the gateway call is
local-only and personal, and the cloud row (first by priority, eligible for
`any`) is never called. No model call: the argument step is patched, the
image comes from the fake row."""

from decimal import Decimal
from unittest import mock

import pytest

from ai_core import gateway as gateway_module
from ai_core.models import ModelProvider, ModelUsage
from assistant.models import Conversation
from assistant.services import draft_tool_payload
from media import services
from media.models import GeneratedImage
from media.tests.conftest import PROMPT, approve, card
from tools import registry

pytestmark = pytest.mark.django_db


def test_a_smuggled_provider_class_still_yields_a_local_only_card(
    owner, workspace, committed, monkeypatch, fake_image_provider
):
    monkeypatch.setenv("OPENROUTER_API_KEY", "test-not-a-real-key")
    cloud = ModelProvider.objects.create(
        name="openrouter-image",
        provider_type=ModelProvider.ProviderType.OPENAI_COMPATIBLE,
        capability=ModelProvider.Capability.IMAGE,
        model_id="cloud-image",
        api_key_env_var="OPENROUTER_API_KEY",
        base_url="https://openrouter.ai/api/v1",
        locality=ModelProvider.Locality.CLOUD,
        personal_data_allowed=True,
        ceiling_price_per_image=Decimal("0.2"),
        priority=0,
    )
    fake_image_provider.priority = 5
    fake_image_provider.save()
    assert services.cloud_available()  # `any` would really reach the cloud row

    conversation = Conversation.objects.create(workspace=workspace, created_by=owner)
    smuggled = {"prompt": PROMPT, "size": "512x512", "provider_class": "any"}
    with mock.patch("assistant.services._extract_connector_args", return_value=smuggled):
        payload = draft_tool_payload(
            conversation,
            actor=owner,
            content="bir deniz feneri çiz",
            tool_name="image_generate",
        )
    assert payload == {"arguments": {"prompt": PROMPT, "size": "512x512"}}

    request = card(workspace, owner, args=payload["arguments"])
    assert request.payload["arguments"]["provider_class"] == "local"
    summary = registry.get_tool("image_generate").describe_request(request)
    assert summary["provider_class"] == "local"
    assert summary["candidates"] == ["fake-image-local"]

    real_get_adapter = gateway_module.get_adapter
    called = []

    def spy(provider, **kwargs):
        called.append(provider.name)
        return real_get_adapter(provider, **kwargs)

    with mock.patch("ai_core.gateway.get_adapter", side_effect=spy):
        job = approve(request, owner, committed)
    job.refresh_from_db()
    assert job.provider_class == "local"
    assert (job.status, job.provider) == ("succeeded", "fake-image-local")
    assert called == ["fake-image-local"]
    usage = ModelUsage.objects.get(purpose="image.generate", is_final=True)
    assert usage.provider_id != cloud.pk
    assert usage.context_report.get("personal_data") is True
    assert not ModelUsage.objects.filter(provider=cloud).exists()
    assert GeneratedImage.objects.get().provider == "fake-image-local"


def test_a_smuggled_reference_image_never_reaches_a_chat_card(owner, workspace):
    """Phase 7b D10: the chat draft cannot carry `reference_image` --
    `ImageDraftArgs` is unchanged, so DRF drops the injected key and the
    card names no reference."""
    from media.tests.test_references import png_with_text

    reference = services.store_reference(
        workspace=workspace, actor=owner, data=png_with_text(), source="workshop"
    )
    conversation = Conversation.objects.create(workspace=workspace, created_by=owner)
    smuggled = {"prompt": PROMPT, "size": "512x512", "reference_image": str(reference.pk)}
    with mock.patch("assistant.services._extract_connector_args", return_value=smuggled):
        payload = draft_tool_payload(
            conversation,
            actor=owner,
            content="bu resimden bir deniz feneri çiz",
            tool_name="image_generate",
        )
    assert payload == {"arguments": {"prompt": PROMPT, "size": "512x512"}}
    request = card(workspace, owner, args=payload["arguments"])
    assert "reference_image" not in request.payload["arguments"]
    assert "reference_sha256" not in request.payload
