"""`/api/v1/channels/...` (Phase 16 D8): the owner's channel accounts,
paired peers and pending pairing requests. Owner-only, web-only (JWT device
session; never allowlisted for a PAT), every write denied inside an
unattended run -- the services enforce all three.

- `GET/POST channels/accounts?workspace=<id>`: list / create (`{"kind"}`)
- `PATCH channels/accounts/<id>`: `enabled`, `personal`, `pairing_mode`
- `GET channels/peers?workspace=<id>`; `POST channels/peers/<id>/revoke`
- `GET channels/pairing?workspace=<id>`: pending requests;
  `POST channels/pairing/<id>/approve` (`{"code"}`) and `.../deny`
- `POST channels/accounts/<id>/email-pairing` (`{"address"}`, D6): starts
  an owner-initiated email pairing; the code is in this response only
- an email account's `PATCH` also takes `email` (its non-secret connection
  settings); its body shows them (never a password: those are in the vault)
"""

import uuid

from rest_framework import status
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from channels import email_config, services
from core.api_errors import service_error_response
from core.channels import CHANNEL_EMAIL, request_channel
from core.permissions import IsWebChannel
from workspaces.models import Workspace


def _workspace(request):
    try:
        workspace_id = uuid.UUID(str(request.query_params.get("workspace")))
    except ValueError:
        return None
    return Workspace.objects.for_actor(request.user, workspace=workspace_id).first()


def _refusal(exc):
    return service_error_response(exc, exc.http_status)


def _iso(value):
    return value.isoformat() if value else None


def account_body(account):
    return {
        "id": str(account.id),
        "workspace": str(account.workspace_id),
        "kind": account.kind,
        "enabled": account.enabled,
        "personal": account.personal,
        "pairing_mode": account.pairing_mode,
        "last_ok_at": _iso(account.last_ok_at),
        "last_error": account.last_error,
        "pairing_locked_until": _iso(account.pairing_locked_until),
        "created_at": _iso(account.created_at),
        # D6: an email account's own connection settings (no secret), and
        # whether its last accepted mail lacked Authentication-Results (N4).
        "email": email_config.account_settings(account) if account.kind == CHANNEL_EMAIL else None,
        "email_auth_unverified": bool((account.state or {}).get(email_config.STATE_AUTH_ABSENT)),
    }


def peer_body(peer):
    return {
        "id": str(peer.id),
        "account": str(peer.account_id),
        "kind": peer.account.kind,
        "display": peer.display,
        "conversation": str(peer.conversation_id),
        "paired_at": _iso(peer.paired_at),
        "revoked_at": _iso(peer.revoked_at),
    }


def request_body(request):
    return {
        "id": str(request.id),
        "account": str(request.account_id),
        "kind": request.account.kind,
        "pairing_mode": request.account.pairing_mode,
        "display": request.display,
        # Only on a `silent` account, where the sender was told nothing.
        "code": request.code_display or None,
        "created_at": _iso(request.created_at),
        "expires_at": _iso(request.expires_at),
    }


class _OwnerWebView(APIView):
    permission_classes = [IsAuthenticated, IsWebChannel]


class AccountListView(_OwnerWebView):
    def get(self, request):
        workspace = _workspace(request)
        if workspace is None:
            return Response(status=status.HTTP_404_NOT_FOUND)
        try:
            rows = services.list_accounts(
                actor=request.user, workspace=workspace, channel=request_channel(request)
            )
        except services.ChannelServiceError as exc:
            return _refusal(exc)
        return Response({"results": [account_body(row) for row in rows]})

    def post(self, request):
        workspace = _workspace(request)
        if workspace is None:
            return Response(status=status.HTTP_404_NOT_FOUND)
        body = request.data if isinstance(request.data, dict) else {}
        try:
            account = services.create_account(
                actor=request.user,
                workspace=workspace,
                channel=request_channel(request),
                kind=body.get("kind"),
            )
        except services.ChannelServiceError as exc:
            return _refusal(exc)
        return Response(account_body(account), status=status.HTTP_201_CREATED)


class AccountDetailView(_OwnerWebView):
    def patch(self, request, account_id):
        body = request.data if isinstance(request.data, dict) else None
        try:
            account = services.update_account(
                actor=request.user,
                channel=request_channel(request),
                account_id=account_id,
                changes=body,
            )
        except services.ChannelServiceError as exc:
            return _refusal(exc)
        if account is None:
            return Response(status=status.HTTP_404_NOT_FOUND)
        return Response(account_body(account))


class PeerListView(_OwnerWebView):
    def get(self, request):
        workspace = _workspace(request)
        if workspace is None:
            return Response(status=status.HTTP_404_NOT_FOUND)
        try:
            rows = services.list_peers(
                actor=request.user, workspace=workspace, channel=request_channel(request)
            )
        except services.ChannelServiceError as exc:
            return _refusal(exc)
        return Response({"results": [peer_body(row) for row in rows]})


class PeerRevokeView(_OwnerWebView):
    def post(self, request, peer_id):
        try:
            peer = services.revoke_peer(
                actor=request.user, channel=request_channel(request), peer_id=peer_id
            )
        except services.ChannelServiceError as exc:
            return _refusal(exc)
        if peer is None:
            return Response(status=status.HTTP_404_NOT_FOUND)
        return Response(peer_body(peer))


class PairingListView(_OwnerWebView):
    def get(self, request):
        workspace = _workspace(request)
        if workspace is None:
            return Response(status=status.HTTP_404_NOT_FOUND)
        try:
            rows = services.list_pairing_requests(
                actor=request.user, workspace=workspace, channel=request_channel(request)
            )
        except services.ChannelServiceError as exc:
            return _refusal(exc)
        return Response({"results": [request_body(row) for row in rows]})


class PairingApproveView(_OwnerWebView):
    def post(self, request, request_id):
        body = request.data if isinstance(request.data, dict) else {}
        try:
            peer = services.approve_pairing(
                actor=request.user,
                channel=request_channel(request),
                request_id=request_id,
                code=body.get("code"),
            )
        except services.ChannelServiceError as exc:
            return _refusal(exc)
        if peer is None:
            return Response(status=status.HTTP_404_NOT_FOUND)
        return Response(peer_body(peer), status=status.HTTP_201_CREATED)


class EmailPairingStartView(_OwnerWebView):
    def post(self, request, account_id):
        body = request.data if isinstance(request.data, dict) else {}
        try:
            started = services.start_email_pairing(
                actor=request.user,
                channel=request_channel(request),
                account_id=account_id,
                address=body.get("address"),
            )
        except services.ChannelServiceError as exc:
            return _refusal(exc)
        if started is None:
            return Response(status=status.HTTP_404_NOT_FOUND)
        pairing_request, code = started
        # The code is shown once, here; only its hash is kept.
        return Response(
            {"request": request_body(pairing_request), "code": code},
            status=status.HTTP_201_CREATED,
        )


class PairingDenyView(_OwnerWebView):
    def post(self, request, request_id):
        try:
            denied = services.deny_pairing(
                actor=request.user, channel=request_channel(request), request_id=request_id
            )
        except services.ChannelServiceError as exc:
            return _refusal(exc)
        if denied is None:
            return Response(status=status.HTTP_404_NOT_FOUND)
        return Response(status=status.HTTP_204_NO_CONTENT)
