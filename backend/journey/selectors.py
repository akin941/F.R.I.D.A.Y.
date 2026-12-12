"""The learning timeline (Phase 18 D7, ADR-022).

One read over four kinds, each through `for_actor()` in one workspace
(ADR-001: a personal item never appears in another workspace's journey):

- `skill`  -- every approved version of an active, stale or archived
  instruction skill (`skills.selectors.approved_versions`); title = the
  skill's name (approved text);
- `memory` -- approved or forgotten (archived) memories, learned
  (`ai_suggested`) or owner-made (`user_created`); **never** a
  `Sensitivity.PRIVATE` row and never a `privacy_locked` one (those are
  managed on `/memory` only); system work logs are not learned and are
  left out; title = the memory's title;
- `fact`   -- approved learned facts (the current version, live or in the
  trash), never a `private` one and never a Graphify `system` row; title =
  the approved statement;
- `intent` -- standing intents (live or in the trash); title = the
  owner-confirmed label.

Items whose source conversation is `personal_data` carry `personal=True`
(the "kişisel" badge) and their title only. No item ever carries content;
`detail()` adds a memory's content for the edit form, except for a
personal one.

Paging: newest first by `(happened_at, kind, id)`; the cursor is that
triple of the last item, so a page boundary inside equal timestamps loses
nothing.
"""

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime

from django.db.models import Case, F, Q, Value, When
from django.db.models.functions import Coalesce
from django.utils.dateparse import parse_datetime

from intents.models import StandingIntent
from memory.models import Memory, MemoryFact
from skills import selectors as skill_selectors

PAGE_SIZE = 50
KINDS = ("fact", "intent", "memory", "skill")
SEARCH_MAX_CHARS = 100

# The learned / owner-made memory sources (a system work log is neither).
MEMORY_SOURCES = (Memory.Source.AI_SUGGESTED, Memory.Source.USER_CREATED)
MEMORY_STATUSES = (Memory.Status.APPROVED, Memory.Status.ARCHIVED)


class CursorInvalid(ValueError):
    pass


@dataclass(frozen=True)
class Cursor:
    at: datetime
    kind: str
    id: str

    def encode(self):
        return f"{self.at.isoformat()}|{self.kind}|{self.id}"


def parse_cursor(raw):
    """`None` for no cursor; `CursorInvalid` for a malformed one."""
    if not raw:
        return None
    parts = str(raw).split("|")
    if len(parts) != 3:
        raise CursorInvalid("cursor")
    try:
        # A well-formed but impossible value (Feb 30, hour 25) raises
        # ValueError; an extreme offset can overflow at the UTC conversion
        # the filter needs. Both are a malformed cursor, never a 500.
        at = parse_datetime(parts[0])
        if at is None or at.tzinfo is None or parts[1] not in KINDS:
            raise CursorInvalid("cursor")
        at = at.astimezone(UTC)
    except (ValueError, OverflowError) as exc:
        raise CursorInvalid("cursor") from exc
    try:
        item_id = str(uuid.UUID(parts[2]))
    except ValueError as exc:
        raise CursorInvalid("cursor") from exc
    return Cursor(at=at, kind=parts[1], id=item_id)


def _before(queryset, kind, cursor):
    """Rows strictly after `cursor` in the timeline order (newest first by
    `(happened, kind, id)`)."""
    if cursor is None:
        return queryset
    older = Q(happened__lt=cursor.at)
    if kind < cursor.kind:
        older |= Q(happened=cursor.at)
    elif kind == cursor.kind:
        older |= Q(happened=cursor.at, pk__lt=cursor.id)
    return queryset.filter(older)


# --- the four querysets -------------------------------------------------------


def skill_rows(actor, workspace):
    return skill_selectors.approved_versions(actor, workspace).annotate(happened=F("decided_at"))


def memory_rows(actor, workspace):
    return (
        Memory.objects.for_actor(actor, workspace=workspace)
        .filter(
            status__in=MEMORY_STATUSES,
            source__in=MEMORY_SOURCES,
            sensitivity=Memory.Sensitivity.NORMAL,
            privacy_locked=False,
        )
        .annotate(
            happened=F("created_at"),
            personal=Coalesce(F("source_conversation__personal_data"), Value(False)),
        )
    )


def fact_rows(actor, workspace):
    return (
        MemoryFact.all_objects.for_actor(actor, workspace=workspace)
        .filter(
            origin=MemoryFact.Origin.LEARNED,
            status=MemoryFact.Status.APPROVED,
            sensitivity=Memory.Sensitivity.NORMAL,
            valid_to__isnull=True,
        )
        .annotate(happened=Coalesce(F("decided_at"), F("created_at")))
    )


def intent_rows(actor, workspace):
    return StandingIntent.all_objects.for_actor(actor, workspace=workspace).annotate(
        happened=Case(
            When(status=StandingIntent.Status.FIRED, then=F("fired_at")),
            When(status=StandingIntent.Status.EXPIRED, then=F("expires_at")),
            default=F("created_at"),
        )
    )


_ROWS = {
    "skill": (skill_rows, "skill__name"),
    "memory": (memory_rows, "title"),
    "fact": (fact_rows, "statement"),
    "intent": (intent_rows, "label"),
}


# --- payloads --------------------------------------------------------------------


def _iso(value):
    return value.isoformat() if value else None


def skill_item(version, *, personal=False):
    skill = version.skill
    current = skill.current_version_id == version.pk
    actions = []
    if current and skill.status == skill.Status.ARCHIVED:
        actions = ["restore"]
    elif current:
        actions = ["edit", "forget"]
    return {
        "kind": "skill",
        "id": str(version.pk),
        "title": skill.name,
        "happened_at": _iso(version.happened),
        "event": "approved",
        "origin": skill.origin,
        "proposer": version.proposed_by,
        "version": version.version,
        "current": current,
        "target_id": str(skill.pk),
        "link": f"/skills/{skill.pk}",
        "state": skill.status,
        "personal": personal,
        "actions": actions,
    }


def memory_item(memory):
    archived = memory.status == Memory.Status.ARCHIVED
    return {
        "kind": "memory",
        "id": str(memory.pk),
        "title": memory.title,
        "happened_at": _iso(memory.happened),
        "event": "approved",
        "origin": "owner" if memory.source == Memory.Source.USER_CREATED else "learned",
        "target_id": str(memory.pk),
        "link": "/memory",
        "state": "forgotten" if archived else "active",
        "personal": bool(memory.personal),
        "actions": ["restore"] if archived else ["edit", "forget"],
    }


def fact_item(fact):
    trashed = fact.deleted_at is not None
    learned = bool(fact.ingestion_source_id or fact.source_episode_id)
    return {
        "kind": "fact",
        "id": str(fact.pk),
        "title": fact.statement,
        "happened_at": _iso(fact.happened),
        "event": "approved",
        "origin": "learned" if learned else "owner",
        "target_id": str(fact.pk),
        "link": "/memory/graph",
        "state": "trashed" if trashed else "active",
        "personal": False,
        "actions": ["restore"] if trashed else ["edit", "forget"],
    }


def intent_item(intent):
    trashed = intent.deleted_at is not None
    event = {
        StandingIntent.Status.FIRED: "fired",
        StandingIntent.Status.EXPIRED: "expired",
    }.get(intent.status, "created")
    if trashed:
        actions = ["restore"]
    elif intent.status == StandingIntent.Status.ACTIVE:
        actions = ["edit", "forget"]
    else:
        actions = ["forget"]
    return {
        "kind": "intent",
        "id": str(intent.pk),
        "title": intent.label,
        "happened_at": _iso(intent.happened),
        "event": event,
        "origin": intent.origin,
        "target_id": str(intent.pk),
        "link": f"/journey/{intent.pk}",
        "state": "trashed" if trashed else intent.status,
        "personal": False,
        "actions": actions,
    }


# --- the timeline --------------------------------------------------------------------


def _page(kind, rows, *, personal_versions=frozenset()):
    if kind == "skill":
        return [skill_item(row, personal=str(row.pk) in personal_versions) for row in rows]
    if kind == "memory":
        return [memory_item(row) for row in rows]
    if kind == "fact":
        return [fact_item(row) for row in rows]
    return [intent_item(row) for row in rows]


def timeline(actor, workspace, *, kind=None, cursor=None, search="", page_size=PAGE_SIZE):
    """`{"items": [...], "next": cursor-or-None}` -- one page, newest first."""
    kinds = (kind,) if kind else KINDS
    search = " ".join(str(search or "").split())[:SEARCH_MAX_CHARS]
    candidates = []
    for name in kinds:
        build, title_field = _ROWS[name]
        queryset = _before(build(actor, workspace), name, cursor)
        if search:
            queryset = queryset.filter(**{f"{title_field}__icontains": search})
        rows = list(queryset.order_by("-happened", "-pk")[: page_size + 1])
        personal_versions = (
            skill_selectors.personal_source_version_ids(rows) if name == "skill" else frozenset()
        )
        for row, item in zip(
            rows, _page(name, rows, personal_versions=personal_versions), strict=True
        ):
            candidates.append(((row.happened, name, str(row.pk)), item))
    candidates.sort(key=lambda pair: pair[0], reverse=True)
    page = candidates[:page_size]
    following = None
    if len(candidates) > page_size:
        at, last_kind, last_id = page[-1][0]
        following = Cursor(at=at, kind=last_kind, id=last_id).encode()
    return {"items": [item for _, item in page], "next": following}


# --- one item ----------------------------------------------------------------------


def find(actor, workspace, kind, item_id):
    """The row behind one timeline item (the same visibility filters as the
    list: a private or privacy-locked memory, a private fact, another
    workspace's row -> None). For `skill`, `item_id` is a version id or the
    skill id; the skill's current approved version is returned."""
    if kind not in _ROWS:
        return None
    build, _ = _ROWS[kind]
    rows = build(actor, workspace)
    if kind == "skill":
        row = rows.filter(pk=item_id).first()
        if row is None:
            row = rows.filter(skill_id=item_id, pk=F("skill__current_version_id")).first()
        return row
    return rows.filter(pk=item_id).first()


def item_payload(kind, row):
    if kind == "skill":
        personal = str(row.pk) in skill_selectors.personal_source_version_ids([row])
        return skill_item(row, personal=personal)
    return _page(kind, [row])[0]


def detail(kind, row):
    """One item plus what its edit form needs: a memory's content (never
    for a personal one), an intent's TTL bounds."""
    payload = item_payload(kind, row)
    if kind == "memory":
        payload["content"] = None if payload["personal"] else row.content
    return payload
