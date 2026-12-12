"""Phase 14 D6/D7: role x endpoint, workspace isolation, the API round trip,
validation problems, the daily cap, version numbering and immutability."""

from datetime import timedelta

import pytest
from django.utils import timezone
from rest_framework.test import APIClient

from accounts import devices
from accounts.models import PersonalAccessToken, User
from accounts.tests.node_voice_helpers import bearer, make_pat, mint_token, pair_node
from audit.models import AuditLog
from core.channels import CHANNEL_WEB
from flows import services
from flows.models import Flow, FlowRun, FlowVersion
from workspaces.models import Workspace

pytestmark = pytest.mark.django_db

BASE = "/api/v1/flows"
DEFINITION = {
    "schema": 1,
    "trigger": {"kind": "manual"},
    "steps": [{"id": "hi", "kind": "notify", "text": "Merhaba {{ input.name }}"}],
}


@pytest.fixture
def flow(owner, workspace):
    return services.create_flow(
        actor=owner, workspace=workspace, channel=CHANNEL_WEB, name="F", definition=DEFINITION
    )


@pytest.fixture
def firm_flow(owner, firm):
    return services.create_flow(
        actor=owner, workspace=firm, channel=CHANNEL_WEB, name="Firm", definition=DEFINITION
    )


@pytest.fixture
def principals(owner, workspace, member, firm, web_client):
    _, secret = pair_node(owner)
    voice = mint_token(secret)

    def make(principal):
        if principal in ("owner-web", "owner-firm"):
            return web_client(owner)
        if principal == "kill-switched-owner":
            devices.engage_node_kill_switch(owner=owner, via="test")
            return web_client(owner)
        if principal.startswith("owner-pat-"):
            return bearer(make_pat(owner, workspace, principal.removeprefix("owner-pat-"))[0])
        if principal == "node-secret":
            return bearer(secret)
        if principal == "node-voice":
            return bearer(voice)
        if principal in ("non-owner", "firm-member"):
            return web_client(member)
        if principal == "agent":
            return web_client(User.objects.create_user(email="agent@test.dev", is_agent=True))
        return APIClient()

    return make


ENDPOINTS = {
    "list": lambda c, q, f: c.get(f"{BASE}{q}"),
    "create": lambda c, q, f: c.post(f"{BASE}{q}", {"name": "N"}, format="json"),
    "detail": lambda c, q, f: c.get(f"{BASE}/{f.pk}"),
    "patch": lambda c, q, f: c.patch(f"{BASE}/{f.pk}", {"name": "M"}, format="json"),
    # Phase 20 D4: the error-flow setting on the same PATCH.
    "patch:error_flow": lambda c, q, f: c.patch(
        f"{BASE}/{f.pk}", {"error_flow": None}, format="json"
    ),
    "versions:get": lambda c, q, f: c.get(f"{BASE}/{f.pk}/versions"),
    "versions:post": lambda c, q, f: c.post(
        f"{BASE}/{f.pk}/versions", {"definition": DEFINITION}, format="json"
    ),
    "runs:get": lambda c, q, f: c.get(f"{BASE}/{f.pk}/runs"),
    "runs:post": lambda c, q, f: c.post(f"{BASE}/{f.pk}/runs", {}, format="json"),
    "delete": lambda c, q, f: c.delete(f"{BASE}/{f.pk}"),
    "trash": lambda c, q, f: c.get(f"{BASE}/trash{q}"),
    # Phase 20 D3: the event-trigger editor listing.
    "event-kinds": lambda c, q, f: c.get(f"{BASE}/event-kinds{q}"),
    # Phase 20 D5: forget a poll trigger's seen items.
    "poll:reset": lambda c, q, f: c.post(f"{BASE}/{f.pk}/poll/reset"),
    # Phase 21 D7: the subflow-step editor's callee listing.
    "subflow-targets": lambda c, q, f: c.get(f"{BASE}/subflow-targets{q}"),
}
OK = {"create": 201, "versions:post": 201, "runs:post": 202, "delete": 204}

MATRIX = [
    ("owner-web", 200),
    ("owner-firm", 200),
    ("kill-switched-owner", 200),
    ("owner-pat-" + PersonalAccessToken.Kind.CLI, 401),
    ("owner-pat-" + PersonalAccessToken.Kind.OPENAI, 401),
    ("owner-pat-" + PersonalAccessToken.Kind.HOOK, 401),
    ("node-secret", 401),
    ("node-voice", 401),
    ("non-owner", 403),
    ("firm-member", 403),
    ("agent", 403),
    ("anonymous", 401),
]


@pytest.mark.parametrize("endpoint", sorted(ENDPOINTS))
@pytest.mark.parametrize(("principal", "expected"), MATRIX)
def test_role_matrix(principals, workspace, firm, flow, firm_flow, endpoint, principal, expected):
    client = principals(principal)
    firm_side = principal in ("owner-firm", "firm-member")
    target = firm if firm_side else workspace
    subject = firm_flow if firm_side else flow
    response = ENDPOINTS[endpoint](client, f"?workspace={target.pk}", subject)
    want = OK.get(endpoint, 200) if expected == 200 else expected
    assert response.status_code == want, response.content
    if expected != 200:
        assert Flow.objects.count() == 2
        assert FlowVersion.objects.count() == 2
        assert not FlowRun.objects.exists()


def test_another_users_workspace_and_flow_are_404(owner, member, web_client):
    foreign = Workspace.objects.get(owner=member)
    # One installation owner: the other user's rows are made directly.
    foreign_flow = Flow.objects.create(workspace=foreign, name="X", created_by=member)
    version = FlowVersion.objects.create(
        flow=foreign_flow, number=1, definition=DEFINITION, sha256="0" * 64, created_by=member
    )
    client = web_client(owner)
    assert client.get(f"{BASE}?workspace={foreign.pk}").status_code == 404
    assert client.get(f"{BASE}?workspace=not-a-uuid").status_code == 404
    assert client.get(f"{BASE}/{foreign_flow.pk}").status_code == 404
    assert client.post(f"{BASE}/{foreign_flow.pk}/runs", {}, format="json").status_code == 404
    assert client.post(f"{BASE}/{foreign_flow.pk}/poll/reset").status_code == 404
    assert not AuditLog.objects.filter(action="flow.poll_reset").exists()
    run = FlowRun.objects.create(
        workspace=foreign,
        flow=foreign_flow,
        version=version,
        trigger_kind="manual",
        requested_by=member,
    )
    assert client.get(f"{BASE}/runs/{run.pk}").status_code == 404
    assert client.post(f"{BASE}/runs/{run.pk}/cancel").status_code == 404


def test_api_round_trip(owner, workspace, web_client):
    client = web_client(owner)
    created = client.post(BASE, {"name": "Sabah", "definition": DEFINITION}, format="json")
    assert created.status_code == 201, created.content
    flow_id = created.json()["id"]
    assert created.json()["latest_version"]["number"] == 1
    run = client.post(f"{BASE}/{flow_id}/runs", {"input": {"name": "Ada"}}, format="json")
    assert run.status_code == 202, run.content
    detail = client.get(f"{BASE}/runs/{run.json()['id']}").json()
    assert detail["status"] == "succeeded"
    assert detail["messages"] == ["Merhaba Ada"]
    assert detail["steps"][0]["output"] == {"text": "Merhaba Ada"}
    assert client.get(f"{BASE}/{flow_id}/runs").json()["runs"][0]["version"] == 1
    listing = client.get(BASE).json()["flows"]
    assert [row["name"] for row in listing] == ["Sabah"]
    actions = set(AuditLog.objects.values_list("action", flat=True))
    assert {
        "flow.created",
        "flow.version_created",
        "flow.run_requested",
        "flow.run_finished",
    } <= actions


def test_an_invalid_definition_lists_its_problems(owner, flow, web_client):
    bad = {**DEFINITION, "steps": [{"id": "x", "kind": "shell"}]}
    response = web_client(owner).post(
        f"{BASE}/{flow.pk}/versions", {"definition": bad}, format="json"
    )
    assert response.status_code == 400
    body = response.json()
    assert body["code"] == "invalid"
    assert {"path": "steps[0].kind", "code": "unknown_kind"} in body["problems"]
    assert flow.versions.count() == 1


def test_versions_are_numbered_and_immutable(owner, flow):
    second = services.create_version(flow, actor=owner, channel=CHANNEL_WEB, definition=DEFINITION)
    assert second.number == 2
    second.definition = {"schema": 1}
    with pytest.raises(ValueError):
        second.save()
    second.status = FlowVersion.Status.RETIRED
    second.save(update_fields=["status"])


def test_the_latest_version_runs_and_a_retired_one_does_not(owner, flow):
    FlowVersion.objects.filter(flow=flow).update(status=FlowVersion.Status.RETIRED)
    with pytest.raises(services.FlowsError):
        services.request_run(flow, actor=owner, channel=CHANNEL_WEB)


def test_patch_fields_and_a_disabled_flow_cannot_run(owner, flow, web_client):
    client = web_client(owner)
    assert client.patch(f"{BASE}/{flow.pk}", {"enabled": False}, format="json").status_code == 200
    response = client.post(f"{BASE}/{flow.pk}/runs", {}, format="json")
    assert response.status_code == 400
    assert client.patch(f"{BASE}/{flow.pk}", {"color": "red"}, format="json").status_code == 400
    assert client.patch(f"{BASE}/{flow.pk}", {"name": ""}, format="json").status_code == 400


def test_run_input_must_be_a_small_object(owner, flow, web_client):
    client = web_client(owner)
    assert client.post(f"{BASE}/{flow.pk}/runs", {"input": [1]}, format="json").status_code == 400
    big = {"input": {"x": "y" * 9000}}
    assert client.post(f"{BASE}/{flow.pk}/runs", big, format="json").status_code == 400


def test_the_daily_cap_is_429_before_a_row(owner, flow, web_client, settings):
    settings.FLOWS_RUNS_PER_DAY = 1
    client = web_client(owner)
    assert client.post(f"{BASE}/{flow.pk}/runs", {}, format="json").status_code == 202
    response = client.post(f"{BASE}/{flow.pk}/runs", {}, format="json")
    assert response.status_code == 429 and response.json()["code"] == "throttled"
    assert FlowRun.objects.count() == 1


def test_cancel_and_the_stuck_run_reaper(owner, flow, web_client, settings):
    client = web_client(owner)
    queued = FlowRun.objects.create(
        workspace=flow.workspace,
        flow=flow,
        version=flow.versions.get(),
        trigger_kind="manual",
        requested_by=owner,
    )
    response = client.post(f"{BASE}/runs/{queued.pk}/cancel")
    assert response.status_code == 200 and response.json()["status"] == "cancelled"
    assert client.post(f"{BASE}/runs/{queued.pk}/cancel").status_code == 400
    stuck = FlowRun.objects.create(
        workspace=flow.workspace,
        flow=flow,
        version=flow.versions.get(),
        trigger_kind="manual",
        requested_by=owner,
        status=FlowRun.Status.RUNNING,
        started_at=timezone.now() - timedelta(hours=1),
    )
    client.post(f"{BASE}/{flow.pk}/runs", {}, format="json")
    stuck.refresh_from_db()
    assert (stuck.status, stuck.error_code) == ("failed", "timeout")


def test_writers_refuse_inside_an_unattended_run(owner, workspace):
    from core.unattended import UnattendedDenied, unattended_run

    with unattended_run("r", allowed_purposes=frozenset(), on_denied=lambda d: None):
        with pytest.raises(UnattendedDenied):
            services.create_flow(actor=owner, workspace=workspace, channel=CHANNEL_WEB, name="x")


def test_queryset_writes_cannot_rewrite_a_definition(flow):
    versions = FlowVersion.objects.filter(flow=flow)
    with pytest.raises(ValueError):
        versions.update(definition={})
    with pytest.raises(ValueError):
        FlowVersion.objects.bulk_update(list(versions), ["sha256"])
    versions.update(status=FlowVersion.Status.RETIRED)


def test_the_tick_reaps_stuck_runs_without_a_new_run(owner, flow):
    from flows.tasks import tick

    def make(status, **fields):
        return FlowRun.objects.create(
            workspace=flow.workspace,
            flow=flow,
            version=flow.versions.get(),
            trigger_kind="manual",
            requested_by=owner,
            status=status,
            **fields,
        )

    old = timezone.now() - timedelta(hours=1)
    running = make(FlowRun.Status.RUNNING, started_at=old)
    queued = make(FlowRun.Status.QUEUED)
    FlowRun.objects.filter(pk=queued.pk).update(created_at=old)
    fresh = make(FlowRun.Status.QUEUED)
    tick()
    for run in (running, queued, fresh):
        run.refresh_from_db()
    assert (running.status, running.error_code) == ("failed", "timeout")
    assert (queued.status, queued.error_code) == ("failed", "timeout")
    assert fresh.status == "queued"


# --- trash (ADR-009) ---


def test_delete_moves_to_the_trash_and_restore_brings_it_back_off(
    owner, workspace, web_client, settings
):
    client = web_client(owner)
    flow = services.create_flow(
        actor=owner,
        workspace=workspace,
        channel=CHANNEL_WEB,
        name="Saatlik",
        definition={**DEFINITION, "trigger": {"kind": "schedule", "every_minutes": 60}},
    )
    version = flow.versions.get()
    preview = services.preview_version(version)
    services.approve_version(
        version,
        actor=owner,
        channel=CHANNEL_WEB,
        sha256=preview["sha256"],
        allowlist_hash=preview["allowlist_hash"],
    )
    queued = FlowRun.objects.create(
        workspace=workspace, flow=flow, version=version, trigger_kind="manual", requested_by=owner
    )
    assert client.delete(f"{BASE}/{flow.pk}").status_code == 204
    queued.refresh_from_db()
    assert queued.status == "cancelled"
    # Gone from every list, detail, trigger and second delete.
    assert client.get(f"{BASE}?workspace={workspace.pk}").json()["flows"] == []
    assert client.get(f"{BASE}/{flow.pk}").status_code == 404
    assert client.delete(f"{BASE}/{flow.pk}").status_code == 404
    assert services.run_due_schedules(now=timezone.now() + timedelta(days=2)) == 0
    trashed = client.get(f"{BASE}/trash?workspace={workspace.pk}").json()["flows"]
    assert [row["id"] for row in trashed] == [str(flow.pk)]
    assert trashed[0]["deleted_at"]

    restored = client.post(f"{BASE}/{flow.pk}/restore")
    assert restored.status_code == 200, restored.content
    assert restored.json()["enabled"] is False and restored.json()["deleted_at"] is None
    assert client.post(f"{BASE}/{flow.pk}/restore").status_code == 404
    assert client.get(f"{BASE}/trash?workspace={workspace.pk}").json()["flows"] == []
    actions = set(AuditLog.objects.values_list("action", flat=True))
    assert {"flow.trashed", "flow.restored"} <= actions


def test_restore_is_owner_web_only(owner, member, flow, web_client):
    services.trash_flow(flow, actor=owner, channel=CHANNEL_WEB)
    assert web_client(member).post(f"{BASE}/{flow.pk}/restore").status_code == 403
    assert APIClient().post(f"{BASE}/{flow.pk}/restore").status_code == 401
    assert Flow.all_objects.get(pk=flow.pk).deleted_at is not None


def test_the_prune_purges_expired_trash_with_runs_and_versions(owner, flow, settings):
    from flows.tasks import prune

    FlowRun.objects.create(
        workspace=flow.workspace,
        flow=flow,
        version=flow.versions.get(),
        trigger_kind="manual",
        requested_by=owner,
        status=FlowRun.Status.SUCCEEDED,
        finished_at=timezone.now(),
    )
    services.trash_flow(flow, actor=owner, channel=CHANNEL_WEB)
    prune()
    assert Flow.all_objects.filter(pk=flow.pk).exists()
    Flow.all_objects.filter(pk=flow.pk).update(
        deleted_at=timezone.now() - timedelta(days=settings.TRASH_RETENTION_DAYS + 1)
    )
    prune()
    assert not Flow.all_objects.filter(pk=flow.pk).exists()
    assert not FlowVersion.objects.filter(flow_id=flow.pk).exists()
    assert not FlowRun.objects.filter(flow_id=flow.pk).exists()
    assert AuditLog.objects.filter(action="flow.purged").exists()


def test_a_trashed_webhook_flow_answers_like_an_unknown_one(owner, flow):
    services.trash_flow(flow, actor=owner, channel=CHANNEL_WEB)
    response = APIClient().post(f"{BASE}/hooks/{flow.pk}", b"{}", content_type="application/json")
    assert response.status_code == 401


def test_a_trashed_flow_refuses_a_run_and_a_new_version(owner, flow):
    stale = Flow.objects.get(pk=flow.pk)
    services.trash_flow(flow, actor=owner, channel=CHANNEL_WEB)
    with pytest.raises(services.FlowsError):
        services.request_run(stale, actor=owner, channel=CHANNEL_WEB)
    with pytest.raises(services.FlowsError):
        services.create_version(stale, actor=owner, channel=CHANNEL_WEB, definition=DEFINITION)
    assert not FlowRun.objects.filter(flow=flow).exists()


def test_restore_always_comes_back_off(owner, flow):
    services.trash_flow(flow, actor=owner, channel=CHANNEL_WEB)
    Flow.all_objects.filter(pk=flow.pk).update(enabled=True)  # a stale write
    restored = services.restore_flow(flow.pk, actor=owner, channel=CHANNEL_WEB)
    assert restored.enabled is False and restored.next_run_at is None
