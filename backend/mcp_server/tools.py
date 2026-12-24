"""The MCP server's closed tool set (Phase 17 D9, ADR-021 decision 10).

Friday-authored names, descriptions and strict argument schemas. Reads go
through each app's `for_actor()`-scoped querysets in the token's bound
workspace (always the owner's personal workspace); proposals go through
`approvals.services.create_request(origin=mcp, channel=mcp)`.

- **read** (`firm` scope, every token): `tasks_list`, `notices_list`,
  `approvals_list`.
- **read** (`personal` scope only -- personal data handed to an external
  model, ticked by the owner at mint under a warning): `memory_search`
  (FULL TEXT ONLY: `semantic=False`, no embedding, no gateway call) and
  `session_search` (the D6 service).
- **propose**: `propose_task` and `propose_approval`, limited to the closed
  `MCP_PROPOSABLE_TOOLS` allowlist; at most `MCP_MAX_PENDING_CARDS` pending
  `mcp`-origin cards per workspace.

There is no decide, delete, send, run or settings tool, and nothing here
makes an LLM or embedding call. Widening any of this is a reviewed code
change.
"""

from dataclasses import dataclass
from datetime import date, datetime
from typing import Any

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from accounts.models import PAT_SCOPE_FIRM, PAT_SCOPE_PERSONAL
from approvals.models import ApprovalRequest
from approvals.services import ApprovalPermissionDenied, InvalidTransition, create_request
from mcp_server.rendering import render
from workspaces.models import Workspace

# The tools a client may propose (a code constant, never a setting). v1 is
# exactly `task_create`; never `browser_act`, `code_run`, `channel_send`, a
# deploy or a purge. The tool itself must ALSO name `mcp` in its
# `request_origins`/`request_channels` (`approvals.services.create_request`).
MCP_PROPOSABLE_TOOLS = frozenset({"task_create"})

LIST_DEFAULT = 20
LIST_MAX = 50
SEARCH_MAX = 10
QUERY_MAX_CHARS = 200
TASK_NOTES_EXCERPT = 300
MEMORY_CONTENT_EXCERPT = 600


class ToolCallError(Exception):
    """A tool-level refusal, returned to the client as `isError: true` with
    this closed code (never server or exception text)."""

    def __init__(self, code):
        self.code = code
        super().__init__(code)


class UnknownTool(Exception):
    """No such tool -> JSON-RPC -32602."""


class InvalidArguments(Exception):
    """Arguments that do not match the tool's schema -> JSON-RPC -32602."""

    def __init__(self, detail):
        self.detail = detail
        super().__init__(detail)


@dataclass(frozen=True)
class McpContext:
    actor: Any
    workspace: Workspace
    scopes: frozenset
    token_id: str


@dataclass(frozen=True)
class McpTool:
    name: str
    title: str
    description: str
    input_schema: dict
    scope: str
    handler: Any
    kind: str  # "read" | "propose"

    def listing(self):
        return {
            "name": self.name,
            "title": self.title,
            "description": self.description,
            "inputSchema": self.input_schema,
            "annotations": {
                "title": self.title,
                "readOnlyHint": self.kind == "read",
                "destructiveHint": False,
                "idempotentHint": self.kind == "read",
                "openWorldHint": False,
            },
        }


# --- argument validation (strict: unknown keys and wrong types refused) ---


def _schema(properties, required=()):
    return {
        "type": "object",
        "properties": properties,
        "required": list(required),
        "additionalProperties": False,
    }


_LIMIT = {"type": "integer", "minimum": 1, "maximum": LIST_MAX}
_SEARCH_LIMIT = {"type": "integer", "minimum": 1, "maximum": SEARCH_MAX}
_QUERY = {"type": "string", "minLength": 1, "maxLength": QUERY_MAX_CHARS}


def _check_args(arguments, schema):
    if arguments is None:
        arguments = {}
    if not isinstance(arguments, dict):
        raise InvalidArguments("arguments must be an object")
    properties = schema["properties"]
    unknown = set(arguments) - set(properties)
    if unknown:
        raise InvalidArguments("unknown argument: " + ", ".join(sorted(unknown)))
    for name in schema["required"]:
        if name not in arguments:
            raise InvalidArguments(f"missing argument: {name}")
    for name, value in arguments.items():
        spec = properties[name]
        kind = spec.get("type")
        if kind == "integer":
            if not isinstance(value, int) or isinstance(value, bool):
                raise InvalidArguments(f"{name} must be an integer")
            if not spec.get("minimum", value) <= value <= spec.get("maximum", value):
                raise InvalidArguments(f"{name} is out of range")
        elif kind == "string":
            if not isinstance(value, str):
                raise InvalidArguments(f"{name} must be a string")
            if not spec.get("minLength", 0) <= len(value) <= spec.get("maxLength", len(value)):
                raise InvalidArguments(f"{name} has an invalid length")
        elif kind == "object":
            if not isinstance(value, dict):
                raise InvalidArguments(f"{name} must be an object")
    return arguments


def _iso(value):
    if isinstance(value, datetime | date):
        return value.isoformat()
    return value


# --- read tools ---


def tasks_list(ctx, args):
    from tasks.models import Task

    limit = args.get("limit", LIST_DEFAULT)
    rows = (
        Task.objects.for_actor(ctx.actor, workspace=ctx.workspace)
        .filter(status=Task.Status.OPEN)
        .order_by("due_date", "-updated_at")[:limit]
    )
    items = [
        {
            "id": str(row.pk),
            "title": row.title,
            "notes": row.description[:TASK_NOTES_EXCERPT],
            "priority": row.priority,
            "due_date": _iso(row.due_date),
            "source": row.source,
            "updated_at": _iso(row.updated_at),
        }
        for row in rows
    ]
    return render("tasks_list", {"items": items})


def notices_list(ctx, args):
    from proactive.api import unread_notices

    classes = ["firm"]
    if PAT_SCOPE_PERSONAL in ctx.scopes:
        classes.append("personal")
    notices = unread_notices(
        actor=ctx.actor,
        workspace=ctx.workspace,
        limit=args.get("limit", LIST_DEFAULT),
        data_classes=classes,
    )
    items = [
        {
            "id": n["id"],
            "kind": n["kind"],
            "title": n["title"],
            "count": n["count"],
            "created_at": n["created_at"],
        }
        for n in notices
    ]
    return render("notices_list", {"items": items})


def _approval_summary(tool_name):
    """A closed Friday template -- never a payload value."""
    from tools.registry import get_tool

    spec = get_tool(tool_name)
    label = (spec.label if spec is not None else "") or tool_name
    return f"“{label}” için onayın bekleniyor (yalnızca web'de karar verilir)."


def approvals_list(ctx, args):
    limit = args.get("limit", LIST_DEFAULT)
    now = timezone.now()
    rows = (
        ApprovalRequest.objects.for_actor(ctx.actor, workspace=ctx.workspace)
        .filter(status=ApprovalRequest.Status.PENDING)
        .order_by("-created_at")
        .only("id", "tool_name", "origin", "created_at")[:limit]
    )
    items = [
        {
            "id": str(row.pk),
            "tool": row.tool_name,
            "origin": row.origin,
            "summary": _approval_summary(row.tool_name),
            "age_seconds": max(0, int((now - row.created_at).total_seconds())),
        }
        for row in rows
    ]
    return render("approvals_list", {"items": items})


def _query(args):
    from memory.context import strip_invisible_formatting

    text = " ".join(strip_invisible_formatting(args["query"]).split())
    if not text:
        raise InvalidArguments("query must not be empty")
    return text


def memory_search(ctx, args):
    """Full text only (`semantic=False`): the query is never embedded, so
    no gateway call happens on the MCP path."""
    from memory.context import render_fact_line
    from memory.retrieval.hybrid import retrieve

    result = retrieve(
        actor=ctx.actor,
        workspace=ctx.workspace,
        query_text=_query(args),
        personal_data=True,
        semantic=False,
    )
    limit = args.get("limit", SEARCH_MAX)
    items = []
    for row in result.ranked[:limit]:
        if hasattr(row, "statement"):
            items.append({"type": "fact", "id": str(row.pk), "text": render_fact_line(row)})
        else:
            items.append(
                {
                    "type": "memory",
                    "id": str(row.pk),
                    "memory_type": row.memory_type,
                    "title": row.title,
                    "text": row.content[:MEMORY_CONTENT_EXCERPT],
                    "updated_at": _iso(row.updated_at),
                }
            )
    return render("memory_search", {"items": items})


def session_search(ctx, args):
    """The client hands what it reads to its own model, so conversations kept on
    this Mac stay out (`search_messages`' default)."""
    from assistant.search import SearchError, plain_snippet, search_messages

    try:
        hits = search_messages(
            actor=ctx.actor,
            workspace=ctx.workspace,
            q=args["query"],
            limit=args.get("limit", SEARCH_MAX),
        )
    except SearchError as exc:
        raise ToolCallError(exc.code) from None
    items = [
        {
            "conversation_id": hit.conversation_id,
            "conversation_title": hit.conversation_title,
            "role": hit.role,
            "created_at": _iso(hit.created_at),
            "snippet": plain_snippet(hit.snippet),
        }
        for hit in hits
    ]
    return render("session_search", {"items": items})


# --- propose tools ---


def _propose(ctx, tool_name, payload):
    if tool_name not in MCP_PROPOSABLE_TOOLS:
        raise ToolCallError("tool_not_proposable")
    cap = int(settings.MCP_MAX_PENDING_CARDS)
    try:
        with transaction.atomic():
            # Serialise proposals per workspace so the cap holds under
            # concurrent calls.
            Workspace.objects.select_for_update().filter(pk=ctx.workspace.pk).first()
            pending = ApprovalRequest.objects.filter(
                workspace=ctx.workspace,
                origin=ApprovalRequest.Origin.MCP,
                status=ApprovalRequest.Status.PENDING,
            ).count()
            if pending >= cap:
                raise ToolCallError("too_many_pending")
            card = create_request(
                workspace=ctx.workspace,
                actor=ctx.actor,
                tool_name=tool_name,
                payload=payload,
                origin=ApprovalRequest.Origin.MCP,
                channel=ApprovalRequest.RequestedChannel.MCP,
            )
    except InvalidTransition:
        raise ToolCallError("invalid_proposal") from None
    except ApprovalPermissionDenied:
        raise ToolCallError("permission_denied") from None
    return render(
        "propose",
        {
            "approval_id": str(card.pk),
            "tool": tool_name,
            "status": "pending",
            "note": "Kart oluşturuldu; sahibi web'de karar verecek. Bu istemci onaylayamaz.",
        },
    )


def propose_task(ctx, args):
    payload = {"title": args["title"]}
    if "notes" in args:
        payload["notes"] = args["notes"]
    return _propose(ctx, "task_create", payload)


def propose_approval(ctx, args):
    return _propose(ctx, args["tool"], args.get("args") or {})


TOOLS = (
    McpTool(
        name="tasks_list",
        title="Açık görevler",
        description=(
            "List the owner's open tasks in Friday (title, short notes, priority, due "
            "date). Read-only."
        ),
        input_schema=_schema({"limit": _LIMIT}),
        scope=PAT_SCOPE_FIRM,
        handler=tasks_list,
        kind="read",
    ),
    McpTool(
        name="notices_list",
        title="Bildirimler",
        description="List Friday's recent unread proactive notices (titles only). Read-only.",
        input_schema=_schema({"limit": _LIMIT}),
        scope=PAT_SCOPE_FIRM,
        handler=notices_list,
        kind="read",
    ),
    McpTool(
        name="approvals_list",
        title="Bekleyen onaylar",
        description=(
            "List the approval cards waiting for the owner (tool, origin, age, a fixed "
            "summary; no payload values). Read-only: this client can never decide a card."
        ),
        input_schema=_schema({"limit": _LIMIT}),
        scope=PAT_SCOPE_FIRM,
        handler=approvals_list,
        kind="read",
    ),
    McpTool(
        name="memory_search",
        title="Hafıza araması",
        description=(
            "Full-text search over the owner's approved Friday memories and facts. "
            "Returns personal data. Read-only."
        ),
        input_schema=_schema({"query": _QUERY, "limit": _SEARCH_LIMIT}, required=("query",)),
        scope=PAT_SCOPE_PERSONAL,
        handler=memory_search,
        kind="read",
    ),
    McpTool(
        name="session_search",
        title="Geçmiş sohbet araması",
        description=(
            "Full-text search over the owner's past Friday conversations (snippets), "
            "except those kept on the owner's Mac. "
            "Returns personal data. Read-only."
        ),
        input_schema=_schema({"query": _QUERY, "limit": _SEARCH_LIMIT}, required=("query",)),
        scope=PAT_SCOPE_PERSONAL,
        handler=session_search,
        kind="read",
    ),
    McpTool(
        name="propose_task",
        title="Görev öner",
        description=(
            "Propose a new task for the owner. This only creates an approval card; the "
            "owner decides it in Friday's web app. Nothing is created until then."
        ),
        input_schema=_schema(
            {
                "title": {"type": "string", "minLength": 1, "maxLength": 255},
                "notes": {"type": "string", "maxLength": 2000},
            },
            required=("title",),
        ),
        scope=PAT_SCOPE_FIRM,
        handler=propose_task,
        kind="propose",
    ),
    McpTool(
        name="propose_approval",
        title="Onay kartı öner",
        description=(
            "Propose an approval card for one of Friday's allowlisted tools "
            f"({', '.join(sorted(MCP_PROPOSABLE_TOOLS))}). The owner decides it on the "
            "web; this client can never approve, run or decide anything."
        ),
        input_schema=_schema(
            {
                "tool": {"type": "string", "enum": sorted(MCP_PROPOSABLE_TOOLS)},
                "args": {"type": "object"},
            },
            required=("tool",),
        ),
        scope=PAT_SCOPE_FIRM,
        handler=propose_approval,
        kind="propose",
    ),
)
TOOLS_BY_NAME = {tool.name: tool for tool in TOOLS}


def visible_tools(scopes):
    """The tools a token with `scopes` sees in `tools/list`."""
    return [tool for tool in TOOLS if tool.scope in scopes]


def call_tool(ctx, name, arguments):
    """Run one tool. Returns the result text; raises `UnknownTool`,
    `InvalidArguments` or `ToolCallError`."""
    tool = TOOLS_BY_NAME.get(name)
    if tool is None:
        raise UnknownTool(name)
    if tool.scope not in ctx.scopes:
        raise ToolCallError("personal_scope_required")
    args = _check_args(arguments, tool.input_schema)
    if name == "propose_approval" and args.get("tool") not in MCP_PROPOSABLE_TOOLS:
        raise ToolCallError("tool_not_proposable")
    return tool.handler(ctx, args)
