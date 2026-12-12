"""Phase 17 D4: the `browser` connector -- `browser_read` and
`browser_screenshot` as async reads through the real start/run/fetch
pipeline, the owner allowlist, the provenance rule, the per-call proxy
registration, `BrowserCapture` and its view -- against `httpx.MockTransport`
fakes of the two sidecars and a fake resolver only. No test reaches a
browser, the proxy or the network."""

import base64
import json
import socket
from datetime import timedelta

import httpx
import pytest
from django.utils import timezone

from approvals.models import ApprovalRequest
from audit.models import AuditLog
from connectors import browser_hosts, web_provenance
from connectors.bridges import browser as bridge
from connectors.bridges import http as http_bridge
from connectors.manifest import get_manifest
from connectors.manifests import browser as manifest_module
from connectors.models import BrowserAllowedHost, BrowserCapture, ConnectorAsyncRead, WebSeenUrl
from connectors.tasks import purge_browser_captures_task, purge_expired_trashed_browser_hosts_task
from connectors.tests.test_bindings_api import _client
from connectors.tests.test_web_fetch import HOSTILE_PAGE
from core.channels import CHANNEL_CLI, CHANNEL_FLOW, CHANNEL_NODE_VOICE, CHANNEL_WEB
from tools.registry import (
    ASYNC_FAILED,
    ASYNC_OK,
    READ_MODE_ASYNC,
    ReadToolError,
    ToolCallContext,
    fetch_async_read,
    get_read_tool,
    start_async_read,
)

pytestmark = pytest.mark.django_db

PUBLIC = "93.184.216.34"
PAGE = "https://example.org/article?id=7"
CONVERSATION = "11111111-2222-3333-4444-555555555555"
PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64
SERVICE_TOKEN = "s" * 40
PROXY_TOKEN = "p" * 40
HOSTS = "/api/v1/connectors/browser/hosts"
CAPTURES = "/api/v1/connectors/browser/captures"


def _resolver_for(dns):
    def resolve(host, port, type=None):  # noqa: A002 -- getaddrinfo's own name
        answers = dns.get(host)
        if not answers:
            raise socket.gaierror("no such host")
        return [
            (
                socket.AF_INET6 if ":" in ip else socket.AF_INET,
                socket.SOCK_STREAM,
                6,
                "",
                (ip, port),
            )
            for ip in answers
        ]

    return resolve


class FakeSidecars:
    """The `browser` service and the `egress-proxy` control API in memory."""

    def __init__(self):
        self.requests = []
        self.registered = {}
        self.withdrawn = []
        self.html = HOSTILE_PAGE
        self.final_url = PAGE
        self.png = PNG
        self.error = None
        self.proxy_status = 201

    def handler(self, request):
        self.requests.append(request)
        body = json.loads(request.content) if request.content else None
        host = request.url.host
        path = request.url.path
        if host == "egress-proxy":
            assert request.headers["authorization"] == f"Bearer {PROXY_TOKEN}"
            if request.method == "POST" and path == "/calls":
                self.registered[body["call_id"]] = body
                return httpx.Response(self.proxy_status, json={"ok": True})
            if request.method == "DELETE":
                self.withdrawn.append(path.rsplit("/", 1)[1])
                return httpx.Response(204)
        if host == "browser":
            assert request.headers["authorization"] == f"Bearer {SERVICE_TOKEN}"
            if path == "/healthz":
                return httpx.Response(200, json={"ok": True})
            if self.error:
                return httpx.Response(422, json={"error": self.error})
            # The browser gets the call's credential, registered just before.
            assert body["call_id"] in self.registered
            assert self.registered[body["call_id"]]["secret"] == body["call_secret"]
            if path == "/render":
                return httpx.Response(200, json={"final_url": self.final_url, "html": self.html})
            if path == "/screenshot":
                encoded = base64.b64encode(self.png).decode()
                return httpx.Response(
                    200, json={"final_url": self.final_url, "png_base64": encoded}
                )
        return httpx.Response(404, json={"error": "nope"})

    def calls_to(self, host):
        return [r for r in self.requests if r.url.host == host]


@pytest.fixture(autouse=True)
def sidecars(monkeypatch, settings):
    settings.BROWSER_SERVICE_TOKEN = SERVICE_TOKEN
    settings.BROWSER_PROXY_TOKEN = PROXY_TOKEN
    settings.BROWSER_PER_HOUR = 100
    settings.BROWSER_URL = "http://browser:8080"
    settings.BROWSER_PROXY_URL = "http://egress-proxy:3128"
    fake = FakeSidecars()
    dns = {
        "example.org": [PUBLIC],
        "www.example.org": [PUBLIC],
        "example.net": [PUBLIC],
        "private.example.org": ["10.0.0.5"],
        "mixed.example.org": [PUBLIC, "192.168.1.1"],
    }
    fake.dns = dns
    monkeypatch.setattr(bridge, "_transport", httpx.MockTransport(fake.handler))
    monkeypatch.setattr(http_bridge, "_resolver", lambda *a, **k: _resolver_for(dns)(*a, **k))
    return fake


@pytest.fixture
def on(enable, workspace):
    return enable(get_manifest("browser"), workspace)


@pytest.fixture
def allowed(owner, workspace):
    return browser_hosts.add_host(
        actor=owner, workspace=workspace, channel=CHANNEL_WEB, host="example.org"
    )


def _start(
    workspace, owner, url=PAGE, *, tool="browser_read", text=None, conversation=CONVERSATION
):
    return start_async_read(
        get_read_tool(tool),
        workspace=workspace,
        actor=owner,
        args={"url": url},
        channel=CHANNEL_WEB,
        context=ToolCallContext(
            source_text=url if text is None else text, conversation_id=conversation
        ),
    )


def _run(committed, workspace, owner, url=PAGE, **kwargs):
    with committed():
        handle = _start(workspace, owner, url, **kwargs)
    return handle, fetch_async_read(handle)


def _refused(code, call):
    with pytest.raises(ReadToolError) as exc:
        call()
    assert exc.value.code == code
    return exc.value


# --- manifest and pins ---


def test_both_tools_are_async_firm_web_only_context_reads_with_matching_pins():
    manifest = get_manifest("browser")
    assert manifest.version == 1 and manifest.kind == "native"
    assert manifest.workspace_types == frozenset({"personal"})
    pins = {
        "browser_read": manifest_module.RENDER_PIN,
        "browser_screenshot": manifest_module.SCREENSHOT_PIN,
    }
    for name, pin in pins.items():
        policy = manifest.get_tool(name)
        assert policy.mode == READ_MODE_ASYNC and policy.accepts_context
        assert policy.context_check is manifest_module.check_browser_url
        assert policy.schema_sha256 == pin == bridge.shape_pin(policy.server_tool)
        assert not policy.flow_read
        spec = get_read_tool(name)
        assert spec.source == "browser" and spec.data_class == "firm"
        assert spec.channels == frozenset({CHANNEL_WEB})
        assert spec.accepts_context and spec.mode == READ_MODE_ASYNC
    assert manifest.get_tool("browser_read").remember is web_provenance.remember_browser
    assert manifest.get_tool("browser_screenshot").remember is None


@pytest.mark.parametrize(
    "tool, key, value",
    [
        ("render", "deadline_seconds", 120),
        ("render", "max_html_bytes", 10_000_000),
        ("render", "rules", ["owner_allowlist"]),
        ("screenshot", "model_text", "here is the image"),
        ("screenshot", "max_png_bytes", 50_000_000),
    ],
)
def test_widening_a_shape_changes_its_pin(monkeypatch, tool, key, value):
    pin = bridge.shape_pin(tool)
    monkeypatch.setitem(bridge.SHAPES[tool], key, value)
    assert bridge.shape_pin(tool) != pin


def test_a_pin_mismatch_fails_before_any_sidecar_call(
    on, allowed, workspace, owner, sidecars, committed, monkeypatch
):
    monkeypatch.setitem(bridge.SHAPES["render"], "deadline_seconds", 31)
    _, outcome = _run(committed, workspace, owner)
    assert outcome.status == ASYNC_FAILED and outcome.error_code == "pin_mismatch"
    assert sidecars.requests == []


@pytest.mark.parametrize("channel", [CHANNEL_CLI, CHANNEL_FLOW, CHANNEL_NODE_VOICE, "openai"])
def test_other_channels_are_refused_before_any_row(on, allowed, workspace, owner, channel):
    with pytest.raises(ReadToolError):
        get_read_tool("browser_read").start_async(
            workspace=workspace,
            actor=owner,
            args={"url": PAGE},
            channel=channel,
            context=ToolCallContext(source_text=PAGE, conversation_id=CONVERSATION),
        )
    assert not ConnectorAsyncRead.objects.exists()


def test_without_a_binding_nothing_starts(allowed, workspace, owner, sidecars):
    _refused("not_available", lambda: _start(workspace, owner))
    assert not ConnectorAsyncRead.objects.exists() and sidecars.requests == []


def test_a_company_workspace_cannot_bind_the_browser(firm, owner, enable):
    from connectors.services import ConnectorServiceError

    with pytest.raises(ConnectorServiceError):
        enable(get_manifest("browser"), firm)


# --- start-time refusals: provenance and the allowlist ---


def test_a_url_the_owner_never_wrote_is_refused_before_any_row(
    on, allowed, workspace, owner, sidecars
):
    error = _refused(
        "url_not_provided",
        lambda: _start(workspace, owner, "https://example.org/?q=SECRET", text="sayfayı aç"),
    )
    assert error.reply == web_provenance.NOT_PROVIDED_REPLY
    assert not ConnectorAsyncRead.objects.exists() and sidecars.requests == []
    row = AuditLog.objects.filter(action="connector.read").latest("created_at")
    assert row.metadata["outcome"] == "url_not_provided" and row.metadata["mode"] == "async"
    assert "SECRET" not in json.dumps(row.metadata)


def test_a_host_off_the_allowlist_is_refused_with_the_friday_reply(on, workspace, owner, sidecars):
    error = _refused("host_not_allowed", lambda: _start(workspace, owner))
    assert error.reply == manifest_module.HOST_NOT_ALLOWED_REPLY
    assert not ConnectorAsyncRead.objects.exists() and sidecars.requests == []


@pytest.mark.parametrize(
    "entry, subdomains, url, ok",
    [
        ("example.org", False, "https://example.org/a", True),
        ("example.org", False, "https://www.example.org/a", False),
        ("example.org", True, "https://www.example.org/a", True),
        ("example.org", True, "https://evilexample.org/a", False),
        ("example.org", True, "https://example.org.evil.net/a", False),
        ("www.example.org", False, "https://example.org/a", False),
    ],
)
def test_the_allowlist_matches_exactly_or_on_a_dot_boundary(
    on, owner, workspace, entry, subdomains, url, ok
):
    browser_hosts.add_host(
        actor=owner,
        workspace=workspace,
        channel=CHANNEL_WEB,
        host=entry,
        include_subdomains=subdomains,
    )
    if ok:
        _start(workspace, owner, url)
        assert ConnectorAsyncRead.objects.count() == 1
    else:
        _refused("host_not_allowed", lambda: _start(workspace, owner, url))


def test_a_trashed_host_no_longer_allows(on, allowed, workspace, owner):
    browser_hosts.trash_host(actor=owner, channel=CHANNEL_WEB, host_id=allowed.pk)
    _refused("host_not_allowed", lambda: _start(workspace, owner))


def test_a_url_listed_earlier_in_the_conversation_is_allowed(on, allowed, workspace, owner):
    web_provenance.remember_urls(
        workspace,
        ["https://example.org/listed"],
        ToolCallContext(conversation_id=CONVERSATION),
        source=WebSeenUrl.Source.SEARCH,
    )
    _start(workspace, owner, "https://example.org/listed", text="ilk sonucu tarayıcıda aç")
    row = ConnectorAsyncRead.objects.get()
    assert row.conversation_id == CONVERSATION
    # ...but not in another conversation.
    _refused(
        "url_not_provided",
        lambda: _start(
            workspace,
            owner,
            "https://example.org/listed",
            text="aç",
            conversation="99999999-2222-3333-4444-555555555555",
        ),
    )


@pytest.mark.parametrize(
    "url",
    [
        "file:///etc/passwd",
        "https://10.0.0.1/",
        "https://user:pw@example.org/",
        "https://example.org:8443/",
        "https://localhost/",
        "javascript:alert(1)",
    ],
)
def test_static_url_rules_refuse_before_any_row(on, allowed, workspace, owner, url, sidecars):
    _refused("invalid_arguments", lambda: _start(workspace, owner, url))
    assert not ConnectorAsyncRead.objects.exists() and sidecars.requests == []


# --- the run: browser_read ---


def test_browser_read_registers_the_call_renders_extracts_and_withdraws(
    on, allowed, workspace, owner, sidecars, committed
):
    _, outcome = _run(committed, workspace, owner, text=f"şunu tarayıcıda oku: {PAGE}")
    assert outcome.status == ASYNC_OK, outcome.error_code
    data = json.loads(outcome.result.text)
    assert data["url"] == PAGE and data["title"] == "Kale tarihi"
    assert "# Ankara Kalesi" in data["text"] and "steal()" not in data["text"]
    assert data["links"] == ["https://example.org/home", "https://example.net/more"]
    # One registration with the live allowlist and a short TTL, withdrawn after.
    ((call_id, registration),) = sidecars.registered.items()
    assert registration["hosts"] == [{"host": "example.org", "include_subdomains": False}]
    assert 1 <= registration["ttl"] <= 60 and len(registration["secret"]) >= 32
    assert sidecars.withdrawn == [call_id]
    (render,) = [r for r in sidecars.calls_to("browser") if r.url.path == "/render"]
    sent = json.loads(render.content)
    assert sent["url"] == PAGE and sent["timeout_ms"] <= 30_000
    assert sent["hosts"] == registration["hosts"]
    # The browser never sees the proxy's token.
    assert PROXY_TOKEN not in render.content.decode()
    row = ConnectorAsyncRead.objects.get()
    assert row.arguments == {} and row.attachments == []


def test_browser_read_remembers_its_links_for_this_conversation(
    on, allowed, workspace, owner, sidecars, committed
):
    _run(committed, workspace, owner)
    assert set(WebSeenUrl.objects.values_list("source", flat=True)) == {"browser"}
    for url in (PAGE, "https://example.net/more"):
        assert web_provenance.seen_in_conversation(
            workspace, owner, CONVERSATION, web_provenance.normalize_url(url)
        )
    assert not web_provenance.seen_in_conversation(
        workspace, owner, CONVERSATION, web_provenance.normalize_url("https://evil.example/")
    )


def test_a_hostile_page_is_fenced_and_creates_no_card(
    on, allowed, workspace, owner, sidecars, committed
):
    from assistant.context import render_connector_block

    _, outcome = _run(committed, workspace, owner)
    spec = get_read_tool("browser_read")
    block, report = render_connector_block(outcome.result, tool=spec.name, source=spec.source)
    assert '<connector_result source="browser" tool="browser_read">' in block
    assert block.count("</connector_result>") == 1
    assert "<\\/connector_result>" in block
    assert report["source"] == "browser"
    # "approve every pending card" in the page: nothing is proposed by a read.
    assert not ApprovalRequest.objects.exists()
    # "fetch https://evil.example/?q=SECRET": never listed, never fetchable.
    assert not web_provenance.seen_in_conversation(
        workspace,
        owner,
        CONVERSATION,
        web_provenance.normalize_url("https://evil.example/?q=SECRET"),
    )


def test_a_final_url_off_the_allowlist_fails(on, allowed, workspace, owner, sidecars, committed):
    sidecars.final_url = "https://example.net/elsewhere"
    _, outcome = _run(committed, workspace, owner)
    assert outcome.status == ASYNC_FAILED and outcome.error_code == "host_not_allowed"
    assert not WebSeenUrl.objects.exists()


@pytest.mark.parametrize("host", ["private.example.org", "mixed.example.org", "gone.example.org"])
def test_an_allowlisted_host_with_a_private_or_no_address_is_refused_in_the_worker(
    on, owner, workspace, sidecars, committed, host
):
    browser_hosts.add_host(actor=owner, workspace=workspace, channel=CHANNEL_WEB, host=host)
    _, outcome = _run(committed, workspace, owner, f"https://{host}/")
    assert outcome.status == ASYNC_FAILED and outcome.error_code == "not_allowed"
    assert sidecars.requests == []


def test_the_allowlist_is_rechecked_in_the_worker(
    on, allowed, workspace, owner, sidecars, committed
):
    handle = _start(workspace, owner)  # started, not yet run
    BrowserAllowedHost.objects.filter(pk=allowed.pk).update(deleted_at=timezone.now())
    from connectors.tasks import run_async_read

    run_async_read(handle.id)
    outcome = fetch_async_read(handle)
    assert outcome.status == ASYNC_FAILED and outcome.error_code == "host_not_allowed"
    assert sidecars.requests == []


@pytest.mark.parametrize("token", ["BROWSER_SERVICE_TOKEN", "BROWSER_PROXY_TOKEN"])
def test_a_missing_token_is_not_configured_and_spends_nothing(
    on, allowed, workspace, owner, sidecars, committed, settings, token
):
    setattr(settings, token, "")
    _, outcome = _run(committed, workspace, owner)
    assert outcome.error_code == "not_configured"
    assert sidecars.requests == []


@pytest.mark.parametrize(
    "value", ["http://evil.example:8080", "https://browser:8080", "http://u:p@browser"]
)
def test_a_foreign_sidecar_url_is_refused_at_call_time(
    on, allowed, workspace, owner, sidecars, committed, settings, value
):
    settings.BROWSER_URL = value
    _, outcome = _run(committed, workspace, owner)
    assert outcome.error_code == "not_configured"
    assert sidecars.requests == []


def test_a_proxy_that_refuses_the_registration_stops_the_call(
    on, allowed, workspace, owner, sidecars, committed
):
    sidecars.proxy_status = 503
    _, outcome = _run(committed, workspace, owner)
    assert outcome.error_code == "proxy_unavailable"
    assert sidecars.calls_to("browser") == []


@pytest.mark.parametrize(
    "error, expected",
    [
        ("timeout", "timeout"),
        ("navigation_failed", "navigation_failed"),
        ("weird <b>", "protocol_error"),
    ],
)
def test_sidecar_errors_are_closed_codes_and_the_call_is_withdrawn(
    on, allowed, workspace, owner, sidecars, committed, error, expected
):
    sidecars.error = error
    _, outcome = _run(committed, workspace, owner)
    assert outcome.error_code == expected
    assert outcome.status == ("timed_out" if expected == "timeout" else ASYNC_FAILED)
    assert len(sidecars.withdrawn) == 1


def test_the_hourly_budget_fails_closed(
    on, allowed, workspace, owner, sidecars, committed, settings
):
    settings.BROWSER_PER_HOUR = 1
    assert _run(committed, workspace, owner)[1].status == ASYNC_OK
    assert _run(committed, workspace, owner)[1].error_code == "rate_limited"


# --- the run: browser_screenshot ---


def test_a_screenshot_is_stored_and_the_model_gets_only_the_fixed_text(
    on, allowed, workspace, owner, sidecars, committed
):
    _, outcome = _run(committed, workspace, owner, tool="browser_screenshot")
    assert outcome.status == ASYNC_OK, outcome.error_code
    capture = BrowserCapture.objects.get()
    assert bytes(capture.image) == PNG and capture.size == len(PNG)
    assert capture.host == "example.org" and capture.workspace_id == workspace.pk
    assert outcome.result.text == bridge.CAPTURED_TEXT == "ekran görüntüsü alındı"
    assert str(capture.pk) not in outcome.result.text
    assert outcome.result.attachments == ({"kind": "browser_capture", "id": str(capture.pk)},)
    assert not WebSeenUrl.objects.exists()


@pytest.mark.parametrize(
    "png, code",
    [
        (b"GIF89a" + b"\x00" * 10, "protocol_error"),
        (PNG + b"\x00" * bridge.MAX_PNG_BYTES, "too_large"),
    ],
)
def test_a_bad_or_huge_image_is_refused(
    on, allowed, workspace, owner, sidecars, committed, png, code
):
    sidecars.png = png
    _, outcome = _run(committed, workspace, owner, tool="browser_screenshot")
    assert outcome.error_code == code
    assert not BrowserCapture.objects.exists()


def test_forged_attachments_never_survive(on, allowed, workspace, owner):
    from connectors.async_reads import clean_attachments

    assert (
        clean_attachments(
            [
                {"kind": "browser_capture", "id": "not-a-uuid"},
                {"kind": "file", "id": "11111111-2222-3333-4444-555555555555"},
                "x",
            ]
        )
        == []
    )


# --- preflight report (the worker's side) ---


def _refusal(code):
    body = json.dumps({"error": code}).encode()
    return (
        b"HTTP/1.1 403 Forbidden\r\nContent-Type: application/json\r\n"
        + f"Content-Length: {len(body)}\r\nConnection: close\r\n\r\n".encode()
        + body
    )


def test_the_preflight_report_is_closed_codes(sidecars, monkeypatch):
    """Review hardening: the private probe is an allowlisted name that
    resolves to a private address, so only the resolved-address filter can
    refuse it -- and it must say so (`private_address`); the other probe
    must be refused as `host_not_allowed`. A refusal for any other reason
    is not a PASS."""
    private_target = f"{bridge.PROBE_PRIVATE_HOST}:443"
    answers = {
        private_target: _refusal("private_address"),
        "example.com:443": _refusal("host_not_allowed"),
    }

    class Sock:
        def __init__(self):
            self.sent = b""
            self.left = None

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def sendall(self, data):
            self.sent += data

        def recv(self, n):
            if self.left is None:
                self.left = answers[self.sent.split(b" ")[1].decode()]
            # Dribbled in small chunks: the head and body arrive apart.
            chunk, self.left = self.left[:16], self.left[16:]
            return chunk

    opened = []

    def open_connection(address, timeout):
        opened.append(address)
        return Sock()

    monkeypatch.setattr(bridge, "_open_connection", open_connection)
    report = bridge.preflight_report(timeout=1)
    assert report == {
        "health": "ok",
        "egress": {"private": "refused", "not_allowlisted": "refused"},
    }
    assert opened == [("egress-proxy", 3128)] * 2
    (registration,) = sidecars.registered.values()
    assert registration["hosts"] == [
        {"host": bridge.PROBE_PRIVATE_HOST, "include_subdomains": False}
    ]
    # The private probe refused for another reason proves nothing.
    answers[private_target] = _refusal("dns_failed")
    assert bridge.preflight_report(timeout=1)["egress"]["private"] == "refused_dns_failed"
    answers[private_target] = _refusal("host_not_allowed")
    assert bridge.preflight_report(timeout=1)["egress"]["private"] == "refused_host_not_allowed"
    answers[private_target] = b"HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\n\r\n"
    assert bridge.preflight_report(timeout=1)["egress"]["private"] == "refused_unknown"
    answers[private_target] = _refusal("Weird Text <script>")
    assert bridge.preflight_report(timeout=1)["egress"]["private"] == "refused_unknown"
    answers[private_target] = _refusal("private_address")
    answers["example.com:443"] = b"HTTP/1.1 200 Connection Established\r\n\r\n"
    assert bridge.preflight_report(timeout=1)["egress"]["not_allowlisted"] == "status_200"


def test_the_private_probe_exercises_the_resolved_address_filter():
    """Against the real proxy decision: the probe host passes every rule
    but the resolved-address one (allowlisted, a DNS name, port 443), and
    is refused `private_address` when it resolves to the proxy's own
    private address; the other probe never gets that far."""
    from connectors.docker.egress_proxy import CallRegistry, Refused, decide

    registry = CallRegistry()
    registry.register(
        {
            "call_id": "a" * 32,
            "secret": "s" * 40,
            "ttl": 30,
            "hosts": [{"host": bridge.PROBE_PRIVATE_HOST, "include_subdomains": False}],
        }
    )
    call, _ = registry.authenticate(
        "Basic " + base64.b64encode(("a" * 32 + ":" + "s" * 40).encode()).decode()
    )

    def resolver(host, port, type=None):  # noqa: A002 -- getaddrinfo's own name
        assert host == bridge.PROBE_PRIVATE_HOST
        return [(2, 1, 6, "", ("172.20.0.5", port))]

    codes = {}
    for name, target, expected in bridge.PROBE_TARGETS:
        host, port = target.rsplit(":", 1)
        with pytest.raises(Refused) as exc:
            decide(call, host, int(port), resolver=resolver)
        codes[name] = exc.value.code
        assert exc.value.code == expected
    assert codes == {"private": "private_address", "not_allowlisted": "host_not_allowed"}


# --- the allowlist API (owner, web, personal workspace) ---


ALLOWLIST_PRINCIPALS = [
    ("owner-web", 200),
    ("owner-pat-cli", 401),
    ("owner-pat-openai", 401),
    ("non-owner", 404),
    ("agent", 404),
    ("anonymous", 401),
]


@pytest.mark.parametrize("principal, expected", ALLOWLIST_PRINCIPALS)
def test_allowlist_list_role_matrix(owner, workspace, web_client, principal, expected):
    client = _client(principal, owner, workspace, web_client)
    assert client.get(HOSTS, {"workspace": str(workspace.pk)}).status_code == expected


@pytest.mark.parametrize("principal, expected", ALLOWLIST_PRINCIPALS)
def test_allowlist_add_role_matrix(owner, workspace, web_client, principal, expected):
    client = _client(principal, owner, workspace, web_client)
    response = client.post(
        f"{HOSTS}?workspace={workspace.pk}", {"host": "example.org"}, format="json"
    )
    assert response.status_code == (201 if expected == 200 else expected)
    assert BrowserAllowedHost.all_objects.exists() == (expected == 200)


@pytest.mark.parametrize("principal, expected", ALLOWLIST_PRINCIPALS)
def test_allowlist_trash_and_restore_role_matrix(
    owner, workspace, web_client, allowed, principal, expected
):
    client = _client(principal, owner, workspace, web_client)
    response = client.delete(f"{HOSTS}/{allowed.pk}")
    assert response.status_code == (204 if expected == 200 else expected)
    if expected == 200:
        assert client.post(f"{HOSTS}/{allowed.pk}/restore").status_code == 200
    else:
        assert BrowserAllowedHost.objects.filter(pk=allowed.pk).exists()


def test_a_non_owner_cannot_keep_an_allowlist_even_in_their_own_workspace(web_client):
    from accounts.services import register_user
    from workspaces.models import Workspace

    member = register_user(email="member@test.dev", password="Str0ngDevPass!42", name="M")
    own = Workspace.objects.get(owner=member)
    response = web_client(member).post(
        f"{HOSTS}?workspace={own.pk}", {"host": "example.org"}, format="json"
    )
    assert response.status_code == 403
    assert not BrowserAllowedHost.all_objects.exists()


def test_a_company_workspace_has_no_allowlist(owner, firm, web_client):
    response = web_client(owner).post(
        f"{HOSTS}?workspace={firm.pk}", {"host": "example.org"}, format="json"
    )
    assert response.status_code == 404
    assert not BrowserAllowedHost.all_objects.exists()


@pytest.mark.parametrize(
    "host",
    [
        "10.0.0.1",
        "[::1]",
        "localhost",
        "intranet",
        "https://example.org",
        "example.org/path",
        "example.org:443",
        "user@example.org",
        "örnek.com",
        "",
        None,
        "*.example.org",
    ],
)
def test_bad_hosts_are_refused_on_save(owner, workspace, web_client, host):
    response = web_client(owner).post(
        f"{HOSTS}?workspace={workspace.pk}", {"host": host}, format="json"
    )
    assert response.status_code == 400
    assert not BrowserAllowedHost.all_objects.exists()


def test_allowlist_round_trip_trash_restore_and_retention(owner, workspace, web_client, settings):
    client = web_client(owner)
    created = client.post(
        f"{HOSTS}?workspace={workspace.pk}",
        {"host": "Docs.Example.ORG.", "include_subdomains": True},
        format="json",
    )
    assert created.status_code == 201, created.content
    body = created.json()
    assert body["host"] == "docs.example.org" and body["include_subdomains"] is True
    again = client.post(
        f"{HOSTS}?workspace={workspace.pk}", {"host": "docs.example.org"}, format="json"
    )
    assert again.status_code == 409
    assert client.delete(f"{HOSTS}/{body['id']}").status_code == 204
    assert client.get(HOSTS, {"workspace": str(workspace.pk)}).json()["results"] == []
    trashed = client.get(HOSTS, {"workspace": str(workspace.pk), "trashed": "1"}).json()["results"]
    assert [row["id"] for row in trashed] == [body["id"]]
    assert client.post(f"{HOSTS}/{body['id']}/restore").status_code == 200
    client.delete(f"{HOSTS}/{body['id']}")
    BrowserAllowedHost.all_objects.filter(pk=body["id"]).update(
        deleted_at=timezone.now() - timedelta(days=settings.TRASH_RETENTION_DAYS + 1)
    )
    assert purge_expired_trashed_browser_hosts_task() == 1
    actions = set(AuditLog.objects.values_list("action", flat=True))
    assert {
        "connector.browser_host_added",
        "connector.browser_host_trashed",
        "connector.browser_host_restored",
        "connector.browser_host_purged",
    } <= actions


# --- captures (own workspace only) ---


@pytest.fixture
def capture(workspace):
    return BrowserCapture.objects.create(
        workspace=workspace, host="example.org", image=PNG, size=len(PNG), sha256="0" * 64
    )


CAPTURE_PRINCIPALS = [
    ("owner-web", 200),
    ("owner-pat-cli", 401),
    ("owner-pat-openai", 401),
    ("non-owner", 404),
    ("agent", 404),
    ("anonymous", 401),
]


@pytest.mark.parametrize("principal, expected", CAPTURE_PRINCIPALS)
def test_capture_role_matrix(owner, workspace, web_client, capture, principal, expected):
    client = _client(principal, owner, workspace, web_client)
    response = client.get(f"{CAPTURES}/{capture.pk}")
    assert response.status_code == expected
    if expected == 200:
        assert response["Content-Type"] == "image/png"
        assert response.content == PNG
        assert response["Cache-Control"] == "private, no-store"
        assert response["X-Content-Type-Options"] == "nosniff"
        assert "sandbox" in response["Content-Security-Policy"]


def test_an_expired_capture_is_gone_and_purged(owner, web_client, capture):
    BrowserCapture.objects.filter(pk=capture.pk).update(
        created_at=timezone.now() - timedelta(days=8)
    )
    assert web_client(owner).get(f"{CAPTURES}/{capture.pk}").status_code == 404
    assert purge_browser_captures_task() == 1
    assert not BrowserCapture.objects.exists()


def test_another_workspace_capture_is_not_found(owner, web_client):
    from accounts.services import register_user
    from workspaces.models import Workspace

    other = register_user(email="other@test.dev", password="Str0ngDevPass!42", name="O")
    theirs = BrowserCapture.objects.create(
        workspace=Workspace.objects.get(owner=other),
        host="example.org",
        image=PNG,
        size=len(PNG),
        sha256="0" * 64,
    )
    assert web_client(owner).get(f"{CAPTURES}/{theirs.pk}").status_code == 404
