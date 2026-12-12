"""Journey actions (Phase 18 D7): one item at a time, each delegated to the
owning app's reversible service. Journey writes nothing itself and never
hard-deletes (ADR-009: permanent purge stays the gate-class trash view).

- skill:  forget = `skills.archive_skill`, restore = `skills.restore_skill`,
  edit = the `/skills` editor (a new version, approved like any other);
- memory: forget = `memory.forget_memory` (archive), restore =
  `memory.restore_memory`, edit = `memory.edit_memory`;
- fact:   forget = `graph.trash_fact`, restore = `graph.restore_fact`,
  edit = `graph.edit_fact` (a new version that supersedes the old one);
- intent: forget = `intents.cancel_intent` (trash), restore =
  `intents.restore_intent`, edit = `intents.update_intent`.

Every action first checks the installation owner, a person, over the web,
in their own personal workspace (`core.owner_web`), and refuses inside an
unattended run; each delegated service checks again on its own.
"""

from django.db import transaction

from core.owner_web import OwnerWebRequired, require_owner_web
from core.unattended import deny_if_unattended
from intents import services as intent_services
from memory import services as memory_services
from memory.graph import services as graph_services
from skills import services as skill_services
from workspaces.models import Workspace


class JourneyError(Exception):
    """A journey request outside its closed rules -> 400."""

    code = "journey.invalid"

    def __init__(self, message="", reason=""):
        self.reason = reason
        super().__init__(message or self.__class__.__doc__ or "")


class JourneyInvalid(JourneyError):
    """Unknown kind, cursor or field; an edit that belongs elsewhere."""

    code = "journey.invalid"


class JourneyPermissionDenied(JourneyError):
    """Only the owner, over the web, in their personal workspace -> 403."""

    code = "journey.permission_denied"


def require_owner(*, actor, workspace, channel):
    deny_if_unattended("journey_write")
    try:
        require_owner_web(actor=actor, workspace=workspace, channel=channel)
    except OwnerWebRequired as exc:
        raise JourneyPermissionDenied(str(exc), reason=exc.code) from exc
    if workspace.type != Workspace.Type.PERSONAL:
        raise JourneyPermissionDenied(
            "The journey lives in the personal workspace only.", reason="personal_only"
        )


def _current_skill_version(row):
    """A skill is forgotten or restored from its current version's item
    only (an older version's item is history)."""
    if row.skill.current_version_id != row.pk:
        raise JourneyInvalid("Act on the skill's current version.", reason="not_current")


def forget(*, actor, channel, kind, row):
    """Forget one item, reversibly. Returns the row the item now shows."""
    require_owner(actor=actor, workspace=row.workspace, channel=channel)
    if kind == "skill":
        _current_skill_version(row)
        skill_services.archive_skill(actor=actor, channel=channel, skill=row.skill)
        return row
    if kind == "memory":
        return memory_services.forget_memory(memory=row, actor=actor)
    if kind == "fact":
        return graph_services.trash_fact(fact=row, actor=actor, channel=channel)
    if kind == "intent":
        return intent_services.cancel_intent(intent=row, actor=actor, channel=channel)
    raise JourneyInvalid("Unknown kind.", reason="kind_invalid")


def restore(*, actor, channel, kind, row):
    """Undo a forget. Returns the row the item now shows."""
    require_owner(actor=actor, workspace=row.workspace, channel=channel)
    if kind == "skill":
        _current_skill_version(row)
        skill_services.restore_skill(actor=actor, channel=channel, skill=row.skill)
        return row
    if kind == "memory":
        return memory_services.restore_memory(memory=row, actor=actor)
    if kind == "fact":
        return graph_services.restore_fact(fact=row, actor=actor, channel=channel)
    if kind == "intent":
        return intent_services.restore_intent(intent=row, actor=actor, channel=channel)
    raise JourneyInvalid("Unknown kind.", reason="kind_invalid")


_EDIT_FIELDS = {
    "memory": {"title", "content"},
    "fact": {"statement"},
    "intent": {"label", "ttl_hours"},
}


@transaction.atomic
def edit(*, actor, channel, kind, row, fields, personal=False):
    """Edit one item through its owner service. A skill is edited in the
    `/skills` editor (a new version, approved like any other); a personal
    memory's content is never shown here, so it is not editable here
    either. Returns the row the item now shows (a fact edit is a new
    version that supersedes the old one)."""
    require_owner(actor=actor, workspace=row.workspace, channel=channel)
    if kind == "skill":
        raise JourneyInvalid("Skills are edited in the skills editor.", reason="edit_in_skills")
    allowed = _EDIT_FIELDS.get(kind)
    if allowed is None:
        raise JourneyInvalid("Unknown kind.", reason="kind_invalid")
    unknown = set(fields) - allowed
    if unknown or not fields:
        raise JourneyInvalid("Nothing editable in this request.", reason="fields_invalid")
    if kind == "memory":
        if personal and "content" in fields:
            raise JourneyInvalid(
                "A personal memory's content is managed on the memory page.",
                reason="personal_content",
            )
        return memory_services.edit_memory(memory=row, actor=actor, **fields)
    if kind == "fact":
        return graph_services.edit_fact(
            fact=row, actor=actor, channel=channel, statement=fields["statement"]
        )
    return intent_services.update_intent(
        intent=row,
        actor=actor,
        channel=channel,
        label=fields.get("label"),
        ttl_hours=fields.get("ttl_hours"),
    )
