"""Connector reads: ungated, audited, bounded (ADR-010 decision 4, brief D4).

Each read tool of an active manifest is registered as a
`tools.registry.ReadToolSpec` at startup, so the chat router (`assistant`)
discovers it through `list_read_tools()` without importing this app.
`perform_read` is the spec's `execute`:

1. refuse unless the channel is one of the manifest's read channels, the
   workspace has an enabled binding and the tool's last pin check said `ok`;
2. validate the arguments with the tool's strict serializer, then its scope
   check -- a refusal never touches the network;
3. call the tool through `mcp_client.call_tool` (pin re-checked in the same
   session, `CONNECTOR_READ_TIMEOUT_SECONDS`);
4. keep only text and `structuredContent` (images, audio, resources and
   links are dropped by the client), serialize them into one text and bound
   it to `CONNECTOR_RESULT_MAX_CHARS`.

Every attempt -- refused, failed or ok -- writes one `connector.read` audit
row: binding, connector, tool, sha256 of the canonical arguments, size,
truncation, duration, outcome and channel. Never the arguments or the
content themselves. Fencing the text for a prompt is the caller's job
(`assistant.context.render_connector_block`); connector text never becomes a
memory and never reaches the router.
"""

import dataclasses
import hashlib
import hmac
import json
import time

from django.conf import settings

from audit.services import record_audit
from connectors import bridges, mcp_client
from connectors.manifest import ScopeError
from connectors.services import enabled_binding, record_listing, tool_available
from core.channels import CHANNEL_FLOW
from core.unattended import current as unattended_current
from core.unattended import deny_if_unattended
from tools.registry import (
    DATA_CLASS_PERSONAL,
    READ_CHANNELS,
    READ_MODE_ASYNC,
    ReadResult,
    ReadToolError,
    ReadToolSpec,
    register_read_tool,
    unregister_read_tool,
)


def canonical_json(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def arguments_sha256(arguments):
    return hashlib.sha256(canonical_json(arguments).encode("utf-8")).hexdigest()


def arguments_digest(arguments):
    """The read audit's argument fingerprint: keyed (HMAC with SECRET_KEY),
    so a small argument space (rounded coordinates, a place name) cannot be
    brute-forced back from an audit row. Writes keep `arguments_sha256`
    (their snapshot binds the exact payload)."""
    return hmac.new(
        settings.SECRET_KEY.encode(), canonical_json(arguments).encode("utf-8"), hashlib.sha256
    ).hexdigest()


def json_safe(value):
    """Validated serializer data -> plain JSON types (dates become ISO
    strings, decimals strings), exactly what goes over the wire."""
    return json.loads(json.dumps(value, default=str))


def validate_arguments(manifest, policy, workspace, arguments):
    """Serializer, then scope check. Returns the normalized arguments or
    raises `ReadToolError("invalid_arguments" | "out_of_scope")`. Error
    details name fields only -- the rejected values are the caller's data."""
    if not isinstance(arguments, dict):
        raise ReadToolError("invalid_arguments")
    serializer = policy.argument_serializer(data=arguments)
    if not serializer.is_valid():
        raise ReadToolError("invalid_arguments")
    clean = json_safe(serializer.validated_data)
    if policy.scope_check is not None:
        try:
            policy.scope_check(workspace, clean)
        except ScopeError as exc:
            raise ReadToolError("out_of_scope") from exc
    return clean


def compose_result_text(texts, structured, *, cut=True):
    """Text blocks, then `structuredContent` as canonical JSON, one text.
    Returns `(bounded_text, size, truncated)`. `cut=False` (Phase 18 D4,
    the learn path's `result_max_chars` opt-in only) skips the
    `CONNECTOR_RESULT_MAX_CHARS` cut: the bridge already fitted the result
    to the larger opt-in cap, and the text never reaches a chat prompt."""
    parts = [text for text in texts if text]
    if structured is not None:
        parts.append(json.dumps(structured, ensure_ascii=False, sort_keys=True, default=str))
    text = "\n\n".join(parts)
    size = len(text)
    limit = settings.CONNECTOR_RESULT_MAX_CHARS
    if cut and size > limit:
        return text[:limit], size, True
    return text, size, False


def learn_opt_in(policy, context) -> bool:
    """The `/öğren` opt-in (Phase 18 D4): a context-accepting read whose
    `ToolCallContext.result_max_chars` is set. Only the learn path sets it."""
    return bool(
        getattr(policy, "accepts_context", False)
        and int(getattr(context, "result_max_chars", 0) or 0) > 0
    )


def parse_json_result(result):
    """A server result as data: its `structuredContent`, else the JSON of
    its first text block, else `None` -- for Friday's own programmatic uses
    (a PR's number, a head SHA, CI runs), never for a prompt."""
    if result.structured is not None:
        return result.structured
    for text in result.texts:
        try:
            return json.loads(text)
        except (TypeError, ValueError):
            continue
    return None


ERROR_CODES = frozenset({"rate_limited", "tool_error"})


def classified_error(policy, result):
    """The closed code of an `isError` result (Phase 21 D7): the policy's
    `classify_error` answer when it is `rate_limited` or `tool_error`,
    else `tool_error`. The server's error text is only inspected in memory
    by the classifier -- never stored, logged or returned."""
    if policy.classify_error is None:
        return "tool_error"
    try:
        code = policy.classify_error(result)
    except Exception:  # noqa: BLE001 -- a classifier failure fails safe
        return "tool_error"
    return code if code in ERROR_CODES else "tool_error"


def reduced_result(policy, result):
    """`result` with its server text replaced by the policy's reduced
    structure (Phase 21 D7, ADR-025 decision 4): `texts=()`,
    `structured=reduce(result)` (`None` for an unknown shape). A reducer
    exception is `ReadToolError("tool_error")`."""
    try:
        structured = policy.reduce(result)
    except Exception:  # noqa: BLE001 -- the reducer's own failure is a closed code
        raise ReadToolError("tool_error") from None
    return dataclasses.replace(result, texts=(), structured=structured)


def policy_read_channels(manifest, policy) -> frozenset:
    """The channels one read may run over: the manifest's, plus `flow` for
    a read opted in with `flow_read` (Phase 15 D1)."""
    channels = frozenset(manifest.read_channels)
    return channels | {CHANNEL_FLOW} if policy.flow_read else channels


def checked_arguments(manifest, policy, *, workspace, binding, args, channel, audit):
    """Steps 1-2 of every read, sync or async: channel, binding and pin,
    serializer and scope check, the per-call class. Returns `(clean,
    data_class)` or raises `ReadToolError`; fills `audit` as it goes."""
    if channel not in policy_read_channels(manifest, policy):
        raise ReadToolError("channel_forbidden")
    if channel == CHANNEL_FLOW:
        # Phase 15 D1, defence in depth: the flow channel only inside an
        # unattended flow run whose approved allowlist names this read.
        run_context = unattended_current()
        if run_context is None or ("read_tool", policy.name) not in run_context.allowed_effects:
            raise ReadToolError("channel_forbidden")
    if not tool_available(binding, policy):
        raise ReadToolError("not_available")
    clean = validate_arguments(manifest, policy, workspace, args)
    audit["args_sha256"] = arguments_digest(clean)
    data_class = policy.classify(workspace, clean) if policy.classify else ""
    if data_class:
        audit["data_class"] = data_class
    # A call classified personal is held to the personal channel set
    # (web, and node voice since Phase 11), whatever the connector's own
    # channels (D5).
    if data_class == DATA_CLASS_PERSONAL and channel not in READ_CHANNELS[data_class]:
        raise ReadToolError("channel_forbidden")
    return clean, data_class


def read_timeout(policy, default_setting="CONNECTOR_READ_TIMEOUT_SECONDS"):
    """A tool's call timeout: its own `timeout_setting` when it names one,
    else the framework default."""
    name = policy.timeout_setting or default_setting
    return int(getattr(settings, name, settings.CONNECTOR_READ_TIMEOUT_SECONDS))


def perform_read(manifest, policy, *, workspace, actor, args, channel, as_data=False, context=None):
    """One audited read. `as_data=True` (Friday-internal callers: the
    harness PR panel, the deploy snapshot) returns the parsed JSON in
    `ReadResult.structured` instead of bounded text; the same refusals,
    pin check and audit row apply.

    `context` (Phase 17 D3, a `tools.registry.ToolCallContext` or None)
    reaches a policy with `accepts_context` only: its `context_check` runs
    after the serializer and before the network, its `remember` on an ok
    result.

    Phase 18 D4: with the learn opt-in (`ToolCallContext.result_max_chars`
    on a context-accepting read), the context reaches the bridge, the
    `CONNECTOR_RESULT_MAX_CHARS` cut is skipped and `ReadResult.structured`
    is the bridge's (already fitted) structured result, `text` empty; the
    audit row records the real size."""
    # ADR-019: allowed only for a read an approved flow version names
    # (`flows.approval.allowlist_effects` derives this pair).
    deny_if_unattended("connector_read", subject=getattr(policy, "name", None))
    run_context = unattended_current()
    if run_context is not None and run_context.allowed_effects and channel != CHANNEL_FLOW:
        # Inside an allowlisted flow run every connector read goes over
        # `flow` (mirrors `tools.registry.run_read_tool`).
        raise ReadToolError("channel_forbidden")
    started = time.monotonic()
    binding = enabled_binding(workspace, manifest.name)
    audit = {
        "connector": manifest.name,
        "tool": policy.name,
        "binding": str(binding.id) if binding else "",
        "channel": channel,
        "args_sha256": arguments_digest(args if isinstance(args, dict) else {}),
        "size": 0,
        "truncated": False,
        "outcome": "ok",
    }
    try:
        clean, data_class = checked_arguments(
            manifest,
            policy,
            workspace=workspace,
            binding=binding,
            args=args,
            channel=channel,
            audit=audit,
        )
        if policy.accepts_context and policy.context_check is not None:
            # Refused here, nothing reaches the network (e.g. a URL the
            # owner never wrote and no result of this conversation listed).
            policy.context_check(workspace, actor, clean, context)
        learn = learn_opt_in(policy, context)
        # Phase 18 D4: only the learn opt-in hands the context on (and only
        # a bridge with `accepts_context` ever sees it).
        extra = {"context": context} if learn else {}
        try:
            result = bridges.call_tool(
                manifest,
                server_tool=policy.server_tool,
                arguments=clean,
                schema_sha256=policy.schema_sha256,
                timeout=read_timeout(policy),
                workspace=workspace,
                **extra,
            )
        except mcp_client.ConnectorError as exc:
            if exc.listing is not None:
                record_listing(binding, manifest, exc.listing, only_tool=policy.name)
            raise ReadToolError(exc.code, upstream=exc.upstream) from None
        if result.is_error:
            code = classified_error(policy, result)
            raise ReadToolError(code, upstream=code == "rate_limited")
        if policy.reduce is not None and not as_data:
            result = reduced_result(policy, result)
        if policy.annotate is not None and result.structured is not None:
            # Friday's own per-workspace annotation (Phase 13 D11), on the
            # already-reduced result; never a wider scope.
            result = dataclasses.replace(
                result, structured=policy.annotate(workspace, result.structured)
            )
        if policy.accepts_context and policy.remember is not None and result.structured is not None:
            policy.remember(workspace, actor, result.structured, context)
        if as_data:
            data = parse_json_result(result)
            audit["size"] = len(canonical_json(data)) if data is not None else 0
            return ReadResult(text="", structured=data, data_class=data_class)
        if learn:
            # Phase 18 D4: the `/öğren` path -- no 8000-char cut; the
            # structured result itself is returned (the caller takes only
            # its extracted `text` and never builds a chat prompt from it).
            # The audit's size is the real size of the whole result.
            _, size, _ = compose_result_text(result.texts, result.structured, cut=False)
            truncated = bool(
                isinstance(result.structured, dict) and result.structured.get("truncated")
            )
            audit.update({"size": size, "truncated": truncated, "learn": True})
            return ReadResult(
                text="",
                size=size,
                truncated=truncated,
                data_class=data_class,
                structured=result.structured,
            )
        text, size, truncated = compose_result_text(result.texts, result.structured)
        audit.update({"size": size, "truncated": truncated})
        # Phase 15 D4: an approved flow's read also gets the reduced
        # structure (`steps.<id>.data`) when it fit whole; the flow engine
        # scrubs it and enforces its own step-output cap.
        structured = (
            result.structured
            if channel == CHANNEL_FLOW and not truncated and result.structured is not None
            else None
        )
        return ReadResult(
            text=text, size=size, truncated=truncated, data_class=data_class, structured=structured
        )
    except ReadToolError as exc:
        audit["outcome"] = exc.code
        raise
    finally:
        audit["duration_ms"] = int((time.monotonic() - started) * 1000)
        record_audit(
            action="connector.read",
            actor=actor,
            workspace=workspace,
            resource=binding,
            metadata=audit,
        )


def _executor(manifest, policy):
    if policy.accepts_context:

        def execute_with_context(*, workspace, actor, args, channel, context=None):
            return perform_read(
                manifest,
                policy,
                workspace=workspace,
                actor=actor,
                args=args,
                channel=channel,
                context=context,
            )

        return execute_with_context

    def execute(*, workspace, actor, args, channel):
        return perform_read(
            manifest, policy, workspace=workspace, actor=actor, args=args, channel=channel
        )

    return execute


def _availability(manifest, policy):
    if policy.accepts_context:

        def is_available_with_context(workspace, context=None):
            return tool_available(enabled_binding(workspace, manifest.name), policy)

        return is_available_with_context

    def is_available(workspace):
        return tool_available(enabled_binding(workspace, manifest.name), policy)

    return is_available


def _async_starter(manifest, policy):
    if policy.accepts_context:

        def start_async_with_context(*, workspace, actor, args, channel, context=None):
            from connectors.async_reads import start_async_read

            return start_async_read(
                manifest,
                policy,
                workspace=workspace,
                actor=actor,
                args=args,
                channel=channel,
                context=context,
            )

        return start_async_with_context

    def start_async(*, workspace, actor, args, channel):
        from connectors.async_reads import start_async_read

        return start_async_read(
            manifest, policy, workspace=workspace, actor=actor, args=args, channel=channel
        )

    return start_async


def _async_fetcher():
    def fetch_async(handle):
        from connectors.async_reads import fetch_async_read

        return fetch_async_read(handle)

    return fetch_async


def register_reads(manifest):
    if manifest.blocked:
        return
    for policy in manifest.reads:
        is_async = policy.mode == READ_MODE_ASYNC
        register_read_tool(
            ReadToolSpec(
                name=policy.name,
                description=policy.description,
                argument_serializer=policy.argument_serializer,
                data_class=manifest.data_class,
                channels=policy_read_channels(manifest, policy),
                execute=_executor(manifest, policy),
                is_available=_availability(manifest, policy),
                source=manifest.name,
                mode=policy.mode,
                start_async=_async_starter(manifest, policy) if is_async else None,
                fetch_async=_async_fetcher() if is_async else None,
                label=policy.label,
                accepts_context=policy.accepts_context,
                # A context read opted into flows gets the step's literal
                # argument text as its context (Phase 17 D3).
                flow_context=policy.accepts_context and policy.flow_read,
                # Phase 20 D5: a flow read a poll trigger may watch.
                poll_items=policy.poll_items,
            )
        )


def unregister_reads(manifest):
    """Test-only."""
    for policy in manifest.reads:
        unregister_read_tool(policy.name)
