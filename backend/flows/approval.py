"""Version approval (Phase 14 branch 2a, ADR-019 decisions 1-3).

- `effect_allowlist(definition, workspace)`: the version's computed
  allowlist -- one entry per read tool its `read` steps name, each with a
  fingerprint of the tool's spec, plus `notify` when it has notify steps.
- `pinning_problems(definition)`: the `read` arguments a flow fills from
  derived data (a template over `input`, `steps.*` or a loop variable)
  while the tool counts them as scope fields. Such a version cannot be
  approved (an attended draft run is unaffected).
- `allowlist_hash(allowlist)`: what the approve call must echo.
"""

import hashlib
import json

from core.channels import CHANNEL_FLOW
from flows import templates
from flows.schema import approval_tools_used, poll_tool, read_tools_used, uses_kind
from tools import registry

LLM_PURPOSE = "flows.llm"

TRUSTED_ROOTS = frozenset({"now"})


def spec_fingerprint(spec, *, poll=False) -> str:
    """The tool's declared surface (argument names and field types, data
    class, channels, mode, context, scope fields) -- not its code: a change
    to `execute` is a reviewed code change, not drift.

    `poll` (Phase 20 D5): the fingerprint of a poll trigger's tool also
    covers its `poll_items` declaration. Only then: a read step of a tool
    that merely declares `poll_items` keeps its earlier fingerprint, so no
    approved version drifts because a tool became pollable."""
    serializer = spec.argument_serializer
    try:
        fields = (
            sorted(f"{name}:{type(field).__name__}" for name, field in serializer().fields.items())
            if serializer is not None
            else []
        )
    except Exception:  # noqa: BLE001 -- an unusual serializer still fingerprints by name
        fields = [getattr(serializer, "__name__", "unknown")]
    material = {
        "name": spec.name,
        "fields": fields,
        "data_class": spec.data_class,
        "channels": sorted(spec.channels),
        "mode": spec.mode,
        "accepts_context": spec.accepts_context,
        "scope_fields": sorted(spec.scope_fields) if spec.scope_fields is not None else None,
    }
    if spec.flow_context:
        # Phase 17 D3: only when set, so every earlier fingerprint is unchanged.
        material["flow_context"] = True
    if poll:
        # Phase 20 D5: the same pattern -- only for a poll trigger's tool; a
        # changed (or withdrawn) declaration drifts the version.
        items = spec.poll_items
        material["poll_items"] = (
            {"list_path": items.list_path, "key": items.key, "max_items": items.max_items}
            if items is not None
            else None
        )
        if items is not None and getattr(items, "created_field", ""):
            # Phase 21 D7: only when set, so no Phase 20 poll version drifts.
            material["poll_items"]["created_field"] = items.created_field
    return hashlib.sha256(
        json.dumps(material, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


def _has_notify(steps) -> bool:
    for step in steps or []:
        if step.get("kind") == "notify":
            return True
        if step.get("kind") == "foreach" and _has_notify(step.get("steps")):
            return True
    return False


def effect_allowlist(definition: dict) -> list[dict]:
    """One `read_tool` entry per read tool the steps or the poll trigger
    name; the poll trigger's tool is marked `"poll": true` (its fingerprint
    covers `poll_items`, Phase 20 D5)."""
    allowlist = []
    polled = poll_tool(definition)
    for name in read_tools_used(definition):
        spec = registry.get_read_tool(name)
        poll = name == polled
        entry = {
            "effect": "read_tool",
            "subject": name,
            "fingerprint": spec_fingerprint(spec, poll=poll) if spec is not None else "",
        }
        if poll:
            entry["poll"] = True
        allowlist.append(entry)
    for name in approval_tools_used(definition):
        allowlist.append({"effect": "approval_request", "subject": name, "fingerprint": ""})
    if uses_kind(definition, "llm"):
        allowlist.append({"effect": "gateway", "subject": LLM_PURPOSE, "fingerprint": ""})
    if _has_notify(definition.get("steps")):
        allowlist.append({"effect": "flow_notify", "subject": "run", "fingerprint": ""})
    return allowlist


def allowed_purposes(allowlist: list[dict]) -> frozenset:
    return frozenset(e["subject"] for e in allowlist if e["effect"] == "gateway")


def allowlist_hash(allowlist: list[dict]) -> str:
    return hashlib.sha256(
        json.dumps(allowlist, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


def _derived(value) -> bool:
    """Whether any template inside `value` reads something other than the
    trusted roots."""
    if isinstance(value, dict):
        return any(_derived(item) for item in value.values())
    if isinstance(value, list):
        return any(_derived(item) for item in value)
    if not isinstance(value, str):
        return False
    for match in templates.TEMPLATE_RE.finditer(value):
        root = match.group(1).split("|", 1)[0].strip().split(".", 1)[0]
        if root not in TRUSTED_ROOTS:
            return True
    return False


def pinning_problems(definition: dict) -> list[tuple[str, str]]:
    problems = []

    def walk(steps, prefix):
        for index, step in enumerate(steps or []):
            path = f"{prefix}[{index}]"
            if step.get("kind") == "read":
                spec = registry.get_read_tool(step.get("tool"))
                scope = None if spec is None else spec.scope_fields
                for key, value in (step.get("args") or {}).items():
                    if (scope is None or key in scope) and _derived(value):
                        problems.append((f"{path}.args.{key}", "unpinned_scope"))
            if step.get("kind") == "approval":
                tool = registry.get_tool(step.get("tool"))
                destinations = None if tool is None else tool.destination_fields
                for key, value in (step.get("args") or {}).items():
                    if (destinations is None or key in destinations) and _derived(value):
                        problems.append((f"{path}.args.{key}", "unpinned_destination"))
            if step.get("kind") == "foreach":
                walk(step.get("steps"), f"{path}.steps")

    walk(definition.get("steps"), "steps")
    return problems


def unavailable_tools(definition: dict, readable: list[str]) -> list[tuple[str, str]]:
    """Tools that cannot run unattended: unknown/unbound here, or not opted
    into the `flow` channel by their own spec (fail closed)."""
    allowed = set(readable)
    problems = []
    for name in read_tools_used(definition):
        spec = registry.get_read_tool(name)
        if name not in allowed or spec is None:
            problems.append((f"tool:{name}", "unknown_tool"))
        elif CHANNEL_FLOW not in spec.channels:
            problems.append((f"tool:{name}", "not_unattended"))
    return problems


def allowlist_effects(allowlist: list[dict]) -> frozenset:
    """The (effect, subject) pairs for `core.unattended.unattended_run`.
    Every `read_tool` entry also allows `("connector_read", name)` -- the
    connector read pipeline's own guard (Phase 15 D1). Derived, never
    stored: the allowlist and its hash are unchanged."""
    pairs = {(entry["effect"], entry["subject"]) for entry in allowlist}
    pairs |= {
        ("connector_read", entry["subject"])
        for entry in allowlist
        if entry["effect"] == "read_tool"
    }
    return frozenset(pairs)


def drifted(stored: list[dict]) -> bool:
    """Whether a stored allowlist no longer matches the live tool specs
    (a tool changed or disappeared since approval)."""
    for entry in stored:
        if entry["effect"] != "read_tool":
            continue
        spec = registry.get_read_tool(entry["subject"])
        if spec is None or (
            spec_fingerprint(spec, poll=bool(entry.get("poll"))) != entry["fingerprint"]
        ):
            return True
    return False
