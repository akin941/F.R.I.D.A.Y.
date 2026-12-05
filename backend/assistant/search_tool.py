"""`session_search` -- the read tool behind "geçen hafta X hakkında ne
konuşmuştuk?" (Phase 17 D6).

An ungated `ReadToolSpec` registered by `assistant` (assistant -> tools is
allowed; `tools` never imports `assistant`) over `assistant.search`:

- `personal` data class: the chat turn marks the conversation
  `personal_data` (and so private) before the completion that consumes the
  result, like every personal read;
- channels `web` and `node_voice` only -- no flow in v1, and `cli`, the
  facade, hooks, nodes and every `channels` kind are refused by the
  registry itself;
- a human actor only: an agent principal (`is_agent`) is refused, so a
  sub-agent or planned agent run can never read past conversations (D7: a
  delegate reads untrusted pages and must hold no personal data);
- `query` capped at 200 characters, `limit` at 10;
- the result is plain JSON lines (conversation title, date, role, snippet)
  that the chat turn fences as `<connector_result source="sessions"
  tool="session_search">` (`assistant.context.render_connector_block`),
  because a past assistant reply may quote earlier untrusted content;
- one `assistant.session_search` audit row per call (every outcome) with
  ids and counts only -- never the query or a snippet.
"""

from django.utils import timezone
from rest_framework import serializers

from assistant.models import Conversation, Message
from assistant.search import (
    QUERY_MAX_CHARS,
    SearchError,
    plain_snippet,
    search_messages,
)
from audit.services import record_audit
from core.channels import CHANNEL_NODE_VOICE, CHANNEL_WEB
from tools.owner_reads import bounded_json_lines, validate_args
from tools.registry import (
    DATA_CLASS_PERSONAL,
    ReadResult,
    ReadToolError,
    ReadToolSpec,
    register_read_tool,
)

TOOL_NAME = "session_search"
SOURCE_LABEL = "sessions"
AUDIT_ACTION = "assistant.session_search"
TOOL_MAX_LIMIT = 10
TOOL_DEFAULT_LIMIT = 5
TOOL_CHANNELS = frozenset({CHANNEL_WEB, CHANNEL_NODE_VOICE})
NOT_FOUND_TEXT = "No past conversation of yours matches that search."


class SessionSearchArgs(serializers.Serializer):
    """Strict arguments: the words to look for, an optional hit count."""

    query = serializers.CharField(max_length=QUERY_MAX_CHARS, trim_whitespace=True)
    limit = serializers.IntegerField(
        required=False, min_value=1, max_value=TOOL_MAX_LIMIT, default=TOOL_DEFAULT_LIMIT
    )


def _require_human_reader(*, workspace, actor, channel):
    if channel not in TOOL_CHANNELS:
        raise ReadToolError("channel_forbidden")
    if (
        actor is None
        or not getattr(actor, "is_authenticated", False)
        or not getattr(actor, "is_active", False)
        or getattr(actor, "is_agent", False)
    ):
        raise ReadToolError("forbidden")
    if workspace is None or not workspace.members.filter(user=actor).exists():
        raise ReadToolError("forbidden")


def _row(hit):
    return {
        "conversation": hit.conversation_title or "(untitled)",
        "date": timezone.localdate(hit.created_at).isoformat(),
        "role": hit.role,
        "spoken": hit.input_mode == Message.InputMode.VOICE,
        "snippet": plain_snippet(hit.snippet),
    }


def read_session_search(*, workspace, actor, args, channel):
    audit = {"outcome": "ok", "count": 0, "size": 0, "message_ids": []}
    try:
        _require_human_reader(workspace=workspace, actor=actor, channel=channel)
        data = validate_args(SessionSearchArgs, args)
        try:
            hits = search_messages(
                actor=actor, workspace=workspace, q=data["query"], limit=data["limit"]
            )
        except SearchError as exc:
            raise ReadToolError("invalid_arguments") from exc
        if not hits:
            audit["outcome"] = "not_found"
            return ReadResult(text=NOT_FOUND_TEXT, size=len(NOT_FOUND_TEXT))
        text, size, truncated = bounded_json_lines([_row(hit) for hit in hits])
        audit.update(
            {
                "count": len(hits),
                "size": size,
                "truncated": truncated,
                "message_ids": [hit.message_id for hit in hits],
            }
        )
        return ReadResult(text=text, size=size, truncated=truncated)
    except ReadToolError as exc:
        audit["outcome"] = exc.code
        raise
    finally:
        record_audit(
            action=AUDIT_ACTION,
            actor=actor if getattr(actor, "is_authenticated", False) else None,
            workspace=workspace,
            metadata={"tool": TOOL_NAME, "channel": channel, **audit},
        )


def session_search_available(workspace):
    """Offered in every workspace that holds a conversation -- i.e. on every
    chat turn (the turn's own conversation exists before routing). Not
    keyed on messages on purpose: whether the router hears of the tool must
    never change with what the conversations happen to contain (the skills
    no-capability invariant compares router prompts across turns); an
    empty search answers "not found"."""
    workspace_id = getattr(workspace, "id", None)
    if workspace_id is None:
        return False
    return Conversation.objects.filter(workspace_id=workspace_id).exists()


SPEC = ReadToolSpec(
    name=TOOL_NAME,
    description=(
        "the owner's own past conversations with Friday (typed and spoken): "
        "a full-text search returning matching message snippets with the "
        "conversation title and date"
    ),
    argument_serializer=SessionSearchArgs,
    data_class=DATA_CLASS_PERSONAL,
    channels=TOOL_CHANNELS,
    execute=read_session_search,
    is_available=session_search_available,
    source=SOURCE_LABEL,
    label="Geçmiş sohbetler",
)


def register():
    register_read_tool(SPEC)
