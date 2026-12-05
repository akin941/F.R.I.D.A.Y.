# ruff: noqa: F811 -- pytest fixtures imported from the fixture modules are redefined as arguments
"""Phase 18 D2: the chat path only **reads** the latest stored scan.

- a skill whose current version's latest scan is `dangerous` (a rule bump
  after approval) is never a matcher candidate, and a forced `/skill <name>`
  answers Friday's blocked template (linking `/skills/<id>`) with no chat
  completion and no skill text;
- a missing scan does not block;
- the hot path never scans (the scanner raising changes nothing)."""

import pytest

from assistant.services import create_conversation
from assistant.tests.skill_fixtures import (  # noqa: F401 -- fixtures
    chat_report,
    make_active_skill,
    match_prompt,
    matcher_answer,
    recorder,
    usage_purposes,
)
from assistant.tests.wake_fixtures import (  # noqa: F401 -- fixtures
    chat_setup,
    chat_turn,
    owner,
    personal,
    reply_text,
)
from skills import scanner
from skills.models import SkillVersionScan

pytestmark = pytest.mark.django_db


@pytest.fixture
def setup(chat_setup, match_prompt):
    return None


@pytest.fixture
def conversation(owner, personal):
    return create_conversation(workspace=personal, actor=owner)


@pytest.fixture
def client(web_client, owner):
    return web_client(owner)


def _block(skill):
    """The skill's current version re-scanned dangerous under newer rules
    (what the `scan_usable` beat writes after a rule bump)."""
    SkillVersionScan.objects.create(
        workspace=skill.workspace,
        version=skill.current_version,
        scanner_version=scanner.SCANNER_VERSION + 1,
        verdict="dangerous",
        findings=[
            {
                "rule": "destructive",
                "severity": "dangerous",
                "file": "SKILL.md",
                "line": 5,
                "excerpt": "x",
            }
        ],
    )


def _no_scans(monkeypatch):
    def refuse(*args, **kwargs):
        raise AssertionError("the chat path scanned")

    monkeypatch.setattr(scanner, "scan", refuse)


def test_the_matcher_skips_a_dangerous_current_version(
    setup, client, conversation, owner, personal, recorder, matcher_answer, monkeypatch
):
    blocked = make_active_skill(personal, owner)
    make_active_skill(personal, owner, name="toplanti", description="Toplantı notu.")
    _block(blocked)
    _no_scans(monkeypatch)
    matcher_answer('{"skill": "pr-yaz"}')
    chat_turn(client, conversation, "Şu PR için açıklama yaz")
    candidates = recorder.for_purpose("skills.match")[-1]["messages"][0]["content"]
    assert "toplanti" in candidates and "pr-yaz" not in candidates
    # The model named the blocked skill anyway: unknown, nothing injected.
    assert chat_report()["skills_match"]["outcome"] == "unknown_name"
    assert "<skill" not in recorder.for_purpose("chat")[-1]["messages"][0]["content"]


def test_all_skills_blocked_means_no_match_call(
    setup, client, conversation, owner, personal, recorder, monkeypatch
):
    _block(make_active_skill(personal, owner))
    _no_scans(monkeypatch)
    chat_turn(client, conversation, "Merhaba")
    assert "skills.match" not in usage_purposes()
    assert chat_report()["skills_match"]["outcome"] == "scan_blocked"


def test_a_forced_skill_prefix_honours_a_dangerous_scan(
    setup, client, conversation, owner, personal, recorder, monkeypatch
):
    skill = make_active_skill(personal, owner)
    _block(skill)
    _no_scans(monkeypatch)
    events = chat_turn(client, conversation, "/skill pr-yaz şu değişiklik için yaz")
    text = reply_text(events)
    assert "güvenlik taramasında" in text and f"/skills/{skill.pk}" in text
    # Friday's template: no chat completion, no match call, no skill text.
    assert "chat" not in usage_purposes()
    assert "skills.match" not in usage_purposes()
    assert not recorder.for_purpose("chat")
    skill.refresh_from_db()
    assert skill.use_count == 0


def test_a_missing_scan_does_not_block(
    setup, client, conversation, owner, personal, recorder, monkeypatch
):
    skill = make_active_skill(personal, owner)
    SkillVersionScan.objects.filter(version=skill.current_version).delete()
    assert not SkillVersionScan.objects.filter(version=skill.current_version).exists()
    _no_scans(monkeypatch)
    chat_turn(client, conversation, "/skill pr-yaz yaz")
    assert '<skill name="pr-yaz"' in recorder.for_purpose("chat")[-1]["messages"][0]["content"]


def test_a_newer_clean_scan_unblocks(setup, client, conversation, owner, personal, recorder):
    skill = make_active_skill(personal, owner)
    _block(skill)
    SkillVersionScan.objects.create(
        workspace=skill.workspace,
        version=skill.current_version,
        scanner_version=scanner.SCANNER_VERSION + 2,
        verdict="clean",
        findings=[],
    )
    chat_turn(client, conversation, "/skill pr-yaz yaz")
    assert chat_report()["skills_match"]["outcome"] == "forced"
