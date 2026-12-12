# ruff: noqa: F811 -- pytest fixtures imported from the skill-mount tests are redefined
"""Phase 18 D4 (ADR-022 decision 3): a learned (`origin=learn`) knowledge
skill is never attached to an implementation job -- its references are
third-party page text, and a coding agent with repo write access would read
them as its own skill files. Refused at the request (the `skill_versions`
field -> 400 `harness.knowledge_skill_not_attachable`, nothing created) and
again at run time (`knowledge_skill_refused`, before the agent starts, no
file written)."""

import pytest

from approvals.models import ApprovalRequest
from core.channels import CHANNEL_WEB
from harness import implementation_execution
from harness.models import HarnessImplementationJob
from harness.services import HarnessKnowledgeSkillNotAttachable, create_harness_implementation_job
from harness.tests.test_skill_mount import (  # noqa: F401 -- pytest fixtures
    BASE,
    _job_with_skill,
    _patch_runner,
    git_push_credential,
    owner,
    repo,
    skill_md,
    workspace,
)
from skills import ports, services
from skills.models import InstructionSkill

pytestmark = pytest.mark.django_db

PAGE = {"references/part-01.md": "Kahve için 15 gram kullan.\n"}


def learned_version(workspace, owner, name="kahve-bilgisi"):
    from skills.skill_md import parse_skill_md

    parsed = parse_skill_md(
        skill_md(name=name, body="Bak: references/part-01.md"),
        references=PAGE,
        third_party_refs=frozenset(PAGE),
    )
    version = services.propose_from_owner(
        actor=owner, channel=CHANNEL_WEB, workspace=workspace, parsed=parsed, origin="learn"
    )
    scan = services.ensure_current_scan(version)
    return services.approve_version(
        actor=owner,
        channel=CHANNEL_WEB,
        version=version,
        expected_sha256=version.content_sha256,
        acknowledged_scan=scan.pk,
    )


def test_the_port_refuses_a_learned_skill(workspace, owner):
    version = learned_version(workspace, owner)
    assert version.skill.origin == InstructionSkill.Origin.LEARN
    with pytest.raises(ports.SkillVersionNotAttachable) as exc:
        ports.get_attachable_versions(workspace=workspace, version_ids=[str(version.id)])
    assert exc.value.reason == "knowledge_skill"
    assert exc.value.version_id == str(version.id)


def test_the_service_refuses_and_creates_nothing(workspace, owner, repo):
    version = learned_version(workspace, owner)
    with pytest.raises(HarnessKnowledgeSkillNotAttachable) as exc:
        create_harness_implementation_job(
            workspace=workspace,
            actor=owner,
            repo=repo,
            goal="add a migration",
            skill_version_ids=[str(version.id)],
        )
    assert exc.value.version_id == str(version.id)
    assert not HarnessImplementationJob.objects.exists()
    assert not ApprovalRequest.objects.exists()


def test_the_skill_versions_field_is_a_400_with_its_own_code(workspace, owner, repo, web_client):
    version = learned_version(workspace, owner)
    response = web_client(owner).post(
        BASE,
        {
            "workspace": str(workspace.id),
            "repo": str(repo.id),
            "goal": "add a migration",
            "skill_versions": [str(version.id)],
        },
        format="json",
    )
    assert response.status_code == 400, response.content
    assert response.json()["code"] == "harness.knowledge_skill_not_attachable"
    assert str(version.id) in response.json()["detail"]
    assert not HarnessImplementationJob.objects.exists()
    assert not ApprovalRequest.objects.exists()


def test_the_run_refuses_a_learned_skill_before_the_agent_starts(
    workspace, owner, repo, monkeypatch, tmp_path
):
    # A job whose attached skill is (now) a learned one -- e.g. requested
    # before this rule: the run fails closed, nothing is mounted.
    job, version = _job_with_skill(workspace, owner, repo)
    InstructionSkill.objects.filter(pk=version.skill_id).update(
        origin=InstructionSkill.Origin.LEARN
    )
    _patch_runner(monkeypatch, str(tmp_path / "w"), changed_files=["x.py"])
    implementation_execution.run_harness_implementation_job(job.id)
    job.refresh_from_db()
    assert job.status == HarnessImplementationJob.Status.FAILED
    assert job.failure_reason == HarnessImplementationJob.FailureReason.KNOWLEDGE_SKILL_REFUSED
    implementation_execution.runner.launch_implementation_container.assert_not_called()
    assert not (tmp_path / "w" / "skills").exists()
