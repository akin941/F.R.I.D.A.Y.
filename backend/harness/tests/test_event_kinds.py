"""Phase 18 D5: `harness.implementation_finished` -- emitted once when an
implementation job becomes terminal, after commit, never on rollback;
attrs `status` only; the subject callbacks scoped by `for_actor()`; and a
structural pin that every terminal transition in the harness emits."""

import re
import uuid
from datetime import timedelta
from pathlib import Path

import pytest
from django.db import transaction
from django.utils import timezone

from accounts.services import register_user
from approvals.models import ApprovalRequest
from core import events
from harness import implementation_execution as impl
from harness.event_kinds import IMPLEMENTATION_FINISHED
from harness.models import HarnessImplementationJob, HarnessRepo
from harness.services import (
    cancel_harness_implementation_job,
    fail_implementation_job_for_gate_a_decision,
)
from workspaces.models import Workspace, WorkspaceMember

pytestmark = pytest.mark.django_db

PASSWORD = "Str0ngDevPass!42"
Status = HarnessImplementationJob.Status


@pytest.fixture
def owner():
    return register_user(email="owner@test.dev", password=PASSWORD, name="Owner")


@pytest.fixture
def workspace(owner):
    return Workspace.objects.get(owner=owner)


@pytest.fixture
def repo(workspace):
    return HarnessRepo.objects.create(
        workspace=workspace,
        name="friday",
        git_url="git@example.com:x/y.git",
        enabled=True,
        test_command="pytest -q",
    )


def make_job(workspace, repo, **overrides):
    fields = {
        "workspace": workspace,
        "repo": repo,
        "goal": "secret goal text",
        "agent": HarnessImplementationJob.Agent.CLAUDE_CODE,
    }
    fields.update(overrides)
    return HarnessImplementationJob.objects.create(**fields)


@pytest.fixture
def received():
    seen = []

    def handler(event):
        seen.append(event)

    events.subscribe(IMPLEMENTATION_FINISHED, handler)
    yield seen
    events.unsubscribe(IMPLEMENTATION_FINISHED, handler)


def statuses(received):
    return [dict(e.attrs) for e in received]


def test_push_success_emits_succeeded_once(
    workspace, repo, received, django_capture_on_commit_callbacks
):
    job = make_job(workspace, repo, status=Status.PUSHING)
    with django_capture_on_commit_callbacks(execute=True):
        impl._finalize_push_success(job)
        impl._finalize_push_success(job)  # no longer pushing: no-op
    assert statuses(received) == [{"status": "succeeded"}]
    event = received[0]
    assert (event.workspace_id, event.subject) == (str(workspace.pk), str(job.pk))


def test_push_failure_and_push_cancel_emit(
    workspace, repo, received, django_capture_on_commit_callbacks
):
    failed = make_job(workspace, repo, status=Status.PUSHING)
    cancelled = make_job(workspace, repo, status=Status.PUSHING)
    with django_capture_on_commit_callbacks(execute=True):
        impl._finalize_push_failure(failed, HarnessImplementationJob.FailureReason.PUSH_FAILED)
        impl._finalize_push_cancelled(cancelled)
    assert [(e.subject, dict(e.attrs)) for e in received] == [
        (str(failed.pk), {"status": "failed"}),
        (str(cancelled.pk), {"status": "cancelled"}),
    ]


def test_the_implementation_failure_path_emits(
    workspace, repo, received, django_capture_on_commit_callbacks
):
    job = make_job(workspace, repo, status=Status.IMPLEMENTING)
    with django_capture_on_commit_callbacks(execute=True):
        impl._fail_and_cleanup(
            job,
            HarnessImplementationJob.FailureReason.RUNNER_ERROR,
            workspace_dir=None,
            removal_confirmed=True,
            started_monotonic=0.0,
            record_usage=False,
        )
    assert statuses(received) == [{"status": "failed"}]


def test_an_owner_cancel_emits_cancelled(
    workspace, owner, repo, received, django_capture_on_commit_callbacks
):
    job = make_job(workspace, repo, status=Status.PENDING_GATE_A, created_by=owner)
    with django_capture_on_commit_callbacks(execute=True):
        cancel_harness_implementation_job(job=job, actor=owner)
    assert statuses(received) == [{"status": "cancelled"}]


def test_a_flag_only_cancel_emits_nothing(
    workspace, owner, repo, received, django_capture_on_commit_callbacks
):
    job = make_job(workspace, repo, status=Status.IMPLEMENTING, created_by=owner)
    with django_capture_on_commit_callbacks(execute=True):
        cancel_harness_implementation_job(job=job, actor=owner)
    assert received == []


def test_a_gate_rejection_emits_failed(
    workspace, owner, repo, received, django_capture_on_commit_callbacks
):
    job = make_job(workspace, repo, status=Status.PENDING_GATE_A, created_by=owner)
    with django_capture_on_commit_callbacks(execute=True):
        fail_implementation_job_for_gate_a_decision(
            job.pk, decision_status=ApprovalRequest.Status.REJECTED
        )
    assert statuses(received) == [{"status": "failed"}]


def test_the_stale_recovery_claim_emits(
    workspace, repo, received, django_capture_on_commit_callbacks
):
    job = make_job(
        workspace,
        repo,
        status=Status.IMPLEMENTING,
        started_at=timezone.now() - timedelta(days=1),
    )
    with django_capture_on_commit_callbacks(execute=True):
        assert impl._claim_stale_implementing_job(job.pk, timezone.now()) is not None
        assert impl._claim_stale_implementing_job(job.pk, timezone.now()) is None
    assert statuses(received) == [{"status": "failed"}]


def test_a_rolled_back_transition_fires_nothing(
    workspace, repo, received, django_capture_on_commit_callbacks
):
    job = make_job(workspace, repo, status=Status.PUSHING)
    with django_capture_on_commit_callbacks(execute=True):
        with pytest.raises(RuntimeError):
            with transaction.atomic():
                impl._finalize_push_success(job)
                raise RuntimeError("roll back")
    assert received == []
    job.refresh_from_db()
    assert job.status == Status.PUSHING


def test_a_handler_error_never_breaks_the_transition(
    workspace, repo, django_capture_on_commit_callbacks
):
    def broken(event):
        raise RuntimeError("boom")

    events.subscribe(IMPLEMENTATION_FINISHED, broken)
    job = make_job(workspace, repo, status=Status.PUSHING)
    try:
        with django_capture_on_commit_callbacks(execute=True):
            impl._finalize_push_success(job)
    finally:
        events.unsubscribe(IMPLEMENTATION_FINISHED, broken)
    job.refresh_from_db()
    assert job.status == Status.SUCCEEDED


_TERMINAL_ASSIGNMENT = re.compile(
    r"^\s+locked\.status = (?:\(\s*$|HarnessImplementationJob\.Status\."
    r"(?:SUCCEEDED|FAILED|CANCELLED)\s*$)",
    re.MULTILINE,
)


@pytest.mark.parametrize("module", ["services.py", "implementation_execution.py"])
def test_every_terminal_transition_emits(module):
    """A structural pin: each terminal `locked.status = ...` write in the
    harness is followed by one `emit_implementation_finished(locked)`, so a
    new terminal path cannot silently skip the event."""
    source = (Path(impl.__file__).parent / module).read_text()
    terminal = _TERMINAL_ASSIGNMENT.findall(source)
    emits = source.count("emit_implementation_finished(locked)")
    assert terminal and emits == len(terminal)


def test_subjects_are_unfinished_jobs_labelled_by_repo(workspace, owner, repo):
    running = make_job(workspace, repo, status=Status.IMPLEMENTING)
    make_job(workspace, repo, status=Status.SUCCEEDED)
    assert events.list_subjects(IMPLEMENTATION_FINISHED, workspace, owner) == [
        (str(running.pk), "Uygulama: friday")  # the repo name, never the goal
    ]
    outsider = register_user(email="out@test.dev", password=PASSWORD, name="Out")
    assert events.list_subjects(IMPLEMENTATION_FINISHED, workspace, outsider) == []


def test_validate_is_scoped_by_for_actor(workspace, owner, repo):
    job = make_job(workspace, repo)
    firm = Workspace.objects.create(name="Acme", type=Workspace.Type.COMPANY, owner=owner)
    WorkspaceMember.objects.create(workspace=firm, user=owner, role=WorkspaceMember.Role.OWNER)
    firm_repo = HarnessRepo.objects.create(
        workspace=firm, name="acme", git_url="git@example.com:a/b.git", enabled=True
    )
    foreign = make_job(firm, firm_repo)
    outsider = register_user(email="out@test.dev", password=PASSWORD, name="Out")
    assert events.validate_subject(IMPLEMENTATION_FINISHED, workspace, owner, str(job.pk))
    assert not events.validate_subject(IMPLEMENTATION_FINISHED, workspace, owner, str(foreign.pk))
    assert not events.validate_subject(IMPLEMENTATION_FINISHED, workspace, outsider, str(job.pk))
    assert not events.validate_subject(IMPLEMENTATION_FINISHED, workspace, owner, str(uuid.uuid4()))
