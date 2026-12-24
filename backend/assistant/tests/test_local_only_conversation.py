"""Phase 23 (ADR-028 amendment): once a file kept from the cloud was answered in
a conversation, no later call that may repeat it leaves this machine. Gateway
doubles only: a cloud row that may take personal data always comes first."""

# ruff: noqa: F811 -- the fixtures are imported by name

import ast
import importlib
import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from django.apps import apps as django_apps
from django.conf import settings as django_settings
from django.core.cache import cache

from ai_core import routing
from ai_core.models import ModelProvider, PromptTemplate, PromptVersion
from assistant import services, trust_check
from assistant.context import conversation_limits
from assistant.models import Conversation, Message, MessageAttachment
from assistant.services import (
    CONVERSATION_LOCAL_ONLY,
    LOCAL_MODEL_COOLING,
    fork_conversation,
    mark_conversation_local_only,
)
from assistant.tests.attachment_fixtures import (  # noqa: F401 -- fixtures
    conversation,
    events,
    inline,
    make_row,
    models,
    reference,
    send,
    url,
)
from attachments.tests.conftest import (  # noqa: F401 -- fixtures
    MARKER,
    add,
    add_text,
    owner,
    workspace,
)
from audit.models import AuditLog

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("inline")]


@pytest.fixture
def client(owner, web_client):
    return web_client(owner)


@pytest.fixture
def rows(models):
    """Cloud first for every capability, and allowed for personal data."""
    priced = {"priority": 0, "allowed": True, "max_output_tokens": 500}
    embedding = {"capability": ModelProvider.Capability.EMBEDDING, "vision": False}
    return SimpleNamespace(
        cloud=make_row("cloud", local=False, **priced),
        cloud_embed=make_row("cloud-embed", local=False, **priced, **embedding),
        local=make_row("local", local=True, priority=1),
    )


def say(client, conversation, content):
    return events(client.post(url(conversation), {"content": content}, format="json"))


def test_a_local_answer_never_reaches_the_cloud_on_a_later_turn(
    client, conversation, owner, workspace, models, rows
):
    say(client, conversation, "merhaba")
    assert {call["row"] for call in models.calls} == {"cloud"}  # it would be used
    models.calls.clear()

    models.answer = f"Belgede {MARKER} yazıyor."
    events(send(client, conversation, reference(add_text(owner, workspace, MARKER))))
    for content in ("devam et", "yarın için görev ekle", "bana hatırlat"):
        assert say(client, conversation, content)[-1]["type"] == "done"

    assert MARKER in json.dumps([call["messages"] for call in models.of("chat")])
    assert models.of("router.intent")
    assert {call["row"] for call in models.calls} == {"local"}
    conversation.refresh_from_db()
    assert conversation.local_only and conversation.personal_data and conversation.private
    assert AuditLog.objects.filter(action="assistant.conversation.marked_local_only").count() == 1


def test_consent_for_a_later_file_does_not_reopen_the_cloud(
    client, conversation, owner, workspace, models, rows
):
    models.answer = MARKER
    events(send(client, conversation, reference(add_text(owner, workspace))))
    events(send(client, conversation, reference(add_text(owner, workspace), True), ack=False))
    assert {call["row"] for call in models.calls} == {"local"}


def test_a_file_with_consent_keeps_the_conversation_as_it_was(
    client, conversation, owner, workspace, models, rows
):
    events(send(client, conversation, reference(add_text(owner, workspace), True), ack=False))
    assert conversation_limits(conversation) == {"personal_data": False, "local_only": False}


def test_a_personal_conversation_is_asked_too(client, conversation, owner, workspace, models, rows):
    """Its cloud row stops answering, which the owner must know first."""
    Conversation.objects.filter(pk=conversation.pk).update(private=True, personal_data=True)
    response = send(client, conversation, reference(add_text(owner, workspace)), ack=False)
    assert (response.status_code, response.json()["code"]) == (
        409,
        "attachment_private_ack_required",
    )
    assert response.json()["personal_data_effect"] == "limited"
    assert conversation_limits(conversation)["local_only"] is False


def test_without_a_local_model_the_owner_is_told_why(
    client, conversation, owner, workspace, models, rows
):
    events(send(client, conversation, reference(add_text(owner, workspace))))
    ModelProvider.objects.filter(name="local").update(is_active=False)
    models.calls.clear()

    assert say(client, conversation, "devam et")[-1] == {
        "type": "error",
        "error_type": CONVERSATION_LOCAL_ONLY,
    }
    again = send(client, conversation, reference(add_text(owner, workspace), True))
    assert (again.status_code, again.json()["code"]) == (409, CONVERSATION_LOCAL_ONLY)
    assert again.json()["cloud_consent_helps"] is False
    assert models.calls == []

    # Another conversation is untouched.
    fresh = Conversation.objects.create(workspace=workspace, created_by=owner)
    assert say(client, fresh, "merhaba")[-1]["type"] == "done"


def test_a_local_model_that_only_pauses_is_not_a_missing_one(
    client, conversation, owner, workspace, models, rows, settings
):
    events(send(client, conversation, reference(add_text(owner, workspace))))
    models.calls.clear()
    settings.AI_ROUTING_CHAINS = {"chat": ["local"]}
    cache.set(routing._COOLDOWN_KEY.format(rows.local.pk), 1, timeout=60)
    assert say(client, conversation, "devam et")[-1] == {
        "type": "error",
        "error_type": LOCAL_MODEL_COOLING,
    }
    assert "chat" not in {call["purpose"] for call in models.calls}


# --- readers from outside the conversation


@pytest.fixture
def searching(monkeypatch):
    """The next turns of any conversation search the old ones for the marker."""
    prompt, _ = PromptTemplate.objects.get_or_create(
        name=services._CONNECTOR_ARGS_PROMPT_NAME, defaults={"purpose": "x"}
    )
    prompt.active_version = PromptVersion.objects.create(template=prompt, version=99, content="x")
    prompt.save(update_fields=["active_version"])
    intent = {"intent": "connector_read", "tool_name": "session_search"}
    monkeypatch.setattr(services, "parse_intent", lambda _text: dict(intent))
    monkeypatch.setattr(services, "parse_connector_args", lambda _text: {"query": MARKER})


def test_another_conversation_never_reads_the_answer_about_the_file(
    client, conversation, owner, workspace, models, rows, searching
):
    models.answer = MARKER
    events(send(client, conversation, reference(add_text(owner, workspace, MARKER))))
    assert Message.objects.filter(conversation=conversation, content=MARKER).exists()
    models.answer = "tamam"
    models.calls.clear()

    fresh = Conversation.objects.create(workspace=workspace, created_by=owner)
    assert say(client, fresh, "geçen gün ne konuşmuştuk?")[-1]["type"] == "done"
    [asked] = models.of("chat")
    assert asked["row"] == "cloud"
    assert "were not searched" in json.dumps(asked["messages"])
    assert MARKER not in json.dumps([call["messages"] for call in models.calls])

    # One that is itself kept on this Mac may look, and its model is local.
    models.calls.clear()
    mark_conversation_local_only(conversation=fresh, actor=owner)
    assert say(client, fresh, "peki şimdi?")[-1]["type"] == "done"
    assert MARKER in json.dumps([call["messages"] for call in models.of("chat")])
    assert {call["row"] for call in models.calls} == {"local"}


def test_the_owners_own_search_page_still_shows_it(client, conversation, owner, workspace):
    mark_conversation_local_only(conversation=conversation, actor=owner)
    Message.objects.create(
        workspace=workspace, conversation=conversation, role="assistant", content=MARKER
    )
    found = client.get("/api/v1/assistant/search", {"q": MARKER, "workspace": str(workspace.pk)})
    assert [hit["conversation_id"] for hit in found.json()["results"]] == [str(conversation.pk)]


def test_the_owners_api_says_which_conversations_are_kept_here(client, conversation, owner):
    def listed():
        workspace = {"workspace": str(conversation.workspace_id)}
        rows = client.get("/api/v1/ai/conversations", workspace).json()
        return {row["id"]: row["local_only"] for row in rows}

    assert listed() == {str(conversation.pk): False}
    mark_conversation_local_only(conversation=conversation, actor=owner)
    assert listed() == {str(conversation.pk): True}


OWN = "its own conversation, with that conversation's limits"
WRITES = "writes a new message; reads none"
SCREEN = "the owner's own client; no model"
# Every place that touches message rows, and why it is safe for a `local_only`
# conversation. A new one fails the test below until it is judged and added.
READERS = {
    "assistant/attachment_turns.py _store_message": WRITES,
    "assistant/context.py build_context": OWN,
    "assistant/experience.py build_record": "candidates() leaves private and local_only out",
    "assistant/followups.py _append": WRITES,
    "assistant/followups.py compose_followup": OWN,
    "assistant/intent_views.py ConfirmIntentDraftView.post": SCREEN,
    "assistant/intent_views.py _confirm": SCREEN,
    "assistant/search.py explain_search": "a query plan; no row",
    "assistant/search.py scoped_messages": "leaves them out unless asked",
    "assistant/search.py search_messages": "leaves them out unless asked",
    "assistant/search_tool.py read_session_search": "asks only for a local_only conversation",
    "assistant/search_views.py SessionSearchView.get": SCREEN,
    "assistant/services.py _persist_assistant_message": WRITES,
    "assistant/services.py fork_conversation": "the copy inherits the mark",
    "assistant/trust_check.py _source_message": OWN,
    "assistant/trust_check.py collect_evidence": OWN,
    "assistant/views.py ConversationMessageListView._learn_turn": WRITES,
    "assistant/views.py ConversationMessageListView.get": SCREEN,
    "assistant/views.py ConversationMessageListView.post": WRITES,
    "assistant/views.py with_origin_channel": "the channel only",
    "channels/pipeline.py _run_turn": WRITES,
    "integrations/facade_mapping.py resolve_conversation": "ids only",
    "integrations/openai_facade.py _start_friday": WRITES,
    "mcp_server/tools.py session_search": "never asks for them",
    "memory/jobs.py message_range": "a private conversation is not extracted",
    "ops/preflight.py _check_attachment_effects": "counts only",
    "tasks/views.py _resolve_draft_source": "the id of the owner's own message",
}
_MANAGERS = {"objects", "all_objects", "_default_manager", "_base_manager"}


def _readers(node, where=""):
    """The functions under `node` that use `Message`'s manager, a conversation's
    `messages`, or the shared search."""
    for child in ast.iter_child_nodes(node):
        inside = where
        if isinstance(child, ast.FunctionDef | ast.ClassDef):
            inside = f"{where}.{child.name}".lstrip(".")
        elif isinstance(child, ast.Attribute):
            of = getattr(child.value, "id", None) or getattr(child.value, "attr", "")
            if (child.attr in _MANAGERS and of == "Message") or (
                child.attr == "messages" and "conversation" in of.lower()
            ):
                yield where
        elif isinstance(child, ast.Call):
            name = getattr(child.func, "id", getattr(child.func, "attr", ""))
            if name in {"search_messages", "scoped_messages"}:
                yield where
        yield from _readers(child, inside)


def test_every_reader_of_messages_is_known():
    backend = Path(django_settings.BASE_DIR)
    found = set()
    for path in backend.rglob("*.py"):
        name = path.relative_to(backend)
        if {"tests", "migrations", ".venv"} & set(name.parts):
            continue
        text = path.read_text()
        if "essage" in text:
            found |= {f"{name} {where}" for where in _readers(ast.parse(text))}
    assert found == set(READERS)


def test_only_two_callers_ask_for_what_is_kept_here():
    backend = Path(django_settings.BASE_DIR)
    asking = {
        str(path.relative_to(backend))
        for path in backend.rglob("*.py")
        if not {"tests", ".venv"} & set(path.relative_to(backend).parts)
        and "include_local_only=" in path.read_text()
    }
    assert asking == {
        "assistant/search.py",
        "assistant/search_tool.py",
        "assistant/search_views.py",
    }


def test_a_fork_keeps_the_limit(client, conversation, owner, workspace, models, rows):
    events(send(client, conversation, reference(add_text(owner, workspace))))
    fork, _ = fork_conversation(source=conversation, actor=owner)
    assert conversation_limits(fork) == {"personal_data": True, "local_only": True}


def test_the_trust_check_stays_local(client, conversation, owner, models, rows, monkeypatch):
    from ai_core.gateway import InferenceGateway

    mark_conversation_local_only(conversation=conversation, actor=owner)
    seen = []
    monkeypatch.setattr(
        InferenceGateway,
        "complete",
        lambda self, *a, **kw: seen.append((kw["personal_data"], kw["local_only"])) or 1 / 0,
    )
    prompt = SimpleNamespace(content="x", version=1)
    monkeypatch.setattr(trust_check, "_prompt_version", lambda: prompt)
    source = Message.objects.create(
        workspace=conversation.workspace, conversation=conversation, role="user", content="x"
    )
    with pytest.raises(ZeroDivisionError):
        trust_check._model_step(
            workspace=conversation.workspace,
            actor=owner,
            source=source,
            evidence=[source],
            capability="git_push",
            args={},
            modes=[],
        )
    assert seen == [(True, True)]


def _calls(path):
    for node in ast.walk(ast.parse(path.read_text())):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            names = {keyword.arg for keyword in node.keywords}
            if node.func.attr in {
                "complete",
                "embed",
                "synthesize",
                "has_eligible_provider",
                "match_skill",
            } and names & {"purpose", "actor"}:
                yield node.lineno, names


def test_every_call_of_a_conversation_states_its_limits():
    """A new gateway call in these files must pass `local_only`, or the limits
    as a whole (`**conversation_limits(...)`)."""
    backend = Path(django_settings.BASE_DIR)
    files = sorted((backend / "assistant").glob("*.py"))
    files += [
        backend / name
        for name in (
            "agents/delegate.py",
            "skills/match.py",
            "voice/services.py",
            "memory/context.py",
            "memory/retrieval/hybrid.py",
            "knowledge/context.py",
        )
    ]
    found = [(path.name, line, names) for path in files for line, names in _calls(path)]
    assert len(found) >= 15
    assert [(name, line) for name, line, names in found if not names & {"local_only", None}] == []


def test_the_migration_marks_what_is_already_stored(conversation, owner, workspace):
    def message(attachments=(), **fields):
        chat = Conversation.objects.create(
            workspace=workspace, created_by=owner, personal_data=True, private=True
        )
        row = Message.objects.create(
            workspace=workspace, conversation=chat, role="user", content="x", **fields
        )
        for consent in attachments:
            MessageAttachment.objects.create(
                workspace=workspace,
                message=row,
                attachment=add(owner, workspace),
                kind="image",
                ordinal=1,
                sha256="0" * 64,
                cloud_allowed=consent,
            )
        return chat

    counted = {"attachment_counts": {"image": 1}}
    kept = message([False], **counted)
    forked = message(**counted)  # a fork keeps the counts, not the consent
    allowed = message([True], **counted)
    plain = message()

    migration = importlib.import_module("assistant.migrations.0023_conversation_local_only")
    migration.mark_existing(django_apps, None)
    marked = set(Conversation.objects.filter(local_only=True).values_list("pk", flat=True))
    assert marked == {kept.pk, forked.pk}
    assert allowed.pk not in marked and plain.pk not in marked
