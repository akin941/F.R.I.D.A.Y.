"""Session search (Phase 17 D6): full-text search over the actor's own past
conversations -- typed and spoken turns alike (a voice turn is an ordinary
`Message` with `input_mode=voice`).

- **No new text store.** A functional GIN index over the existing
  `assistant_message.content` column (`assistant/migrations/
  0017_message_content_search_gin.py`, created `CONCURRENTLY`); a deleted
  conversation's messages disappear from results with their rows.
- **`simple` config.** Turkish and English are mixed in one conversation, so
  no stemmer guesses wrong; the query is parsed with
  `websearch_to_tsquery('simple', q)` -- the owner's words, never raw
  tsquery syntax.
- **The query expression IS the index expression.** `DOCUMENT_SQL` is the
  single definition; the migration's `CREATE INDEX` spells the same text
  (a test asserts both) and `plan_uses_index` (the `session_search_index`
  preflight row and a test) runs the `EXPLAIN`.
- **Scoping.** Every row comes from `Message.objects.for_actor(actor,
  workspace)` and is further restricted to conversations the actor created:
  never another member's, even in a company workspace.
- **Kept on this Mac.** A conversation with a file the owner kept from the
  cloud (`Conversation.local_only`, ADR-028) is left out unless the caller
  passes `include_local_only=True`. Only the owner's own search page and a
  chat that is itself `local_only` do: any other reader may hand the snippet
  to a cloud model.

The service makes no LLM call and writes nothing. Callers: the
`GET /api/v1/assistant/search` view (`assistant.search_views`) and the
`session_search` read tool (`assistant.search_tool`) and the MCP server's
tool of the same name (`mcp_server.tools`).
"""

from dataclasses import dataclass

from django.contrib.postgres.search import (
    SearchHeadline,
    SearchQuery,
    SearchRank,
    SearchVectorField,
)
from django.db import connection, transaction
from django.db.models import F, Func, TextField, Value

from assistant.models import Message
from memory.context import strip_invisible_formatting

INDEX_NAME = "assistant_message_content_search_gin"
SEARCH_CONFIG = "simple"
# The one expression the index is built over and every query matches.
DOCUMENT_SQL = "to_tsvector('simple'::regconfig, content)"

QUERY_MAX_CHARS = 200
SNIPPET_MAX_CHARS = 200
MAX_LIMIT = 20
# `ts_headline` highlight markers: Unicode private-use characters, so a
# snippet never carries markup -- the UI splits on them and renders text
# nodes; `plain_snippet` drops them for the model-facing tool.
HIGHLIGHT_START = ""
HIGHLIGHT_STOP = ""
_HEADLINE_OPTIONS = {
    "max_words": 30,
    "min_words": 10,
    "max_fragments": 2,
    "fragment_delimiter": " … ",
}
SEARCHABLE_ROLES = (Message.Role.USER, Message.Role.ASSISTANT)


class SearchError(Exception):
    """A refused search. `code` is a closed-vocabulary token."""

    def __init__(self, code):
        self.code = code
        super().__init__(code)


class MessageDocument(Func):
    """`to_tsvector('simple'::regconfig, <content>)` -- textually the index
    expression (`DOCUMENT_SQL`), with no COALESCE or cast that
    `SearchVector` would add and the planner would then fail to match."""

    template = "to_tsvector('simple'::regconfig, %(expressions)s)"
    output_field = SearchVectorField()


@dataclass(frozen=True)
class SearchHit:
    message_id: str
    conversation_id: str
    conversation_title: str
    role: str
    input_mode: str
    channel: str
    created_at: object
    snippet: str


def normalise_query(q):
    """The stripped query, or `SearchError` for an empty / over-long one
    (`QUERY_MAX_CHARS`). Format characters are removed so a pasted zero-width
    character cannot turn a real word into a non-match."""
    if not isinstance(q, str):
        raise SearchError("invalid_query")
    text = strip_invisible_formatting(q.replace(HIGHLIGHT_START, " ").replace(HIGHLIGHT_STOP, " "))
    text = " ".join(text.split())
    if not text:
        raise SearchError("empty_query")
    if len(text) > QUERY_MAX_CHARS:
        raise SearchError("query_too_long")
    return text


def _tsquery(text):
    return SearchQuery(text, search_type="websearch", config=SEARCH_CONFIG)


def matching(queryset, text):
    """`queryset` narrowed to the rows whose document matches `text`, with
    `rank` annotated. The WHERE clause is `DOCUMENT_SQL @@
    websearch_to_tsquery(...)`, which the GIN index serves."""
    query = _tsquery(text)
    document = MessageDocument(F("content"))
    return (
        queryset.annotate(document=document)
        .filter(document=query)
        .annotate(rank=SearchRank(document, query))
    )


def scoped_messages(*, actor, workspace, include_local_only=False):
    """The rows a search may ever return: `for_actor()` in `workspace`, only
    conversations `actor` created, user/assistant turns only, and none of a
    `local_only` conversation unless the caller asks (module docstring)."""
    if workspace is None:
        return Message.objects.none()
    rows = Message.objects.for_actor(actor, workspace=workspace).filter(
        conversation__created_by=actor,
        conversation__workspace=workspace,
        role__in=SEARCHABLE_ROLES,
    )
    return rows if include_local_only else rows.filter(conversation__local_only=False)


def _clip(snippet):
    snippet = " ".join((snippet or "").split())
    if len(snippet) <= SNIPPET_MAX_CHARS:
        return snippet
    clipped = snippet[: SNIPPET_MAX_CHARS - 1]
    # Never leave an unclosed highlight behind the cut.
    if clipped.count(HIGHLIGHT_START) > clipped.count(HIGHLIGHT_STOP):
        clipped += HIGHLIGHT_STOP
    return clipped + "…"


def _without_markers(expression):
    """`translate(<expression>, START || STOP, '')`: the text with both
    highlight marker characters removed (Postgres `translate` drops every
    character of the second argument that has no counterpart in the
    third)."""
    return Func(
        expression,
        Value(HIGHLIGHT_START + HIGHLIGHT_STOP),
        Value(""),
        function="translate",
        output_field=TextField(),
    )


def plain_snippet(snippet):
    return snippet.replace(HIGHLIGHT_START, "").replace(HIGHLIGHT_STOP, "")


def search_messages(*, actor, workspace, q, limit=10, include_local_only=False):
    """The actor's own messages in `workspace` matching `q`, best first
    (`ts_rank`, then newest). Snippets are `ts_headline` fragments capped at
    `SNIPPET_MAX_CHARS`, highlights marked with `HIGHLIGHT_START`/`STOP`.
    Raises `SearchError` for an invalid query; an actor outside the
    workspace simply gets nothing (`for_actor`). `include_local_only`: see the
    module docstring; leave it out for anything a model may read."""
    text = normalise_query(q)
    limit = max(1, min(int(limit), MAX_LIMIT))
    query = _tsquery(text)
    rows = (
        matching(
            scoped_messages(
                actor=actor, workspace=workspace, include_local_only=include_local_only
            ),
            text,
        )
        .annotate(
            headline=SearchHeadline(
                # The highlight markers are stripped from the stored text
                # first: a message that itself contains them can never fake
                # (or unbalance) a highlight in its snippet.
                _without_markers(F("content")),
                query,
                config=SEARCH_CONFIG,
                start_sel=HIGHLIGHT_START,
                stop_sel=HIGHLIGHT_STOP,
                **_HEADLINE_OPTIONS,
            )
        )
        .select_related("conversation")
        .order_by("-rank", "-created_at", "-id")[:limit]
    )
    return [
        SearchHit(
            message_id=str(row.pk),
            conversation_id=str(row.conversation_id),
            conversation_title=row.conversation.title,
            role=row.role,
            input_mode=row.input_mode,
            channel=row.channel,
            created_at=row.created_at,
            snippet=_clip(row.headline),
        )
        for row in rows
    ]


def explain_search(text="friday"):
    """The Postgres plan of the search's WHERE clause with sequential scans
    disabled for the statement, in its own rolled-back transaction: the
    planner then uses the GIN index iff the query expression matches the
    index expression (on a tiny table it would otherwise pick a seq scan
    whatever the index). No row is read or returned."""
    queryset = matching(Message.objects.all(), normalise_query(text)).values("pk")
    sql, params = queryset.query.sql_with_params()
    with transaction.atomic():
        with connection.cursor() as cursor:
            cursor.execute("SET LOCAL enable_seqscan = off")
            cursor.execute(f"EXPLAIN {sql}", params)
            plan = "\n".join(row[0] for row in cursor.fetchall())
        transaction.set_rollback(True)
    return plan


def plan_uses_index():
    return INDEX_NAME in explain_search()


def index_exists():
    with connection.cursor() as cursor:
        cursor.execute("SELECT 1 FROM pg_indexes WHERE indexname = %s", [INDEX_NAME])
        return cursor.fetchone() is not None
