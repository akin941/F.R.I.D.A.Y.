"""Phase 18 D2: preflight `skills_scan` -- every usable skill's current
version's scan under the current `SCANNER_VERSION` is not dangerous; a
missing scan is computed in memory (never stored) and reported WARN "scan
beat behind"; a dangerous one FAILs by skill name and rule id, never text."""

import re

import pytest

from ops import preflight
from skills import scanner, tasks
from skills.models import SkillVersionScan
from skills.tests.helpers import active_skill, make_owner, personal_of

pytestmark = pytest.mark.django_db


def _row():
    return next(r for r in preflight.check_skills() if r.name == "skills_scan")


def test_skills_scan_passes_warns_when_behind_and_fails_on_dangerous(monkeypatch):
    owner = make_owner()
    workspace = personal_of(owner)
    assert (_row().status, _row().detail) == ("pass", "no active skill")
    skill = active_skill(workspace, owner)
    assert _row().status == "pass"
    # A rule bump the beat has not run for: computed in memory, not stored.
    monkeypatch.setattr(scanner, "SCANNER_VERSION", scanner.SCANNER_VERSION + 1)
    before = SkillVersionScan.objects.count()
    row = _row()
    assert row.status == "warn" and "scan beat behind" in row.detail
    assert SkillVersionScan.objects.count() == before
    # A rule that now finds the approved body dangerous.
    monkeypatch.setattr(scanner, "SCANNER_VERSION", scanner.SCANNER_VERSION + 1)
    monkeypatch.setattr(
        scanner, "_DESTRUCTIVE", (*scanner._DESTRUCTIVE, re.compile(r"bir cümlelik özet"))
    )
    row = _row()
    assert row.status == "fail" and "pr-yaz=destructive" in row.detail
    assert "cümlelik" not in row.detail
    assert SkillVersionScan.objects.count() == before
    tasks.scan_usable()
    assert _row().status == "fail"
    skill.refresh_from_db()
    assert skill.status == "active"
