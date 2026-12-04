"""The owner's feed list (Phase 15 D4).

The `feeds` connector reads a feed by **name**; the URL behind a name is
set only here, by the installation owner over the web, in the personal
workspace (CLAUDE.md rule 4: no tool, flow or model can add a URL Friday
will fetch). A URL must be https, port 443, a DNS name (no IP literal, no
userinfo) that resolves to public addresses -- checked on save, and the
SSRF guard re-checks every fetch (a URL that later resolves private fails
closed). Deleting is the ADR-009 trash move (restorable on /trash, purged
TRASH_RETENTION_DAYS later). Audited `connector.feed_added` /
`_trashed` / `_restored` / `_purged` with the name and host only.
"""

import re
from datetime import timedelta
from urllib.parse import urlsplit

from django.conf import settings
from django.db import IntegrityError, transaction
from django.utils import timezone

from audit.services import record_audit
from connectors import http_guard
from connectors.models import FEED_URL_MAX_CHARS, Feed
from connectors.services import ConnectorPermissionDenied, ConnectorServiceError
from core.owner_web import OwnerWebRequired, require_owner_web
from core.unattended import deny_if_unattended
from workspaces.models import Workspace

NAME_RE = re.compile(r"\A[a-z][a-z0-9_]{0,63}\Z")
MAX_FEEDS = 100


class FeedError(ConnectorServiceError):
    code = "feed.invalid"
    http_status = 400


class FeedConflict(FeedError):
    code = "feed.conflict"
    http_status = 409


class FeedPermissionDenied(ConnectorPermissionDenied):
    """Not the owner over the web, or not the personal workspace (403)."""


def require_feeds_owner_web(*, actor, workspace, channel, effect="feed_write"):
    deny_if_unattended(effect)
    try:
        require_owner_web(actor=actor, workspace=workspace, channel=channel)
    except OwnerWebRequired as exc:
        raise FeedPermissionDenied(str(exc)) from exc
    if workspace.type != Workspace.Type.PERSONAL:
        raise FeedPermissionDenied("Feeds belong to the personal workspace.")


def check_feed_url(url, *, resolve=True, resolver=None):
    """`(host, path_with_query)` of an acceptable feed URL, or FeedError."""
    if not isinstance(url, str) or len(url) > FEED_URL_MAX_CHARS or not url.isascii():
        raise FeedError("Not a feed URL (ASCII only; use the punycode form).")
    try:
        parts = urlsplit(url.strip())
    except ValueError:
        raise FeedError("Not a feed URL.") from None
    if parts.scheme != "https" or parts.username or parts.password or parts.fragment:
        raise FeedError("A feed URL is https without credentials or fragment.")
    try:
        port = parts.port
    except ValueError:
        raise FeedError("Not a feed URL.") from None
    if port not in (None, 443):
        raise FeedError("A feed URL uses the standard https port.")
    try:
        host = http_guard.check_host(parts.hostname or "")
        if resolve:
            http_guard.resolve_public(host, **({"resolver": resolver} if resolver else {}))
    except http_guard.GuardRefused as exc:
        raise FeedError(f"The feed host is not allowed ({exc.code}).") from None
    path = parts.path or "/"
    return host, path, parts.query


def _audit(action, *, actor, workspace, feed, actor_type="human"):
    record_audit(
        action=action,
        actor=actor,
        actor_type=actor_type,
        workspace=workspace,
        resource=feed,
        metadata={"name": feed.name, "host": urlsplit(feed.url).hostname or ""},
    )


def list_feeds(*, actor, workspace, channel, trashed=False):
    require_feeds_owner_web(actor=actor, workspace=workspace, channel=channel, effect="feed_read")
    rows = Feed.all_objects.for_actor(actor, workspace=workspace)
    return rows.filter(deleted_at__isnull=not trashed).order_by("name")


def add_feed(*, actor, workspace, channel, name, url):
    require_feeds_owner_web(actor=actor, workspace=workspace, channel=channel)
    if not isinstance(name, str) or not NAME_RE.match(name):
        raise FeedError("The name must be lowercase letters, digits and underscores.")
    check_feed_url(url)
    if Feed.all_objects.filter(workspace=workspace).count() >= MAX_FEEDS:
        raise FeedError("Too many feeds.")
    try:
        with transaction.atomic():
            feed = Feed.objects.create(
                workspace=workspace, name=name, url=url.strip(), created_by=actor
            )
    except IntegrityError:
        raise FeedConflict("A feed with this name exists (maybe in the trash).") from None
    _audit("connector.feed_added", actor=actor, workspace=workspace, feed=feed)
    return feed


def _personal(queryset):
    return queryset.filter(workspace__type=Workspace.Type.PERSONAL)


def trash_feed(*, actor, channel, feed_id):
    feed = _personal(Feed.objects.for_actor(actor)).filter(pk=feed_id).first()
    if feed is None:
        return None
    require_feeds_owner_web(actor=actor, workspace=feed.workspace, channel=channel)
    if not Feed.objects.filter(pk=feed.pk).update(deleted_at=timezone.now()):
        return None
    _audit("connector.feed_trashed", actor=actor, workspace=feed.workspace, feed=feed)
    return feed


def restore_feed(*, actor, channel, feed_id):
    feed = (
        _personal(Feed.all_objects.for_actor(actor))
        .filter(pk=feed_id, deleted_at__isnull=False)
        .first()
    )
    if feed is None:
        return None
    require_feeds_owner_web(actor=actor, workspace=feed.workspace, channel=channel)
    if not Feed.all_objects.filter(pk=feed.pk, deleted_at__isnull=False).update(deleted_at=None):
        return None
    feed.refresh_from_db()
    _audit("connector.feed_restored", actor=actor, workspace=feed.workspace, feed=feed)
    return feed


def purge_expired_trashed_feeds(now=None):
    now = now or timezone.now()
    cutoff = now - timedelta(days=settings.TRASH_RETENTION_DAYS)
    purged = 0
    for feed in Feed.all_objects.filter(deleted_at__lt=cutoff).select_related("workspace"):
        deleted, _ = Feed.all_objects.filter(pk=feed.pk, deleted_at__lt=cutoff).delete()
        if deleted:
            _audit(
                "connector.feed_purged",
                actor=None,
                actor_type="system",
                workspace=feed.workspace,
                feed=feed,
            )
            purged += 1
    return purged


def live_feed(workspace, name):
    return Feed.objects.filter(workspace=workspace, name=name).first()
