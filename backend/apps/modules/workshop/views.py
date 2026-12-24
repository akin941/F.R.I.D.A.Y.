"""The owner-only, web-only Workshop API, branch 1 (Phase 7 brief D7):
status, builds, versions, revert, shelf, trash/restore. Branch 2a adds
`calls` and the receipt; branch 2b the mesh and the exports.

Default authentication (the trusted device's web session): a PAT, a node
secret or a node voice token is refused by authentication itself (401).
Permission classes refuse every other web principal (an agent, a member, a
non-owner: 403); the services check the workspace owner over the web again
(`core.owner_web`) and refuse a company workspace (`personal_only`).
Workspaces, builds and versions are resolved through `for_actor()` in the
owner's personal workspace; another workspace's row is a 404, and so is a
trashed build on every live path.

Reads are owner-web only as well (the `media` precedent). Writes (PATCH,
trash, restore, revert) are confirm-class in-app actions (ADR-008/009): the
owner's click is the confirm, no approval card. Every spec is served as
`application/json` data; nothing here renders or templates it.
"""

import uuid
from datetime import timedelta

from django.conf import settings
from django.db.models import Count, Exists, OuterRef
from rest_framework import serializers, status
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.modules.workshop import services
from apps.modules.workshop.models import ProviderClass, WorkshopBuild, WorkshopCall
from core.api_errors import service_error_response
from core.channels import request_channel
from core.permissions import IsOwner, IsWebChannel
from workspaces.models import Workspace

_PERMISSIONS = [IsAuthenticated, IsWebChannel, IsOwner]
PAGE_SIZE = 50


def _not_found():
    return Response(status=status.HTTP_404_NOT_FOUND)


def _error(exc):
    response = service_error_response(exc, getattr(exc, "status", 400))
    if getattr(exc, "reason", ""):
        response.data["reason"] = exc.reason
    if getattr(exc, "path", ""):
        response.data["path"] = exc.path
    return response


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


def _owned_workspace(request):
    """`(workspace, None)` or `(None, error response)`: the owner's own
    workspace (404 otherwise), personal only (403 `personal_only`)."""
    workspace = _workspace(request)
    if workspace is None or str(workspace.owner_id) != str(request.user.pk):
        return None, _not_found()
    if workspace.type != Workspace.Type.PERSONAL:
        return None, _error(services.personal_only_error())
    return workspace, None


def _scoped_builds(request, *, trashed=False):
    """The owner's builds through `for_actor()`, nothing joined or
    annotated: the shape for an `__in` subquery."""
    manager = WorkshopBuild.all_objects if trashed else WorkshopBuild.objects
    queryset = manager.for_actor(request.user).filter(
        workspace__owner=request.user, workspace__type=Workspace.Type.PERSONAL
    )
    if trashed:
        queryset = queryset.filter(deleted_at__isnull=False)
    return queryset


def _builds(request, *, trashed=False):
    queryset = _scoped_builds(request, trashed=trashed)
    # One query per page, not three per build: the version count and the
    # in-flight flag are annotated (branch 1 review follow-up).
    in_flight = WorkshopCall.objects.filter(build=OuterRef("pk"), status__in=WorkshopCall.IN_FLIGHT)
    return queryset.select_related("workspace", "current_version").annotate(
        version_total=Count("versions", distinct=True), call_in_flight=Exists(in_flight)
    )


def _build(request, build_id, *, trashed=False):
    return _builds(request, trashed=trashed).filter(pk=build_id).first()


def version_summary(version):
    if version is None:
        return None
    return {
        "id": str(version.pk),
        "number": version.number,
        "origin": version.origin,
        "parent_number": None,
        "created_at": version.created_at.isoformat(),
        "part_count": version.part_count,
        "triangle_count": version.triangle_count,
        "spec_sha256": version.spec_sha256,
    }


def _purge_at(build):
    if build.deleted_at is None:
        return None
    return (build.deleted_at + timedelta(days=int(settings.TRASH_RETENTION_DAYS))).isoformat()


def build_payload(build, *, in_flight=None):
    if in_flight is None:
        in_flight = getattr(build, "call_in_flight", None)
    if in_flight is None:
        in_flight = build.calls.filter(status__in=WorkshopCall.IN_FLIGHT).exists()
    version_count = getattr(build, "version_total", None)
    if version_count is None:
        version_count = build.versions.count()
    return {
        "id": str(build.pk),
        # Data, shown as plain text by the client; never a prompt.
        "title": build.title,
        "on_shelf": build.on_shelf,
        "provider_class": build.provider_class,
        "unfinished": build.current_version_id is None,
        "current_version": version_summary(build.current_version),
        "version_count": version_count,
        "call_in_flight": in_flight,
        "created_at": build.created_at.isoformat(),
        "updated_at": build.updated_at.isoformat(),
        "deleted_at": build.deleted_at.isoformat() if build.deleted_at else None,
        "purge_at": _purge_at(build),
    }


def _page(request):
    try:
        page = int(request.query_params.get("page", "1"))
    except ValueError:
        return None
    return page if page >= 1 else None


def _paged(request, queryset):
    page = _page(request)
    if page is None:
        return None
    start = (page - 1) * PAGE_SIZE
    rows = list(queryset[start : start + PAGE_SIZE + 1])
    return {
        "builds": [build_payload(row) for row in rows[:PAGE_SIZE]],
        "page": page,
        "has_next": len(rows) > PAGE_SIZE,
    }


class StatusView(APIView):
    """`GET status`: the pack is installed (a 404 here means it is off)."""

    permission_classes = _PERMISSIONS

    def get(self, request):
        workspace, error = _owned_workspace(request)
        if error is not None:
            return error
        call = (
            services.in_flight_calls(workspace)
            .filter(build__deleted_at__isnull=True)
            .select_related("build")
            .first()
        )
        return Response(
            {
                "enabled": True,
                "workspace": str(workspace.pk),
                "caps": services.caps(),
                "today_spent_usd": str(services.today_spent(workspace)),
                "calls_today": services.calls_today(workspace),
                "in_flight_call": (
                    {
                        "id": str(call.pk),
                        "build": str(call.build_id),
                        "kind": call.kind,
                        "status": call.status,
                    }
                    if call is not None
                    else None
                ),
                # Phase 7b D9: can a picture build run for each class? (A
                # selection probe: no model call, no row.)
                "vision": vision_availability(),
                "references": _references_limits(workspace),
                # Phase 7b D11: can a studio finish's card be served for
                # each class (an image row that takes a reference picture)?
                # A selection probe as well: no model call, no row.
                "finish": _finish_availability(),
            }
        )


def _finish_availability():
    from apps.modules.workshop import finish

    return finish.availability()


def vision_availability():
    """`{local, any}`: whether the gateway would find a `supports_vision`
    row for `workshop.build_from_image` with the class's flags."""
    from ai_core.gateway import InferenceGateway
    from apps.modules.workshop.builder import PURPOSE_BUILD_FROM_IMAGE

    gateway = InferenceGateway()
    return {
        "local": gateway.has_eligible_provider(
            purpose=PURPOSE_BUILD_FROM_IMAGE, personal_data=True, local_only=True, vision=True
        ),
        "any": gateway.has_eligible_provider(
            purpose=PURPOSE_BUILD_FROM_IMAGE, personal_data=False, local_only=False, vision=True
        ),
    }


def _references_limits(workspace):
    from apps.modules.workshop import references

    return references.limits(workspace)


class BuildListView(APIView):
    """`GET builds[?shelf=1&page=n]`: live builds, newest first, 50 a page."""

    permission_classes = _PERMISSIONS

    def get(self, request):
        workspace, error = _owned_workspace(request)
        if error is not None:
            return error
        rows = _builds(request).filter(workspace=workspace)
        if request.query_params.get("shelf") in ("1", "true"):
            rows = rows.filter(on_shelf=True)
        body = _paged(request, rows.order_by("-updated_at", "-created_at"))
        if body is None:
            return Response({"detail": "Invalid page.", "code": "invalid"}, status=400)
        return Response(body)


class TrashListView(APIView):
    """`GET builds/trash`: trashed builds, newest trash move first."""

    permission_classes = _PERMISSIONS

    def get(self, request):
        workspace, error = _owned_workspace(request)
        if error is not None:
            return error
        rows = _builds(request, trashed=True).filter(workspace=workspace)
        body = _paged(request, rows.order_by("-deleted_at"))
        if body is None:
            return Response({"detail": "Invalid page.", "code": "invalid"}, status=400)
        return Response(body)


class BuildPatchSerializer(serializers.Serializer):
    title = serializers.CharField(required=False, max_length=200, trim_whitespace=False)
    on_shelf = serializers.BooleanField(required=False)
    provider_class = serializers.ChoiceField(choices=ProviderClass.values, required=False)


class BuildDetailView(APIView):
    """`GET builds/<id>` and `PATCH builds/<id>` (title, shelf, provider)."""

    permission_classes = _PERMISSIONS

    def get(self, request, build_id):
        build = _build(request, build_id)
        if build is None:
            return _not_found()
        return Response(build_payload(build))

    def patch(self, request, build_id):
        build = _build(request, build_id)
        if build is None:
            return _not_found()
        serializer = BuildPatchSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        try:
            row = services.update_build(
                build=build,
                actor=request.user,
                channel=request_channel(request),
                **serializer.validated_data,
            )
        except services.WorkshopError as exc:
            return _error(exc)
        return Response(build_payload(_build(request, row.pk)))


class _ActionView(APIView):
    permission_classes = _PERMISSIONS
    trashed = False

    def _act(self, request, build_id, action, **kwargs):
        build = _build(request, build_id, trashed=self.trashed)
        if build is None:
            return _not_found()
        try:
            row = action(
                build=build, actor=request.user, channel=request_channel(request), **kwargs
            )
        except services.WorkshopError as exc:
            return _error(exc)
        return Response(build_payload(WorkshopBuild.all_objects.get(pk=row.pk)))


class BuildTrashView(_ActionView):
    def post(self, request, build_id):
        return self._act(request, build_id, services.trash_build)


class BuildRestoreView(_ActionView):
    trashed = True

    def post(self, request, build_id):
        return self._act(request, build_id, services.restore_build)


def version_payload(version, *, with_spec=False):
    body = {
        **version_summary(version),
        "parent_number": version.parent.number if version.parent_id else None,
        # The owner's own text, shown as plain text.
        "instruction": version.instruction,
    }
    if with_spec:
        body["spec"] = version.spec
    return body


class VersionListView(APIView):
    """`GET builds/<id>/versions`: number, origin, created, counts,
    instruction -- never the spec (that is one version's own read)."""

    permission_classes = _PERMISSIONS

    def get(self, request, build_id):
        build = _build(request, build_id)
        if build is None:
            return _not_found()
        versions = (
            build.versions.select_related("parent").defer("spec").order_by("number").all()[:1000]
        )
        return Response(
            {
                "build": str(build.pk),
                "current_number": (
                    build.current_version.number if build.current_version_id else None
                ),
                "versions": [version_payload(version) for version in versions],
            }
        )


class VersionDetailView(APIView):
    """`GET builds/<id>/versions/<n>`: the stored spec (JSON data)."""

    permission_classes = _PERMISSIONS

    def get(self, request, build_id, number):
        build = _build(request, build_id)
        if build is None:
            return _not_found()
        version = build.versions.select_related("parent").filter(number=number).first()
        if version is None:
            return _not_found()
        return Response(version_payload(version, with_spec=True))


class VersionRevertView(APIView):
    """`POST builds/<id>/versions/<n>/revert`: a new version copying n,
    zero model calls."""

    permission_classes = _PERMISSIONS

    def post(self, request, build_id, number):
        build = _build(request, build_id)
        if build is None or not build.versions.filter(number=number).exists():
            return _not_found()
        try:
            version = services.revert(
                build=build, number=number, actor=request.user, channel=request_channel(request)
            )
        except services.WorkshopError as exc:
            return _error(exc)
        version = build.versions.select_related("parent").get(pk=version.pk)
        return Response(
            {
                "build": build_payload(_build(request, build.pk)),
                "version": version_payload(version),
            },
            status=status.HTTP_201_CREATED,
        )
