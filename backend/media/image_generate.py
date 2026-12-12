"""`image_generate` -- one image, generated once after the owner approves the
exact prompt (Phase 19 D7, ADR-023 decision 7; the `code_run` pattern).

`media` registers this gated tool into `tools.registry` at startup
(`MediaConfig.ready`); `tools` and `approvals` never import `media` (only
`tools.purge` does, for the `image_ids` key). The card holds `prompt` (at
most `MAX_PROMPT_CHARS`; control and invisible format characters refused --
what the owner reads is what is sent), `size` (the closed `IMAGE_SIZES`) and
`provider_class`: `local` (default: `local_only=True`, the call can never
leave the Mac) or `any` (offered only while an active, keyed cloud image row
exists). The decision dialog shows the exact prompt, the size, the provider
class, the ceiling-based estimated cost of the dearest eligible candidate
and what is left of the month's `image` budget. Decided on `/approvals` over
the web only and only by the personal workspace's owner
(`authorize_decision`).

Who may propose it: the chat router from a web turn (its draft serializer
offers only `prompt` and `size`, so a chat card is always `local` -- `media`
cannot see a conversation's personal-data flag, so it never lets a chat
draft choose a cloud row), a person on the web (`origin=human`: the `/media`
form, which may choose `any`) and an owner-approved flow version's
`approval` step (`origin=flow`, every argument a literal). Channels, voice,
agents, delegates, the harness, the CLI and MCP are refused
(`request_origins`, `request_channels`). Personal workspace only in v1. The
generation never runs inside an unattended run: a flow only proposes.

Refused before a card exists: invalid arguments, another workspace kind or
person, no eligible provider for the class (`no_provider`), the workspace's
image storage at its cap (`storage_full`: Friday never deletes to make
room) or `IMAGE_MAX_PER_DAY` images generated today (`daily_limit`, checked
again when the job runs).

The card's life:

1. **Request** (`precheck_request` + `prepare_payload`, no network): the
   stored snapshot (arguments, their sha256, the prompt's sha256).
2. **Approval** (`create_execution`, inside the decision's transaction):
   an `ImageJob`; a snapshot that no longer holds ends it `failed`.
3. **Execution** (`media.tasks.run_image_job`, the worker): claims the
   `pending` job once, re-checks the storage cap, calls
   `InferenceGateway.generate_image` (`personal_data` and `local_only` for a
   `local` card), checks and stores the image. No replay: a worker lost
   mid-run is `unknown_outcome` (`recover_jobs`).

The image reaches the owner on the card (`describe_execution`) and `/media`
only -- never a model, never a channel. Audit:
`media.image_requested/generated/failed` with job id, size, sha256, provider
name, cost, `reference_sha256` and closed outcome codes -- never the prompt
or the bytes.

**Reference picture** (Phase 7b D10, ADR-027 decision 6): an optional
`reference_image` argument (a live `media.ImageReference` id of the same
workspace, stored by `services.store_reference`). `clean_arguments` OMITS
the key when it is absent, so the cleaned arguments of every card made
before it existed are unchanged and still pass `snapshot_refusal`. The
snapshot binds it by id (`arguments_sha256`) and by `reference_sha256` (the
payload); a reference that is gone, trashed or whose sha256 differs ends the
job `snapshot_changed`. Only the human web path may name one:
`ImageDraftArgs` (the chat router, and so a flow step's declared surface)
never offers it, and a card prepared inside an unattended context (a flow's
approval step) naming it is refused `reference_not_allowed`. A missing,
trashed or foreign reference is refused `reference_unavailable` before a
card exists; with no reference-capable row for the class, `no_provider`.
The job keeps the reference by `SET_NULL` plus its sha256, and `run()`
hands the picture to `generate_image(reference_image=...)` (the gateway
picks only `supports_image_reference` rows).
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

from ai_core import images as image_checks
from ai_core import vision
from ai_core.exceptions import BudgetExceeded, GatewayError, NoProviderAvailable
from audit.models import AuditLog
from audit.services import record_audit
from core import unattended
from core.unattended import deny_if_unattended
from media import services
from media.models import GeneratedImage, ImageJob
from tools.registry import (
    DATA_CLASS_PERSONAL,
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

TOOL_NAME = "image_generate"
PURPOSE = "image.generate"
MAX_PROMPT_CHARS = 1000
PENDING_REDISPATCH_AFTER = timedelta(seconds=60)
RUNNING_LOST_AFTER = timedelta(minutes=10)

Status = ImageJob.Status
LOCAL = ImageJob.ProviderClass.LOCAL
ANY = ImageJob.ProviderClass.ANY

# Closed outcome codes.
DONE = "done"
SNAPSHOT_CHANGED = "snapshot_changed"
BUDGET_EXCEEDED = "budget_exceeded"
STORAGE_FULL = "storage_full"
DAILY_LIMIT = "daily_limit"
NO_PROVIDER = "no_provider"
INVALID_OUTPUT = "invalid_output"
PROVIDER_ERROR = "provider_error"
WORKER_LOST = "worker_lost"
UNKNOWN = "unknown"
# Phase 7b D10: closed refusal codes of a card naming a reference picture
# (raised before a card exists, never a job outcome).
REFERENCE_UNAVAILABLE = "reference_unavailable"
REFERENCE_NOT_ALLOWED = "reference_not_allowed"
OUTCOMES = frozenset(
    {
        DONE,
        SNAPSHOT_CHANGED,
        BUDGET_EXCEEDED,
        STORAGE_FULL,
        DAILY_LIMIT,
        NO_PROVIDER,
        INVALID_OUTPUT,
        PROVIDER_ERROR,
        WORKER_LOST,
        UNKNOWN,
    }
)

DESCRIPTION = (
    "Generate one image from a text prompt, once, after the user approves the exact prompt on "
    "the web. `prompt` is the full image description (at most 1000 characters). `size` is one "
    "of 512x512, 1024x1024, 1024x1536, 1536x1024. The image is shown to the user on the "
    "approval card and the /media page, not returned to you."
)


def _sizes():
    return list(getattr(settings, "IMAGE_SIZES", ()) or ())


def _default_size():
    return getattr(settings, "IMAGE_DEFAULT_SIZE", "1024x1024")


class ImageGenerateArgs(serializers.Serializer):
    prompt = serializers.CharField(
        max_length=MAX_PROMPT_CHARS,
        trim_whitespace=False,
        help_text="The full image description, in the user's own words.",
    )
    size = serializers.ChoiceField(choices=[], required=False, help_text="WIDTHxHEIGHT.")
    provider_class = serializers.ChoiceField(
        choices=[LOCAL, ANY], required=False, help_text="`local` (default) or `any`."
    )
    # Phase 7b D10: the human web path only (never in `ImageDraftArgs`).
    reference_image = serializers.UUIDField(
        required=False, help_text="A live reference image id of this workspace."
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["size"].choices = _sizes()


class ImageDraftArgs(serializers.Serializer):
    """The chat router's draft: prompt and size only (a chat card is always
    `local`)."""

    prompt = serializers.CharField(max_length=MAX_PROMPT_CHARS, trim_whitespace=False)
    size = serializers.ChoiceField(choices=[], required=False)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["size"].choices = _sizes()


class ImageRefused(ToolValidationError):
    """A refusal with a closed `code` (the message names only the code)."""

    def __init__(self, code):
        self.code = code
        super().__init__(f"This image card is refused ({code}).")


def canonical_json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def sha256_text(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def arguments_sha256(arguments):
    return sha256_text(canonical_json(arguments))


# Characters that render as nothing (or as a plain space) but are not one
# (the `code_run` rule): Hangul fillers, variation selectors, the combining
# grapheme joiner, Mongolian free variation selectors, Khmer inherent vowels
# and the braille blank.
_INVISIBLE = (
    frozenset("ᅟᅠㅤﾠ͏឴឵᠋᠌᠍᠏⠀")
    | frozenset(chr(c) for c in range(0xFE00, 0xFE10))
    | frozenset(chr(c) for c in range(0xE0100, 0xE01F0))
)


def prompt_refusal(prompt):
    if not prompt.strip():
        return "invalid_arguments"
    for ch in prompt:
        if ch in "\n\t ":
            continue
        category = unicodedata.category(ch)
        if category in ("Cc", "Cs"):
            return "control_characters"
        if category in ("Cf", "Zl", "Zp", "Zs", "Co", "Cn") or ch in _INVISIBLE:
            return "invisible_characters"
    return None


_ARGUMENTS = ("prompt", "size", "provider_class", "reference_image")


def clean_arguments(payload):
    """`{"prompt", "size", "provider_class"}` plus `reference_image` (a
    canonical UUID string) only when given -- never `"reference_image":
    None`, so a card made before the key existed cleans to exactly its
    stored arguments -- or `ImageRefused(code)` / `ToolValidationError`
    (field names only -- the values are the owner's)."""
    arguments = (payload or {}).get("arguments")
    if not isinstance(arguments, dict):
        raise ToolValidationError("payload.arguments must be an object.")
    unknown = set(arguments) - set(_ARGUMENTS)
    if unknown:
        raise ToolValidationError(f"Unknown arguments: {', '.join(sorted(unknown))}.")
    for name in _ARGUMENTS:
        if name in arguments and not isinstance(arguments[name], str):
            raise ToolValidationError(f"Invalid arguments: {name}.")
    serializer = ImageGenerateArgs(data=arguments)
    if not serializer.is_valid():
        raise ToolValidationError(f"Invalid arguments: {', '.join(sorted(serializer.errors))}.")
    data = serializer.validated_data
    refusal = prompt_refusal(data["prompt"])
    if refusal is not None:
        raise ImageRefused(refusal)
    clean = {
        "prompt": data["prompt"],
        "size": data.get("size") or _default_size(),
        "provider_class": data.get("provider_class") or LOCAL,
    }
    if data.get("reference_image") is not None:
        clean["reference_image"] = str(data["reference_image"])
    return clean


def _reference_of(workspace, arguments):
    """The live reference the cleaned `arguments` name (bytes deferred), or
    None when they name none; `ImageRefused(reference_not_allowed)` inside
    an unattended context, `ImageRefused(reference_unavailable)` for a
    missing, trashed or foreign one."""
    if "reference_image" not in arguments:
        return None
    if unattended.current() is not None:
        raise ImageRefused(REFERENCE_NOT_ALLOWED)
    reference = services.live_reference(workspace, arguments["reference_image"])
    if reference is None:
        raise ImageRefused(REFERENCE_UNAVAILABLE)
    return reference


def _check_workspace(workspace, actor=None):
    if workspace is None or workspace.type != Workspace.Type.PERSONAL:
        raise ImageRefused("not_allowed")
    if actor is not None and (getattr(actor, "pk", None) is None or workspace.owner_id != actor.pk):
        raise ImageRefused("not_allowed")


def _check_capacity(workspace):
    if services.storage_used(workspace) >= services.storage_max_bytes():
        raise ImageRefused(STORAGE_FULL)
    if services.images_today(workspace) >= int(settings.IMAGE_MAX_PER_DAY):
        raise ImageRefused(DAILY_LIMIT)


def _check_provider(arguments):
    reference = "reference_image" in arguments
    if not services.candidates(arguments["provider_class"], reference=reference):
        raise ImageRefused(NO_PROVIDER)


# --- request ---


def precheck_request(workspace, actor, payload):
    _check_workspace(workspace, actor)
    arguments = clean_arguments(payload)
    _reference_of(workspace, arguments)
    _check_provider(arguments)
    _check_capacity(workspace)
    return arguments_sha256(arguments)


def prepare_payload(workspace, payload, *, precheck):
    # Preparing a card is not a run: inside an unattended run only exactly
    # this gate an owner-approved flow version may propose is allowed.
    deny_if_unattended("approval_request", subject=TOOL_NAME)
    _check_workspace(workspace)
    arguments = clean_arguments(payload)
    digest = arguments_sha256(arguments)
    if digest != precheck:
        raise ImageRefused(SNAPSHOT_CHANGED)
    # Phase 7b D10: a flow's approval step (the only unattended caller)
    # never names a reference; the human web path binds its sha256.
    reference = _reference_of(workspace, arguments)
    _check_capacity(workspace)
    snapshot = {
        "tool": TOOL_NAME,
        "arguments": arguments,
        "arguments_sha256": digest,
        "prompt_sha256": sha256_text(arguments["prompt"]),
    }
    if reference is not None:
        snapshot["reference_sha256"] = reference.sha256
    return snapshot


def describe_request(approval_request):
    """The decision dialog, from the snapshot plus live estimates: the exact
    prompt, size, provider class, the eligible candidates, the dearest
    candidate's ceiling-based estimate and the `image` budget left."""
    payload = approval_request.payload or {}
    arguments = payload.get("arguments") or {}
    prompt = str(arguments.get("prompt", ""))
    provider_class = str(arguments.get("provider_class", LOCAL))
    reference_id = arguments.get("reference_image")
    rows = services.candidates(provider_class, reference=reference_id is not None)
    reference = None
    if reference_id is not None:
        row = services.live_reference(approval_request.workspace, reference_id)
        live = row is not None and row.sha256 == payload.get("reference_sha256")
        reference = {
            "id": str(reference_id),
            "available": live,
            "content_type": row.content_type if live else "",
            "width": row.width if live else None,
            "height": row.height if live else None,
            "size": row.size if live else None,
        }
    return {
        "kind": TOOL_NAME,
        "tool": TOOL_NAME,
        "tool_description": (
            "Bu açıklamadan bir görsel üretir; görseli yalnızca bu kartta ve Görseller "
            "sayfasında görürsün."
        ),
        "prompt": prompt,
        "prompt_chars": len(prompt),
        "prompt_sha256": payload.get("prompt_sha256", ""),
        "size": str(arguments.get("size", "")),
        "provider_class": provider_class,
        "provider_class_label": (
            "Yalnızca yerel" if provider_class == LOCAL else "Bulut dahil (OpenRouter)"
        ),
        "candidates": [row.name for row in rows],
        "estimated_cost_usd": str(services.estimate(rows)),
        "budget": services.budget_summary(),
        "storage": services.storage_summary(approval_request.workspace),
        # Phase 7b D10: the reference picture the owner approves with the
        # prompt (shown on the card through the owner-only reference route).
        "reference_image_id": str(reference_id) if reference_id is not None else None,
        "reference_image": reference,
    }


def describe_execution(approval_request):
    """The result, for the owner on the card only (never a model)."""
    job = ImageJob.objects.filter(approval_request=approval_request).first()
    if job is None:
        return None
    image = GeneratedImage.all_objects.filter(job=job).defer("image").order_by("created_at").first()
    return _execution(job, image)


def describe_executions(approval_requests):
    """`describe_execution` for many cards in two queries: `{card pk:
    execution}`; a card with no job is absent."""
    ids = [card.pk for card in approval_requests if card is not None]
    if not ids:
        return {}
    jobs = list(ImageJob.objects.filter(approval_request_id__in=ids))
    first_image = {}
    images = (
        GeneratedImage.all_objects.filter(job__in=jobs)
        .defer("image")
        .order_by("job_id", "created_at")
    )
    for image in images:
        first_image.setdefault(image.job_id, image)
    return {job.approval_request_id: _execution(job, first_image.get(job.pk)) for job in jobs}


def _execution(job, image):
    return {
        "status": job.status,
        "error_type": "" if job.outcome == DONE else job.outcome,
        "outcome": job.outcome,
        "image_id": str(image.pk) if image is not None else None,
        "width": image.width if image is not None else None,
        "height": image.height if image is not None else None,
        "content_type": image.content_type if image is not None else "",
        "trashed": bool(image is not None and image.deleted_at is not None),
        "provider": job.provider,
        "cost": str(job.cost),
        "started_at": job.started_at.isoformat() if job.started_at else None,
        "finished_at": job.finished_at.isoformat() if job.finished_at else None,
    }


# --- approval ---


def authorize_decision(approval_request, actor):
    if approval_request.workspace.owner_id != getattr(actor, "pk", None):
        raise ToolDecisionForbidden("Only the owner of this workspace may approve an image.")


def snapshot_refusal(payload, workspace):
    arguments = payload.get("arguments") or {}
    if payload.get("tool") != TOOL_NAME or payload.get("arguments_sha256") != arguments_sha256(
        arguments
    ):
        return SNAPSHOT_CHANGED
    try:
        clean = clean_arguments({"arguments": arguments})
    except ToolValidationError:
        return SNAPSHOT_CHANGED
    if clean != arguments or payload.get("prompt_sha256") != sha256_text(clean["prompt"]):
        return SNAPSHOT_CHANGED
    if workspace.type != Workspace.Type.PERSONAL:
        return SNAPSHOT_CHANGED
    # Phase 7b D10: the reference is bound by id and sha256; one that is
    # gone, trashed or changed -- or a sha256 with no reference -- refuses.
    if "reference_image" in clean:
        reference = services.live_reference(workspace, clean["reference_image"])
        if reference is None or reference.sha256 != payload.get("reference_sha256"):
            return SNAPSHOT_CHANGED
    elif "reference_sha256" in payload:
        return SNAPSHOT_CHANGED
    return None


def create_execution(approval_request):
    payload = approval_request.payload or {}
    arguments = payload.get("arguments") or {}
    provider_class = arguments.get("provider_class")
    reference = None
    if "reference_image" in arguments:
        reference = services.live_reference(
            approval_request.workspace, arguments["reference_image"]
        )
    job = ImageJob.objects.create(
        workspace=approval_request.workspace,
        approval_request=approval_request,
        size=str(arguments.get("size", ""))[:16],
        provider_class=provider_class if provider_class in (LOCAL, ANY) else LOCAL,
        prompt_sha256=str(payload.get("prompt_sha256", ""))[:64],
        reference=reference,
        reference_sha256=str(payload.get("reference_sha256", "") or "")[:64],
    )
    _audit(job, "media.image_requested", outcome="queued")
    refusal = snapshot_refusal(payload, approval_request.workspace)
    if refusal is not None:
        _finalize(job, status=Status.FAILED, outcome=refusal)
    return str(job.pk)


def dispatch(job_id):
    """A broker failure never propagates (the sweep re-publishes a
    `pending` job -- never a `running` one)."""
    from media.tasks import run_image_job

    if settings.CELERY_TASK_ALWAYS_EAGER:
        run_image_job.delay(job_id)
        return
    try:
        run_image_job.delay(job_id)
    except Exception:
        logger.exception("Failed to publish image job %s to the broker", job_id)


# --- execution ---


def _claim(job_id):
    with transaction.atomic():
        job = (
            ImageJob.objects.select_for_update(skip_locked=True, of=("self",))
            .select_related("approval_request", "workspace")
            .filter(pk=job_id, status=Status.PENDING)
            .first()
        )
        if job is None:
            return None
        payload = job.approval_request.payload or {}
        refusal = snapshot_refusal(payload, job.workspace)
        if refusal is None and services.storage_used(job.workspace) >= (
            services.storage_max_bytes()
        ):
            refusal = STORAGE_FULL
        if refusal is None and services.images_today(job.workspace) >= int(
            settings.IMAGE_MAX_PER_DAY
        ):
            refusal = DAILY_LIMIT
        attachment = None
        if refusal is None:
            attachment, refusal = _reference_attachment(job.workspace, payload)
        if refusal is not None:
            _finalize(job, status=Status.FAILED, outcome=refusal)
            return None
        job.status = Status.RUNNING
        job.started_at = timezone.now()
        job.save(update_fields=["status", "started_at", "updated_at"])
        return job, payload["arguments"], attachment


def _reference_attachment(workspace, payload):
    """`(ImageAttachment | None, refusal | None)`: the bound reference's
    bytes, re-checked (`ai_core.vision.attachment_from_bytes`) and matched
    to the snapshot's sha256 -- anything else is `snapshot_changed`."""
    arguments = payload.get("arguments") or {}
    if "reference_image" not in arguments:
        return None, None
    row = services.live_reference(workspace, arguments["reference_image"], with_bytes=True)
    if row is None:
        return None, SNAPSHOT_CHANGED
    try:
        attachment = vision.attachment_from_bytes(bytes(row.image))
    except image_checks.InvalidImage:
        return None, SNAPSHOT_CHANGED
    if attachment.sha256 != payload.get("reference_sha256"):
        return None, SNAPSHOT_CHANGED
    return attachment, None


def run(job_id, *, gateway=None):
    """Generate one approved card's image, at most once. Never inside an
    unattended run (a flow only proposes the card)."""
    deny_if_unattended("image_generate", subject=None)
    claimed = _claim(job_id)
    if claimed is None:
        return None
    job, arguments, attachment = claimed
    local = arguments["provider_class"] == LOCAL
    if gateway is None:
        from ai_core.gateway import InferenceGateway

        gateway = InferenceGateway()
    # Passed only when set, so a gateway double without the keyword keeps
    # working for a card without a reference.
    extra = {"reference_image": attachment} if attachment is not None else {}
    try:
        result = gateway.generate_image(
            PURPOSE,
            arguments["prompt"],
            params={"size": arguments["size"], "n": 1},
            actor=job.approval_request.decided_by,
            workspace=job.workspace,
            personal_data=local,
            local_only=local,
            context_report={"image_job": str(job.pk)},
            **extra,
        )
    except BudgetExceeded:
        return _finalize_running(job, status=Status.FAILED, outcome=BUDGET_EXCEEDED)
    except NoProviderAvailable:
        return _finalize_running(job, status=Status.FAILED, outcome=NO_PROVIDER)
    except GatewayError as exc:
        outcome = INVALID_OUTPUT if exc.error_type == INVALID_OUTPUT else PROVIDER_ERROR
        return _finalize_running(job, status=Status.FAILED, outcome=outcome)
    except Exception as exc:  # noqa: BLE001 -- whether it was generated is unknown
        logger.error("image job failed: %s", type(exc).__name__)
        return _finalize_running(job, status=Status.UNKNOWN_OUTCOME, outcome=UNKNOWN)
    usage = result.usage
    provider_name = usage.provider.name if usage.provider_id else ""
    stored = []
    for raw, _info in result.images:
        try:
            # Defence in depth: the gateway checked it; check again here.
            info = image_checks.inspect(raw)
        except image_checks.InvalidImage:
            return _finalize_running(
                job,
                status=Status.FAILED,
                outcome=INVALID_OUTPUT,
                provider=provider_name,
                cost=usage.estimated_cost,
            )
        stored.append((raw, info))
    return _finalize_running(
        job,
        status=Status.SUCCEEDED,
        outcome=DONE,
        provider=provider_name,
        cost=usage.estimated_cost,
        images=stored,
    )


def _finalize_running(job, **outcome):
    with transaction.atomic():
        locked = (
            ImageJob.objects.select_for_update(of=("self",))
            .select_related("approval_request", "workspace")
            .filter(pk=job.pk, status=Status.RUNNING)
            .first()
        )
        if locked is None:
            return None
        _finalize(locked, **outcome)
    return outcome["status"]


def _finalize(job, *, status, outcome, provider="", cost=None, images=()):
    """Terminal write, the image rows and their audit rows: closed codes,
    sizes, sha256 and cost -- never the prompt or the bytes."""
    job.status = status
    job.outcome = outcome
    job.provider = str(provider or "")[:100]
    if cost is not None:
        job.cost = cost
    job.finished_at = timezone.now()
    job.save(update_fields=["status", "outcome", "provider", "cost", "finished_at", "updated_at"])
    for raw, info in images:
        image = GeneratedImage.objects.create(
            workspace=job.workspace,
            job=job,
            image=raw,
            content_type=info.content_type,
            width=info.width,
            height=info.height,
            size=info.size,
            sha256=hashlib.sha256(raw).hexdigest(),
            provider=job.provider,
            cost=job.cost,
        )
        _audit(job, "media.image_generated", outcome=outcome, image=image)
    if status != Status.SUCCEEDED:
        _audit(job, "media.image_failed", outcome=outcome)
        logger.warning("image job not completed: status=%s outcome=%s", status, outcome)


def _audit(job, action, *, outcome, image=None):
    metadata = {
        "job_id": str(job.pk),
        "approval_request": str(job.approval_request_id),
        "size": job.size,
        "provider_class": job.provider_class,
        "status": str(job.status),
        "outcome": outcome,
        "provider": job.provider,
        "cost": str(job.cost),
        # Phase 7b D17: the reference picture's sha256 ("" without one).
        "reference_sha256": job.reference_sha256,
    }
    if image is not None:
        metadata.update(
            {
                "image_id": str(image.pk),
                "sha256": image.sha256,
                "content_type": image.content_type,
                "width": image.width,
                "height": image.height,
                "bytes": image.size,
            }
        )
    record_audit(
        action=action,
        actor=None,
        actor_type=AuditLog.ActorType.SYSTEM,
        workspace=job.workspace,
        resource=image if image is not None else job,
        metadata=metadata,
    )


def recover_jobs(now=None):
    """The sweep: re-publish `pending` jobs whose dispatch was lost; a
    `running` job whose worker was lost becomes `unknown_outcome` (never
    run again). Returns `(redispatched, lost)`."""
    now = now or timezone.now()
    lost = 0
    stale = list(
        ImageJob.objects.filter(
            status=Status.RUNNING, started_at__lt=now - RUNNING_LOST_AFTER
        ).values_list("pk", flat=True)
    )
    for job_id in stale:
        with transaction.atomic():
            job = (
                ImageJob.objects.select_for_update(skip_locked=True, of=("self",))
                .select_related("approval_request", "workspace")
                .filter(pk=job_id, status=Status.RUNNING)
                .first()
            )
            if job is None:
                continue
            _finalize(job, status=Status.UNKNOWN_OUTCOME, outcome=WORKER_LOST)
            lost += 1
    pending = list(
        ImageJob.objects.filter(
            status=Status.PENDING, created_at__lt=now - PENDING_REDISPATCH_AFTER
        ).values_list("pk", flat=True)[:100]
    )
    for job_id in pending:
        dispatch(str(job_id))
    return len(pending), lost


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
        records_work_log=False,
        label="Görsel üretme",
        draft_arguments=DraftArguments(
            description=DESCRIPTION,
            argument_serializer=ImageDraftArgs,
            # The prompt may carry personal detail: the router's argument
            # extraction stays on personal-data-allowed (local) rows.
            data_class=DATA_CLASS_PERSONAL,
        ),
        # A flow's approval step fills every argument with a literal.
        destination_fields=None,
        # D7: proposed by a person (web) or an approved flow's approval step
        # only -- never by an agent, a delegate, the harness, a channel,
        # voice, the CLI or MCP.
        request_origins=frozenset({"human", "flow"}),
        request_channels=frozenset({"web", "system"}),
    )


def register():
    if get_tool(TOOL_NAME) is None:
        register_tool(build_spec())


def unregister():
    """Test-only."""
    unregister_tool(TOOL_NAME)
