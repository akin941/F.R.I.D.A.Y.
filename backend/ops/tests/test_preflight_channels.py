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
    settings.SIGNAL_CLI_URL = "http://signal-cli:8080"  # Signal: daemon settings, no vault
    settings.SIGNAL_ACCOUNT = "+15550001111"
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


@pytest.fixture
def streaming_adapters():
    """Swap the registered Discord/Slack adapters for ones on fakes."""
    from channels.adapters import get_adapter, register_adapter, unregister_adapter

    saved = {kind: get_adapter(kind) for kind in ("discord", "slack")}

    def install(*adapters):
        for adapter in adapters:
            unregister_adapter(adapter.kind)
            register_adapter(adapter)

    yield install
    for kind, adapter in saved.items():
        unregister_adapter(kind)
        if adapter is not None:
            register_adapter(adapter)


def test_discord_and_slack_sessions_make_channels_poll_pass_or_warn(
    owner_ws, settings, streaming_adapters
):
    """Phase 16 D4 end to end: one runner iteration starts a session per
    streaming account (inline here: a real session thread would not see the
    test transaction); the gateway's READY and Slack's hello stamp
    `last_ok_at`, so `channels_poll` goes PASS; a refused token is a WARN
    with its closed code and never the token."""
    import httpx

    from channels.adapters.discord import DiscordAdapter
    from channels.adapters.slack import SlackAdapter
    from channels.models import ChannelAccount
    from channels.runner import Runner
    from channels.tests.fakes import Clock, Dialer, FakeWs
    from connectors import credentials
    from core.channels import CHANNEL_WEB

    settings.FRIDAY_CREDENTIAL_KEY = Fernet.generate_key().decode()
    owner, workspace = owner_ws
    for connector, name, value in (
        ("channel_discord", "bot_token", "DISCORD-TOKEN-CANARY"),
        ("channel_slack", "app_token", "xapp-CANARY"),
        ("channel_slack", "bot_token", "xoxb-CANARY"),
    ):
        credentials.create_credential(
            actor=owner,
            workspace=workspace,
            channel=CHANNEL_WEB,
            connector=connector,
            name=name,
            kind="bearer",
            value=value,
        )
    discord = ChannelAccount.objects.create(
        workspace=workspace, kind="discord", enabled=True, pairing_mode="silent"
    )
    slack = ChannelAccount.objects.create(
        workspace=workspace, kind="slack", enabled=True, pairing_mode="silent"
    )
    clock = Clock()
    hello = {"op": 10, "d": {"heartbeat_interval": 45000}}
    ready = {"op": 0, "s": 1, "t": "READY", "d": {"session_id": "s", "user": {"id": "9"}}}
    slack_auth = {"ok": True}

    def slack_api(request):
        if not slack_auth["ok"]:
            return httpx.Response(200, json={"ok": False, "error": "invalid_auth"})
        return httpx.Response(200, json={"ok": True, "url": "wss://wss-primary.slack.com/l/?t=1"})

    streaming_adapters(
        DiscordAdapter(
            ws_connect=Dialer(FakeWs([hello, ready], clock=clock)),
            monotonic=clock,
            rng=lambda: 1.0,
        ),
        SlackAdapter(
            transport=httpx.MockTransport(slack_api),
            ws_connect=Dialer(FakeWs([{"type": "hello"}, {"type": "disconnect"}], clock=clock)),
            monotonic=clock,
        ),
    )
    loop = Runner(sleep=lambda s: None, monotonic=clock, spawn=lambda target: target())
    assert preflight._check_channels_poll().status == WARN
    assert loop.run_once() == {discord.pk: "started", slack.pk: "started"}
    row = preflight._check_channels_poll()
    assert row.status == PASS, row.detail

    slack_auth["ok"] = False
    ChannelAccount.objects.filter(pk=slack.pk).update(last_ok_at=None)
    assert loop.run_once()[slack.pk] == "started"  # Slack asked for a reconnect
    assert loop.run_once()[slack.pk] == "auth_failed"
    row = preflight._check_channels_poll()
    assert row.status == WARN and "slack@" in row.detail and "=auth_failed" in row.detail
    assert "CANARY" not in row.detail


def test_an_email_account_needs_its_settings_too(owner_ws):
    """Phase 16 D6: the non-secret connection settings are part of
    `channels_accounts` (names only, never a host or an address)."""
    from channels.models import ChannelAccount

    _, workspace = owner_ws
    account = ChannelAccount.objects.create(
        workspace=workspace, kind="email", enabled=True, pairing_mode="silent"
    )
    row = preflight._check_channels_accounts()
    assert row.status == WARN
    assert "email@" in row.detail and ":settings" in row.detail
    assert ":imap_password" in row.detail and ":smtp_password" in row.detail
    account.state = {
        "email": {
            "imap_host": "imap.mine.dev",
            "username": "me",
            "address": "friday-canary@mine.dev",
            "smtp_host": "smtp.mine.dev",
        }
    }
    account.save()
    detail = preflight._check_channels_accounts().detail
    assert ":settings" not in detail and "friday-canary" not in detail


def test_email_auth_results_absent_warns(owner_ws):
    """N4: the adapter flags an account whose last accepted mail had no
    Authentication-Results; the row WARNs until a verified mail clears it."""
    from channels.models import ChannelAccount

    _, workspace = owner_ws
    assert preflight._check_channels_email_auth().status == PASS
    account = ChannelAccount.objects.create(
        workspace=workspace,
        kind="email",
        enabled=True,
        pairing_mode="silent",
        state={"email_auth_results_absent": True},
    )
    row = preflight._check_channels_email_auth()
    assert row.status == WARN and "email@" in row.detail
    account.state = {"email_auth_results_absent": False}
    account.save()
    assert preflight._check_channels_email_auth().status == PASS
    assert "channels_email_auth" in {r.name for r in preflight.check_channels()}


def test_email_idle_reports_each_accounts_mode(owner_ws):
    """Phase 20 D7: `channels_email_idle` reads state only -- IDLE, polled
    by choice or because the server lacks IDLE (PASS), the early-failure
    fallback (WARN with the closed code, never an address or a host)."""
    from channels.models import ChannelAccount
    from channels.tests.email_fakes import SETTINGS

    _, workspace = owner_ws
    assert preflight._check_channels_email_idle().status == PASS
    account = ChannelAccount.objects.create(
        workspace=workspace,
        kind="email",
        enabled=True,
        pairing_mode="silent",
        state={"email": dict(SETTINGS)},
    )
    row = preflight._check_channels_email_idle()
    assert row.status == PASS and row.detail.endswith("=idle")
    later = (timezone.now() + timedelta(hours=2)).isoformat()
    account.state = {"email": dict(SETTINGS), "email_idle_unsupported_until": later}
    account.save()
    row = preflight._check_channels_email_idle()
    assert row.status == PASS and "server has no IDLE, polling" in row.detail
    account.state = {"email": {**SETTINGS, "idle": "off"}}
    account.save()
    row = preflight._check_channels_email_idle()
    assert row.status == PASS and "idle off" in row.detail
    account.state = {"email": dict(SETTINGS), "email_idle_backoff_until": later}
    account.last_error = "idle_refused"
    account.save()
    row = preflight._check_channels_email_idle()
    assert row.status == WARN and "email@" in row.detail and "=idle_refused" in row.detail
    assert SETTINGS["address"] not in row.detail and SETTINGS["imap_host"] not in row.detail
    past = (timezone.now() - timedelta(minutes=1)).isoformat()
    account.state = {"email": dict(SETTINGS), "email_idle_backoff_until": past}
    account.save()
    assert preflight._check_channels_email_idle().status == PASS
    assert "channels_email_idle" in {r.name for r in preflight.check_channels()}
