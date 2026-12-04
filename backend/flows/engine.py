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
"""

import json
import time
from dataclasses import dataclass, field

from django.conf import settings
from django.utils import timezone

from core.channels import CHANNEL_WEB
from core.context import request_id_var
from core.unattended import UnattendedDenied
from flows import templates
from flows.models import FlowRun, FlowStepRun
from memory.ingestion.scrubber import scrub_value
from tools import registry

READ_CHANNEL = CHANNEL_WEB


class StepFailed(Exception):
    def __init__(self, code):
        self.code = code
        super().__init__(code)


class RunCancelled(Exception):
    pass


def readable_tools(workspace) -> list[str]:
    """Read tools a v1 flow may name in this workspace: sync, context-free,
    allowed over the web channel and available (bound) here."""
    return [
        spec.name
        for spec in registry.list_read_tools(workspace=workspace, channel=READ_CHANNEL)
        if spec.mode == registry.READ_MODE_SYNC and not spec.accepts_context
    ]


def _size(value) -> int:
    return len(json.dumps(value, ensure_ascii=False, default=str).encode())


def _scrubbed(value):
    """Scrub a JSON value. `scrub_value` bounds depth and items for
    metadata; flows keep structure, so strings are scrubbed one by one."""
    if isinstance(value, dict):
        return {str(key): _scrubbed(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_scrubbed(item) for item in value]
    if isinstance(value, str):
        return scrub_value(value)[0] if len(value) <= 500 else _scrub_long(value)
    if value is None or isinstance(value, (bool, int, float)):
        return value
    return scrub_value(str(value))[0]


def _scrub_long(text: str) -> str:
    from memory.ingestion.scrubber import scrub_text

    return scrub_text(text).text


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


class Engine:
    def __init__(self, run: FlowRun):
        self.run = run
        self.workspace = run.workspace
        self.actor = run.requested_by
        self.allowed_tools = frozenset(readable_tools(self.workspace))
        self.state = _State(run=run, deadline=time.monotonic() + settings.FLOWS_RUN_TIMEOUT_S)

    # --- context -----------------------------------------------------

    def _check_budget(self):
        if time.monotonic() > self.state.deadline:
            raise StepFailed("timeout")
        if self.state.executed >= settings.FLOWS_MAX_EXECUTED_STEPS:
            raise StepFailed("limit_exceeded")
        if FlowRun.objects.filter(pk=self.run.pk, status=FlowRun.Status.CANCELLED).exists():
            raise RunCancelled()

    def _record(self, step, path, status, *, output=None, error="", started=None, truncated=False):
        duration = int((time.monotonic() - started) * 1000) if started else 0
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
        )
        self.state.position += 1
        if error == "limit_exceeded" and status == FlowStepRun.Status.FAILED:
            raise StepFailed("limit_exceeded")

    # --- steps -------------------------------------------------------

    def run_steps(self, steps, context, prefix=""):
        last = None
        for step in steps:
            last = self.run_step(step, context, f"{prefix}{step['id']}")
        return last

    def run_step(self, step, context, path):
        self._check_budget()
        started = time.monotonic()
        extra = frozenset(context) - templates.ROOTS
        try:
            if "when" in step:
                when = step["when"]
                left = templates.render(when.get("left"), context, extra_roots=extra)
                right = templates.render(when.get("right"), context, extra_roots=extra)
                if not compare(left, when["op"], right):
                    context["steps"][step["id"]] = None
                    self._record(step, path, FlowStepRun.Status.SKIPPED, started=started)
                    return None
            self.state.executed += 1
            output, truncated = getattr(self, f"step_{step['kind']}")(step, context, path, extra)
        except templates.TemplateError:
            self._record(
                step, path, FlowStepRun.Status.FAILED, error="template_error", started=started
            )
            raise StepFailed("template_error") from None
        except StepFailed as exc:
            self._record(step, path, FlowStepRun.Status.FAILED, error=exc.code, started=started)
            raise
        except UnattendedDenied:
            self._record(
                step, path, FlowStepRun.Status.FAILED, error="unattended_denied", started=started
            )
            raise StepFailed("unattended_denied") from None
        context["steps"][step["id"]] = output
        if step["kind"] != "foreach":
            self._record(
                step,
                path,
                FlowStepRun.Status.SUCCEEDED,
                output=output,
                started=started,
                truncated=truncated,
            )
        else:
            self._record(
                step,
                path,
                FlowStepRun.Status.SUCCEEDED,
                output={"count": output["count"]},
                started=started,
            )
        return output

    def step_read(self, step, context, path, extra):
        if step["tool"] not in self.allowed_tools:
            raise StepFailed("read_refused")
        spec = registry.get_read_tool(step["tool"])
        if spec is None:
            raise StepFailed("read_refused")
        args = templates.render(step.get("args", {}), context, extra_roots=extra)
        try:
            result = registry.run_read_tool(
                spec, workspace=self.workspace, actor=self.actor, args=args, channel=READ_CHANNEL
            )
        except registry.ReadToolError:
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


def execute(run: FlowRun) -> FlowRun:
    """Run one queued flow run to a terminal status. Idempotent on a run
    that is no longer queued (a duplicate task delivery is a no-op)."""
    claimed = FlowRun.objects.filter(pk=run.pk, status=FlowRun.Status.QUEUED).update(
        status=FlowRun.Status.RUNNING, started_at=timezone.now()
    )
    run.refresh_from_db()
    if not claimed:
        return run
    engine = Engine(run)
    definition = run.version.definition
    context = {
        "input": run.input or {},
        "steps": {},
        "now": timezone.localtime(run.started_at).isoformat(),
    }
    status, error = FlowRun.Status.SUCCEEDED, ""
    token = request_id_var.set(f"flowrun:{run.pk}")
    try:
        engine.run_steps(definition["steps"], context)
    except StepFailed as exc:
        status, error = FlowRun.Status.FAILED, exc.code
    except RunCancelled:
        status = FlowRun.Status.CANCELLED
    except UnattendedDenied:
        status, error = FlowRun.Status.FAILED, "unattended_denied"
    except Exception:  # noqa: BLE001 -- never leak exception text
        status, error = FlowRun.Status.FAILED, "internal"
    finally:
        request_id_var.reset(token)
    FlowRun.objects.filter(pk=run.pk).exclude(status=FlowRun.Status.CANCELLED).update(
        status=status,
        error_code=error,
        finished_at=timezone.now(),
        messages=engine.state.messages,
        step_count=engine.state.executed,
    )
    FlowRun.objects.filter(pk=run.pk, status=FlowRun.Status.CANCELLED, finished_at=None).update(
        finished_at=timezone.now(), step_count=engine.state.executed
    )
    run.refresh_from_db()
    return run
