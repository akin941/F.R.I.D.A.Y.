"""The owner-only, web-only `/skills` surface (Phase 12 D14, D20).

Default authentication (the trusted device's web session): a PAT, a node
secret or a node voice token is refused by authentication itself (401).
Permission classes refuse every other web principal (an agent, a member,
a non-owner: 403), and the services check the workspace owner over the
web again (`core.owner_web`). Workspaces, skills and versions are resolved
through `for_actor()`; another workspace's row is a 404.

- `GET  /api/v1/skills[?workspace=&status=]`
- `POST /api/v1/skills[?workspace=]` `{"text"}` -- owner-typed SKILL.md
- `POST /api/v1/skills/upload[?workspace=]` multipart `file` -- a SKILL.md
  or a .zip bundle (<= `SKILLS_BUNDLE_MAX_BYTES`, also on the body)
- `GET  /api/v1/skills/<id>` -- the skill and every version (full text)
- `POST /api/v1/skills/<id>/versions` `{"text"}` -- an edit = a new version
- `POST /api/v1/skills/<id>/archive`, `/restore`
- `POST /api/v1/skills/versions/<id>/approve` `{"sha256", "acknowledged_scan"?}`
- `POST /api/v1/skills/versions/<id>/edit-approve` `{"sha256", "text"}`

Phase 18 D2: every version payload carries its latest `scan`. A text the
scanner finds dangerous is 422 `skill.scan_dangerous` (with the findings;
nothing inserted). Approving a `warn` version without its scan id is 409
`skill.scan_unacknowledged` (`version_id`, `sha256`, `scan_id`, `scan`); a
`warn` edit-approve answers the same 409 for the new pending version.
- `POST /api/v1/skills/versions/<id>/reject` `{"sha256"?}`
- `GET  /api/v1/skills/curator[?workspace=]` -- the latest curator run and
  its open archive suggestions (D16)
- `POST /api/v1/skills/curator/dismiss` `{"run_id", "skill_id"}`
- `GET  /api/v1/skills/learn[?workspace=]` -- the latest `/öğren` jobs
- `POST /api/v1/skills/learn[?workspace=]` multipart `file` -- "Dosyadan
  öğren": one UTF-8 `.md`/`.txt` becomes a learn job (Phase 18 D4)

There is no delete (a 405) and no bulk endpoint: one item at a time.
"""

import uuid

from django.conf import settings
from django.db.models import Count, Q
from rest_framework import status
from rest_framework.parsers import FormParser, JSONParser, MultiPartParser
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from core.api_errors import service_error_response
from core.channels import request_channel
from core.permissions import IsOwner, IsWebChannel
from skills import ports, selectors, services
from skills.models import (
    InstructionSkill,
    InstructionSkillVersion,
    SkillCuratorRun,
    SkillLearnJob,
)
from skills.probes import open_archive_suggestions
from skills.serializers import (
    STATUSES,
    DecisionSerializer,
    DismissSuggestionSerializer,
    EditApproveSerializer,
    RejectSerializer,
    SkillTextSerializer,
    curator_run_payload,
    learn_job_payload,
    report_payload,
    scan_payload,
    skill_detail,
    skill_summary,
    suggestion_payload,
    version_payload,
)
from workspaces.models import Workspace

_PERMISSIONS = [IsAuthenticated, IsWebChannel, IsOwner]
# Multipart framing around the file itself.
_BODY_OVERHEAD_BYTES = 64 * 1024


def _workspace(request):
    raw = request.query_params.get("workspace")
    workspaces = Workspace.objects.for_actor(request.user)
    if raw:
        try:
            uuid.UUID(str(raw))
        except ValueError:
            return None
        return workspaces.filter(pk=raw).first()
    return (
        workspaces.filter(type=Workspace.Type.PERSONAL, owner=request.user)
        .order_by("created_at")
        .first()
    )


def _not_found():
    return Response(status=status.HTTP_404_NOT_FOUND)


def _unacknowledged(version, scan):
    """409 `skill.scan_unacknowledged`: the version (pending, kept) and the
    scan id the owner must acknowledge on approve."""
    exc = services.SkillScanUnacknowledged(version=version, scan=scan)
    response = service_error_response(exc, status.HTTP_409_CONFLICT)
    response.data.update(
        {
            "version_id": str(version.pk),
            "sha256": version.content_sha256,
            "scan_id": str(scan.pk),
            "scan": scan_payload(scan),
        }
    )
    return response


def _error(exc):
    if isinstance(exc, services.SkillPermissionDenied):
        return service_error_response(exc, status.HTTP_403_FORBIDDEN)
    if isinstance(exc, services.SkillScanDangerous):
        # Phase 18 D2: nothing was inserted; the owner sees why.
        response = service_error_response(exc, status.HTTP_422_UNPROCESSABLE_ENTITY)
        response.data["reason"] = exc.reason
        response.data["scan"] = report_payload(exc.report)
        return response
    if isinstance(exc, services.SkillScanUnacknowledged):
        return _unacknowledged(exc.version, exc.scan)
    response = service_error_response(exc, status.HTTP_400_BAD_REQUEST)
    reason = getattr(exc, "reason", "")
    if reason:
        response.data["reason"] = reason
    return response


def _owns(request, workspace):
    return workspace is not None and str(workspace.owner_id) == str(request.user.pk)


class SkillListView(APIView):
    permission_classes = _PERMISSIONS

    def get(self, request):
        workspace = _workspace(request)
        if not _owns(request, workspace):
            return _not_found()
        rows = selectors.skills_for(request.user, workspace).annotate(
            pending=Count(
                "versions",
                filter=Q(versions__decision=InstructionSkillVersion.Decision.PENDING),
            )
        )
        wanted = request.query_params.get("status")
        if wanted:
            if wanted not in STATUSES:
                return Response(
                    {"detail": "Unknown status.", "code": "invalid"},
                    status=status.HTTP_400_BAD_REQUEST,
                )
            rows = rows.filter(status=wanted)
        return Response(
            {
                "workspace": str(workspace.pk),
                "limits": {
                    "max_active": int(settings.SKILLS_MAX_ACTIVE),
                    "body_max_chars": int(settings.SKILLS_BODY_MAX_CHARS),
                    "bundle_max_bytes": int(settings.SKILLS_BUNDLE_MAX_BYTES),
                },
                "skills": [
                    skill_summary(row, pending=row.pending) for row in rows.order_by("name")
                ],
            }
        )

    def post(self, request):
        workspace = _workspace(request)
        if workspace is None:
            return _not_found()
        serializer = SkillTextSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        try:
            parsed = services.parse_text(serializer.validated_data["text"])
            version = services.propose_from_owner(
                actor=request.user,
                channel=request_channel(request),
                workspace=workspace,
                parsed=parsed,
                origin=InstructionSkill.Origin.OWNER,
            )
        except (services.SkillServiceError, services.SkillPermissionDenied) as exc:
            return _error(exc)
        return Response(version_payload(version), status=status.HTTP_201_CREATED)


class SkillUploadView(APIView):
    permission_classes = _PERMISSIONS
    parser_classes = [MultiPartParser, FormParser]

    def post(self, request):
        max_bytes = int(settings.SKILLS_BUNDLE_MAX_BYTES)
        try:
            declared = int(request.META.get("CONTENT_LENGTH") or 0)
        except ValueError:
            declared = 0
        if declared > max_bytes + _BODY_OVERHEAD_BYTES:
            # Refused before the body is parsed.
            return _error(services.SkillBundleTooLarge("The upload is too large."))
        workspace = _workspace(request)
        if workspace is None:
            return _not_found()
        upload = request.FILES.get("file")
        if upload is None:
            return Response(
                {"detail": "A 'file' is required.", "code": "invalid"},
                status=status.HTTP_400_BAD_REQUEST,
            )
        try:
            if upload.size > max_bytes:
                raise services.SkillBundleTooLarge("The upload is too large.")
            data = upload.read(max_bytes + 1)
            parsed = services.parse_upload(data, filename=upload.name or "")
            version = services.propose_from_owner(
                actor=request.user,
                channel=request_channel(request),
                workspace=workspace,
                parsed=parsed,
                origin=InstructionSkill.Origin.UPLOAD,
            )
        except (services.SkillServiceError, services.SkillPermissionDenied) as exc:
            return _error(exc)
        return Response(version_payload(version), status=status.HTTP_201_CREATED)


_LEARN_FILE_SUFFIXES = (".md", ".txt")


def _learn_refusal(code):
    """A refused learn upload as a closed error (Phase 18 D4)."""
    if code in ("owner_required", "channel_forbidden"):
        return _error(services.SkillPermissionDenied("Only the owner's web session.", code=code))
    if code == "daily_cap":
        return service_error_response(
            services.SkillLearnLimit("The daily learn limit is reached."),
            status.HTTP_429_TOO_MANY_REQUESTS,
        )
    return _error(
        services.SkillLearnUnsupportedFile("Only a UTF-8 .md or .txt file of at most 1 MB.")
    )


def _learn_file_text(upload, max_bytes):
    """The uploaded file's text (UTF-8, `.md`/`.txt`, no NUL), cut to
    `SKILLS_LEARN_SOURCE_MAX_CHARS`: `(text, truncated)`, or None."""
    name = (upload.name or "").strip()
    if not name.lower().endswith(_LEARN_FILE_SUFFIXES) or upload.size > max_bytes:
        return None
    data = upload.read(max_bytes + 1)
    if len(data) > max_bytes or b"\x00" in data:
        return None
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        return None
    limit = int(settings.SKILLS_LEARN_SOURCE_MAX_CHARS)
    if not text.strip():
        return None
    return text[:limit], len(text) > limit


class SkillLearnView(APIView):
    """Phase 18 D4 -- "Dosyadan öğren" and the learn jobs' status.

    - `GET  /api/v1/skills/learn[?workspace=]`: the workspace's latest learn
      jobs (state, closed outcome, source labels/URLs and hashes; never the
      text).
    - `POST /api/v1/skills/learn[?workspace=]` multipart `file`: one UTF-8
      `.md`/`.txt` (<= `SKILLS_BUNDLE_MAX_BYTES`, also on the body) becomes
      a learn job (`skills.ports.start_learn`, `kind=file`); the result is a
      pending knowledge skill the owner approves here like any other."""

    permission_classes = _PERMISSIONS
    parser_classes = [MultiPartParser, FormParser]
    JOBS_SHOWN = 20

    def get(self, request):
        workspace = _workspace(request)
        if not _owns(request, workspace):
            return _not_found()
        jobs = (
            SkillLearnJob.objects.for_actor(request.user, workspace=workspace)
            .select_related("version")
            .order_by("-created_at")[: self.JOBS_SHOWN]
        )
        return Response(
            {
                "workspace": str(workspace.pk),
                "limits": {
                    "per_day": int(settings.SKILLS_LEARN_PER_DAY),
                    "file_max_bytes": int(settings.SKILLS_BUNDLE_MAX_BYTES),
                },
                "jobs": [learn_job_payload(job) for job in jobs],
            }
        )

    def post(self, request):
        max_bytes = int(settings.SKILLS_BUNDLE_MAX_BYTES)
        try:
            declared = int(request.META.get("CONTENT_LENGTH") or 0)
        except ValueError:
            declared = 0
        if declared > max_bytes + _BODY_OVERHEAD_BYTES:
            # Refused before the body is parsed.
            return _learn_refusal("too_large")
        workspace = _workspace(request)
        if workspace is None:
            return _not_found()
        upload = request.FILES.get("file")
        if upload is None:
            return Response(
                {"detail": "A 'file' is required.", "code": "invalid"},
                status=status.HTTP_400_BAD_REQUEST,
            )
        read = _learn_file_text(upload, max_bytes)
        if read is None:
            return _learn_refusal("invalid")
        text, truncated = read
        try:
            job = ports.start_learn(
                workspace=workspace,
                actor=request.user,
                channel=request_channel(request),
                kind=SkillLearnJob.Kind.FILE,
                sources=[
                    {
                        "label": (upload.name or "").strip()[:200],
                        "text": text,
                        "sha256": ports.text_sha256(text),
                        "truncated": truncated,
                    }
                ],
            )
        except ports.LearnRefused as exc:
            return _learn_refusal(exc.code)
        return Response(learn_job_payload(job), status=status.HTTP_202_ACCEPTED)


class SkillDetailView(APIView):
    permission_classes = _PERMISSIONS

    def get(self, request, skill_id):
        skill = selectors.get_skill(request.user, skill_id)
        if skill is None or not _owns(request, skill.workspace):
            return _not_found()
        return Response(skill_detail(skill))


class SkillVersionCreateView(APIView):
    permission_classes = _PERMISSIONS
    parser_classes = [JSONParser]

    def post(self, request, skill_id):
        skill = selectors.get_skill(request.user, skill_id)
        if skill is None:
            return _not_found()
        serializer = SkillTextSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        try:
            # Phase 18 D4: a learned skill's edit inherits its reference
            # files verbatim (the editor shows the index only).
            parsed = services.parse_owner_edit(serializer.validated_data["text"], skill=skill)
            version = services.propose_from_owner(
                actor=request.user,
                channel=request_channel(request),
                workspace=skill.workspace,
                parsed=parsed,
                origin=skill.origin,
                skill=skill,
            )
        except (services.SkillServiceError, services.SkillPermissionDenied) as exc:
            return _error(exc)
        return Response(version_payload(version), status=status.HTTP_201_CREATED)


class _SkillActionView(APIView):
    permission_classes = _PERMISSIONS
    action = None

    def post(self, request, skill_id):
        skill = selectors.get_skill(request.user, skill_id)
        if skill is None:
            return _not_found()
        try:
            skill = type(self).action(
                actor=request.user, channel=request_channel(request), skill=skill
            )
        except (services.SkillServiceError, services.SkillPermissionDenied) as exc:
            return _error(exc)
        return Response(skill_detail(skill))


class SkillArchiveView(_SkillActionView):
    action = staticmethod(services.archive_skill)


class SkillRestoreView(_SkillActionView):
    action = staticmethod(services.restore_skill)


def _version(request, version_id):
    return selectors.get_version(request.user, version_id)


class VersionApproveView(APIView):
    permission_classes = _PERMISSIONS

    def post(self, request, version_id):
        version = _version(request, version_id)
        if version is None:
            return _not_found()
        serializer = DecisionSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        try:
            version = services.approve_version(
                actor=request.user,
                channel=request_channel(request),
                version=version,
                expected_sha256=serializer.validated_data["sha256"],
                acknowledged_scan=serializer.validated_data.get("acknowledged_scan"),
            )
        except (services.SkillServiceError, services.SkillPermissionDenied) as exc:
            return _error(exc)
        return Response(version_payload(version))


class VersionEditApproveView(APIView):
    permission_classes = _PERMISSIONS

    def post(self, request, version_id):
        version = _version(request, version_id)
        if version is None:
            return _not_found()
        serializer = EditApproveSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        try:
            version = services.edit_and_approve(
                actor=request.user,
                channel=request_channel(request),
                version=version,
                expected_sha256=serializer.validated_data["sha256"],
                text=serializer.validated_data["text"],
            )
        except (services.SkillServiceError, services.SkillPermissionDenied) as exc:
            return _error(exc)
        if isinstance(version, services.ScanAcknowledgementRequired):
            # Phase 18 D2: a `warn` edit was stored `pending` (committed);
            # the owner approves it with `acknowledged_scan`.
            return _unacknowledged(version.version, version.scan)
        return Response(version_payload(version))


class VersionRejectView(APIView):
    permission_classes = _PERMISSIONS

    def post(self, request, version_id):
        version = _version(request, version_id)
        if version is None:
            return _not_found()
        serializer = RejectSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        try:
            version = services.reject_version(
                actor=request.user,
                channel=request_channel(request),
                version=version,
                expected_sha256=serializer.validated_data.get("sha256"),
            )
        except (services.SkillServiceError, services.SkillPermissionDenied) as exc:
            return _error(exc)
        return Response(version_payload(version))


class CuratorView(APIView):
    """`GET /api/v1/skills/curator[?workspace=]`: the latest curator run's
    counts and its open archive suggestions (D16). Edit and merge proposals
    are pending versions, listed on each skill's page."""

    permission_classes = _PERMISSIONS

    def get(self, request):
        workspace = _workspace(request)
        if not _owns(request, workspace):
            return _not_found()
        latest = (
            SkillCuratorRun.objects.for_actor(request.user, workspace=workspace)
            .order_by("-started_at")
            .first()
        )
        open_rows = open_archive_suggestions(request.user, workspace)
        into_ids = [s.get("into_skill_id") for _, s, _ in open_rows if s.get("into_skill_id")]
        names = {
            str(pk): name
            for pk, name in selectors.skills_for(request.user, workspace)
            .filter(pk__in=into_ids)
            .values_list("pk", "name")
        }
        return Response(
            {
                "workspace": str(workspace.pk),
                "latest_run": curator_run_payload(latest),
                "suggestions": [
                    suggestion_payload(run, suggestion, skill, names)
                    for run, suggestion, skill in open_rows
                ],
            }
        )


class CuratorDismissView(APIView):
    """`POST /api/v1/skills/curator/dismiss` `{"run_id", "skill_id"}`: the
    owner dismisses one archive suggestion (one item at a time)."""

    permission_classes = _PERMISSIONS
    parser_classes = [JSONParser]

    def post(self, request):
        serializer = DismissSuggestionSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        run = (
            SkillCuratorRun.objects.for_actor(request.user)
            .select_related("workspace")
            .filter(pk=serializer.validated_data["run_id"])
            .first()
        )
        if run is None:
            return _not_found()
        try:
            services.dismiss_archive_suggestion(
                actor=request.user,
                channel=request_channel(request),
                run=run,
                skill_id=serializer.validated_data["skill_id"],
            )
        except (services.SkillServiceError, services.SkillPermissionDenied) as exc:
            return _error(exc)
        return Response(status=status.HTTP_204_NO_CONTENT)
