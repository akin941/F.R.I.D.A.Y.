"""Phase 15 branch 5: declarative HTTP writes -- sent at most once,
`sent` set only once a connection exists, 4xx a refusal, 5xx/timeout an
unknown outcome, never cached or redirected; against `httpx.MockTransport`."""

import json
import socket
from types import SimpleNamespace

import httpx
import pytest

from connectors.bridges import http as bridge_http
from connectors.bridges.http import HttpBridge, HttpOperation
from connectors.mcp_client import ConnectorError

PUBLIC = "93.184.216.34"


def resp(status, body=None, headers=None):
    data = json.dumps(body).encode() if body is not None else b""
    hdrs = (
        {"content-type": "application/json", **(headers or {})}
        if body is not None
        else (headers or {})
    )
    return httpx.Response(status, stream=httpx.ByteStream(data), headers=hdrs)


MANIFEST = SimpleNamespace(name="testwrite", tools=())

POST = HttpOperation(
    server_tool="publish",
    host="push.example.org",
    path="/{topic}",
    method="POST",
    body={"text": "arg:message"},
    body_format="text",
    request_headers={"Title": "arg:title", "Priority": "default"},
    projection={"id": "id"},
)


@pytest.fixture
def net(monkeypatch, settings):
    settings.CONNECTOR_HTTP_PER_MINUTE = 100
    state = {"requests": [], "responder": lambda r: resp(200, {"id": "m1"})}

    def handler(request):
        state["requests"].append(request)
        return state["responder"](request)

    monkeypatch.setattr(bridge_http, "_transport", httpx.MockTransport(handler))
    monkeypatch.setattr(
        bridge_http,
        "_resolver",
        lambda host, port, type=None: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (PUBLIC, 443))],
    )
    return state


def call(op=POST, arguments=None):
    arguments = (
        arguments
        if arguments is not None
        else {"topic": "t1", "message": "Merhaba", "title": "Friday"}
    )
    return HttpBridge((op,)).call_tool(
        MANIFEST,
        server_tool=op.server_tool,
        arguments=arguments,
        schema_sha256=op.pin(),
        timeout=5,
        write=op.method == "POST",
    )


def test_a_post_sends_the_declared_body_and_headers_once(net):
    result = call()
    (request,) = net["requests"]
    assert request.method == "POST" and request.url.raw_path == b"/t1"
    assert request.read() == b"Merhaba"
    assert request.headers["title"] == "Friday" and request.headers["priority"] == "default"
    assert request.headers["content-type"].startswith("text/plain")
    assert result.structured == {"id": "m1", "status": 200} and not result.is_error


def test_json_bodies_and_four_xx_is_a_refusal(net):
    op = HttpOperation(
        server_tool="create",
        host="api.example.org",
        path="/tasks",
        method="POST",
        body={"content": "arg:content", "source": "friday"},
    )
    net["responder"] = lambda r: resp(400, {"error": "bad <script>"})
    result = call(op, {"content": "Süt al"})
    assert json.loads(net["requests"][0].read()) == {"content": "Süt al", "source": "friday"}
    assert result.is_error and "<script>" not in " ".join(result.texts)


@pytest.mark.parametrize(
    ("responder", "code", "sent"),
    [
        (lambda r: resp(502), "protocol_error", True),
        (lambda r: resp(429), "rate_limited", False),
        (lambda r: (_ for _ in ()).throw(httpx.ReadTimeout("slow", request=r)), "timeout", True),
        (
            lambda r: (_ for _ in ()).throw(httpx.ConnectError("refused", request=r)),
            "transport_error",
            False,
        ),
    ],
)
def test_outcomes_after_the_send_are_unknown(net, responder, code, sent):
    net["responder"] = responder
    with pytest.raises(ConnectorError) as exc:
        call()
    assert (exc.value.code, exc.value.sent) == (code, sent)


def test_writes_are_never_cached_or_redirected(net):
    call()
    call()
    assert len(net["requests"]) == 2
    net["responder"] = lambda r: resp(302, headers={"location": "/elsewhere"})
    with pytest.raises(ConnectorError) as exc:
        call()
    # Not followed; the server may have acted, so the outcome is unknown.
    assert (exc.value.code, exc.value.sent) == ("protocol_error", True)
    assert len(net["requests"]) == 3
    with pytest.raises(ValueError):
        HttpBridge((HttpOperation(**{**POST.__dict__, "same_host_redirects": 1}),))


def test_header_values_cannot_inject_and_reserved_headers_cannot_be_declared(net):
    with pytest.raises(ConnectorError) as exc:
        call(arguments={"topic": "t1", "message": "x", "title": "a\r\nX-Evil: 1"})
    assert exc.value.code == "not_allowed" and net["requests"] == []
    for name in ("Host", "Authorization", "Content-Type"):
        with pytest.raises(ValueError):
            HttpBridge((HttpOperation(**{**POST.__dict__, "request_headers": {name: "x"}}),))


def test_get_pins_are_unchanged_by_the_write_fields():
    get = HttpOperation(server_tool="g", host="api.example.org", path="/x", projection={"a": "a"})
    assert "method" not in get.shape()
    assert "method" in POST.shape()


def test_the_write_pipeline_passes_the_workspace_and_maps_rate_limits():
    import inspect

    from connectors import writes
    from connectors.models import ConnectorWriteExecution

    source = inspect.getsource(writes.execute_claimed_write)
    assert "workspace=execution.workspace" in source
    assert '"rate_limited": ErrorType.RATE_LIMITED' in source
    assert ConnectorWriteExecution.ErrorType.RATE_LIMITED == "rate_limited"


def test_a_post_runs_only_from_the_write_pipeline_and_a_get_never_from_it(net):
    with pytest.raises(ConnectorError) as exc:
        HttpBridge((POST,)).call_tool(
            MANIFEST,
            server_tool="publish",
            arguments={"topic": "t", "message": "m"},
            schema_sha256=POST.pin(),
            timeout=5,
        )
    assert exc.value.code == "not_allowed" and net["requests"] == []
    get = HttpOperation(server_tool="g", host="api.example.org", path="/x", projection={"a": "a"})
    with pytest.raises(ConnectorError):
        HttpBridge((get,)).call_tool(
            MANIFEST, server_tool="g", arguments={}, schema_sha256=get.pin(), timeout=5, write=True
        )


def test_policy_kinds_must_match_operation_methods():
    from connectors.manifest import TOOL_READ, TOOL_WRITE
    from connectors.manifests import check_http_policies

    bridge = HttpBridge((POST,))
    read = SimpleNamespace(
        name="m", tools=(SimpleNamespace(name="p", kind=TOOL_READ, server_tool="publish"),)
    )
    with pytest.raises(ValueError):
        check_http_policies(read, bridge)
    write = SimpleNamespace(
        name="m", tools=(SimpleNamespace(name="p", kind=TOOL_WRITE, server_tool="publish"),)
    )
    check_http_policies(write, bridge)


def test_non_ascii_header_values_are_refused_before_any_send(net):
    with pytest.raises(ConnectorError) as exc:
        call(arguments={"topic": "t1", "message": "x", "title": "Günaydın"})
    assert exc.value.code == "not_allowed" and net["requests"] == []


def test_a_slow_response_never_fails_a_sent_write(net, monkeypatch):
    clock = iter([0.0, 0.0, 0.0, 100.0, 200.0, 300.0, 400.0])
    monkeypatch.setattr(bridge_http.time, "monotonic", lambda: next(clock, 500.0))

    class Drip(httpx.SyncByteStream):
        def __iter__(self):
            yield b'{"id": '
            yield b'"m1"}'

    net["responder"] = lambda r: httpx.Response(
        200, stream=Drip(), headers={"content-type": "application/json"}
    )
    result = call()
    assert not result.is_error and result.structured == {"status": 200}
