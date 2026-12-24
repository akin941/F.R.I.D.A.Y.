"""`/api/v1/memory/intro` (Phase 23 D11, "Tanışalım"): role x endpoint, and an
answer is an ordinary proposal that only the owner's approval turns into a
memory."""

import secrets

import pytest
from rest_framework.test import APIClient

from accounts.authentication import TOKEN_PREFIX, hash_token
from accounts.models import PersonalAccessToken, User
from accounts.services import register_user
from ai_core.models import ModelUsage
from audit.models import AuditLog
from memory import intro
from memory.context import MEMORY_CONTENT_MAX_CHARS, select_context_memories
from memory.models import Memory
from memory.services import approve_memory, edit_memory, forget_memory, reject_memory
from memory.tests.ingestion_helpers import PASSWORD
from workspaces.models import WorkspaceMember

pytestmark = pytest.mark.django_db

URL = "/api/v1/memory/intro"


def _client(principal, owner, personal, web_client):
    if principal == "owner-web":
        return web_client(owner)
    if principal.startswith("owner-pat-"):
        raw = TOKEN_PREFIX + secrets.token_urlsafe(32)
        kind = principal.removeprefix("owner-pat-")
        PersonalAccessToken.objects.create(
            workspace=personal, user=owner, name=kind, kind=kind, token_hash=hash_token(raw)
        )
        client = APIClient()
        client.credentials(HTTP_AUTHORIZATION=f"Bearer {raw}")
        return client
    if principal == "non-owner":
        member = register_user(email="member@test.dev", password=PASSWORD)
        WorkspaceMember.objects.create(
            workspace=personal, user=member, role=WorkspaceMember.Role.ADMIN
        )
        return web_client(member)
    if principal == "agent":
        agent = User.objects.create_user(email="agent@test.dev", is_agent=True)
        WorkspaceMember.objects.create(
            workspace=personal, user=agent, role=WorkspaceMember.Role.OWNER
        )
        return web_client(agent)
    return APIClient()


PRINCIPALS = [
    ("owner-web", 200),
    ("owner-pat-cli", 401),
    ("owner-pat-openai", 401),
    ("owner-pat-mcp", 401),
    ("non-owner", 403),
    ("agent", 403),
    ("anonymous", 401),
]


@pytest.fixture
def client(web_client, owner):
    return web_client(owner)


def say(client, question="work", answer="Mobilya tasarlıyorum", sensitivity="normal"):
    return client.post(
        f"{URL}/{question}", {"answer": answer, "sensitivity": sensitivity}, format="json"
    )


def question(client, name):
    return next(q for q in client.get(URL).data["questions"] if q["id"] == name)


@pytest.mark.parametrize("principal, expected", PRINCIPALS)
def test_read_role_matrix(owner, personal, web_client, principal, expected):
    assert _client(principal, owner, personal, web_client).get(URL).status_code == expected


@pytest.mark.parametrize("principal, expected", PRINCIPALS)
def test_answer_role_matrix(owner, personal, web_client, principal, expected):
    client = _client(principal, owner, personal, web_client)
    assert say(client).status_code == expected
    assert Memory.objects.exists() == (expected == 200)


def test_fresh_page_has_ten_open_questions(client, personal):
    response = client.get(URL)
    assert response["Cache-Control"] == "private, no-store"
    assert response.data["workspace"] == str(personal.id)
    assert response.data["waiting"] == 0
    assert len(response.data["questions"]) == 10
    assert all(q["answer"] is None for q in response.data["questions"])


def test_only_the_people_question_starts_private(client):
    questions = client.get(URL).data["questions"]
    assert [q["id"] for q in questions if q["private_by_default"]] == ["people"]


@pytest.mark.parametrize("item", intro.QUESTIONS, ids=lambda item: item.id)
def test_each_answer_becomes_an_ordinary_proposal(client, owner, personal, item):
    response = say(client, item.id, "  Bir yanıt  ")
    assert response.status_code == 200
    assert response.data == {
        "question": {
            "id": item.id,
            "private_by_default": item.private,
            "answer": {
                "text": "Bir yanıt",
                "sensitivity": "normal",
                "status": "pending_approval",
            },
        },
        "waiting": 1,
    }
    memory = Memory.objects.get()
    assert memory.workspace == personal
    assert memory.status == Memory.Status.PENDING_APPROVAL
    assert memory.source == Memory.Source.USER_CREATED
    assert memory.created_by == owner
    assert (memory.title, memory.memory_type) == (item.title, item.memory_type)
    assert memory.content == f"{item.lead} Bir yanıt"
    entry = AuditLog.objects.get(action="memory.created")
    assert entry.metadata["proposal"] is True
    assert "Bir yanıt" not in str(entry.metadata)
    assert not ModelUsage.objects.exists()


def test_a_proposal_is_used_only_after_the_owner_approved_it(client, owner, personal):
    say(client, "work", "Mobilya tasarlıyorum")
    say(client, "people", "Kardeşim Ece", "private")
    assert select_context_memories(actor=owner, workspace=personal, query_text="") == []
    for memory in Memory.objects.all():
        response = client.post(f"/api/v1/memories/{memory.id}/approve", {}, format="json")
        assert response.status_code == 200
    used = select_context_memories(actor=owner, workspace=personal, query_text="")
    # The private one stays out of every model's context even when approved.
    assert [memory.title for memory in used] == ["Tanışalım: İş"]


def test_the_owner_marks_any_answer_private(client):
    say(client, "work", "Gizli bir iş", "private")
    assert Memory.objects.get().sensitivity == Memory.Sensitivity.PRIVATE


def test_the_same_answer_twice_stays_one_proposal(client):
    say(client)
    again = say(client)
    assert again.status_code == 200
    assert again.data["waiting"] == 1
    assert Memory.objects.count() == 1
    assert not AuditLog.objects.filter(action="memory.updated").exists()


def test_a_new_answer_changes_the_proposal_that_still_waits(client):
    say(client)
    response = say(client, answer="Artık emekliyim", sensitivity="private")
    assert response.data["waiting"] == 1
    memory = Memory.objects.get()
    assert memory.content == "Yaptığım iş: Artık emekliyim"
    assert memory.sensitivity == Memory.Sensitivity.PRIVATE
    assert memory.status == Memory.Status.PENDING_APPROVAL


def test_the_same_words_to_two_questions_are_two_memories(client):
    assert say(client, "likes", "Kahve").status_code == 200
    assert say(client, "dislikes", "Kahve").status_code == 200
    assert Memory.objects.count() == 2


def test_an_approved_answer_is_never_changed_from_here(client, owner):
    say(client)
    approved = approve_memory(memory=Memory.objects.get(), actor=owner)

    same = say(client, sensitivity="private")
    assert same.data["question"]["answer"] == {
        "text": "Mobilya tasarlıyorum",
        "sensitivity": "normal",
        "status": "approved",
    }
    assert same.data["waiting"] == 0

    other = say(client, answer="Artık emekliyim")
    assert other.data["waiting"] == 1
    approved.refresh_from_db()
    assert approved.content == "Yaptığım iş: Mobilya tasarlıyorum"
    assert approved.sensitivity == Memory.Sensitivity.NORMAL
    assert Memory.objects.count() == 2
    # The page shows the one that waits.
    assert question(client, "work")["answer"]["text"] == "Artık emekliyim"


@pytest.mark.parametrize("archived", [False, True])
def test_an_answer_the_owner_turned_down_does_not_come_back(client, owner, archived):
    say(client)
    memory = Memory.objects.get()
    if archived:
        forget_memory(memory=approve_memory(memory=memory, actor=owner), actor=owner)
    else:
        reject_memory(memory=memory, actor=owner)
    assert question(client, "work")["answer"] is None
    response = say(client)
    assert response.status_code == 400
    assert response.data["code"] == "memory.duplicate"
    assert say(client, answer="Artık emekliyim").status_code == 200


def test_the_page_can_be_left_and_continued(client):
    say(client, "address", "Kaptan")
    say(client, "rhythm", "Erken kalkarım")
    data = client.get(URL).data
    answered = {q["id"]: q["answer"]["text"] for q in data["questions"] if q["answer"]}
    assert answered == {"address": "Kaptan", "rhythm": "Erken kalkarım"}
    assert data["waiting"] == 2
    read = AuditLog.objects.filter(action="memory.read").latest("created_at")
    assert read.metadata["count"] == 2


def test_an_answer_reworded_on_the_memory_page_is_shown_whole(client, owner):
    say(client)
    edit_memory(memory=Memory.objects.get(), actor=owner, content="Marangozum")
    assert question(client, "work")["answer"]["text"] == "Marangozum"


def test_a_memory_with_the_same_title_from_elsewhere_is_not_an_answer(client, personal, firm):
    title = intro.BY_ID["work"].title
    for workspace, source in ((personal, "ai_suggested"), (firm, "user_created")):
        Memory.objects.create(
            workspace=workspace,
            memory_type="semantic",
            status="pending_approval",
            source=source,
            title=title,
            content="başka",
            fingerprint=f"fp-{source}",
            created_by=personal.owner,
        )
    data = client.get(URL).data
    assert data["waiting"] == 0
    assert question(client, "work")["answer"] is None


def test_answers_go_to_the_personal_workspace_only(client, personal, firm):
    response = client.post(
        f"{URL}/work",
        {"answer": "Marangoz", "sensitivity": "normal", "workspace": str(firm.id)},
        format="json",
    )
    assert response.status_code == 200
    assert Memory.objects.get().workspace == personal


@pytest.mark.parametrize(
    "body",
    [
        {"answer": "   ", "sensitivity": "normal"},
        {"answer": "x" * (intro.ANSWER_MAX_CHARS + 1), "sensitivity": "normal"},
        {"answer": "Marangoz"},
        {"answer": "Marangoz", "sensitivity": "secret"},
    ],
)
def test_a_bad_answer_is_refused(client, body):
    assert client.post(f"{URL}/work", body, format="json").status_code == 400
    assert not Memory.objects.exists()


def test_an_unknown_question_is_404(client):
    assert say(client, "salary").status_code == 404


def test_the_longest_answer_fits_the_context_uncut():
    longest = max(len(item.lead) for item in intro.QUESTIONS) + 1 + intro.ANSWER_MAX_CHARS
    assert longest <= MEMORY_CONTENT_MAX_CHARS
