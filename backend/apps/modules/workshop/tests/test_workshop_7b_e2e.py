"""Phase 7b closeout (branch 6): the Workshop follow-ups end to end over the
owner's own surfaces, with a mocked gateway adapter and the fake image row
only (the suite's `connect` guard stays on; no real provider is reached).

One story:

1. a node voice turn "Friday, bana bir saat mekanizması tasarla" -> the
   fixed reply and one `WorkshopDraft` (no model call, no `WorkshopCall`);
2. the owner opens the draft on the web -> `opened_at`, still zero
   `ModelUsage` and zero `WorkshopCall` rows;
3. the owner sends it (`POST calls` with the `draft`) -> build v1;
4. uploads a PNG with a `tEXt` chunk and a JPEG with GPS EXIF -> both
   stored without the metadata (the served bytes too);
5. builds from the PNG -> v1 of a second build, one
   `workshop.build_from_image` row with a `vision` block;
6. asks for a studio finish on it -> one pending `image_generate` card, no
   `ModelUsage` yet;
7. approves the card on `/approvals` -> media's job runs once with the
   snapshot as its reference; the image is stored, listed in `finishes`
   and on the receipt, and served by media.

Every dispatch is an on-commit callback run here (Celery is eager in the
test settings)."""

import json
import struct

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile

from accounts.tests.node_voice_helpers import bearer, mint_token, pair_node
from ai_core.models import ModelProvider, ModelUsage
from approvals.models import ApprovalRequest
from apps.modules.workshop import voice_route
from apps.modules.workshop.models import (
    WorkshopBuild,
    WorkshopCall,
    WorkshopDraft,
    WorkshopFinish,
    WorkshopReference,
)
from apps.modules.workshop.tests.builder_helpers import (
    adapter,
    adapters,
    cloud,
    ok,
    spec_text,
)
from apps.modules.workshop.tests.conftest import BASE
from apps.modules.workshop.tests.finish_helpers import image_row, snapshot
from apps.modules.workshop.tests.reference_helpers import png_with_text
from assistant.services import create_conversation
from assistant.tests.wake_fixtures import chat_setup, chat_turn, reply_text  # noqa: F401
from media.models import GeneratedImage, ImageJob, ImageReference

pytestmark = pytest.mark.django_db

ASK = "Friday, bana bir saat mekanizması tasarla"
PREFILL = "bana bir saat mekanizması tasarla"
KEY_ENV = "FRIDAY_TEST_WORKSHOP_KEY"
PNG_CANARY = b"CANARY-PNG GPS 41.0082N 28.9784E"
JPEG_CANARY = b"CANARY-JPEG GPS 39.9208N 32.8541E"


def _segment(marker, body):
    return bytes([0xFF, marker]) + struct.pack(">H", len(body) + 2) + body


def jpeg_with_gps():
    """A 32 x 32 baseline JPEG whose APP1 EXIF holds a GPS IFD pointer and a
    coordinate canary (built here; no download)."""
    exif = (
        b"Exif\x00\x00MM\x00*\x00\x00\x00\x08"
        + b"\x00\x01"  # one IFD0 entry
        + b"\x88\x25\x00\x04\x00\x00\x00\x01\x00\x00\x00\x1a"  # GPSInfo IFD pointer
        + b"\x00\x00\x00\x00"
        + JPEG_CANARY
    )
    return (
        b"\xff\xd8"
        + _segment(0xE0, b"JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00")
        + _segment(0xE1, exif)
        + _segment(0xDB, b"\x00" + bytes(range(1, 65)))
        + _segment(0xC0, b"\x08\x00\x20\x00\x20\x01\x01\x11\x00")
        + _segment(0xC4, b"\x00\x01" + b"\x00" * 15 + b"\x00")
        + _segment(0xDA, b"\x01\x01\x00\x00\x3f\x00")
        + b"\x00\x12\x34\x56"
        + b"\xff\xd9"
    )


def _no_canary(*blobs):
    for blob in blobs:
        assert b"CANARY" not in blob
        assert b"tEXt" not in blob and b"Exif" not in blob


def _body(response):
    assert response.status_code == 200
    if getattr(response, "streaming", False):
        return b"".join(response.streaming_content)
    return response.content


def _upload(client, data, name, content_type):
    return client.post(
        f"{BASE}/references",
        {
            "image": SimpleUploadedFile(name, data, content_type=content_type),
            "provider_class": "any",
        },
        format="multipart",
    )


def _post_call(client, capture, mapping, **body):
    with adapters(mapping):
        with capture(execute=True):
            response = client.post(f"{BASE}/calls", body, format="json")
    assert response.status_code == 202, response.content[:300]
    detail = client.get(f"{BASE}/calls/{response.data['call']['id']}")
    assert detail.status_code == 200
    return detail.data


def test_the_phase_7b_story_end_to_end(
    chat_setup,  # noqa: F811 -- the fixture imported above
    owner,
    workspace,
    web_client,
    settings,
    monkeypatch,
    django_capture_on_commit_callbacks,
):
    settings.WORKSHOP_VOICE_ROUTE = True
    voice_route.sync_registration()
    client = web_client(owner)

    # 1. A node voice turn: the fixed reply and one draft, nothing else.
    _, secret = pair_node(owner)
    node = bearer(mint_token(secret))
    live = create_conversation(workspace=workspace, actor=owner, channel="node_voice")
    events = chat_turn(node, live, ASK)
    assert reply_text(events) == voice_route.REPLY
    draft = WorkshopDraft.objects.get()
    assert (draft.source, draft.text, draft.opened_at) == ("node_voice", PREFILL, None)
    assert not ModelUsage.objects.exists()
    assert not WorkshopCall.objects.exists()

    # 2. The owner opens it on the web: opened, still zero rows.
    listed = client.get(f"{BASE}/drafts").data
    assert [row["id"] for row in listed["drafts"]] == [str(draft.pk)]
    opened = client.get(f"{BASE}/drafts/{draft.pk}")
    assert opened.status_code == 200 and opened.data["text"] == PREFILL
    draft.refresh_from_db()
    assert draft.opened_at is not None
    assert not ModelUsage.objects.exists()
    assert not WorkshopCall.objects.exists()

    # From here the gateway answers through mocked adapters only.
    settings.AI_FAKE_PROVIDER = False
    settings.AI_ROUTING_CHAINS = {}
    settings.AI_ROUTING_HINTS = {}
    monkeypatch.setenv(KEY_ENV, "placeholder-key")
    ModelProvider.objects.all().delete()
    cloud("eyes", priority=10, supports_vision=True)

    # 3. The owner sends it: build v1, the draft used.
    sent = _post_call(
        client,
        django_capture_on_commit_callbacks,
        {"eyes": adapter(ok(spec_text(), cost="0.04"))},
        text=PREFILL,
        mode="new",
        draft=str(draft.pk),
    )
    assert (sent["kind"], sent["status"], sent["result_version"]) == ("build", "succeeded", 1)
    assert sent["draft"] == str(draft.pk) and sent["from_image"] is False
    draft.refresh_from_db()
    assert draft.used_at is not None
    assert list(ModelUsage.objects.values_list("purpose", flat=True)) == ["workshop.build"]

    # 4. Two pictures, both stored without their metadata.
    png = png_with_text(PNG_CANARY)
    jpeg = jpeg_with_gps()
    assert PNG_CANARY in png and JPEG_CANARY in jpeg
    png_up = _upload(client, png, "sketch.png", "image/png")
    jpeg_up = _upload(client, jpeg, "photo.jpg", "image/jpeg")
    assert png_up.status_code == 201, png_up.content[:300]
    assert jpeg_up.status_code == 201, jpeg_up.content[:300]
    png_ref = WorkshopReference.objects.get(pk=png_up.data["reference"]["id"])
    jpeg_ref = WorkshopReference.objects.get(pk=jpeg_up.data["reference"]["id"])
    assert (png_ref.content_type, jpeg_ref.content_type) == ("image/png", "image/jpeg")
    served = [_body(client.get(f"{BASE}/references/{ref.pk}/image")) for ref in (png_ref, jpeg_ref)]
    _no_canary(bytes(png_ref.image), bytes(jpeg_ref.image), *served)
    assert served == [bytes(png_ref.image), bytes(jpeg_ref.image)]

    # 5. A build from the PNG: v1 of a second build, one vision row.
    eyes = adapter(ok(spec_text(), cost="0.05"))
    from_image = _post_call(
        client,
        django_capture_on_commit_callbacks,
        {"eyes": eyes},
        text="bu çizimden bir saat yap",
        mode="new",
        reference=str(png_ref.pk),
    )
    assert (from_image["status"], from_image["result_version"]) == ("succeeded", 1)
    assert from_image["from_image"] is True and from_image["reference"] == str(png_ref.pk)
    assert from_image["build"] != sent["build"]
    assert WorkshopBuild.objects.count() == 2
    usage = ModelUsage.objects.get(purpose="workshop.build_from_image")
    assert usage.is_final
    [seen] = usage.context_report["vision"]["images"]
    assert seen["sha256"] == png_ref.sha256 and seen["content_type"] == "image/png"
    assert "base64" not in json.dumps(usage.context_report)
    [picture] = eyes.complete.call_args.kwargs["images"]
    assert picture.data == bytes(png_ref.image)
    _no_canary(picture.data)

    # 6. A studio finish on the picture build: one pending card, no usage.
    settings.AI_FAKE_PROVIDER = True  # the fake image row (no network, no model)
    image_row()
    build_id = from_image["build"]
    status = client.get(f"{BASE}/status").data["finish"]
    assert status["local"] is True
    usage_before = ModelUsage.objects.count()
    requested = client.post(
        f"{BASE}/builds/{build_id}/versions/1/finish",
        {
            "snapshot": SimpleUploadedFile("s.png", snapshot(), content_type="image/png"),
            "style": "studio",
            "note": "ahşap masa",
        },
        format="multipart",
    )
    assert requested.status_code == 201, requested.content[:300]
    assert requested.data["finish"]["state"] == "pending"
    card = ApprovalRequest.objects.get(tool_name="image_generate")
    assert (card.status, card.origin, card.requested_channel) == ("pending", "human", "web")
    assert ModelUsage.objects.count() == usage_before
    assert not ImageJob.objects.exists()

    # 7. The owner approves it on /approvals: the job runs once.
    with django_capture_on_commit_callbacks(execute=True):
        approved = client.post(f"/api/v1/approvals/requests/{card.pk}/approve")
    assert approved.status_code == 200, approved.content[:300]
    job = ImageJob.objects.get()
    assert job.status == "succeeded"
    reference = ImageReference.objects.get()
    assert job.reference_sha256 == reference.sha256
    image = GeneratedImage.objects.get(job=job)
    assert ModelUsage.objects.filter(purpose="image.generate", is_final=True).count() == 1
    [item] = client.get(f"{BASE}/builds/{build_id}/finishes").data["finishes"]
    assert (item["state"], item["image_id"], item["image_trashed"]) == (
        "done",
        str(image.pk),
        False,
    )
    receipt = client.get(f"{BASE}/builds/{build_id}/receipt").data
    [line] = receipt["finishes"]
    assert (line["state"], line["budget"]) == ("done", "image")
    assert [call["from_image"] for call in receipt["calls"]] == [True]
    shown = client.get(f"/api/v1/media/images/{image.pk}")
    assert shown.status_code == 200
    assert shown["Content-Type"] == "image/png"
    assert WorkshopFinish.objects.get().approval_request_id == card.pk
    # Every Workshop call came from an owner-web `POST calls`.
    assert WorkshopCall.objects.count() == 2
    assert all(call.request_id for call in WorkshopCall.objects.all())
