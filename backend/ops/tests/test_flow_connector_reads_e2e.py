"""Phase 15 D1 e2e (across `connectors` and `flows`, so it lives in `ops`):
connector reads opted into the `flow` channel run inside an approved flow
version's unattended run -- and nowhere else. Against the fake Home
Assistant (`httpx.MockTransport`) only."""

import dataclasses
import json

import pytest

from accounts.services import register_user
from audit.models import AuditLog
from connectors.manifest import get_manifest
from connectors.services import set_binding_enabled
from connectors.tests.fake_home_assistant import allow, ha  # noqa: F401
from core.channels import CHANNEL_FLOW, CHANNEL_WEB
from flows import approval
from flows import services as flow_services
from flows.models import FlowRun
from tools.registry import get_read_tool
from workspaces.models import Workspace

pytestmark = pytest.mark.django_db

HA = get_manifest("home_assistant")
OPTED = {"ha_states", "calendar_agenda", "mail_search"}


@pytest.fixture(autouse=True)
def ha_settings(settings):
    settings.HA_ALLOWED_DOMAINS = []
    return settings


@pytest.fixture
def owner(db):
    user = register_user(email="owner@test.dev", password="Str0ngDevPass!42", name="Owner")
    user.is_owner = True
    user.save()
    return user


@pytest.fixture
def workspace(owner):
    return Workspace.objects.get(owner=owner)


@pytest.fixture
def committed(django_capture_on_commit_callbacks):
    def _committed():
        return django_capture_on_commit_callbacks(execute=True)

    return _committed


@pytest.fixture
def enable(owner, committed):
    def _enable(manifest, workspace):
        with committed():
            set_binding_enabled(
                workspace=workspace,
                actor=owner,
                connector=manifest.name,
                enabled=True,
                channel=CHANNEL_WEB,
            )

    return _enable


@pytest.fixture
def bound(ha, enable, workspace):  # noqa: F811
    allow(workspace, "light.salon")
    return enable(HA, workspace)


def _approved_flow(owner, workspace, steps, trigger=None):
    flow = flow_services.create_flow(
        actor=owner,
        workspace=workspace,
        channel=CHANNEL_WEB,
        name="Ev",
        definition={
            "schema": 1,
            "trigger": trigger or {"kind": "schedule", "every_minutes": 60},
            "steps": steps,
        },
    )
    version = flow.versions.get()
    preview = flow_services.preview_version(version)
    assert preview["problems"] == [], preview["problems"]
    flow_services.approve_version(
        version,
        actor=owner,
        channel=CHANNEL_WEB,
        sha256=preview["sha256"],
        allowlist_hash=preview["allowlist_hash"],
    )
    flow.refresh_from_db()
    return flow


def test_an_approved_flow_reads_home_assistant_unattended(bound, owner, workspace, committed):
    flow = _approved_flow(
        owner,
        workspace,
        [
            {"id": "ev", "kind": "read", "tool": "ha_states", "args": {"domain": "light"}},
            {"id": "say", "kind": "notify", "text": "{{ steps.ev.text | truncate:2000 }}"},
        ],
    )
    with committed():
        assert flow_services.run_due_schedules(now=flow.next_run_at) == 1
    run = FlowRun.objects.get(flow=flow)
    assert (run.trigger_kind, run.status) == ("schedule", "succeeded"), run.error_code
    assert "light.salon" in run.messages[0]
    read = AuditLog.objects.filter(action="connector.read").latest("created_at")
    assert read.metadata["channel"] == CHANNEL_FLOW and read.metadata["outcome"] == "ok"
    assert not AuditLog.objects.filter(action="proactive.unattended_denied").exists()


def test_a_derived_argument_blocks_approval(owner, workspace, bound):
    flow = flow_services.create_flow(
        actor=owner,
        workspace=workspace,
        channel=CHANNEL_WEB,
        name="Ev",
        definition={
            "schema": 1,
            "trigger": {"kind": "webhook"},
            "steps": [
                {
                    "id": "ev",
                    "kind": "read",
                    "tool": "ha_states",
                    "args": {"domain": "{{ input.d }}"},
                }
            ],
        },
    )
    problems = flow_services.preview_version(flow.versions.get())["problems"]
    assert {"path": "steps[0].args.domain", "code": "unpinned_scope"} in problems


def test_a_non_opted_read_cannot_be_approved_for_unattended_runs(owner, workspace, bound):
    from flows.engine import readable_tools

    problems = approval.unavailable_tools(
        {
            "schema": 1,
            "trigger": {"kind": "manual"},
            "steps": [{"id": "m", "kind": "read", "tool": "mail_read", "args": {}}],
        },
        readable_tools(workspace) + ["mail_read"],
    )
    assert ("tool:mail_read", "not_unattended") in problems


def test_allowlist_effects_derive_the_connector_guard_pair_only_from_reads():
    stored = [
        {"effect": "read_tool", "subject": "ha_states", "fingerprint": "x"},
        {"effect": "flow_notify", "subject": "run", "fingerprint": ""},
    ]
    effects = approval.allowlist_effects(stored)
    assert ("connector_read", "ha_states") in effects
    assert ("connector_read", "run") not in effects
    # The stored allowlist (and so its hash) is unchanged by the derivation.
    assert approval.allowlist_hash(stored) == approval.allowlist_hash(
        json.loads(json.dumps(stored))
    )


def test_opting_a_read_in_changes_its_fingerprint():
    spec = get_read_tool("ha_states")
    narrowed = dataclasses.replace(spec, channels=spec.channels - {CHANNEL_FLOW})
    assert approval.spec_fingerprint(spec) != approval.spec_fingerprint(narrowed)


def test_a_flow_reads_two_catalogue_connectors_unattended(
    owner, workspace, enable, committed, monkeypatch, settings
):
    """Phase 15 D4/D9: an approved scheduled flow reads Hacker News and
    Wikipedia unattended (fake HTTP + DNS) and notifies a summary."""
    import socket

    import httpx

    from connectors.bridges import http as bridge_http

    settings.CONNECTOR_HTTP_PER_MINUTE = 100
    routes = {
        ("hn.algolia.com", "/api/v1/search"): {
            "hits": [{"title": "Rust 2", "points": 300}]
            + [
                {
                    "title": "T" * 70,
                    "url": "https://example.org/" + "p" * 40,
                    "points": i,
                    "num_comments": i,
                    "author": "someone",
                    "created_at": "2026-12-04T10:00:00Z",
                    "objectID": str(i),
                }
                for i in range(29)
            ]
        },
        ("en.wikipedia.org", "/api/rest_v1/page/summary/Rust"): {
            "title": "Rust",
            "extract": "A language.",
        },
    }

    def handler(request):
        key = (request.headers["host"], request.url.raw_path.split(b"?")[0].decode())
        return httpx.Response(
            200,
            stream=httpx.ByteStream(json.dumps(routes[key]).encode()),
            headers={"content-type": "application/json"},
        )

    monkeypatch.setattr(bridge_http, "_transport", httpx.MockTransport(handler))
    monkeypatch.setattr(
        bridge_http,
        "_resolver",
        lambda host, port, type=None: [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443))
        ],
    )
    enable(get_manifest("hacker_news"), workspace)
    enable(get_manifest("wikipedia"), workspace)
    flow = _approved_flow(
        owner,
        workspace,
        [
            {"id": "hn", "kind": "read", "tool": "hn_front_page", "args": {"limit": 30}},
            {
                "id": "wiki",
                "kind": "read",
                "tool": "wikipedia_summary",
                "args": {"title": "Rust", "lang": "en"},
            },
            {
                "id": "say",
                "kind": "notify",
                "text": "{{ steps.hn.data.stories.0.title }} / {{ steps.wiki.data.extract }}",
            },
        ],
    )
    with committed():
        assert flow_services.run_due_schedules(now=flow.next_run_at) == 1
    run = FlowRun.objects.get(flow=flow)
    assert run.status == "succeeded", run.error_code
    assert run.messages == ["Rust 2 / A language."]
    reads = AuditLog.objects.filter(action="connector.read", metadata__channel=CHANNEL_FLOW)
    assert {r.metadata["connector"] for r in reads} == {"hacker_news", "wikipedia"}


def test_a_flow_approval_step_proposes_an_ntfy_card_and_sends_only_after_approval(
    owner, workspace, enable, committed, monkeypatch, settings
):
    """Phase 15 branch 6: an unattended flow only proposes the card."""
    import socket

    import httpx

    from approvals.models import ApprovalRequest
    from approvals.services import approve_request
    from connectors.bridges import http as bridge_http

    settings.CONNECTOR_HTTP_PER_MINUTE = 100
    sent = []

    def handler(request):
        sent.append(json.loads(request.read()))
        return httpx.Response(
            200,
            stream=httpx.ByteStream(b'{"id": "x", "time": 1}'),
            headers={"content-type": "application/json"},
        )

    monkeypatch.setattr(bridge_http, "_transport", httpx.MockTransport(handler))
    monkeypatch.setattr(
        bridge_http,
        "_resolver",
        lambda host, port, type=None: [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("159.203.148.75", 443))
        ],
    )
    enable(get_manifest("ntfy"), workspace)
    flow = _approved_flow(
        owner,
        workspace,
        [
            {
                "id": "push",
                "kind": "approval",
                "tool": "ntfy_publish",
                "args": {"topic": "friday-ab12cd34ef", "message": "Günaydın", "priority": "3"},
            }
        ],
    )
    with committed():
        assert flow_services.run_due_schedules(now=flow.next_run_at) == 1
    run = FlowRun.objects.get(flow=flow)
    assert run.status == "waiting" and sent == []
    card = ApprovalRequest.objects.get(pk=run.waiting_request_id)
    assert card.payload["arguments"]["message"] == "Günaydın"
    with committed():
        approve_request(approval_request=card, actor=owner, channel=CHANNEL_WEB)
    assert sent == [{"topic": "friday-ab12cd34ef", "message": "Günaydın", "priority": 3}]
    run.refresh_from_db()
    assert run.status == "succeeded", run.error_code
