"""Phase 15 D3: the `connectors_http` preflight row -- DNS lookups only."""

import socket
from types import SimpleNamespace

import pytest

from connectors.bridges.http import HttpBridge, HttpOperation
from ops import preflight
from ops.preflight import FAIL, PASS

pytestmark = pytest.mark.django_db

OP = HttpOperation(
    server_tool="get",
    host="{lang}.example.org",
    host_params={"lang": ("tr", "en")},
    path="/x",
    projection={"a": "a"},
)


def _resolver(mapping):
    def resolve(host, port, type=None):  # noqa: A002
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (mapping[host], 443))]

    return resolve


def test_no_http_connector_passes():
    assert preflight._check_connectors_http().status == PASS


def test_hosts_and_pins(monkeypatch):
    bridge = HttpBridge((OP,))
    policy = SimpleNamespace(name="get", server_tool="get", schema_sha256=OP.pin())
    manifest = SimpleNamespace(name="testhttp", tools=(policy,), blocked=False)
    monkeypatch.setattr(preflight, "_http_bridges", lambda: [(manifest, bridge)])
    public = _resolver({"tr.example.org": "93.184.216.34", "en.example.org": "93.184.216.35"})
    row = preflight._check_connectors_http(resolver=public)
    assert row.status == PASS and "2 host(s)" in row.detail
    private = _resolver({"tr.example.org": "10.0.0.1", "en.example.org": "93.184.216.35"})
    row = preflight._check_connectors_http(resolver=private)
    assert row.status == FAIL and "tr.example.org=private_address" in row.detail
    policy.schema_sha256 = "0" * 64
    assert "pin_mismatch" in preflight._check_connectors_http(resolver=public).detail


def test_keyed_connectors_need_their_credentials(owner_ws, settings):
    """Closeout: a switched-on keyed connector without its vault credential
    is a WARN naming connector/name only; a trashed credential does not
    count; storing it passes."""
    from cryptography.fernet import Fernet

    from connectors import credentials
    from connectors.models import ConnectorBinding
    from core.channels import CHANNEL_WEB
    from ops.preflight import WARN

    settings.FRIDAY_CREDENTIAL_KEY = Fernet.generate_key().decode()
    owner, workspace = owner_ws
    assert preflight._check_connectors_keyed().status == PASS
    ConnectorBinding.objects.create(workspace=workspace, connector="todoist", enabled=True)
    row = preflight._check_connectors_keyed()
    assert row.status == WARN and "todoist/api_token" in row.detail
    secret = "todoist-token-0123456789abcdef"
    stored = credentials.create_credential(
        actor=owner,
        workspace=workspace,
        channel=CHANNEL_WEB,
        connector="todoist",
        name="api_token",
        kind="bearer",
        value=secret,
    )
    row = preflight._check_connectors_keyed()
    assert row.status == PASS and secret not in row.detail
    credentials.trash_credential(actor=owner, channel=CHANNEL_WEB, credential_id=stored.pk)
    assert preflight._check_connectors_keyed().status == WARN


@pytest.fixture
def owner_ws(db):
    from accounts.services import register_user
    from workspaces.models import Workspace

    user = register_user(email="owner@test.dev", password="Str0ngDevPass!42", name="Owner")
    user.is_owner = True
    user.save()
    return user, Workspace.objects.get(owner=user)
