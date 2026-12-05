"""`code_run` -- a bit of Python, run once in a network-less sandbox after
the owner approves it (Phase 17 D8, ADR-021 decision 9; owner decision
v2-d2: code only through a sandbox, gated).

`sandbox` registers this gated tool into `tools.registry` at startup
(`SandboxConfig.ready`); `tools` and `approvals` never import `sandbox`.
The card holds `language` (`python` only in v1), `code` (at most
`MAX_CODE_CHARS`) and an optional `input_json` (valid JSON text, at most
64 KB). The decision dialog shows the **full code** and the input
(display truncated at `INPUT_DISPLAY_CHARS`, with the full input's
sha256), plus the limits it runs under. It is decided on `/approvals`
over the web only (`approvals.services.approve_request` refuses every
other channel) and only by the personal workspace's owner.

Who may propose it: the chat router from a web turn (`list_tool_names()`
includes it; a channel turn never creates a card, ADR-020), a person on
the web (`origin=human`), and an owner-approved flow version through an
`approval` step only (`origin=flow`, every argument a literal). An agent,
the harness, the CLI or any other origin/channel is refused
(`request_origins`, `request_channels`); a delegate child (D7) can never
reach it (it is no read tool, and the child's tool list is closed). The run
never happens inside an unattended run (`deny_if_unattended`): a flow only
**proposes** it.

Refused before a card exists (`clean_arguments`): another language, empty
or oversized code, control characters other than tab/newline/form feed,
any invisible format character in the code (bidi overrides, zero-width
characters -- what the owner reads is what runs), an input that is not
JSON, too large, or holds NUL or a bidi control; the runner unconfigured
(`not_configured`); another workspace kind or another person.

The card's life (the `browser_act` pattern):

1. **Request** (`precheck_request` + `prepare_payload`, no network): the
   stored snapshot is built here, wholesale (arguments, their sha256, the
   code's and the input's sha256).
2. **Approval** (`create_execution`, inside the decision's transaction):
   the snapshot is checked again; a tampered snapshot ends the run
   `failed` right there.
3. **Execution** (`sandbox.tasks.run_code_run`, the worker): claims the
   `pending` row and sends exactly the snapshot to the runner **once**.
   Never retried, no replay: a refusal before the job could start is
   `failed`; a lost answer after the request went out is
   `unknown_outcome`; a worker lost mid-run is `unknown_outcome`
   (`recover_runs`).

**Results** (exit code, duration, stdout/stderr at most 16 KB each) are
stored on `CodeRun` and shown to the owner on the card
(`describe_execution`) and `/approvals` only: no follow-up message, no
model text (`sandbox` cannot import `assistant`, and a gated dispatch runs
outside the turn that proposed it). Every terminal outcome is audited
`sandbox.code_run` with closed codes, sizes and hashes -- never the code,
the input or the output.
"""

import hashlib
import json
import logging
import unicodedata
from datetime import timedelta

from django.conf import settings
from django.db import transaction
from django.utils import timezone
from rest_framework import serializers

from audit.models import AuditLog
from audit.services import record_audit
from core.unattended import deny_if_unattended
from sandbox import runner
from sandbox.docker import code_runner as rules
from sandbox.models import CodeRun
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

TOOL_NAME = "code_run"
LANGUAGES = rules.LANGUAGES
MAX_CODE_CHARS = rules.MAX_CODE_CHARS
MAX_INPUT_BYTES = rules.MAX_INPUT_BYTES
INPUT_DISPLAY_CHARS = 4000
PENDING_REDISPATCH_AFTER = timedelta(seconds=60)
RUNNING_LOST_AFTER = timedelta(minutes=5)

Status = CodeRun.Status

# Closed outcome codes set here (the runner's own are `rules.OUTCOMES`).
DONE = "done"
SNAPSHOT_CHANGED = "snapshot_changed"
WORKER_LOST = "worker_lost"
UNKNOWN = "unknown"
RUNNER_CODES = frozenset(
    {
        "not_configured",
        "runner_unavailable",
        "busy",
        "jobs_not_clean",
        "refused",
        "unauthorized",
        "timeout",
        "transport_error",
        "runner_error",
        "protocol_error",
    }
)
OUTCOMES = frozenset(set(rules.OUTCOMES) | RUNNER_CODES | {SNAPSHOT_CHANGED, WORKER_LOST, UNKNOWN})

# Bidi controls (Trojan Source): refused in the input too.
_BIDI_CONTROLS = frozenset(
    "\u061c\u200e\u200f\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069"
)

DESCRIPTION = (
    "Run a short Python 3 program (standard library only, no network, no files, about 10 s "
    "of CPU and 256 MB of memory) once in Friday's sandbox, after the user approves the exact "
    "code on the web. `code` is the whole program; it prints its answer. `input_json` is "
    "optional JSON text the program reads as the global `INPUT` (parsed) or from stdin. "
    "The result is shown to the user on the approval card, not returned to you."
)

NOT_CONFIGURED_REPLY = (
    "Kod çalıştırma ortamı kurulu değil; önce `sandbox` profilini ve CODE_RUNNER_TOKEN'ı "
    "ayarla. Taslak oluşturmadım."
)
INVALID_REPLY = "Bu kodu çalıştırma kartına çeviremedim; taslak oluşturmadım."
NOT_ALLOWED_REPLY = "Kod yalnızca kişisel alanında ve yalnızca senin onayınla çalışır."


class CodeRunArgs(serializers.Serializer):
    language = serializers.ChoiceField(
        choices=list(LANGUAGES), default="python", help_text="Always `python`."
    )
    code = serializers.CharField(
        max_length=MAX_CODE_CHARS,
        trim_whitespace=False,
        help_text="The whole Python 3 program (standard library only; it prints its answer).",
    )
    input_json = serializers.CharField(
        required=False,
        allow_blank=True,
        trim_whitespace=False,
        help_text="Optional JSON text the program reads as `INPUT` or from stdin.",
    )


class RunRefused(ToolValidationError):
    """A refusal with a closed `code` (the message names only the code)."""

    def __init__(self, code):
        self.code = code
        super().__init__(f"This code run is refused ({code}).")


def canonical_json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def sha256_text(text) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def arguments_sha256(arguments):
    return sha256_text(canonical_json(arguments))


# Characters that render as nothing (or as a plain space) but are not one,
# beyond the format/separator categories: Hangul fillers (valid in Python
# identifiers), variation selectors, the combining grapheme joiner, the
# Mongolian free variation selectors, Khmer inherent vowels and the braille
# blank. Used for spoofing code that reads differently from what runs.
_INVISIBLE = (
    frozenset("\u115f\u1160\u3164\uffa0\u034f\u17b4\u17b5\u180b\u180c\u180d\u180f\u2800")
    | frozenset(chr(c) for c in range(0xFE00, 0xFE10))
    | frozenset(chr(c) for c in range(0xE0100, 0xE01F0))
)


def _code_refusal(code) -> str | None:
    if not code.strip():
        return "invalid_arguments"
    for ch in code:
        if ch in "\n\r\t\x0c ":
            continue
        category = unicodedata.category(ch)
        if category in ("Cc", "Cs"):
            return "control_characters"
        # Format, separator, private-use and unassigned characters, every
        # space but the ASCII one (a no-break space looks like a space but
        # is not one), and the invisible letters/marks above.
        if category in ("Cf", "Zl", "Zp", "Zs", "Co", "Cn") or ch in _INVISIBLE:
            return "invisible_characters"
    return None


def _input_refusal(text) -> str | None:
    if len(text.encode("utf-8")) > MAX_INPUT_BYTES:
        return "input_too_large"
    if "\x00" in text or any(ch in _BIDI_CONTROLS for ch in text):
        return "invisible_characters"
    if text:
        try:
            json.loads(text)
        except ValueError:
            return "input_not_json"
    return None


def clean_arguments(payload):
    """The normalized arguments `{"language", "code", "input_json"}`, or
    `RunRefused(code)` / `ToolValidationError` (field names only -- the
    rejected values are the caller's data)."""
    arguments = (payload or {}).get("arguments")
    if not isinstance(arguments, dict):
        raise ToolValidationError("payload.arguments must be an object.")
    unknown = set(arguments) - {"language", "code", "input_json"}
    if unknown:
        raise ToolValidationError(f"Unknown arguments: {', '.join(sorted(unknown))}.")
    for name in ("language", "code", "input_json"):
        if name in arguments and not isinstance(arguments[name], str):
            # No coercion: a number is not code.
            raise ToolValidationError(f"Invalid arguments: {name}.")
    serializer = CodeRunArgs(data=arguments)
    if not serializer.is_valid():
        raise ToolValidationError(f"Invalid arguments: {', '.join(sorted(serializer.errors))}.")
    data = serializer.validated_data
    code = data["code"]
    text = data.get("input_json", "") or ""
    refusal = _code_refusal(code) or _input_refusal(text)
    if refusal is not None:
        raise RunRefused(refusal)
    return {"language": data["language"], "code": code, "input_json": text}


def _check_workspace(workspace, actor=None):
    if workspace is None or workspace.type != Workspace.Type.PERSONAL:
        raise RunRefused("not_allowed")
    if actor is not None and (getattr(actor, "pk", None) is None or workspace.owner_id != actor.pk):
        # The owner's own sandbox: no other member proposes.
        raise RunRefused("not_allowed")
    if not runner.configured():
        raise RunRefused("not_configured")


# --- request ---


def precheck_request(workspace, actor, payload):
    """`ToolSpec.precheck_request`: the personal workspace's owner, a
    configured runner, valid arguments. Returns the arguments' sha256,
    which `prepare_payload` re-checks inside the transaction."""
    _check_workspace(workspace, actor)
    return arguments_sha256(clean_arguments(payload))


def prepare_payload(workspace, payload, *, precheck):
    """`ToolSpec.prepare_payload`: the stored snapshot, built wholesale."""
    # Preparing a card is not a run: inside an unattended run only exactly
    # this gate an owner-approved flow version may propose is allowed.
    deny_if_unattended("approval_request", subject=TOOL_NAME)
    _check_workspace(workspace)
    arguments = clean_arguments(payload)
    digest = arguments_sha256(arguments)
    if digest != precheck:
        raise RunRefused(SNAPSHOT_CHANGED)
    return {
        "tool": TOOL_NAME,
        "arguments": arguments,
        "arguments_sha256": digest,
        "code_sha256": sha256_text(arguments["code"]),
        "input_sha256": sha256_text(arguments["input_json"]),
    }


def describe_request(approval_request):
    """The decision dialog, from the snapshot only: the full code, the
    input (display capped, full sha256) and the limits."""
    payload = approval_request.payload or {}
    arguments = payload.get("arguments") or {}
    code = str(arguments.get("code", ""))
    text = str(arguments.get("input_json", ""))
    return {
        "kind": "code_run",
        "tool": TOOL_NAME,
        "tool_description": (
            "Bu Python kodunu Friday'in ağ bağlantısı olmayan kum havuzunda bir kez çalıştırır; "
            "sonucu yalnızca bu kartta görürsün."
        ),
        "language": str(arguments.get("language", "")),
        "code": code,
        "code_lines": code.count("\n") + 1 if code else 0,
        "code_sha256": payload.get("code_sha256", ""),
        "input_json": text[:INPUT_DISPLAY_CHARS],
        "input_chars": len(text),
        "input_truncated": len(text) > INPUT_DISPLAY_CHARS,
        "input_sha256": payload.get("input_sha256", ""),
        "arguments_sha256": payload.get("arguments_sha256", ""),
        "limits": {
            "cpu_seconds": rules.CPU_SECONDS,
            "wall_seconds": rules.WALL_SECONDS,
            "memory_mb": rules.ADDRESS_SPACE_BYTES // (1024 * 1024),
            "output_kb": rules.MAX_OUTPUT_BYTES // 1024,
            "network": False,
        },
    }


def describe_execution(approval_request):
    """The result, for the owner on the card only (never a model)."""
    run = CodeRun.objects.filter(approval_request=approval_request).first()
    if run is None:
        return None
    return {
        "status": run.status,
        # The connector-write shape (`error_type`) for the generic UI bits.
        "error_type": "" if run.outcome == DONE else run.outcome,
        "outcome": run.outcome,
        "exit_code": run.exit_code,
        "stdout": run.stdout,
        "stderr": run.stderr,
        "stdout_truncated": run.stdout_truncated,
        "stderr_truncated": run.stderr_truncated,
        "duration_ms": run.duration_ms,
        "started_at": run.started_at.isoformat() if run.started_at else None,
        "finished_at": run.finished_at.isoformat() if run.finished_at else None,
    }


# --- approval ---


def authorize_decision(approval_request, actor):
    """`ToolSpec.authorize_decision`: only the personal workspace's owner
    approves a run in their sandbox (an admin of it is refused, 403)."""
    if approval_request.workspace.owner_id != getattr(actor, "pk", None):
        raise ToolDecisionForbidden("Only the owner of this workspace may approve a code run.")


def snapshot_refusal(payload, workspace):
    """Why the stored card can no longer run (a closed code), or None."""
    arguments = payload.get("arguments") or {}
    if payload.get("tool") != TOOL_NAME or payload.get("arguments_sha256") != arguments_sha256(
        arguments
    ):
        return SNAPSHOT_CHANGED
    try:
        clean = clean_arguments({"arguments": arguments})
    except ToolValidationError:
        return SNAPSHOT_CHANGED
    if clean != arguments or payload.get("code_sha256") != sha256_text(clean["code"]):
        return SNAPSHOT_CHANGED
    if workspace.type != Workspace.Type.PERSONAL:
        return SNAPSHOT_CHANGED
    return None


def create_execution(approval_request):
    """`ToolSpec.create_execution`, inside the approval's transaction. A
    snapshot that no longer holds ends the run `failed` right here: the
    decision stands and nothing is ever sent to the runner."""
    payload = approval_request.payload or {}
    run = CodeRun.objects.create(
        workspace=approval_request.workspace,
        approval_request=approval_request,
        code_sha256=str(payload.get("code_sha256", ""))[:64],
    )
    refusal = snapshot_refusal(payload, approval_request.workspace)
    if refusal is not None:
        _finalize(run, status=Status.FAILED, outcome=refusal)
    return str(run.pk)


def dispatch(run_id):
    """`ToolSpec.dispatch`; a broker failure never propagates (the sweep
    re-publishes a `pending` row -- never a `running` one)."""
    from sandbox.tasks import run_code_run

    if settings.CELERY_TASK_ALWAYS_EAGER:
        run_code_run.delay(run_id)
        return
    try:
        run_code_run.delay(run_id)
    except Exception:
        logger.exception("Failed to publish code run %s to the broker", run_id)


# --- execution ---


def _claim(run_id):
    """`pending` -> `running` (sets `started_at`: from here the run is never
    started again). A refusal found here finalizes the row, returns None."""
    with transaction.atomic():
        row = (
            CodeRun.objects.select_for_update(skip_locked=True, of=("self",))
            .select_related("approval_request", "workspace")
            .filter(pk=run_id, status=Status.PENDING)
            .first()
        )
        if row is None:
            return None
        payload = row.approval_request.payload or {}
        refusal = snapshot_refusal(payload, row.workspace)
        if refusal is not None:
            _finalize(row, status=Status.FAILED, outcome=refusal)
            return None
        row.status = Status.RUNNING
        row.started_at = timezone.now()
        row.save(update_fields=["status", "started_at", "updated_at"])
        return row, payload["arguments"]


def run(run_id):
    """Run one approved card's code, at most once. Never inside an
    unattended run (ADR-019: a flow only proposes the card; even an
    allowlisted `("approval_request", "code_run")` never covers the run)."""
    deny_if_unattended("code_run", subject=None)
    claimed = _claim(run_id)
    if claimed is None:
        return None
    row, arguments = claimed
    try:
        result = runner.run(
            language=arguments["language"],
            code=arguments["code"],
            input_json=arguments["input_json"],
        )
    except runner.RunnerError as exc:
        code = exc.code if exc.code in OUTCOMES else UNKNOWN
        return _finalize_running(
            row, status=Status.UNKNOWN_OUTCOME if exc.sent else Status.FAILED, outcome=code
        )
    except Exception as exc:  # noqa: BLE001 -- whether the job ran is unknown
        logger.error("code run failed: %s", type(exc).__name__)
        return _finalize_running(row, status=Status.UNKNOWN_OUTCOME, outcome=UNKNOWN)
    return _finalize_running(
        row,
        status=Status.SUCCEEDED if result.outcome == DONE else Status.FAILED,
        outcome=result.outcome,
        result=result,
    )


def _finalize_running(row, **outcome):
    with transaction.atomic():
        locked = (
            CodeRun.objects.select_for_update(of=("self",))
            .select_related("approval_request", "workspace")
            .filter(pk=row.pk, status=Status.RUNNING)
            .first()
        )
        if locked is None:
            return None
        _finalize(locked, **outcome)
    return outcome["status"]


def _finalize(row, *, status, outcome, result=None):
    """Terminal write and its `sandbox.code_run` audit row: closed codes,
    sizes and hashes -- never the code, the input or the output."""
    row.status = status
    row.outcome = outcome
    if result is not None:
        row.exit_code = result.exit_code
        row.stdout = result.stdout
        row.stderr = result.stderr
        row.stdout_truncated = result.stdout_truncated
        row.stderr_truncated = result.stderr_truncated
        row.duration_ms = result.duration_ms
    row.finished_at = timezone.now()
    row.save(
        update_fields=[
            "status",
            "outcome",
            "exit_code",
            "stdout",
            "stderr",
            "stdout_truncated",
            "stderr_truncated",
            "duration_ms",
            "finished_at",
            "updated_at",
        ]
    )
    payload = row.approval_request.payload or {}
    arguments = payload.get("arguments") or {}
    record_audit(
        action="sandbox.code_run",
        actor=None,
        actor_type=AuditLog.ActorType.SYSTEM,
        workspace=row.workspace,
        resource=row,
        metadata={
            "approval_request": str(row.approval_request_id),
            "language": str(arguments.get("language", ""))[:10],
            "status": str(status),
            "outcome": outcome,
            "exit_code": row.exit_code,
            "duration_ms": row.duration_ms,
            "code_chars": len(str(arguments.get("code", ""))),
            "input_chars": len(str(arguments.get("input_json", ""))),
            "stdout_bytes": len(row.stdout.encode("utf-8")),
            "stderr_bytes": len(row.stderr.encode("utf-8")),
            "stdout_truncated": row.stdout_truncated,
            "stderr_truncated": row.stderr_truncated,
            "code_sha256": str(payload.get("code_sha256", ""))[:64],
            "input_sha256": str(payload.get("input_sha256", ""))[:64],
            "arguments_sha256": str(payload.get("arguments_sha256", ""))[:64],
        },
    )
    if status != Status.SUCCEEDED:
        logger.warning("code run not completed: status=%s outcome=%s", status, outcome)


def recover_runs(now=None):
    """The sweep: re-publish `pending` rows whose dispatch was lost; move a
    `running` row whose worker was lost to `unknown_outcome` (never run
    again). Returns `(redispatched, lost)`."""
    now = now or timezone.now()
    lost = 0
    stale = list(
        CodeRun.objects.filter(
            status=Status.RUNNING, started_at__lt=now - RUNNING_LOST_AFTER
        ).values_list("pk", flat=True)
    )
    for run_id in stale:
        with transaction.atomic():
            row = (
                CodeRun.objects.select_for_update(skip_locked=True, of=("self",))
                .select_related("approval_request", "workspace")
                .filter(pk=run_id, status=Status.RUNNING)
                .first()
            )
            if row is None:
                continue
            _finalize(row, status=Status.UNKNOWN_OUTCOME, outcome=WORKER_LOST)
            lost += 1
    pending = list(
        CodeRun.objects.filter(
            status=Status.PENDING, created_at__lt=now - PENDING_REDISPATCH_AFTER
        ).values_list("pk", flat=True)[:100]
    )
    for run_id in pending:
        dispatch(str(run_id))
    return len(pending), lost


# --- the chat router's draft check (through `tools.home_ports`) ---


def draft_check(*, workspace, actor, arguments, source_text):
    """Before a router draft exists: the arguments, the owner's personal
    workspace and a configured runner. `None` = the draft may be shown;
    otherwise Friday's own refusal text (never model or runner text)."""
    try:
        clean_arguments({"arguments": arguments})
    except ToolValidationError:
        return INVALID_REPLY
    try:
        _check_workspace(workspace, actor)
    except RunRefused as exc:
        return NOT_CONFIGURED_REPLY if exc.code == "not_configured" else NOT_ALLOWED_REPLY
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
        # Audit-worthy, not memory-worthy (like `browser_act`).
        records_work_log=False,
        label="Kod çalıştırma",
        draft_arguments=DraftArguments(
            description=DESCRIPTION,
            argument_serializer=CodeRunArgs,
            data_class=DATA_CLASS_FIRM,
        ),
        # ADR-019 decision 3: a flow's approval step fills every argument
        # with a literal (the code that runs is the code the owner approved
        # in the flow version).
        destination_fields=None,
        # D8: proposed by a person (web) or an approved flow's approval
        # step only -- never by an agent, the harness or over the CLI.
        request_origins=frozenset({"human", "flow"}),
        request_channels=frozenset({"web", "system"}),
    )


def register():
    from tools.home_ports import register_draft_check

    if get_tool(TOOL_NAME) is None:
        register_tool(build_spec())
    register_draft_check(TOOL_NAME, draft_check)


def unregister():
    """Test-only."""
    from tools.home_ports import unregister_draft_check

    unregister_tool(TOOL_NAME)
    unregister_draft_check(TOOL_NAME)
