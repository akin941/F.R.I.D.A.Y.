"""Connector bindings API (Phase 5 branch 4, brief D3): the installation
owner, over a trusted device's web session only, lists the connectors a
workspace may bind and switches them on or off. Default authentication only
(no PAT allowlist): a CLI or facade token never reaches these views."""

import uuid

from django.http import HttpResponse
from rest_framework import status
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from connectors import browser_hosts, credentials, feeds, home_direct, home_entities
from connectors.manifest import get_manifest
from connectors.models import (
    HOME_ENTITY_LABEL_MAX_CHARS,
    ConnectorBinding,
    Credential,
    HomeEntity,
)
from connectors.serializers import (
    BindingQuerySerializer,
    BindingUpdateSerializer,
    HomeDirectCallSerializer,
    HomeDirectCallsQuerySerializer,
    HomeDirectQuerySerializer,
    HomeDirectSettingsWriteSerializer,
    HomeEntityQuerySerializer,
    HomeEntitySerializer,
    HomeEntityWriteSerializer,
    RecentReadsQuerySerializer,
    serialize_binding,
)
from connectors.services import (
    ConnectorInvalidTransition,
    ConnectorPermissionDenied,
    ConnectorServiceError,
    list_bindings,
    list_recent_reads,
    set_binding_enabled,
)
from core import crypto
from core.api_errors import service_error_response
from core.channels import request_channel
from core.negotiation import BinaryContentNegotiation
from core.permissions import IsOwner, IsWebChannel
from workspaces.models import (
    LABEL_ALIAS_MAX_CHARS,
    LABEL_ALIAS_MIN_CHARS,
    MAX_LABEL_ALIASES,
    Workspace,
)
from workspaces.rooms import LabelError


def _service_error_response(exc):
    if isinstance(exc, ConnectorPermissionDenied):
        return service_error_response(exc, status.HTTP_403_FORBIDDEN)
    if isinstance(exc, ConnectorInvalidTransition):
        return service_error_response(exc, status.HTTP_400_BAD_REQUEST)
    raise exc


def _workspace(request, workspace_id):
    return Workspace.objects.for_actor(request.user).filter(id=workspace_id).first()


class ConnectorBindingListView(APIView):
    permission_classes = [IsAuthenticated, IsWebChannel, IsOwner]

    def get(self, request):
        query = BindingQuerySerializer(data=request.query_params)
        query.is_valid(raise_exception=True)
        workspace = _workspace(request, query.validated_data["workspace"])
        if workspace is None:
            return Response(status=status.HTTP_404_NOT_FOUND)
        try:
            rows = list_bindings(workspace=workspace, actor=request.user)
        except ConnectorPermissionDenied as exc:
            return _service_error_response(exc)
        return Response([serialize_binding(m, b, workspace) for m, b in rows])


class ConnectorBindingDetailView(APIView):
    permission_classes = [IsAuthenticated, IsWebChannel, IsOwner]

    def put(self, request, connector):
        body = BindingUpdateSerializer(data=request.data)
        body.is_valid(raise_exception=True)
        workspace = _workspace(request, body.validated_data["workspace"])
        manifest = get_manifest(connector)
        if workspace is None or manifest is None:
            return Response(status=status.HTTP_404_NOT_FOUND)
        try:
            set_binding_enabled(
                workspace=workspace,
                actor=request.user,
                connector=connector,
                enabled=body.validated_data["enabled"],
                channel=request_channel(request),
            )
        except (ConnectorPermissionDenied, ConnectorInvalidTransition) as exc:
            return _service_error_response(exc)
        binding = ConnectorBinding.objects.get(workspace=workspace, connector=connector)
        return Response(serialize_binding(manifest, binding, workspace))


class ConnectorRecentReadsView(APIView):
    """`GET /connectors/reads?workspace=<id>[&connector=<name>]` -- the
    Settings "Bağlantılar" page's recent-reads list (Phase 5 branch 9):
    bookkeeping from the `connector.read` audit rows only (tool, outcome,
    size, duration, channel, data class), never arguments or content."""

    permission_classes = [IsAuthenticated, IsWebChannel, IsOwner]

    def get(self, request):
        query = RecentReadsQuerySerializer(data=request.query_params)
        query.is_valid(raise_exception=True)
        workspace = _workspace(request, query.validated_data["workspace"])
        if workspace is None:
            return Response(status=status.HTTP_404_NOT_FOUND)
        try:
            rows = list_recent_reads(
                workspace=workspace,
                actor=request.user,
                connector=query.validated_data.get("connector"),
            )
        except ConnectorPermissionDenied as exc:
            return _service_error_response(exc)
        return Response(rows)


# --- the Home Assistant entity allowlist (Phase 13 D11) ---


def _personal_workspace(request, workspace_id):
    """The actor's PERSONAL workspace through `for_actor()`, or None: a firm
    and another user's workspace both answer 404."""
    return (
        Workspace.objects.for_actor(request.user, workspace=workspace_id)
        .filter(type=Workspace.Type.PERSONAL)
        .first()
    )


_REFUSALS = (
    home_entities.HomeEntityError,
    home_direct.HomeDirectError,
    LabelError,
    ConnectorPermissionDenied,
)


def _entity_refusal(exc):
    if isinstance(exc, ConnectorPermissionDenied):
        return service_error_response(exc, status.HTTP_403_FORBIDDEN)
    return service_error_response(exc, exc.http_status)


class HomeEntityListView(APIView):
    """`GET /api/v1/connectors/home-assistant/entities?workspace=<id>` lists
    the allowlist with the editor's limits and the services it may offer
    per domain (the code maximum narrowed by `HA_ALLOWED_DOMAINS`); `POST`
    allowlists one entity. Owner, human, web channel only (the service
    re-checks `require_owner_web`); a firm or another user's workspace is
    404."""

    permission_classes = [IsAuthenticated, IsWebChannel]

    def get(self, request):
        query = HomeEntityQuerySerializer(data=request.query_params)
        query.is_valid(raise_exception=True)
        workspace = _personal_workspace(request, query.validated_data["workspace"])
        if workspace is None:
            return Response(status=status.HTTP_404_NOT_FOUND)
        try:
            home_entities.require_entities_owner_web(
                actor=request.user, workspace=workspace, channel=request_channel(request)
            )
        except _REFUSALS as exc:
            return _entity_refusal(exc)
        rows = home_entities.list_entities(actor=request.user, workspace=workspace)
        return Response(
            {
                "workspace": str(workspace.pk),
                "limits": {
                    "aliases": MAX_LABEL_ALIASES,
                    "alias_min_chars": LABEL_ALIAS_MIN_CHARS,
                    "alias_max_chars": LABEL_ALIAS_MAX_CHARS,
                    "label_max_chars": HOME_ENTITY_LABEL_MAX_CHARS,
                },
                "services": home_entities.code_maximum(),
                "results": HomeEntitySerializer(rows, many=True).data,
            }
        )

    def post(self, request):
        body = HomeEntityWriteSerializer(data=request.data)
        body.is_valid(raise_exception=True)
        data = body.validated_data
        workspace = _personal_workspace(request, data["workspace"])
        if workspace is None:
            return Response(status=status.HTTP_404_NOT_FOUND)
        try:
            entity = home_entities.create_entity(
                actor=request.user,
                workspace=workspace,
                channel=request_channel(request),
                entity_id=data["entity_id"],
                label=data["label"],
                services=data["services"],
                room_id=data.get("room_id"),
                aliases=data.get("aliases"),
                enabled=data.get("enabled", True),
                direct=data.get("direct", False),
            )
        except _REFUSALS as exc:
            return _entity_refusal(exc)
        return Response(HomeEntitySerializer(entity).data, status=status.HTTP_201_CREATED)


class HomeEntityDetailView(APIView):
    """`PATCH` / `DELETE /api/v1/connectors/home-assistant/entities/<id>`.
    The row is found through `for_actor()` and must belong to a personal
    workspace; anything else is 404."""

    permission_classes = [IsAuthenticated, IsWebChannel]

    def _entity(self, request, entity_pk):
        return (
            HomeEntity.objects.for_actor(request.user)
            .select_related("workspace", "room")
            .filter(pk=entity_pk, workspace__type=Workspace.Type.PERSONAL)
            .first()
        )

    def patch(self, request, entity_pk):
        entity = self._entity(request, entity_pk)
        if entity is None:
            return Response(status=status.HTTP_404_NOT_FOUND)
        body = HomeEntityWriteSerializer(data=request.data, partial=True)
        body.is_valid(raise_exception=True)
        data = body.validated_data
        unset = home_entities.UNSET
        try:
            entity = home_entities.update_entity(
                actor=request.user,
                entity=entity,
                channel=request_channel(request),
                label=data.get("label", unset),
                room_id=data.get("room_id", unset),
                aliases=data.get("aliases", unset),
                services=data.get("services", unset),
                enabled=data.get("enabled", unset),
                direct=data.get("direct", unset),
            )
        except _REFUSALS as exc:
            return _entity_refusal(exc)
        return Response(HomeEntitySerializer(entity).data)

    def delete(self, request, entity_pk):
        entity = self._entity(request, entity_pk)
        if entity is None:
            return Response(status=status.HTTP_404_NOT_FOUND)
        try:
            home_entities.delete_entity(
                actor=request.user, entity=entity, channel=request_channel(request)
            )
        except _REFUSALS as exc:
            return _entity_refusal(exc)
        return Response(status=status.HTTP_204_NO_CONTENT)


class HomeEntityCandidatesView(APIView):
    """`GET /api/v1/connectors/home-assistant/candidates?workspace=<id>`:
    the editor's pick list from one live, audited `ha_states` read. Reads
    only; nothing is allowlisted until the owner `POST`s an entity."""

    permission_classes = [IsAuthenticated, IsWebChannel]

    def get(self, request):
        query = HomeEntityQuerySerializer(data=request.query_params)
        query.is_valid(raise_exception=True)
        workspace = _personal_workspace(request, query.validated_data["workspace"])
        if workspace is None:
            return Response(status=status.HTTP_404_NOT_FOUND)
        try:
            body = home_entities.entity_candidates(
                actor=request.user, workspace=workspace, channel=request_channel(request)
            )
        except _REFUSALS as exc:
            return _entity_refusal(exc)
        return Response(body)


class HomeDirectSettingsView(APIView):
    """`GET` / `PATCH /api/v1/connectors/home-assistant/direct?workspace=<id>`
    (Phase 13b D6, ADR-018 decisions 6-7): the owner kill switch and the
    volume maximum, with the read-only env kill switch, state, limits, the
    closed service list and the flagged-entity count. Owner, human, web
    channel, personal workspace only (the service re-checks
    `require_owner_web`); a firm or another user's workspace is 404. The
    first `GET` creates the row with the defaults."""

    permission_classes = [IsAuthenticated, IsWebChannel]

    def get(self, request):
        query = HomeDirectQuerySerializer(data=request.query_params)
        query.is_valid(raise_exception=True)
        workspace = _personal_workspace(request, query.validated_data["workspace"])
        if workspace is None:
            return Response(status=status.HTTP_404_NOT_FOUND)
        try:
            row = home_direct.get_settings(
                actor=request.user, workspace=workspace, channel=request_channel(request)
            )
        except _REFUSALS as exc:
            return _entity_refusal(exc)
        return Response(home_direct.settings_view(actor=request.user, workspace=workspace, row=row))

    def patch(self, request):
        body = HomeDirectSettingsWriteSerializer(data=request.data)
        body.is_valid(raise_exception=True)
        data = body.validated_data
        workspace = _personal_workspace(request, data["workspace"])
        if workspace is None:
            return Response(status=status.HTTP_404_NOT_FOUND)
        unset = home_direct.UNSET
        try:
            row = home_direct.update_settings(
                actor=request.user,
                workspace=workspace,
                channel=request_channel(request),
                kill_switch=data.get("kill_switch", unset),
                volume_max=data.get("volume_max", unset),
            )
        except _REFUSALS as exc:
            return _entity_refusal(exc)
        return Response(home_direct.settings_view(actor=request.user, workspace=workspace, row=row))


class HomeDirectCallsView(APIView):
    """`GET /api/v1/connectors/home-assistant/direct/calls?workspace=<id>&limit=`
    (Phase 13b D11): the workspace's direct calls, newest first, at most
    100, through `for_actor()`. Owner web only, personal workspace."""

    permission_classes = [IsAuthenticated, IsWebChannel]

    def get(self, request):
        query = HomeDirectCallsQuerySerializer(data=request.query_params)
        query.is_valid(raise_exception=True)
        workspace = _personal_workspace(request, query.validated_data["workspace"])
        if workspace is None:
            return Response(status=status.HTTP_404_NOT_FOUND)
        try:
            rows = home_direct.list_calls(
                actor=request.user,
                workspace=workspace,
                channel=request_channel(request),
                limit=query.validated_data["limit"],
            )
        except _REFUSALS as exc:
            return _entity_refusal(exc)
        return Response(
            {
                "workspace": str(workspace.pk),
                "results": HomeDirectCallSerializer(rows, many=True).data,
            }
        )


# --- Phase 15 D2: the credential vault (owner, web, personal workspace) ---


def _credential_body(credential):
    """Never the value, the ciphertext or a hash of either."""
    return {
        "id": str(credential.pk),
        "workspace": str(credential.workspace_id),
        "connector": credential.connector,
        "name": credential.name,
        "kind": credential.kind,
        "hint": credential.hint,
        "created_at": credential.created_at.isoformat(),
        "rotated_at": credential.rotated_at.isoformat() if credential.rotated_at else None,
        "last_used_at": credential.last_used_at.isoformat() if credential.last_used_at else None,
        "deleted_at": credential.deleted_at.isoformat() if credential.deleted_at else None,
    }


def _credential_refusal(exc):
    if isinstance(exc, ConnectorPermissionDenied):
        return service_error_response(exc, status.HTTP_403_FORBIDDEN)
    return service_error_response(exc, getattr(exc, "http_status", 400))


def _credential_workspace(request):
    raw = request.query_params.get("workspace")
    try:
        workspace_id = uuid.UUID(str(raw))
    except ValueError:
        return None
    return _personal_workspace(request, workspace_id)


class CredentialListView(APIView):
    """`GET /api/v1/connectors/credentials?workspace=<id>[&trashed=1]` lists
    the vault (no values); `POST` stores one (`connector`, `name`, `kind`,
    `value` -- write-only)."""

    permission_classes = [IsAuthenticated, IsWebChannel]

    def get(self, request):
        workspace = _credential_workspace(request)
        if workspace is None:
            return Response(status=status.HTTP_404_NOT_FOUND)
        try:
            rows = credentials.list_credentials(
                actor=request.user,
                workspace=workspace,
                channel=request_channel(request),
                trashed=request.query_params.get("trashed") == "1",
            )
        except ConnectorServiceError as exc:
            return _credential_refusal(exc)
        return Response(
            {
                "connectors": credentials.known_connectors(),
                "kinds": list(Credential.Kind.values),
                "key_configured": crypto.key_configured(),
                "results": [_credential_body(row) for row in rows],
            }
        )

    def post(self, request):
        workspace = _credential_workspace(request)
        if workspace is None:
            return Response(status=status.HTTP_404_NOT_FOUND)
        body = request.data if isinstance(request.data, dict) else {}
        try:
            credential = credentials.create_credential(
                actor=request.user,
                workspace=workspace,
                channel=request_channel(request),
                connector=body.get("connector"),
                name=body.get("name"),
                kind=body.get("kind"),
                value=body.get("value"),
            )
        except ConnectorServiceError as exc:
            return _credential_refusal(exc)
        return Response(_credential_body(credential), status=status.HTTP_201_CREATED)


class CredentialDetailView(APIView):
    """`DELETE /api/v1/connectors/credentials/<id>` moves it to the trash."""

    permission_classes = [IsAuthenticated, IsWebChannel]

    def delete(self, request, credential_id):
        try:
            credential = credentials.trash_credential(
                actor=request.user, channel=request_channel(request), credential_id=credential_id
            )
        except ConnectorServiceError as exc:
            return _credential_refusal(exc)
        if credential is None:
            return Response(status=status.HTTP_404_NOT_FOUND)
        return Response(status=status.HTTP_204_NO_CONTENT)


class CredentialRotateView(APIView):
    """`POST /api/v1/connectors/credentials/<id>/rotate` `{"value": ...}`."""

    permission_classes = [IsAuthenticated, IsWebChannel]

    def post(self, request, credential_id):
        body = request.data if isinstance(request.data, dict) else {}
        try:
            credential = credentials.rotate_credential(
                actor=request.user,
                channel=request_channel(request),
                credential_id=credential_id,
                value=body.get("value"),
            )
        except ConnectorServiceError as exc:
            return _credential_refusal(exc)
        if credential is None:
            return Response(status=status.HTTP_404_NOT_FOUND)
        return Response(_credential_body(credential))


class CredentialRestoreView(APIView):
    """`POST /api/v1/connectors/credentials/<id>/restore` (ADR-009)."""

    permission_classes = [IsAuthenticated, IsWebChannel]

    def post(self, request, credential_id):
        try:
            credential = credentials.restore_credential(
                actor=request.user, channel=request_channel(request), credential_id=credential_id
            )
        except ConnectorServiceError as exc:
            return _credential_refusal(exc)
        if credential is None:
            return Response(status=status.HTTP_404_NOT_FOUND)
        return Response(_credential_body(credential))


# --- Phase 15 D4: the owner's feed list (owner, web, personal workspace) ---


def _feed_body(feed):
    return {
        "id": str(feed.pk),
        "workspace": str(feed.workspace_id),
        "name": feed.name,
        "url": feed.url,
        "created_at": feed.created_at.isoformat(),
        "deleted_at": feed.deleted_at.isoformat() if feed.deleted_at else None,
    }


class FeedListView(APIView):
    """`GET /api/v1/connectors/feeds?workspace=<id>[&trashed=1]`; `POST`
    adds one (`name`, `url`)."""

    permission_classes = [IsAuthenticated, IsWebChannel]

    def get(self, request):
        workspace = _credential_workspace(request)
        if workspace is None:
            return Response(status=status.HTTP_404_NOT_FOUND)
        try:
            rows = feeds.list_feeds(
                actor=request.user,
                workspace=workspace,
                channel=request_channel(request),
                trashed=request.query_params.get("trashed") == "1",
            )
        except ConnectorServiceError as exc:
            return _credential_refusal(exc)
        return Response({"results": [_feed_body(row) for row in rows]})

    def post(self, request):
        workspace = _credential_workspace(request)
        if workspace is None:
            return Response(status=status.HTTP_404_NOT_FOUND)
        body = request.data if isinstance(request.data, dict) else {}
        try:
            feed = feeds.add_feed(
                actor=request.user,
                workspace=workspace,
                channel=request_channel(request),
                name=body.get("name"),
                url=body.get("url"),
            )
        except ConnectorServiceError as exc:
            return _credential_refusal(exc)
        return Response(_feed_body(feed), status=status.HTTP_201_CREATED)


class FeedDetailView(APIView):
    """`DELETE /api/v1/connectors/feeds/<id>` moves it to the trash."""

    permission_classes = [IsAuthenticated, IsWebChannel]

    def delete(self, request, feed_id):
        try:
            feed = feeds.trash_feed(
                actor=request.user, channel=request_channel(request), feed_id=feed_id
            )
        except ConnectorServiceError as exc:
            return _credential_refusal(exc)
        if feed is None:
            return Response(status=status.HTTP_404_NOT_FOUND)
        return Response(status=status.HTTP_204_NO_CONTENT)


class FeedRestoreView(APIView):
    """`POST /api/v1/connectors/feeds/<id>/restore` (ADR-009)."""

    permission_classes = [IsAuthenticated, IsWebChannel]

    def post(self, request, feed_id):
        try:
            feed = feeds.restore_feed(
                actor=request.user, channel=request_channel(request), feed_id=feed_id
            )
        except ConnectorServiceError as exc:
            return _credential_refusal(exc)
        if feed is None:
            return Response(status=status.HTTP_404_NOT_FOUND)
        return Response(_feed_body(feed))


# --- Phase 17 D4: the browser allowlist (owner, web, personal workspace) ---


def _browser_host_body(row):
    return {
        "id": str(row.pk),
        "workspace": str(row.workspace_id),
        "host": row.host,
        "include_subdomains": row.include_subdomains,
        "created_at": row.created_at.isoformat(),
        "deleted_at": row.deleted_at.isoformat() if row.deleted_at else None,
    }


class BrowserHostListView(APIView):
    """`GET /api/v1/connectors/browser/hosts?workspace=<id>[&trashed=1]`;
    `POST` adds one (`host`, `include_subdomains`)."""

    permission_classes = [IsAuthenticated, IsWebChannel]

    def get(self, request):
        workspace = _credential_workspace(request)
        if workspace is None:
            return Response(status=status.HTTP_404_NOT_FOUND)
        try:
            rows = browser_hosts.list_hosts(
                actor=request.user,
                workspace=workspace,
                channel=request_channel(request),
                trashed=request.query_params.get("trashed") == "1",
            )
        except ConnectorServiceError as exc:
            return _credential_refusal(exc)
        return Response({"results": [_browser_host_body(row) for row in rows]})

    def post(self, request):
        workspace = _credential_workspace(request)
        if workspace is None:
            return Response(status=status.HTTP_404_NOT_FOUND)
        body = request.data if isinstance(request.data, dict) else {}
        try:
            row = browser_hosts.add_host(
                actor=request.user,
                workspace=workspace,
                channel=request_channel(request),
                host=body.get("host"),
                include_subdomains=body.get("include_subdomains", False),
            )
        except ConnectorServiceError as exc:
            return _credential_refusal(exc)
        return Response(_browser_host_body(row), status=status.HTTP_201_CREATED)


class BrowserHostDetailView(APIView):
    """`DELETE /api/v1/connectors/browser/hosts/<id>` moves it to the trash."""

    permission_classes = [IsAuthenticated, IsWebChannel]

    def delete(self, request, host_id):
        try:
            row = browser_hosts.trash_host(
                actor=request.user, channel=request_channel(request), host_id=host_id
            )
        except ConnectorServiceError as exc:
            return _credential_refusal(exc)
        if row is None:
            return Response(status=status.HTTP_404_NOT_FOUND)
        return Response(status=status.HTTP_204_NO_CONTENT)


class BrowserHostRestoreView(APIView):
    """`POST /api/v1/connectors/browser/hosts/<id>/restore` (ADR-009)."""

    permission_classes = [IsAuthenticated, IsWebChannel]

    def post(self, request, host_id):
        try:
            row = browser_hosts.restore_host(
                actor=request.user, channel=request_channel(request), host_id=host_id
            )
        except ConnectorServiceError as exc:
            return _credential_refusal(exc)
        if row is None:
            return Response(status=status.HTTP_404_NOT_FOUND)
        return Response(_browser_host_body(row))


class BrowserCaptureView(APIView):
    """`GET /api/v1/connectors/browser/captures/<id>`: one screenshot as
    `image/png`, for a member of its (personal) workspace over the web,
    within its 7-day retention -- else 404. Never cached, never sniffed,
    never rendered as a document."""

    content_negotiation_class = BinaryContentNegotiation
    permission_classes = [IsAuthenticated, IsWebChannel]

    def get(self, request, capture_id):
        capture = browser_hosts.capture_for_actor(request.user, capture_id)
        if capture is None:
            return Response(status=status.HTTP_404_NOT_FOUND)
        response = HttpResponse(bytes(capture.image), content_type="image/png")
        response["Content-Length"] = str(capture.size)
        response["Cache-Control"] = "private, no-store"
        response["X-Content-Type-Options"] = "nosniff"
        response["Content-Security-Policy"] = "default-src 'none'; sandbox"
        response["Content-Disposition"] = 'inline; filename="friday-capture.png"'
        return response
