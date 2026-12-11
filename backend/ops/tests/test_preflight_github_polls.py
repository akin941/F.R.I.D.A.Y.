"""Phase 21 D10 (branch 3): preflight `connectors_github_polls` (stored
state only, no network), the `flows_polls` WARN for `poll_rate_limited`,
and the owner-gated `--github-probe` (`FRIDAY_OWNER_PROBE=1` + TTY + `yes`):
without the gate it calls nothing; with it, exactly one `perPage=1` read.
The fake `github-mcp-server` records every call; nothing leaves the
process."""

import functools
import io
from datetime import timedelta
from io import StringIO

import pytest
from django.core.management import call_command
from django.utils import timezone

from accounts.services import register_user
from audit.models import AuditLog
from connectors.models import ConnectorBinding
from connectors.services import set_binding_enabled
from connectors.tests import fakes
from core.channels import CHANNEL_WEB
from flows import services as flow_services
from flows.models import FlowPollState
from harness.models import HarnessRepo
from ops import preflight
from ops.preflight import FAIL, PASS, WARN
from workspaces.models import Workspace

pytestmark = pytest.mark.django_db

ISSUES = {"owner": "acme", "repo": "app", "perPage": 5}


class FakeStdin(io.StringIO):
    def __init__(self, text, *, tty):
        super().__init__(text)
        self._tty = tty

    def isatty(self):
        return self._tty


@pytest.fixture
def owner(db):
    user = register_user(email="owner@test.dev", password="Str0ngDevPass!42", name="Owner")
    user.is_owner = True
    user.save()
    return user


@pytest.fixture
def workspace(owner):
    return Workspace.objects.get(owner=owner, type=Workspace.Type.PERSONAL)


@pytest.fixture
def gh(monkeypatch, owner, workspace, django_capture_on_commit_callbacks):
    monkeypatch.delenv("FRIDAY_OWNER_PROBE", raising=False)
    state = fakes.install_github(monkeypatch, fakes.GithubServerState())
    HarnessRepo.objects.create(
        workspace=workspace, name="app", git_url="https://github.com/acme/app"
    )
    with django_capture_on_commit_callbacks(execute=True):
        set_binding_enabled(
            workspace=workspace,
            actor=owner,
            connector="github",
            enabled=True,
            channel=CHANNEL_WEB,
        )
    state.issues = [fakes.graphql_issue(n, fakes.iso(timezone.now())) for n in (3, 2, 1)]
    state.calls.clear()
    return state


def approved_poll(owner, workspace, tool="github_issues", args=None):
    flow = flow_services.create_flow(
        actor=owner,
        workspace=workspace,
        channel=CHANNEL_WEB,
        name="GitHub",
        definition={
            "schema": 1,
            "trigger": {"kind": "poll", "tool": tool, "args": args or ISSUES, "every_minutes": 5},
            "steps": [{"id": "n", "kind": "notify", "text": "{{ input.count }}"}],
        },
    )
    version = flow.versions.get()
    preview = flow_services.preview_version(version, actor=owner)
    assert preview["approvable"], preview["problems"]
    flow_services.approve_version(
        version,
        actor=owner,
        channel=CHANNEL_WEB,
        sha256=version.sha256,
        allowlist_hash=preview["allowlist_hash"],
    )
    return flow


def row(name):
    rows = {r.name: r for r in preflight.check_connectors()}
    return rows[name]


def set_status(tool, status):
    binding = ConnectorBinding.objects.get(connector="github")
    binding.last_health["tools"][tool] = status
    binding.save(update_fields=["last_health"])


# --- connectors_github_polls ----------------------------------------------------


def test_no_github_poll_passes(gh):
    result = row("connectors_github_polls")
    assert (result.status, result.detail) == (PASS, "no GitHub poll trigger")


def test_pinned_github_polls_pass(gh, owner, workspace):
    approved_poll(owner, workspace)
    approved_poll(owner, workspace, "github_pull_requests", {"owner": "acme", "repo": "app"})
    result = row("connectors_github_polls")
    assert result.status == PASS and "2 GitHub poll trigger(s)" in result.detail
    assert gh.calls == []  # state only


@pytest.mark.parametrize(
    ("status", "expected", "words"),
    [
        ("unchecked", WARN, "owner step"),
        ("mismatch", FAIL, "record the live schema"),
        ("missing", FAIL, "record the live schema"),
    ],
)
def test_the_stored_pin_status_decides(gh, owner, workspace, status, expected, words):
    flow = approved_poll(owner, workspace)
    set_status("github_issues", status)
    result = row("connectors_github_polls")
    assert result.status == expected and words in result.detail
    assert f"flow:{str(flow.pk)[:8]} (github_issues: {status})" in result.detail
    assert "acme" not in result.detail and "GitHub" not in result.detail.split(":")[0]
    assert gh.calls == []


def test_a_disabled_binding_is_an_owner_step(gh, owner, workspace):
    approved_poll(owner, workspace)
    ConnectorBinding.objects.filter(connector="github").update(enabled=False)
    result = row("connectors_github_polls")
    assert result.status == WARN and "binding_off" in result.detail


def test_no_github_url_fails(gh, owner, workspace, monkeypatch):
    approved_poll(owner, workspace)
    monkeypatch.delenv("GITHUB_MCP_URL")
    result = row("connectors_github_polls")
    assert result.status == FAIL and "GITHUB_MCP_URL" in result.detail


# --- flows_polls: the rate-limit WARN -------------------------------------------


def test_flows_polls_warns_on_a_rate_limited_poll_with_its_next_allowed_time(
    gh, owner, workspace, settings
):
    flow = approved_poll(owner, workspace)
    polled = timezone.now() - timedelta(minutes=10)
    FlowPollState.objects.create(
        workspace=workspace,
        flow=flow,
        source_sha256="0" * 64,
        seen=[],
        baselined_at=polled,
        last_polled_at=polled,
        last_outcome="poll_rate_limited",
    )
    rows = {r.name: r for r in preflight.check_flows()}
    result = rows["flows_polls"]
    until = polled + timedelta(minutes=settings.FLOWS_POLL_RATE_LIMIT_BACKOFF_MINUTES)
    assert result.status == WARN, result.detail
    assert "rate-limited" in result.detail and until.isoformat() in result.detail
    assert "not polled within" not in result.detail  # waiting is not "late"


def test_flows_polls_measures_a_stale_rate_limit_from_the_real_last_poll(
    gh, owner, workspace, settings
):
    """Once the next allowed poll has passed, lateness counts from
    `last_polled_at` (65 min ago), not from `until` (5 min ago, within
    2 x the 5-minute interval, which would hide a stuck beat)."""
    settings.FLOWS_POLL_RATE_LIMIT_BACKOFF_MINUTES = 60
    flow = approved_poll(owner, workspace)
    polled = timezone.now() - timedelta(minutes=65)
    FlowPollState.objects.create(
        workspace=workspace,
        flow=flow,
        source_sha256="0" * 64,
        seen=[],
        baselined_at=polled,
        last_polled_at=polled,
        last_outcome="poll_rate_limited",
    )
    result = {r.name: r for r in preflight.check_flows()}["flows_polls"]
    assert result.status == WARN, result.detail
    assert "rate-limited" in result.detail
    assert "not polled within" in result.detail


# --- --github-probe ---------------------------------------------------------------


@pytest.fixture
def only_probe(monkeypatch):
    monkeypatch.setattr(
        preflight, "run_preflight", functools.partial(preflight.run_preflight, checks=())
    )


def _run(*args):
    out = StringIO()
    call_command("preflight", *args, stdout=out)
    return out.getvalue().splitlines()


def test_the_probe_without_the_gate_calls_nothing(gh, only_probe, monkeypatch):
    monkeypatch.setattr("sys.stdin", FakeStdin("yes\n", tty=True))
    lines = _run("--github-probe")
    assert f"WARN  github_probe  {preflight.GITHUB_PROBE_SKIPPED}" in lines
    assert gh.calls == []
    assert not AuditLog.objects.filter(action="connector.read").exists()


@pytest.mark.parametrize(("answer", "tty"), [("yes\n", False), ("no\n", True), ("", True)])
def test_the_probe_needs_every_part_of_the_gate(gh, only_probe, monkeypatch, answer, tty):
    monkeypatch.setenv("FRIDAY_OWNER_PROBE", "1")
    monkeypatch.setattr("sys.stdin", FakeStdin(answer, tty=tty))
    lines = _run("--github-probe")
    assert f"WARN  github_probe  {preflight.GITHUB_PROBE_SKIPPED}" in lines
    assert gh.calls == []


@pytest.mark.parametrize("extra", [(), ("--no-model-calls",)])
def test_the_gated_probe_makes_exactly_one_per_page_one_read(gh, only_probe, monkeypatch, extra):
    monkeypatch.setenv("FRIDAY_OWNER_PROBE", "1")
    monkeypatch.setattr("sys.stdin", FakeStdin("yes\n", tty=True))
    lines = _run("--github-probe", *extra)
    assert any("github probe: one github_issues read" in line for line in lines)
    assert "PASS  github_probe  outcome ok; 1 item(s)" in lines
    assert gh.calls == [
        (
            "list_issues",
            {
                "owner": "acme",
                "repo": "app",
                "state": "OPEN",
                "perPage": 1,
                "orderBy": "CREATED_AT",
                "direction": "DESC",
            },
        )
    ]
    (read,) = AuditLog.objects.filter(action="connector.read")
    assert read.metadata["channel"] == CHANNEL_WEB and read.metadata["outcome"] == "ok"
    assert not any("Issue" in line or "acme" in line for line in lines)


def test_the_gated_probe_reports_a_closed_failure_code(gh, only_probe, monkeypatch):
    monkeypatch.setenv("FRIDAY_OWNER_PROBE", "1")
    monkeypatch.setattr("sys.stdin", FakeStdin("yes\n", tty=True))
    gh.list_error_text = "API rate limit exceeded for user ID 1."
    with pytest.raises(SystemExit):
        _run("--github-probe")
    assert len(gh.calls) == 1


def test_the_probe_without_a_registered_repo_calls_nothing(gh, only_probe, monkeypatch):
    HarnessRepo.objects.all().delete()
    monkeypatch.setenv("FRIDAY_OWNER_PROBE", "1")
    monkeypatch.setattr("sys.stdin", FakeStdin("yes\n", tty=True))
    lines = _run("--github-probe")
    assert "WARN  github_probe  no registered github.com repository" in lines
    assert gh.calls == []


def test_run_preflight_never_probes_github(gh):
    """The probe is a `manage.py preflight --github-probe` row only: the
    default checks (agents, CI, `make preflight`) never call GitHub."""
    names = {name for name, _ in preflight.CHECKS}
    assert "github_probe" not in names
    preflight.check_connectors()
    assert gh.calls == []
