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


POLLABLE = {
    "feed_items": ("items", "link", 20),
    "hn_front_page": ("stories", "id", 30),
    "hn_search": ("stories", "id", 30),
    "todoist_tasks": ("tasks", "id", 50),
    "mail_search": ("messages", "id", 20),
    # Phase 21 D7: the GitHub list reads (reduced by Friday, newest first).
    "github_issues": ("items", "number", 20),
    "github_pull_requests": ("items", "number", 20),
}


def test_exactly_the_first_opt_ins_are_pollable():
    """Phase 20 D5: poll sources are declared by reviewed connector code.
    `calendar_agenda` (no event id in its projection) and the other GitHub reads
    (JSON-in-text, no reduced structure) are left out."""
    from tools.registry import list_read_tool_names

    declared = {
        name: (spec.poll_items.list_path, spec.poll_items.key, spec.poll_items.max_items)
        for name in list_read_tool_names()
        if (spec := get_read_tool(name)).poll_items is not None
    }
    assert declared == POLLABLE
    for name in POLLABLE:
        assert CHANNEL_FLOW in get_read_tool(name).channels
    for name in ("calendar_agenda", "github_ci_status", "mail_read", "todoist_projects"):
        spec = get_read_tool(name)
        assert spec is None or spec.poll_items is None, name


def test_the_manifest_refuses_poll_items_off_a_flow_read_or_off_the_serializer_limit():
    from tools.registry import PollItems

    manifest = google_manifest.MANIFEST
    search = manifest.get_tool("mail_search")
    good = search.poll_items
    for policy in (
        dataclasses.replace(search, flow_read=False),
        dataclasses.replace(manifest.get_tool("mail_read"), poll_items=good),
        dataclasses.replace(manifest.get_tool("mail_send"), poll_items=good),
        dataclasses.replace(search, poll_items=dataclasses.replace(good, max_items=50)),
        dataclasses.replace(search, poll_items=dataclasses.replace(good, limit_arg="query")),
        dataclasses.replace(search, poll_items=dataclasses.replace(good, limit_arg="nope")),
        dataclasses.replace(search, poll_items=dataclasses.replace(good, key="")),
        dataclasses.replace(search, poll_items=dataclasses.replace(good, list_path="a b")),
        dataclasses.replace(search, poll_items=("messages", "id", 20)),
    ):
        with pytest.raises(ValueError):
            validate_manifest(dataclasses.replace(manifest, tools=(policy,)))
    validate_manifest(dataclasses.replace(manifest, tools=(search,)))
    assert good == PollItems(list_path="messages", key="id", max_items=20, limit_arg="max_results")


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
