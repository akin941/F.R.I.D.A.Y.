"""Telegram link management (MVP 9 §4) -- web/JWT-authenticated only, the
same as minting a PersonalAccessToken (accounts/views.py): both mint or
manage a credential a low-trust channel could otherwise use to reach in and
widen its own trust, so neither is ever allowlisted for PAT auth. The
webhook view (below) is the one deliberate exception -- Telegram itself is
not a Friday user and holds no JWT, so it authenticates via a shared
secret header instead (see TelegramWebhookView), and only in
`TELEGRAM_MODE=webhook` (Phase 16 D3: the default poll mode listens on
nothing, so the view answers 404).

A link is a `channels.ChannelPeer` on the workspace's Telegram account
(Phase 16 D3): status reads it, unlink revokes it (its Conversation stays,
ADR-009). Telegram links belong to the personal workspace (D1)."""

import hmac
import secrets
import uuid
from datetime import timedelta

from django.conf import settings
from django.utils import timezone
from rest_framework import status
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from channels.adapters.telegram import has_token
from channels.models import ChannelAccount, ChannelPeer
from channels.services import ChannelServiceError, revoke_own_linked_peers
from core.api_errors import service_error_response
from core.channels import CHANNEL_TELEGRAM, request_channel
from core.permissions import IsWebChannel
from integrations.models import TelegramLinkCode
from integrations.serializers import TelegramLinkCodeCreateSerializer
from integrations.tasks import process_telegram_update
from workspaces.models import Workspace

# Short-lived on purpose: a code pasted into Telegram within a few minutes
# of being generated, never a standing credential.
LINK_CODE_TTL_MINUTES = 10


def _resolve_workspace(request):
    """Validate the `workspace` query param and return (workspace, error).
    Mirrors every other app's identical helper (agents.views, etc.)."""
    workspace_id = request.query_params.get("workspace")
    if not workspace_id:
        return None, Response(
            {"detail": "workspace query parameter is required."},
            status=status.HTTP_400_BAD_REQUEST,
        )
    try:
        workspace_uuid = uuid.UUID(workspace_id)
    except ValueError:
        return None, Response(
            {"detail": "workspace must be a valid UUID."}, status=status.HTTP_400_BAD_REQUEST
        )
    workspace = Workspace.objects.for_actor(request.user, workspace=workspace_uuid).first()
    if workspace is None:
        return None, Response(status=status.HTTP_404_NOT_FOUND)
    return workspace, None


class TelegramLinkCodeCreateView(APIView):
    permission_classes = [IsAuthenticated, IsWebChannel]

    def post(self, request):
        serializer = TelegramLinkCodeCreateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        workspace = Workspace.objects.for_actor(
            request.user, workspace=serializer.validated_data["workspace"]
        ).first()
        if workspace is None:
            return Response(status=status.HTTP_404_NOT_FOUND)
        if workspace.type != Workspace.Type.PERSONAL:
            return Response(
                {"detail": "Telegram links belong to the personal workspace."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        code = secrets.token_urlsafe(16)
        expires_at = timezone.now() + timedelta(minutes=LINK_CODE_TTL_MINUTES)
        TelegramLinkCode.objects.create(
            workspace=workspace, user=request.user, code=code, expires_at=expires_at
        )
        return Response({"code": code, "expires_at": expires_at}, status=status.HTTP_201_CREATED)


def _linked_peers(request, workspace):
    return (
        ChannelPeer.objects.for_actor(request.user, workspace=workspace)
        .filter(account__kind=CHANNEL_TELEGRAM, user=request.user, revoked_at__isnull=True)
        .order_by("-paired_at")
    )


class TelegramLinkStatusView(APIView):
    permission_classes = [IsAuthenticated, IsWebChannel]

    def get(self, request):
        workspace, error = _resolve_workspace(request)
        if error is not None:
            return error
        peer = _linked_peers(request, workspace).first()
        if peer is None:
            return Response({"linked": False, "chat_id": None, "linked_at": None})
        return Response({"linked": True, "chat_id": peer.external_id, "linked_at": peer.paired_at})


class TelegramUnlinkView(APIView):
    permission_classes = [IsAuthenticated, IsWebChannel]

    def delete(self, request):
        workspace, error = _resolve_workspace(request)
        if error is not None:
            return error
        # A revoke, not a delete: the peer is silenced and its Conversation
        # and Messages stay (ADR-009); audited as `channel.peer.revoked`.
        try:
            revoke_own_linked_peers(
                actor=request.user,
                channel=request_channel(request),
                workspace=workspace,
                kind=CHANNEL_TELEGRAM,
            )
        except ChannelServiceError as exc:
            return service_error_response(exc, exc.http_status)
        return Response(status=status.HTTP_204_NO_CONTENT)


def _vault_token_configured():
    return any(
        has_token(account)
        for account in ChannelAccount.objects.filter(
            kind=CHANNEL_TELEGRAM, enabled=True
        ).select_related("workspace")
    )


class TelegramWebhookView(APIView):
    """Telegram is not a Friday user and holds no JWT -- authenticity is
    verified via the `X-Telegram-Bot-Api-Secret-Token` header instead
    (Telegram's own documented webhook-authenticity mechanism, set via
    `manage.py register_telegram_webhook`). Rejects with 403 before
    touching the database or enqueuing anything if the header doesn't
    match. On a verified request, this view does the minimum possible
    work -- enqueue the raw update and return 200 immediately -- the
    actual work (a possibly slow LLM gateway call) must never run inside
    this response cycle, or Telegram's at-least-once redelivery would
    double-process a slow reply."""

    permission_classes = [AllowAny]
    authentication_classes = []

    def post(self, request):
        # Poll mode (the default, Phase 16 D3): nothing listens for Telegram.
        if settings.TELEGRAM_MODE != "webhook":
            return Response(status=status.HTTP_404_NOT_FOUND)
        provided = request.headers.get("X-Telegram-Bot-Api-Secret-Token", "")
        configured = settings.TELEGRAM_WEBHOOK_SECRET
        # An unconfigured secret must never "match" an empty/missing
        # header -- fail closed, not fail open. hmac.compare_digest for a
        # timing-safe comparison of the two. Also require a bot token: the
        # documented setup registers the webhook only once both are set, so
        # a missing token means this deployment isn't actually configured
        # for Telegram yet -- accepting traffic anyway would let a /link
        # update consume a code and create a link before the reply attempt
        # fails against an invalid Bot API URL (Codex review, branch 3
        # round 4).
        # Phase 16: the token may live in the vault only (an enabled
        # Telegram account's `channel_telegram/bot_token`); either source
        # counts. Checked after the secret, so an unauthenticated caller
        # never triggers a vault read.
        if not configured or not hmac.compare_digest(configured, provided):
            return Response(status=status.HTTP_403_FORBIDDEN)
        if not settings.TELEGRAM_BOT_TOKEN and not _vault_token_configured():
            return Response(status=status.HTTP_403_FORBIDDEN)

        process_telegram_update.delay(request.data)
        return Response(status=status.HTTP_200_OK)
