"""A decision on a memory covers only the text the page showed (Phase 23).

Every endpoint that approves, edits or rejects a memory takes the `updated_at`
of the row as it was shown (`seen_updated_at`). When the row changed since, the
answer is 409 `memory.changed` and nothing is written.
"""

import threading
import uuid
from datetime import datetime

import pytest
from django.db import connection, transaction

from accounts.services import register_user
from ai_core.models import ModelProvider
from audit.models import AuditLog
from memory.ingestion.services import forget_source, restore_source
from memory.jobs import (
    claim_memory_for_embedding,
    finalize_embedding_failure,
    finalize_embedding_success,
)
from memory.models import IngestionCounter, IngestionSource, Memory, compute_fingerprint
from memory.services import MemoryChanged, approve_memory, edit_memory
from memory.tests.ingestion_helpers import PASSWORD
from workspaces.models import Workspace, WorkspaceMember

pytestmark = pytest.mark.django_db

LEARNING = "/api/v1/memory/learning"
Status = Memory.Status


def make(workspace, content="A", **overrides):
    fields = {
        "workspace": workspace,
        "memory_type": Memory.Type.PREFERENCE,
        "status": Status.PENDING_APPROVAL,
        "source": Memory.Source.AI_SUGGESTED,
        "title": "Kahve",
        "content": content,
        "fingerprint": compute_fingerprint(content),
    }
    fields.update(overrides)
    return Memory.objects.create(**fields)


@pytest.fixture
def client(web_client, owner):
    return web_client(owner)


@pytest.fixture
def git(sources):
    return sources[IngestionSource.Kind.GIT]


@pytest.fixture
def learned(personal, git):
    return make(personal, ingestion_source=git, provenance_quote="benim sözüm")


def shown(client, memory):
    """The row as the memory page loads it."""
    rows = client.get(f"/api/v1/memories?workspace={memory.workspace_id}").json()
    return next(row for row in rows if row["id"] == str(memory.pk))


def snapshot(memory):
    return Memory.objects.filter(pk=memory.pk).values().get()


def decisions():
    return AuditLog.objects.filter(
        action__in=["memory.approved", "memory.updated", "memory.rejected"]
    ).count()


def bulk_body(memory, seen):
    item = {"id": str(memory.pk)}
    if seen is not None:
        item["seen_updated_at"] = seen
    return {"items": [item]}


def _body(extra):
    return lambda memory, seen: extra if seen is None else {**extra, "seen_updated_at": seen}


# name -> (method, url, body(memory, token or None), the status a success leaves)
DOORS = {
    "approve": ("post", "/api/v1/memories/{}/approve", _body({}), Status.APPROVED),
    "reject": ("post", "/api/v1/memories/{}/reject", _body({}), Status.REJECTED),
    "edit": ("patch", "/api/v1/memories/{}", _body({"title": "Yeni"}), Status.PENDING_APPROVAL),
    "card approve": (
        "post",
        LEARNING + "/proposals/memory/{}/approve",
        _body({}),
        Status.APPROVED,
    ),
    "card reject": ("post", LEARNING + "/proposals/memory/{}/reject", _body({}), Status.REJECTED),
    "card edit": (
        "post",
        LEARNING + "/proposals/memory/{}/edit",
        _body({"title": "Yeni"}),
        Status.PENDING_APPROVAL,
    ),
    "card bulk": ("post", LEARNING + "/bulk-approve", bulk_body, Status.APPROVED),
}


def knock(client, door, memory, seen):
    method, url, body, _ = DOORS[door]
    return getattr(client, method)(url.format(memory.pk), body(memory, seen), format="json")


@pytest.fixture
def target(learned):
    # `work_log`, because the bulk door takes nothing else.
    Memory.objects.filter(pk=learned.pk).update(memory_type=Memory.Type.WORK_LOG)
    learned.refresh_from_db()
    return learned


@pytest.mark.parametrize("door", list(DOORS))
def test_every_door_refuses_a_text_that_changed_since_and_writes_nothing(
    client, owner, target, git, door
):
    seen = shown(client, target)["updated_at"]
    edit_memory(memory=target, actor=owner, content="B")
    before, audited = snapshot(target), decisions()

    response = knock(client, door, target, seen)

    assert response.status_code == 409, response.content
    assert response.json()["code"] == "memory.changed"
    assert snapshot(target) == before
    assert decisions() == audited
    assert not IngestionCounter.objects.filter(source=git).exists()
    # Having read the new text, the owner can decide.
    now = shown(client, target)
    assert now["content"] == "B"
    assert knock(client, door, target, now["updated_at"]).status_code == 200
    target.refresh_from_db()
    assert target.status == DOORS[door][3]


@pytest.mark.parametrize("door", list(DOORS))
def test_every_door_needs_to_know_what_was_shown(client, target, door):
    """A caller from before this rule gets a 400, never a decision."""
    before = snapshot(target)
    for seen in (None, "", "dün"):
        response = knock(client, door, target, seen)
        assert response.status_code == 400, response.content
        assert response.json()["code"] == "memory.seen_required"
    assert snapshot(target) == before


def test_another_invalid_field_keeps_the_general_code(client, target):
    now = shown(client, target)["updated_at"]
    body = {"content": " ", "seen_updated_at": now}
    response = client.patch(f"/api/v1/memories/{target.pk}", body, format="json")
    assert (response.status_code, response.json()["code"]) == (400, "invalid")
    assert "content" in response.json()


def test_the_old_bulk_body_approves_nothing(client, target):
    response = client.post(f"{LEARNING}/bulk-approve", {"ids": [str(target.pk)]}, format="json")
    assert response.status_code == 400
    target.refresh_from_db()
    assert target.status == Status.PENDING_APPROVAL


def test_one_changed_row_stops_the_whole_bulk_approval(client, owner, personal, git):
    rows = [
        make(personal, text, memory_type=Memory.Type.WORK_LOG, ingestion_source=git)
        for text in ("bir", "iki", "üç")
    ]
    items = [{"id": str(row.pk), "seen_updated_at": row.updated_at.isoformat()} for row in rows]
    edit_memory(memory=rows[2], actor=owner, content="dört")
    # The newest row is approved first, so this one is done when the stale one
    # is reached, and has to be undone.
    fresh = edit_memory(memory=rows[1], actor=owner, content="beş")
    items[1]["seen_updated_at"] = fresh.updated_at.isoformat()
    response = client.post(f"{LEARNING}/bulk-approve", {"items": items}, format="json")
    assert response.status_code == 409
    assert set(Memory.objects.values_list("status", flat=True)) == {Status.PENDING_APPROVAL}


def test_a_new_answer_in_the_intro_is_not_approved_unseen(client):
    """The case from the brief: the memory page is open, "Tanışalım" changes the
    proposal in another tab, then "Onayla"."""

    def say(answer):
        body = {"answer": answer, "sensitivity": "normal"}
        assert client.post("/api/v1/memory/intro/work", body, format="json").status_code == 200

    say("Mobilya tasarlıyorum")
    memory = Memory.objects.get()
    seen = shown(client, memory)["updated_at"]
    say("Ev tasarlıyorum")
    assert knock(client, "approve", memory, seen).status_code == 409
    memory.refresh_from_db()
    assert (memory.status, memory.content) == (
        Status.PENDING_APPROVAL,
        "Yaptığım iş: Ev tasarlıyorum",
    )


@pytest.mark.parametrize(
    "change",
    [
        {"title": "Çay"},
        {"content": "Çay içer."},
        {"memory_type": Memory.Type.SEMANTIC},
        {"sensitivity": Memory.Sensitivity.PRIVATE},
    ],
    ids=lambda change: next(iter(change)),
)
def test_every_field_the_page_shows_counts(client, owner, personal, change):
    memory = make(personal)
    seen = shown(client, memory)["updated_at"]
    edit_memory(memory=memory, actor=owner, **change)
    assert knock(client, "approve", memory, seen).status_code == 409


def test_approved_elsewhere_with_another_text_is_not_reported_as_done(client, owner, personal):
    """The idempotent repeat must not answer 200 to somebody who saw "A"."""
    memory = make(personal)
    seen = shown(client, memory)["updated_at"]
    approve_memory(memory=memory, actor=owner, content="B")
    assert knock(client, "approve", memory, seen).status_code == 409
    # With what the page shows now, the repeat still changes nothing.
    before = snapshot(memory)
    assert knock(client, "approve", memory, shown(client, memory)["updated_at"]).status_code == 200
    assert snapshot(memory) == before


def test_embedding_writes_never_cause_a_refusal(client, personal):
    provider = ModelProvider.objects.create(
        name="fake-embedding-local",
        provider_type=ModelProvider.ProviderType.FAKE,
        capability=ModelProvider.Capability.EMBEDDING,
        model_id="fake-embedding-1",
        priority=0,
    )
    memory = make(personal, status=Status.APPROVED)
    seen = shown(client, memory)["updated_at"]
    _, token = claim_memory_for_embedding(memory.pk)
    assert finalize_embedding_failure(memory.pk, token, retryable=True)
    _, token = claim_memory_for_embedding(memory.pk)
    assert finalize_embedding_success(memory.pk, token, vector=[0.1] * 3, provider=provider)
    assert Memory.objects.get().embedding is not None
    assert knock(client, "edit", memory, seen).status_code == 200


def test_forgetting_and_restoring_a_source_leaves_the_text_and_the_token(
    client, owner, learned, git
):
    seen = shown(client, learned)["updated_at"]
    forget_source(git, actor=owner, channel="web")
    assert knock(client, "approve", learned, seen).status_code == 400  # rejected meanwhile
    git.refresh_from_db()
    restore_source(git, actor=owner, channel="web")
    assert knock(client, "approve", learned, seen).status_code == 200


@pytest.mark.parametrize("microsecond", [0, 7, 120000, 123456, 999999])
def test_the_token_survives_json_to_the_microsecond(client, personal, microsecond):
    memory = make(personal)
    Memory.objects.filter(pk=memory.pk).update(
        updated_at=memory.updated_at.replace(microsecond=microsecond)
    )
    seen = shown(client, memory)["updated_at"]
    assert datetime.fromisoformat(seen).microsecond == microsecond
    assert knock(client, "approve", memory, seen).status_code == 200


def test_a_token_cut_to_milliseconds_is_refused(client, personal):
    """What JavaScript's `Date` would make of it: fails closed."""
    memory = make(personal)
    Memory.objects.filter(pk=memory.pk).update(
        updated_at=memory.updated_at.replace(microsecond=123456)
    )
    seen = shown(client, memory)["updated_at"].replace("123456", "123")
    assert knock(client, "approve", memory, seen).status_code == 409


def test_the_card_carries_the_same_token(client, learned):
    groups = client.get(f"{LEARNING}/digest").json()["workspaces"]
    item = groups[0]["items"][0]
    assert knock(client, "card approve", learned, item["updated_at"]).status_code == 200


def test_the_role_is_checked_before_the_text(web_client, owner, personal):
    memory = make(personal)
    stale = shown(web_client(owner), memory)["updated_at"]
    edit_memory(memory=memory, actor=owner, content="B")
    member = register_user(email="member@test.dev", password=PASSWORD)
    outsider = register_user(email="outsider@test.dev", password=PASSWORD)
    WorkspaceMember.objects.create(
        workspace=personal, user=member, role=WorkspaceMember.Role.MEMBER
    )
    for door in ("approve", "reject", "edit"):
        assert knock(web_client(member), door, memory, stale).status_code == 403
        assert knock(web_client(outsider), door, memory, stale).status_code == 404


def test_the_locked_row_is_compared_not_the_one_read_before(owner, personal):
    stale = make(personal)
    edit_memory(memory=stale, actor=owner, content="B")
    with pytest.raises(MemoryChanged):
        approve_memory(memory=stale, actor=owner, seen_updated_at=stale.updated_at)


@pytest.mark.django_db(transaction=True)
def test_an_edit_that_commits_while_the_approval_waits_for_the_lock_counts():
    owner = register_user(email=f"{uuid.uuid4()}@test.dev", password=PASSWORD)
    memory = make(Workspace.objects.get(owner=owner))
    outcome = []

    def approve():
        try:
            approve_memory(memory=memory, actor=owner, seen_updated_at=memory.updated_at)
            outcome.append("approved")
        except Exception as error:
            outcome.append(type(error))
        finally:
            connection.close()

    waiting = threading.Thread(target=approve)
    with transaction.atomic():
        edit_memory(memory=memory, actor=owner, content="B")
        waiting.start()
        waiting.join(timeout=1)
        assert waiting.is_alive()  # held by the row lock
    waiting.join(timeout=10)
    assert outcome == [MemoryChanged]
    memory.refresh_from_db()
    assert (memory.status, memory.content) == (Status.PENDING_APPROVAL, "B")
