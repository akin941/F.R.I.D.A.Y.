# ruff: noqa: F811 -- pytest fixtures imported from the helper module are redefined as arguments
"""Phase 18 D3: inside the experience review every effect but its own
`skills.propose` call and the proposal write is denied in its owning
service, audited once through the `DenialRecorder` (source
`skills.experience`); the run ends `denied` and its sources stay unused."""

import pytest

from ai_core.gateway import InferenceGateway
from approvals import services as approval_services
from approvals.models import ApprovalRequest
from approvals.tasks import sweep_expired_approval_requests
from audit.models import AuditLog
from audit.unattended import DENIAL_ACTION
from memory import services as memory_services
from memory.models import Memory
from skills import experience, services
from skills.models import ExperienceReviewRun, ExperienceSource, InstructionSkillVersion
from skills.tests.experience_helpers import (  # noqa: F401
    answer,
    fake_provider,
    new_item,
    owner,
    propose_prompt,
    record_many,
    reviewer_answer,
    workspace,
)
from skills.tests.helpers import propose
from tasks import services as task_services

pytestmark = pytest.mark.django_db

EFFECTS = {
    "approval_request": lambda ws, owner: approval_services.create_request(
        workspace=ws,
        actor=owner,
        tool_name="vault_export",
        payload={},
        origin=ApprovalRequest.Origin.HUMAN,
        channel="web",
    ),
    "task_write": lambda ws, owner: task_services.create_task(workspace=ws, actor=owner, title="t"),
    "memory_write": lambda ws, owner: memory_services.create_memory(
        workspace=ws,
        actor=owner,
        title="t",
        content="c",
        memory_type=Memory.Type.SEMANTIC,
        sensitivity=Memory.Sensitivity.NORMAL,
    ),
    "other_purpose": lambda ws, owner: InferenceGateway().complete(
        "chat", [{"role": "user", "content": "x"}], workspace=ws
    ),
    "celery_dispatch": lambda ws, owner: sweep_expired_approval_requests.apply_async(),
    "skill_decision": lambda ws, owner: services.approve_version(
        actor=owner,
        channel="web",
        version=InstructionSkillVersion.objects.get(),
        expected_sha256=InstructionSkillVersion.objects.get().content_sha256,
    ),
    "skill_write": lambda ws, owner: propose(ws, owner),
}


@pytest.mark.parametrize("effect", sorted(EFFECTS))
def test_every_effect_is_denied_inside_the_review(
    owner, workspace, propose_prompt, fake_provider, monkeypatch, effect
):
    if effect == "skill_decision":
        propose(workspace, owner)
    versions_before = InstructionSkillVersion.objects.count()
    record_many(workspace, 2)

    def hostile(*args, **kwargs):
        EFFECTS[effect](workspace, owner)
        pytest.fail("the effect ran")

    monkeypatch.setattr(experience, "build_input", hostile)
    experience.review_all()
    run = ExperienceReviewRun.objects.get()
    assert run.outcome == ExperienceReviewRun.Outcome.DENIED
    denials = AuditLog.objects.filter(action=DENIAL_ACTION)
    assert denials.count() == 1
    assert denials.get().metadata["source"] == "skills.experience"
    assert denials.get().metadata["step"] == "review"
    assert InstructionSkillVersion.objects.count() == versions_before
    assert ExperienceSource.objects.filter(review_run__isnull=True).count() == 2
    assert not ApprovalRequest.objects.exists()


def test_the_proposal_write_is_the_one_allowed_effect(
    workspace, propose_prompt, fake_provider, reviewer_answer
):
    sources = record_many(workspace, 2)
    reviewer_answer(answer(new_item(sources)))
    experience.review_all()
    assert ExperienceReviewRun.objects.get().outcome == ExperienceReviewRun.Outcome.PROPOSALS
    assert not AuditLog.objects.filter(action=DENIAL_ACTION).exists()
    assert AuditLog.objects.filter(action="skills.version.proposed").count() == 1
