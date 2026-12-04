"""Phase 15 D1: connector reads opted into the `flow` channel run inside an
approved flow version's unattended run -- and nowhere else. Against the
fake Home Assistant (`httpx.MockTransport`) only."""

import dataclasses
import json

import pytest

from audit.models import AuditLog
from connectors.manifest import ToolPolicy, get_manifest, validate_manifest
from connectors.manifests import google as google_manifest
from connectors.tests.fake_home_assistant import allow, ha  # noqa: F401
from core.channels import CHANNEL_FLOW, CHANNEL_WEB
from core.unattended import UnattendedDenied, unattended_run
from flows import approval
from flows import services as flow_services
from flows.models import FlowRun
from tools.registry import ReadToolError, get_read_tool, run_read_tool

pytestmark = pytest.mark.django_db

HA = get_manifest("home_assistant")
OPTED = {"ha_states", "calendar_agenda", "mail_search"}


@pytest.fixture(autouse=True)
def ha_settings(settings):
    settings.HA_ALLOWED_DOMAINS = []
    return settings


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


def test_only_opted_in_sync_reads_carry_the_flow_channel():
    for name in OPTED:
        assert CHANNEL_FLOW in get_read_tool(name).channels, name
        assert get_read_tool(name).scope_fields is None  # every argument literal
    assert CHANNEL_FLOW not in get_read_tool("mail_read").channels
    for manifest_name in ("github", "google", "home_assistant", "n8n"):
        assert CHANNEL_FLOW not in get_manifest(manifest_name).read_channels


def test_the_manifest_refuses_a_flow_write_an_async_flow_read_and_a_manifest_wide_flow():
    manifest = google_manifest.MANIFEST
    read = manifest.get_tool("calendar_agenda")
    write = manifest.get_tool("mail_send")
    for policy in (
        dataclasses.replace(write, flow_read=True),
        dataclasses.replace(read, mode="async"),
    ):
        broken = dataclasses.replace(manifest, tools=(policy,))
        with pytest.raises(ValueError):
            validate_manifest(broken)
    widened = dataclasses.replace(manifest, read_channels=manifest.read_channels | {CHANNEL_FLOW})
    with pytest.raises(ValueError):
        validate_manifest(widened)
    assert isinstance(read, ToolPolicy) and read.flow_read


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


def test_the_flow_channel_is_refused_outside_an_allowlisted_run(bound, owner, workspace):
    spec = get_read_tool("ha_states")
    with pytest.raises(ReadToolError):
        run_read_tool(spec, workspace=workspace, actor=owner, args={}, channel=CHANNEL_FLOW)
    # An unattended run whose allowlist names another tool.
    effects = approval.allowlist_effects(
        [{"effect": "read_tool", "subject": "calendar_agenda", "fingerprint": ""}]
    )
    with unattended_run(
        "flowrun:test",
        allowed_purposes=frozenset(),
        on_denied=lambda denial: None,
        allowed_effects=effects,
    ):
        with pytest.raises(UnattendedDenied):
            run_read_tool(spec, workspace=workspace, actor=owner, args={}, channel=CHANNEL_FLOW)
    # And the connector pipeline itself refuses the flow channel without one.
    with pytest.raises(ReadToolError):
        spec.execute(workspace=workspace, actor=owner, args={}, channel=CHANNEL_FLOW)
    assert not AuditLog.objects.filter(
        action="connector.read", metadata__channel=CHANNEL_FLOW, metadata__outcome="ok"
    ).exists()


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
