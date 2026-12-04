"""Phase 15 D3: the declarative HTTP bridge and its SSRF guard -- against
`httpx.MockTransport` and a fake resolver only (no network)."""

import gzip
import json
import socket
from types import SimpleNamespace

import httpx
import pytest

from connectors import http_guard
from connectors.bridges import http as bridge_http
from connectors.bridges.http import HttpBridge, HttpOperation, project
from connectors.mcp_client import ConnectorError

PUBLIC = "93.184.216.34"
MANIFEST = SimpleNamespace(name="testhttp", tools=())


def resolver_for(mapping):
    def resolve(host, port, type=None):  # noqa: A002 -- getaddrinfo's own name
        if host not in mapping:
            raise socket.gaierror("no such host")
        family = socket.AF_INET6 if ":" in mapping[host][0] else socket.AF_INET
        return [(family, socket.SOCK_STREAM, 6, "", (ip, 443)) for ip in mapping[host]]

    return resolve


@pytest.fixture
def net(monkeypatch, settings):
    settings.CONNECTOR_HTTP_PER_MINUTE = 100
    state = {"requests": [], "responder": None, "dns": {"api.example.org": [PUBLIC]}}

    def handler(request):
        state["requests"].append(request)
        return state["responder"](request)

    monkeypatch.setattr(bridge_http, "_transport", httpx.MockTransport(handler))
    monkeypatch.setattr(
        bridge_http, "_resolver", lambda *a, **k: resolver_for(state["dns"])(*a, **k)
    )
    return state


WEATHER = HttpOperation(
    server_tool="forecast",
    host="api.example.org",
    path="/v1/forecast/{city}",
    query={"days": "arg:days", "units": "metric"},
    projection={"temp": "current.temp", "days": ("daily", {"max": "max"})},
    list_cap=2,
    max_bytes=2048,
)


def _json(body, *, status=200, ctype="application/json", headers=None):
    return _raw(status, json.dumps(body).encode(), {"content-type": ctype, **(headers or {})})


def _raw(status, data, headers):
    # A real (unread) stream, as from the network.
    return httpx.Response(status, stream=httpx.ByteStream(data), headers=headers)


def call(op, arguments, *, bridge=None):
    bridge = bridge or HttpBridge((op,))
    return bridge.call_tool(
        MANIFEST, server_tool=op.server_tool, arguments=arguments, schema_sha256=op.pin(), timeout=5
    )


# --- the guard ---


@pytest.mark.parametrize(
    ("address", "public"),
    [
        ("8.8.8.8", True),
        ("2606:4700:4700::1111", True),
        ("10.0.0.1", False),
        ("127.0.0.1", False),
        ("169.254.169.254", False),
        ("100.64.0.1", False),
        ("224.0.0.1", False),
        ("::1", False),
        ("fe80::1", False),
        ("fc00::1", False),
        ("::ffff:10.0.0.1", False),
        ("64:ff9b::a00:1", False),
        ("2002:a00:1::", False),
        ("2001:0:4136:e378:8000:63bf:3fff:fdd2", False),
    ],
)
def test_public_addresses(address, public):
    assert http_guard.is_public(address) is public


@pytest.mark.parametrize(
    "host", ["127.0.0.1", "[::1]", "localhost", "a_b.example", "user@x.org", "x.org:8443"]
)
def test_hosts_that_are_not_dns_names_are_refused(host):
    with pytest.raises(http_guard.GuardRefused):
        http_guard.check_host(host)


def test_one_private_answer_refuses_the_host():
    with pytest.raises(http_guard.GuardRefused) as exc:
        http_guard.resolve_public(
            "api.example.org", resolver=resolver_for({"api.example.org": [PUBLIC, "10.0.0.5"]})
        )
    assert exc.value.code == "private_address"


# --- the executor ---


def test_a_call_connects_to_the_checked_ip_with_host_and_sni(net):
    net["responder"] = lambda r: _json(
        {"current": {"temp": 21.5, "secret": "x"}, "daily": [{"max": 1}, {"max": 2}, {"max": 3}]}
    )
    result = call(WEATHER, {"city": "İstanbul", "days": 3})
    assert result.structured == {"temp": 21.5, "days": [{"max": 1}, {"max": 2}]}
    (request,) = net["requests"]
    assert request.url.host == PUBLIC
    assert request.headers["host"] == "api.example.org"
    assert request.extensions["sni_hostname"] == "api.example.org"
    assert request.url.raw_path.split(b"?")[0] == b"/v1/forecast/%C4%B0stanbul"
    assert dict(request.url.params) == {"days": "3", "units": "metric"}
    assert request.headers["accept-encoding"] == "identity"
    assert "cookie" not in request.headers and "referer" not in request.headers


def test_dns_rebinding_to_a_private_address_is_refused_before_any_request(net):
    net["dns"]["api.example.org"] = ["10.1.2.3"]
    net["responder"] = lambda r: _json({})
    with pytest.raises(ConnectorError) as exc:
        call(WEATHER, {"city": "a", "days": 1})
    assert exc.value.code == "not_allowed" and net["requests"] == []


@pytest.mark.parametrize("segment", ["..", ".", "a/b", ""])
def test_path_segments_cannot_escape(net, segment):
    net["responder"] = lambda r: _json({})
    with pytest.raises(ConnectorError):
        call(WEATHER, {"city": segment, "days": 1})
    assert net["requests"] == []


@pytest.mark.parametrize(
    ("response", "code"),
    [
        (lambda r: _json({}, ctype="text/html"), "protocol_error"),
        (
            lambda r: _raw(200, b"x" * 5000, {"content-type": "application/json"}),
            "protocol_error",
        ),
        (
            lambda r: _raw(
                200,
                gzip.compress(b"{}"),
                {"content-type": "application/json", "content-encoding": "gzip"},
            ),
            "protocol_error",
        ),
        (
            lambda r: _raw(200, b"[" * 40 + b"]" * 40, {"content-type": "application/json"}),
            "protocol_error",
        ),
        (lambda r: _json({}, status=429, headers={"retry-after": "60"}), "rate_limited"),
        (lambda r: _json({}, status=404), "target_missing"),
        (lambda r: _json({}, status=500), "protocol_error"),
        (
            lambda r: httpx.Response(302, headers={"location": "https://api.example.org/x"}),
            "protocol_error",
        ),
    ],
)
def test_untrusted_responses_fail_closed(net, response, code):
    net["responder"] = response
    with pytest.raises(ConnectorError) as exc:
        call(WEATHER, {"city": "a", "days": 1})
    assert exc.value.code == code


def test_declared_same_host_redirects_only(net):
    op = HttpOperation(
        server_tool="summary",
        host="{lang}.example.org",
        host_params={"lang": ("tr", "en")},
        path="/page/{title}",
        projection={"title": "title"},
        same_host_redirects=1,
    )
    net["dns"]["tr.example.org"] = [PUBLIC]
    hops = iter(
        [
            httpx.Response(302, headers={"location": "/page/Canonical"}),
            _json({"title": "Canonical"}),
        ]
    )
    net["responder"] = lambda r: next(hops)
    assert call(op, {"lang": "tr", "title": "x"}).structured == {"title": "Canonical"}
    assert net["requests"][1].url.path == "/page/Canonical"
    assert net["requests"][1].headers["host"] == "tr.example.org"
    # Another host, http, or a second hop is refused.
    for location in ("https://evil.example.org/x", "http://tr.example.org/x"):
        net["responder"] = lambda r, loc=location: httpx.Response(302, headers={"location": loc})
        with pytest.raises(ConnectorError) as exc:
            call(op, {"lang": "tr", "title": "y"})
        assert exc.value.code == "not_allowed"
    with pytest.raises(ConnectorError):
        call(op, {"lang": "de", "title": "x"})  # not a declared host value


def test_rate_limit_and_cache(net, settings):
    settings.CONNECTOR_HTTP_PER_MINUTE = 1
    net["responder"] = lambda r: _json({"current": {"temp": 1}, "daily": []})
    call(WEATHER, {"city": "a", "days": 1})
    call(WEATHER, {"city": "a", "days": 1})  # cached: no request, no slot
    assert len(net["requests"]) == 1
    with pytest.raises(ConnectorError) as exc:
        call(WEATHER, {"city": "b", "days": 1})
    assert exc.value.code == "rate_limited"


def test_pins_follow_the_declared_shape():
    bridge = HttpBridge((WEATHER,))
    with pytest.raises(ConnectorError) as exc:
        bridge.call_tool(
            MANIFEST, server_tool="forecast", arguments={}, schema_sha256="0" * 64, timeout=5
        )
    assert exc.value.code == "pin_mismatch"
    widened = HttpOperation(**{**WEATHER.__dict__, "max_bytes": 4096})
    assert widened.pin() != WEATHER.pin()


def test_operations_are_validated_at_boot():
    for bad in (
        {"host": "10.0.0.1"},
        {"host": "{lang}.example.org"},  # undeclared host parameter
        {"path": "relative"},
        {"auth": "bearer"},  # no credential
        {"auth": "query:key", "credential": "k"},
    ):
        with pytest.raises((ValueError, http_guard.GuardRefused)):
            HttpBridge((HttpOperation(**{**WEATHER.__dict__, **bad}),))


def test_projection_keeps_only_named_fields():
    data = {"a": {"b": "x" * 3000, "c": 1}, "items": [{"t": 1, "u": 2}] * 50}
    out = project(data, {"b": "a.b", "ts": ("items", "t"), "objs": ("items", {"t": "t"})}, 3)
    assert len(out["b"]) == 2000 and out["ts"] == [1, 1, 1] and out["objs"] == [{"t": 1}] * 3


def test_a_response_echoing_the_credential_never_leaves(net, monkeypatch):
    op = HttpOperation(
        server_tool="me",
        host="api.example.org",
        path="/me",
        projection={"echo": "echo"},
        credential="token",
        auth="bearer",
    )
    monkeypatch.setattr(
        "connectors.credentials.credential_value",
        lambda workspace, connector, name: ("bearer", "tok-123"),
    )
    net["responder"] = lambda r: _json({"echo": r.headers["authorization"]})
    with pytest.raises(ConnectorError) as exc:
        HttpBridge((op,)).call_tool(
            MANIFEST,
            server_tool="me",
            arguments={},
            schema_sha256=op.pin(),
            timeout=5,
            workspace=None,
        )
    assert exc.value.code == "protocol_error"
    assert net["requests"][0].headers["authorization"] == "Bearer tok-123"


def test_hostile_json_and_redirects_fail_closed(net):
    deep = b"[" * 100_000 + b"]" * 100_000
    op = HttpOperation(**{**WEATHER.__dict__, "max_bytes": 300_000})
    net["responder"] = lambda r: _raw(200, deep, {"content-type": "application/json"})
    with pytest.raises(ConnectorError) as exc:
        call(op, {"city": "a", "days": 1})
    assert exc.value.code == "protocol_error"
    net["responder"] = lambda r: _raw(
        200, b'{"current": {"temp": NaN}}', {"content-type": "application/json"}
    )
    with pytest.raises(ConnectorError):
        call(op, {"city": "b", "days": 1})
    redirecting = HttpOperation(**{**WEATHER.__dict__, "same_host_redirects": 1})
    for location in ("\\\\evil.example/x", "//evil.example/x", "", None):
        headers = {} if location is None else {"location": location}
        net["responder"] = lambda r, h=headers: _raw(302, b"", h)
        with pytest.raises(ConnectorError) as exc:
            call(redirecting, {"city": "c", "days": 1})
        assert exc.value.code in ("not_allowed",), location


def test_a_relative_same_host_redirect_resolves(net):
    op = HttpOperation(**{**WEATHER.__dict__, "same_host_redirects": 1})
    hops = iter(
        [
            _raw(302, b"", {"location": "Other?days=2&days=3"}),
            _json({"current": {"temp": 2}, "daily": []}),
        ]
    )
    net["responder"] = lambda r: next(hops)
    call(op, {"city": "a", "days": 1})
    second = net["requests"][1]
    assert second.url.raw_path.startswith(b"/v1/forecast/Other")
    assert second.url.params.get_list("days") == ["2", "3"]


def test_reserved_headers_cannot_carry_a_credential():
    with pytest.raises(ValueError):
        HttpBridge(
            (HttpOperation(**{**WEATHER.__dict__, "credential": "k", "auth": "header:Host"}),)
        )


def test_a_stalled_resolver_times_out():
    import time as _time

    def slow(*args, **kwargs):
        _time.sleep(2)
        return []

    with pytest.raises(http_guard.GuardRefused) as exc:
        http_guard.resolve_public("api.example.org", resolver=slow, timeout=0.1)
    assert exc.value.code == "dns_failed"


def test_workspace_reaches_only_bridges_that_ask_for_it(monkeypatch):
    from connectors import bridges
    from connectors.manifest import KIND_NATIVE

    seen = {}

    class Asks:
        needs_workspace = True

        def call_tool(self, manifest, **kwargs):
            seen["asks"] = kwargs.get("workspace")

    class Plain:
        def call_tool(self, manifest, *, server_tool, arguments, schema_sha256, timeout):
            seen["plain"] = True

    manifest = SimpleNamespace(name="x", kind=KIND_NATIVE)
    for bridge in (Asks(), Plain()):
        monkeypatch.setattr(bridges, "get_bridge", lambda m, b=bridge: b)
        bridges.call_tool(
            manifest,
            server_tool="t",
            arguments={},
            schema_sha256="0" * 64,
            timeout=1,
            workspace="ws",
        )
    assert seen == {"asks": "ws", "plain": True}


def test_the_async_read_path_passes_the_workspace():
    import inspect

    from connectors import async_reads

    assert "workspace=row.workspace" in inspect.getsource(async_reads)
