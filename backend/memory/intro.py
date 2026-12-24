"""The questions of the page "Tanışalım" (Phase 23 D11).

An answer is an ordinary memory proposal: `memory.services.create_memory`
with `proposal=True`, the row the voice route "hatırla ki ..." makes too. It is
born `pending_approval` and the owner approves it on the memory page like any
other. No model is called and nothing is approved here.

There is no table for the progress. An answer is recognised by its title, which
only this module writes, so the page can be left and continued. If the owner
renames the row, the question is simply open again.

Answering again changes the proposal that still waits. A row the owner already
approved is never touched from here: a new answer becomes a new proposal.

The content repeats what was asked (`lead`), because a memory is read without
its question, and because the duplicate check compares content only: "Yok" to
two questions must stay two memories.
"""

from dataclasses import dataclass

from django.db import transaction

from memory.models import Memory, compute_fingerprint
from memory.services import create_memory, edit_memory
from workspaces.models import Workspace

# With the lead in front this stays under `memory.context`'s limit for one
# memory (600 characters), so an approved answer is never used cut in half.
ANSWER_MAX_CHARS = 500


@dataclass(frozen=True)
class Question:
    id: str
    memory_type: str
    title: str
    lead: str
    # Starts as private. The owner can still change it.
    private: bool = False


# The web UI asks these in its own words, in this order
# (frontend/src/components/intro/catalog.test.ts reads this table).
QUESTIONS = (
    Question("address", Memory.Type.PREFERENCE, "Tanışalım: Hitap", "Bana şöyle hitap et:"),
    Question("work", Memory.Type.SEMANTIC, "Tanışalım: İş", "Yaptığım iş:"),
    Question("place", Memory.Type.SEMANTIC, "Tanışalım: Şehir", "Yaşadığım yer:"),
    Question("rhythm", Memory.Type.SEMANTIC, "Tanışalım: Günlük düzen", "Günlük düzenim:"),
    Question(
        "quiet",
        Memory.Type.PREFERENCE,
        "Tanışalım: Sessiz saatler",
        "Rahatsız edilmek istemediğim saatler:",
    ),
    Question("likes", Memory.Type.PREFERENCE, "Tanışalım: Sevdiklerim", "Sevdiğim şeyler:"),
    Question("dislikes", Memory.Type.PREFERENCE, "Tanışalım: Sevmediklerim", "Sevmediğim şeyler:"),
    Question("style", Memory.Type.PREFERENCE, "Tanışalım: Yanıt tarzı", "Bana şöyle yanıt ver:"),
    Question("goals", Memory.Type.SEMANTIC, "Tanışalım: Hedefler", "Şu sıralar hedefim:"),
    # Other people, who did not agree to anything: private unless the owner
    # says otherwise, so it never reaches a model.
    Question(
        "people",
        Memory.Type.SEMANTIC,
        "Tanışalım: Yakınlarım",
        "Hayatımdaki önemli insanlar:",
        private=True,
    ),
)
BY_ID = {question.id: question for question in QUESTIONS}
BY_TITLE = {question.title: question for question in QUESTIONS}


def personal_workspace(actor):
    """Answers are about the person, so they never land in a firm."""
    return (
        Workspace.objects.for_actor(actor)
        .filter(type=Workspace.Type.PERSONAL, owner=actor)
        .order_by("created_at")
        .first()
    )


def _answers(*, actor, workspace):
    return Memory.objects.for_actor(actor, workspace=workspace).filter(
        source=Memory.Source.USER_CREATED, created_by=actor, title__in=BY_TITLE
    )


def current_answers(*, actor, workspace):
    """`{question id: row}`: the waiting proposal, else the newest approved
    answer. Rejected and archived rows leave the question open."""
    found = {}
    rows = _answers(actor=actor, workspace=workspace).filter(
        status__in=[Memory.Status.PENDING_APPROVAL, Memory.Status.APPROVED]
    )
    for row in rows.order_by("created_at", "id"):
        name = BY_TITLE[row.title].id
        kept = found.get(name)
        if kept is None or not (
            kept.status == Memory.Status.PENDING_APPROVAL and row.status == Memory.Status.APPROVED
        ):
            found[name] = row
    return found


def waiting_count(*, actor, workspace):
    return (
        _answers(actor=actor, workspace=workspace)
        .filter(status=Memory.Status.PENDING_APPROVAL)
        .count()
    )


def answer_text(question, memory):
    """The owner's own words, without the lead (unless they edited it away)."""
    return memory.content.removeprefix(question.lead).strip()


@transaction.atomic
def answer_question(*, actor, workspace, question, answer, sensitivity):
    """Returns the row that now holds the answer. Raises `DuplicateMemory` when
    the owner already rejected or archived exactly this answer."""
    content = f"{question.lead} {answer}"
    known = (
        Memory.objects.for_actor(actor, workspace=workspace)
        .filter(fingerprint=compute_fingerprint(content), status=Memory.Status.APPROVED)
        .first()
    )
    if known is not None:
        return known
    # Locked while still pending: an approval in another tab must not turn this
    # into an edit of an approved memory. (`for_actor()` is DISTINCT, which
    # cannot be locked; same membership join as `memory.services._locked`.)
    waiting = (
        Memory.objects.filter(
            workspace=workspace,
            workspace__members__user=actor,
            source=Memory.Source.USER_CREATED,
            created_by=actor,
            title=question.title,
            status=Memory.Status.PENDING_APPROVAL,
        )
        .select_for_update(of=("self",))
        .order_by("-created_at")
        .first()
    )
    if waiting is not None:
        return edit_memory(memory=waiting, actor=actor, content=content, sensitivity=sensitivity)
    return create_memory(
        workspace=workspace,
        actor=actor,
        title=question.title,
        content=content,
        memory_type=question.memory_type,
        sensitivity=sensitivity,
        proposal=True,
    )
