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


def test_one_run_channels_iteration_makes_a_healthy_telegram_account_pass(owner_ws, settings):
    """Phase 16 D3 end to end: `run_channels --once` with the real Telegram
    adapter over a mocked Bot API (no network) stamps `last_ok_at`, and the
    `channels_poll` row goes PASS; a bad token is a WARN with its code."""
    import io

    import httpx
    from django.core.management import call_command

    from channels.adapters import get_adapter
    from channels.models import ChannelAccount

    _, workspace = owner_ws
    settings.TELEGRAM_BOT_TOKEN = "123:ENV-TOKEN"
    settings.TELEGRAM_MODE = "poll"
    account = ChannelAccount.objects.create(
        workspace=workspace, kind="telegram", enabled=True, personal=True, pairing_mode="reply"
    )
    assert preflight._check_channels_poll().status == WARN
    calls = []

    def bot_api(request):
        method = request.url.path.rsplit("/", 1)[-1]
        calls.append(method)
        if method == "getUpdates":
            return httpx.Response(200, json={"ok": True, "result": []})
        if request.url.path.startswith("/botBAD"):
            return httpx.Response(401, json={"ok": False})
        return httpx.Response(200, json={"ok": True, "result": True})

    adapter = get_adapter("telegram")
    saved = adapter._transport
    adapter._transport = httpx.MockTransport(bot_api)
    adapter._webhook_cleared.discard(account.pk)
    try:
        call_command("run_channels", "--once", stdout=io.StringIO())
        assert calls == ["deleteWebhook", "getUpdates"]
        account.refresh_from_db()
        assert account.last_ok_at is not None and account.last_error == ""
        row = preflight._check_channels_poll()
        assert row.status == PASS, row.detail
        assert "123:ENV-TOKEN" not in row.detail

        settings.TELEGRAM_BOT_TOKEN = "BAD"
        adapter._webhook_cleared.discard(account.pk)
        ChannelAccount.objects.filter(pk=account.pk).update(last_ok_at=None)
        call_command("run_channels", "--once", stdout=io.StringIO())
        row = preflight._check_channels_poll()
        assert row.status == WARN and "telegram@" in row.detail and "=auth_failed" in row.detail
    finally:
        adapter._transport = saved
        adapter._webhook_cleared.discard(account.pk)
