"""Phase 19 branch 4 (ADR-023 D7): the image capability in the gateway.

The stdlib output checks (`ai_core.images`), the fake and OpenAI-compatible
adapters (an `httpx.MockTransport` with hand-written fixtures of the
documented shapes -- doc URL and date in each fixture's header; no network,
no provider key) and `InferenceGateway.generate_image` with the D2-D6
semantics: one row per attempt, one final row, the `image` budget and its
per-attempt reservation, L1/L3, pools and `invalid_output`."""

import base64
import json
import struct
import zlib
from decimal import Decimal
from pathlib import Path
from unittest import mock

import httpx
import pytest
from django.core.management import call_command

from ai_core import compression, images, metering
from ai_core.adapters.base import AdapterError, ImageAdapterResult
from ai_core.adapters.fake import FakeAdapter
from ai_core.adapters.openai_compat import OpenAICompatibleAdapter
from ai_core.exceptions import BudgetExceeded, GatewayError, NoProviderAvailable
from ai_core.gateway import InferenceGateway
from ai_core.models import AIBudget, ModelProvider, ModelUsage
from core.unattended import UnattendedDenied, unattended_run

pytestmark = pytest.mark.django_db

FIXTURES = Path(__file__).parent / "fixtures"
KEY_ENV = "OPENROUTER_API_KEY"
LOCAL_KEY_ENV = "IMAGE_LOCAL_API_KEY"
PURPOSE = "image.generate"
PNG_512 = images.make_png(512, 512, (10, 20, 30))


@pytest.fixture(autouse=True)
def ai_settings(settings, monkeypatch):
    settings.AI_FAKE_PROVIDER = True
    settings.AI_RETRY_BACKOFF_SECONDS = 0
    monkeypatch.setenv(KEY_ENV, "test-not-a-real-key")
    monkeypatch.setenv(LOCAL_KEY_ENV, "image-local-placeholder")
    return settings


def fixture(name, png=PNG_512):
    body = json.loads((FIXTURES / name).read_text())
    body.pop("_fixture")
    body["data"][0]["b64_json"] = base64.b64encode(png).decode()
    return body


def image_row(name, *, locality="local", priority=10, **extra):
    fields = {
        "provider_type": ModelProvider.ProviderType.OPENAI_COMPATIBLE,
        "capability": ModelProvider.Capability.IMAGE,
        "model_id": f"{name}-model",
        "api_key_env_var": LOCAL_KEY_ENV if locality == "local" else KEY_ENV,
        "base_url": (
            "http://host.docker.internal:8090/v1"
            if locality == "local"
            else "https://openrouter.ai/api/v1"
        ),
        "locality": locality,
        "personal_data_allowed": locality == "local",
        "priority": priority,
    }
    fields.update(extra)
    return ModelProvider.objects.create(name=name, **fields)


def fake_image_row(name="fake-image-local", priority=0):
    return ModelProvider.objects.create(
        name=name,
        provider_type=ModelProvider.ProviderType.FAKE,
        capability=ModelProvider.Capability.IMAGE,
        model_id="fake-image-1",
        personal_data_allowed=True,
        priority=priority,
    )


def adapters(mapping):
    return mock.patch("ai_core.gateway.get_adapter", side_effect=lambda p, **kw: mapping[p.name])


def stub(*results):
    adapter = mock.Mock()
    adapter.generate_image.side_effect = list(results)
    return adapter


def generate(**kwargs):
    kwargs.setdefault("params", {"size": "512x512"})
    return InferenceGateway().generate_image(PURPOSE, "a red bicycle", **kwargs)


# --- stdlib output checks ---------------------------------------------------


def _t(info):
    return (info.content_type, info.width, info.height)


def _jpeg(width=512, height=512, *, eoi=True, sof=True, scan_data=b"\x12\x34\x56"):
    data = b"\xff\xd8" + b"\xff\xe0" + struct.pack(">H", 16) + b"JFIF\x00" + b"\x00" * 9
    if sof:
        data += b"\xff\xc0" + struct.pack(">HBHHB", 11, 8, height, width, 1) + b"\x01\x11\x00"
    data += b"\xff\xda" + struct.pack(">H", 8) + b"\x01\x01\x00\x00\x3f\x00"
    data += scan_data
    return data + (b"\xff\xd9" if eoi else b"")


def _png_chunk(kind, body):
    return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body))


def _png_without_idat(*, empty_idat=False):
    header = struct.pack(">IIBBBBB", 512, 512, 8, 2, 0, 0, 0)
    data = b"\x89PNG\r\n\x1a\n" + _png_chunk(b"IHDR", header)
    if empty_idat:
        data += _png_chunk(b"IDAT", b"")
    return data + _png_chunk(b"IEND", b"")


def _webp_vp8x(width=512, height=512, *, flags=0, size_delta=0):
    body = bytes([flags, 0, 0, 0]) + (width - 1).to_bytes(3, "little")
    body += (height - 1).to_bytes(3, "little")
    chunk = b"VP8X" + struct.pack("<I", len(body)) + body
    payload = b"WEBP" + chunk + b"\x00" * 10
    return b"RIFF" + struct.pack("<I", len(payload) + size_delta) + payload


def _webp_vp8l(width=600, height=400):
    bits = (width - 1) | ((height - 1) << 14)
    body = b"\x2f" + struct.pack("<I", bits) + b"\x00" * 5
    payload = b"WEBP" + b"VP8L" + struct.pack("<I", len(body)) + body + b"\x00" * 8
    return b"RIFF" + struct.pack("<I", len(payload)) + payload


def _webp_vp8(width=700, height=300):
    body = b"\x00\x00\x00" + b"\x9d\x01\x2a" + struct.pack("<HH", width, height) + b"\x00" * 6
    payload = b"WEBP" + b"VP8 " + struct.pack("<I", len(body)) + body + b"\x00" * 8
    return b"RIFF" + struct.pack("<I", len(payload)) + payload


def test_png_jpeg_webp_accepted_with_actual_dimensions():
    assert images.inspect(images.make_png(1024, 1536)) == images.ImageInfo(
        "image/png", 1024, 1536, len(images.make_png(1024, 1536))
    )
    assert _t(images.inspect(_jpeg(800, 600))) == ("image/jpeg", 800, 600)
    assert _t(images.inspect(_webp_vp8x(512, 700))) == ("image/webp", 512, 700)
    assert _t(images.inspect(_webp_vp8l(600, 400))) == ("image/webp", 600, 400)
    assert _t(images.inspect(_webp_vp8(700, 300))) == ("image/webp", 700, 300)


@pytest.mark.parametrize(
    "data, reason",
    [
        (b"", images.EMPTY),
        (b'<svg xmlns="http://www.w3.org/2000/svg"><script/></svg>', images.UNKNOWN_TYPE),
        (b"<!doctype html><html><script>alert(1)</script></html>", images.UNKNOWN_TYPE),
        (b"GIF89a" + b"\x00" * 40, images.UNKNOWN_TYPE),
        # PNG truncation: no IEND at all.
        (images.make_png(512, 512)[:-12], images.TRUNCATED),
        # PNG with bytes after IEND (a polyglot tail).
        (images.make_png(512, 512) + b"<script>", images.MALFORMED),
        # JPEG without the FFD9 end marker.
        (_jpeg(eoi=False), images.TRUNCATED),
        # PNG with no IDAT chunk at all (header and end only: no pixels).
        (_png_without_idat(), images.TRUNCATED),
        # PNG whose only IDAT chunk is empty.
        (_png_without_idat(empty_idat=True), images.TRUNCATED),
        # JPEG whose scan header runs straight into EOI: no scan data.
        (_jpeg(scan_data=b""), images.TRUNCATED),
        # JPEG whose scan starts before any frame header.
        (_jpeg(sof=False), images.MALFORMED),
        # WebP whose RIFF size does not match the byte count.
        (_webp_vp8x(size_delta=4), images.TRUNCATED),
        (_webp_vp8x(flags=0x02), images.ANIMATED),
        # Out-of-range dimensions (each side within 256..2048).
        (images.make_png(255, 512), images.DIMENSIONS),
        (images.make_png(512, 2049), images.DIMENSIONS),
    ],
)
def test_bad_outputs_are_refused(data, reason):
    with pytest.raises(images.InvalidImage) as exc:
        images.inspect(data)
    assert exc.value.reason == reason


def test_png_with_a_corrupted_chunk_crc_is_refused():
    png = bytearray(images.make_png(512, 512))
    png[40] ^= 0xFF  # inside IDAT
    with pytest.raises(images.InvalidImage):
        images.inspect(bytes(png))


def test_oversized_image_is_refused(settings):
    settings.IMAGE_MAX_BYTES = 100
    with pytest.raises(images.InvalidImage) as exc:
        images.inspect(PNG_512)
    assert exc.value.reason == images.TOO_LARGE


def test_png_ihdr_must_come_first():
    png = images.make_png(512, 512)
    text = b"tEXt" + b"a\x00b"
    bad = png[:8] + struct.pack(">I", 3) + text + struct.pack(">I", zlib.crc32(text)) + png[8:]
    with pytest.raises(images.InvalidImage):
        images.inspect(bad)


def test_requested_size_is_a_closed_set():
    assert images.parse_size("1536x1024") == (1536, 1024)
    for bad in ("1000x1000", "2048x2048", "", "512X512"):
        with pytest.raises(ValueError):
            images.parse_size(bad)


# --- adapters ---------------------------------------------------------------


def test_fake_adapter_returns_a_deterministic_checked_png():
    provider = ModelProvider(name="f", provider_type="fake", model_id="x", capability="image")
    first = FakeAdapter(provider).generate_image("hello", params={"size": "1024x1536"})
    again = FakeAdapter(provider).generate_image("hello", params={"size": "1024x1536"})
    assert first.images == again.images
    assert _t(images.inspect(first.images[0])) == ("image/png", 1024, 1536)


def _transport(monkeypatch, response, captured):
    def handler(request):
        captured.append(request)
        return response

    monkeypatch.setattr(OpenAICompatibleAdapter, "http_transport", httpx.MockTransport(handler))


def test_local_server_request_and_tolerant_parse(monkeypatch):
    row = image_row("image-local")
    captured = []
    _transport(
        monkeypatch, httpx.Response(200, json=fixture("openai_images_generation.json")), captured
    )
    result = OpenAICompatibleAdapter(row).generate_image("a cat", params={"size": "512x512"})
    request = captured[0]
    assert str(request.url) == "http://host.docker.internal:8090/v1/images/generations"
    assert json.loads(request.content) == {
        "model": "image-local-model",
        "prompt": "a cat",
        "n": 1,
        "response_format": "b64_json",
        "size": "512x512",
    }
    assert request.headers["authorization"] == "Bearer image-local-placeholder"
    assert result.images == [PNG_512]
    assert result.reported_cost is None
    assert (result.input_tokens, result.output_tokens) == (50, 50)


def test_openrouter_uses_its_documented_path_and_reports_cost(monkeypatch):
    row = image_row("openrouter-image", locality="cloud")
    captured = []
    _transport(monkeypatch, httpx.Response(200, json=fixture("openrouter_images.json")), captured)
    result = OpenAICompatibleAdapter(row).generate_image("a cat", params={"size": "1024x1024"})
    assert str(captured[0].url) == "https://openrouter.ai/api/v1/images"
    assert result.reported_cost == Decimal("0.04")
    assert result.content_type == "image/png"
    assert result.images == [PNG_512]


@pytest.mark.parametrize(
    "response, error_type, retryable",
    [
        (httpx.Response(401, json={}), "auth_error", False),
        (httpx.Response(429, headers={"retry-after": "7"}, json={}), "rate_limit", True),
        (httpx.Response(503, json={}), "provider_error", True),
        (httpx.Response(400, json={}), "provider_error", False),
        (httpx.Response(200, text="not json"), "provider_error", False),
        (httpx.Response(200, json={"data": []}), "provider_error", False),
    ],
)
def test_adapter_error_mapping(monkeypatch, response, error_type, retryable):
    row = image_row("image-local")
    _transport(monkeypatch, response, [])
    with pytest.raises(AdapterError) as exc:
        OpenAICompatibleAdapter(row).generate_image("p", params={"size": "512x512"})
    assert (exc.value.error_type, exc.value.retryable) == (error_type, retryable)
    if error_type == "rate_limit":
        assert exc.value.retry_after == 7
    assert "p" not in str(exc.value).split()  # never the prompt


@pytest.mark.parametrize(
    "item, refusal",
    [
        # A url-only answer: Friday never fetches a provider URL.
        ({"url": "https://x.test/i.png"}, "url_only"),
        ({"b64_json": "@@not-base64@@"}, "not_base64"),
    ],
)
def test_a_billed_answer_the_adapter_refuses_keeps_the_reported_cost(monkeypatch, item, refusal):
    """Review follow-up: the provider answered 200 (and billed), so the
    refusal is a result with the reported cost and generation id, not an
    exception the gateway would treat as a provider failure."""
    row = image_row("openrouter-image", locality="cloud")
    body = {"id": "gen-billed-1", "data": [item], "usage": {"cost": 0.04, "prompt_tokens": 3}}
    _transport(monkeypatch, httpx.Response(200, json=body), [])
    result = OpenAICompatibleAdapter(row).generate_image("p", params={"size": "512x512"})
    assert result.images == [] and result.refusal == refusal
    assert result.reported_cost == Decimal("0.04")
    assert result.generation_id == "gen-billed-1"
    assert result.input_tokens == 3


def test_an_oversized_inline_image_is_a_refusal_with_its_cost(monkeypatch, settings):
    settings.IMAGE_MAX_BYTES = 300
    row = image_row("openrouter-image", locality="cloud")
    body = {"data": [{"b64_json": base64.b64encode(b"x" * 600).decode()}], "usage": {"cost": 0.02}}
    _transport(monkeypatch, httpx.Response(200, json=body), [])
    result = OpenAICompatibleAdapter(row).generate_image("p", params={"size": "512x512"})
    assert (result.images, result.refusal) == ([], images.TOO_LARGE)
    assert result.reported_cost == Decimal("0.02")


def test_the_response_is_streamed_and_reading_stops_at_the_cap(monkeypatch, settings):
    """Review follow-up: the 8 MB cap applies while the body streams --
    reading stops at the cap instead of buffering the whole response."""
    settings.IMAGE_MAX_BYTES = 1024
    row = image_row("image-local")
    pulled = []

    def body():
        for _ in range(100):
            pulled.append(1)
            yield b"x" * 16384

    _transport(monkeypatch, httpx.Response(200, content=body()), [])
    result = OpenAICompatibleAdapter(row).generate_image("p", params={"size": "512x512"})
    assert (result.images, result.refusal) == ([], images.TOO_LARGE)
    assert result.reported_cost is None
    # The cap is 4/3 x 1024 + framing (64 KiB): five 16 KiB chunks pass it.
    assert len(pulled) == 5


def test_a_declared_length_over_the_cap_is_refused_before_reading(monkeypatch, settings):
    settings.IMAGE_MAX_BYTES = 1024
    row = image_row("image-local")
    pulled = []

    def body():
        pulled.append(1)
        yield b"{}"

    response = httpx.Response(200, headers={"content-length": str(10**9)}, content=body())
    _transport(monkeypatch, response, [])
    result = OpenAICompatibleAdapter(row).generate_image("p", params={"size": "512x512"})
    assert result.refusal == images.TOO_LARGE
    assert pulled == []


def test_a_streamed_response_within_the_cap_is_parsed(monkeypatch):
    row = image_row("image-local")
    raw = json.dumps(fixture("openai_images_generation.json")).encode()

    def body():
        for start in range(0, len(raw), 1000):
            yield raw[start : start + 1000]

    _transport(monkeypatch, httpx.Response(200, content=body()), [])
    result = OpenAICompatibleAdapter(row).generate_image("p", params={"size": "512x512"})
    assert result.images == [PNG_512] and result.refusal == ""


def test_adapter_error_never_carries_the_prompt_or_key(monkeypatch):
    row = image_row("image-local")
    _transport(monkeypatch, httpx.Response(500, text="secret prompt echoed"), [])
    with pytest.raises(AdapterError) as exc:
        OpenAICompatibleAdapter(row).generate_image("my private prompt", params={})
    assert "private" not in str(exc.value)
    assert "placeholder" not in str(exc.value)


# --- gateway ----------------------------------------------------------------


def test_fake_row_serves_one_final_row_and_checked_image():
    fake_image_row()
    seen = []
    result = generate(on_usage=seen.append)
    (data, info) = result.images[0]
    assert images.inspect(data) == info
    assert (info.width, info.height) == (512, 512)
    row = ModelUsage.objects.get()
    assert row.is_final and row.success and seen == [row]
    assert row.purpose == PURPOSE
    report = row.context_report
    assert report["image_size"] == "512x512" and report["prompt_chars"] == len("a red bicycle")
    assert "a red bicycle" not in json.dumps(report)
    assert report["images"] == [{"content_type": "image/png", "width": 512, "height": 512}]


def test_size_outside_the_closed_set_and_n_above_one_are_refused():
    fake_image_row()
    with pytest.raises(ValueError):
        generate(params={"size": "999x999"})
    with pytest.raises(ValueError):
        generate(params={"size": "512x512", "n": 2})
    assert not ModelUsage.objects.exists()


def test_invalid_output_is_a_final_failed_row_with_its_cost_and_no_fallback():
    bad = image_row("img-a", priority=1, price_per_image=Decimal("0.05"))
    image_row("img-b", priority=2)
    adapter_a = stub(ImageAdapterResult(images=[b"<svg/>"], reported_cost=Decimal("0.03")))
    adapter_b = stub()
    with adapters({"img-a": adapter_a, "img-b": adapter_b}), pytest.raises(GatewayError) as exc:
        generate(personal_data=True)
    assert exc.value.error_type == "invalid_output"
    row = ModelUsage.objects.get()
    assert row.provider == bad and row.is_final and not row.success
    assert row.error_type == "invalid_output"
    assert row.estimated_cost == Decimal("0.030000")  # the provider was paid
    assert row.context_report["invalid_output"] == images.UNKNOWN_TYPE
    adapter_b.generate_image.assert_not_called()


@pytest.mark.parametrize(
    "item, refusal",
    [({"url": "https://x.test/i.png"}, "url_only"), ({"b64_json": "@@"}, "not_base64")],
)
def test_a_billed_refusal_is_terminal_and_keeps_the_reported_cost(monkeypatch, item, refusal):
    """Review follow-up: a URL-only or undecodable 200 is the call's final
    `invalid_output` row with the provider's reported cost, and nothing
    falls back -- the gateway's "bad output keeps cost" rule."""
    cloud = image_row(
        "openrouter-image", locality="cloud", priority=1, ceiling_price_per_image="0.2"
    )
    image_row("image-local", priority=2)
    body = {"data": [item], "usage": {"cost": 0.04}}
    _transport(monkeypatch, httpx.Response(200, json=body), [])
    local = stub()
    real = OpenAICompatibleAdapter(cloud)
    with (
        adapters({"openrouter-image": real, "image-local": local}),
        pytest.raises(GatewayError) as exc,
    ):
        generate()
    assert exc.value.error_type == "invalid_output"
    row = ModelUsage.objects.get()
    assert row.provider == cloud and row.is_final and not row.success
    assert row.error_type == "invalid_output"
    assert row.estimated_cost == Decimal("0.040000")  # the provider was paid
    assert row.context_report["invalid_output"] == refusal
    assert row.context_report["cost_source"] == "provider"
    assert row.context_report["reserved_estimate_usd"] == "0.200000"
    local.generate_image.assert_not_called()


def test_an_oversized_billed_answer_keeps_the_configured_cost(monkeypatch, settings):
    settings.IMAGE_MAX_BYTES = 1024
    cloud = image_row(
        "openrouter-image",
        locality="cloud",
        priority=1,
        price_per_image=Decimal("0.05"),
        ceiling_price_per_image=Decimal("0.2"),
    )
    image_row("image-local", priority=2)
    _transport(monkeypatch, httpx.Response(200, content=b"x" * 200_000), [])
    local = stub()
    with (
        adapters({"openrouter-image": OpenAICompatibleAdapter(cloud), "image-local": local}),
        pytest.raises(GatewayError),
    ):
        generate()
    row = ModelUsage.objects.get()
    assert row.error_type == "invalid_output"
    assert row.context_report["invalid_output"] == images.TOO_LARGE
    assert row.estimated_cost == Decimal("0.050000")
    assert row.context_report["cost_source"] == "configured_price"
    local.generate_image.assert_not_called()


def test_retryable_failure_then_fallback_writes_one_row_per_attempt(settings):
    settings.AI_MAX_RETRIES = 0
    image_row("img-a", priority=1)
    image_row("img-b", priority=2)
    mapping = {
        "img-a": stub(AdapterError("timeout", retryable=True)),
        "img-b": stub(ImageAdapterResult(images=[PNG_512])),
    }
    with adapters(mapping):
        result = generate(personal_data=True)
    rows = list(ModelUsage.objects.order_by("attempt"))
    assert [(r.provider.name, r.is_final, r.error_type) for r in rows] == [
        ("img-a", False, "timeout"),
        ("img-b", True, ""),
    ]
    assert result.usage == rows[1]


def test_local_card_never_reaches_a_cloud_row():
    image_row("openrouter-image", locality="cloud", priority=1, personal_data_allowed=True)
    with pytest.raises(NoProviderAvailable):
        generate(local_only=True)
    row = ModelUsage.objects.get()
    assert row.routing_reason == "local_only_required"


def test_personal_call_refuses_a_cloud_row_without_the_flag():
    image_row("openrouter-image", locality="cloud", priority=1)
    with pytest.raises(NoProviderAvailable):
        generate(personal_data=True)
    assert ModelUsage.objects.get().routing_reason == "personal_data_required"


def test_only_provider_cannot_bypass_local_only():
    image_row("openrouter-image", locality="cloud", personal_data_allowed=True)
    with pytest.raises(NoProviderAvailable):
        generate(local_only=True, only_provider="openrouter-image")


def test_metered_row_without_a_ceiling_is_skipped_for_the_budgeted_purpose():
    image_row("openrouter-image", locality="cloud")
    with pytest.raises(NoProviderAvailable):
        generate()
    final = ModelUsage.objects.get()
    assert {"provider": "openrouter-image", "skipped": "no_ceiling"} in final.context_report[
        "attempts"
    ]


def test_metered_attempt_is_reserved_at_its_ceiling_and_records_reported_cost(monkeypatch):
    image_row("openrouter-image", locality="cloud", ceiling_price_per_image=Decimal("0.2"))
    _transport(monkeypatch, httpx.Response(200, json=fixture("openrouter_images.json")), [])
    result = generate(params={"size": "1024x1024"})
    row = result.usage
    assert row.context_report["reserved_estimate_usd"] == "0.200000"
    assert row.context_report["cost_source"] == "provider"
    assert row.estimated_cost == Decimal("0.040000")
    assert row.context_report["locality"] == "cloud"


def test_image_budget_refuses_before_the_call_and_nothing_is_attempted():
    image_row("openrouter-image", locality="cloud", ceiling_price_per_image=Decimal("0.2"))
    AIBudget.objects.filter(name="image").update(daily_limit_usd=Decimal("0.1"))
    adapter = stub()
    with adapters({"openrouter-image": adapter}), pytest.raises(BudgetExceeded):
        generate()
    adapter.generate_image.assert_not_called()
    final = ModelUsage.objects.get()
    assert final.error_type == "budget_exceeded"
    assert final.routing_reason.startswith("budget:image:")


def test_budget_refused_cloud_row_falls_through_to_a_local_row():
    image_row("openrouter-image", locality="cloud", priority=1, ceiling_price_per_image="0.9")
    image_row("image-local", priority=2)
    mapping = {
        "openrouter-image": stub(),
        "image-local": stub(ImageAdapterResult(images=[PNG_512])),
    }
    with adapters(mapping):
        result = generate()
    assert result.usage.provider.name == "image-local"
    assert {
        "provider": "openrouter-image",
        "skipped": "budget:image",
    } in result.usage.context_report["attempts"]


def test_pooled_image_row_rotates_on_429_without_sleep(monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_KEY_2", "second-placeholder")
    image_row(
        "openrouter-image",
        locality="cloud",
        ceiling_price_per_image=Decimal("0.1"),
        api_key_env_vars=["OPENROUTER_API_KEY_2"],
    )
    calls = []

    def factory(provider, **kwargs):
        calls.append(kwargs.get("key_slot", 0))
        if kwargs.get("key_slot", 0) == 0:
            return stub(AdapterError("rate_limit", retryable=True, retry_after=5))
        return stub(ImageAdapterResult(images=[PNG_512]))

    with (
        mock.patch("ai_core.gateway.get_adapter", side_effect=factory),
        mock.patch("ai_core.gateway.time.sleep") as sleep,
    ):
        result = generate()
    assert calls == [0, 1]
    sleep.assert_not_called()
    assert result.usage.context_report["key_slot"] == 1


def test_denied_inside_an_unattended_run():
    fake_image_row()
    with unattended_run("r1", allowed_purposes=frozenset({"chat"}), on_denied=lambda d: None):
        with pytest.raises(UnattendedDenied):
            generate()
    assert not ModelUsage.objects.exists()


def test_metering_rules_for_image_rows():
    cloud = image_row("c", locality="cloud", ceiling_price_per_image=Decimal("0.2"))
    priced = image_row("p", locality="cloud", price_per_image=Decimal("0.3"))
    bare = image_row("b", locality="cloud")
    local = image_row("l")
    assert metering.image_estimate(cloud) == Decimal("0.200000")
    assert metering.image_estimate(priced) == Decimal("0.300000")
    assert priced.is_priced and not cloud.is_priced
    assert metering.unbudgetable_reason(bare, capability="image") == metering.NO_CEILING
    assert metering.unbudgetable_reason(local, capability="image") is None
    assert metering.purpose_capability(PURPOSE) == "image"
    assert compression.classify(PURPOSE) == "not_applicable"


def test_image_budget_migration_matches_the_seed(monkeypatch):
    seeded = AIBudget.objects.get(name="image")
    assert (seeded.purposes, seeded.monthly_limit_usd, seeded.daily_limit_usd) == (
        [PURPOSE],
        Decimal("3"),
        Decimal("0.5"),
    )
    seeded.delete()
    call_command("seed_ai_defaults", stdout=mock.Mock())
    reseeded = AIBudget.objects.get(name="image")
    assert (reseeded.purposes, reseeded.monthly_limit_usd, reseeded.daily_limit_usd) == (
        [PURPOSE],
        Decimal("3"),
        Decimal("0.5"),
    )


def test_seed_image_rows(monkeypatch):
    call_command("seed_ai_defaults", stdout=mock.Mock())
    local = ModelProvider.objects.get(name="image-local")
    cloud = ModelProvider.objects.get(name="openrouter-image")
    fake = ModelProvider.objects.get(name="fake-image-local")
    assert (local.locality, local.personal_data_allowed, local.is_priced) == ("local", True, False)
    assert (cloud.is_active, cloud.personal_data_allowed, cloud.locality) == (False, False, "cloud")
    assert cloud.ceiling_price_per_image == Decimal("0.2")
    assert fake.capability == "image" and fake.personal_data_allowed
    # Without the placeholder key the local row is not seeded.
    ModelProvider.objects.filter(name="image-local").delete()
    monkeypatch.delenv(LOCAL_KEY_ENV)
    call_command("seed_ai_defaults", stdout=mock.Mock())
    assert not ModelProvider.objects.filter(name="image-local").exists()
