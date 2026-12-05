# ruff: noqa: F811 -- pytest fixtures imported from the helper modules are redefined as arguments
"""Phase 18 D4: inside a learn job every effect but its own `skills.learn`
call and the proposal write is denied in its owning service, audited once
through the `DenialRecorder` (source `skills.learn`); the job ends
`denied`, nothing is proposed and its text is deleted."""

import pytest

from approvals.models import ApprovalRequest
from audit.models import AuditLog
from audit.unattended import DENIAL_ACTION
from skills import learn
from skills.models import InstructionSkillVersion, SkillLearnJob
from skills.tests.helpers import propose
from skills.tests.learn_helpers import (  # noqa: F401
    answer,
    fake_provider,
    learn_prompt,
    learner_answer,
    owner,
    start,
    workspace,
)
from skills.tests.test_experience_unattended import EFFECTS

pytestmark = pytest.mark.django_db

LEARN_EFFECTS = {
    **EFFECTS,
    "skill_learn": lambda ws, owner: start(ws, owner),
}


@pytest.mark.parametrize("effect", sorted(LEARN_EFFECTS))
def test_every_effect_is_denied_inside_the_learn_job(
    owner, workspace, learn_prompt, fake_provider, monkeypatch, effect
):
    if effect == "skill_decision":
        propose(workspace, owner)
    versions_before = InstructionSkillVersion.objects.count()
    job = start(workspace, owner)

    def hostile(*args, **kwargs):
        LEARN_EFFECTS[effect](workspace, owner)
        pytest.fail("the effect ran")

    monkeypatch.setattr(learn, "build_input", hostile)
    job = learn.build(job.pk)
    assert job.outcome == SkillLearnJob.Outcome.DENIED
    denials = AuditLog.objects.filter(action=DENIAL_ACTION)
    assert denials.count() == 1
    assert denials.get().metadata["source"] == "skills.learn"
    assert denials.get().metadata["step"] == "learn"
    assert InstructionSkillVersion.objects.count() == versions_before
    assert SkillLearnJob.objects.count() == 1
    assert job.source_texts == []
    assert not ApprovalRequest.objects.exists()


def test_the_proposal_write_is_the_one_allowed_effect(
    owner, workspace, learn_prompt, fake_provider, learner_answer
):
    learner_answer(answer())
    job = learn.build(start(workspace, owner).pk)
    assert job.outcome == SkillLearnJob.Outcome.PROPOSED
    assert not AuditLog.objects.filter(action=DENIAL_ACTION).exists()
    assert AuditLog.objects.filter(action="skills.version.proposed").count() == 1
