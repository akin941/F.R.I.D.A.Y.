# ruff: noqa: F811 -- pytest fixtures imported from wake_fixtures are redefined as arguments
"""Phase 7b D4 (ADR-027 decision 2): the `workshop.design` voice route.

- the matcher against the vectors file (Turkish and English, hits and
  misses, wake prefix and fillers);
- through the chat view with the fake provider: a web `voice` turn and a
  `node_voice` turn saying "Friday, bana bir saat mekanizması tasarla" ->
  the fixed reply, a `handoff` message, one `WorkshopDraft`, zero
  `ModelUsage` rows and zero `WorkshopCall` rows; the web turn's SSE event
  is `kind: "handoff"`, the node turn gets the reply only;
- typed, non-owner and company-workspace turns are not routed (the router
  runs; no draft); the 21st live draft and an over-long request get a
  fixed reply and no draft; the cap degrading the route runs no commit;
- WORKSHOP_VOICE_ROUTE=false -> not registered;
- the draft text never reaches an audit row or a log line."""

import json
import logging
from pathlib import Path

import pytest
from django.apps import apps as django_apps

from accounts.tests.node_voice_helpers import bearer, mint_token, pair_node
from ai_core.models import ModelUsage
from apps.modules.workshop import voice_route
from apps.modules.workshop.models import WorkshopCall, WorkshopDraft
from assistant import extensions
from assistant.models import Message
from assistant.services import create_conversation
from assistant.tests.wake_fixtures import (  # noqa: F401 -- fixtures
    chat_setup,
    chat_turn,
    firm,
    member,
    owner,
    personal,
    reply_text,
)
from audit.models import AuditLog
from workspaces.models import WorkspaceMember

pytestmark = pytest.mark.django_db

VECTORS = json.loads(
    (Path(__file__).resolve().parent / "fixtures" / "voice_route_vectors.json").read_text(
        encoding="utf-8"
    )
)["vectors"]
ASK = "Friday, bana bir saat mekanizması tasarla"
PREFILL = "bana bir saat mekanizması tasarla"


def _purposes():
    return set(ModelUsage.objects.values_list("purpose", flat=True))


def _drafts(events):
    return [event for event in events if event["type"] == "draft"]


def _user(conversation):
    return Message.objects.get(conversation=conversation, role="user")


@pytest.fixture
def web_conversation(owner, personal):
    return create_conversation(workspace=personal, actor=owner)


@pytest.fixture
def web_voice(chat_setup, web_client, owner, web_conversation):
    def turn(text, **body):
        return chat_turn(
            web_client(owner), web_conversation, text, **{"input_mode": "voice", **body}
        )

    return turn


# --- the matcher -------------------------------------------------------------------


def test_the_vectors_file_is_broad_enough():
    hits = [row for row in VECTORS if row["hit"]]
    misses = [row for row in VECTORS if not row["hit"]]
    assert len(VECTORS) >= 30 and len(hits) >= 10 and len(misses) >= 10
    by_input = {row["input"]: row["hit"] for row in VECTORS}
    for miss in ("bana bir logo tasarla", "bir sunum tasarla", "design a logo", "design an email"):
        assert by_input[miss] is False
    assert by_input["atölyede bir kutu yap"] is True
    assert by_input[ASK] is True


@pytest.mark.parametrize("row", VECTORS, ids=lambda row: row["input"] or "<empty>")
def test_matcher_vectors(row):
    assert voice_route.matches(row["input"]) is row["hit"]


@pytest.mark.parametrize(
    ("content", "expected"),
    [
        (ASK, PREFILL),
        ("Hey Friday, Bana Bir Kutu Tasarla!", "Bana Bir Kutu Tasarla!"),
        ("hey friday: atölyede bir kutu yap", "atölyede bir kutu yap"),
        ("FRIDAY — design a clock.", "design a clock."),
        ("bana friday için bir kutu tasarla", "bana friday için bir kutu tasarla"),
        ("Fridayish kutu tasarla", "Fridayish kutu tasarla"),
    ],
)
def test_the_prefill_keeps_the_owner_s_words(content, expected):
    assert voice_route.prefill_text(content) == expected


def test_the_route_is_registered_as_a_proposal_with_its_page_and_label():
    route = extensions.get_wake_route(voice_route.ROUTE_NAME)
    assert route is voice_route.ROUTE
    assert route.effect == "proposal" and route.extra_effects == ()
    assert route.matched_by_code and route.default_phrases == ()
    assert route.handoff_pages == ("/workshop",)
    assert route.handoff_labels == ("Atölyede aç",)


def test_the_setting_off_unregisters_the_route(settings):
    settings.WORKSHOP_VOICE_ROUTE = False
    try:
        django_apps.get_app_config("workshop").ready()
        assert extensions.get_wake_route(voice_route.ROUTE_NAME) is None
    finally:
        settings.WORKSHOP_VOICE_ROUTE = True
        voice_route.sync_registration()
    assert extensions.get_wake_route(voice_route.ROUTE_NAME) is voice_route.ROUTE


# --- through the chat view -----------------------------------------------------------


def test_a_web_voice_turn_drafts_and_calls_nothing(web_voice, web_conversation, owner, personal):
    events = web_voice(ASK)
    assert reply_text(events) == voice_route.REPLY
    draft = WorkshopDraft.objects.get()
    assert (draft.workspace, draft.created_by, draft.source) == (personal, owner, "voice")
    assert draft.text == PREFILL
    assert draft.opened_at is draft.used_at is draft.dismissed_at is None
    [event] = _drafts(events)
    assert event == {
        "type": "draft",
        "kind": "handoff",
        "page": "/workshop",
        "draft_id": str(draft.pk),
        "label": "Atölyede aç",
    }
    user = _user(web_conversation)
    assert (user.intent, user.route) == ("handoff", "workshop.design")
    assert user.intent_payload == {
        "route": "workshop.design",
        "page": "/workshop",
        "draft_id": str(draft.pk),
        "label": "Atölyede aç",
    }
    assert user.content == ASK  # the owner's words stay in the conversation
    assert not ModelUsage.objects.exists()
    assert not WorkshopCall.objects.exists()


def test_a_node_voice_turn_drafts_and_gets_the_reply_only(chat_setup, owner, personal):
    _, secret = pair_node(owner)
    client = bearer(mint_token(secret))
    live = create_conversation(workspace=personal, actor=owner, channel="node_voice")
    events = chat_turn(client, live, ASK)
    assert reply_text(events) == voice_route.REPLY
    assert _drafts(events) == []  # a node has no screen
    draft = WorkshopDraft.objects.get()
    assert draft.source == "node_voice" and draft.text == PREFILL
    user = _user(live)
    assert user.intent == "handoff" and user.channel == "node_voice"
    assert user.intent_payload["draft_id"] == str(draft.pk)
    assert not ModelUsage.objects.exists()
    assert not WorkshopCall.objects.exists()


def test_the_same_words_typed_are_not_routed(chat_setup, web_client, owner, web_conversation):
    events = chat_turn(web_client(owner), web_conversation, ASK)
    assert "router.intent" in _purposes()
    assert _drafts(events) == []
    assert not WorkshopDraft.objects.exists()
    assert not WorkshopCall.objects.exists()


def test_a_non_owner_voice_turn_is_not_routed(chat_setup, web_client, member, personal):
    WorkspaceMember.objects.get_or_create(
        workspace=personal, user=member, defaults={"role": WorkspaceMember.Role.MEMBER}
    )
    from assistant.models import Conversation

    conversation = Conversation.objects.create(workspace=personal, created_by=member)
    chat_turn(web_client(member), conversation, ASK, input_mode="voice")
    assert not WorkshopDraft.objects.exists()


def test_a_company_workspace_is_a_miss(chat_setup, web_client, owner, firm):
    conversation = create_conversation(workspace=firm, actor=owner)
    events = chat_turn(web_client(owner), conversation, ASK, input_mode="voice")
    assert "router.intent" in _purposes()
    assert reply_text(events) != voice_route.REPLY
    assert _drafts(events) == []
    assert not WorkshopDraft.objects.exists()
    assert _user(conversation).route is None


def test_the_21st_live_draft_gets_the_fixed_reply_and_no_draft(web_voice, settings):
    assert settings.WORKSHOP_MAX_LIVE_DRAFTS == 20
    for _ in range(20):
        web_voice(ASK)
    assert WorkshopDraft.objects.count() == 20
    events = web_voice(ASK)
    assert reply_text(events) == voice_route.TOO_MANY_REPLY
    assert _drafts(events) == []
    assert WorkshopDraft.objects.count() == 20
    assert not ModelUsage.objects.exists()


def test_an_over_long_request_gets_the_fixed_reply_and_no_draft(web_voice, settings):
    settings.WORKSHOP_MAX_PROMPT_CHARS = 100
    events = web_voice("Friday, bana " + "çok " * 40 + "büyük bir kutu tasarla")
    assert reply_text(events) == voice_route.TOO_LONG_REPLY
    assert _drafts(events) == []
    assert not WorkshopDraft.objects.exists()


def test_the_cap_degrading_the_route_runs_no_commit(web_voice, monkeypatch):
    from assistant import services

    original = services.apply_voice_capability_cap

    def strict(classification, *, input_mode):
        if classification.get("intent") == "handoff":
            return {"intent": "chat", "intent_payload": {}}
        return original(classification, input_mode=input_mode)

    monkeypatch.setattr(services, "apply_voice_capability_cap", strict)
    events = web_voice(ASK)
    assert _drafts(events) == []
    assert reply_text(events) != voice_route.REPLY
    assert not WorkshopDraft.objects.exists()


def test_a_failing_draft_write_degrades_to_plain_chat(web_voice, web_conversation, monkeypatch):
    from apps.modules.workshop import drafts

    def broken(**kwargs):
        raise RuntimeError("db down")

    monkeypatch.setattr(drafts, "create_draft", broken)
    events = web_voice(ASK)
    assert _drafts(events) == []
    assert _user(web_conversation).intent == "chat"
    assert not WorkshopDraft.objects.exists()


def test_the_draft_text_never_reaches_an_audit_row_or_a_log_line(web_voice, caplog):
    secret = "zümrüt yeşili gizli saat mekanizması"
    with caplog.at_level(logging.DEBUG):
        web_voice(f"Friday, bana bir {secret} tasarla")
    draft = WorkshopDraft.objects.get()
    assert secret in draft.text
    row = AuditLog.objects.get(action="workshop.draft_created")
    assert row.metadata == {"draft_id": str(draft.pk), "source": "voice", "length": len(draft.text)}
    for audit in AuditLog.objects.all():
        assert "zümrüt" not in json.dumps(audit.metadata, ensure_ascii=False)
    assert "zümrüt" not in caplog.text
