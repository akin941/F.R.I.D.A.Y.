"""The flow definition schema v1 (Phase 14 D3).

`validate_definition(definition, *, read_tools)` returns a normalized copy
or raises `DefinitionError` with a list of `(path, code)` problems. Strict:
unknown keys, kinds, operators, roots and filters are refused. The read
tool names are passed in (the caller lists the registry) so this module
stays pure.
"""

import json
import re

from django.conf import settings

from flows import templates

SCHEMA_VERSION = 1
STEP_ID_RE = re.compile(r"^[a-z][a-z0-9_]{0,31}$")
TRIGGER_KINDS = frozenset({"manual", "schedule", "webhook", "event", "error", "poll", "subflow"})
STEP_KINDS = frozenset({"read", "transform", "foreach", "notify", "llm", "approval", "subflow"})
MAX_INSTRUCTION_CHARS = 2000
LLM_MAX_TOKENS = 800
CONDITION_OPS = frozenset({"eq", "ne", "gt", "ge", "lt", "le", "contains", "empty", "not_empty"})
UNARY_OPS = frozenset({"empty", "not_empty"})
MAX_DEFINITION_BYTES = 32 * 1024
MAX_NOTIFY_CHARS = 500
MAX_FOREACH_DEPTH = 2
RESERVED_NAMES = templates.ROOTS
# Phase 20 D2 (ADR-024 decision 1): an optional `retry` policy, only on the
# step kinds that read or call a model -- never on a write or a card.
RETRY_STEP_KINDS = frozenset({"read", "llm"})
RETRY_KEYS = frozenset({"attempts", "backoff_seconds"})
RETRY_ATTEMPTS = (2, 3)
RETRY_BACKOFF_SECONDS = (1, 30)

# `retry` is accepted as a key on every kind so that a misplaced policy is
# reported as `retry_not_allowed` rather than `unknown_keys`.
_STEP_KEYS = {
    "read": {"id", "kind", "when", "tool", "args"},
    "transform": {"id", "kind", "when", "set"},
    "foreach": {"id", "kind", "when", "items", "as", "steps"},
    "notify": {"id", "kind", "when", "text"},
    "llm": {"id", "kind", "when", "instruction", "data", "max_tokens"},
    "approval": {"id", "kind", "when", "tool", "args"},
    # Phase 21 D2 (ADR-025 decision 1): a child run of a pinned callee.
    "subflow": {"id", "kind", "when", "flow", "input"},
}
# Phase 21 D2: a callee trigger declares at most this many input names.
SUBFLOW_MAX_INPUTS = 10
SUBFLOW_TRIGGER_KEYS = frozenset({"kind", "inputs", "output"})


class DefinitionError(ValueError):
    code = "invalid_definition"

    def __init__(self, problems):
        self.problems = list(problems)
        super().__init__("invalid flow definition")


class _Checker:
    def __init__(self, read_tools, gated_tools=()):
        self.read_tools = frozenset(read_tools)
        self.gated_tools = frozenset(gated_tools)
        self.problems: list[tuple[str, str]] = []
        self.ids: set[str] = set()
        self.count = 0
        self.subflows = 0

    def problem(self, path, code):
        self.problems.append((path, code))

    def template(self, path, value, roots):
        try:
            templates.check(value, extra_roots=roots)
        except templates.TemplateError:
            self.problem(path, "template_error")

    def condition(self, path, when, roots):
        if not isinstance(when, dict):
            self.problem(path, "not_an_object")
            return
        unknown = set(when) - {"left", "op", "right"}
        if unknown:
            self.problem(path, "unknown_keys")
        op = when.get("op")
        if op not in CONDITION_OPS:
            self.problem(f"{path}.op", "unknown_operator")
        if "left" not in when:
            self.problem(f"{path}.left", "required")
        if op not in UNARY_OPS and op in CONDITION_OPS and "right" not in when:
            self.problem(f"{path}.right", "required")
        self.template(path, {k: v for k, v in when.items() if k != "op"}, roots)

    def steps(self, path, steps, roots, depth):
        if not isinstance(steps, list) or not steps:
            self.problem(path, "required")
            return
        for index, step in enumerate(steps):
            self.step(f"{path}[{index}]", step, roots, depth)

    def step(self, path, step, roots, depth):
        self.count += 1
        if not isinstance(step, dict):
            self.problem(path, "not_an_object")
            return
        kind = step.get("kind")
        if kind not in STEP_KINDS:
            self.problem(f"{path}.kind", "unknown_kind")
            return
        unknown = set(step) - _STEP_KEYS[kind] - {"retry"}
        if unknown:
            self.problem(path, "unknown_keys")
        step_id = step.get("id")
        if not isinstance(step_id, str) or not STEP_ID_RE.match(step_id):
            self.problem(f"{path}.id", "bad_id")
        elif step_id in self.ids or step_id in RESERVED_NAMES:
            self.problem(f"{path}.id", "duplicate_id")
        else:
            self.ids.add(step_id)
        if "when" in step:
            self.condition(f"{path}.when", step["when"], roots)
        if "retry" in step:
            self.retry(f"{path}.retry", step["retry"], kind)
        getattr(self, f"kind_{kind}")(path, step, roots, depth)

    def retry(self, path, retry, kind):
        """`{"attempts": 2..3, "backoff_seconds": 1..30}`; `attempts` is the
        total number of tries. Allowed on `read` and `llm` steps only."""
        if kind not in RETRY_STEP_KINDS:
            self.problem(path, "retry_not_allowed")
            return
        if not isinstance(retry, dict):
            self.problem(path, "not_an_object")
            return
        if set(retry) - RETRY_KEYS:
            self.problem(path, "unknown_keys")
        for key, (low, high) in (
            ("attempts", RETRY_ATTEMPTS),
            ("backoff_seconds", RETRY_BACKOFF_SECONDS),
        ):
            value = retry.get(key)
            if value is None:
                self.problem(f"{path}.{key}", "required")
            elif not isinstance(value, int) or isinstance(value, bool) or not low <= value <= high:
                self.problem(f"{path}.{key}", "out_of_range")

    def kind_read(self, path, step, roots, depth):
        if step.get("tool") not in self.read_tools:
            self.problem(f"{path}.tool", "unknown_tool")
        args = step.get("args", {})
        if not isinstance(args, dict):
            self.problem(f"{path}.args", "not_an_object")
        else:
            self.template(f"{path}.args", args, roots)

    def kind_transform(self, path, step, roots, depth):
        fields = step.get("set")
        if not isinstance(fields, dict) or not fields:
            self.problem(f"{path}.set", "required")
            return
        for key in fields:
            if not isinstance(key, str) or not STEP_ID_RE.match(key):
                self.problem(f"{path}.set", "bad_field_name")
        self.template(f"{path}.set", fields, roots)

    def kind_foreach(self, path, step, roots, depth):
        if depth >= MAX_FOREACH_DEPTH:
            self.problem(path, "too_deep")
            return
        items = step.get("items")
        if not isinstance(items, str) or "{{" not in items:
            self.problem(f"{path}.items", "required")
        else:
            self.template(f"{path}.items", items, roots)
        name = step.get("as", "item")
        if (
            not isinstance(name, str)
            or not STEP_ID_RE.match(name)
            or name in RESERVED_NAMES - {"item"}
        ):
            self.problem(f"{path}.as", "bad_id")
            name = "item"
        self.steps(f"{path}.steps", step.get("steps"), roots | {name}, depth + 1)

    def kind_llm(self, path, step, roots, depth):
        """`instruction` is the owner's own literal text (no templates: it
        must not be fillable by data); `data` is rendered and fenced."""
        instruction = step.get("instruction")
        if not isinstance(instruction, str) or not instruction.strip():
            self.problem(f"{path}.instruction", "required")
        elif len(instruction) > MAX_INSTRUCTION_CHARS:
            self.problem(f"{path}.instruction", "too_long")
        elif "{{" in instruction or "}}" in instruction:
            self.problem(f"{path}.instruction", "templates_not_allowed")
        if "data" in step:
            self.template(f"{path}.data", step["data"], roots)
        tokens = step.get("max_tokens", 400)
        if (
            not isinstance(tokens, int)
            or isinstance(tokens, bool)
            or not 16 <= tokens <= LLM_MAX_TOKENS
        ):
            self.problem(f"{path}.max_tokens", "out_of_range")

    def kind_approval(self, path, step, roots, depth):
        """A card for a gated, proposable tool; the run waits for the
        owner's decision. Top level only: a run resumes after it by
        position."""
        if depth > 0:
            self.problem(path, "approval_in_loop")
        if step.get("tool") not in self.gated_tools:
            self.problem(f"{path}.tool", "unknown_tool")
        args = step.get("args", {})
        if not isinstance(args, dict):
            self.problem(f"{path}.args", "not_an_object")
        else:
            self.template(f"{path}.args", args, roots)

    def kind_subflow(self, path, step, roots, depth):
        """Phase 21 D2: run another flow of the workspace as a child run.
        `flow` is a literal flow id (never a template: the callee is chosen
        by the owner, not by data); `input` maps the callee's declared
        input names to literals or templates. Top level only: a run resumes
        after it by position, as after an approval step."""
        self.subflows += 1
        if depth > 0:
            self.problem(path, "subflow_in_loop")
        target = step.get("flow")
        if isinstance(target, str) and ("{{" in target or "}}" in target):
            self.problem(f"{path}.flow", "templates_not_allowed")
        elif not isinstance(target, str) or _uuid(target) is None:
            self.problem(f"{path}.flow", "subflow_invalid")
        mapping = step.get("input", {})
        if not isinstance(mapping, dict):
            self.problem(f"{path}.input", "not_an_object")
            return
        for key in mapping:
            if not isinstance(key, str) or not STEP_ID_RE.match(key):
                self.problem(f"{path}.input", "bad_field_name")
        self.template(f"{path}.input", mapping, roots)

    def kind_notify(self, path, step, roots, depth):
        text = step.get("text")
        if not isinstance(text, str) or not text.strip():
            self.problem(f"{path}.text", "required")
            return
        if len(text) > MAX_NOTIFY_CHARS:
            self.problem(f"{path}.text", "too_long")
        self.template(f"{path}.text", text, roots)


def validate_definition(definition, *, read_tools, gated_tools=()) -> dict:
    if not isinstance(definition, dict):
        raise DefinitionError([("", "not_an_object")])
    try:
        size = len(json.dumps(definition, ensure_ascii=False).encode())
    except (TypeError, ValueError):
        raise DefinitionError([("", "not_json")]) from None
    if size > MAX_DEFINITION_BYTES:
        raise DefinitionError([("", "too_large")])
    checker = _Checker(read_tools, gated_tools)
    unknown = set(definition) - {"schema", "trigger", "steps"}
    if unknown:
        checker.problem("", "unknown_keys")
    if definition.get("schema") != SCHEMA_VERSION:
        checker.problem("schema", "unsupported_schema")
    trigger = definition.get("trigger")
    if not isinstance(trigger, dict):
        checker.problem("trigger.kind", "unknown_trigger")
    elif trigger.get("kind") == "poll":
        # Phase 20 D5: the watched tool must be one of the readable tools
        # passed in, declare `poll_items`, and take literal arguments only.
        from flows.polling import poll_trigger_problems

        for path, code in poll_trigger_problems(trigger, read_tools=read_tools):
            checker.problem(path, code)
    else:
        from flows.schedule import trigger_problems

        for path, code in trigger_problems(trigger):
            checker.problem(path, code)
    checker.steps("steps", definition.get("steps"), frozenset(), 0)
    if checker.count > settings.FLOWS_MAX_STEPS:
        checker.problem("steps", "too_many_steps")
    if checker.subflows > settings.FLOWS_SUBFLOW_STEPS_MAX:
        checker.problem("steps", "too_many_subflows")
    if isinstance(trigger, dict) and trigger.get("kind") == "subflow":
        for path, code in _subflow_output_problems(trigger, definition.get("steps")):
            checker.problem(path, code)
    if checker.problems:
        raise DefinitionError(checker.problems)
    return json.loads(json.dumps(definition))


def _uuid(value):
    import uuid

    try:
        return uuid.UUID(value)
    except (TypeError, ValueError, AttributeError):
        return None


def subflow_trigger_problems(trigger: dict) -> list[tuple[str, str]]:
    """Phase 21 D2: `{"kind": "subflow", "inputs": [...], "output": ""}` --
    0..10 distinct input names (step-id shaped, not a reserved root) and
    the id of the top-level step whose output the child returns ("" =
    null). The output step itself is checked against the steps by
    `validate_definition`."""
    problems = []
    if set(trigger) - SUBFLOW_TRIGGER_KEYS:
        problems.append(("trigger", "unknown_keys"))
    inputs = trigger.get("inputs", [])
    if (
        not isinstance(inputs, list)
        or len(inputs) > SUBFLOW_MAX_INPUTS
        or any(
            not isinstance(name, str) or not STEP_ID_RE.match(name) or name in RESERVED_NAMES
            for name in inputs
        )
        or len(set(inputs)) != len(inputs)
    ):
        problems.append(("trigger.inputs", "bad_inputs"))
    if not isinstance(trigger.get("output", ""), str):
        problems.append(("trigger.output", "subflow_output_invalid"))
    return problems


def _subflow_output_problems(trigger, steps) -> list[tuple[str, str]]:
    output = trigger.get("output", "")
    if not isinstance(output, str) or output == "":
        return []
    top = {
        step.get("id"): step.get("kind")
        for step in (steps if isinstance(steps, list) else [])
        if isinstance(step, dict)
    }
    if top.get(output) in (None, "approval"):
        # Missing, nested in a loop (not a top-level id), or a card.
        return [("trigger.output", "subflow_output_invalid")]
    return []


def subflow_steps(definition: dict) -> list[tuple[int, dict]]:
    """The (index, step) pairs of a definition's top-level `subflow` steps."""
    steps = definition.get("steps") if isinstance(definition, dict) else None
    return [
        (index, step)
        for index, step in enumerate(steps or [])
        if isinstance(step, dict) and step.get("kind") == "subflow"
    ]


def subflow_callees(definition: dict) -> list[str]:
    """The distinct callee flow ids a definition names, sorted (canonical
    UUID strings; a malformed id is left out -- the schema refuses it)."""
    found = set()
    for _, step in subflow_steps(definition):
        target = _uuid(step.get("flow"))
        if target is not None:
            found.add(str(target))
    return sorted(found)


def subflow_trigger(definition: dict) -> dict | None:
    """The definition's `subflow` trigger (a callable flow), else None."""
    trigger = definition.get("trigger") if isinstance(definition, dict) else None
    if isinstance(trigger, dict) and trigger.get("kind") == "subflow":
        return trigger
    return None


def canonical_json(definition: dict) -> str:
    return json.dumps(definition, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def definition_sha256(definition: dict) -> str:
    import hashlib

    return hashlib.sha256(canonical_json(definition).encode()).hexdigest()


def uses_kind(definition: dict, kind: str) -> bool:
    def walk(steps):
        for step in steps or []:
            if step.get("kind") == kind:
                return True
            if step.get("kind") == "foreach" and walk(step.get("steps")):
                return True
        return False

    return walk(definition.get("steps"))


def approval_tools_used(definition: dict) -> list[str]:
    return sorted(
        {step["tool"] for step in definition.get("steps") or [] if step.get("kind") == "approval"}
    )


def poll_tool(definition: dict) -> str | None:
    """The read tool a poll trigger watches (Phase 20 D5), else None."""
    trigger = definition.get("trigger") if isinstance(definition, dict) else None
    if isinstance(trigger, dict) and trigger.get("kind") == "poll":
        tool = trigger.get("tool")
        return tool if isinstance(tool, str) and tool else None
    return None


def read_tools_used(definition: dict) -> list[str]:
    """Every read tool a (valid) definition names -- its `read` steps' and
    its poll trigger's (Phase 20 D5) -- sorted and unique."""
    found: set[str] = set()

    def walk(steps):
        for step in steps or []:
            if step.get("kind") == "read":
                found.add(step["tool"])
            if step.get("kind") == "foreach":
                walk(step.get("steps"))

    walk(definition.get("steps"))
    polled = poll_tool(definition)
    if polled is not None:
        found.add(polled)
    return sorted(found)
