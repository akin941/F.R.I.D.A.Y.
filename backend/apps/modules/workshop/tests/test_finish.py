"""Phase 7b branch 5 (brief D11, ADR-027 decision 6): the studio finish.

`POST builds/<id>/versions/<n>/finish` stores the snapshot as a media
reference and creates exactly one `image_generate` card (origin human,
channel web) whose prompt is Friday's style template plus the owner's note
and never the build's model-written title or labels; one finish in
progress per build; the provider pre-check before anything is stored; every
refusal after the reference was stored rolls the transaction back (zero new
references, finishes and cards); approval (through `approvals.services`)
runs media's job once and `GET finishes` shows the photograph; a rejected
card shows `rejected`; no `ModelUsage` row before approval. Also "from the
media library" (`POST references/from-media`). No network, no model: the
fake image row."""

import json

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile

from ai_core.images import make_png
from ai_core.models import ModelUsage
from approvals.models import ApprovalRequest
from approvals.services import approve_request, reject_request
from apps.modules.workshop import finish, references, services
from apps.modules.workshop.models import WorkshopFinish, WorkshopReference
from apps.modules.workshop.tests.conftest import BASE, new_build
from apps.modules.workshop.tests.finish_helpers import (
    LABEL_CANARY,
    TITLE_CANARY,
    hostile_build,
    image_row,
    request,
    snapshot,
)
from apps.modules.workshop.tests.reference_helpers import PNG_WITH_TEXT
from audit.models import AuditLog
from core.channels import CHANNEL_SYSTEM, CHANNEL_WEB
from core.unattended import UnattendedDenied, unattended_run
from media import image_generate
from media.models import GeneratedImage, ImageReference
from media.tests.conftest import store_image

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def fake_images(settings):
    settings.AI_FAKE_PROVIDER = True
    settings.AI_RETRY_BACKOFF_SECONDS = 0


@pytest.fixture
def row(db):
    return image_row()


@pytest.fixture
def build(owner, workspace):
    return hostile_build(owner, workspace)


def _url(build, number=1):
    return f"{BASE}/builds/{build.pk}/versions/{number}/finish"


def _post(client, build, number=1, data=None, **fields):
    body = {
        "snapshot": SimpleUploadedFile("s.png", data or snapshot(), content_type="image/png"),
        "style": "studio",
        **fields,
    }
    return client.post(_url(build, number), body, format="multipart")


def _counts():
    return (
        ImageReference.all_objects.count(),
        WorkshopFinish.objects.count(),
        ApprovalRequest.objects.count(),
    )


@pytest.fixture
def committed(django_capture_on_commit_callbacks):
    def _committed():
        return django_capture_on_commit_callbacks(execute=True)

    return _committed


# --- the request ---------------------------------------------------------------


def test_finish_stores_a_reference_and_creates_one_human_web_card(
    owner, workspace, row, build, web_client
):
    response = _post(web_client(owner), build, note="Ahşap masa üstünde")
    assert response.status_code == 201, response.content[:300]
    body = response.data["finish"]
    assert (body["state"], body["version"], body["style"]) == ("pending", 1, "studio")
    card = ApprovalRequest.objects.get()
    assert (card.tool_name, card.origin, card.requested_channel) == (
        "image_generate",
        "human",
        "web",
    )
    assert body["approval_request"] == str(card.pk)
    reference = ImageReference.objects.get()
    assert reference.source == "workshop" and reference.created_by == owner
    arguments = card.payload["arguments"]
    assert arguments == {
        "prompt": finish.TEMPLATES["studio"] + " Ahşap masa üstünde",
        "size": "1024x1024",
        "provider_class": "local",
        "reference_image": str(reference.pk),
    }
    assert card.payload["reference_sha256"] == reference.sha256
    # Model-written text never reaches the prompt.
    dumped = json.dumps(card.payload, ensure_ascii=False)
    assert "CANARY" not in dumped and TITLE_CANARY not in dumped and LABEL_CANARY not in dumped
    assert "nötr gri fon" in arguments["prompt"]
    row_ = WorkshopFinish.objects.get()
    assert (row_.build_id, row_.version.number, row_.reference_id) == (
        build.pk,
        1,
        reference.pk,
    )
    assert row_.reference_sha256 == reference.sha256
    audit = AuditLog.objects.get(action="workshop.finish_requested")
    assert audit.metadata["approval_request_id"] == str(card.pk)
    assert audit.metadata["reference_sha256"] == reference.sha256
    assert "Ahşap" not in json.dumps(audit.metadata, ensure_ascii=False)
    assert not ModelUsage.objects.exists()


def test_the_miniature_style_and_no_note(owner, row, build):
    finish_row = request(owner, build, style="miniature", size="512x512", provider_class="local")
    arguments = finish_row.approval_request.payload["arguments"]
    assert arguments["prompt"] == finish.TEMPLATES["miniature"]
    assert arguments["size"] == "512x512"


def test_the_snapshot_is_sanitised(owner, row, build):
    request(owner, build, data=PNG_WITH_TEXT)
    stored = bytes(ImageReference.objects.get().image)
    assert b"tEXt" not in stored


def test_a_second_finish_while_the_first_is_pending_is_refused(owner, row, build, web_client):
    client = web_client(owner)
    assert _post(client, build).status_code == 201
    before = _counts()
    response = _post(client, build)
    assert (response.status_code, response.data["code"]) == (409, "workshop_finish_pending")
    assert _counts() == before


def test_another_build_may_finish_meanwhile(owner, workspace, row, build):
    request(owner, build)
    other = new_build(owner, workspace)
    request(owner, other)
    assert WorkshopFinish.objects.count() == 2


def test_no_reference_capable_row_is_unavailable_and_stores_nothing(owner, build, web_client):
    image_row(reference=False)
    response = _post(web_client(owner), build)
    assert (response.status_code, response.data["code"]) == (409, "workshop_finish_unavailable")
    assert _counts() == (0, 0, 0)
    assert not AuditLog.objects.filter(action="media.reference_stored").exists()


def test_a_cloud_finish_needs_a_row_for_any(owner, row, build):
    # The local row serves `any` as well (every eligible row).
    assert request(owner, build, provider_class="any").provider_class == "any"


# --- refusals after the reference was stored roll back ----------------------------


def _refused(owner, build, code, reason=None):
    before = _counts()
    with pytest.raises(services.WorkshopError) as raised:
        request(owner, build)
    assert raised.value.code == code
    if reason is not None:
        assert raised.value.reason == reason
    assert _counts() == before
    assert not AuditLog.objects.filter(action="workshop.finish_requested").exists()


def test_no_provider_after_a_race_rolls_back(owner, build, monkeypatch):
    image_row(reference=False)
    monkeypatch.setattr(finish, "provider_available", lambda provider_class: True)
    _refused(owner, build, "workshop_finish_unavailable")


def test_storage_full_at_the_card_rolls_back(owner, row, build, monkeypatch):
    def full(workspace):
        raise image_generate.ImageRefused(image_generate.STORAGE_FULL)

    monkeypatch.setattr(image_generate, "_check_capacity", full)
    _refused(owner, build, "invalid", "storage_full")


def test_storage_full_at_the_store_refuses(owner, row, build, settings):
    settings.IMAGE_STORAGE_MAX_MB = 0
    _refused(owner, build, "invalid", "storage_full")


def test_daily_limit_rolls_back(owner, row, build, settings):
    settings.IMAGE_MAX_PER_DAY = 0
    _refused(owner, build, "invalid", "daily_limit")


def test_a_validation_error_rolls_back(owner, row, build, monkeypatch):
    monkeypatch.setattr(finish, "prompt_for", lambda style, note: "x" * 2000)
    _refused(owner, build, "invalid", "card_refused")


def test_an_invalid_snapshot_is_refused(owner, row, build):
    before = _counts()
    with pytest.raises(references.WorkshopReferenceInvalid):
        request(owner, build, data=b"GIF89a" + b"\x00" * 64)
    assert _counts() == before


@pytest.mark.parametrize(
    ("fields", "reason"),
    [
        ({"style": "poster"}, "style"),
        ({"size": "999x999"}, "size"),
        ({"provider_class": "cloud"}, "provider_class"),
        ({"note": "x" * 301}, "note_too_long"),
        ({"note": "gizli​metin"}, "invisible_characters"),
        ({"note": "satır\x07"}, "control_characters"),
    ],
)
def test_field_rules(owner, row, build, web_client, fields, reason):
    response = _post(web_client(owner), build, **fields)
    assert (response.status_code, response.data["reason"]) == (400, reason)
    assert _counts() == (0, 0, 0)


def test_the_note_cap_is_a_setting(owner, row, build, settings):
    settings.WORKSHOP_FINISH_NOTE_MAX_CHARS = 0
    with pytest.raises(services.WorkshopError):
        request(owner, build, note="a")
    assert request(owner, build).pk


def test_unknown_version_and_trashed_build(owner, row, build, web_client):
    client = web_client(owner)
    assert _post(client, build, number=9).status_code == 404
    services.trash_build(build=build, actor=owner, channel=CHANNEL_WEB)
    assert _post(client, build).status_code == 404
    assert _counts() == (0, 0, 0)


def test_unattended_and_non_web_are_refused(owner, row, build):
    with unattended_run("r1", allowed_purposes=frozenset(), on_denied=lambda d: None):
        with pytest.raises((UnattendedDenied, services.WorkshopError)):
            request(owner, build)
    with pytest.raises(services.WorkshopPermissionDenied):
        request(owner, build, channel=CHANNEL_SYSTEM)
    assert _counts() == (0, 0, 0)


def test_a_json_body_is_415(owner, row, build, web_client):
    response = web_client(owner).post(_url(build), {"style": "studio"}, format="json")
    assert response.status_code == 415


def test_an_oversized_snapshot_is_413(owner, row, build, web_client, settings):
    settings.AI_VISION_MAX_BYTES = 64 * 1024
    response = _post(web_client(owner), build, data=b"\x00" * (200 * 1024))
    assert response.status_code == 413
    assert _counts() == (0, 0, 0)


# --- after the card: approval, the job, the list ------------------------------------


def test_approval_runs_the_job_and_finishes_show_the_photograph(
    owner, row, build, web_client, committed
):
    client = web_client(owner)
    assert _post(client, build).status_code == 201
    assert not ModelUsage.objects.exists()  # nothing before approval
    card = ApprovalRequest.objects.get()
    with committed():
        approve_request(approval_request=card, actor=owner, channel=CHANNEL_WEB)
    image = GeneratedImage.objects.get()
    reference = ImageReference.objects.get()
    # The fake row colours its PNG from the reference's sha256: it arrived.
    colour = tuple(bytes.fromhex(reference.sha256)[:3])
    assert bytes(image.image) == make_png(1024, 1024, colour)
    listed = client.get(f"{BASE}/builds/{build.pk}/finishes").data
    [item] = listed["finishes"]
    assert (item["state"], item["image_id"]) == ("done", str(image.pk))
    assert listed["options"]["local"] is True
    usage = ModelUsage.objects.get(purpose="image.generate", is_final=True)
    assert usage.context_report["reference_image"]["sha256"] == reference.sha256
    # A finished finish no longer blocks the next one.
    assert _post(client, build).status_code == 201
    receipt = client.get(f"{BASE}/builds/{build.pk}/receipt").data
    assert [line["state"] for line in receipt["finishes"]] == ["done", "pending"]
    assert {line["budget"] for line in receipt["finishes"]} == {"image"}


def test_an_approved_but_running_job_still_blocks(owner, row, build, monkeypatch):
    finish_row = request(owner, build)
    running = {"status": "running", "cost": "0"}
    monkeypatch.setattr(image_generate, "describe_execution", lambda card: running)
    monkeypatch.setattr(
        image_generate,
        "describe_executions",
        lambda cards: {card.pk: running for card in cards},
    )
    ApprovalRequest.objects.filter(pk=finish_row.approval_request_id).update(status="approved")
    assert finish.live_state(WorkshopFinish.objects.get())[0] == "running"
    with pytest.raises(finish.WorkshopFinishPending):
        request(owner, build)


def _approve(owner, committed):
    card = ApprovalRequest.objects.order_by("-created_at").first()
    with committed():
        approve_request(approval_request=card, actor=owner, channel=CHANNEL_WEB)
    return card


def test_a_succeeded_job_whose_image_was_purged_is_image_gone(
    owner, row, build, web_client, committed
):
    client = web_client(owner)
    assert _post(client, build).status_code == 201
    _approve(owner, committed)
    image = GeneratedImage.objects.get()
    GeneratedImage.all_objects.filter(pk=image.pk).delete()  # media's purge
    [item] = client.get(f"{BASE}/builds/{build.pk}/finishes").data["finishes"]
    assert item["state"] == finish.IMAGE_GONE != finish.FAILED
    assert item["image_id"] is None and item["outcome"] == ""
    receipt = client.get(f"{BASE}/builds/{build.pk}/receipt").data
    [line] = receipt["finishes"]
    assert line["state"] == "image_gone"
    # Its cost stays on the receipt; it never blocks the next finish.
    assert receipt["finishes_total_usd"] == line["cost"]
    assert _post(client, build).status_code == 201


def test_an_approved_card_with_no_job_goes_stale_after_the_bound(owner, row, build, settings):
    from datetime import timedelta

    from django.utils import timezone

    settings.WORKSHOP_CALL_TIMEOUT_S = 300
    first = request(owner, build)
    card_id = first.approval_request_id
    # Approved, no job (a crash between the decision and the job): blocks.
    ApprovalRequest.objects.filter(pk=card_id).update(
        status="approved", decided_at=timezone.now() - timedelta(seconds=60)
    )
    assert finish.live_state(WorkshopFinish.objects.get())[0] == finish.APPROVED
    with pytest.raises(finish.WorkshopFinishPending):
        request(owner, build)
    # Past the bound: stale, not in progress, a new finish may start.
    ApprovalRequest.objects.filter(pk=card_id).update(
        decided_at=timezone.now() - timedelta(seconds=301)
    )
    assert finish.live_state(WorkshopFinish.objects.get())[0] == finish.STALE
    assert finish.STALE not in finish.IN_PROGRESS
    assert request(owner, build).pk != first.pk


def test_the_list_and_receipt_read_jobs_in_constant_queries(
    owner, row, build, web_client, committed
):
    from django.db import connection
    from django.test.utils import CaptureQueriesContext

    client = web_client(owner)

    def finish_and_approve():
        assert _post(client, build).status_code == 201
        _approve(owner, committed)

    def queries(call):
        with CaptureQueriesContext(connection) as captured:
            call()
        return len(captured.captured_queries)

    finish_and_approve()
    one = (
        queries(lambda: finish.receipt_lines(build)),
        queries(lambda: finish._in_progress(build)),
        queries(lambda: client.get(f"{BASE}/builds/{build.pk}/finishes")),
    )
    for _ in range(4):
        finish_and_approve()
    assert WorkshopFinish.objects.count() == 5
    five = (
        queries(lambda: finish.receipt_lines(build)),
        queries(lambda: finish._in_progress(build)),
        queries(lambda: client.get(f"{BASE}/builds/{build.pk}/finishes")),
    )
    assert five == one, (one, five)
    assert five[0] <= 3 and five[1] <= 3


def test_a_rejected_card_shows_rejected(owner, row, build, web_client):
    request(owner, build)
    card = ApprovalRequest.objects.get()
    reject_request(approval_request=card, actor=owner, channel=CHANNEL_WEB)
    [item] = web_client(owner).get(f"{BASE}/builds/{build.pk}/finishes").data["finishes"]
    assert item["state"] == "rejected" and item["image_id"] is None
    assert not ModelUsage.objects.exists()
    # A decided card does not block a new finish.
    assert request(owner, build).pk


def test_status_reports_finish_availability(owner, row, web_client):
    body = web_client(owner).get(f"{BASE}/status").data["finish"]
    assert (body["local"], body["any"]) == (True, True)
    assert body["styles"] == ["studio", "miniature"]
    assert body["note_max_chars"] == 300 and body["background"] == "#8a8f98"


def test_status_without_a_reference_row(owner, web_client):
    image_row(reference=False)
    body = web_client(owner).get(f"{BASE}/status").data["finish"]
    assert (body["local"], body["any"]) == (False, False)


def test_finishes_go_with_the_build_purge(owner, row, build):
    request(owner, build)
    services.trash_build(build=build, actor=owner, channel=CHANNEL_WEB)
    from django.db import transaction

    with transaction.atomic():
        services._purge(type(build).all_objects.get(pk=build.pk))
    assert not WorkshopFinish.objects.exists()
    # The media reference stays media's (its own retention).
    assert ImageReference.objects.count() == 1


# --- from the media library ------------------------------------------------------------

FROM_MEDIA = f"{BASE}/references/from-media"


def _text_png():
    """A 512 x 512 generated-image-sized PNG with a `tEXt` chunk."""
    from apps.modules.workshop.tests.reference_helpers import png_chunk

    base = make_png(512, 512, (1, 2, 3))
    return base[:-12] + png_chunk(b"tEXt", b"Comment\x00CANARY") + base[-12:]


TEXT_PNG = _text_png()


def test_from_media_copies_the_owner_image(owner, workspace, web_client):
    image = store_image(workspace, owner, png=TEXT_PNG)
    response = web_client(owner).post(FROM_MEDIA, {"image_id": str(image.pk)}, format="json")
    assert response.status_code == 201, response.content[:300]
    body = response.data["reference"]
    assert (body["source"], body["provider_class"]) == ("media", "local")
    reference = WorkshopReference.objects.get()
    assert b"tEXt" not in bytes(reference.image)
    audit = AuditLog.objects.get(action="workshop.reference_added")
    assert audit.metadata["media_image_id"] == str(image.pk)
    assert audit.metadata["source"] == "media"
    # The media row is untouched.
    image.refresh_from_db()
    assert bytes(image.image) == TEXT_PNG and image.deleted_at is None


def test_from_media_cloud_class(owner, workspace, web_client):
    image = store_image(workspace, owner)
    response = web_client(owner).post(
        FROM_MEDIA, {"image_id": str(image.pk), "provider_class": "any"}, format="json"
    )
    assert response.data["reference"]["provider_class"] == "any"


def _webp(width=512, height=512):
    import struct

    body = bytes([0, 0, 0, 0]) + (width - 1).to_bytes(3, "little")
    body += (height - 1).to_bytes(3, "little")
    chunk = b"VP8X" + struct.pack("<I", len(body)) + body
    payload = b"WEBP" + chunk + b"\x00" * 10
    return b"RIFF" + struct.pack("<I", len(payload)) + payload


def test_from_media_refuses_webp(owner, workspace, web_client):
    image = store_image(workspace, owner, png=_webp())
    response = web_client(owner).post(FROM_MEDIA, {"image_id": str(image.pk)}, format="json")
    assert (response.status_code, response.data["code"], response.data["reason"]) == (
        400,
        "workshop_reference_invalid",
        "unknown_type",
    )
    assert not WorkshopReference.all_objects.exists()


def test_from_media_another_owners_or_trashed_image_is_404(
    owner, workspace, member, member_workspace, web_client
):
    theirs = store_image(member_workspace, member)
    trashed = store_image(workspace, owner, deleted=True)
    client = web_client(owner)
    for image_id in (str(theirs.pk), str(trashed.pk), "not-a-uuid"):
        response = client.post(FROM_MEDIA, {"image_id": image_id}, format="json")
        assert response.status_code == 404
    assert not WorkshopReference.all_objects.exists()


def test_from_media_counts_toward_the_caps(owner, workspace, web_client, settings):
    settings.WORKSHOP_REFERENCES_PER_DAY = 1
    image = store_image(workspace, owner)
    client = web_client(owner)
    assert client.post(FROM_MEDIA, {"image_id": str(image.pk)}, format="json").status_code == 201
    response = client.post(FROM_MEDIA, {"image_id": str(image.pk)}, format="json")
    assert response.data["code"] == "workshop_reference_daily_cap"


def test_from_media_bad_body(owner, web_client):
    client = web_client(owner)
    assert client.post(FROM_MEDIA, {}, format="json").status_code == 400
    response = client.post(FROM_MEDIA, {"image_id": "x", "provider_class": "cloud"}, format="json")
    assert response.status_code == 400


def test_from_media_service_is_unattended_denied(owner, workspace):
    image = store_image(workspace, owner)
    with unattended_run("r1", allowed_purposes=frozenset(), on_denied=lambda d: None):
        with pytest.raises((UnattendedDenied, services.WorkshopError)):
            references.add_from_media(
                actor=owner, workspace=workspace, channel=CHANNEL_WEB, image_id=image.pk
            )
    assert not WorkshopReference.all_objects.exists()
