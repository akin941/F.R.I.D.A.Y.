"""`browser_act` -- the gated browser run (Phase 17 D5, ADR-021 decision 7).

Friday's own browser (`connectors.bridges.browser`, the `browser` and
`egress-proxy` sidecars of D4) may **change** something on a web page --
click, fill in, choose, tick, submit -- only through this gated tool,
decided on `/approvals` over the web only (`approvals.services.
approve_request` refuses every other channel). `connectors` registers it
into `tools.registry` at startup (`ConnectorsConfig.ready`); `tools` and
`approvals` never import `connectors`.

The card holds a start URL and at most `MAX_STEPS` (10) steps -- `goto`,
`click`, `fill`, `select`, `check`, `submit`, `wait_for` -- each with a
CSS or role selector (`goto`: a URL) and, for `fill`/`select`, the literal
value. The decision dialog shows every step in Friday-authored words with
the value in full (`describe_request`).

Who may propose it:

- the chat router, from a **web** turn only (`list_tool_names()` includes
  it; a channel turn never drafts arguments or creates a card, ADR-020).
  Before the draft exists (`draft_check`, through `tools.home_ports`):
  every URL of the card must pass the `web_fetch` **provenance rule** (the
  owner wrote it in this turn's message, or a web result of this
  conversation listed it within the hour) and be on the owner's
  **allowlist**; credential and payment fields are refused;
- a person on the web (`origin=human`), and an owner-approved flow version
  through an `approval` step only (`origin=flow`, ADR-019: every argument
  is a literal, `destination_fields=None`). An agent, the harness, the CLI
  or any other origin/channel is refused (`request_origins`,
  `request_channels`), and it never runs unattended
  (`deny_if_unattended`).

Refusals -- in `prepare_payload` (and the draft check) **and again in the
sidecar** against the live element (`browser_service.element_refusal`):
any `fill`/`select` into `input[type=password]`, an `autocomplete` of
`cc-*`, `current-password`, `new-password` or `one-time-code`, or a field
whose selector, name, id, label, aria-label or placeholder matches the
closed credential/payment vocabulary (`browser_service.CREDENTIAL_TERMS`),
and a value that looks like a payment card or an IBAN ->
`credential_field`: Friday never types credentials or payment data. File
inputs are refused for every step (`file_input`). A navigation to a host
off the allowlist aborts the run (`host_not_allowed`).

The card's life (the `channel_send` pattern):

1. **Request** (`precheck_request` + `prepare_payload`, no network): the
   personal workspace, an enabled `browser` binding, the arguments, every
   host on the allowlist (as the requester sees it through `for_actor`,
   then again inside the transaction); the stored payload is built here,
   wholesale (arguments, their sha256, binding, the step rows).
2. **Approval** (`create_execution`, inside the decision's transaction):
   the snapshot is checked again; a binding switched off or a host taken
   off the allowlist since the proposal ends the run `failed` with a
   closed code right there -- nothing is ever opened.
3. **Execution** (`connectors.tasks.run_browser_act`): claims the
   `pending` row, checks again, then runs exactly the snapshotted steps
   **once** in a fresh browser (`bridges.browser.act`). Never retried, no
   replay: a failure before the sidecar was asked is `failed`; one after
   (timeout, transport) is `unknown_outcome`; a worker lost mid-run is
   `unknown_outcome` (`recover_runs`).

After the run: a screenshot of the final page (a `BrowserCapture`, when
the page is still on the allowlist) and a closed outcome code, shown to
the owner on the card. **No page text is fed back** -- nothing of the page
reaches a model or a conversation; the only page-derived data kept is the
final host (allowlisted) and the PNG (never shown to a model).

Every terminal outcome is audited `connector.browser_act` with the host,
the step actions, counts and the outcome -- never a selector or a typed
value (only the arguments' sha256).
"""

import hashlib
import json
import logging
import uuid
from datetime import timedelta

from django.conf import settings
from django.db import transaction
from django.utils import timezone
from rest_framework import serializers

from audit.models import AuditLog
from audit.services import record_audit
from connectors import browser_hosts, web_provenance
from connectors.bridges import browser as bridge
from connectors.bridges import web_fetch
from connectors.docker import browser_service as rules
from connectors.mcp_client import ConnectorError
from connectors.models import BrowserActRun, ConnectorBinding
from core.unattended import deny_if_unattended
from tools.registry import (
    DATA_CLASS_FIRM,
    DraftArguments,
    ToolDecisionForbidden,
    ToolSpec,
    ToolValidationError,
    get_tool,
    register_tool,
    unregister_tool,
)
from workspaces.models import Workspace

logger = logging.getLogger(__name__)

TOOL_NAME = "browser_act"
CONNECTOR = "browser"
MAX_STEPS = rules.MAX_STEPS
# A `pending` row unclaimed this long had its dispatch lost (re-published);
# a `running` row this old had its worker lost (`unknown_outcome`).
PENDING_REDISPATCH_AFTER = timedelta(seconds=60)
RUNNING_LOST_AFTER = timedelta(minutes=5)

Status = BrowserActRun.Status

# Closed outcome codes this module sets itself (the sidecar's step
# outcomes are `browser_service.ACT_OUTCOMES`).
SNAPSHOT_CHANGED = "snapshot_changed"
BINDING_DISABLED = "binding_disabled"
HOST_NOT_ALLOWED = "host_not_allowed"
WORKER_LOST = "worker_lost"
UNKNOWN = "unknown"
DONE = "done"
OUTCOMES = frozenset(
    rules.ACT_OUTCOMES
    | {
        SNAPSHOT_CHANGED,
        BINDING_DISABLED,
        WORKER_LOST,
        UNKNOWN,
        "not_configured",
        "rate_limited",
        "proxy_unavailable",
        "transport_error",
        "protocol_error",
        "busy",
        "not_allowed",
        "start_failed",
    }
)
# Steps that change something on the page. When one of them may have run
# and the run then failed without a refusal (`step_failed`,
# `step_timeout`, `timeout`), what happened is unknown.
MUTATING_ACTIONS = frozenset({"click", "fill", "select", "check", "submit"})
_UNCERTAIN_STEP_OUTCOMES = frozenset({"step_failed", "step_timeout", "timeout"})

DESCRIPTION = (
    "Do something on one web page in Friday's own browser -- click, fill in a field, choose "
    "an option, tick a box, submit a form -- after the user approves the exact steps on the "
    "web. `start_url` is the page to open (only a site on the user's browser allowlist, and "
    "only a link the user wrote in this message or a previous web result in this conversation "
    "returned); `steps` is a list of at most 10 objects: {action: goto, url} or {action: "
    "click|check|submit|wait_for, selector} or {action: fill|select, selector, value}, where "
    'a selector is a CSS selector or `role=<role>[name="<accessible name>"]`. Never '
    "passwords, one-time codes, card or bank numbers: those fields are refused."
)

# The Friday-authored replies of the draft check (no model text).
CREDENTIAL_REPLY = (
    "Şifre, tek kullanımlık kod, kart ya da banka bilgisi gibi alanları ben doldurmam; "
    "bunu sen yapmalısın. Taslak oluşturmadım."
)
INVALID_REPLY = "Bu tarayıcı adımlarını anlayamadım; taslak oluşturmadım."
NOT_ENABLED_REPLY = "Tarayıcı bağlantısı açık değil; önce Bağlantılar sayfasında aç."
HOST_NOT_ALLOWED_REPLY = (
    "Bu siteyi tarayıcıyla açmam için önce Bağlantılar sayfasında tarayıcı izin listesine ekle."
)

_STEP_HELP = (
    "At most 10 objects, in order: {action: goto, url} | {action: click|check|submit|wait_for, "
    "selector} | {action: fill|select, selector, value}."
)


class BrowserActArgs(serializers.Serializer):
    start_url = serializers.CharField(
        max_length=rules.MAX_URL_CHARS, help_text="The page to open first (http or https)."
    )
    steps = serializers.ListField(
        child=serializers.DictField(), min_length=1, max_length=MAX_STEPS, help_text=_STEP_HELP
    )


def canonical_json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def arguments_sha256(arguments):
    return hashlib.sha256(canonical_json(arguments).encode("utf-8")).hexdigest()


class ActRefused(ToolValidationError):
    """A refusal with a closed `code` (the message names only the code)."""

    def __init__(self, code):
        self.code = code
        super().__init__(f"This browser run is refused ({code}).")


def clean_arguments(payload):
    """The normalized arguments (`{"start_url", "steps"}`) and their hosts,
    or `ActRefused(code)` / `ToolValidationError` (field names only -- the
    rejected values are the caller's data)."""
    arguments = (payload or {}).get("arguments")
    if not isinstance(arguments, dict):
        raise ToolValidationError("payload.arguments must be an object.")
    serializer = BrowserActArgs(data=arguments)
    if not serializer.is_valid():
        raise ToolValidationError(f"Invalid arguments: {', '.join(sorted(serializer.errors))}.")
    data = serializer.validated_data
    try:
        start_url, start_host = rules.check_url(data["start_url"])
        steps = rules.check_steps(data["steps"])
    except rules.ServiceError as exc:
        raise ActRefused(exc.code) from None
    try:
        # The `web_fetch` static URL rules too (the same set the reads use).
        web_fetch.split_fetch_url(start_url)
        for step in steps:
            if step["action"] == "goto":
                web_fetch.split_fetch_url(step["url"])
    except ConnectorError:
        raise ActRefused("not_allowed") from None
    hosts = [start_host] + [rules.check_url(s["url"])[1] for s in steps if s["action"] == "goto"]
    return {"start_url": start_url, "steps": [dict(step) for step in steps]}, hosts


def _all_covered(hosts, entries) -> bool:
    return bool(entries) and all(browser_hosts.host_covered(host, entries) for host in hosts)


def _binding(workspace):
    return ConnectorBinding.objects.filter(
        workspace=workspace, connector=CONNECTOR, enabled=True
    ).first()


def _check_workspace(workspace):
    if workspace is None or workspace.type != Workspace.Type.PERSONAL:
        raise ActRefused("not_allowed")
    if _binding(workspace) is None:
        raise ActRefused(BINDING_DISABLED)


# --- the decision dialog ---


def step_summary(step) -> str:
    """One step in Friday's own words, the value in full."""
    action = step.get("action")
    selector = step.get("selector", "")
    if action == "goto":
        return f"{step.get('url', '')} adresine git"
    if action == "click":
        return f"“{selector}” öğesine tıkla"
    if action == "fill":
        return f"“{selector}” alanına şunu yaz: {step.get('value', '')}"
    if action == "select":
        return f"“{selector}” listesinden şunu seç: {step.get('value', '')}"
    if action == "check":
        return f"“{selector}” kutusunu işaretle"
    if action == "submit":
        return f"“{selector}” formunu gönder"
    if action == "wait_for":
        return f"“{selector}” görünene kadar bekle"
    return "?"


def display_steps(arguments):
    return [
        {
            "index": index,
            "action": step["action"],
            "summary": step_summary(step),
            "selector": step.get("selector", ""),
            "value": step.get("value", ""),
            "url": step.get("url", ""),
        }
        for index, step in enumerate(arguments["steps"], start=1)
    ]


# --- request ---


def precheck_request(workspace, actor, payload):
    """`ToolSpec.precheck_request`: the arguments and every host against the
    allowlist **as the requesting actor sees it** (`for_actor`). Returns
    the hosts `prepare_payload` re-checks inside the transaction."""
    _check_workspace(workspace)
    if getattr(actor, "pk", None) is None or workspace.owner_id != actor.pk:
        # The owner's own browser and allowlist: no other member proposes.
        raise ActRefused("not_allowed")
    _, hosts = clean_arguments(payload)
    if not _all_covered(hosts, browser_hosts.entries_for_actor(actor, workspace)):
        raise ActRefused(HOST_NOT_ALLOWED)
    return hosts


def prepare_payload(workspace, payload, *, precheck):
    """`ToolSpec.prepare_payload`: the stored snapshot, built wholesale."""
    # Preparing a card is not a run: inside an unattended run only exactly
    # this gate an owner-approved flow version may propose is allowed.
    deny_if_unattended("approval_request", subject=TOOL_NAME)
    _check_workspace(workspace)
    arguments, hosts = clean_arguments(payload)
    if hosts != precheck:
        raise ActRefused(SNAPSHOT_CHANGED)
    if not _all_covered(hosts, browser_hosts.live_entries(workspace)):
        raise ActRefused(HOST_NOT_ALLOWED)
    binding = _binding(workspace)
    return {
        "tool": TOOL_NAME,
        "arguments": arguments,
        "arguments_sha256": arguments_sha256(arguments),
        "binding_id": str(binding.pk),
        "host": hosts[0],
        "hosts": sorted(set(hosts)),
        "display": {"steps": display_steps(arguments)},
    }


def describe_request(approval_request):
    """The decision dialog, from the snapshot only."""
    payload = approval_request.payload or {}
    arguments = payload.get("arguments") or {}
    return {
        "kind": "browser_act",
        "tool": TOOL_NAME,
        "tool_description": (
            "Friday'in kendi tarayıcısında, yalnızca izin listendeki sitelerde, aşağıdaki "
            "adımları bir kez yapar. Şifre, kart ya da kod alanlarını asla doldurmaz."
        ),
        "start_url": arguments.get("start_url", ""),
        "host": payload.get("host", ""),
        "hosts": list(payload.get("hosts") or []),
        "steps": list((payload.get("display") or {}).get("steps") or []),
        "arguments_json": canonical_json(arguments),
        "arguments_sha256": payload.get("arguments_sha256", ""),
    }


def describe_execution(approval_request):
    run = BrowserActRun.objects.filter(approval_request=approval_request).first()
    if run is None:
        return None
    return {
        "status": run.status,
        # The connector-write shape (`error_type`) for the generic UI bits.
        "error_type": "" if run.outcome == DONE else run.outcome,
        "outcome": run.outcome,
        "steps_done": run.steps_done,
        "steps_total": run.steps_total,
        "capture_id": str(run.capture_id) if run.capture_id else None,
        "started_at": run.started_at.isoformat() if run.started_at else None,
        "finished_at": run.finished_at.isoformat() if run.finished_at else None,
    }


# --- approval ---


def authorize_decision(approval_request, actor):
    """`ToolSpec.authorize_decision`: only the personal workspace's owner
    approves a run of their browser (an admin of it is refused, 403)."""
    if approval_request.workspace.owner_id != getattr(actor, "pk", None):
        raise ToolDecisionForbidden("Only the owner of this browser may approve a run.")


def _uuid_or_none(value):
    try:
        return uuid.UUID(str(value))
    except (TypeError, ValueError):
        return None


def snapshot_refusal(payload, workspace):
    """Why the stored card can no longer run (a closed code), or None."""
    arguments = payload.get("arguments") or {}
    if payload.get("tool") != TOOL_NAME or payload.get("arguments_sha256") != arguments_sha256(
        arguments
    ):
        return SNAPSHOT_CHANGED
    try:
        clean, hosts = clean_arguments({"arguments": arguments})
    except ToolValidationError:
        return SNAPSHOT_CHANGED
    if clean != arguments:
        return SNAPSHOT_CHANGED
    if workspace.type != Workspace.Type.PERSONAL:
        return SNAPSHOT_CHANGED
    binding = _binding(workspace)
    if binding is None or str(binding.pk) != str(payload.get("binding_id")):
        return BINDING_DISABLED
    if not _all_covered(hosts, browser_hosts.live_entries(workspace)):
        return HOST_NOT_ALLOWED
    return None


def create_execution(approval_request):
    """`ToolSpec.create_execution`, inside the approval's transaction. A
    snapshot that no longer holds ends the run `failed` right here: the
    decision stands and nothing is ever opened."""
    payload = approval_request.payload or {}
    steps = (payload.get("arguments") or {}).get("steps")
    run = BrowserActRun.objects.create(
        workspace=approval_request.workspace,
        approval_request=approval_request,
        steps_total=len(steps) if isinstance(steps, list) else 0,
    )
    refusal = snapshot_refusal(payload, approval_request.workspace)
    if refusal is not None:
        _finalize(run, status=Status.FAILED, outcome=refusal)
    return str(run.pk)


def dispatch(run_id):
    """`ToolSpec.dispatch`; a broker failure never propagates (the sweep
    re-publishes a `pending` row -- never a `running` one)."""
    from connectors.tasks import run_browser_act

    if settings.CELERY_TASK_ALWAYS_EAGER:
        run_browser_act.delay(run_id)
        return
    try:
        run_browser_act.delay(run_id)
    except Exception:
        logger.exception("Failed to publish browser run %s to the broker", run_id)


# --- execution ---


def _claim(run_id):
    """`pending` -> `running` (sets `started_at`: from here the run is never
    started again). A refusal found here finalizes the row, returns None."""
    with transaction.atomic():
        run = (
            BrowserActRun.objects.select_for_update(skip_locked=True, of=("self",))
            .select_related("approval_request", "workspace")
            .filter(pk=run_id, status=Status.PENDING)
            .first()
        )
        if run is None:
            return None
        payload = run.approval_request.payload or {}
        refusal = snapshot_refusal(payload, run.workspace)
        if refusal is not None:
            _finalize(run, status=Status.FAILED, outcome=refusal)
            return None
        run.status = Status.RUNNING
        run.started_at = timezone.now()
        run.save(update_fields=["status", "started_at", "updated_at"])
        return run, payload["arguments"]


# Sidecar/bridge errors raised before any step could run. A
# `navigation_failed` is not among them: from `/act` it means an unexpected
# failure that may come after a step ran (only `start_failed` proves none did).
_NOTHING_DONE = frozenset(
    {
        "not_configured",
        "rate_limited",
        "proxy_unavailable",
        "busy",
        "host_not_allowed",
        "not_allowed",
        "start_failed",
    }
)


def card_entries(arguments):
    """The allowlist handed to the sidecar and the proxy for one run: only
    the exact hosts the card names (start URL and every `goto`), never the
    owner's whole list or its subdomain entries."""
    hosts = [rules.check_url(arguments["start_url"])[1]]
    hosts += [rules.check_url(s["url"])[1] for s in arguments["steps"] if s["action"] == "goto"]
    return [(host, False) for host in sorted(set(hosts))]


def outcome_status(outcome, steps, steps_done):
    """`succeeded` for `done`; `unknown_outcome` when a page-changing step
    may have run and the run then failed without a refusal (the step that
    failed, or one before it); `failed` otherwise -- a refusal stops before
    the refused step, and `steps_done` says what ran before it."""
    if outcome == DONE:
        return Status.SUCCEEDED
    if outcome in _UNCERTAIN_STEP_OUTCOMES:
        touched = steps[: steps_done + 1]
        if any(isinstance(s, dict) and s.get("action") in MUTATING_ACTIONS for s in touched):
            return Status.UNKNOWN_OUTCOME
    return Status.FAILED


def run(run_id):
    """Run one approved card's steps, at most once. Never inside an
    unattended run (ADR-019: a flow only proposes the card; even an
    allowlisted `("approval_request", "browser_act")` never covers the run)."""
    deny_if_unattended("browser_act", subject=None)
    claimed = _claim(run_id)
    if claimed is None:
        return None
    row, arguments = claimed
    try:
        entries = card_entries(arguments)
    except rules.ServiceError:
        return _finalize_running(row, status=Status.FAILED, outcome=SNAPSHOT_CHANGED)
    try:
        result = bridge.act(
            arguments["start_url"],
            arguments["steps"],
            entries,
            workspace=row.workspace,
            timeout=int(getattr(settings, "BROWSER_TIMEOUT_SECONDS", bridge.DEADLINE_SECONDS)),
        )
    except ConnectorError as exc:
        code = exc.code if exc.code in OUTCOMES else UNKNOWN
        sent = exc.sent or code not in _NOTHING_DONE
        return _finalize_running(
            row, status=Status.UNKNOWN_OUTCOME if sent else Status.FAILED, outcome=code
        )
    except Exception as exc:  # noqa: BLE001 -- whether a step ran is unknown
        logger.error("browser run failed: %s", type(exc).__name__)
        return _finalize_running(row, status=Status.UNKNOWN_OUTCOME, outcome=UNKNOWN)
    outcome = result.outcome if result.outcome in OUTCOMES else UNKNOWN
    return _finalize_running(
        row,
        status=outcome_status(outcome, arguments["steps"], result.steps_done),
        outcome=outcome,
        steps_done=result.steps_done,
        capture=result.capture,
    )


def _finalize_running(row, **outcome):
    with transaction.atomic():
        locked = (
            BrowserActRun.objects.select_for_update(of=("self",))
            .select_related("approval_request", "workspace")
            .filter(pk=row.pk, status=Status.RUNNING)
            .first()
        )
        if locked is None:
            return None
        _finalize(locked, **outcome)
    return outcome["status"]


def _finalize(row, *, status, outcome, steps_done=0, capture=None):
    """Terminal write and its `connector.browser_act` audit row: host, the
    step actions, counts, outcome -- never a selector or a typed value."""
    row.status = status
    row.outcome = outcome
    row.steps_done = max(0, min(int(steps_done or 0), row.steps_total))
    row.capture = capture
    row.finished_at = timezone.now()
    row.save(
        update_fields=["status", "outcome", "steps_done", "capture", "finished_at", "updated_at"]
    )
    payload = row.approval_request.payload or {}
    steps = (payload.get("arguments") or {}).get("steps") or []
    record_audit(
        action="connector.browser_act",
        actor=None,
        actor_type=AuditLog.ActorType.SYSTEM,
        workspace=row.workspace,
        resource=row,
        metadata={
            "approval_request": str(row.approval_request_id),
            "host": str(payload.get("host", ""))[:253],
            "actions": [str(s.get("action", ""))[:10] for s in steps if isinstance(s, dict)][
                :MAX_STEPS
            ],
            "steps_total": row.steps_total,
            "steps_done": row.steps_done,
            "status": str(status),
            "outcome": outcome,
            "capture": capture is not None,
            "arguments_sha256": payload.get("arguments_sha256", ""),
        },
    )
    if status != Status.SUCCEEDED:
        logger.warning("browser run not completed: status=%s outcome=%s", status, outcome)


def recover_runs(now=None):
    """The sweep: re-publish `pending` rows whose dispatch was lost; move a
    `running` row whose worker was lost to `unknown_outcome` (never run
    again). Returns `(redispatched, lost)`."""
    now = now or timezone.now()
    lost = 0
    stale = list(
        BrowserActRun.objects.filter(
            status=Status.RUNNING, started_at__lt=now - RUNNING_LOST_AFTER
        ).values_list("pk", flat=True)
    )
    for run_id in stale:
        with transaction.atomic():
            row = (
                BrowserActRun.objects.select_for_update(skip_locked=True, of=("self",))
                .select_related("approval_request", "workspace")
                .filter(pk=run_id, status=Status.RUNNING)
                .first()
            )
            if row is None:
                continue
            _finalize(row, status=Status.UNKNOWN_OUTCOME, outcome=WORKER_LOST)
            lost += 1
    pending = list(
        BrowserActRun.objects.filter(
            status=Status.PENDING, created_at__lt=now - PENDING_REDISPATCH_AFTER
        ).values_list("pk", flat=True)[:100]
    )
    for run_id in pending:
        dispatch(str(run_id))
    return len(pending), lost


# --- the chat router's draft check (through `tools.home_ports`) ---


def _conversation_id(value) -> str:
    value = str(value or "")
    return value if 0 < len(value) <= web_provenance.CONVERSATION_ID_MAX_CHARS else ""


def draft_check(*, workspace, actor, arguments, source_text, conversation_id=""):
    """Before a router draft exists: the arguments (credential and payment
    fields refused), the binding, then every URL of the card under the
    `web_fetch` **provenance rule** -- written by the owner in this turn's
    message, or listed by a web result of this conversation within the
    hour -- and on the owner's allowlist. `None` = the draft may be shown;
    otherwise Friday's own refusal text."""
    try:
        clean, hosts = clean_arguments({"arguments": arguments})
    except ActRefused as exc:
        if exc.code in ("credential_field", "file_input"):
            return CREDENTIAL_REPLY
        return INVALID_REPLY
    except ToolValidationError:
        return INVALID_REPLY
    personal = workspace is not None and workspace.type == Workspace.Type.PERSONAL
    if not personal or _binding(workspace) is None:
        return NOT_ENABLED_REPLY
    urls = [clean["start_url"]] + [s["url"] for s in clean["steps"] if s["action"] == "goto"]
    owner = web_provenance.owner_urls(source_text or "")
    conversation = _conversation_id(conversation_id)
    for url in urls:
        normalized = web_provenance.normalize_url(url)
        if not normalized:
            return INVALID_REPLY
        if normalized in owner:
            continue
        if web_provenance.seen_in_conversation(workspace, actor, conversation, normalized):
            continue
        return web_provenance.NOT_PROVIDED_REPLY
    if not _all_covered(hosts, browser_hosts.entries_for_actor(actor, workspace)):
        return HOST_NOT_ALLOWED_REPLY
    return None


# --- registration ---


def build_spec():
    return ToolSpec(
        name=TOOL_NAME,
        gated=True,
        create_execution=create_execution,
        dispatch=dispatch,
        precheck_request=precheck_request,
        authorize_decision=authorize_decision,
        prepare_payload=prepare_payload,
        describe_request=describe_request,
        describe_execution=describe_execution,
        # Audit-worthy, not memory-worthy (like `channel_send`).
        records_work_log=False,
        label="Tarayıcıda işlem",
        draft_arguments=DraftArguments(
            description=DESCRIPTION,
            argument_serializer=BrowserActArgs,
            data_class=DATA_CLASS_FIRM,
        ),
        # ADR-019 decision 3: every argument chooses where the run goes, so a
        # flow's approval step may fill them only with literals.
        destination_fields=None,
        # D5: proposed by a person (web) or an approved flow's approval
        # step only -- never by an agent, the harness or over the CLI.
        request_origins=frozenset({"human", "flow"}),
        request_channels=frozenset({"web", "system"}),
    )


def register():
    from tools.home_ports import register_draft_check

    if get_tool(TOOL_NAME) is None:
        register_tool(build_spec())
    register_draft_check(TOOL_NAME, draft_check, wants_conversation=True)


def unregister():
    """Test-only."""
    from tools.home_ports import unregister_draft_check

    unregister_tool(TOOL_NAME)
    unregister_draft_check(TOOL_NAME)
