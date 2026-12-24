"""`agent_delegate` -- the bounded sub-agent (Phase 17 D7, ADR-021
decision 8).

An **async read tool** the chat router may pick on a web turn:
`agent_delegate(task)` starts a child `Agent` row (`kind=delegate`,
`depth=1`, `parent_conversation`, `parent_message`) and returns; the child
runs in a worker (`agents.tasks.run_delegate_task`) and its summary comes
back to the conversation as one follow-up (`assistant.followups`, the
existing `PendingFollowUp` path), fenced there as
`<connector_result source="delegate">` -- it was built from untrusted pages.

The child is deliberately small:

- **Its own context.** The task text only -- no conversation history, no
  memory, no firm profile, no knowledge retrieval. The parent conversation
  is used for two things only: URL provenance (the web tools scope rule (b)
  by its id; rule (a) never applies, the child's `source_text` is empty) and
  the `personal_data` flag for provider routing, read fresh before every
  call.
- **A closed tool list.** `CHILD_TOOLS` = `web_search`, `web_fetch`,
  `browser_read`, each re-resolved from the read registry and run only if
  it is a `firm`, web-channel read with an enabled binding. Never
  `session_search` or any personal read (a delegate reads untrusted pages,
  so it must hold no personal data it could be talked into sending out),
  never `agent_delegate` (depth 1), never a gated tool or a connector write:
  the child proposes nothing, creates no card, writes nothing but its own
  `Agent`/`AgentStep` rows.
- **Bounds.** ≤ `AGENT_DELEGATE_MAX_STEPS` reads, ≤
  `AGENT_DELEGATE_MAX_GATEWAY_CALLS` gateway calls in all (one is always
  kept for the summary), ≤ `AGENT_DELEGATE_MAX_TOKENS` tokens, and
  `AGENT_DELEGATE_WALL_SECONDS` of wall clock -- then one summary call.
  One running delegate per conversation (a database constraint) and
  `AGENT_DELEGATE_PER_DAY` per workspace. Cancel = the existing agent
  cancel endpoint; the loop re-checks the row before every call.
- **Single door.** Every child call goes through the `InferenceGateway`
  (purposes `agent.delegate` / `agent.delegate_summary`, the active prompt
  version, the workspace, a `context_report` naming the child) -- one
  `ModelUsage` row each.

`agents` never imports `assistant` or `connectors`: the conversation model is
reached through the `Agent.parent_conversation` field, the web tools through
`tools.registry`.
"""

import json
import logging
import re
import time
import uuid
from datetime import datetime, timedelta

from django.conf import settings
from django.db import IntegrityError, transaction
from django.db.models import F
from django.utils import timezone
from rest_framework import serializers

from agents.models import Agent, AgentStep
from ai_core.exceptions import GatewayError, NoProviderAvailable
from ai_core.gateway import InferenceGateway
from ai_core.models import PromptTemplate
from audit.models import AuditLog
from audit.services import record_audit
from core.channels import CHANNEL_WEB
from memory.context import neutralize_fence, strip_invisible_formatting
from tools.registry import (
    ASYNC_FAILED,
    ASYNC_OK,
    ASYNC_RUNNING,
    ASYNC_TIMED_OUT,
    DATA_CLASS_FIRM,
    DATA_CLASS_PERSONAL,
    READ_MODE_ASYNC,
    AsyncReadHandle,
    AsyncReadOutcome,
    ReadResult,
    ReadToolError,
    ReadToolSpec,
    ToolCallContext,
    fetch_async_read,
    get_read_tool,
    notify_async_read,
    run_read_tool,
    start_async_read,
)
from workspaces.models import Workspace, WorkspaceMember

logger = logging.getLogger(__name__)

DELEGATE_TOOL = "agent_delegate"
SOURCE = "delegate"
# The closed list of reads a child may call (brief D7). Never a personal
# read, never `agent_delegate` itself, never a gated tool.
CHILD_TOOLS = ("web_search", "web_fetch", "browser_read")
assert DELEGATE_TOOL not in CHILD_TOOLS

PLANNER_PURPOSE = "agent.delegate"
SUMMARY_PURPOSE = "agent.delegate_summary"
PLANNER_PROMPT = "friday_agent_delegate"
SUMMARY_PROMPT = "friday_agent_delegate_summary"

TASK_MAX_CHARS = 1000
SUMMARY_MAX_CHARS = 4000
# How often the child polls an async read (`browser_read`), and the most it
# waits for one beyond that tool's own deadline.
ASYNC_POLL_SECONDS = 0.5
ASYNC_GRACE_SECONDS = 5
# The Celery soft limit of one child run: its wall clock plus room for the
# one summary call; the hard limit is 10 s more (agents/tasks.py).
SUMMARY_MARGIN_SECONDS = 90

_FENCE_WORDS = ("connector_result", "delegate_tools")
_LABEL = re.compile(r"[^a-z0-9_-]")
_CODE_FENCE = re.compile(r"^```(?:json)?\s*|\s*```$", re.IGNORECASE)

# Friday-authored replies a refused start answers the turn with.
RUNNING_REPLY = "Bu konuşmada zaten çalışan bir yardımcı var; bitince sonucunu yazacağım."
DAILY_CAP_REPLY = "Bugünkü yardımcı sınırına ulaşıldı; yarın yeniden deneyebilirsin."

_WRITER_ROLES = {
    WorkspaceMember.Role.OWNER,
    WorkspaceMember.Role.ADMIN,
    WorkspaceMember.Role.MEMBER,
}


class DelegateArgs(serializers.Serializer):
    """The one argument: the sub-task in the model's words. Invisible
    formatting characters are dropped; it is the child's whole context."""

    task = serializers.CharField(max_length=TASK_MAX_CHARS)

    def validate_task(self, value):
        value = strip_invisible_formatting(value.replace("\r", "")).strip()
        if not value:
            raise serializers.ValidationError("task must not be empty.")
        return value


# --- the parent conversation, reached through the Agent's own field ---


def _conversation_model():
    return Agent._meta.get_field("parent_conversation").related_model


def _uuid_or_none(value):
    try:
        return uuid.UUID(str(value))
    except (TypeError, ValueError, AttributeError):
        return None


def _child_context(conversation_id):
    """What a child read sees of the turn: the parent conversation's id
    only. `source_text` stays empty -- the task text is model-written, so
    the "owner wrote this URL" rule never applies to a child."""
    return ToolCallContext(conversation_id=str(conversation_id or ""))


def _spec_allowed(spec):
    return (
        isinstance(spec, ReadToolSpec)
        and spec.name in CHILD_TOOLS
        and spec.data_class == DATA_CLASS_FIRM
        and CHANNEL_WEB in spec.channels
    )


def _spec_available(spec, workspace, context):
    try:
        if spec.accepts_context:
            return bool(spec.is_available(workspace, context=context))
        return bool(spec.is_available(workspace))
    except Exception:  # noqa: BLE001 -- an availability probe never breaks the child
        logger.warning("delegate: availability check failed for %s", spec.name)
        return False


def child_specs(workspace, context):
    """The child tools usable right now, in `CHILD_TOOLS` order: registered,
    `firm`, web-channel and with an enabled binding in `workspace`."""
    specs = []
    for name in CHILD_TOOLS:
        spec = get_read_tool(name)
        if spec is not None and _spec_allowed(spec) and _spec_available(spec, workspace, context):
            specs.append(spec)
    return specs


def _prompt_version(name):
    template = PromptTemplate.objects.select_related("active_version").filter(name=name).first()
    if template is None or template.active_version_id is None:
        return None
    return template.active_version


# --- the read tool: availability, start, fetch ---


def is_available(workspace, context=None):
    """Offered only when at least one child tool is usable in this
    workspace. The router lists reads without a turn context, so the
    "inside a chat turn" requirement (a conversation to report back to) is
    enforced by `start_async`, which refuses an empty `conversation_id`."""
    conversation_id = getattr(context, "conversation_id", "") if context is not None else ""
    return bool(child_specs(workspace, _child_context(conversation_id)))


def _handle(agent):
    return AsyncReadHandle(id=str(agent.pk), tool=DELEGATE_TOOL)


def _day_start():
    now = timezone.localtime()
    return now.replace(hour=0, minute=0, second=0, microsecond=0)


def start_async(*, workspace, actor, args, channel, context=None):
    """`ReadToolSpec.start_async`: validate, check the caps, create the
    child row and dispatch it after commit. Raises `ReadToolError`."""
    if channel != CHANNEL_WEB:
        raise ReadToolError("channel_forbidden")
    serializer = DelegateArgs(data=args if isinstance(args, dict) else {})
    if not serializer.is_valid():
        raise ReadToolError("invalid_arguments")
    task = serializer.validated_data["task"]
    membership = (
        WorkspaceMember.objects.for_actor(actor, workspace=workspace).filter(user=actor).first()
    )
    if membership is None or membership.role not in _WRITER_ROLES:
        raise ReadToolError("out_of_scope")
    conversation_id = _uuid_or_none(getattr(context, "conversation_id", ""))
    if conversation_id is None:
        raise ReadToolError("not_available")
    conversation = (
        _conversation_model()
        .objects.for_actor(actor, workspace=workspace)
        .filter(pk=conversation_id)
        .first()
    )
    if conversation is None:
        raise ReadToolError("not_available")
    if not child_specs(workspace, _child_context(conversation.pk)):
        raise ReadToolError("not_available")
    if _prompt_version(PLANNER_PROMPT) is None or _prompt_version(SUMMARY_PROMPT) is None:
        raise ReadToolError("not_configured")
    parent_message_id = _uuid_or_none(getattr(context, "message_id", ""))

    outcome = "started"
    agent = None
    try:
        with transaction.atomic():
            # Serialise starts per workspace so the daily cap holds under
            # concurrent turns.
            Workspace.objects.select_for_update().filter(pk=workspace.pk).first()
            started_today = Agent.objects.filter(
                workspace=workspace, kind=Agent.Kind.DELEGATE, created_at__gte=_day_start()
            ).count()
            if started_today >= settings.AGENT_DELEGATE_PER_DAY:
                outcome = "rate_limited"
            elif Agent.objects.filter(
                kind=Agent.Kind.DELEGATE,
                parent_conversation=conversation,
                status=Agent.Status.RUNNING,
            ).exists():
                outcome = "delegate_running"
            else:
                agent = Agent.objects.create(
                    workspace=workspace,
                    kind=Agent.Kind.DELEGATE,
                    depth=1,
                    goal=task,
                    status=Agent.Status.RUNNING,
                    created_by=actor,
                    parent_conversation=conversation,
                    parent_message_id=parent_message_id,
                    deadline_at=timezone.now()
                    + timedelta(seconds=settings.AGENT_DELEGATE_WALL_SECONDS),
                )
    except IntegrityError:
        # The one-running-per-conversation constraint caught a race.
        outcome = "delegate_running"
    record_audit(
        action="agent.delegate.started" if agent is not None else "agent.delegate.refused",
        actor=actor,
        workspace=workspace,
        resource=agent,
        metadata={
            "tool": DELEGATE_TOOL,
            "channel": channel,
            "outcome": outcome,
            "task_chars": len(task),
        },
    )
    if agent is None:
        reply = RUNNING_REPLY if outcome == "delegate_running" else DAILY_CAP_REPLY
        raise ReadToolError(outcome, reply=reply)
    agent_id = str(agent.pk)
    transaction.on_commit(lambda: dispatch_delegate(agent_id))
    return _handle(agent)


def dispatch_delegate(agent_id):
    """Publish the child run; a broker failure never propagates (the
    recovery scan re-dispatches an unclaimed child)."""
    from agents.tasks import run_delegate_task

    if settings.CELERY_TASK_ALWAYS_EAGER:
        run_delegate_task.delay(agent_id)
        return
    try:
        run_delegate_task.delay(agent_id)
    except Exception:
        logger.exception("Failed to publish delegate %s to the broker", agent_id)


def fetch_async(handle):
    """`ReadToolSpec.fetch_async`: where the child stands. The summary is
    returned as plain (untrusted) text; the follow-up fences it."""
    agent_id = _uuid_or_none(handle.id)
    agent = (
        Agent.objects.filter(pk=agent_id, kind=Agent.Kind.DELEGATE).first()
        if agent_id is not None
        else None
    )
    if agent is None:
        return AsyncReadOutcome(status=ASYNC_FAILED, error_code="not_available")
    if agent.status == Agent.Status.RUNNING:
        return AsyncReadOutcome(status=ASYNC_RUNNING)
    if agent.status == Agent.Status.COMPLETED:
        summary = str((agent.result or {}).get("summary") or "")
        return AsyncReadOutcome(
            status=ASYNC_OK,
            result=ReadResult(
                text=summary,
                size=int((agent.result or {}).get("size") or len(summary)),
                truncated=bool((agent.result or {}).get("truncated")),
            ),
            data_class=DATA_CLASS_FIRM,
        )
    if agent.status == Agent.Status.CANCELLED:
        return AsyncReadOutcome(status=ASYNC_FAILED, error_code="cancelled")
    if agent.failure_reason == Agent.FailureReason.TIMED_OUT:
        return AsyncReadOutcome(status=ASYNC_TIMED_OUT, error_code="timed_out")
    return AsyncReadOutcome(status=ASYNC_FAILED, error_code=agent.failure_reason or "failed")


def build_spec():
    return ReadToolSpec(
        name=DELEGATE_TOOL,
        description=(
            "Hand one small, self-contained research task to a helper that can search the "
            "public web and read public pages, then reports back. Write the whole task in "
            "the argument: the helper sees nothing else (no conversation, no memory, no "
            "personal data), so never put personal details in it. The result arrives later "
            "as a follow-up."
        ),
        argument_serializer=DelegateArgs,
        data_class=DATA_CLASS_FIRM,
        channels=frozenset({CHANNEL_WEB}),
        execute=_no_sync_execute,
        is_available=is_available,
        source=SOURCE,
        mode=READ_MODE_ASYNC,
        start_async=start_async,
        fetch_async=fetch_async,
        label="Yardımcı araştırma",
        accepts_context=True,
    )


def _no_sync_execute(**kwargs):
    raise ReadToolError("not_available")


# --- the child run (worker) ---


def _describe_arguments(serializer_class):
    lines = []
    for name, field in serializer_class().fields.items():
        if field.read_only:
            continue
        kind = type(field).__name__.replace("Field", "").lower() or "value"
        bits = [kind, "required" if field.required else "optional"]
        max_length = getattr(field, "max_length", None)
        if max_length:
            bits.append(f"max {max_length} chars")
        lines.append(f"  - {name} ({', '.join(bits)})")
    return "\n".join(lines) or "  (no arguments)"


def render_tools_block(specs):
    """The Friday-authored list of the child's tools: name, description,
    argument names. Never connector-server text."""
    lines = ["", "", "<delegate_tools>"]
    for spec in specs:
        lines.append(f"{spec.name}: {spec.description}")
        lines.append("  arguments:")
        lines.append(_describe_arguments(spec.argument_serializer))
    lines.append("</delegate_tools>")
    return "\n".join(lines)


def render_read_block(*, tool, source, text):
    """One read's result (or Friday's note of its refusal) as fenced,
    bounded data -- the `render_connector_block` discipline: CR and format
    characters stripped, bounded, the fence neutralised LAST."""
    body = strip_invisible_formatting((text or "").replace("\r", ""))
    limit = settings.AGENT_DELEGATE_READ_MAX_CHARS
    if len(body) > limit:
        body = body[: limit - 1] + "…"
    body = neutralize_fence(body, *_FENCE_WORDS)
    source_label = _LABEL.sub("", (source or "").lower())[:40] or "web"
    tool_label = _LABEL.sub("", (tool or "").lower())[:40]
    return "\n".join(
        [
            "",
            f'<connector_result source="{source_label}" tool="{tool_label}">',
            body,
            "</connector_result>",
        ]
    )


def parse_decision(text):
    """The planner's reply -> `("done", None, None)`, `("read", tool, args)`
    or `None` (anything else; the child then stops reading)."""
    raw = _CODE_FENCE.sub("", (text or "").strip())
    try:
        data = json.loads(raw)
    except (TypeError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    action = data.get("action")
    if action == "done":
        return ("done", None, None)
    if action != "read":
        return None
    tool = data.get("tool")
    args = data.get("args", {})
    if not isinstance(tool, str) or not isinstance(args, dict) or len(args) > 10:
        return None
    return ("read", tool, args)


class _Stop(Exception):
    """The child ends without a summary (cancelled, conversation gone, no
    personal-data provider)."""

    def __init__(self, reason=""):
        self.reason = reason
        super().__init__(reason)


def _state(agent_id):
    """Fresh status, deadline, counters and the parent conversation's flag."""
    row = (
        Agent.objects.filter(pk=agent_id)
        .values(
            "status",
            "deadline_at",
            "gateway_calls_used",
            "tokens_used",
            "parent_conversation_id",
            "parent_conversation__personal_data",
            "parent_conversation__local_only",
        )
        .first()
    )
    if row is None or row["status"] != Agent.Status.RUNNING:
        raise _Stop("")
    if row["parent_conversation_id"] is None:
        raise _Stop(Agent.FailureReason.CONVERSATION_GONE)
    return row


def _count_call(agent_id, usage):
    tokens = 0
    if usage is not None:
        tokens = int(getattr(usage, "input_tokens", 0) or 0) + int(
            getattr(usage, "output_tokens", 0) or 0
        )
    Agent.objects.filter(pk=agent_id).update(
        gateway_calls_used=F("gateway_calls_used") + 1,
        tokens_used=F("tokens_used") + tokens,
        updated_at=timezone.now(),
    )


def _limits(state):
    return {
        "personal_data": bool(state["parent_conversation__personal_data"]),
        "local_only": bool(state["parent_conversation__local_only"]),
    }


def _call(agent, *, summary, prompt_version, system, task, limits, step):
    """One gateway call of the child -- the planner (`agent.delegate`) or
    the summary (`agent.delegate_summary`); always counted (the
    `ModelUsage` row exists whatever the outcome). Raises `GatewayError`
    on failure. Two literal call sites so the purpose coverage scan sees
    both purposes."""
    gateway = InferenceGateway()
    kwargs = {
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": task},
        ],
        "actor": agent.created_by,
        "workspace": agent.workspace,
        "prompt_version": prompt_version,
        "stream": False,
        "context_report": {"delegate_agent": str(agent.pk), "delegate_step": step},
        **limits,
    }
    try:
        if summary:
            result = gateway.complete(purpose=SUMMARY_PURPOSE, **kwargs)
        else:
            result = gateway.complete(purpose=PLANNER_PURPOSE, **kwargs)
    except GatewayError:
        _count_call(agent.pk, None)
        raise
    _count_call(agent.pk, result.usage)
    return result


def _wait_async(spec, handle, deadline):
    limit = min(
        deadline,
        timezone.now()
        + timedelta(seconds=getattr(settings, "BROWSER_TIMEOUT_SECONDS", 30) + ASYNC_GRACE_SECONDS),
    )
    while True:
        outcome = fetch_async_read(handle)
        if outcome.terminal:
            return outcome
        if timezone.now() >= limit:
            return AsyncReadOutcome(status=ASYNC_TIMED_OUT, error_code="timeout")
        time.sleep(ASYNC_POLL_SECONDS)


def _run_child_read(agent, *, tool, args, deadline):
    """Run one child read. Returns `(outcome_code, ReadResult | None)`;
    never raises for a refused or failed read."""
    context = _child_context(agent.parent_conversation_id)
    spec = get_read_tool(tool) if tool in CHILD_TOOLS else None
    if spec is None or not _spec_allowed(spec):
        return "tool_not_allowed", None
    if not _spec_available(spec, agent.workspace, context):
        return "not_available", None
    try:
        if spec.mode == READ_MODE_ASYNC:
            handle = start_async_read(
                spec,
                workspace=agent.workspace,
                actor=agent.created_by,
                args=args,
                channel=CHANNEL_WEB,
                context=context,
            )
            outcome = _wait_async(spec, handle, deadline)
            if outcome.status != ASYNC_OK or outcome.result is None:
                return (outcome.error_code or outcome.status or "failed"), None
            result, data_class = outcome.result, outcome.data_class
        else:
            result = run_read_tool(
                spec,
                workspace=agent.workspace,
                actor=agent.created_by,
                args=args,
                channel=CHANNEL_WEB,
                context=context,
            )
            data_class = ""
    except ReadToolError as exc:
        return exc.code, None
    if DATA_CLASS_PERSONAL in (data_class, getattr(result, "data_class", "")):
        # A delegate holds no personal data, whatever a read claims to be.
        return "personal_refused", None
    return "ok", result


def _record_step(agent, *, order, tool, code, result):
    """The child's own bookkeeping: tool, closed outcome code, size --
    never the arguments (a search query or URL) and never the page text."""
    size = int(getattr(result, "size", 0) or len(getattr(result, "text", "") or ""))
    AgentStep.objects.create(
        agent=agent,
        order=order,
        kind=AgentStep.Kind.READ,
        description=tool[:64],
        status=AgentStep.Status.SUCCEEDED if code == "ok" else AgentStep.Status.FAILED,
        payload={"tool": tool[:64]},
        result={"outcome": code, "size": size if code == "ok" else 0},
    )
    record_audit(
        action="agent.delegate.read",
        actor=agent.created_by,
        actor_type=AuditLog.ActorType.AGENT,
        workspace=agent.workspace,
        resource=agent,
        metadata={"tool": tool[:64], "outcome": code, "step": order},
    )


def _finish(agent_id, *, status, failure_reason="", result=None):
    """Compare-and-swap end of the child (a cancel that landed first wins),
    then wake the follow-up. Returns whether this call ended it."""
    fields = {"status": status, "failure_reason": failure_reason, "updated_at": timezone.now()}
    if result is not None:
        fields["result"] = result
    with transaction.atomic():
        updated = Agent.objects.filter(
            pk=agent_id, kind=Agent.Kind.DELEGATE, status=Agent.Status.RUNNING
        ).update(**fields)
        agent = Agent.objects.select_related("workspace", "created_by").get(pk=agent_id)
        if updated:
            record_audit(
                action="agent.delegate.finished",
                actor=agent.created_by,
                actor_type=AuditLog.ActorType.AGENT,
                workspace=agent.workspace,
                resource=agent,
                metadata={
                    "status": status,
                    "reason": failure_reason,
                    "gateway_calls": agent.gateway_calls_used,
                    "tokens": agent.tokens_used,
                    "reads": agent.steps.count(),
                },
            )
            handle = _handle(agent)
            transaction.on_commit(lambda: notify_async_read(handle))
    return bool(updated)


def fail_delegate(agent_id, reason):
    return _finish(agent_id, status=Agent.Status.FAILED, failure_reason=reason)


def _claim(agent_id):
    """At most one worker runs a child: the first marks `result.claimed`."""
    return bool(
        Agent.objects.filter(
            pk=agent_id, kind=Agent.Kind.DELEGATE, status=Agent.Status.RUNNING, result={}
        ).update(result={"claimed_at": timezone.now().isoformat()}, updated_at=timezone.now())
    )


def run_delegate(agent_id):
    """The child loop (see the module docstring). Returns the final status
    or `None` when there was nothing to run."""
    if not _claim(agent_id):
        return None
    agent = Agent.objects.select_related("workspace", "created_by").get(pk=agent_id)
    planner_version = _prompt_version(PLANNER_PROMPT)
    summary_version = _prompt_version(SUMMARY_PROMPT)
    if planner_version is None or summary_version is None:
        fail_delegate(agent_id, Agent.FailureReason.DELEGATE_ERROR)
        return Agent.Status.FAILED
    task = agent.goal
    blocks = []
    reads = 0
    try:
        while True:
            state = _state(agent_id)
            if timezone.now() >= state["deadline_at"]:
                break
            if reads >= settings.AGENT_DELEGATE_MAX_STEPS:
                break
            # Always keep one call for the summary.
            if state["gateway_calls_used"] + 2 > settings.AGENT_DELEGATE_MAX_GATEWAY_CALLS:
                break
            if state["tokens_used"] >= settings.AGENT_DELEGATE_MAX_TOKENS:
                break
            specs = child_specs(agent.workspace, _child_context(agent.parent_conversation_id))
            if not specs:
                break
            limits = _limits(state)
            try:
                planned = _call(
                    agent,
                    summary=False,
                    prompt_version=planner_version,
                    system=planner_version.content + render_tools_block(specs) + "".join(blocks),
                    task=task,
                    limits=limits,
                    step=reads + 1,
                )
            except NoProviderAvailable as exc:
                if any(limits.values()):
                    raise _Stop(Agent.FailureReason.LOCAL_MODEL_REQUIRED) from exc
                break
            except GatewayError:
                break
            decision = parse_decision(planned.text)
            if decision is None or decision[0] == "done":
                break
            _action, tool, args = decision
            reads += 1
            code, result = _run_child_read(
                agent, tool=tool, args=args, deadline=state["deadline_at"]
            )
            _record_step(agent, order=reads, tool=tool, code=code, result=result)
            if code == "ok":
                spec = get_read_tool(tool)
                blocks.append(
                    render_read_block(
                        tool=tool, source=getattr(spec, "source", "") or "web", text=result.text
                    )
                )
            else:
                blocks.append(
                    render_read_block(
                        tool=tool, source="friday", text=f"The read was refused or failed: {code}."
                    )
                )

        state = _state(agent_id)
        limits = _limits(state)
        try:
            summary = _call(
                agent,
                summary=True,
                prompt_version=summary_version,
                system=summary_version.content + "".join(blocks),
                task=task,
                limits=limits,
                step=reads + 1,
            )
        except NoProviderAvailable as exc:
            if any(limits.values()):
                raise _Stop(Agent.FailureReason.LOCAL_MODEL_REQUIRED) from exc
            fail_delegate(agent_id, Agent.FailureReason.SUMMARY_ERROR)
            return Agent.Status.FAILED
        except GatewayError:
            fail_delegate(agent_id, Agent.FailureReason.SUMMARY_ERROR)
            return Agent.Status.FAILED
    except _Stop as stop:
        if stop.reason:
            fail_delegate(agent_id, stop.reason)
            return Agent.Status.FAILED
        return None  # cancelled meanwhile: the cancel already woke the follow-up

    text = (summary.text or "").strip()
    if not text:
        fail_delegate(agent_id, Agent.FailureReason.SUMMARY_ERROR)
        return Agent.Status.FAILED
    truncated = len(text) > SUMMARY_MAX_CHARS
    result = {
        "summary": text[:SUMMARY_MAX_CHARS],
        "size": len(text),
        "truncated": truncated,
        "reads": reads,
    }
    if _finish(agent_id, status=Agent.Status.COMPLETED, result=result):
        return Agent.Status.COMPLETED
    return None


# --- recovery (agents.execution.recover_stale_agent_execution) ---


# Past this much time after its claim, a `running` child's worker is gone:
# the task's hard limit (wall clock + summary margin + 10 s, agents/tasks.py)
# has passed, plus a minute of slack.
LOST_AFTER_CLAIM_SLACK_SECONDS = 60


def _claimed_at(result):
    """The claim time `_claim` stored, or None (unclaimed / unreadable)."""
    value = result.get("claimed_at") if isinstance(result, dict) else None
    if not isinstance(value, str):
        return None
    try:
        claimed = datetime.fromisoformat(value)
    except ValueError:
        return None
    return claimed if timezone.is_aware(claimed) else None


def recover_stale_delegates(now=None):
    """A child whose worker never claimed it (a lost broker publish) is
    re-dispatched while its deadline allows. A `running` child lost its
    worker -- and fails `worker_lost` (its follow-up is woken) -- once the
    worker's hard limit, counted from the **claim**, is well past: a child
    claimed late (a queue backlog) still has its whole soft limit, so its
    deadline alone never decides. An unclaimed child, or one whose claim
    time is unreadable, falls back to the deadline plus the same limit."""
    now = now or timezone.now()
    redispatched = lost = 0
    dispatch_cutoff = now - timedelta(seconds=settings.AGENT_DISPATCH_RECOVERY_GRACE_SECONDS)
    unclaimed = Agent.objects.filter(
        kind=Agent.Kind.DELEGATE,
        status=Agent.Status.RUNNING,
        result={},
        created_at__lt=dispatch_cutoff,
        deadline_at__gt=now,
    ).values_list("pk", flat=True)
    for agent_id in list(unclaimed):
        dispatch_delegate(str(agent_id))
        redispatched += 1
    run_limit = timedelta(seconds=SUMMARY_MARGIN_SECONDS + 10 + LOST_AFTER_CLAIM_SLACK_SECONDS)
    claim_limit = run_limit + timedelta(seconds=settings.AGENT_DELEGATE_WALL_SECONDS)
    running = Agent.objects.filter(
        kind=Agent.Kind.DELEGATE, status=Agent.Status.RUNNING
    ).values_list("pk", "result", "deadline_at")
    stale = []
    for agent_id, result, deadline_at in list(running):
        claimed = _claimed_at(result)
        if claimed is not None:
            if claimed < now - claim_limit:
                stale.append(agent_id)
        elif deadline_at is not None and deadline_at < now - run_limit:
            stale.append(agent_id)
    for agent_id in stale:
        if fail_delegate(agent_id, Agent.FailureReason.WORKER_LOST):
            lost += 1
    return {"redispatched_delegates": redispatched, "lost_delegates": lost}
