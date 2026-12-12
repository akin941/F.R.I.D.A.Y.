"""Connector manifests: code, not data (ADR-010 decision 3, brief D3).

A connector exists only as a `ConnectorManifest` committed under
`connectors/manifests/<name>.py`, with a governance twin `docs/mcp/<name>.md`
and a row in `docs/mcp/allowlist.md` (a test fails if any of the three is
missing). Widening a connector -- another tool, another channel, a changed
schema pin -- is a reviewed commit, never a database write (ADR-004: no
self-granted permissions). The database only holds per-workspace
`ConnectorBinding`s (enabled or not) and their last health/pin report.

A manifest lists every tool Friday may ever call on that server. Anything
the server offers beyond the list is unreachable: it is never registered,
never offered to the router, never callable. Each listed tool carries:

- a Friday-authored name and description -- the only text about the tool
  that ever reaches an LLM prompt (server descriptions never do);
- a strict DRF argument serializer (no `jsonschema`, brief D2) -- the router's
  extracted arguments and a write's payload are validated by it;
- an optional scope check `(workspace, args) -> None` raising `ScopeError`
  (e.g. GitHub: the repo must be one of the workspace's `HarnessRepo`s);
- the sha256 pin of the server's `inputSchema` (`schema_hash`), compared on
  enable, on the pin beat and before every call: a changed schema disables
  the tool until a commit updates the pin (fail closed, tool poisoning);
- for writes: the gate name, `user_invocable`, a renderer for the decision
  dialog and `records_work_log` (brief D6, D13).

A `native` manifest (brief D8/D9) has no MCP server: its module exports a
`BRIDGE` (`connectors.bridges`) serving the same `call_tool` contract plus a
`check_health`. Its "schema pin" is the sha256 of the bridge's own
code-defined request shape (for Home Assistant, the whole service/data
allowlist) -- so widening that contract without bumping the manifest's pin
and version in the same reviewed commit disables the tool, exactly like a
drifted MCP schema.
"""

import hashlib
import json
import re
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from rest_framework import serializers

from core.channels import CHANNEL_FLOW
from tools.registry import (
    DATA_CLASSES,
    READ_CHANNELS,
    READ_MODE_ASYNC,
    READ_MODE_SYNC,
    READ_MODES,
    PollItems,
    poll_items_problems,
)

KIND_MCP = "mcp"
KIND_NATIVE = "native"
STATUS_ACTIVE = "active"
# A blocked manifest (D14: the external-installation placeholder) documents a connector that
# can never bind: no binding row can be created for it and none of its tools
# is ever registered.
STATUS_BLOCKED = "blocked"
# A vault-only stub (Phase 16 N2): the `channel_*` manifests exist only so
# the credential vault accepts a channel's secrets (`known_connectors`). A
# stub has no tools and no read channels, can never bind (it counts as
# `blocked` everywhere a binding or a tool is decided) and is left out of
# the `/connectors` listing.
STATUS_STUB = "stub"
TOOL_READ = "read"
TOOL_WRITE = "write"
# Workspace types a manifest may bind to (`workspaces.Workspace.Type` values;
# literals here so this module stays import-light).
WORKSPACE_PERSONAL = "personal"
WORKSPACE_COMPANY = "company"
_WORKSPACE_TYPES = frozenset({WORKSPACE_PERSONAL, WORKSPACE_COMPANY})

_NAME_RE = re.compile(r"^[a-z][a-z0-9_]{1,39}$")
_GATE_RE = re.compile(r"^[a-z][a-z0-9_]{1,99}$")
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_ENV_RE = re.compile(r"^[A-Z][A-Z0-9_]{1,63}$")
# A sidecar image is pinned by digest, never by a movable tag alone (D1).
_DIGEST_RE = re.compile(r"^[^\s@]+@sha256:[0-9a-f]{64}$")


class ScopeError(Exception):
    """Raised by a `ToolPolicy.scope_check`: the arguments name something
    outside the calling workspace (e.g. another firm's repository). The
    call is refused before any network traffic."""


def schema_hash(input_schema):
    """The pin of a server tool's `inputSchema`: sha256 over its canonical
    JSON (sorted keys, no whitespace). Stable across key order, sensitive to
    every value -- a renamed argument, a new enum member, a changed type."""
    canonical = json.dumps(input_schema or {}, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class ToolPolicy:
    name: str
    server_tool: str
    kind: str
    description: str
    argument_serializer: Any
    schema_sha256: str
    scope_check: Callable[[Any, dict], None] | None = None
    user_invocable: bool = True
    renderer: Callable[[dict], list] | None = None
    records_work_log: bool = True
    gate_name: str = ""
    # Phase 5 branch 5 (GitHub): optional per-call hooks, all Friday code.
    # `classify(workspace, args) -> "firm" | "personal"`: a read whose
    # arguments name personal-class data (a `sensitive` repo) is treated as
    # `personal` for that call even on a `firm` connector (brief D7/D5).
    classify: Callable[[Any, dict], str] | None = None
    # A write's extra snapshot beyond the server arguments (e.g. the
    # expected head SHA of a PR), validated by this strict serializer at
    # request time and stored as `payload["context"]`; never sent.
    context_serializer: Any = None
    # `precondition(manifest, binding, payload) -> error_type | None`, run
    # by the write task after the claim and before the one send; a returned
    # code (a `ConnectorWriteExecution.ErrorType` value) ends the execution
    # `failed` with nothing sent (e.g. GitHub's `head_moved`).
    precondition: Callable[[Any, Any, dict], str | None] | None = None
    # Writes of native bridges only: `(workspace, arguments) -> rows`, a
    # request-time read of the target appended to the decision dialog (D8:
    # a Home Assistant entity's HA-supplied name and current state). Raises
    # `tools.registry.ToolValidationError` to refuse the request.
    request_rows: Callable[[Any, dict], list] | None = None
    # Phase 12 D11 (branch 4): `"async"` for a slow read -- started in the
    # turn, run once in a worker (`connectors.tasks.run_async_read`), its
    # result delivered as one follow-up message. Reads only.
    mode: str = READ_MODE_SYNC
    # The settings attribute holding this tool's call timeout in seconds
    # (e.g. `N8N_ASYNC_READ_TIMEOUT_SECONDS`); empty = the framework default
    # (`CONNECTOR_READ_TIMEOUT_SECONDS` / `CONNECTOR_WRITE_TIMEOUT_SECONDS`).
    timeout_setting: str = ""
    # A short Friday-authored label ("Ev yedeği") for templates, follow-ups
    # and notices; empty = the tool name.
    label: str = ""
    # Phase 12 D12: a write whose draft card carries router-extracted
    # arguments (`tools.registry.DraftArguments`). Writes only.
    draft_arguments: bool = False
    # Phase 13 D11: sync reads of native bridges only --
    # `(workspace, structured) -> structured`, Friday's own per-workspace
    # annotation of the reduced result before it is composed (a Home
    # Assistant entity's owner-set room and label). Never widens the scope.
    annotate: Callable[[Any, Any], Any] | None = None
    # Phase 15 D1 (ADR-019 decision 3): a sync read an approved flow
    # version may run unattended (the `flow` channel, added to this read's
    # registry spec only). Every argument then counts as a scope field
    # (`scope_fields` None: fail closed), so an approvable flow writes them
    # literally. Widening is a reviewed commit (governance rule 1).
    flow_read: bool = False
    # Phase 17 D3 (ADR-021 decision 5): the read takes the turn's
    # `tools.registry.ToolCallContext` (the owner's own words, the
    # conversation id). `perform_read` hands it to two optional Friday hooks:
    # `context_check(workspace, actor, args, context)`, run after the
    # serializer and before the network (raises `ReadToolError`, e.g. the
    # web tools' URL provenance rule), and `remember(workspace, actor,
    # structured, context)`, run on an ok result (e.g. recording the URLs a
    # search returned for this conversation). Async reads too since Phase
    # 17 D4: `context_check` runs at start, `remember` in the worker on an
    # ok result with the conversation id the start kept. A context read
    # that is also a flow read gets the flow step's literal argument text
    # as its context (`ReadToolSpec.flow_context`).
    accepts_context: bool = False
    context_check: Callable[[Any, Any, dict, Any], None] | None = None
    remember: Callable[[Any, Any, Any, Any], None] | None = None
    # Phase 20 D5 (ADR-024 decision 5): a flow read a poll trigger may watch
    # -- the list in the reduced result, the item key and the largest list
    # the read returns (`tools.registry.PollItems`). Only on a `flow_read`
    # sync read; a reviewed commit, never the owner's choice.
    poll_items: PollItems | None = None
    # Phase 21 D7 (ADR-025 decision 4, amends ADR-010 decision 4): sync
    # reads of MCP manifests only -- `reduce(CallResult) -> structure |
    # None`, Friday's own closed projection of the server's answer. Applied
    # by `perform_read` on every channel (not `as_data`): the server's text
    # is replaced by the reduced structure, so raw server text never reaches
    # a prompt, a flow or a log for that tool. `None` = an unknown shape.
    reduce: Callable[[Any], Any] | None = None
    # Reads only: `classify_error(CallResult) -> "rate_limited" |
    # "tool_error"` for an `isError` result (the server's text is inspected
    # in memory, never stored); any other answer is `tool_error`.
    classify_error: Callable[[Any], str] | None = None

    @property
    def display_label(self):
        return self.label or self.name


@dataclass(frozen=True)
class ConnectorManifest:
    name: str
    version: int
    display_name: str
    kind: str
    status: str
    data_class: str
    workspace_types: frozenset
    read_channels: frozenset
    # Friday-side env var holding the server's internal URL (MCP kind). The
    # credential lives only in the sidecar's own environment (D1); a native
    # bridge names its credential env vars in `credential_envs` -- names only,
    # the values never leave the environment.
    url_env: str = ""
    credential_envs: tuple = ()
    sidecar_image: str = ""
    tools: tuple = ()

    @property
    def reads(self):
        return tuple(t for t in self.tools if t.kind == TOOL_READ)

    @property
    def writes(self):
        return tuple(t for t in self.tools if t.kind == TOOL_WRITE)

    @property
    def blocked(self):
        """Can never bind and registers no tool: a blocked placeholder or a
        vault-only stub."""
        return self.status in (STATUS_BLOCKED, STATUS_STUB)

    @property
    def stub(self):
        return self.status == STATUS_STUB

    def get_tool(self, name):
        return next((t for t in self.tools if t.name == name), None)

    def gate_name(self, policy):
        """A write's approval-gate tool name: explicit, else the generic
        `mcp_<connector>_<tool>` (brief D6)."""
        return policy.gate_name or f"mcp_{self.name}_{policy.name}"


def validate_manifest(manifest):
    """Boot-time check of a manifest; raises `ValueError` on the first
    violation (a programming error in a reviewed commit, never a runtime
    refusal)."""
    m = manifest
    if not _NAME_RE.match(m.name):
        raise ValueError(f"manifest name {m.name!r} must match {_NAME_RE.pattern}.")
    if not isinstance(m.version, int) or isinstance(m.version, bool) or m.version < 1:
        raise ValueError(f"{m.name}: version must be a positive integer.")
    if not m.display_name.strip():
        raise ValueError(f"{m.name}: display_name is required.")
    if m.kind not in (KIND_MCP, KIND_NATIVE):
        raise ValueError(f"{m.name}: unknown kind {m.kind!r}.")
    if m.status not in (STATUS_ACTIVE, STATUS_BLOCKED, STATUS_STUB):
        raise ValueError(f"{m.name}: unknown status {m.status!r}.")
    if m.status == STATUS_STUB and (
        m.tools or m.read_channels or m.kind != KIND_NATIVE or m.url_env or m.sidecar_image
    ):
        raise ValueError(
            f"{m.name}: a stub is native, with no tools, read channels, URL or sidecar."
        )
    if m.data_class not in DATA_CLASSES:
        raise ValueError(f"{m.name}: unknown data class {m.data_class!r}.")
    types = frozenset(m.workspace_types)
    if not types or not types <= _WORKSPACE_TYPES:
        raise ValueError(
            f"{m.name}: workspace_types must be a non-empty subset of {_WORKSPACE_TYPES}."
        )
    # D3: `personal` manifests bind only to the personal workspace.
    if m.data_class == "personal" and types != {WORKSPACE_PERSONAL}:
        raise ValueError(f"{m.name}: a personal-class connector binds only to personal workspaces.")
    channels = frozenset(m.read_channels)
    widened = channels - READ_CHANNELS[m.data_class]
    if widened:
        raise ValueError(
            f"{m.name}: read channels {sorted(widened)} exceed the {m.data_class} set."
        )
    for env_name in (m.url_env, *m.credential_envs):
        if env_name and not _ENV_RE.match(env_name):
            raise ValueError(f"{m.name}: {env_name!r} is not an env var name.")
    if m.status == STATUS_ACTIVE and m.kind == KIND_MCP:
        if not m.url_env:
            raise ValueError(f"{m.name}: an MCP connector names its URL env var.")
        if m.sidecar_image and not _DIGEST_RE.match(m.sidecar_image):
            raise ValueError(f"{m.name}: the sidecar image must be pinned by digest.")
    if m.reads and not channels:
        raise ValueError(f"{m.name}: read tools need at least one read channel.")
    seen_names, seen_server = set(), set()
    for policy in m.tools:
        _validate_tool(m, policy)
        if policy.name in seen_names or policy.server_tool in seen_server:
            raise ValueError(f"{m.name}: tool {policy.name!r} is listed twice.")
        seen_names.add(policy.name)
        seen_server.add(policy.server_tool)


def _validate_tool(manifest, policy):
    where = f"{manifest.name}.{policy.name}"
    if not _NAME_RE.match(policy.name):
        raise ValueError(f"{where}: tool name must match {_NAME_RE.pattern}.")
    if not policy.server_tool or not policy.server_tool.strip():
        raise ValueError(f"{where}: server_tool is required.")
    if policy.kind not in (TOOL_READ, TOOL_WRITE):
        raise ValueError(f"{where}: unknown tool kind {policy.kind!r}.")
    if not policy.description.strip():
        raise ValueError(f"{where}: a Friday-authored description is required.")
    if not (
        isinstance(policy.argument_serializer, type)
        and issubclass(policy.argument_serializer, serializers.Serializer)
    ):
        raise ValueError(f"{where}: argument_serializer must be a DRF Serializer class.")
    if not _SHA256_RE.match(policy.schema_sha256 or ""):
        raise ValueError(f"{where}: schema_sha256 must be a 64-hex sha256 pin.")
    if policy.kind == TOOL_WRITE and not _GATE_RE.match(manifest.gate_name(policy)):
        raise ValueError(f"{where}: invalid gate name {manifest.gate_name(policy)!r}.")
    if policy.context_serializer is not None and not (
        isinstance(policy.context_serializer, type)
        and issubclass(policy.context_serializer, serializers.Serializer)
    ):
        raise ValueError(f"{where}: context_serializer must be a DRF Serializer class.")
    if policy.kind == TOOL_READ and (
        policy.context_serializer or policy.precondition or policy.request_rows
    ):
        raise ValueError(f"{where}: context, preconditions and request rows apply to writes only.")
    if policy.mode not in READ_MODES:
        raise ValueError(f"{where}: unknown mode {policy.mode!r}.")
    if policy.mode == READ_MODE_ASYNC and policy.kind != TOOL_READ:
        raise ValueError(f"{where}: only a read may be async.")
    if policy.flow_read:
        if policy.kind != TOOL_READ or policy.mode != READ_MODE_SYNC:
            raise ValueError(f"{where}: only a sync read may be a flow read.")
        if CHANNEL_FLOW in manifest.read_channels:
            raise ValueError(
                f"{where}: the flow channel is opted in per read, never manifest-wide."
            )
        if CHANNEL_FLOW not in READ_CHANNELS[manifest.data_class]:
            raise ValueError(f"{where}: the {manifest.data_class} class has no flow channel.")
    if policy.poll_items is not None:
        _validate_poll_items(where, policy)
    if policy.reduce is not None and (
        policy.kind != TOOL_READ or policy.mode != READ_MODE_SYNC or manifest.kind != KIND_MCP
    ):
        # A native bridge already reduces in the bridge (Phase 21 D7).
        raise ValueError(f"{where}: reduce applies to sync reads of MCP manifests only.")
    if policy.classify_error is not None and policy.kind != TOOL_READ:
        raise ValueError(f"{where}: classify_error applies to reads only.")
    if policy.draft_arguments and policy.kind != TOOL_WRITE:
        raise ValueError(f"{where}: draft arguments apply to writes only.")
    if policy.annotate is not None and (
        policy.kind != TOOL_READ or policy.mode != READ_MODE_SYNC or manifest.kind != KIND_NATIVE
    ):
        raise ValueError(f"{where}: annotate applies to sync reads of native bridges only.")
    if (policy.context_check is not None or policy.remember is not None) and not (
        policy.accepts_context
    ):
        raise ValueError(f"{where}: context hooks need accepts_context.")
    if policy.accepts_context and policy.kind != TOOL_READ:
        # Phase 17 D4: async reads too (the browser), the context checked
        # at start and its conversation id kept on the async row.
        raise ValueError(f"{where}: only a read may accept a context.")
    if policy.timeout_setting and not _ENV_RE.match(policy.timeout_setting):
        raise ValueError(f"{where}: {policy.timeout_setting!r} is not a settings name.")
    if policy.label and (len(policy.label) > 60 or not policy.label.strip()):
        raise ValueError(f"{where}: a label is 1-60 characters.")


def _validate_poll_items(where, policy):
    """Phase 20 D5: `poll_items` only on a `flow_read` sync read, well
    formed, and its `max_items` equal to the serializer's limit maximum (so
    the seen set's 10x bound is measured against the read's real window)."""
    if not policy.flow_read or policy.kind != TOOL_READ or policy.mode != READ_MODE_SYNC:
        raise ValueError(f"{where}: poll_items needs a flow_read sync read.")
    problems = poll_items_problems(policy.poll_items)
    if problems:
        raise ValueError(f"{where}: {'; '.join(problems)}.")
    limit_arg = policy.poll_items.limit_arg
    if limit_arg:
        field = policy.argument_serializer().fields.get(limit_arg)
        if not isinstance(field, serializers.IntegerField) or field.max_value is None:
            raise ValueError(f"{where}: poll_items.limit_arg {limit_arg!r} is no bounded integer.")
        if field.max_value != policy.poll_items.max_items:
            raise ValueError(
                f"{where}: poll_items.max_items {policy.poll_items.max_items} is not the "
                f"serializer's {limit_arg} maximum {field.max_value}."
            )


_MANIFESTS: dict[str, ConnectorManifest] = {}


def register_manifest(manifest):
    validate_manifest(manifest)
    if manifest.name in _MANIFESTS:
        raise ValueError(f"connector {manifest.name!r} is already registered.")
    _MANIFESTS[manifest.name] = manifest


def unregister_manifest(name):
    """Test-only; production manifests register once at startup."""
    _MANIFESTS.pop(name, None)


def get_manifest(name):
    return _MANIFESTS.get(name)


def list_manifests():
    return [_MANIFESTS[name] for name in sorted(_MANIFESTS)]
