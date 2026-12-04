"""Owner-only, web-only surfaces of `flows` (Phase 14 D6).

Default authentication (the trusted device's web session): PATs, node
secrets and node voice tokens are refused by authentication itself (401);
the permission classes refuse every other web principal (403); services
check the owner over the web again. Workspaces and flows are resolved
through `for_actor()`; anything outside the actor's workspaces is a 404.

- `GET | POST /api/v1/flows[?workspace=]`
- `GET | PATCH /api/v1/flows/<id>`
- `GET | POST /api/v1/flows/<id>/versions`
- `GET | POST /api/v1/flows/<id>/runs`
- `GET /api/v1/flows/<id>/versions/<version_id>/review` (branch 2a)
- `POST /api/v1/flows/<id>/versions/<version_id>/approve`
  `{"sha256", "allowlist_hash"}` (ADR-019 decision 1)
- `POST /api/v1/flows/<id>/versions/<version_id>/retire`
- `GET /api/v1/flows/runs/<run_id>`
- `POST /api/v1/flows/runs/<run_id>/cancel`
"""

import uuid

from rest_framework import status
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from core.channels import request_channel
from core.permissions import IsOwner, IsWebChannel
from flows import services
from flows.models import Flow, FlowRun
from flows.serializers import (
    FlowRunDetailSerializer,
    FlowRunSerializer,
    FlowSerializer,
    FlowVersionSerializer,
)
from workspaces.models import Workspace

_PERMISSIONS = [IsAuthenticated, IsWebChannel, IsOwner]
LIST_LIMIT = 100


def _error(exc):
    body = {"detail": str(exc), "code": exc.code}
    if exc.problems:
        body["problems"] = [{"path": path, "code": code} for path, code in exc.problems]
    if isinstance(exc, services.FlowsPermissionDenied):
        return Response(body, status=status.HTTP_403_FORBIDDEN)
    if exc.code == "conflict":
        return Response(body, status=status.HTTP_409_CONFLICT)
    if isinstance(exc, services.FlowsThrottled):
        return Response(body, status=status.HTTP_429_TOO_MANY_REQUESTS)
    return Response(body, status=status.HTTP_400_BAD_REQUEST)


def _workspace(request):
    raw = request.query_params.get("workspace") or (
        request.data.get("workspace") if isinstance(request.data, dict) else None
    )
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


def _flow(request, flow_id):
    return Flow.objects.for_actor(request.user).filter(pk=flow_id).first()


def _not_found():
    return Response(status=status.HTTP_404_NOT_FOUND)


def _body(request):
    return request.data if isinstance(request.data, dict) else {}


class FlowListView(APIView):
    permission_classes = _PERMISSIONS

    def get(self, request):
        workspace = _workspace(request)
        if workspace is None:
            return _not_found()
        flows = Flow.objects.for_actor(request.user, workspace=workspace).order_by("-created_at")
        return Response({"flows": FlowSerializer(flows[:LIST_LIMIT], many=True).data})

    def post(self, request):
        workspace = _workspace(request)
        if workspace is None:
            return _not_found()
        body = _body(request)
        try:
            flow = services.create_flow(
                actor=request.user,
                workspace=workspace,
                channel=request_channel(request),
                name=body.get("name"),
                description=body.get("description", ""),
                definition=body.get("definition"),
            )
        except services.FlowsError as exc:
            return _error(exc)
        return Response(FlowSerializer(flow).data, status=status.HTTP_201_CREATED)


class FlowDetailView(APIView):
    permission_classes = _PERMISSIONS

    def get(self, request, flow_id):
        flow = _flow(request, flow_id)
        if flow is None:
            return _not_found()
        return Response(FlowSerializer(flow).data)

    def patch(self, request, flow_id):
        flow = _flow(request, flow_id)
        if flow is None:
            return _not_found()
        try:
            services.update_flow(
                flow, actor=request.user, channel=request_channel(request), fields=_body(request)
            )
        except services.FlowsError as exc:
            return _error(exc)
        return Response(FlowSerializer(flow).data)


class FlowVersionListView(APIView):
    permission_classes = _PERMISSIONS

    def get(self, request, flow_id):
        flow = _flow(request, flow_id)
        if flow is None:
            return _not_found()
        versions = flow.versions.order_by("-number")[:LIST_LIMIT]
        return Response({"versions": FlowVersionSerializer(versions, many=True).data})

    def post(self, request, flow_id):
        flow = _flow(request, flow_id)
        if flow is None:
            return _not_found()
        try:
            version = services.create_version(
                flow,
                actor=request.user,
                channel=request_channel(request),
                definition=_body(request).get("definition"),
            )
        except services.FlowsError as exc:
            return _error(exc)
        return Response(FlowVersionSerializer(version).data, status=status.HTTP_201_CREATED)


class FlowRunListView(APIView):
    permission_classes = _PERMISSIONS

    def get(self, request, flow_id):
        flow = _flow(request, flow_id)
        if flow is None:
            return _not_found()
        runs = flow.runs.select_related("version").order_by("-created_at")[:LIST_LIMIT]
        return Response({"runs": FlowRunSerializer(runs, many=True).data})

    def post(self, request, flow_id):
        flow = _flow(request, flow_id)
        if flow is None:
            return _not_found()
        try:
            run = services.request_run(
                flow,
                actor=request.user,
                channel=request_channel(request),
                run_input=_body(request).get("input"),
            )
        except services.FlowsError as exc:
            return _error(exc)
        run.refresh_from_db()
        return Response(FlowRunSerializer(run).data, status=status.HTTP_202_ACCEPTED)


class FlowRunDetailView(APIView):
    permission_classes = _PERMISSIONS

    def get(self, request, run_id):
        run = FlowRun.objects.for_actor(request.user).filter(pk=run_id).first()
        if run is None:
            return _not_found()
        return Response(FlowRunDetailSerializer(run).data)


class FlowRunCancelView(APIView):
    permission_classes = _PERMISSIONS

    def post(self, request, run_id):
        run = FlowRun.objects.for_actor(request.user).filter(pk=run_id).first()
        if run is None:
            return _not_found()
        try:
            services.cancel_run(run, actor=request.user, channel=request_channel(request))
        except services.FlowsError as exc:
            return _error(exc)
        return Response(FlowRunSerializer(run).data)


def _version(request, flow_id, version_id):
    flow = _flow(request, flow_id)
    if flow is None:
        return None
    return flow.versions.filter(pk=version_id).first()


class FlowVersionReviewView(APIView):
    permission_classes = _PERMISSIONS

    def get(self, request, flow_id, version_id):
        version = _version(request, flow_id, version_id)
        if version is None:
            return _not_found()
        return Response(
            {**FlowVersionSerializer(version).data, "review": services.preview_version(version)}
        )


class FlowVersionApproveView(APIView):
    permission_classes = _PERMISSIONS

    def post(self, request, flow_id, version_id):
        version = _version(request, flow_id, version_id)
        if version is None:
            return _not_found()
        body = _body(request)
        try:
            version = services.approve_version(
                version,
                actor=request.user,
                channel=request_channel(request),
                sha256=body.get("sha256"),
                allowlist_hash=body.get("allowlist_hash"),
            )
        except services.FlowsError as exc:
            return _error(exc)
        return Response(FlowVersionSerializer(version).data)


class FlowVersionRetireView(APIView):
    permission_classes = _PERMISSIONS

    def post(self, request, flow_id, version_id):
        version = _version(request, flow_id, version_id)
        if version is None:
            return _not_found()
        try:
            version = services.retire_version(
                version, actor=request.user, channel=request_channel(request)
            )
        except services.FlowsError as exc:
            return _error(exc)
        return Response(FlowVersionSerializer(version).data)
