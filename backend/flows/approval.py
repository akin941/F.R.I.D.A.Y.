"""Version approval (Phase 14 branch 2a, ADR-019 decisions 1-3).

- `effect_allowlist(definition, workspace_id=)`: the version's computed
  allowlist -- one entry per read tool its `read` steps name, each with a
  fingerprint of the tool's spec, plus `notify` when it has notify steps,
  plus one pinned `subflow` entry per callee (Phase 21 D4).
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
from flows.schema import (
    approval_tools_used,
    definition_sha256,
    poll_tool,
    read_tools_used,
    subflow_callees,
    subflow_trigger,
    uses_kind,
)
from tools import registry

LLM_PURPOSE = "flows.llm"

TRUSTED_ROOTS = frozenset({"now"})
# Phase 21 D4: the allowlist entry (and context pair) of a pinned callee.
SUBFLOW_EFFECT = "subflow"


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


def effect_allowlist(definition: dict, *, workspace_id=None) -> list[dict]:
    """One `read_tool` entry per read tool the steps or the poll trigger
    name; the poll trigger's tool is marked `"poll": true` (its fingerprint
    covers `poll_items`, Phase 20 D5).

    Phase 21 D4 (ADR-025 decision 2): one `subflow` entry per distinct
    callee, last, whose fingerprint pins the callee's approved version
    (`callee_pin`, looked up in `workspace_id` only; "" when there is none
    or no workspace was given -- never approvable, and drift if stored)."""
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
    for callee in subflow_callees(definition):
        allowlist.append(
            {
                "effect": SUBFLOW_EFFECT,
                "subject": callee,
                "fingerprint": callee_pin(callee, workspace_id=workspace_id),
            }
        )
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


def drifted(stored: list[dict], *, workspace_id) -> bool:
    """Whether a stored allowlist no longer matches the live tool specs
    (a tool changed or disappeared since approval) or, Phase 21 D4, a
    pinned callee tree changed (transitively, `drift_chain`)."""
    return drift_chain(stored, workspace_id=workspace_id) is not None


# --- Phase 21 D4 (ADR-025 decision 2): subflow pins and transitive drift ---


def _max_call_depth() -> int:
    from django.conf import settings

    return int(settings.FLOWS_EVENT_MAX_DEPTH)


def approved_callee_version(callee_id, *, workspace_id):
    """The callee's approved version when it is callable: a live flow of
    `workspace_id` whose approved version has the `subflow` trigger. Never
    looks at `enabled` (a disabled callee keeps its pin). None otherwise."""
    from flows.models import FlowVersion

    if workspace_id is None or callee_id is None:
        return None
    version = (
        FlowVersion.objects.select_related("flow")
        .filter(
            flow_id=str(callee_id),
            flow__workspace_id=workspace_id,
            flow__deleted_at__isnull=True,
            status=FlowVersion.Status.APPROVED,
        )
        .order_by("-number")
        .first()
    )
    if version is None or subflow_trigger(version.definition) is None:
        return None
    return version


def version_pin(version) -> str:
    return f"{version.sha256}:{allowlist_hash(version.effect_allowlist or [])}"


def callee_pin(callee_id, *, workspace_id) -> str:
    """`<approved sha256>:<allowlist_hash(stored allowlist)>`, or ""."""
    version = approved_callee_version(callee_id, workspace_id=workspace_id)
    return version_pin(version) if version is not None else ""


def drift_chain(stored: list[dict], *, workspace_id, _depth=0) -> list[str] | None:
    """None when nothing drifted; otherwise the callee ids from this level
    down to the deepest drifted flow (`[]`: this level's own read tool).
    Recurses through every `subflow` entry, at most the depth cap deep."""
    for entry in stored:
        if entry["effect"] != "read_tool":
            continue
        spec = registry.get_read_tool(entry["subject"])
        if spec is None or (
            spec_fingerprint(spec, poll=bool(entry.get("poll"))) != entry["fingerprint"]
        ):
            return []
    for entry in stored:
        if entry["effect"] != SUBFLOW_EFFECT:
            continue
        below = _callee_drifted(entry, workspace_id=workspace_id, depth=_depth + 1)
        if below is not None:
            return [entry["subject"], *below]
    return None


def _callee_drifted(entry, *, workspace_id, depth) -> list[str] | None:
    """One pinned callee (at call depth `depth`, 1..3): drift when it has no
    approved `subflow` version (retired, trashed, purged), its sha256 does
    not hash its definition, its pin changed, its stored allowlist is not
    the one computed now, or -- one level deeper -- its own allowlist
    drifted. A callee at the depth cap that still calls further fails
    closed. `flow.enabled` is never looked at: a disabled callee is not
    drift (its caller's step fails `subflow_unavailable` at run time)."""
    version = approved_callee_version(entry["subject"], workspace_id=workspace_id)
    if version is None:
        return []
    if definition_sha256(version.definition) != version.sha256:
        return []
    if version_pin(version) != entry.get("fingerprint"):
        return []
    stored = version.effect_allowlist or []
    if depth >= _max_call_depth() and any(e["effect"] == SUBFLOW_EFFECT for e in stored):
        return []
    # Deeper first, so the chain names the deepest drifted flow.
    below = drift_chain(stored, workspace_id=workspace_id, _depth=depth)
    if below is not None:
        return below
    if effect_allowlist(version.definition, workspace_id=workspace_id) != stored:
        return []
    return None
