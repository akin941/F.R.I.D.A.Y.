"""Phase 16 D8: the `channels_accounts`, `channels_poll` and
`channels_pairing` preflight rows -- database only, names and codes only."""

from datetime import timedelta

import pytest
from cryptography.fernet import Fernet
from django.utils import timezone

from ops import preflight
from ops.preflight import PASS, WARN

pytestmark = pytest.mark.django_db


@pytest.fixture
def owner_ws(db):
    from accounts.services import register_user
    from workspaces.models import Workspace

    user = register_user(email="owner@test.dev", password="Str0ngDevPass!42", name="Owner")
    user.is_owner = True
    user.save()
    return user, Workspace.objects.get(owner=user)


def _rows():
    return {row.name: row for row in preflight.check_channels()}


def test_no_account_passes_every_row():
    rows = _rows()
    assert [rows[n].status for n in ("channels_accounts", "channels_poll", "channels_pairing")] == [
        PASS,
        PASS,
        PASS,
    ]


def test_an_enabled_account_needs_its_vault_credentials(owner_ws, settings):
    from channels.models import ChannelAccount
    from connectors import credentials
    from core.channels import CHANNEL_WEB

    settings.FRIDAY_CREDENTIAL_KEY = Fernet.generate_key().decode()
    settings.TELEGRAM_BOT_TOKEN = ""
    owner, workspace = owner_ws
    ChannelAccount.objects.create(
        workspace=workspace, kind="slack", enabled=True, pairing_mode="silent"
    )
    ChannelAccount.objects.create(
        workspace=workspace, kind="signal", enabled=True, pairing_mode="silent"
    )
    telegram = ChannelAccount.objects.create(
        workspace=workspace, kind="telegram", enabled=True, pairing_mode="reply"
    )
    row = preflight._check_channels_accounts()
    assert row.status == WARN
    assert "slack@" in row.detail and ":app_token" in row.detail and ":bot_token" in row.detail
    assert "telegram@" in row.detail and "signal" not in row.detail
    secret = "xapp-1-SECRET-0123456789abcdef"
    for name in ("app_token", "bot_token"):
        credentials.create_credential(
            actor=owner,
            workspace=workspace,
            channel=CHANNEL_WEB,
            connector="channel_slack",
            name=name,
            kind="bearer",
            value=secret,
        )
    settings.TELEGRAM_BOT_TOKEN = "123:env-fallback-token"
    row = preflight._check_channels_accounts()
    assert row.status == PASS, row.detail
    assert secret not in row.detail
    telegram.enabled = False
    telegram.save()
    assert preflight._check_channels_accounts().status == PASS


def test_poll_freshness(owner_ws):
    from channels.models import ChannelAccount

    _, workspace = owner_ws
    account = ChannelAccount.objects.create(
        workspace=workspace, kind="discord", enabled=True, pairing_mode="silent"
    )
    row = preflight._check_channels_poll()
    assert row.status == WARN and "discord@" in row.detail and "=never" in row.detail
    account.last_ok_at = timezone.now() - timedelta(minutes=11)
    account.last_error = "auth_failed"
    account.save()
    assert "=auth_failed" in preflight._check_channels_poll().detail
    account.last_ok_at = timezone.now()
    account.save()
    assert preflight._check_channels_poll().status == PASS


def test_pairing_locks_and_pending_requests_warn(owner_ws):
    from channels.models import ChannelAccount, PairingRequest

    _, workspace = owner_ws
    account = ChannelAccount.objects.create(
        workspace=workspace, kind="telegram", enabled=True, pairing_mode="reply"
    )
    PairingRequest.objects.create(
        workspace=workspace,
        account=account,
        external_id="raw-id-CANARY",
        code_hash="0" * 64,
        expires_at=timezone.now() + timedelta(minutes=30),
    )
    row = preflight._check_channels_pairing()
    assert row.status == WARN and "1 pairing request(s) pending" in row.detail
    assert "raw-id-CANARY" not in row.detail
    account.pairing_locked_until = timezone.now() + timedelta(minutes=30)
    account.save()
    assert "pairing locked" in preflight._check_channels_pairing().detail


def test_the_channels_section_is_registered_after_connectors():
    names = [name for name, _ in preflight.CHECKS]
    assert names.index("channels") == names.index("connectors") + 1
