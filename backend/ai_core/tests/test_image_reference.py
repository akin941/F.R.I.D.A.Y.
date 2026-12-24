"""Phase 7b D6 (ADR-027 decision 3): a reference image into
`InferenceGateway.generate_image`.

Only `supports_image_reference` rows are selected (no text-only fallback:
none -> `NoProviderAvailable`, `routing_reason="image_reference_required"`),
every row records `context_report["reference_image"]` (never the bytes),
the OpenAI-compatible adapter posts `multipart/form-data` to `images/edits`
(or the configured path) on the row's OWN host with the output checked as
before, and the fake's colour follows the reference's sha256. Recording
doubles and an `httpx.MockTransport` only -- no network, no key."""

import base64
import dataclasses
import json
from email.parser import BytesParser
from email.policy import default as default_policy
from pathlib import Path

import httpx
import pytest

from ai_core import images, vision
from ai_core.adapters.base import AdapterError
from ai_core.adapters.openai_compat import OpenAICompatibleAdapter
from ai_core.exceptions import GatewayError, NoProviderAvailable
from ai_core.gateway import InferenceGateway
from ai_core.models import ModelProvider, ModelUsage

pytestmark = pytest.mark.django_db

FIXTURES = Path(__file__).parent / "fixtures"
KEY_ENV = "FRIDAY_TEST_REFERENCE_KEY"
PURPOSE = "image.generate"
REFERENCE = vision.attachment_from_bytes(images.make_png(64, 48, (9, 8, 7)))
PNG_B64_PREFIX = "iVBORw0KGgo"
PARAMS = {"size": "512x512"}


@pytest.fixture(autouse=True)
def ai_settings(settings, monkeypatch):
    settings.AI_FAKE_PROVIDER = True
    settings.AI_RETRY_BACKOFF_SECONDS = 0
    settings.AI_ROUTING_CHAINS = {}
    settings.AI_ROUTING_HINTS = {}
    settings.IMAGE_EDIT_ENDPOINT_PATHS = {}
    monkeypatch.setenv(KEY_ENV, "placeholder-not-a-key")
    return settings


def fake_image_row(name="fake-image-local", *, priority=0, reference=False):
    return ModelProvider.objects.create(
        name=name,
        provider_type=ModelProvider.ProviderType.FAKE,
        capability=ModelProvider.Capability.IMAGE,
        model_id="fake-image-1",
        priority=priority,
        personal_data_allowed=True,
        supports_image_reference=reference,
    )


def local_image_row(name="image-local", *, priority=5, reference=True):
    return ModelProvider.objects.create(
        name=name,
        provider_type=ModelProvider.ProviderType.OPENAI_COMPATIBLE,
        capability=ModelProvider.Capability.IMAGE,
        model_id="edit-model",
        api_key_env_var=KEY_ENV,
        base_url="http://127.0.0.1:8090/v1",
        locality=ModelProvider.Locality.LOCAL,
        personal_data_allowed=True,
        priority=priority,
        supports_image_reference=reference,
    )


def generate(**kwargs):
    kwargs.setdefault("reference_image", REFERENCE)
    return InferenceGateway().generate_image(PURPOSE, "a studio photo", params=PARAMS, **kwargs)


def test_only_reference_rows_are_selected_and_the_fake_colour_follows_the_reference():
    fake_image_row("plain-fake", priority=0)
    flagged = fake_image_row("ref-fake", priority=10, reference=True)
    result = generate()
    assert result.usage.provider == flagged
    ((data, info),) = result.images
    colour = tuple(bytes.fromhex(REFERENCE.sha256)[:3])
    assert data == images.make_png(512, 512, colour)
    assert (info.width, info.height) == (512, 512)
    other = vision.attachment_from_bytes(images.make_png(64, 48, (1, 1, 1)))
    assert generate(reference_image=other).images[0][0] != data


def test_without_a_reference_the_prompt_colour_is_unchanged():
    fake_image_row("ref-fake", reference=True)
    result = generate(reference_image=None)
    assert "reference_image" not in result.usage.context_report
    assert result.images[0][0] != generate().images[0][0]


def test_no_reference_row_fails_closed():
    fake_image_row("plain-fake")
    with pytest.raises(NoProviderAvailable) as caught:
        generate()
    usage = ModelUsage.objects.get(purpose=PURPOSE)
    assert usage.error_type == "no_provider" and usage.is_final
    assert usage.routing_reason == "image_reference_required" == caught.value.routing_reason
    assert usage.context_report["reference_image"] == REFERENCE.describe()


def test_reference_beats_local_only_and_personal_data():
    ModelProvider.objects.create(
        name="cloud-ref",
        provider_type=ModelProvider.ProviderType.OPENAI_COMPATIBLE,
        capability=ModelProvider.Capability.IMAGE,
        model_id="m",
        api_key_env_var=KEY_ENV,
        base_url="https://cloud.example.test/v1",
        supports_image_reference=True,
        ceiling_price_per_image="0.2",
    )
    fake_image_row("plain-fake")
    with pytest.raises(NoProviderAvailable) as caught:
        generate(local_only=True, personal_data=True)
    assert caught.value.routing_reason == "image_reference_required"


def test_rows_carry_the_reference_block_and_never_the_bytes():
    fake_image_row("ref-fake", reference=True)
    usage = generate().usage
    assert usage.context_report["reference_image"] == {
        "content_type": "image/png",
        "width": 64,
        "height": 48,
        "size": REFERENCE.size,
        "sha256": REFERENCE.sha256,
    }
    dumped = json.dumps(usage.context_report)
    assert PNG_B64_PREFIX not in dumped
    assert REFERENCE.base64()[:40] not in dumped


def test_a_failing_reference_recheck_is_a_value_error_and_no_row():
    fake_image_row("ref-fake", reference=True)
    for bad in (REFERENCE.data, dataclasses.replace(REFERENCE, sha256="1" * 64)):
        with pytest.raises(ValueError):
            generate(reference_image=bad)
    assert ModelUsage.objects.count() == 0


def test_has_eligible_provider_with_reference():
    gateway = InferenceGateway()
    fake_image_row("plain-fake")
    image = ModelProvider.Capability.IMAGE
    assert gateway.has_eligible_provider(purpose=PURPOSE, capability=image)
    assert not gateway.has_eligible_provider(purpose=PURPOSE, capability=image, reference=True)
    fake_image_row("ref-fake", priority=3, reference=True)
    assert gateway.has_eligible_provider(purpose=PURPOSE, capability=image, reference=True)
    assert ModelUsage.objects.count() == 0


# --- the OpenAI-compatible images-edit request ---


def _response(png=None):
    body = json.loads((FIXTURES / "openai_images_generation.json").read_text())
    body.pop("_fixture")
    body["data"][0]["b64_json"] = base64.b64encode(png or images.make_png(512, 512)).decode()
    return httpx.Response(200, json=body)


def _capture(monkeypatch, response):
    captured = []

    def handler(request):
        captured.append(request)
        return response

    monkeypatch.setattr(OpenAICompatibleAdapter, "http_transport", httpx.MockTransport(handler))
    return captured


def _multipart(request):
    head = f"Content-Type: {request.headers['content-type']}\r\n\r\n".encode()
    message = BytesParser(policy=default_policy).parsebytes(head + request.content)
    fields, files = {}, {}
    for part in message.iter_parts():
        name = part.get_param("name", header="content-disposition")
        filename = part.get_filename()
        if filename:
            files[name] = (filename, part.get_content_type(), part.get_payload(decode=True))
        else:
            fields[name] = part.get_payload(decode=True).decode()
    return fields, files


def test_the_edit_request_is_multipart_on_the_rows_own_host(monkeypatch):
    provider = local_image_row()
    captured = _capture(monkeypatch, _response())
    result = OpenAICompatibleAdapter(provider).generate_image(
        "A studio photograph of this object",
        params={"size": "512x512", "n": 1},
        reference_image=REFERENCE,
    )
    expected = json.loads((FIXTURES / "openai_images_edit_request.json").read_text())
    request = captured[0]
    assert request.method == "POST"
    assert request.url.host == "127.0.0.1"
    assert request.url.path == expected["path"]
    assert request.headers["content-type"].startswith("multipart/form-data; boundary=")
    assert request.headers["authorization"] == "Bearer placeholder-not-a-key"
    fields, files = _multipart(request)
    assert fields == expected["fields"]
    file = expected["file"]
    assert files == {file["name"]: (file["filename"], file["content_type"], REFERENCE.data)}
    assert result.images == [images.make_png(512, 512)]


def test_a_jpeg_reference_is_sent_as_a_jpeg(monkeypatch):
    jpeg, _ = images.sanitize_input((FIXTURES / "vision_baseline.jpg").read_bytes())
    reference = vision.attachment_from_bytes(jpeg)
    captured = _capture(monkeypatch, _response())
    OpenAICompatibleAdapter(local_image_row()).generate_image(
        "p", params={"size": "512x512"}, reference_image=reference
    )
    _, files = _multipart(captured[0])
    assert files["image"] == ("reference.jpg", "image/jpeg", jpeg)


def test_the_configured_edit_path_stays_on_the_row_host(monkeypatch, settings):
    settings.IMAGE_EDIT_ENDPOINT_PATHS = {"image-local": "/images/edit-v2/"}
    captured = _capture(monkeypatch, _response())
    OpenAICompatibleAdapter(local_image_row()).generate_image(
        "p", params={"size": "512x512"}, reference_image=REFERENCE
    )
    assert str(captured[0].url) == "http://127.0.0.1:8090/v1/images/edit-v2"


@pytest.mark.parametrize(
    "path",
    [
        "https://evil.example/edits",
        "//evil.example/edits",
        "../../edits",
        "edits?x=1",
        "%2e%2e/%2e%2e/edits",
        "%2E%2E%2Fedits",
        "images%2f..%2fedits",
        "images/%2fevil.example",
        "images\\..\\edits",
        "images//edits",
        "images/edits#frag",
    ],
)
def test_an_edit_path_naming_a_host_is_refused_without_a_request(monkeypatch, settings, path):
    settings.IMAGE_EDIT_ENDPOINT_PATHS = {"image-local": path}
    captured = _capture(monkeypatch, _response())
    with pytest.raises(AdapterError) as caught:
        OpenAICompatibleAdapter(local_image_row()).generate_image(
            "p", params={"size": "512x512"}, reference_image=REFERENCE
        )
    assert caught.value.error_type == "invalid_request"
    assert captured == []


def test_without_a_reference_the_generation_request_is_unchanged(monkeypatch):
    captured = _capture(monkeypatch, _response())
    OpenAICompatibleAdapter(local_image_row()).generate_image("a cat", params={"size": "512x512"})
    request = captured[0]
    assert request.url.path == "/v1/images/generations"
    assert json.loads(request.content) == {
        "model": "edit-model",
        "prompt": "a cat",
        "n": 1,
        "response_format": "b64_json",
        "size": "512x512",
    }


def test_the_output_is_checked_as_before_through_the_gateway(monkeypatch):
    local_image_row()
    captured = _capture(monkeypatch, _response(png=b"<svg>not an image</svg>"))
    with pytest.raises(GatewayError) as caught:
        generate()
    assert caught.value.error_type == "invalid_output"
    assert captured[0].url.path == "/v1/images/edits"
    final = ModelUsage.objects.get(purpose=PURPOSE, is_final=True)
    assert final.context_report["reference_image"]["sha256"] == REFERENCE.sha256


def test_a_url_only_edit_answer_is_still_refused(monkeypatch):
    local_image_row()
    body = {"data": [{"url": "https://cdn.example/x.png"}]}
    _capture(monkeypatch, httpx.Response(200, json=body))
    with pytest.raises(GatewayError):
        generate()
    final = ModelUsage.objects.get(purpose=PURPOSE, is_final=True)
    assert final.context_report["invalid_output"] == "url_only"


def test_a_served_edit_through_the_gateway(monkeypatch):
    local_image_row()
    captured = _capture(monkeypatch, _response())
    result = generate()
    assert result.usage.provider.name == "image-local"
    _, files = _multipart(captured[0])
    assert files["image"][2] == REFERENCE.data
