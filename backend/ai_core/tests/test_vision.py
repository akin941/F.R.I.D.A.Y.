"""Phase 7b D5 (ADR-027 decision 3): pictures into `InferenceGateway.complete`.

Selection keeps only `supports_vision` rows (L1/L3 still on top), fails
closed with `routing_reason="vision_required"` (the exception and the one
final row agree; the D5 reason order is pinned for every combination),
streaming and over-cap calls are refused before any row, reservations carry
the per-image estimate, every row records `context_report["vision"]` and
never the bytes, and both real adapters put the image parts before the text
of the last user message (fixtures with doc URLs in their headers). Provider
calls go to recording doubles, a mocked Anthropic client or an
`httpx.MockTransport` -- no SDK call leaves the process, no network, no key."""

import copy
import dataclasses
import hashlib
import itertools
import json
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

from accounts.services import register_user
from ai_core import images, vision
from ai_core.adapters.anthropic import AnthropicAdapter
from ai_core.adapters.base import AdapterError, AdapterResult
from ai_core.adapters.fake import FAKE_RESPONSE, FakeAdapter
from ai_core.adapters.openai_compat import OpenAICompatibleAdapter
from ai_core.exceptions import BudgetExceeded, NoProviderAvailable
from ai_core.gateway import InferenceGateway
from ai_core.models import AIBudget, ModelProvider, ModelUsage

pytestmark = pytest.mark.django_db

FIXTURES = Path(__file__).parent / "fixtures"
KEY_ENV = "FRIDAY_TEST_VISION_KEY"
PURPOSE = "test.vision"
MESSAGES = [{"role": "user", "content": "What is in this picture?"}]
PICTURE = vision.attachment_from_bytes(images.make_png(64, 48, (1, 2, 3)))
PNG_B64_PREFIX = "iVBORw0KGgo"


@pytest.fixture(autouse=True)
def ai_settings(settings, monkeypatch):
    settings.AI_FAKE_PROVIDER = True
    settings.AI_RETRY_BACKOFF_SECONDS = 0
    settings.AI_PURPOSE_TIERS = {}
    settings.AI_ROUTING_CHAINS = {}
    settings.AI_ROUTING_HINTS = {}
    monkeypatch.setenv(KEY_ENV, "placeholder-not-a-key")
    return settings


@pytest.fixture
def workspace():
    user = register_user(email="vision@test.dev", password="Str0ngDevPass!42", name="V")
    return user.owned_workspaces.first()


def row(name, *, priority, vision_ok=False, local=False, allowed=False, **extra):
    fields = {
        "provider_type": ModelProvider.ProviderType.OPENAI_COMPATIBLE,
        "capability": ModelProvider.Capability.CHAT,
        "model_id": f"{name}-model",
        "api_key_env_var": KEY_ENV,
        "base_url": "http://127.0.0.1:11434/v1" if local else "https://cloud.example.test/v1",
        "locality": ModelProvider.Locality.LOCAL if local else ModelProvider.Locality.CLOUD,
        "personal_data_allowed": allowed,
        "supports_vision": vision_ok,
        "max_output_tokens": 256,
    }
    if not local:
        fields.setdefault("input_price_per_mtok", Decimal("1.0"))
        fields.setdefault("output_price_per_mtok", Decimal("1.0"))
    fields.update(extra)
    return ModelProvider.objects.create(name=name, priority=priority, **fields)


class Recording:
    """A provider double: records what each row received."""

    def __init__(self, *, fail=(), result=None):
        self.calls = []
        self.fail = set(fail)
        self.result = result

    def adapter_for(self, provider, **kwargs):
        recording = self

        class Double:
            def __init__(self):
                self.provider = provider

            def complete(self, messages, params, *, purpose="", **extra):
                recording.calls.append({"provider": provider.name, **extra})
                if provider.name in recording.fail:
                    raise AdapterError("provider_error", retryable=False)
                return recording.result or AdapterResult(
                    text="ok", input_tokens=10, output_tokens=2, finish_reason="stop"
                )

        return Double()


@pytest.fixture
def recording(monkeypatch):
    recorder = Recording()
    monkeypatch.setattr("ai_core.gateway.get_adapter", recorder.adapter_for)
    return recorder


def complete(images=(PICTURE,), purpose=PURPOSE, messages=MESSAGES, **kwargs):
    return InferenceGateway().complete(purpose, messages, images=images, **kwargs)


# --- selection ---


def test_one_image_selects_only_vision_rows(recording):
    row("cheap-text", priority=1)
    row("seeing", priority=50, vision_ok=True)
    result = complete()
    assert result.usage.provider.name == "seeing"
    assert [c["provider"] for c in recording.calls] == ["seeing"]
    assert recording.calls[0]["images"] == (PICTURE,)


def test_every_fallback_is_a_vision_row_too(recording):
    row("seeing-a", priority=1, vision_ok=True)
    row("text-only", priority=2)
    row("seeing-b", priority=3, vision_ok=True)
    recording.fail = {"seeing-a"}
    result = complete()
    assert [c["provider"] for c in recording.calls] == ["seeing-a", "seeing-b"]
    assert result.usage.provider.name == "seeing-b"


def test_personal_data_keeps_only_allowed_vision_rows(recording):
    row("seeing-cloud", priority=1, vision_ok=True)
    row("seeing-allowed", priority=9, vision_ok=True, local=True, allowed=True)
    row("text-allowed", priority=2, local=True, allowed=True)
    result = complete(personal_data=True)
    assert result.usage.provider.name == "seeing-allowed"


def test_local_only_keeps_only_local_vision_rows(recording):
    row("seeing-cloud", priority=1, vision_ok=True)
    row("seeing-local", priority=9, vision_ok=True, local=True)
    result = complete(local_only=True)
    assert result.usage.provider.name == "seeing-local"


def test_no_vision_row_fails_closed_and_the_reason_agrees(recording):
    row("text-only", priority=1)
    with pytest.raises(NoProviderAvailable) as caught:
        complete()
    assert recording.calls == []
    rows = list(ModelUsage.objects.filter(purpose=PURPOSE))
    assert len(rows) == 1
    assert rows[0].is_final and rows[0].error_type == "no_provider"
    assert rows[0].routing_reason == "vision_required"
    assert caught.value.routing_reason == rows[0].routing_reason


def test_vision_beats_local_only_and_personal_data(recording):
    row("seeing-cloud", priority=1, vision_ok=True)
    row("text-local", priority=2, local=True, allowed=True)
    with pytest.raises(NoProviderAvailable) as caught:
        complete(local_only=True, personal_data=True)
    assert caught.value.routing_reason == "vision_required"


@pytest.mark.parametrize(
    "cooling,image,local_only,personal", list(itertools.product([False, True], repeat=4))
)
def test_the_no_provider_reason_order(cooling, image, local_only, personal):
    gateway = InferenceGateway()
    call = gateway._new_call(
        purpose=PURPOSE,
        actor=None,
        workspace=None,
        prompt_version=None,
        started=0,
        base_report={},
        on_usage=None,
    )
    call.all_cooling = cooling
    error = gateway._no_provider_error(
        call, personal_data=personal, local_only=local_only, vision=image
    )
    if cooling:
        expected = "all_cooling"
    elif image:
        expected = "vision_required"
    elif local_only:
        expected = "local_only_required"
    elif personal:
        expected = "personal_data_required"
    else:
        expected = ""
    usage = ModelUsage.objects.get(call_id=call.call_id)
    assert usage.routing_reason == expected == error.routing_reason


def test_the_reference_filter_sits_with_vision_in_the_order():
    gateway = InferenceGateway()
    call = gateway._new_call(
        purpose="image.generate",
        actor=None,
        workspace=None,
        prompt_version=None,
        started=0,
        base_report={},
        on_usage=None,
    )
    error = gateway._no_provider_error(call, personal_data=True, local_only=True, reference=True)
    assert error.routing_reason == "image_reference_required"


def test_existing_raises_keep_an_empty_reason(recording):
    assert NoProviderAvailable().routing_reason == ""
    with pytest.raises(NoProviderAvailable) as caught:
        complete(images=())
    assert caught.value.routing_reason == ""
    with pytest.raises(NoProviderAvailable) as caught:
        complete(images=(), local_only=True)
    assert caught.value.routing_reason == "local_only_required"


# --- refusals before any row ---


def test_stream_with_images_is_a_value_error_before_any_row(recording):
    row("seeing", priority=1, vision_ok=True)
    with pytest.raises(ValueError):
        complete(stream=True)
    assert ModelUsage.objects.count() == 0
    assert recording.calls == []


def test_too_many_images_is_a_value_error(recording, settings):
    row("seeing", priority=1, vision_ok=True)
    settings.AI_VISION_MAX_IMAGES = 2
    with pytest.raises(ValueError):
        complete(images=(PICTURE,) * 3)
    assert ModelUsage.objects.count() == 0
    assert complete(images=(PICTURE,) * 2).usage.success


@pytest.mark.parametrize(
    "bad",
    [
        images.make_png(64, 48),  # raw bytes, not an attachment
        dataclasses.replace(PICTURE, sha256="0" * 64),
        dataclasses.replace(PICTURE, width=65),
        dataclasses.replace(PICTURE, data=PICTURE.data + b"trailing"),
    ],
    ids=["bytes", "sha", "width", "trailing-bytes"],
)
def test_an_attachment_failing_its_recheck_is_a_value_error(recording, bad):
    row("seeing", priority=1, vision_ok=True)
    with pytest.raises(ValueError):
        complete(images=(bad,))
    assert ModelUsage.objects.count() == 0


def test_an_attachment_with_metadata_left_is_refused():
    with_text = images.make_png(64, 48)
    with_text = with_text[:-12] + _png_chunk(b"tEXt", b"GPS\x00here") + with_text[-12:]
    with pytest.raises(images.InvalidImage) as caught:
        vision.attachment_from_bytes(with_text)
    assert caught.value.reason == images.MALFORMED
    clean, _ = images.sanitize_input(with_text)
    assert vision.attachment_from_bytes(clean).size == len(clean)


def test_attachment_from_bytes_inspects_its_own_copy(monkeypatch):
    """Branch 2 review follow-up: the caller's buffer is copied before the
    check, so a bytearray changed during (or after) the check cannot change
    what the attachment holds."""
    clean = images.make_png(64, 48, (4, 5, 6))
    buffer = bytearray(clean)
    real_inspect = images.inspect_input
    seen = []

    def inspect_then_mutate(data):
        seen.append(data)
        info = real_inspect(data)
        buffer[-20:] = b"\x00" * 20  # the caller's buffer changes under us
        return info

    monkeypatch.setattr(images, "inspect_input", inspect_then_mutate)
    attachment = vision.attachment_from_bytes(buffer)
    assert type(seen[0]) is bytes and seen[0] == clean
    assert type(attachment.data) is bytes and attachment.data == clean
    assert attachment.sha256 == hashlib.sha256(clean).hexdigest()
    monkeypatch.setattr(images, "inspect_input", real_inspect)
    assert vision.recheck(attachment) is attachment


def test_attachment_from_bytes_refuses_a_non_bytes_value():
    with pytest.raises(images.InvalidImage) as caught:
        vision.attachment_from_bytes("not bytes")
    assert caught.value.reason == images.MALFORMED


def _png_chunk(kind, body):
    import struct
    import zlib

    return (
        struct.pack(">I", len(body))
        + kind
        + body
        + struct.pack(">I", zlib.crc32(kind + body) & 0xFFFFFFFF)
    )


def test_images_need_a_final_user_message_with_text(recording):
    row("seeing", priority=1, vision_ok=True)
    with pytest.raises(ValueError):
        complete(messages=[{"role": "system", "content": "s"}])
    assert ModelUsage.objects.count() == 0


def test_the_repr_of_an_attachment_never_carries_its_bytes():
    assert "data" not in repr(PICTURE)
    assert PNG_B64_PREFIX not in repr(PICTURE)


# --- metering ---


@pytest.mark.parametrize(
    "size,tokens",
    [
        ((32, 32), 1600),
        ((1000, 1000), 1600),  # 1 333.3 -> the floor
        ((1200, 1000), 1600),  # exactly 1 600
        ((1200, 1200), 1920),
        ((1201, 1200), 1922),  # rounded up
        ((2048, 2048), 5593),
        ((2048, 1536), 4195),
        ((4000, 4000), 8000),  # the cap
        ((8000, 8000), 8000),
    ],
)
def test_the_per_image_estimate(size, tokens):
    assert vision.estimated_tokens(*size) == tokens


def test_the_estimate_bounds_are_settings(settings):
    settings.AI_VISION_TOKENS_PER_IMAGE = 300
    settings.AI_VISION_TOKENS_PER_IMAGE_MAX = 2000
    assert vision.estimated_tokens(32, 32) == 300
    assert vision.estimated_tokens(4000, 4000) == 2000


def test_the_reservation_includes_the_image_estimate(recording, workspace):
    seeing = row("seeing", priority=1, vision_ok=True, input_price_per_mtok=Decimal("10"))
    usage = complete(images=(PICTURE, PICTURE), workspace=workspace).usage
    text_tokens = (len(MESSAGES[0]["content"]) + 3) // 4
    image_tokens = 2 * vision.estimated_tokens(64, 48)
    expected = (
        Decimal(text_tokens + image_tokens) * Decimal("10") + Decimal(256) * Decimal("1")
    ) / Decimal(1_000_000)
    assert usage.provider == seeing
    assert Decimal(usage.context_report["reserved_estimate_usd"]) == expected.quantize(
        Decimal("0.000001")
    )
    assert usage.context_report["vision"]["estimated_image_tokens"] == image_tokens


def test_text_fits_the_budget_but_the_image_does_not(recording, workspace):
    row(
        "seeing",
        priority=1,
        vision_ok=True,
        input_price_per_mtok=Decimal("10"),
        output_price_per_mtok=Decimal("0"),
    )
    AIBudget.objects.create(name="vision", purposes=[PURPOSE], daily_limit_usd=Decimal("0.01"))
    # Text alone: ~6 tokens x $10/Mtok -- fits.
    assert complete(images=(), workspace=workspace).usage.success
    ModelUsage.objects.all().delete()
    # The picture adds 1 600 estimated tokens ($0.016): the row is skipped
    # and the call refused with one final budget_exceeded row.
    with pytest.raises(BudgetExceeded):
        complete(workspace=workspace)
    rows = list(ModelUsage.objects.filter(purpose=PURPOSE))
    assert len(rows) == 1
    assert rows[0].is_final and rows[0].error_type == "budget_exceeded"
    assert rows[0].context_report["vision"]["estimated_image_tokens"] == 1600
    assert len(recording.calls) == 1  # only the text call reached the double


def test_every_row_carries_the_vision_block_and_never_the_bytes(recording, workspace):
    row("seeing-a", priority=1, vision_ok=True)
    row("seeing-b", priority=2, vision_ok=True)
    recording.fail = {"seeing-a"}
    recording.result = AdapterResult(
        text="a red square",
        input_tokens=1700,
        output_tokens=4,
        finish_reason="stop",
        reported_cost=Decimal("0.0123"),
    )
    result = complete(workspace=workspace)
    rows = list(ModelUsage.objects.filter(call_id=result.usage.call_id).order_by("attempt"))
    assert [r.is_final for r in rows] == [False, True]
    for usage in rows:
        block = usage.context_report["vision"]
        assert block["images"] == [PICTURE.describe()]
        assert set(block["images"][0]) == {"content_type", "width", "height", "size", "sha256"}
        dumped = json.dumps(usage.context_report)
        assert PNG_B64_PREFIX not in dumped
        assert PICTURE.base64()[:40] not in dumped
    final = rows[-1]
    assert final.input_tokens == 1700  # the provider's own count (image tokens included)
    assert final.estimated_cost == Decimal("0.012300")
    assert final.context_report["cost_source"] == "provider"


def test_no_provider_and_budget_rows_carry_the_block_too(recording):
    with pytest.raises(NoProviderAvailable):
        complete()
    usage = ModelUsage.objects.get(purpose=PURPOSE)
    assert usage.context_report["vision"]["images"][0]["sha256"] == PICTURE.sha256


def test_a_text_call_passes_no_images_keyword(recording):
    row("text", priority=1)
    complete(images=())
    assert recording.calls == [{"provider": "text"}]
    assert "vision" not in ModelUsage.objects.get(purpose=PURPOSE).context_report


def test_has_eligible_provider_with_vision():
    gateway = InferenceGateway()
    row("text", priority=1)
    assert gateway.has_eligible_provider(purpose=PURPOSE)
    assert not gateway.has_eligible_provider(purpose=PURPOSE, vision=True)
    row("seeing", priority=2, vision_ok=True)
    assert gateway.has_eligible_provider(purpose=PURPOSE, vision=True)
    assert not gateway.has_eligible_provider(purpose=PURPOSE, vision=True, local_only=True)
    assert ModelUsage.objects.count() == 0


def test_the_fake_adapter_accepts_pictures_and_answers_per_purpose():
    fake_row = ModelProvider.objects.create(
        name="fake-local",
        provider_type=ModelProvider.ProviderType.FAKE,
        capability=ModelProvider.Capability.CHAT,
        model_id="fake-1",
        priority=0,
        supports_vision=True,
    )
    result = InferenceGateway().complete("chat", MESSAGES, images=(PICTURE,))
    assert result.usage.provider == fake_row
    assert result.text == FAKE_RESPONSE
    direct = FakeAdapter(fake_row).complete(MESSAGES, {}, purpose="chat", images=(PICTURE,))
    assert PNG_B64_PREFIX not in json.dumps(direct.raw_usage)


# --- request shapes ---

HISTORY = [
    {"role": "system", "content": "You are Friday."},
    {"role": "user", "content": "An earlier question"},
    {"role": "assistant", "content": "An earlier answer"},
    {"role": "user", "content": "What is in this picture?"},
]


def _fixture(name):
    body = json.loads((FIXTURES / name).read_text())
    body.pop("_fixture")
    return body


def _anthropic_create(monkeypatch):
    captured = []

    def create(**kwargs):
        captured.append(kwargs)
        return SimpleNamespace(
            content=[SimpleNamespace(type="text", text="a square")],
            usage=SimpleNamespace(input_tokens=1650, output_tokens=3),
            stop_reason="end_turn",
        )

    client = SimpleNamespace(messages=SimpleNamespace(create=create))
    monkeypatch.setattr(AnthropicAdapter, "_client", lambda self: client)
    return captured


def _anthropic_row():
    return ModelProvider(
        name="anthropic-vision",
        provider_type=ModelProvider.ProviderType.ANTHROPIC,
        model_id="claude-vision-model",
        api_key_env_var=KEY_ENV,
        supports_vision=True,
    )


def test_anthropic_request_shape(monkeypatch):
    captured = _anthropic_create(monkeypatch)
    history = copy.deepcopy(HISTORY)
    result = AnthropicAdapter(_anthropic_row()).complete(history, {}, images=(PICTURE,))
    expected = _fixture("anthropic_vision_request.json")
    expected["messages"][2]["content"][0]["source"]["data"] = PICTURE.base64()
    assert captured[0] == expected
    assert history == HISTORY  # the caller's messages are not mutated
    assert result.input_tokens == 1650


def test_anthropic_request_without_images_is_unchanged(monkeypatch):
    captured = _anthropic_create(monkeypatch)
    AnthropicAdapter(_anthropic_row()).complete(HISTORY, {})
    assert captured[0] == {
        "model": "claude-vision-model",
        "messages": HISTORY[1:],
        "max_tokens": 1024,
        "system": "You are Friday.",
    }


def _openai_capture(monkeypatch):
    captured = []
    body = json.loads((FIXTURES / "openrouter_chat_completion.json").read_text())

    def handler(request):
        captured.append(request)
        return httpx.Response(200, json=body)

    monkeypatch.setattr(OpenAICompatibleAdapter, "http_transport", httpx.MockTransport(handler))
    return captured


def _openai_row():
    return ModelProvider(
        name="openai-vision",
        provider_type=ModelProvider.ProviderType.OPENAI_COMPATIBLE,
        model_id="vision-model",
        api_key_env_var=KEY_ENV,
        base_url="https://cloud.example.test/v1",
        supports_vision=True,
    )


def test_openai_compatible_request_shape(monkeypatch):
    captured = _openai_capture(monkeypatch)
    history = copy.deepcopy(HISTORY)
    OpenAICompatibleAdapter(_openai_row()).complete(history, {}, images=(PICTURE, PICTURE))
    expected = _fixture("openai_vision_request.json")
    part = expected["messages"][3]["content"][0]
    part["image_url"]["url"] = PICTURE.data_url()
    expected["messages"][3]["content"].insert(0, copy.deepcopy(part))
    sent = json.loads(captured[0].content)
    assert sent == expected
    assert sent["messages"][3]["content"][0]["image_url"]["url"].startswith(
        "data:image/png;base64,"
    )
    assert history == HISTORY
    assert captured[0].url.host == "cloud.example.test"


def test_openai_compatible_request_without_images_is_byte_identical(monkeypatch):
    captured = _openai_capture(monkeypatch)
    OpenAICompatibleAdapter(_openai_row()).complete(HISTORY, {})
    assert captured[0].content == (
        b'{"messages":[{"role":"system","content":"You are Friday."},'
        b'{"role":"user","content":"An earlier question"},'
        b'{"role":"assistant","content":"An earlier answer"},'
        b'{"role":"user","content":"What is in this picture?"}],"model":"vision-model"}'
    )


def test_an_adapter_refuses_images_without_a_text_user_message(monkeypatch):
    captured = _openai_capture(monkeypatch)
    with pytest.raises(AdapterError) as caught:
        OpenAICompatibleAdapter(_openai_row()).complete(
            [{"role": "system", "content": "s"}], {}, images=(PICTURE,)
        )
    assert caught.value.error_type == "invalid_request"
    assert captured == []


def test_the_gateway_reaches_the_real_adapter_with_the_picture(monkeypatch):
    captured = _openai_capture(monkeypatch)
    row("openai-vision", priority=1, vision_ok=True)
    complete()
    sent = json.loads(captured[0].content)
    assert sent["messages"][-1]["content"][0]["type"] == "image_url"
    assert sent["messages"][-1]["content"][-1] == {"type": "text", "text": MESSAGES[0]["content"]}
