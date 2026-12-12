# ruff: noqa: F811 -- pytest fixtures imported from the test module are redefined as arguments
"""Phase 18 D3: an experience proposal is decided like any other version,
by the owner over the web only -- role x endpoint over the Phase 4
principals and every PAT kind for approve, edit-approve, reject and the
detail view of an `experience` version; nothing else changes on a refusal.
The review adds no endpoint of its own."""

import pytest
from django.urls import Resolver404, resolve

from accounts.models import PersonalAccessToken
from skills import experience
from skills.models import InstructionSkill, InstructionSkillVersion
from skills.tests.experience_helpers import (  # noqa: F401
    answer,
    fake_provider,
    new_item,
    propose_prompt,
    record_many,
    reviewer_answer,
)
from skills.tests.helpers import BASE, skill_text
from skills.tests.test_views import (  # noqa: F401
    firm,
    member,
    owner,
    principals,
    workspace,
)

pytestmark = pytest.mark.django_db

MATRIX = [
    ("owner-web", 200),
    ("kill-switched-owner", 200),
    ("owner-pat-" + PersonalAccessToken.Kind.CLI, 401),
    ("owner-pat-" + PersonalAccessToken.Kind.OPENAI, 401),
    ("owner-pat-" + PersonalAccessToken.Kind.HOOK, 401),
    ("node-secret", 401),
    ("node-voice", 401),
    ("non-owner", 403),
    ("agent", 403),
    ("anonymous", 401),
]

ENDPOINTS = {
    "detail": lambda c, v: c.get(f"{BASE}/{v.skill_id}"),
    "approve": lambda c, v: c.post(
        f"{BASE}/versions/{v.pk}/approve", {"sha256": v.content_sha256}, format="json"
    ),
    "edit-approve": lambda c, v: c.post(
        f"{BASE}/versions/{v.pk}/edit-approve",
        {"sha256": v.content_sha256, "text": skill_text(name=v.name, body="Düzeltilmiş.")},
        format="json",
    ),
    "reject": lambda c, v: c.post(f"{BASE}/versions/{v.pk}/reject", {}, format="json"),
}


@pytest.fixture
def pending(workspace, propose_prompt, fake_provider, reviewer_answer):
    sources = record_many(workspace, 2)
    reviewer_answer(answer(new_item(sources)))
    experience.review_all()
    return InstructionSkillVersion.objects.get(
        proposed_by=InstructionSkillVersion.ProposedBy.EXPERIENCE
    )


def _snapshot():
    return (
        sorted(InstructionSkill.objects.values_list("id", "status", "current_version_id")),
        sorted(InstructionSkillVersion.objects.values_list("id", "decision")),
    )


@pytest.mark.parametrize("endpoint", sorted(ENDPOINTS))
@pytest.mark.parametrize(("principal", "expected"), MATRIX)
def test_role_matrix(principals, pending, endpoint, principal, expected):
    client = principals(principal)
    before = _snapshot()
    response = ENDPOINTS[endpoint](client, pending)
    if expected == 200:
        assert response.status_code in (200, 201), response.content
        if endpoint == "detail":
            versions = response.data["versions"]
            assert any(v["proposed_by"] == "experience" for v in versions)
    else:
        assert response.status_code == expected, response.content
        assert _snapshot() == before


def test_the_review_has_no_endpoint():
    for path in ("/api/v1/skills/experience", "/api/v1/skills/review", "/api/v1/skills/propose"):
        with pytest.raises(Resolver404):
            resolve(path)
