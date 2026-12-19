"""The flow engine (Phase 14 D5, branch 1: manual, attended runs).

`execute(run)` walks the version's steps in order and records one
`FlowStepRun` per executed (or skipped) step. Read steps go through
`tools.registry.run_read_tool` -- the only sanctioned call site -- over the
web channel (the owner pressed "Run"), so the read tool's own refusals,
data classes and audit rows apply. While a run executes, the request-id
context var carries `flowrun:<id>`, so every audit row an effect writes is
attributable to the run (ADR-019 decision 9).

Errors never store exception text: each failure is a closed code.
`UnattendedDenied` is a `BaseException`; it is caught by name per step.

Phase 20 D2 (ADR-024 decision 1): a `read` or `llm` step may carry a
`retry` policy. Only a failure the step itself marks `retryable` (a
transient read code, a transient gateway failure) is tried again, after an
in-task backoff bounded per attempt, per run and by the run's deadline.
Every attempt is its own executed step and `FlowStepRun` row. Nothing else
is ever retried: not an `approval` step, not a card's execution.
"""

import hashlib
import json
import random
import re
import time
from contextlib import contextmanager
from dataclasses import dataclass, field

from django.conf import settings
from django.db import connection, transaction
from django.utils import timezone

from ai_core.exceptions import BudgetExceeded, GatewayError
from ai_core.gateway import InferenceGateway
from ai_core.models import PromptTemplate
from audit.unattended import DenialRecorder
from core.channels import CHANNEL_FLOW, CHANNEL_SYSTEM, CHANNEL_WEB
from core.context import request_id_var
from core.unattended import UnattendedDenied, unattended_run
from flows import templates, triggers
from flows.models import FlowRun, FlowStepRun
from memory.ingestion.scrubber import scrub_text, scrub_value, truncate_scrubbed
from tools import registry

READ_CHANNEL = CHANNEL_WEB
LLM_PURPOSE = "flows.llm"
LLM_PROMPT_NAME = "friday_flows_llm"
LLM_OUTPUT_MAX_CHARS = 4000

# Phase 20 D2: the closed sets that may be retried. A read's own transient
# codes (`connectors.mcp_client.ConnectorError`, re-raised as
# `ReadToolError(code)`); `rate_limited` is not one -- the provider asked us
# to stop, and the next trigger tries again.
RETRYABLE_READ_CODES = frozenset({"timeout", "transport_error", "proxy_unavailable"})
RETRY_STEP_KINDS = frozenset({"read", "llm"})
# The backoff sleeps in slices of at most this long, checking cancel between.
RETRY_SLEEP_SLICE_S = 5.0
RETRY_JITTER = 0.2

# Injectable clock (tests replace these module functions).
_monotonic = time.monotonic
_sleep = time.sleep
_jitter = random.uniform


def _llm_prompt():
    template = (
        PromptTemplate.objects.select_related("active_version").filter(name=LLM_PROMPT_NAME).first()
    )
    return template.active_version if template is not None else None


_TAG_RE = re.compile(r"<(\s*/?\s*)(flow_data|owner_instruction)", re.IGNORECASE)


def _fence(text: str) -> str:
    """Data can neither close its fence nor forge an instruction block:
    every `<flow_data`, `</FLOW_DATA`, `< owner_instruction` ... in it
    loses its `<`."""
    return _TAG_RE.sub(lambda m: "‹" + m.group(1) + m.group(2), text)


class StepFailed(Exception):
    """A step failed with closed `code`. `retryable` is set only by
    `step_read` (a transient read code) and `step_llm` (a transient gateway
    failure); the retry loop retries nothing else."""

    def __init__(self, code, *, retryable=False):
        self.code = code
        self.retryable = retryable
        super().__init__(code)


class RunCancelled(Exception):
    pass


class Paused(Exception):
    """An approval step created its card; the run waits for the owner."""

    def __init__(self, request_id, index):
        self.request_id = request_id
        self.index = index
        super().__init__("paused")


class WaitingOnChild(Exception):
    """Phase 21 D5: a `subflow` step created its child run; the run waits on
    it like on a card (handled like `Paused`)."""

    def __init__(self, child_id, output):
        self.child_id = child_id
        self.output = output
        super().__init__("waiting_on_child")


@contextmanager
def _workspace_lock(workspace_id):
    """A session-level Postgres advisory lock per workspace (no-op on other
    databases)."""
    if connection.vendor != "postgresql":
        yield
        return
    key = int(hashlib.sha256(f"flows-cards:{workspace_id}".encode()).hexdigest()[:15], 16)
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_advisory_lock(%s)", [key])
    try:
        yield
    finally:
        with connection.cursor() as cursor:
            cursor.execute("SELECT pg_advisory_unlock(%s)", [key])


def proposable_gated_tools() -> list[str]:
    """Gated tools a flow's approval step may propose: the same set the chat
    router and planner may propose (`list_tool_names` leaves out
    system-only and person-only tools)."""
    names = []
    for name in registry.list_tool_names():
        tool = registry.get_tool(name)
        if tool is not None and tool.gated:
            names.append(name)
    return names


def readable_tools(workspace) -> list[str]:
    """Read tools a v1 flow may name in this workspace: sync, allowed over
    the web channel and available (bound) here; a context read only when it
    opts into `flow_context` (Phase 17 D3: the web tools)."""
    return [
        spec.name
        for spec in registry.list_read_tools(workspace=workspace, channel=READ_CHANNEL)
        if spec.mode == registry.READ_MODE_SYNC and (not spec.accepts_context or spec.flow_context)
    ]


def literal_argument_text(args) -> str:
    """The step's argument strings that contain no template, joined: what
    a `flow_context` read gets as `ToolCallContext.source_text` (Phase 17
    D3). A value rendered from an earlier step's output is never in it, so
    the web tools' "the owner wrote this URL" rule holds in a flow too."""
    if not isinstance(args, dict):
        return ""
    return "\n".join(
        value
        for value in args.values()
        if isinstance(value, str) and not templates.TEMPLATE_RE.search(value)
    )


def _size(value) -> int:
    return len(json.dumps(value, ensure_ascii=False, default=str).encode())


MAX_DEPTH = 8
MAX_KEY_CHARS = 64


# One canonical lowercase UUID and nothing else: a peer, flow, run or resource
# id. Bare 32 hex (a Notion id without dashes) looks like an API key and is
# not exempt.
_ID_VALUE = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[1-8][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}")


def _scrub_string(text):
    """`scrub_text`, except for a string that is exactly one UUID. About 1
    random uuid4 in 220 holds a digit run the scrubber reads as a phone, card
    or TCKN; redacting it breaks the id (a card for a peer that does not
    exist). A UUID inside longer text is scrubbed like the rest of it."""
    return text if _ID_VALUE.fullmatch(text) else scrub_text(text).text


def _scrubbed(value, _depth=0):
    """Scrub a JSON value, keeping its structure: every string and every
    dict key goes through `_scrub_string`; keys are cut to 64 characters;
    containers deeper than `MAX_DEPTH` become `None`. Non-finite floats
    and non-JSON scalars are normalised like `scrub_value` does."""
    if value is None or isinstance(value, (bool, int)):
        return value
    if isinstance(value, float):
        return scrub_value(value)[0]
    if isinstance(value, str):
        return _scrub_string(value)
    if _depth >= MAX_DEPTH:
        return None
    if isinstance(value, dict):
        return {
            truncate_scrubbed(_scrub_string(str(key)), MAX_KEY_CHARS): _scrubbed(item, _depth + 1)
            for key, item in value.items()
        }
    if isinstance(value, (list, tuple)):
        return [_scrubbed(item, _depth + 1) for item in value]
    return _scrub_string(str(value))


def compare(left, op, right) -> bool:
    if op == "empty":
        return left in (None, "", [], {})
    if op == "not_empty":
        return left not in (None, "", [], {})
    if op == "eq":
        return left == right
    if op == "ne":
        return left != right
    if op == "contains":
        if isinstance(left, str) and isinstance(right, str):
            return right in left
        if isinstance(left, list):
            return right in left
        return False
    numbers = all(
        isinstance(value, (int, float)) and not isinstance(value, bool) for value in (left, right)
    )
    strings = isinstance(left, str) and isinstance(right, str)
    if not (numbers or strings):
        return False
    return {
        "gt": left > right,
        "ge": left >= right,
        "lt": left < right,
        "le": left <= right,
    }[op]


@dataclass
class _State:
    run: FlowRun
    deadline: float
    executed: int = 0
    position: int = 0
    stored_bytes: int = 0
    messages: list = field(default_factory=list)
    # Phase 20 D2: the total backoff slept in this run (capped per run).
    retry_slept: float = 0.0


class Engine:
    """`unattended=False`: the owner pressed Run (reads over the web
    channel, any readable tool). `unattended=True`: an approved version
    runs inside its allowlist (reads over the `flow` channel, only the
    allowlisted tools; `run_read_tool` re-checks both)."""

    def __init__(self, run: FlowRun, *, unattended=False, allowed_tools=None):
        self.run = run
        self.workspace = run.workspace
        self.actor = run.requested_by
        self.unattended = unattended
        self.channel = CHANNEL_FLOW if unattended else READ_CHANNEL
        self.allowed_tools = (
            frozenset(allowed_tools) if unattended else frozenset(readable_tools(self.workspace))
        )
        self.state = _State(run=run, deadline=_monotonic() + settings.FLOWS_RUN_TIMEOUT_S)

    # --- context -----------------------------------------------------

    def _check_budget(self):
        if _monotonic() > self.state.deadline:
            raise StepFailed("timeout")
        if self.state.executed >= settings.FLOWS_MAX_EXECUTED_STEPS:
            raise StepFailed("limit_exceeded")
        self._check_cancelled()

    def _check_cancelled(self):
        if FlowRun.objects.filter(pk=self.run.pk, status=FlowRun.Status.CANCELLED).exists():
            raise RunCancelled()

    def _record(
        self,
        step,
        path,
        status,
        *,
        output=None,
        error="",
        started=None,
        truncated=False,
        attempt=1,
        request_id=None,
    ):
        duration = int((_monotonic() - started) * 1000) if started else 0
        size = _size(output) if output is not None else 0
        self.state.stored_bytes += size
        if self.state.stored_bytes > settings.FLOWS_RUN_OUTPUT_MAX_BYTES:
            output, truncated = None, True
            error = error or "limit_exceeded"
            status = FlowStepRun.Status.FAILED
        FlowStepRun.objects.create(
            run=self.run,
            step_id=step["id"],
            path=path,
            kind=step["kind"],
            position=self.state.position,
            status=status,
            output=output,
            output_truncated=truncated,
            error_code=error,
            duration_ms=duration,
            attempt=attempt,
            request_id=request_id,
        )
        self.state.position += 1
        if error == "limit_exceeded" and status == FlowStepRun.Status.FAILED:
            raise StepFailed("limit_exceeded")

    # --- steps -------------------------------------------------------

    top_index = 0

    def run_steps(self, steps, context, prefix=""):
        last = None
        for step in steps:
            last = self.run_step(step, context, f"{prefix}{step['id']}")
        return last

    def run_top(self, steps, context, start=0):
        for index in range(start, len(steps)):
            self.top_index = index
            self.run_step(steps[index], context, steps[index]["id"])

    def run_step(self, step, context, path):
        """Run one step, retrying it under its `retry` policy (Phase 20 D2).
        Only `read` and `llm` steps can carry one (the schema refuses it
        elsewhere, and the kind is checked again here), and only a
        `retryable` failure is tried again."""
        policy = step.get("retry") if step["kind"] in RETRY_STEP_KINDS else None
        attempts = policy["attempts"] if policy else 1
        attempt = 1
        while True:
            try:
                return self._run_attempt(step, context, path, attempt)
            except StepFailed as exc:
                if not exc.retryable or attempt >= attempts:
                    raise
                delay = self._retry_delay(policy, attempt + 1)
                if delay is None:
                    raise
                self._backoff(delay)
                attempt += 1

    def _retry_delay(self, policy, attempt):
        """Attempt `n` (n >= 2) waits `backoff_seconds * 2^(n-2)` +-20 %,
        capped at `FLOWS_RETRY_MAX_DELAY_S`. `None` when the wait would pass
        the run's total retry sleep cap or its deadline: the step then fails
        with its last code."""
        base = policy["backoff_seconds"] * 2 ** (attempt - 2)
        delay = base * (1 + _jitter(-RETRY_JITTER, RETRY_JITTER))
        delay = max(0.0, min(delay, float(settings.FLOWS_RETRY_MAX_DELAY_S)))
        if self.state.retry_slept + delay > settings.FLOWS_RETRY_MAX_TOTAL_S:
            return None
        if _monotonic() + delay >= self.state.deadline:
            return None
        return delay

    def _backoff(self, delay):
        """Sleep in the task in slices, checking cancel between them, so a
        cancel during the backoff ends the run `cancelled` promptly."""
        self.state.retry_slept += delay
        remaining = delay
        while remaining > 0:
            self._check_cancelled()
            chunk = min(remaining, RETRY_SLEEP_SLICE_S)
            _sleep(chunk)
            remaining -= chunk

    def _run_attempt(self, step, context, path, attempt):
        # Every step counts -- skipped ones too -- so `when: false` inside
        # nested loops cannot create rows without bound. Every retry
        # attempt counts too (Phase 20 D2).
        self._check_budget()
        self.state.executed += 1
        started = _monotonic()
        extra = frozenset(context) - templates.ROOTS
        try:
            if "when" in step:
                when = step["when"]
                left = templates.render(when.get("left"), context, extra_roots=extra)
                right = templates.render(when.get("right"), context, extra_roots=extra)
                if not compare(left, when["op"], right):
                    context["steps"][step["id"]] = None
                    self._record(
                        step, path, FlowStepRun.Status.SKIPPED, started=started, attempt=attempt
                    )
                    return None
            output, truncated = getattr(self, f"step_{step['kind']}")(step, context, path, extra)
        except templates.TemplateError:
            self._record(
                step,
                path,
                FlowStepRun.Status.FAILED,
                error="template_error",
                started=started,
                attempt=attempt,
            )
            raise StepFailed("template_error") from None
        except StepFailed as exc:
            self._record(
                step,
                path,
                FlowStepRun.Status.FAILED,
                error=exc.code,
                started=started,
                attempt=attempt,
            )
            raise
        except UnattendedDenied:
            self._record(
                step,
                path,
                FlowStepRun.Status.FAILED,
                error="unattended_denied",
                started=started,
                attempt=attempt,
            )
            raise StepFailed("unattended_denied") from None
        except WaitingOnChild as waiting:
            context["steps"][step["id"]] = waiting.output
            self._record(
                step,
                path,
                FlowStepRun.Status.SUCCEEDED,
                output=waiting.output,
                started=started,
                attempt=attempt,
            )
            raise
        except Paused as paused:
            output = {"request_id": str(paused.request_id), "decision": "pending"}
            context["steps"][step["id"]] = output
            # Phase 20 D3: the card's id, indexed (the drain's `self_card`).
            self._record(
                step,
                path,
                FlowStepRun.Status.SUCCEEDED,
                output=output,
                started=started,
                attempt=attempt,
                request_id=paused.request_id,
            )
            raise
        context["steps"][step["id"]] = output
        if step["kind"] != "foreach":
            self._record(
                step,
                path,
                FlowStepRun.Status.SUCCEEDED,
                output=output,
                started=started,
                truncated=truncated,
                attempt=attempt,
            )
        else:
            self._record(
                step,
                path,
                FlowStepRun.Status.SUCCEEDED,
                output={"count": output["count"]},
                started=started,
                attempt=attempt,
            )
        return output

    def step_read(self, step, context, path, extra):
        if step["tool"] not in self.allowed_tools:
            raise StepFailed("read_refused")
        spec = registry.get_read_tool(step["tool"])
        if spec is None:
            raise StepFailed("read_refused")
        raw_args = step.get("args", {})
        args = templates.render(raw_args, context, extra_roots=extra)
        call_context = None
        if spec.accepts_context:
            if not spec.flow_context:
                raise StepFailed("read_refused")
            call_context = registry.ToolCallContext(source_text=literal_argument_text(raw_args))
        try:
            result = registry.run_read_tool(
                spec,
                workspace=self.workspace,
                actor=self.actor,
                args=args,
                channel=self.channel,
                context=call_context,
            )
        except registry.ReadToolError as exc:
            # Phase 20 D2: keep the read's own closed code -- a transient
            # failure is `read_unavailable` (retryable), anything else stays
            # a refusal.
            if getattr(exc, "code", None) in RETRYABLE_READ_CODES:
                raise StepFailed("read_unavailable", retryable=True) from None
            raise StepFailed("read_refused") from None
        except UnattendedDenied:
            raise
        except Exception:  # noqa: BLE001 -- a tool's own failure is a closed code
            raise StepFailed("read_failed") from None
        output = {
            "text": _scrubbed(result.text or ""),
            "data": _scrubbed(result.structured),
            "truncated": bool(result.truncated),
        }
        limit = settings.FLOWS_STEP_OUTPUT_MAX_BYTES
        if _size(output) <= limit:
            return output, False
        if output["data"] is not None:
            # The structure is what templates address; the text is the same
            # content rendered. Keep the data and drop the text first.
            data_only = {**output, "text": ""}
            if _size(data_only) <= limit:
                return data_only, True
        output["data"] = None
        text = output["text"]
        while text and _size({**output, "text": text}) > limit:
            text = text[: max(0, len(text) * 3 // 4)]
        return {**output, "text": text, "truncated": True}, True

    def step_transform(self, step, context, path, extra):
        output = _scrubbed(templates.render(step["set"], context, extra_roots=extra))
        if _size(output) > settings.FLOWS_STEP_OUTPUT_MAX_BYTES:
            raise StepFailed("limit_exceeded")
        return output, False

    def step_llm(self, step, context, path, extra):
        """One gateway call (purpose `flows.llm`): the Friday system prompt,
        then the owner's literal instruction and the rendered data, fenced
        as data. Always `personal_data=True` -- a flow mixes sources, so
        only personal-data (local) providers are eligible (ADR-019
        decision 8)."""
        data = templates.render(step.get("data"), context, extra_roots=extra)
        data_text = templates._to_text(data)
        prompt = _llm_prompt()
        if prompt is None:
            # Deterministic: a missing prompt is never retried.
            raise StepFailed("llm_unavailable")
        messages = [
            {"role": "system", "content": prompt.content},
            {
                "role": "user",
                "content": (
                    f"<owner_instruction>\n{step['instruction']}\n</owner_instruction>\n"
                    f"<flow_data>\n{_fence(data_text)}\n</flow_data>"
                ),
            },
        ]
        try:
            result = InferenceGateway().complete(
                LLM_PURPOSE,
                messages,
                actor=self.actor,
                workspace=self.workspace,
                prompt_version=prompt,
                personal_data=True,
                params={"max_tokens": step.get("max_tokens", 400)},
                context_report={"flows": {"run": str(self.run.pk), "step": path}},
            )
        except BudgetExceeded:
            raise StepFailed("budget_exceeded") from None
        except GatewayError as exc:
            # Phase 20 D2: retryable only when the gateway itself says the
            # failure is transient (after its own chain and key-pool
            # fallback) and it is not a rate limit -- a provider that asked
            # us to stop is not asked again in the same run.
            transient = bool(exc.retryable) and exc.error_type != "rate_limit"
            raise StepFailed("llm_unavailable", retryable=transient) from None
        text = _scrubbed((result.text or "").strip())[:LLM_OUTPUT_MAX_CHARS]
        return {"text": text}, False

    def step_approval(self, step, context, path, extra):
        """Propose the gated tool as a card (origin `flow`) and pause. The
        owner decides it on /approvals; a decision resumes the run."""
        from approvals.models import ApprovalRequest
        from approvals.services import ApprovalServiceError, create_request, revoke_request

        tool = registry.get_tool(step["tool"])
        if tool is None or not tool.gated or step["tool"] not in proposable_gated_tools():
            raise StepFailed("card_refused")
        args = _scrubbed(templates.render(step.get("args", {}), context, extra_roots=extra))
        payload = {"arguments": args} if tool.draft_arguments is not None else args
        # `create_request` runs some tools' prechecks outside any transaction,
        # so the cap is held by a per-workspace advisory lock instead.
        with _workspace_lock(self.workspace.pk):
            pending = ApprovalRequest.objects.filter(
                workspace=self.workspace,
                origin=ApprovalRequest.Origin.FLOW,
                status=ApprovalRequest.Status.PENDING,
            ).count()
            if pending >= settings.FLOWS_MAX_PENDING_CARDS:
                raise StepFailed("card_limit")
            try:
                request = create_request(
                    workspace=self.workspace,
                    actor=self.actor,
                    tool_name=step["tool"],
                    payload=payload,
                    origin=ApprovalRequest.Origin.FLOW,
                    channel=CHANNEL_SYSTEM,
                )
            except (ApprovalServiceError, registry.ToolValidationError):
                raise StepFailed("card_refused") from None
        # Wait at once, with everything a resume needs, so a decision can
        # never find the run half-paused.
        output = {"request_id": str(request.pk), "decision": "pending"}
        context["steps"][step["id"]] = output
        waiting = FlowRun.objects.filter(pk=self.run.pk, status=FlowRun.Status.RUNNING).update(
            status=FlowRun.Status.WAITING,
            waiting_request_id=request.pk,
            # Phase 21 closeout: a waiting run's `segment_started_at` is its
            # park time (`flows.subflows.wait_started`); the resume claim
            # stamps it again for the next segment.
            segment_started_at=timezone.now(),
            messages=self.state.messages,
            step_count=self.state.executed,
            state={
                "steps": context["steps"],
                "next": self.top_index + 1,
                "approval_step": step["id"],
                "executed": self.state.executed,
                "position": self.state.position + 1,
                "stored_bytes": self.state.stored_bytes,
                # Phase 20 D2: the retry sleep cap is per run, across a pause.
                "retry_slept": self.state.retry_slept,
                "messages": self.state.messages,
            },
        )
        if not waiting:
            # Cancelled while the card was being made: withdraw it. The step
            # row is written first, with the card's id, so the expiry this
            # revoke emits is recognisable as this flow's own card.
            try:
                self._record(
                    step,
                    path,
                    FlowStepRun.Status.FAILED,
                    output={"request_id": str(request.pk), "decision": "withdrawn"},
                    error="cancelled",
                    request_id=request.pk,
                )
            finally:
                revoke_request(approval_request=request, actor=None)
            raise RunCancelled()
        raise Paused(request.pk, self.top_index)

    def step_subflow(self, step, context, path, extra):
        """Phase 21 D5 (ADR-025 decision 1): start the pinned callee as a
        child run and wait on it. The rendered input is scrubbed and
        bounded; `flows.subflows.start_child` creates the child and parks
        this run in one transaction and dispatches nothing (the task does,
        after this engine has left its unattended context). The child shares
        the tree's executed-step, stored-output and retry-sleep budgets and
        gets this segment's remaining wall time."""
        from datetime import timedelta

        from flows import subflows

        child_input = _scrubbed(templates.render(step.get("input", {}), context, extra_roots=extra))
        if _size(child_input) > settings.FLOWS_SUBFLOW_INPUT_MAX_BYTES:
            raise StepFailed("limit_exceeded")
        remaining = max(0.0, self.state.deadline - _monotonic())
        budget = {
            "executed": self.state.executed,
            "stored_bytes": self.state.stored_bytes,
            "retry_slept": self.state.retry_slept,
            "deadline_at": (timezone.now() + timedelta(seconds=remaining)).isoformat(),
        }
        parent_state = {
            "steps": context["steps"],
            "next": self.top_index + 1,
            "executed": self.state.executed,
            "position": self.state.position + 1,
            "stored_bytes": self.state.stored_bytes,
            "retry_slept": self.state.retry_slept,
            "messages": self.state.messages,
        }
        try:
            child = subflows.start_child(
                self.run, step, child_input, budget=budget, parent_state=parent_state
            )
        except subflows.SubflowRefused as exc:
            raise StepFailed(exc.code) from None
        except subflows.ParentGone:
            raise RunCancelled() from None
        raise WaitingOnChild(child.pk, {"run_id": str(child.pk), "status": "running"})

    def step_notify(self, step, context, path, extra):
        rendered = templates.render(step["text"], context, extra_roots=extra)
        text = _scrubbed(templates._to_text(rendered).strip())[:500]
        self.state.messages.append(text)
        return {"text": text}, False

    def step_foreach(self, step, context, path, extra):
        items = templates.render(step["items"], context, extra_roots=extra)
        if items is None:
            items = []
        if not isinstance(items, list):
            raise StepFailed("template_error")
        if len(items) > settings.FLOWS_FOREACH_MAX_ITEMS:
            raise StepFailed("limit_exceeded")
        name = step.get("as", "item")
        results = []
        for index, item in enumerate(items):
            inner = {**context, name: item, "steps": dict(context["steps"])}
            results.append(self.run_steps(step["steps"], inner, prefix=f"{path}[{index}]."))
        return {"count": len(items), "results": results}, False


class _VersionRefused(Exception):
    def __init__(self, code):
        self.code = code
        super().__init__(code)


def _unattended_allowlist(run):
    """ADR-019 decision 5: re-read the version, re-verify its sha256 and
    that the allowlist computed now equals the stored one (no tool drift)."""
    return verified_allowlist(run.version_id)


def verified_allowlist(version_id):
    """The stored allowlist of an approved, live, undrifted version (by id,
    re-read now), else `_VersionRefused` with a closed code. Shared by every
    unattended start: a run (`_unattended_allowlist`) and a poll (Phase 20
    D5, `flows.polling`)."""
    from flows import approval, schema
    from flows.models import FlowVersion

    version = FlowVersion.objects.select_related("flow").filter(pk=version_id).first()
    if version is None:
        raise _VersionRefused("not_approved")
    if not version.flow.enabled:
        raise _VersionRefused("flow_disabled")
    if version.status != FlowVersion.Status.APPROVED:
        raise _VersionRefused("not_approved")
    if schema.definition_sha256(version.definition) != version.sha256:
        raise _VersionRefused("allowlist_drift")
    stored = version.effect_allowlist or []
    # Phase 21 D4: the subflow pins resolve in the version's own workspace,
    # and drift is transitive over the pinned callee trees.
    workspace_id = version.flow.workspace_id
    if approval.effect_allowlist(
        version.definition, workspace_id=workspace_id
    ) != stored or approval.drifted(stored, workspace_id=workspace_id):
        raise _VersionRefused("allowlist_drift")
    return stored


def execute(run: FlowRun, *, resume=None) -> FlowRun:
    """Run one queued flow run (or resume a waiting one, `resume` =
    `{"decision": ...}`) until it ends or waits again. Idempotent: a run
    not in the expected status is left alone (a duplicate delivery is a
    no-op). Manual runs are attended; every other trigger runs unattended
    inside the approved version's allowlist (ADR-019), re-verified on every
    start and resume."""
    unattended = run.trigger_kind not in FlowRun.ATTENDED_TRIGGERS
    if not unattended:
        return _execute(run, unattended=False, resume=resume)
    recorder = DenialRecorder(workspace=run.workspace, source="flows.run")
    try:
        try:
            stored = _unattended_allowlist(run)
        except _VersionRefused as exc:
            return _fail_before_start(run, exc.code)
        from flows import approval

        with unattended_run(
            f"flowrun:{run.pk}",
            allowed_purposes=approval.allowed_purposes(stored),
            on_denied=recorder,
            allowed_effects=approval.allowlist_effects(stored),
        ):
            return _execute(
                run,
                unattended=True,
                allowed_tools=[e["subject"] for e in stored if e["effect"] == "read_tool"],
                resume=resume,
            )
    finally:
        recorder.flush()


def _fail_before_start(run, code):
    with transaction.atomic():
        failed = FlowRun.objects.filter(
            pk=run.pk, status__in=[FlowRun.Status.QUEUED, FlowRun.Status.WAITING]
        ).update(
            status=FlowRun.Status.FAILED,
            error_code=code,
            started_at=run.started_at or timezone.now(),
            finished_at=timezone.now(),
            waiting_request_id=None,
        )
        if failed:
            # Phase 18 D5 / Phase 20 D3: once, only when this write ended
            # the run -- the event and the in-process trigger rows.
            triggers.run_terminal(run.pk, FlowRun.Status.FAILED)
    run.refresh_from_db()
    run.finished_now = bool(failed)
    return run


DECISION_CODES = {"rejected": "card_rejected", "expired": "card_expired"}
_DECIDED = {"approved": "approved", "rejected": "rejected", "expired": "expired"}


def redispatch_if_decided(run_id) -> bool:
    """If the card this run waits on is already decided (decided before the
    run reached `waiting`, or the decision's dispatch was lost), dispatch
    the resume now. Returns whether it did."""
    from approvals.models import ApprovalRequest

    run = FlowRun.objects.filter(pk=run_id, status=FlowRun.Status.WAITING).first()
    if run is None or run.waiting_request_id is None:
        return False
    card = ApprovalRequest.objects.filter(pk=run.waiting_request_id).first()
    decision = _DECIDED.get(card.status) if card is not None else "expired"
    if decision is None:
        return False
    from flows.tasks import resume_run

    try:
        resume_run.delay(str(run.waiting_request_id), decision)
    except Exception:  # noqa: BLE001 -- the next sweep tries again
        return False
    return True


def _execute(run: FlowRun, *, unattended, allowed_tools=None, resume=None) -> FlowRun:
    """Phase 20 D3: the run's trigger depth is the emit context of every
    event emitted while it executes (`flows.triggers.current_run_depth`),
    for every run, manual included."""
    depth_token = triggers.current_run_depth.set(int(run.trigger_depth or 0))
    try:
        return _execute_run(run, unattended=unattended, allowed_tools=allowed_tools, resume=resume)
    finally:
        triggers.current_run_depth.reset(depth_token)


def _execute_run(run: FlowRun, *, unattended, allowed_tools=None, resume=None) -> FlowRun:
    now = timezone.now()
    if resume is None:
        claimed = FlowRun.objects.filter(pk=run.pk, status=FlowRun.Status.QUEUED).update(
            status=FlowRun.Status.RUNNING, started_at=now, segment_started_at=now
        )
    elif "child_run" in resume:
        # Phase 21 D5: a returned child (`flows.subflows.resume_parent`).
        # Every resume claim starts a new segment (`segment_started_at`, what
        # the reaper measures); `started_at` -- the `now` template root --
        # stays the first start.
        claimed = FlowRun.objects.filter(
            pk=run.pk,
            status=FlowRun.Status.WAITING,
            state__child_run=resume["child_run"],
            state__has_key="subflow_step",
        ).update(status=FlowRun.Status.RUNNING, segment_started_at=now)
    else:
        claimed = FlowRun.objects.filter(
            pk=run.pk,
            status=FlowRun.Status.WAITING,
            waiting_request_id=resume["request_id"],
            state__has_key="approval_step",
        ).update(status=FlowRun.Status.RUNNING, waiting_request_id=None, segment_started_at=now)
    run.refresh_from_db()
    # Whether *this* call wrote the run's terminal `finished_at` (a
    # conditional UPDATE): the tasks record `flow.run_finished` only then,
    # so a duplicate delivery or a losing duplicate resume records nothing.
    run.finished_now = False
    if not claimed:
        return run
    status, error = FlowRun.Status.SUCCEEDED, ""
    engine = None
    paused = None
    context = None
    token = request_id_var.set(f"flowrun:{run.pk}")
    try:
        engine = Engine(run, unattended=unattended, allowed_tools=allowed_tools)
        state = run.state or {}
        context = {
            "input": run.input or {},
            "steps": dict(state.get("steps") or {}),
            "now": timezone.localtime(run.started_at).isoformat(),
        }
        start = 0
        if resume is None and run.trigger_kind == FlowRun.TriggerKind.SUBFLOW:
            _inherit_budget(engine, run)
        elif resume is not None and "child_run" in resume:
            start = _resume_after_child(engine, state, context, resume)
        elif resume is not None:
            engine.state.executed = state.get("executed", 0)
            engine.state.position = state.get("position", 0)
            engine.state.stored_bytes = state.get("stored_bytes", 0)
            engine.state.retry_slept = float(state.get("retry_slept", 0.0))
            engine.state.messages = list(state.get("messages") or [])
            step_id = state["approval_step"]
            decision = resume["decision"]
            output = {"request_id": str(resume["request_id"]), "decision": decision}
            context["steps"][step_id] = output
            FlowStepRun.objects.filter(run=run, step_id=step_id, path=step_id).update(output=output)
            if decision != "approved":
                raise RunCancelled(DECISION_CODES.get(decision, "card_rejected"))
            start = state["next"]
        # Timeout and cancel are checked between steps; a step that never
        # returns is ended by the task's hard time limit and the run is
        # then reaped (`services._reap_stuck`).
        engine.run_top(run.version.definition["steps"], context, start=start)
    except Paused as exc:
        paused = exc
    except WaitingOnChild as exc:
        paused = exc
    except StepFailed as exc:
        status, error = FlowRun.Status.FAILED, exc.code
    except RunCancelled as exc:
        status, error = FlowRun.Status.CANCELLED, (exc.args[0] if exc.args else "")
    except UnattendedDenied:
        status, error = FlowRun.Status.FAILED, "unattended_denied"
    except Exception:  # noqa: BLE001 -- never leak exception text
        status, error = FlowRun.Status.FAILED, "internal"
    finally:
        request_id_var.reset(token)
    if paused is not None:
        # The waiting state was written by the step itself; a card decided
        # in the meantime is picked up here rather than lost. A run waiting
        # on a child is dispatched by its task (`subflows.dispatch_after`).
        if isinstance(paused, Paused):
            redispatch_if_decided(run.pk)
        run.refresh_from_db()
        run.finished_now = False
        return run
    extra = {}
    if run.trigger_kind == FlowRun.TriggerKind.SUBFLOW:
        # Phase 21 D5: the child's result and the tree's counters, in the
        # same UPDATE as its terminal status, merged into `subflow`.
        extra["subflow"] = _child_terminal_patch(run, status, engine, context)
    with transaction.atomic():
        # Only a run this call still owns is finished here: `running`, or
        # `waiting` when a step failed right after its own park (e.g. a
        # denied publish after `start_child`). A terminal state written
        # first -- an owner cancel (handled below) or the stuck-run reaper's
        # `timeout`, already recorded by `services._reap_stuck` -- stands,
        # so `flow.run_finished` is recorded once.
        finished = FlowRun.objects.filter(
            pk=run.pk, status__in=[FlowRun.Status.RUNNING, FlowRun.Status.WAITING]
        ).update(
            status=status,
            error_code=error,
            finished_at=timezone.now(),
            messages=engine.state.messages if engine else [],
            step_count=engine.state.executed if engine else 0,
            state={},
            **extra,
        )
        if finished:
            # Phase 18 D5: an owner cancel already emitted for this run
            # (`services.cancel_run`); this write is excluded then.
            triggers.run_terminal(run.pk, status)
    cancelled = FlowRun.objects.filter(
        pk=run.pk, status=FlowRun.Status.CANCELLED, finished_at=None
    ).update(
        finished_at=timezone.now(), step_count=engine.state.executed if engine else 0, state={}
    )
    run.refresh_from_db()
    run.finished_now = bool(finished or cancelled)
    return run


# --- Phase 21 D5: subflow budgets and returns -----------------------------------


def _inherit_budget(engine, run):
    """A child's first segment starts with the tree's counters (`budget_in`)
    and only the parent's remaining wall time (`deadline_at`)."""
    from django.utils.dateparse import parse_datetime

    budget = (run.subflow or {}).get("budget_in") or {}
    engine.state.executed = int(budget.get("executed", 0) or 0)
    engine.state.stored_bytes = int(budget.get("stored_bytes", 0) or 0)
    engine.state.retry_slept = float(budget.get("retry_slept", 0.0) or 0.0)
    deadline_at = budget.get("deadline_at")
    parsed = parse_datetime(deadline_at) if isinstance(deadline_at, str) else None
    if parsed is not None:
        remaining = (parsed - timezone.now()).total_seconds()
        engine.state.deadline = _monotonic() + max(
            0.0, min(float(settings.FLOWS_RUN_TIMEOUT_S), remaining)
        )


def _resume_after_child(engine, state, context, resume) -> int:
    """The parent continues with the tree's counters from its child: at its
    next top-level step when the child succeeded; `subflow_failed` /
    `subflow_cancelled` otherwise (the step row was updated by
    `flows.subflows.resume_parent`)."""
    budget = resume.get("budget") or {}
    engine.state.executed = int(budget.get("executed", state.get("executed", 0)) or 0)
    engine.state.stored_bytes = int(budget.get("stored_bytes", state.get("stored_bytes", 0)) or 0)
    engine.state.retry_slept = float(
        budget.get("retry_slept", state.get("retry_slept", 0.0)) or 0.0
    )
    engine.state.position = state.get("position", 0)
    engine.state.messages = list(state.get("messages") or [])
    context["steps"][state["subflow_step"]] = resume.get("output")
    outcome = resume.get("outcome")
    if outcome == "cancelled":
        raise RunCancelled("subflow_cancelled")
    if outcome != "succeeded":
        raise StepFailed("subflow_failed")
    return state["next"]


def _child_terminal_patch(run, status, engine, context):
    from flows import subflows

    patch = {
        "budget_out": {
            "executed": engine.state.executed if engine else 0,
            "stored_bytes": engine.state.stored_bytes if engine else 0,
            "retry_slept": engine.state.retry_slept if engine else 0.0,
        },
        "result": None,
        "result_truncated": False,
    }
    if status == FlowRun.Status.SUCCEEDED:
        patch["result"], patch["result_truncated"] = subflows.child_result(run, context)
    return subflows.merge_subflow(patch)
