"""Phase 16 D5: the Signal rows of `channels_accounts` (daemon settings
instead of a vault credential) and `channels_poll` (one `run_channels`
iteration against a fake signal-cli daemon). Codes only, never a number."""

import json

import httpx
import pytest

from ops import preflight
from ops.preflight import PASS, WARN

pytestmark = pytest.mark.django_db

OWN_NUMBER = "+491701234567"
SENDER_UUID = "a1b2c3d4-e5f6-4789-8abc-0123456789ab"


@pytest.fixture
def signal_account(db):
    from accounts.services import register_user
    from channels.models import ChannelAccount
    from workspaces.models import Workspace

    user = register_user(email="owner@test.dev", password="Str0ngDevPass!42", name="Owner")
    workspace = Workspace.objects.get(owner=user)
    return ChannelAccount.objects.create(
        workspace=workspace, kind="signal", enabled=True, pairing_mode="silent"
    )


@pytest.mark.parametrize(
    ("url", "number", "code"),
    [
        ("", OWN_NUMBER, "not_configured"),
        ("http://evil.example:8080", OWN_NUMBER, "daemon_url_refused"),
        ("http://signal-cli:8080", "", "account_missing"),
    ],
)
def test_an_unconfigured_signal_account_warns_with_a_code(
    signal_account, settings, url, number, code
):
    settings.SIGNAL_CLI_URL = url
    settings.SIGNAL_ACCOUNT = number
    row = preflight._check_channels_accounts()
    assert row.status == WARN
    assert f"signal@{str(signal_account.workspace_id)[:8]}={code}" in row.detail
    assert "evil" not in row.detail and OWN_NUMBER not in row.detail


def test_a_configured_signal_account_needs_no_credential(signal_account, settings):
    settings.SIGNAL_CLI_URL = "http://signal-cli:8080"
    settings.SIGNAL_ACCOUNT = OWN_NUMBER
    assert preflight._check_channels_accounts().status == PASS


def test_one_run_channels_iteration_makes_a_healthy_signal_account_pass(
    signal_account, settings, monkeypatch
):
    from channels.adapters import get_adapter
    from channels.runner import Runner

    settings.SIGNAL_CLI_URL = "http://signal-cli:8080"
    settings.SIGNAL_ACCOUNT = OWN_NUMBER
    healthy = {"ok": True}

    def daemon(request):
        payload = json.loads(request.content)
        if not healthy["ok"]:
            return httpx.Response(
                200,
                json={"jsonrpc": "2.0", "id": payload["id"], "error": {"code": -1, "message": "x"}},
            )
        return httpx.Response(200, json={"jsonrpc": "2.0", "id": payload["id"], "result": []})

    monkeypatch.setattr(get_adapter("signal"), "_transport", httpx.MockTransport(daemon))
    assert preflight._check_channels_poll().status == WARN  # never polled
    assert Runner(sleep=lambda s: None).run_once() == {signal_account.pk: "ok"}
    row = preflight._check_channels_poll()
    assert row.status == PASS, row.detail

    healthy["ok"] = False
    from channels.models import ChannelAccount

    ChannelAccount.objects.filter(pk=signal_account.pk).update(last_ok_at=None)
    assert Runner(sleep=lambda s: None).run_once() == {signal_account.pk: "refused"}
    row = preflight._check_channels_poll()
    assert row.status == WARN and "signal@" in row.detail and "=refused" in row.detail
    assert OWN_NUMBER not in row.detail
