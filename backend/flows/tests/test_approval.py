"""Phase 14 branch 2a (ADR-019 decisions 1-3): version review, approval
and retirement; the computed allowlist; argument pinning; the
subject-aware unattended guard."""

import dataclasses

import pytest
from rest_framework.test import APIClient

from accounts.models import PersonalAccessToken
from accounts.tests.node_voice_helpers import bearer, make_pat
from audit.models import AuditLog
from core.channels import CHANNEL_WEB
from core.unattended import UnattendedDenied, deny_if_unattended, unattended_run
from flows import approval, services
from flows.models import FlowVersion
from tools import registry

pytestmark = pytest.mark.django_db

BASE = "/api/v1/flows"


def definition(*steps):
    return {"schema": 1, "trigger": {"kind": "manual"}, "steps": list(steps)}


def make_flow(owner, workspace, *steps):
    return services.create_flow(
        actor=owner,
        workspace=workspace,
        channel=CHANNEL_WEB,
        name="F",
        definition=definition(*steps),
    )


def review(client, flow, version):
    response = client.get(f"{BASE}/{flow.pk}/versions/{version.pk}/review")
    assert response.status_code == 200, response.content
    return response.json()["review"]


def approve(client, flow, version, body):
    return client.post(f"{BASE}/{flow.pk}/versions/{version.pk}/approve", body, format="json")


def test_review_lists_the_allowlist_with_fingerprints(owner, workspace, fake_reads, web_client):
    fake_reads("fake_prs")
    flow = make_flow(
        owner,
        workspace,
        {"id": "a", "kind": "read", "tool": "fake_prs", "args": {"repo": "friday"}},
        {"id": "b", "kind": "notify", "text": "{{ steps.a.text }} at {{ now }}"},
    )
    data = review(web_client(owner), flow, flow.versions.get())
    assert data["approvable"] is True and data["problems"] == []
    assert [(e["effect"], e["subject"]) for e in data["allowlist"]] == [
        ("read_tool", "fake_prs"),
        ("flow_notify", "run"),
    ]
    assert len(data["allowlist"][0]["fingerprint"]) == 64
    assert data["allowlist_hash"] == approval.allowlist_hash(data["allowlist"])


@pytest.mark.parametrize(
    ("scope_fields", "args", "approvable"),
    [
        (None, {"repo": "friday"}, True),
        (None, {"repo": "{{ now }}"}, True),
        (None, {"repo": "{{ input.repo }}"}, False),
        (None, {"q": "{{ input.q | upper }}"}, False),
        (frozenset({"repo"}), {"repo": "friday", "q": "{{ input.q }}"}, True),
        (frozenset({"repo"}), {"repo": "{{ input.repo }}"}, False),
        (frozenset({"repo"}), {"repo": {"name": "{{ input.repo }}"}}, False),
    ],
)
def test_scope_arguments_must_be_pinned(
    owner, workspace, fake_reads, scope_fields, args, approvable
):
    fake_reads("fake_scoped", scope_fields=scope_fields)
    flow = make_flow(
        owner, workspace, {"id": "a", "kind": "read", "tool": "fake_scoped", "args": args}
    )
    preview = services.preview_version(flow.versions.get())
    assert preview["approvable"] is approvable
    if not approvable:
        assert preview["problems"][0]["code"] == "unpinned_scope"


def test_a_derived_scope_inside_a_loop_is_found(owner, workspace, fake_reads):
    fake_reads("fake_loop")
    flow = make_flow(
        owner,
        workspace,
        {
            "id": "each",
            "kind": "foreach",
            "items": "{{ input.repos }}",
            "steps": [
                {"id": "r", "kind": "read", "tool": "fake_loop", "args": {"repo": "{{ item }}"}}
            ],
        },
    )
    problems = services.preview_version(flow.versions.get())["problems"]
    assert problems == [{"path": "steps[0].steps[0].args.repo", "code": "unpinned_scope"}]


def test_approve_echoes_the_hashes_and_retires_the_previous(
    owner, workspace, web_client, fake_reads
):
    fake_reads("fake_ok")
    client = web_client(owner)
    step = {"id": "a", "kind": "read", "tool": "fake_ok", "args": {"repo": "x"}}
    flow = make_flow(owner, workspace, step)
    first = flow.versions.get()
    data = review(client, flow, first)
    bad = approve(client, flow, first, {"sha256": first.sha256, "allowlist_hash": "0" * 64})
    assert bad.status_code == 409 and bad.json()["code"] == "conflict"
    good = approve(
        client, flow, first, {"sha256": first.sha256, "allowlist_hash": data["allowlist_hash"]}
    )
    assert good.status_code == 200, good.content
    first.refresh_from_db()
    assert first.status == "approved" and first.approved_by == owner
    assert first.effect_allowlist == data["allowlist"]
    again = approve(
        client, flow, first, {"sha256": first.sha256, "allowlist_hash": data["allowlist_hash"]}
    )
    assert again.status_code == 400
    second = services.create_version(
        flow, actor=owner, channel=CHANNEL_WEB, definition=definition(step)
    )
    second_review = review(client, flow, second)
    assert (
        approve(
            client,
            flow,
            second,
            {"sha256": second.sha256, "allowlist_hash": second_review["allowlist_hash"]},
        ).status_code
        == 200
    )
    first.refresh_from_db()
    assert first.status == "retired"
    audit = AuditLog.objects.filter(action="flow.version_approved").latest("created_at")
    assert audit.metadata["effects"] == ["read_tool:fake_ok"]


def test_an_unpinned_version_cannot_be_approved_but_can_run_attended(
    owner, workspace, web_client, fake_reads
):
    fake = fake_reads("fake_free")
    client = web_client(owner)
    flow = make_flow(
        owner,
        workspace,
        {"id": "a", "kind": "read", "tool": "fake_free", "args": {"repo": "{{ input.repo }}"}},
    )
    version = flow.versions.get()
    data = review(client, flow, version)
    response = approve(
        client, flow, version, {"sha256": version.sha256, "allowlist_hash": data["allowlist_hash"]}
    )
    assert response.status_code == 400
    assert response.json()["problems"] == [{"path": "steps[0].args.repo", "code": "unpinned_scope"}]
    run = client.post(f"{BASE}/{flow.pk}/runs", {"input": {"repo": "x"}}, format="json")
    assert run.status_code == 202 and fake.calls[0]["args"] == {"repo": "x"}


def test_a_tool_that_disappeared_blocks_approval(owner, workspace, fake_reads, web_client):
    fake = fake_reads("fake_vanish")
    flow = make_flow(
        owner, workspace, {"id": "a", "kind": "read", "tool": "fake_vanish", "args": {"repo": "x"}}
    )
    fake.available = False
    preview = services.preview_version(flow.versions.get())
    assert {"path": "tool:fake_vanish", "code": "unknown_tool"} in preview["problems"]


def test_retire(owner, workspace, web_client):
    flow = make_flow(owner, workspace, {"id": "a", "kind": "notify", "text": "x"})
    version = flow.versions.get()
    client = web_client(owner)
    url = f"{BASE}/{flow.pk}/versions/{version.pk}/retire"
    assert client.post(url).status_code == 200
    assert client.post(url).status_code == 400


def test_drift_detects_a_changed_tool(owner, workspace, fake_reads):
    fake = fake_reads("fake_drift")
    allowlist = approval.effect_allowlist(
        definition({"id": "a", "kind": "read", "tool": "fake_drift", "args": {"r": "x"}})
    )
    assert approval.drifted(allowlist, workspace_id=workspace.pk) is False
    registry.unregister_read_tool("fake_drift")
    registry.register_read_tool(dataclasses.replace(fake.spec, scope_fields=frozenset({"r"})))
    assert approval.drifted(allowlist, workspace_id=workspace.pk) is True
    registry.unregister_read_tool("fake_drift")
    assert approval.drifted(allowlist, workspace_id=workspace.pk) is True


def test_the_allowlist_is_set_only_with_the_approval_transition(owner, workspace):
    flow = make_flow(owner, workspace, {"id": "a", "kind": "notify", "text": "x"})
    versions = FlowVersion.objects.filter(flow=flow)
    with pytest.raises(ValueError):
        versions.update(effect_allowlist=[{"effect": "read_tool", "subject": "mail"}])
    versions.update(status=FlowVersion.Status.APPROVED, effect_allowlist=[])


@pytest.mark.parametrize(
    ("principal", "expected"),
    [("owner", 200), ("member", 403), ("pat", 401), ("anonymous", 401)],
)
@pytest.mark.parametrize("action", ["review", "approve", "retire"])
def test_role_matrix(owner, workspace, member, web_client, principal, expected, action):
    flow = make_flow(owner, workspace, {"id": "a", "kind": "notify", "text": "x"})
    version = flow.versions.get()
    clients = {
        "owner": lambda: web_client(owner),
        "member": lambda: web_client(member),
        "pat": lambda: bearer(make_pat(owner, workspace, PersonalAccessToken.Kind.CLI)[0]),
        "anonymous": APIClient,
    }
    client = clients[principal]()
    url = f"{BASE}/{flow.pk}/versions/{version.pk}/{action}"
    if action == "review":
        response = client.get(url)
    elif action == "approve":
        preview = services.preview_version(version)
        response = client.post(
            url,
            {"sha256": version.sha256, "allowlist_hash": preview["allowlist_hash"]},
            format="json",
        )
    else:
        response = client.post(url)
    assert response.status_code == expected, response.content
    version.refresh_from_db()
    if expected != 200:
        assert version.status == "draft"


def test_another_workspaces_version_is_404(owner, member, web_client):
    from flows.models import Flow
    from workspaces.models import Workspace

    foreign = Flow.objects.create(
        workspace=Workspace.objects.get(owner=member), name="X", created_by=member
    )
    version = FlowVersion.objects.create(
        flow=foreign, number=1, definition=definition(), sha256="0" * 64, created_by=member
    )
    client = web_client(owner)
    for action in ("review", "approve", "retire"):
        url = f"{BASE}/{foreign.pk}/versions/{version.pk}/{action}"
        response = client.get(url) if action == "review" else client.post(url)
        assert response.status_code == 404


# --- the subject-aware guard (ADR-019 decision 2) ---


def test_an_allowed_subject_passes_and_everything_else_is_denied(owner, workspace, fake_reads):
    allowed = fake_reads("fake_allowed")
    other = fake_reads("fake_other")
    denials = []
    with unattended_run(
        "flow-run",
        allowed_purposes=frozenset(),
        on_denied=denials.append,
        allowed_effects=frozenset({("read_tool", "fake_allowed")}),
    ):
        registry.run_read_tool(
            allowed.spec, workspace=workspace, actor=owner, args={}, channel="flow"
        )
        with pytest.raises(UnattendedDenied):
            registry.run_read_tool(
                other.spec, workspace=workspace, actor=owner, args={}, channel="flow"
            )
        with pytest.raises(UnattendedDenied):
            deny_if_unattended("read_tool")
        with pytest.raises(UnattendedDenied):
            deny_if_unattended("connector_write", subject="fake_allowed")
    assert len(allowed.calls) == 1 and other.calls == []
    assert [d.effect for d in denials] == ["read_tool", "read_tool", "connector_write"]


def test_a_proactive_run_still_denies_every_read(owner, workspace, fake_reads):
    fake = fake_reads("fake_proactive")
    with unattended_run("p", allowed_purposes=frozenset(), on_denied=lambda d: None):
        with pytest.raises(UnattendedDenied):
            registry.run_read_tool(
                fake.spec, workspace=workspace, actor=owner, args={}, channel="web"
            )
    assert fake.calls == []
