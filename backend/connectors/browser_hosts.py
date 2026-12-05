"""The owner's browser allowlist and the screenshot store (Phase 17 D4,
ADR-021 decision 6).

`BrowserAllowedHost` rows are set only here, by the installation owner
over the web, in the personal workspace (CLAUDE.md rule 4: no tool, flow,
page or model can widen where Friday's browser may go). A host is a DNS
name (`http_guard.check_host`: no IP literal, no single-label or
`localhost` name, no port, no scheme); its addresses are not resolved on
save -- the bridge and the `egress-proxy` sidecar check every resolved
address at call time (public only, pinned dial). A row covers its own
host, and its subdomains only when `include_subdomains` is set. Deleting
is the ADR-009 trash move (restorable on /trash, purged
`TRASH_RETENTION_DAYS` later). Audited `connector.browser_host_added` /
`_trashed` / `_restored` / `_purged` with the host only.

`BrowserCapture` rows (the PNGs `browser_screenshot` took) live
`CAPTURE_RETENTION` (7 days); the owner reads one through the capture view
(own workspace only, web only).
"""

from datetime import timedelta

from django.conf import settings
from django.db import IntegrityError, transaction
from django.utils import timezone

from audit.services import record_audit
from connectors import http_guard
from connectors.models import BrowserAllowedHost, BrowserCapture
from connectors.services import ConnectorPermissionDenied, ConnectorServiceError
from core.owner_web import OwnerWebRequired, require_owner_web
from core.unattended import deny_if_unattended
from workspaces.models import Workspace

MAX_HOSTS = 50
CAPTURE_RETENTION = timedelta(days=7)


class BrowserHostError(ConnectorServiceError):
    code = "browser_host.invalid"
    http_status = 400


class BrowserHostConflict(BrowserHostError):
    code = "browser_host.conflict"
    http_status = 409


class BrowserHostPermissionDenied(ConnectorPermissionDenied):
    """Not the owner over the web, or not the personal workspace (403)."""


def require_browser_owner_web(*, actor, workspace, channel, effect="browser_host_write"):
    deny_if_unattended(effect)
    try:
        require_owner_web(actor=actor, workspace=workspace, channel=channel)
    except OwnerWebRequired as exc:
        raise BrowserHostPermissionDenied(str(exc)) from exc
    if workspace.type != Workspace.Type.PERSONAL:
        raise BrowserHostPermissionDenied(
            "The browser allowlist belongs to the personal workspace."
        )


def normalize_host(value) -> str:
    """A lowercase DNS name, or `BrowserHostError`."""
    if not isinstance(value, str) or not value.isascii():
        raise BrowserHostError("A host is an ASCII DNS name (use the punycode form).")
    try:
        return http_guard.check_host(value)
    except http_guard.GuardRefused as exc:
        raise BrowserHostError(f"The host is not allowed ({exc.code}).") from None


def host_covered(host: str, entries) -> bool:
    """Whether `host` (already lowercase) is on the allowlist `entries`
    (`(host, include_subdomains)` pairs): an exact match, or a subdomain of
    an entry that includes subdomains. Never a suffix match without a dot
    boundary (`evilexample.com` is not under `example.com`)."""
    host = (host or "").lower().rstrip(".")
    if not host:
        return False
    for entry, subdomains in entries:
        if host == entry or (subdomains and host.endswith("." + entry)):
            return True
    return False


def live_entries(workspace) -> list:
    """The workspace's live allowlist as `(host, include_subdomains)`
    pairs -- what the bridge checks and hands to the proxy. Friday-internal
    (the worker runs the read for its own row's workspace)."""
    return list(
        BrowserAllowedHost.objects.filter(workspace=workspace)
        .order_by("host")
        .values_list("host", "include_subdomains")
    )


def entries_for_actor(actor, workspace) -> list:
    """The same list, scoped through `for_actor` (a chat turn's check)."""
    return list(
        BrowserAllowedHost.objects.for_actor(actor, workspace=workspace)
        .order_by("host")
        .values_list("host", "include_subdomains")
    )


def _audit(action, *, actor, workspace, row, actor_type="human"):
    record_audit(
        action=action,
        actor=actor,
        actor_type=actor_type,
        workspace=workspace,
        resource=row,
        metadata={"host": row.host, "include_subdomains": row.include_subdomains},
    )


def list_hosts(*, actor, workspace, channel, trashed=False):
    require_browser_owner_web(
        actor=actor, workspace=workspace, channel=channel, effect="browser_host_read"
    )
    rows = BrowserAllowedHost.all_objects.for_actor(actor, workspace=workspace)
    return rows.filter(deleted_at__isnull=not trashed).order_by("host")


def add_host(*, actor, workspace, channel, host, include_subdomains=False):
    require_browser_owner_web(actor=actor, workspace=workspace, channel=channel)
    host = normalize_host(host)
    if not isinstance(include_subdomains, bool):
        raise BrowserHostError("include_subdomains is true or false.")
    if BrowserAllowedHost.all_objects.filter(workspace=workspace).count() >= MAX_HOSTS:
        raise BrowserHostError("Too many hosts.")
    try:
        with transaction.atomic():
            row = BrowserAllowedHost.objects.create(
                workspace=workspace,
                host=host,
                include_subdomains=include_subdomains,
                created_by=actor,
            )
    except IntegrityError:
        raise BrowserHostConflict("This host is listed already (maybe in the trash).") from None
    _audit("connector.browser_host_added", actor=actor, workspace=workspace, row=row)
    return row


def _personal(queryset):
    return queryset.filter(workspace__type=Workspace.Type.PERSONAL)


def trash_host(*, actor, channel, host_id):
    row = _personal(BrowserAllowedHost.objects.for_actor(actor)).filter(pk=host_id).first()
    if row is None:
        return None
    require_browser_owner_web(actor=actor, workspace=row.workspace, channel=channel)
    if not BrowserAllowedHost.objects.filter(pk=row.pk).update(deleted_at=timezone.now()):
        return None
    _audit("connector.browser_host_trashed", actor=actor, workspace=row.workspace, row=row)
    return row


def restore_host(*, actor, channel, host_id):
    row = (
        _personal(BrowserAllowedHost.all_objects.for_actor(actor))
        .filter(pk=host_id, deleted_at__isnull=False)
        .first()
    )
    if row is None:
        return None
    require_browser_owner_web(actor=actor, workspace=row.workspace, channel=channel)
    if not BrowserAllowedHost.all_objects.filter(pk=row.pk, deleted_at__isnull=False).update(
        deleted_at=None
    ):
        return None
    row.refresh_from_db()
    _audit("connector.browser_host_restored", actor=actor, workspace=row.workspace, row=row)
    return row


def purge_expired_trashed_hosts(now=None):
    now = now or timezone.now()
    cutoff = now - timedelta(days=settings.TRASH_RETENTION_DAYS)
    purged = 0
    for row in BrowserAllowedHost.all_objects.filter(deleted_at__lt=cutoff).select_related(
        "workspace"
    ):
        deleted, _ = BrowserAllowedHost.all_objects.filter(
            pk=row.pk, deleted_at__lt=cutoff
        ).delete()
        if deleted:
            _audit(
                "connector.browser_host_purged",
                actor=None,
                actor_type="system",
                workspace=row.workspace,
                row=row,
            )
            purged += 1
    return purged


# --- captures ---


def capture_for_actor(actor, capture_id):
    """One live capture the actor may see (its workspace's member, a
    personal workspace, within retention), else None."""
    cutoff = timezone.now() - CAPTURE_RETENTION
    return (
        _personal(BrowserCapture.objects.for_actor(actor))
        .filter(pk=capture_id, created_at__gte=cutoff)
        .first()
    )


def purge_expired_captures(now=None) -> int:
    cutoff = (now or timezone.now()) - CAPTURE_RETENTION
    deleted, _ = BrowserCapture.objects.filter(created_at__lt=cutoff).delete()
    return deleted
