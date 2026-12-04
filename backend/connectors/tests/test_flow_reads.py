"""Phase 15 D1 (the connectors side): which reads carry the `flow`
channel, the manifest refusals, and the flow channel refused outside an
allowlisted unattended run. The flow e2e is
`ops/tests/test_flow_connector_reads_e2e.py` (it spans both apps)."""

import dataclasses

import pytest

from audit.models import AuditLog
from connectors.manifest import ToolPolicy, get_manifest, validate_manifest
from connectors.manifests import google as google_manifest
from connectors.tests.fake_home_assistant import allow, ha  # noqa: F401
from core.channels import CHANNEL_FLOW
from core.unattended import UnattendedDenied, unattended_run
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


def _run(effects):
    return unattended_run(
        "flowrun:test",
        allowed_purposes=frozenset(),
        on_denied=lambda denial: None,
        allowed_effects=frozenset(effects),
    )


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


def test_the_flow_channel_is_refused_outside_an_allowlisted_run(bound, owner, workspace):
    spec = get_read_tool("ha_states")
    with pytest.raises(ReadToolError):
        run_read_tool(spec, workspace=workspace, actor=owner, args={}, channel=CHANNEL_FLOW)
    # A run whose allowlist names another read.
    with _run({("read_tool", "calendar_agenda"), ("connector_read", "calendar_agenda")}):
        with pytest.raises(UnattendedDenied):
            run_read_tool(spec, workspace=workspace, actor=owner, args={}, channel=CHANNEL_FLOW)
    # The connector pipeline refuses the flow channel without a run.
    with pytest.raises(ReadToolError):
        spec.execute(workspace=workspace, actor=owner, args={}, channel=CHANNEL_FLOW)
    # Inside a run that allows the registry read but not the connector guard.
    with _run({("read_tool", "ha_states")}):
        with pytest.raises(UnattendedDenied):
            run_read_tool(spec, workspace=workspace, actor=owner, args={}, channel=CHANNEL_FLOW)
    assert not AuditLog.objects.filter(
        action="connector.read", metadata__channel=CHANNEL_FLOW, metadata__outcome="ok"
    ).exists()


def test_both_pairs_let_the_read_through(bound, owner, workspace):
    spec = get_read_tool("ha_states")
    with _run({("read_tool", "ha_states"), ("connector_read", "ha_states")}):
        result = run_read_tool(
            spec, workspace=workspace, actor=owner, args={"domain": "light"}, channel=CHANNEL_FLOW
        )
    assert "light.salon" in result.text


def test_a_non_opted_read_refuses_the_flow_channel_even_inside_a_run(owner, workspace):
    spec = get_read_tool("mail_read")
    with _run({("read_tool", "mail_read"), ("connector_read", "mail_read")}):
        with pytest.raises(ReadToolError):
            run_read_tool(spec, workspace=workspace, actor=owner, args={}, channel=CHANNEL_FLOW)


def test_inside_an_allowlisted_run_only_the_flow_channel_reaches_the_connector(
    bound, owner, workspace
):
    from connectors.reads import perform_read

    policy = HA.get_tool("ha_states")
    with _run({("read_tool", "ha_states"), ("connector_read", "ha_states")}):
        with pytest.raises(ReadToolError):
            perform_read(HA, policy, workspace=workspace, actor=owner, args={}, channel="web")
