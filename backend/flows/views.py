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
- `GET /api/v1/flows/event-kinds[?workspace=]` (Phase 20 D3)
- `GET /api/v1/flows/subflow-targets[?workspace=]` (Phase 21 D6)
- `GET /api/v1/flows/runs/<run_id>`
- `POST /api/v1/flows/runs/<run_id>/cancel`
- `POST | DELETE /api/v1/flows/<id>/webhook-secret` (branch 3)
- `POST /api/v1/flows/<id>/poll/reset` (Phase 20 D5)
- `POST /api/v1/flows/hooks/<id>` (branch 3: signed webhook, no session)
"""

import json
import time
import uuid

from django.conf import settings
from django.core.cache import cache
from rest_framework import status
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from core.channels import request_channel
from core.permissions import IsOwner, IsWebChannel
from flows import services
from flows.models import Flow, FlowRun, FlowVersion
from flows.schedule import decrypt_secret, verify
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
    if exc.code == "draft_unavailable":
        return Response(body, status=status.HTTP_503_SERVICE_UNAVAILABLE)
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


def _listed(flows):
    """Phase 21 D8: the list rows' error-flow targets and their approved
    versions in two queries for the whole list (not two per row)."""
    from django.db.models import Prefetch

    return flows.select_related("poll_state", "error_flow").prefetch_related(
        "versions",
        Prefetch(
            "error_flow__versions",
            queryset=FlowVersion.objects.filter(status=FlowVersion.Status.APPROVED),
            to_attr="approved_versions_list",
        ),
    )


def _body(request):
    return request.data if isinstance(request.data, dict) else {}


class FlowListView(APIView):
    permission_classes = _PERMISSIONS

    def get(self, request):
        workspace = _workspace(request)
        if workspace is None:
            return _not_found()
        flows = _listed(Flow.objects.for_actor(request.user, workspace=workspace)).order_by(
            "-created_at"
        )
        return Response(
            {"flows": FlowSerializer(flows[:LIST_LIMIT], many=True, context={"summary": True}).data}
        )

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


class FlowDraftView(APIView):
    """`POST /api/v1/flows/draft?workspace=` `{"request": "..."}` -> a draft
    `{name, definition, problems}` (branch 5). Nothing is stored."""

    permission_classes = _PERMISSIONS

    def post(self, request):
        workspace = _workspace(request)
        if workspace is None:
            return _not_found()
        try:
            result = services.draft_flow(
                actor=request.user,
                workspace=workspace,
                channel=request_channel(request),
                request_text=_body(request).get("request"),
            )
        except services.FlowsError as exc:
            return _error(exc)
        return Response(result)


class FlowEventKindsView(APIView):
    """`GET /api/v1/flows/event-kinds?workspace=` (Phase 20 D3): what an
    event trigger may name, for the editor -- each watchable kind with its
    closed conditions and its current subject candidates in this workspace
    (the owning app's callback, through `for_actor()`; ids and labels only).
    `loop_shape_conditions` are the only conditions a flow with an
    `approval` step may use (empty = any)."""

    permission_classes = _PERMISSIONS

    def get(self, request):
        from core import events
        from flows import triggers

        workspace = _workspace(request)
        if workspace is None:
            return _not_found()
        kinds = []
        for name in triggers.TRIGGER_EVENT_KINDS:
            kind = events.get_kind(name)
            if kind is None:
                continue
            kinds.append(
                {
                    "name": name,
                    "conditions": list(kind.conditions),
                    "subjects": [
                        {"id": subject, "label": label}
                        for subject, label in events.list_subjects(name, workspace, request.user)
                    ],
                    "loop_shape_conditions": (
                        sorted(triggers.OWNER_DECISIONS)
                        if name == triggers.APPROVALS_DECIDED
                        else []
                    ),
                }
            )
        return Response({"kinds": kinds})


class FlowSubflowTargetsView(APIView):
    """`GET /api/v1/flows/subflow-targets?workspace=` (Phase 21 D6): what a
    `subflow` step may call -- the workspace's live, enabled flows whose
    approved version has the `subflow` trigger, with their declared inputs
    and output. Filtered on the approved version's own trigger, not on
    `Flow.trigger_kind` (which can follow a newer draft), so a callable
    flow with a differently-triggered draft is still listed."""

    permission_classes = _PERMISSIONS

    def get(self, request):
        from django.db.models import Exists, OuterRef, Prefetch

        workspace = _workspace(request)
        if workspace is None:
            return _not_found()
        approved_subflow = FlowVersion.objects.filter(
            flow=OuterRef("pk"),
            status=FlowVersion.Status.APPROVED,
            definition__trigger__kind="subflow",
        )
        flows = (
            Flow.objects.for_actor(request.user, workspace=workspace)
            .filter(Exists(approved_subflow), enabled=True)
            .prefetch_related(
                Prefetch(
                    "versions",
                    queryset=FlowVersion.objects.filter(status=FlowVersion.Status.APPROVED),
                    to_attr="approved_list",
                )
            )
            .order_by("name", "created_at")
        )
        targets = []
        for flow in flows[:LIST_LIMIT]:
            version = max(flow.approved_list, key=lambda v: v.number, default=None)
            trigger = (version.definition or {}).get("trigger") if version else None
            if not isinstance(trigger, dict) or trigger.get("kind") != "subflow":
                continue
            targets.append(
                {
                    "id": str(flow.pk),
                    "name": flow.name,
                    "version": version.number,
                    "inputs": list(trigger.get("inputs") or []),
                    "output": trigger.get("output") or "",
                }
            )
        return Response({"targets": targets})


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

    def delete(self, request, flow_id):
        """Move the flow to the trash (ADR-009): reversible."""
        flow = _flow(request, flow_id)
        if flow is None:
            return _not_found()
        try:
            services.trash_flow(flow, actor=request.user, channel=request_channel(request))
        except services.FlowsError as exc:
            return _error(exc)
        return Response(status=status.HTTP_204_NO_CONTENT)


class FlowTrashListView(APIView):
    """`GET /api/v1/flows/trash?workspace=` -- the workspace's trashed flows."""

    permission_classes = _PERMISSIONS

    def get(self, request):
        workspace = _workspace(request)
        if workspace is None:
            return _not_found()
        flows = _listed(
            Flow.all_objects.for_actor(request.user, workspace=workspace).filter(
                deleted_at__isnull=False
            )
        ).order_by("-deleted_at")
        return Response(
            {"flows": FlowSerializer(flows[:LIST_LIMIT], many=True, context={"summary": True}).data}
        )


class FlowRestoreView(APIView):
    """`POST /api/v1/flows/<id>/restore` -- bring a trashed flow back (off)."""

    permission_classes = _PERMISSIONS

    def post(self, request, flow_id):
        try:
            flow = services.restore_flow(
                flow_id, actor=request.user, channel=request_channel(request)
            )
        except services.FlowsError as exc:
            return _error(exc)
        if flow is None:
            return _not_found()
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
        # Phase 21 D2: with the owner, so the review shows the approval-time
        # checks (subflow callees, event subjects) the approve call makes.
        return Response(
            {
                **FlowVersionSerializer(version).data,
                "review": services.preview_version(version, actor=request.user),
            }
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


class FlowWebhookSecretView(APIView):
    """`POST` rotates the webhook secret and returns it once; `DELETE`
    clears it (owner, web)."""

    permission_classes = _PERMISSIONS

    def post(self, request, flow_id):
        flow = _flow(request, flow_id)
        if flow is None:
            return _not_found()
        try:
            secret = services.set_webhook_secret(
                flow, actor=request.user, channel=request_channel(request)
            )
        except services.FlowsError as exc:
            return _error(exc)
        return Response(
            {"secret": secret, "url": f"/api/v1/flows/hooks/{flow.pk}"},
            status=status.HTTP_201_CREATED,
        )

    def delete(self, request, flow_id):
        flow = _flow(request, flow_id)
        if flow is None:
            return _not_found()
        try:
            services.clear_webhook_secret(
                flow, actor=request.user, channel=request_channel(request)
            )
        except services.FlowsError as exc:
            return _error(exc)
        return Response(status=status.HTTP_204_NO_CONTENT)


class FlowPollResetView(APIView):
    """`POST /api/v1/flows/<id>/poll/reset` (Phase 20 D5): forget what the
    poll trigger has seen; the next poll baselines again (owner, web)."""

    permission_classes = _PERMISSIONS

    def post(self, request, flow_id):
        flow = _flow(request, flow_id)
        if flow is None:
            return _not_found()
        try:
            services.reset_poll(flow, actor=request.user, channel=request_channel(request))
        except services.FlowsError as exc:
            return _error(exc)
        return Response(FlowSerializer(flow).data)


class FlowWebhookView(APIView):
    """`POST /api/v1/flows/hooks/<flow_id>` (ADR-019 decision 10).

    No Friday credential: authenticity is the HMAC-SHA256 in
    `X-Friday-Signature` over `"<X-Friday-Timestamp>.<raw body>"` with the
    flow's secret. Checked in this order, before any run is created: the
    per-flow rate (cache counter), the body size, the timestamp window,
    the signature (constant time), the replay cache. An unknown flow, a
    flow without a readable secret and a bad or replayed signature all get
    the same 401 and store nothing. The rate counter is per flow and
    counted before authentication (decision 10: no database work first),
    so a caller who knows a flow's id can use up its minute -- accepted for
    a loopback-only endpoint (Caddy exposes no `/api/v1/flows/hooks/`
    path; exposing it needs an explicit matcher and per-IP limits). The
    JSON body reaches the run only as its untrusted `input`."""

    permission_classes = [AllowAny]
    authentication_classes = []

    def post(self, request, flow_id):
        rate_key = f"flows:webhook:rate:{flow_id}:{int(time.time() // 60)}"
        if cache.get_or_set(rate_key, 0, 120) >= settings.FLOWS_WEBHOOK_PER_MINUTE:
            return Response({"code": "throttled"}, status=status.HTTP_429_TOO_MANY_REQUESTS)
        cache.incr(rate_key)
        try:
            length = int(request.headers.get("Content-Length") or 0)
        except ValueError:
            return Response({"code": "invalid"}, status=status.HTTP_400_BAD_REQUEST)
        if length > settings.FLOWS_WEBHOOK_MAX_BYTES:
            return Response({"code": "invalid"}, status=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE)
        body = request.body
        if len(body) > settings.FLOWS_WEBHOOK_MAX_BYTES:
            return Response({"code": "invalid"}, status=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE)
        flow = Flow.objects.select_related("workspace__owner").filter(pk=flow_id).first()
        secret = decrypt_secret(flow.webhook_secret) if flow is not None else None
        if flow is None or not secret:
            # The same answer as a bad signature: no flow-existence oracle.
            return Response({"code": "not_authenticated"}, status=status.HTTP_401_UNAUTHORIZED)
        timestamp = request.headers.get("X-Friday-Timestamp", "")
        signature = request.headers.get("X-Friday-Signature", "")
        try:
            sent_at = int(timestamp)
        except ValueError:
            return Response({"code": "not_authenticated"}, status=status.HTTP_401_UNAUTHORIZED)
        if abs(time.time() - sent_at) > settings.FLOWS_WEBHOOK_REPLAY_SECONDS:
            return Response({"code": "not_authenticated"}, status=status.HTTP_401_UNAUTHORIZED)
        if not verify(secret, timestamp, body, signature):
            return Response({"code": "not_authenticated"}, status=status.HTTP_401_UNAUTHORIZED)
        if not cache.add(
            f"flows:webhook:seen:{flow.pk}:{signature}",
            1,
            settings.FLOWS_WEBHOOK_REPLAY_SECONDS * 2,
        ):
            return Response({"code": "not_authenticated"}, status=status.HTTP_401_UNAUTHORIZED)
        try:
            payload = json.loads(body or b"{}")
        except ValueError:
            return Response({"code": "invalid"}, status=status.HTTP_400_BAD_REQUEST)
        if not isinstance(payload, dict):
            return Response({"code": "invalid"}, status=status.HTTP_400_BAD_REQUEST)
        try:
            run = services.start_unattended_run(
                flow, trigger_kind=FlowRun.TriggerKind.WEBHOOK, run_input=payload
            )
        except services.FlowsThrottled:
            return Response({"code": "throttled"}, status=status.HTTP_429_TOO_MANY_REQUESTS)
        except services.FlowsError:
            return _not_found()
        return Response({"run": str(run.pk)}, status=status.HTTP_202_ACCEPTED)
