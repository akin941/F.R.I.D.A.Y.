"""Phase 18 closeout (D8): `skills_learning` -- the go/no-go share of
experience + learn proposals the owner accepted over the last 14 days
(approved, or approved after an owner edit; rejected counts as decided; a
proposal superseded by a newer machine proposal is not counted), an
informational WARN under 50 % once >= 6 are decided, never a FAIL -- and
`events_registry` (every v1 `core.events` kind registered with its
callbacks and a subscriber, else WARN). Read-only: no model call, nothing
stored, counts and kind names only (no skill name, no text)."""

from datetime import timedelta

import pytest
from django.utils import timezone

from ai_core.models import ModelUsage
from core import events
from ops import preflight
from ops.preflight import PASS, WARN
from skills.models import InstructionSkillVersion
from skills.tests.helpers import make_owner, personal_of, propose, skill_text

pytestmark = pytest.mark.django_db

Version = InstructionSkillVersion


@pytest.fixture
def owner(db):
    return make_owner()


@pytest.fixture
def workspace(owner):
    return personal_of(owner)


def _proposal(
    workspace, owner, index, *, decision, proposed_by=Version.ProposedBy.EXPERIENCE, days_ago=1
):
    """A machine proposal with its decision written straight to the row
    (the lifecycle itself is tested in `skills`)."""
    version = propose(workspace, owner, skill_text(name=f"gizli-beceri-{index}"))
    Version.objects.filter(pk=version.pk).update(
        proposed_by=proposed_by,
        decision=decision,
        decided_at=timezone.now() - timedelta(days=days_ago),
    )
    return version


def _row():
    (row,) = [r for r in preflight.check_skills() if r.name == "skills_learning"]
    return row


def test_registered_in_the_skills_check_and_the_events_check():
    assert ("skills", preflight.check_skills) in preflight.CHECKS
    names = [name for name, _ in preflight.CHECKS]
    assert names.index("events") == names.index("intents") + 1
    assert ("events", preflight.check_events) in preflight.CHECKS


def test_nothing_decided_is_a_pass_with_the_threshold_named():
    row = _row()
    assert row.status == PASS
    assert row.detail == (
        "0 of 0 experience/learn proposal(s) accepted (last 14 days); "
        "the go/no-go needs >= 6 decided"
    )
    assert not ModelUsage.objects.exists()


def test_under_six_decided_never_warns(owner, workspace):
    for index in range(5):
        _proposal(workspace, owner, index, decision=Version.Decision.REJECTED)
    row = _row()
    assert row.status == PASS and row.detail.startswith("0 of 5 ")


def test_under_half_of_six_or_more_is_an_informational_warn(owner, workspace):
    for index in range(2):
        _proposal(workspace, owner, index, decision=Version.Decision.APPROVED)
    for index in range(2, 7):
        _proposal(
            workspace,
            owner,
            index,
            decision=Version.Decision.REJECTED,
            proposed_by=Version.ProposedBy.LEARN,
        )
    row = _row()
    assert row.status == WARN
    assert row.detail == (
        "2 of 7 experience/learn proposal(s) accepted (29%, last 14 days): under the 50% go/no-go"
    )
    assert "gizli-beceri" not in row.detail


def test_half_or_more_passes_and_owner_edits_count_as_accepted(owner, workspace):
    for index in range(3):
        _proposal(workspace, owner, index, decision=Version.Decision.APPROVED)
    for index in range(3, 6):
        _proposal(workspace, owner, index, decision=Version.Decision.REJECTED)
    # A proposal the owner edited and approved: accepted.
    edited = _proposal(workspace, owner, 6, decision=Version.Decision.SUPERSEDED)
    owner_edit = propose(workspace, owner, skill_text(name="gizli-beceri-6", body="Düzeltildi."))
    Version.objects.filter(pk=owner_edit.pk).update(
        decision=Version.Decision.APPROVED,
        decided_at=timezone.now(),
        provenance={"edited_from": str(edited.pk), "edited_from_sha256": edited.content_sha256},
    )
    # Superseded by a newer machine proposal: never decided by the owner.
    _proposal(workspace, owner, 7, decision=Version.Decision.SUPERSEDED)
    assert preflight.skills_learning_counts() == (4, 7)
    row = _row()
    assert row.status == PASS
    assert row.detail == "4 of 7 experience/learn proposal(s) accepted (57%, last 14 days)"


def test_owner_curator_and_old_decisions_are_outside_the_measure(owner, workspace):
    for index in range(6):
        _proposal(workspace, owner, index, decision=Version.Decision.REJECTED, days_ago=15)
    for index in range(6, 12):
        _proposal(
            workspace,
            owner,
            index,
            decision=Version.Decision.REJECTED,
            proposed_by=Version.ProposedBy.CURATOR,
        )
    assert preflight.skills_learning_counts() == (0, 0)
    assert _row().status == PASS


# --- events_registry ------------------------------------------------------------


def _events_row():
    (row,) = preflight.check_events()
    assert row.name == "events_registry"
    return row


def test_the_shipped_registry_passes():
    row = _events_row()
    assert row.status == PASS
    assert row.detail.startswith(f"{len(preflight.EVENTS_V1_KINDS)} event kind(s) registered")
    assert {k.name for k in events.list_kinds()} >= set(preflight.EVENTS_V1_KINDS)


def test_a_kind_without_a_subscriber_warns(monkeypatch):
    real = events.subscribers
    monkeypatch.setattr(
        events, "subscribers", lambda name: [] if name == "nodes.came_online" else real(name)
    )
    row = _events_row()
    assert row.status == WARN and row.detail == "no subscriber: nodes.came_online"


def test_a_missing_v1_kind_warns(monkeypatch):
    kinds = [k for k in events.list_kinds() if k.name != "flows.run_finished"]
    monkeypatch.setattr(events, "list_kinds", lambda: kinds)
    row = _events_row()
    assert row.status == WARN and row.detail == "not registered: flows.run_finished"
