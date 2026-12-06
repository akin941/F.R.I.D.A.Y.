"""`task_create` -- the gated "create a task" card a local coding agent
proposes over Friday's MCP endpoint (Phase 17 D9, ADR-021 decision 10).

The chat keeps its own draft path (`draft_message_id`, confirmed on the
web); this tool exists only so an EXTERNAL client (Claude Code, Codex) can
propose a task without ever writing one:

- `proposable=False` (the chat router and the agent planner never see it,
  `tools.registry.list_tool_names`) and `request_origins` /
  `request_channels` = `{"mcp"}`: `approvals.services.create_request`
  admits it only from the MCP server's propose path, which names it on its
  closed `MCP_PROPOSABLE_TOOLS` allowlist. A person on the web keeps the
  ordinary task form; nobody else can mint the card.
- The card shows the title and the notes in full plus "Claude Code önerdi"
  (origin `mcp`, rendered by the approvals UI). The owner decides it on
  the web like any other card (ADR-004: the MCP client can never decide).
- Approving creates exactly one `Task` (`source="mcp"`, linked by the
  unique `source_approval_id`) inside the approval transaction; there is
  nothing to dispatch.
"""

import unicodedata

from tasks.models import Task
from tools.registry import ToolSpec, ToolValidationError, get_tool, register_tool, unregister_tool
from workspaces.models import Workspace

TOOL_NAME = "task_create"
ORIGIN_MCP = "mcp"
TITLE_MAX_CHARS = 255
NOTES_MAX_CHARS = 2000
_ALLOWED_KEYS = frozenset({"title", "notes"})
_ALLOWED_CONTROLS = frozenset({"\n", "\t"})


def _clean(value, *, field, max_chars, multiline):
    """Strict text: a string, no control character (newline and tab only in
    the notes), invisible format characters (bidi overrides, zero-width)
    refused rather than stripped -- what the owner reads on the card is
    what becomes the task."""
    if not isinstance(value, str):
        raise ToolValidationError(f"{field} must be a string.")
    text = value.replace("\r\n", "\n").strip()
    for ch in text:
        category = unicodedata.category(ch)
        if category == "Cf":
            raise ToolValidationError(f"{field} contains an invisible format character.")
        if category == "Cc" and not (multiline and ch in _ALLOWED_CONTROLS):
            raise ToolValidationError(f"{field} contains a control character.")
    if len(text) > max_chars:
        raise ToolValidationError(f"{field} is longer than {max_chars} characters.")
    return text


def _normalise(payload):
    if not isinstance(payload, dict):
        raise ToolValidationError("The payload must be an object.")
    unknown = set(payload) - _ALLOWED_KEYS
    if unknown:
        raise ToolValidationError("Unknown fields: " + ", ".join(sorted(unknown)) + ".")
    title = _clean(payload.get("title"), field="title", max_chars=TITLE_MAX_CHARS, multiline=False)
    if not title:
        raise ToolValidationError("title must not be empty.")
    notes = payload.get("notes", "")
    notes = _clean(notes, field="notes", max_chars=NOTES_MAX_CHARS, multiline=True)
    return {"title": title, "notes": notes}


def validate_request(workspace, payload):
    if workspace.type != Workspace.Type.PERSONAL:
        # MCP in company workspaces is deferred (brief D9).
        raise ToolValidationError("task_create is for the personal workspace only.")
    _normalise(payload)


def prepare_payload(workspace, payload):
    """The stored snapshot: exactly the normalised title and notes plus the
    fixed provenance -- never a field the caller put there itself."""
    return {**_normalise(payload), "source": Task.Source.MCP}


def describe_request(approval_request):
    payload = approval_request.payload or {}
    return {
        "kind": TOOL_NAME,
        "tool": TOOL_NAME,
        "tool_description": (
            "Onaylarsan bu görev görev listene eklenir. Öneriyi Friday'in MCP "
            "uç noktası üzerinden bir kodlama ajanı (Claude Code) yaptı."
        ),
        "title": str(payload.get("title", "")),
        "notes": str(payload.get("notes", "")),
        "source": Task.Source.MCP,
    }


def create_execution(approval_request):
    """Runs inside the approval transaction: one task, from the snapshot,
    created as the deciding owner. The unique `source_approval_id` means
    a card can never create a second task."""
    from tasks.services import create_task

    payload = approval_request.payload or {}
    task = create_task(
        workspace=approval_request.workspace,
        actor=approval_request.decided_by,
        title=str(payload.get("title", ""))[:TITLE_MAX_CHARS],
        description=str(payload.get("notes", "")),
        source=Task.Source.MCP,
        source_approval_id=approval_request.pk,
    )
    return str(task.pk)


def dispatch(execution_id):
    """Nothing to dispatch: the task exists once the approval commits."""


def describe_execution(approval_request):
    task = (
        Task.all_objects.filter(
            workspace_id=approval_request.workspace_id, source_approval_id=approval_request.pk
        )
        .only("id", "deleted_at")
        .first()
    )
    if task is None:
        return None
    return {
        "status": "trashed" if task.deleted_at is not None else "created",
        "task_id": str(task.pk),
    }


def build_spec():
    return ToolSpec(
        name=TOOL_NAME,
        gated=True,
        create_execution=create_execution,
        dispatch=dispatch,
        validate_request=validate_request,
        prepare_payload=prepare_payload,
        describe_request=describe_request,
        describe_execution=describe_execution,
        # The router and agents never propose it; only the MCP server does,
        # through the origin it names below.
        proposable=False,
        records_work_log=False,
        label="Görev oluşturma",
        # No argument chooses where anything goes.
        destination_fields=frozenset(),
        request_origins=frozenset({ORIGIN_MCP}),
        request_channels=frozenset({ORIGIN_MCP}),
    )


def register():
    if get_tool(TOOL_NAME) is None:
        register_tool(build_spec())


def unregister():
    """Test-only."""
    unregister_tool(TOOL_NAME)
