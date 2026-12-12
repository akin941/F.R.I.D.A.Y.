"""The Workshop voice-drafts API (Phase 7b brief D4, D13; branch 1):
`GET drafts`, `GET drafts/<id>`, `POST drafts/<id>/dismiss`.

The same doors as every Workshop view (`views.py`): the owner's trusted
web session only (a PAT, a node secret or a node voice token is refused by
authentication, 401; an agent, a member or a non-owner by the permission
classes, 403), the owner's personal workspace only (a company workspace is
403 `personal_only`), every row through `for_actor()`. Only live drafts are
reachable: a missing, expired, used, dismissed or another workspace's draft
is a plain 404. Dismiss is a confirm-class in-app write (the owner's
click). The draft's text is data, served as JSON and shown as plain text;
nothing here sends it anywhere.
"""

from rest_framework.response import Response
from rest_framework.views import APIView

from apps.modules.workshop import drafts, services
from apps.modules.workshop.models import WorkshopDraft
from apps.modules.workshop.views import _PERMISSIONS, _error, _not_found, _owned_workspace
from core.channels import request_channel


def draft_payload(draft):
    return {
        "id": str(draft.pk),
        # The transcript: data, shown as plain text, never a prompt here.
        "text": draft.text,
        "source": draft.source,
        "created_at": draft.created_at.isoformat(),
        "expires_at": draft.expires_at.isoformat(),
        "opened_at": draft.opened_at.isoformat() if draft.opened_at else None,
    }


def _live_drafts(request, workspace):
    return drafts.live(WorkshopDraft.objects.for_actor(request.user).filter(workspace=workspace))


def _draft(request, draft_id):
    """`(workspace, draft, None)` or `(None, None, error response)`."""
    workspace, error = _owned_workspace(request)
    if error is not None:
        return None, None, error
    draft = _live_drafts(request, workspace).filter(pk=draft_id).first()
    if draft is None:
        return None, None, _not_found()
    return workspace, draft, None


class DraftListView(APIView):
    """`GET drafts`: the live voice drafts, newest first."""

    permission_classes = _PERMISSIONS

    def get(self, request):
        workspace, error = _owned_workspace(request)
        if error is not None:
            return error
        rows = _live_drafts(request, workspace).order_by("-created_at")
        return Response({"drafts": [draft_payload(row) for row in rows[:100]]})


class DraftDetailView(APIView):
    """`GET drafts/<id>`: one live draft; the first read sets `opened_at`."""

    permission_classes = _PERMISSIONS

    def get(self, request, draft_id):
        _workspace, draft, error = _draft(request, draft_id)
        if error is not None:
            return error
        return Response(draft_payload(drafts.mark_opened(draft)))


class DraftDismissView(APIView):
    """`POST drafts/<id>/dismiss`: hide a live draft (no body)."""

    permission_classes = _PERMISSIONS

    def post(self, request, draft_id):
        workspace, draft, error = _draft(request, draft_id)
        if error is not None:
            return error
        try:
            services.require_owner(
                actor=request.user, workspace=workspace, channel=request_channel(request)
            )
        except services.WorkshopError as exc:
            return _error(exc)
        drafts.dismiss(draft, actor=request.user)
        return Response({"id": str(draft.pk), "dismissed": True})
