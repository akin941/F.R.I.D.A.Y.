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
