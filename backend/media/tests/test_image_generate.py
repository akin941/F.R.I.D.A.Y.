"""Phase 19 D7: the gated `image_generate` tool -- the card, refusals, who
proposes and decides, the run-once job through the gateway (the fake image
row: a deterministic PNG, no network), storage, the budget and count caps,
audit without the prompt, the recovery sweep and the HTTP create/decide
matrix."""

import json
from datetime import timedelta
from decimal import Decimal
from unittest import mock

import pytest
from django.utils import timezone

from accounts.services import register_user
from ai_core import images
from ai_core.adapters.base import ImageAdapterResult
from ai_core.models import AIBudget, ModelProvider, ModelUsage
from approvals.models import ApprovalRequest
from approvals.services import (
    ApprovalPermissionDenied,
    InvalidTransition,
    approve_request,
    reject_request,
)
from audit.models import AuditLog
from core.channels import CHANNEL_CLI, CHANNEL_SYSTEM, CHANNEL_WEB
from core.unattended import UnattendedDenied, unattended_run
from media import image_generate, services
from media.models import GeneratedImage, ImageJob
from media.tasks import recover_image_jobs, run_image_job
from media.tests.conftest import PASSWORD, PROMPT, REQUESTS, approve, arguments, card, store_image
from tools import registry
from workspaces.models import WorkspaceMember

pytestmark = pytest.mark.django_db

Origin = ApprovalRequest.Origin


def _no_prompt_leak():
    for row in AuditLog.objects.all():
        dumped = json.dumps(row.metadata, default=str, ensure_ascii=False)
        assert "CANARY" not in dumped
    for row in ModelUsage.objects.all():
        assert "CANARY" not in json.dumps(row.context_report, default=str, ensure_ascii=False)


@pytest.fixture
def no_dispatch(monkeypatch):
    import dataclasses

    spec = registry.get_tool("image_generate")
    monkeypatch.setitem(
        registry._REGISTRY, "image_generate", dataclasses.replace(spec, dispatch=lambda _id: None)
    )


def cloud_image_row(**extra):
    fields = {
        "provider_type": ModelProvider.ProviderType.OPENAI_COMPATIBLE,
        "capability": ModelProvider.Capability.IMAGE,
        "model_id": "cloud-image",
        "api_key_env_var": "OPENROUTER_API_KEY",
        "base_url": "https://openrouter.ai/api/v1",
        "locality": ModelProvider.Locality.CLOUD,
        "ceiling_price_per_image": Decimal("0.2"),
        "priority": 50,
    }
    fields.update(extra)
    return ModelProvider.objects.create(name="openrouter-image", **fields)


# --- registration ---


def test_a_proposable_gated_tool_for_people_and_flows_only():
    spec = registry.get_tool("image_generate")
    assert spec.gated and spec.user_invocable and spec.proposable
    assert "image_generate" in registry.list_tool_names()
    assert registry.get_read_tool("image_generate") is None  # no delegate reaches it
    assert spec.draft_arguments.argument_serializer is image_generate.ImageDraftArgs
    assert set(image_generate.ImageDraftArgs().fields) == {"prompt", "size"}  # chat: local only
    assert spec.draft_arguments.data_class == "personal"
    assert spec.destination_fields is None
    assert spec.request_origins == frozenset({"human", "flow"})
    assert spec.request_channels == frozenset({"web", "system"})
    assert not spec.records_work_log


# --- the card ---


def test_the_card_shows_the_exact_prompt_size_class_estimate_and_budget(owner, workspace):
    request = card(workspace, owner)
    assert request.payload["arguments"] == {
        "prompt": PROMPT,
        "size": "512x512",
        "provider_class": "local",
    }
    summary = registry.get_tool("image_generate").describe_request(request)
    assert summary["prompt"] == PROMPT and summary["size"] == "512x512"
    assert summary["provider_class"] == "local"
    assert summary["candidates"] == ["fake-image-local"]
    assert summary["estimated_cost_usd"] == "0.000000"
    assert summary["budget"]["monthly_limit_usd"] == "3.0000"
    assert summary["storage"]["used_bytes"] == 0


def test_a_client_cannot_smuggle_fields_into_the_snapshot(owner, workspace):
    with pytest.raises(InvalidTransition):
        card(workspace, owner, args={**arguments(), "model": "x"})
    request = card(workspace, owner)
    assert set(request.payload) == {"tool", "arguments", "arguments_sha256", "prompt_sha256"}


@pytest.mark.parametrize(
    "args",
    [
        arguments(prompt=""),
        arguments(prompt="   "),
        arguments(prompt="x" * 1001),
        arguments(prompt="a\x00b"),
        arguments(prompt="a‮b"),  # bidi override
        arguments(prompt="a​b"),  # zero-width space
        arguments(prompt="a b"),  # no-break space
        arguments(size="999x999"),
        arguments(provider_class="cloud"),
        {"prompt": 5, "size": "512x512"},
    ],
)
def test_refusals_create_no_card(owner, workspace, args):
    with pytest.raises(InvalidTransition):
        card(workspace, owner, args=args)
    assert not ApprovalRequest.objects.exists()


def test_any_is_refused_without_an_eligible_cloud_row(owner, workspace, fake_image_provider):
    fake_image_provider.delete()
    with pytest.raises(InvalidTransition, match="no_provider"):
        card(workspace, owner, args=arguments(provider_class="any"))
    with pytest.raises(InvalidTransition, match="no_provider"):
        card(workspace, owner)


def test_a_company_workspace_or_another_member_refuses(owner, workspace, firm, member):
    with pytest.raises((InvalidTransition, ApprovalPermissionDenied)):
        card(firm, owner)
    WorkspaceMember.objects.create(
        workspace=workspace, user=member, role=WorkspaceMember.Role.MEMBER
    )
    with pytest.raises(InvalidTransition):
        card(workspace, member)
    assert not ApprovalRequest.objects.exists()


@pytest.mark.parametrize(
    "origin, channel",
    [
        (Origin.AGENT, CHANNEL_SYSTEM),
        (Origin.HARNESS, CHANNEL_SYSTEM),
        (Origin.HUMAN, CHANNEL_CLI),
        (Origin.HUMAN, "telegram"),
        (Origin.HUMAN, "node_voice"),
        (Origin.MCP, "mcp"),
    ],
)
def test_agents_harness_cli_channels_voice_and_mcp_cannot_propose(
    owner, workspace, origin, channel
):
    with pytest.raises(InvalidTransition):
        card(workspace, owner, origin=origin, channel=channel)
    assert not ApprovalRequest.objects.exists()


def test_storage_cap_refuses_new_cards_and_deletes_nothing(owner, workspace, settings):
    existing = store_image(workspace, owner, deleted=True)
    settings.IMAGE_STORAGE_MAX_MB = 0
    with pytest.raises(InvalidTransition, match="storage_full"):
        card(workspace, owner)
    assert GeneratedImage.all_objects.filter(pk=existing.pk).exists()


def test_daily_count_cap_refuses_new_cards(owner, workspace, settings):
    settings.IMAGE_MAX_PER_DAY = 1
    store_image(workspace, owner)
    with pytest.raises(InvalidTransition, match="daily_limit"):
        card(workspace, owner)


# --- the run ---


def test_approval_generates_checks_and_stores_exactly_once(owner, workspace, committed):
    request = card(workspace, owner, args=arguments(size="1024x1536"))
    job = approve(request, owner, committed)
    job.refresh_from_db()
    assert (job.status, job.outcome, job.provider) == ("succeeded", "done", "fake-image-local")
    image = GeneratedImage.objects.get(job=job)
    info = images.inspect(bytes(image.image))
    assert (info.content_type, info.width, info.height) == ("image/png", 1024, 1536)
    assert (image.width, image.height, image.size) == (1024, 1536, len(bytes(image.image)))
    assert image.sha256 and image.workspace == workspace and not image.kept
    usage = ModelUsage.objects.get(is_final=True)
    assert usage.purpose == "image.generate" and usage.success
    assert usage.context_report["personal_data"] is True  # a local card
    execution = registry.get_tool("image_generate").describe_execution(request)
    assert execution["status"] == "succeeded" and execution["image_id"] == str(image.pk)
    assert (execution["width"], execution["height"]) == (1024, 1536)
    actions = list(
        AuditLog.objects.filter(action__startswith="media.").values_list("action", flat=True)
    )
    assert sorted(actions) == ["media.image_generated", "media.image_requested"]
    generated = AuditLog.objects.get(action="media.image_generated").metadata
    assert generated["sha256"] == image.sha256 and generated["size"] == "1024x1536"
    _no_prompt_leak()
    # No replay: a second delivery, a re-dispatch or the sweep runs nothing.
    run_image_job(str(job.pk))
    image_generate.dispatch(str(job.pk))
    recover_image_jobs()
    assert GeneratedImage.all_objects.count() == 1
    assert ModelUsage.objects.filter(is_final=True).count() == 1


def test_the_image_never_reaches_a_model_or_a_conversation(
    owner, workspace, committed, no_dispatch
):
    from django.apps import apps as django_apps

    gateway = mock.Mock()
    gateway.generate_image.return_value = mock.Mock(
        images=[(images.make_png(512, 512), images.inspect(images.make_png(512, 512)))],
        usage=mock.Mock(provider_id=None, estimated_cost=Decimal("0")),
    )
    job = approve(card(workspace, owner), owner, committed)
    assert image_generate.run(str(job.pk), gateway=gateway) == "succeeded"
    assert [c[0] for c in gateway.method_calls] == ["generate_image"]  # never complete()
    for label in ("Message", "PendingFollowUp"):
        assert not django_apps.get_model("assistant", label).objects.exists()


def test_a_local_card_runs_local_only_even_with_a_cloud_row(
    owner, workspace, committed, monkeypatch, fake_image_provider
):
    monkeypatch.setenv("OPENROUTER_API_KEY", "test-not-a-real-key")
    cloud_image_row(priority=0, personal_data_allowed=True)
    fake_image_provider.priority = 5
    fake_image_provider.save()
    job = approve(card(workspace, owner), owner, committed)
    job.refresh_from_db()
    assert job.provider == "fake-image-local"
    assert not ModelUsage.objects.filter(provider__name="openrouter-image").exists()


def test_any_is_offered_with_a_cloud_row_and_runs_non_personal(
    owner, workspace, committed, monkeypatch, fake_image_provider
):
    monkeypatch.setenv("OPENROUTER_API_KEY", "test-not-a-real-key")
    cloud = cloud_image_row(priority=0)
    fake_image_provider.priority = 5
    fake_image_provider.save()
    assert services.cloud_available()
    request = card(workspace, owner, args=arguments(provider_class="any"))
    summary = registry.get_tool("image_generate").describe_request(request)
    assert summary["candidates"][0] == "openrouter-image"
    assert summary["estimated_cost_usd"] == "0.200000"
    adapter = mock.Mock()
    adapter.generate_image.return_value = ImageAdapterResult(
        images=[images.make_png(512, 512)], reported_cost=Decimal("0.05")
    )
    with mock.patch("ai_core.gateway.get_adapter", return_value=adapter):
        job = approve(request, owner, committed)
    job.refresh_from_db()
    assert (job.provider, job.cost) == ("openrouter-image", Decimal("0.050000"))
    usage = ModelUsage.objects.get(is_final=True)
    assert usage.provider == cloud and "personal_data" not in usage.context_report


def test_the_image_budget_refusal_ends_the_job_with_nothing_stored(
    owner, workspace, committed, monkeypatch, fake_image_provider
):
    monkeypatch.setenv("OPENROUTER_API_KEY", "test-not-a-real-key")
    cloud_image_row(priority=0)
    fake_image_provider.delete()
    AIBudget.objects.filter(name="image").update(daily_limit_usd=Decimal("0.1"))
    adapter = mock.Mock()
    with mock.patch("ai_core.gateway.get_adapter", return_value=adapter):
        job = approve(
            card(workspace, owner, args=arguments(provider_class="any")), owner, committed
        )
    job.refresh_from_db()
    assert (job.status, job.outcome) == ("failed", "budget_exceeded")
    adapter.generate_image.assert_not_called()
    assert not GeneratedImage.all_objects.exists()
    assert (
        AuditLog.objects.get(action="media.image_failed").metadata["outcome"] == "budget_exceeded"
    )


def test_invalid_output_is_dropped(owner, workspace, committed):
    adapter = mock.Mock()
    adapter.generate_image.return_value = ImageAdapterResult(images=[b"<svg onload=x>"])
    with mock.patch("ai_core.gateway.get_adapter", return_value=adapter):
        job = approve(card(workspace, owner), owner, committed)
    job.refresh_from_db()
    assert (job.status, job.outcome) == ("failed", "invalid_output")
    assert not GeneratedImage.all_objects.exists()


def test_storage_full_at_run_time_stores_nothing(owner, workspace, committed, settings):
    request = card(workspace, owner)
    settings.IMAGE_STORAGE_MAX_MB = 0
    job = approve(request, owner, committed)
    job.refresh_from_db()
    assert (job.status, job.outcome) == ("failed", "storage_full")
    assert not ModelUsage.objects.exists()


def test_reject_runs_nothing(owner, workspace):
    reject_request(approval_request=card(workspace, owner), actor=owner, channel=CHANNEL_WEB)
    assert not ImageJob.objects.exists() and not ModelUsage.objects.exists()


def test_a_tampered_snapshot_never_runs(owner, workspace, committed):
    request = card(workspace, owner)
    ApprovalRequest.objects.filter(pk=request.pk).update(
        payload={**request.payload, "arguments": {**request.payload["arguments"], "prompt": "x"}}
    )
    request.refresh_from_db()
    job = approve(request, owner, committed)
    job.refresh_from_db()
    assert (job.status, job.outcome) == ("failed", "snapshot_changed")
    assert not ModelUsage.objects.exists()


@pytest.mark.parametrize("channel", [CHANNEL_CLI, "telegram", "node_voice"])
def test_only_the_web_may_approve(owner, workspace, committed, channel):
    request = card(workspace, owner)
    with pytest.raises(Exception):  # noqa: B017 -- the channel refusal type
        approve(request, owner, committed, channel=channel)
    assert not ImageJob.objects.exists()


def test_an_admin_cannot_approve_the_owners_image(owner, workspace, committed):
    admin = register_user(email="admin@test.dev", password=PASSWORD, name="Admin")
    WorkspaceMember.objects.create(workspace=workspace, user=admin, role=WorkspaceMember.Role.ADMIN)
    with pytest.raises(ApprovalPermissionDenied):
        approve_request(approval_request=card(workspace, owner), actor=admin, channel=CHANNEL_WEB)
    assert not ImageJob.objects.exists()


def test_a_flow_may_only_propose_never_generate(owner, workspace, committed, no_dispatch):
    denials = []
    with unattended_run(
        "run-1",
        allowed_purposes=frozenset({"image.generate"}),
        on_denied=denials.append,
        allowed_effects=frozenset({("approval_request", "image_generate")}),
    ):
        request = card(workspace, owner, origin=Origin.FLOW, channel=CHANNEL_SYSTEM)
    assert request.origin == Origin.FLOW
    with unattended_run("run-2", allowed_purposes=frozenset(), on_denied=denials.append):
        with pytest.raises(UnattendedDenied):
            card(workspace, owner, origin=Origin.FLOW, channel=CHANNEL_SYSTEM)
    job = approve(request, owner, committed)
    for effects in (
        frozenset({("approval_request", "image_generate")}),
        frozenset({("image_generate", "image_generate")}),
    ):
        with (
            pytest.raises(UnattendedDenied),
            unattended_run(
                "run-3",
                allowed_purposes=frozenset({"image.generate"}),
                on_denied=denials.append,
                allowed_effects=effects,
            ),
        ):
            run_image_job(str(job.pk))
    job.refresh_from_db()
    assert job.status == "pending" and not ModelUsage.objects.exists()


def test_the_sweep_redispatches_a_lost_pending_job_and_ends_a_lost_running_one(
    owner, workspace, committed, no_dispatch
):
    lost = approve(card(workspace, owner), owner, committed)
    ImageJob.objects.filter(pk=lost.pk).update(
        status="running", started_at=timezone.now() - timedelta(minutes=30)
    )
    pending = approve(card(workspace, owner, args=arguments(prompt="CANARY two")), owner, committed)
    ImageJob.objects.filter(pk=pending.pk).update(created_at=timezone.now() - timedelta(minutes=5))
    with mock.patch.object(image_generate, "dispatch") as dispatch:
        assert image_generate.recover_jobs() == (1, 1)
    dispatch.assert_called_once_with(str(pending.pk))
    lost.refresh_from_db()
    assert (lost.status, lost.outcome) == ("unknown_outcome", "worker_lost")


def test_the_recovery_and_retention_beats_are_scheduled():
    from celery import current_app

    current_app.loader.import_default_modules()
    schedules = current_app.conf.get("friday_beat_schedules") or {}
    tasks = {entry["task"] for beat in schedules.values() for entry in (beat or {}).values()}
    assert {"media.tasks.recover_image_jobs", "media.tasks.retention"} <= tasks


# --- over HTTP ---


def _member(owner, workspace, role):
    if role == WorkspaceMember.Role.OWNER:
        return owner
    user = register_user(email=f"{role}@test.dev", password=PASSWORD, name=role)
    WorkspaceMember.objects.create(workspace=workspace, user=user, role=role)
    return user


@pytest.mark.parametrize(
    "role,expected",
    [
        (WorkspaceMember.Role.OWNER, 201),
        (WorkspaceMember.Role.ADMIN, 400),
        (WorkspaceMember.Role.MEMBER, 400),
        (WorkspaceMember.Role.VIEWER, 403),
    ],
)
def test_create_over_http_by_role(owner, workspace, web_client, role, expected):
    user = _member(owner, workspace, role)
    response = web_client(user).post(
        REQUESTS,
        {
            "workspace": str(workspace.id),
            "tool_name": "image_generate",
            "payload": {"arguments": arguments()},
        },
        format="json",
    )
    assert response.status_code == expected
    assert ApprovalRequest.objects.count() == (1 if expected == 201 else 0)


@pytest.mark.parametrize(
    "role,expected",
    [
        (WorkspaceMember.Role.OWNER, 200),
        (WorkspaceMember.Role.ADMIN, 403),
        (WorkspaceMember.Role.MEMBER, 403),
        (WorkspaceMember.Role.VIEWER, 403),
    ],
)
def test_decide_over_http_by_role(owner, workspace, web_client, committed, role, expected):
    user = _member(owner, workspace, role)
    request = card(workspace, owner)
    with committed():
        response = web_client(user).post(f"{REQUESTS}/{request.id}/approve", format="json")
    assert response.status_code == expected
    assert GeneratedImage.all_objects.count() == (1 if expected == 200 else 0)
    if expected == 200:
        body = response.json()
        assert body["display_summary"]["kind"] == "image_generate"
        assert body["display_summary"]["prompt"] == PROMPT
        assert "payload" not in body


def test_pat_tokens_and_outsiders_cannot_create_or_decide(owner, workspace, web_client):
    from rest_framework.test import APIClient

    from accounts.authentication import hash_token
    from accounts.models import PersonalAccessToken

    request = card(workspace, owner)
    assert APIClient().post(f"{REQUESTS}/{request.id}/approve").status_code == 401
    outsider = register_user(email="out@test.dev", password=PASSWORD, name="Out")
    assert web_client(outsider).post(f"{REQUESTS}/{request.id}/approve").status_code == 404
    raw = "jpat_test-raw-token-0000000000000000"
    PersonalAccessToken.objects.create(
        user=owner, workspace=workspace, name="cli", token_hash=hash_token(raw)
    )
    client = APIClient()
    client.credentials(HTTP_AUTHORIZATION=f"Bearer {raw}")
    assert client.post(f"{REQUESTS}/{request.id}/approve", format="json").status_code == 403
    created = client.post(
        REQUESTS,
        {
            "workspace": str(workspace.id),
            "tool_name": "image_generate",
            "payload": {"arguments": arguments()},
        },
        format="json",
    )
    assert created.status_code == 400  # a CLI card is refused
    assert ApprovalRequest.objects.count() == 1 and not ImageJob.objects.exists()
