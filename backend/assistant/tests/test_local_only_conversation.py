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

from ai_core.models import ModelProvider
from assistant import trust_check
from assistant.context import conversation_limits
from assistant.models import Conversation, Message, MessageAttachment
from assistant.services import (
    CONVERSATION_LOCAL_ONLY,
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
