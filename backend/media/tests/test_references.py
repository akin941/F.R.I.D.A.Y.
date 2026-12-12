"""Phase 7b branch 4 (brief D10, ADR-027 decision 6): media reference
images -- `store_reference` (owner, personal, sanitised, storage cap),
`read_owned_image`, the `image_generate` card carrying `reference_image`
(bound by id and sha256, shown on the card, run once with the picture
reaching the fake adapter), the refusals (`reference_unavailable`,
`reference_not_allowed`, `no_provider`, `snapshot_changed`), a card made
before the upgrade, retention and purge of a used reference, and the
reference route's permission matrix. No network, no model: the fake image
row."""

import hashlib
import json
import struct
import uuid
import zlib
from datetime import timedelta

import pytest
from django.utils import timezone

from ai_core.images import make_png
from ai_core.models import ModelUsage
from approvals.models import ApprovalRequest
from approvals.services import InvalidTransition
from audit.models import AuditLog
from core.channels import CHANNEL_SYSTEM, CHANNEL_WEB
from core.unattended import UnattendedDenied, unattended_run
from media import image_generate, services
from media.models import GeneratedImage, ImageJob, ImageReference
from media.tasks import retention
from media.tests.conftest import (
    BASE,
    MATRIX,
    PROMPT,
    REQUESTS,
    approve,
    arguments,
    card,
    store_image,
)
from tools import registry

pytestmark = pytest.mark.django_db

Origin = ApprovalRequest.Origin
GPS_CANARY = b"CANARY-GPS 41.0082N 28.9784E"


def _chunk(kind, body):
    return (
        struct.pack(">I", len(body))
        + kind
        + body
        + struct.pack(">I", zlib.crc32(kind + body) & 0xFFFFFFFF)
    )


def png_with_text(width=64, height=48, rgb=(10, 20, 30)):
    """A valid PNG carrying a `tEXt` chunk right after `IHDR` (metadata the
    sanitiser must drop)."""
    data = make_png(width, height, rgb)
    ihdr_end = 8 + 25
    return data[:ihdr_end] + _chunk(b"tEXt", b"Comment\x00" + GPS_CANARY) + data[ihdr_end:]


@pytest.fixture(autouse=True)
def reference_capable(fake_image_provider):
    fake_image_provider.supports_image_reference = True
    fake_image_provider.save(update_fields=["supports_image_reference"])
    return fake_image_provider


@pytest.fixture
def reference(owner, workspace):
    return services.store_reference(
        workspace=workspace, actor=owner, data=png_with_text(), source="workshop"
    )


def ref_args(reference_id, **extra):
    return {**arguments(), "reference_image": str(reference_id), **extra}


def _no_leak():
    for row in AuditLog.objects.all():
        dumped = json.dumps(row.metadata, default=str, ensure_ascii=False)
        assert "CANARY" not in dumped
    for row in ModelUsage.objects.all():
        assert "CANARY" not in json.dumps(row.context_report, default=str, ensure_ascii=False)


# --- store_reference ---


def test_store_reference_sanitises_and_audits_without_bytes(owner, workspace, reference):
    data = bytes(reference.image)
    assert GPS_CANARY not in data and b"tEXt" not in data
    assert (reference.content_type, reference.width, reference.height) == ("image/png", 64, 48)
    assert reference.size == len(data)
    assert reference.sha256 == hashlib.sha256(data).hexdigest()
    assert reference.source == "workshop" and reference.created_by == owner
    assert services.storage_used(workspace) == reference.size
    audit = AuditLog.objects.get(action="media.reference_stored")
    assert audit.metadata["sha256"] == reference.sha256
    assert audit.metadata["bytes"] == reference.size
    _no_leak()


def test_store_reference_is_owner_and_personal_only(owner, member, member_workspace, firm):
    for workspace, actor in ((member_workspace, owner), (firm, owner), (None, owner)):
        with pytest.raises(services.MediaPermissionDenied):
            services.store_reference(
                workspace=workspace, actor=actor, data=make_png(64, 64), source="workshop"
            )
    with pytest.raises(services.MediaServiceError):
        services.store_reference(
            workspace=member_workspace, actor=member, data=make_png(64, 64), source="upload"
        )
    assert not ImageReference.all_objects.exists()


@pytest.mark.parametrize(
    ("data", "reason"),
    [
        (b"GIF89a" + b"\x00" * 40, "unknown_type"),
        (b"RIFF\x00\x00\x00\x00WEBPVP8 ", "unknown_type"),
        (make_png(64, 64) + b"PK\x03\x04trailing", "malformed"),
        (make_png(8, 8), "dimensions"),
        (b"", "empty"),
    ],
)
def test_store_reference_refuses_what_the_grammar_does_not_keep(owner, workspace, data, reason):
    with pytest.raises(services.MediaReferenceInvalid) as excinfo:
        services.store_reference(workspace=workspace, actor=owner, data=data, source="workshop")
    assert excinfo.value.reason == reason
    assert not ImageReference.all_objects.exists()


def test_store_reference_counts_toward_the_storage_cap(owner, workspace, settings):
    store_image(workspace, owner, png=make_png(512, 512, (9, 9, 9)))
    used = services.storage_used(workspace)
    settings.IMAGE_STORAGE_MAX_MB = 0
    with pytest.raises(services.MediaStorageFull) as excinfo:
        services.store_reference(
            workspace=workspace, actor=owner, data=make_png(64, 64), source="workshop"
        )
    assert excinfo.value.reason == "storage_full"
    assert not ImageReference.all_objects.exists()
    assert GeneratedImage.all_objects.count() == 1  # nothing deleted to make room
    assert services.storage_used(workspace) == used


def test_store_reference_never_runs_unattended(owner, workspace):
    with pytest.raises(UnattendedDenied):
        with unattended_run("run-1", allowed_purposes=frozenset(), on_denied=lambda _d: None):
            services.store_reference(
                workspace=workspace, actor=owner, data=make_png(64, 64), source="workshop"
            )
    assert not ImageReference.all_objects.exists()


# --- read_owned_image ---


def test_read_owned_image_returns_only_the_owners_live_personal_image(
    owner, workspace, member, member_workspace, firm
):
    mine = store_image(workspace, owner)
    data, info = services.read_owned_image(actor=owner, workspace=workspace, image_id=mine.pk)
    assert data == bytes(mine.image)
    assert (info.content_type, info.width, info.height) == ("image/png", 512, 512)
    assert services.read_owned_image(actor=owner, workspace=workspace, image_id=str(mine.pk))

    theirs = store_image(member_workspace, member)
    trashed = store_image(workspace, owner, deleted=True)
    company = store_image(firm, owner)
    for actor, ws, image_id in (
        (owner, member_workspace, theirs.pk),  # another owner's
        (owner, workspace, theirs.pk),  # another workspace's id
        (member, member_workspace, mine.pk),
        (owner, workspace, trashed.pk),  # trashed
        (owner, firm, company.pk),  # a company workspace's
        (owner, workspace, "not-a-uuid"),
        (None, workspace, mine.pk),
    ):
        assert services.read_owned_image(actor=actor, workspace=ws, image_id=image_id) is None
    assert not AuditLog.objects.filter(action__startswith="media.").exists()  # read-only


def test_read_owned_image_refuses_bytes_that_no_longer_pass(owner, workspace):
    broken = store_image(workspace, owner)
    GeneratedImage.all_objects.filter(pk=broken.pk).update(image=b"<html>x</html>")
    assert services.read_owned_image(actor=owner, workspace=workspace, image_id=broken.pk) is None


# --- the card ---


def test_the_draft_serializer_never_offers_a_reference():
    assert set(image_generate.ImageDraftArgs().fields) == {"prompt", "size"}
    spec = registry.get_tool("image_generate")
    assert spec.draft_arguments.argument_serializer is image_generate.ImageDraftArgs


def test_clean_arguments_omits_an_absent_reference():
    clean = image_generate.clean_arguments({"arguments": arguments()})
    assert "reference_image" not in clean
    upper = "AAAAAAAA-BBBB-4CCC-8DDD-EEEEEEEEEEEE"
    clean = image_generate.clean_arguments({"arguments": ref_args(upper)})
    assert clean["reference_image"] == upper.lower()
    for bad in ("x", 5, None, ""):
        with pytest.raises(registry.ToolValidationError):
            image_generate.clean_arguments({"arguments": {**arguments(), "reference_image": bad}})


def test_a_reference_card_shows_the_picture_and_runs_once_with_it(
    owner, workspace, reference, committed
):
    request = card(workspace, owner, args=ref_args(reference.pk))
    assert request.payload["arguments"]["reference_image"] == str(reference.pk)
    assert request.payload["reference_sha256"] == reference.sha256
    assert request.payload["arguments_sha256"] == image_generate.arguments_sha256(
        request.payload["arguments"]
    )
    summary = registry.get_tool("image_generate").describe_request(request)
    assert summary["reference_image_id"] == str(reference.pk)
    assert summary["reference_image"] == {
        "id": str(reference.pk),
        "available": True,
        "content_type": "image/png",
        "width": 64,
        "height": 48,
        "size": reference.size,
    }
    assert summary["candidates"] == ["fake-image-local"]
    assert not ModelUsage.objects.exists()  # nothing before approval

    job = approve(request, owner, committed)
    job.refresh_from_db()
    assert (job.status, job.outcome) == ("succeeded", "done")
    assert job.reference_id == reference.pk and job.reference_sha256 == reference.sha256
    image = GeneratedImage.objects.get(job=job)
    # The fake row colours its PNG from the reference's sha256: it arrived.
    colour = tuple(bytes.fromhex(reference.sha256)[:3])
    assert bytes(image.image) == make_png(512, 512, colour)
    usage = ModelUsage.objects.get(purpose="image.generate", is_final=True)
    assert usage.context_report["reference_image"]["sha256"] == reference.sha256
    assert usage.context_report["personal_data"] is True
    for action in ("media.image_requested", "media.image_generated"):
        assert AuditLog.objects.get(action=action).metadata["reference_sha256"] == (
            reference.sha256
        )
    # At most once: a second run is a no-op.
    assert image_generate.run(str(job.pk)) is None
    assert GeneratedImage.objects.count() == 1
    _no_leak()


def test_a_card_without_a_reference_records_an_empty_reference_sha(owner, workspace, committed):
    job = approve(card(workspace, owner), owner, committed)
    job.refresh_from_db()
    assert job.status == "succeeded" and job.reference is None and job.reference_sha256 == ""
    assert "reference_image" not in ModelUsage.objects.get(is_final=True).context_report
    assert AuditLog.objects.get(action="media.image_generated").metadata["reference_sha256"] == ""


def test_a_missing_trashed_or_foreign_reference_is_unavailable(
    owner, workspace, member, member_workspace, reference
):
    theirs = services.store_reference(
        workspace=member_workspace, actor=member, data=make_png(64, 64), source="workshop"
    )
    trashed = services.store_reference(
        workspace=workspace, actor=owner, data=make_png(64, 64, (1, 1, 1)), source="workshop"
    )
    ImageReference.objects.filter(pk=trashed.pk).update(deleted_at=timezone.now())
    for reference_id in (theirs.pk, trashed.pk, "11111111-1111-4111-8111-111111111111"):
        with pytest.raises(InvalidTransition, match="reference_unavailable"):
            card(workspace, owner, args=ref_args(reference_id))
    assert not ApprovalRequest.objects.exists()


def test_no_reference_capable_row_refuses_before_a_card(
    owner, workspace, reference, reference_capable
):
    reference_capable.supports_image_reference = False
    reference_capable.save(update_fields=["supports_image_reference"])
    with pytest.raises(InvalidTransition, match="no_provider"):
        card(workspace, owner, args=ref_args(reference.pk))
    assert not ApprovalRequest.objects.exists()
    # A card without a reference still has its (text-only) row.
    assert card(workspace, owner).status == "pending"


def test_a_flow_card_naming_a_reference_is_not_allowed(owner, workspace, reference):
    denials = []
    with unattended_run(
        "run-1",
        allowed_purposes=frozenset({"image.generate"}),
        on_denied=denials.append,
        allowed_effects=frozenset({("approval_request", "image_generate")}),
    ):
        with pytest.raises(InvalidTransition, match="reference_not_allowed"):
            card(
                workspace,
                owner,
                args=ref_args(reference.pk),
                origin=Origin.FLOW,
                channel=CHANNEL_SYSTEM,
            )
        # The same flow may still propose a card without one.
        assert card(workspace, owner, origin=Origin.FLOW, channel=CHANNEL_SYSTEM)
    assert ApprovalRequest.objects.count() == 1


def test_prepare_payload_refuses_a_reference_inside_an_unattended_context(
    owner, workspace, reference
):
    payload = {"arguments": ref_args(reference.pk)}
    precheck = image_generate.precheck_request(workspace, owner, payload)
    with unattended_run(
        "run-1",
        allowed_purposes=frozenset(),
        on_denied=lambda _d: None,
        allowed_effects=frozenset({("approval_request", "image_generate")}),
    ):
        with pytest.raises(image_generate.ImageRefused) as excinfo:
            image_generate.prepare_payload(workspace, payload, precheck=precheck)
    assert excinfo.value.code == "reference_not_allowed"


@pytest.mark.parametrize("change", ["trashed", "purged", "sha256", "bytes", "orphan_sha"])
def test_a_changed_reference_ends_the_job_snapshot_changed(
    owner, workspace, reference, committed, change
):
    request = card(workspace, owner, args=ref_args(reference.pk))
    rows = ImageReference.all_objects.filter(pk=reference.pk)
    if change == "trashed":
        rows.update(deleted_at=timezone.now())
    elif change == "purged":
        rows.delete()
    elif change == "sha256":
        rows.update(sha256="0" * 64)
    elif change == "bytes":
        rows.update(image=make_png(64, 48, (200, 0, 0)))
    else:  # a reference sha256 on a card that names no reference
        payload = dict(request.payload)
        payload["arguments"] = arguments(provider_class="local")
        payload["arguments_sha256"] = image_generate.arguments_sha256(payload["arguments"])
        ApprovalRequest.objects.filter(pk=request.pk).update(payload=payload)
        request.refresh_from_db()
    job = approve(request, owner, committed)
    job.refresh_from_db()
    assert (job.status, job.outcome) == ("failed", "snapshot_changed")
    assert not GeneratedImage.objects.exists()
    assert not ModelUsage.objects.exists()


def test_a_card_made_before_the_upgrade_still_approves_and_runs(owner, workspace, committed):
    """A pending card exactly as the pre-branch-4 code stored it (no
    `reference_image` key, no `reference_sha256`)."""
    args = {"prompt": PROMPT, "size": "512x512", "provider_class": "local"}
    request = ApprovalRequest.objects.create(
        workspace=workspace,
        tool_name="image_generate",
        payload={
            "tool": "image_generate",
            "arguments": args,
            "arguments_sha256": image_generate.sha256_text(
                json.dumps(args, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
            ),
            "prompt_sha256": image_generate.sha256_text(PROMPT),
        },
        requested_by=owner,
        origin=Origin.HUMAN,
        requested_channel=CHANNEL_WEB,
    )
    assert image_generate.snapshot_refusal(request.payload, workspace) is None
    summary = registry.get_tool("image_generate").describe_request(request)
    assert summary["reference_image_id"] is None and summary["reference_image"] is None
    job = approve(request, owner, committed)
    job.refresh_from_db()
    assert (job.status, job.outcome) == ("succeeded", "done")
    assert GeneratedImage.objects.filter(job=job).count() == 1


def test_the_card_says_when_its_reference_is_gone(owner, workspace, reference):
    request = card(workspace, owner, args=ref_args(reference.pk))
    ImageReference.objects.filter(pk=reference.pk).update(deleted_at=timezone.now())
    summary = registry.get_tool("image_generate").describe_request(request)
    assert summary["reference_image"]["available"] is False
    assert summary["reference_image"]["width"] is None


def test_the_web_form_path_creates_a_reference_card_over_http(
    owner, workspace, reference, web_client
):
    response = web_client(owner).post(
        REQUESTS,
        {
            "workspace": str(workspace.pk),
            "tool_name": "image_generate",
            "payload": {"arguments": ref_args(reference.pk)},
        },
        format="json",
    )
    assert response.status_code == 201, response.content[:300]
    request = ApprovalRequest.objects.get()
    assert request.payload["reference_sha256"] == reference.sha256
    summary = response.data["display_summary"]
    assert summary["reference_image_id"] == str(reference.pk)


# --- retention and purge ---


def _age(reference, days):
    ImageReference.all_objects.filter(pk=reference.pk).update(
        created_at=timezone.now() - timedelta(days=days)
    )


def test_an_unused_reference_expires_to_the_trash_and_is_purged(owner, workspace, reference):
    young = services.store_reference(
        workspace=workspace, actor=owner, data=make_png(64, 64, (5, 5, 5)), source="workshop"
    )
    _age(reference, 31)
    result = retention()
    assert (result["references_expired"], result["references_purged"]) == (1, 0)
    reference.refresh_from_db()
    assert reference.deleted_at is not None
    assert ImageReference.objects.filter(pk=young.pk).exists()
    assert AuditLog.objects.filter(action="media.reference_expired").count() == 1
    ImageReference.all_objects.filter(pk=reference.pk).update(
        deleted_at=timezone.now() - timedelta(days=31)
    )
    result = retention()
    assert (result["references_expired"], result["references_purged"]) == (0, 1)
    assert not ImageReference.all_objects.filter(pk=reference.pk).exists()
    purged = AuditLog.objects.get(action="media.reference_purged")
    assert purged.metadata["reason"] == "retention"
    assert purged.metadata["sha256"] == reference.sha256
    _no_leak()


def test_a_used_reference_is_purged_while_its_job_and_image_survive(
    owner, workspace, reference, committed
):
    job = approve(card(workspace, owner, args=ref_args(reference.pk)), owner, committed)
    job.refresh_from_db()
    assert job.status == "succeeded"
    image = GeneratedImage.objects.get(job=job)
    _age(reference, 31)
    assert retention()["references_expired"] == 1
    ImageReference.all_objects.filter(pk=reference.pk).update(
        deleted_at=timezone.now() - timedelta(days=31)
    )
    assert retention()["references_purged"] == 1
    assert not ImageReference.all_objects.exists()
    job.refresh_from_db()
    assert job.reference is None and job.reference_sha256 == reference.sha256
    assert GeneratedImage.objects.filter(pk=image.pk).exists()
    assert ImageJob.objects.filter(pk=job.pk).exists()
    # The decided card's execution still describes the image.
    execution = registry.get_tool("image_generate").describe_execution(job.approval_request)
    assert execution["image_id"] == str(image.pk)


def test_a_reference_a_pending_card_or_unfinished_job_needs_is_kept(
    owner, workspace, reference, committed, monkeypatch
):
    card(workspace, owner, args=ref_args(reference.pk))
    other = services.store_reference(
        workspace=workspace, actor=owner, data=make_png(64, 64, (7, 7, 7)), source="workshop"
    )
    import dataclasses

    spec = registry.get_tool("image_generate")
    monkeypatch.setitem(
        registry._REGISTRY, "image_generate", dataclasses.replace(spec, dispatch=lambda _id: None)
    )
    job = approve(card(workspace, owner, args=ref_args(other.pk)), owner, committed)
    job.refresh_from_db()
    assert job.status == "pending" and job.reference_id == other.pk
    _age(reference, 60)
    _age(other, 60)
    assert retention()["references_expired"] == 0
    assert ImageReference.objects.count() == 2


def test_a_card_named_after_the_batch_snapshot_keeps_the_reference(
    owner, workspace, reference, monkeypatch
):
    """The window between the batch's in-use snapshot and the per-row
    transaction: a card naming the reference in between keeps it live."""
    _age(reference, 31)
    real = services._references_in_use
    calls = []

    def snapshot_then_card(reference_id=None):
        calls.append(reference_id)
        if reference_id is None:
            in_use = real()
            card(workspace, owner, args=ref_args(reference.pk))  # lands after the snapshot
            return in_use
        return real(reference_id)

    monkeypatch.setattr(services, "_references_in_use", snapshot_then_card)
    assert services.expire_references() == 0
    assert calls == [None, reference.pk]
    reference.refresh_from_db()
    assert reference.deleted_at is None
    assert not AuditLog.objects.filter(action="media.reference_expired").exists()


def test_the_per_row_check_still_expires_an_unused_reference(owner, workspace, reference):
    _age(reference, 31)
    assert services._references_in_use(reference.pk) == set()
    assert services.expire_references() == 1


# --- the reference route ---


@pytest.mark.parametrize(("principal", "expected"), MATRIX)
def test_reference_route_role_matrix(principals, reference, principal, expected):
    response = principals(principal).get(f"{BASE}/references/{reference.pk}")
    assert response.status_code == expected
    if expected == 200:
        assert response.content == bytes(reference.image)


def test_the_bff_accept_header_is_served(owner, reference, web_client):
    """The BFF asks with `Accept: image/png, image/jpeg` (no JSON): the bytes
    come back, and an error is still JSON (never a 406)."""
    client = web_client(owner)
    accept = "image/png, image/jpeg"
    response = client.get(f"{BASE}/references/{reference.pk}", HTTP_ACCEPT=accept)
    assert response.status_code == 200 and response["Content-Type"] == "image/png"
    missing = client.get(f"{BASE}/references/{uuid.uuid4()}", HTTP_ACCEPT=accept)
    assert missing.status_code == 404
    assert missing["Content-Type"].startswith("application/json")


def test_reference_route_headers_and_scope(
    owner, workspace, member, member_workspace, firm, reference, web_client
):
    client = web_client(owner)
    response = client.get(f"{BASE}/references/{reference.pk}")
    assert response.status_code == 200
    assert response["Content-Type"] == "image/png"
    assert response["X-Content-Type-Options"] == "nosniff"
    assert response["Content-Security-Policy"] == "default-src 'none'; sandbox"
    assert response["Cache-Control"] == "private, no-store"
    assert response["Content-Disposition"] == 'inline; filename="reference.png"'
    theirs = services.store_reference(
        workspace=member_workspace, actor=member, data=make_png(64, 64), source="workshop"
    )
    assert client.get(f"{BASE}/references/{theirs.pk}").status_code == 404
    assert web_client(member).get(f"{BASE}/references/{reference.pk}").status_code == 403
    company = ImageReference.objects.create(
        workspace=firm,
        created_by=owner,
        image=bytes(reference.image),
        content_type="image/png",
        width=64,
        height=48,
        size=reference.size,
        sha256=reference.sha256,
        source="workshop",
    )
    response = client.get(f"{BASE}/references/{company.pk}")
    assert response.status_code == 403 and response.data["reason"] == "personal_only"
    ImageReference.objects.filter(pk=reference.pk).update(deleted_at=timezone.now())
    assert client.get(f"{BASE}/references/{reference.pk}").status_code == 404
    assert client.delete(f"{BASE}/references/{company.pk}").status_code == 405


def test_reference_route_refuses_bytes_that_no_longer_pass(owner, reference, web_client):
    ImageReference.objects.filter(pk=reference.pk).update(image=png_with_text())
    assert web_client(owner).get(f"{BASE}/references/{reference.pk}").status_code == 404
