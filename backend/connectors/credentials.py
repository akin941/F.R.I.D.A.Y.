"""The credential vault (Phase 15 D2, v2-d7).

A credential is a secret the owner typed for one connector: an API key, a
bearer token or `user:password`. Rules:

- **Owner over the web, personal workspace only** (`require_owner_web`);
  no tool, flow, wake route, schedule or connector path creates, rotates,
  trashes or restores one (CLAUDE.md rule 4). Inside an unattended run
  every write is denied (`credential_write`).
- **Write-only values.** Create and rotate take the value; nothing ever
  returns it, its ciphertext, or a hash of it. `hint` is the last four
  characters, only for values of at least 16 characters.
- **Encrypted at rest** with `core.crypto` (FRIDAY_CREDENTIAL_KEY, rotatable
  through FRIDAY_CREDENTIAL_KEY_PREVIOUS); decrypted only by
  `credential_value` inside a connector call (Phase 15 D3), never in a
  Celery argument, `repr`, exception or log line.
- **Bound to one connector.** `credential_value(workspace, connector, name)`
  answers only for that manifest name, so one host's token can never be
  sent to another.
- **ADR-009.** Delete is the trash move (unusable at once, restorable on
  `/trash`); the daily sweep deletes rows trashed TRASH_RETENTION_DAYS ago.

Audited `connector.credential_created` / `_rotated` / `_trashed` /
`_restored` / `_purged` with the connector, name and kind -- never the
value.
"""

import re
from datetime import timedelta

from django.conf import settings
from django.db import IntegrityError, transaction
from django.utils import timezone

from audit.services import record_audit
from connectors.manifest import list_manifests
from connectors.models import (
    CREDENTIAL_HINT_MIN_VALUE_CHARS,
    CREDENTIAL_VALUE_MAX_CHARS,
    Credential,
)
from connectors.services import ConnectorPermissionDenied, ConnectorServiceError
from core import crypto
from core.owner_web import OwnerWebRequired, require_owner_web
from core.unattended import deny_if_unattended
from workspaces.models import Workspace

NAME_RE = re.compile(r"\A[a-z][a-z0-9_]{0,63}\Z")
# `last_used_at` is written at most this often per credential.
LAST_USED_RESOLUTION = timedelta(minutes=1)


class CredentialError(ConnectorServiceError):
    code = "credential.invalid"
    http_status = 400


class CredentialConflict(CredentialError):
    code = "credential.conflict"
    http_status = 409


class CredentialKeyUnavailable(CredentialError):
    """No usable FRIDAY_CREDENTIAL_KEY: nothing can be stored or read."""

    code = "credential_key_missing"
    http_status = 503


class CredentialUnavailable(Exception):
    """`credential_value` found no live, readable credential. A closed
    code only; the caller maps it to its own refusal."""

    def __init__(self, code):
        self.code = code
        super().__init__(code)


class CredentialPermissionDenied(ConnectorPermissionDenied):
    """Not the owner over the web, or not the personal workspace (403)."""


def known_connectors() -> list[str]:
    """Manifest names a credential may be bound to: every active connector
    and every vault-only stub (Phase 16 N2: the `channel_*` secrets), never
    a blocked placeholder."""
    return sorted(m.name for m in list_manifests() if m.stub or not m.blocked)


def require_vault_owner_web(*, actor, workspace, channel, effect="credential_write"):
    deny_if_unattended(effect)
    try:
        require_owner_web(actor=actor, workspace=workspace, channel=channel)
    except OwnerWebRequired as exc:
        raise CredentialPermissionDenied(str(exc)) from exc
    if workspace.type != Workspace.Type.PERSONAL:
        raise CredentialPermissionDenied("Credentials belong to the personal workspace.")


def _audit(action, *, actor, workspace, credential):
    record_audit(
        action=action,
        actor=actor,
        workspace=workspace,
        resource=credential,
        metadata={
            "connector": credential.connector,
            "name": credential.name,
            "kind": credential.kind,
        },
    )


def _clean_value(value):
    if not isinstance(value, str) or not value.strip():
        raise CredentialError("A value is required.")
    if len(value) > CREDENTIAL_VALUE_MAX_CHARS:
        raise CredentialError("The value is too long.")
    if any(ch in value for ch in "\r\n\x00"):
        raise CredentialError("The value cannot contain line breaks.")
    return value


def _check_kind_value(kind, value):
    if kind == Credential.Kind.BASIC and ":" not in value:
        raise CredentialError("A basic credential is user:password.")


def _hint(value):
    return value[-4:] if len(value) >= CREDENTIAL_HINT_MIN_VALUE_CHARS else ""


def _encrypt(value):
    try:
        return crypto.encrypt(value)
    except crypto.CredentialKeyMissing:
        raise CredentialKeyUnavailable(
            "Set FRIDAY_CREDENTIAL_KEY on the server to store credentials."
        ) from None


def list_credentials(*, actor, workspace, channel, trashed=False):
    require_vault_owner_web(
        actor=actor, workspace=workspace, channel=channel, effect="credential_read"
    )
    rows = Credential.all_objects.for_actor(actor, workspace=workspace)
    return rows.filter(deleted_at__isnull=not trashed).order_by("connector", "name")


def create_credential(*, actor, workspace, channel, connector, name, kind, value):
    require_vault_owner_web(actor=actor, workspace=workspace, channel=channel)
    if connector not in known_connectors():
        raise CredentialError("Unknown connector.")
    if not isinstance(name, str) or not NAME_RE.match(name):
        raise CredentialError("The name must be lowercase letters, digits and underscores.")
    if kind not in Credential.Kind.values:
        raise CredentialError("Unknown credential kind.")
    value = _clean_value(value)
    _check_kind_value(kind, value)
    try:
        with transaction.atomic():
            credential = Credential.objects.create(
                workspace=workspace,
                connector=connector,
                name=name,
                kind=kind,
                ciphertext=_encrypt(value),
                hint=_hint(value),
                created_by=actor,
            )
    except IntegrityError:
        raise CredentialConflict(
            "A credential with this name exists (maybe in the trash)."
        ) from None
    _audit("connector.credential_created", actor=actor, workspace=workspace, credential=credential)
    return credential


def _live(actor, credential_id):
    # Only personal-workspace rows are addressable (a firm row is 404).
    return (
        Credential.objects.for_actor(actor)
        .filter(pk=credential_id, workspace__type=Workspace.Type.PERSONAL)
        .first()
    )


def rotate_credential(*, actor, channel, credential_id, value):
    credential = _live(actor, credential_id)
    if credential is None:
        return None
    require_vault_owner_web(actor=actor, workspace=credential.workspace, channel=channel)
    value = _clean_value(value)
    _check_kind_value(credential.kind, value)
    now = timezone.now()
    updated = Credential.objects.filter(pk=credential.pk, deleted_at__isnull=True).update(
        ciphertext=_encrypt(value), hint=_hint(value), rotated_at=now, updated_at=now
    )
    if not updated:
        return None  # trashed meanwhile
    credential.refresh_from_db()
    _audit(
        "connector.credential_rotated",
        actor=actor,
        workspace=credential.workspace,
        credential=credential,
    )
    return credential


def trash_credential(*, actor, channel, credential_id):
    credential = _live(actor, credential_id)
    if credential is None:
        return None
    require_vault_owner_web(actor=actor, workspace=credential.workspace, channel=channel)
    now = timezone.now()
    updated = Credential.objects.filter(pk=credential.pk).update(deleted_at=now, updated_at=now)
    if not updated:
        return None
    _audit(
        "connector.credential_trashed",
        actor=actor,
        workspace=credential.workspace,
        credential=credential,
    )
    return credential


def restore_credential(*, actor, channel, credential_id):
    credential = (
        Credential.all_objects.for_actor(actor)
        .filter(
            pk=credential_id,
            deleted_at__isnull=False,
            workspace__type=Workspace.Type.PERSONAL,
        )
        .first()
    )
    if credential is None:
        return None
    require_vault_owner_web(actor=actor, workspace=credential.workspace, channel=channel)
    updated = Credential.all_objects.filter(pk=credential.pk, deleted_at__isnull=False).update(
        deleted_at=None, updated_at=timezone.now()
    )
    if not updated:
        return None
    credential.refresh_from_db()
    _audit(
        "connector.credential_restored",
        actor=actor,
        workspace=credential.workspace,
        credential=credential,
    )
    return credential


def purge_expired_trashed_credentials(now=None):
    """Retention sweep (ADR-009): delete credentials trashed more than
    TRASH_RETENTION_DAYS ago (the ciphertext goes with the row)."""
    now = now or timezone.now()
    cutoff = now - timedelta(days=settings.TRASH_RETENTION_DAYS)
    purged = 0
    for credential in Credential.all_objects.filter(deleted_at__lt=cutoff).select_related(
        "workspace"
    ):
        with transaction.atomic():
            deleted, _ = Credential.all_objects.filter(
                pk=credential.pk, deleted_at__lt=cutoff
            ).delete()
        if deleted:
            record_audit(
                action="connector.credential_purged",
                actor=None,
                actor_type="system",
                workspace=credential.workspace,
                metadata={
                    "connector": credential.connector,
                    "name": credential.name,
                    "kind": credential.kind,
                },
            )
            purged += 1
    return purged


def credential_value(workspace, connector, name) -> tuple[str, str]:
    """`(kind, value)` of a live credential bound to this connector, for
    the connector call that sends it (Phase 15 D3). Raises
    `CredentialUnavailable("credential_missing" | "credential_unreadable")`.
    The value must never be logged, stored or put in an exception."""
    credential = Credential.objects.filter(
        workspace=workspace, connector=connector, name=name
    ).first()
    if credential is None:
        raise CredentialUnavailable("credential_missing")
    try:
        value = crypto.decrypt(credential.ciphertext)
    except (crypto.CredentialKeyMissing, crypto.Undecryptable):
        raise CredentialUnavailable("credential_unreadable") from None
    now = timezone.now()
    if credential.last_used_at is None or now - credential.last_used_at >= LAST_USED_RESOLUTION:
        Credential.objects.filter(pk=credential.pk).update(last_used_at=now)
    return credential.kind, value
