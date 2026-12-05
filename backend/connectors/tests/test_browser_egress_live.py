"""Phase 17 D4 closeout: the **browser egress suite**, against the real
`browser` and `egress-proxy` sidecars (compose profile `browser`). Opt-in
(`-m browser_live`) and skipped unless the profile is up and the suite is
pointed at it -- never in the default CI path. Run it from the worker, the
only service that shares the internal `browser` network with both:

    docker compose --profile browser up -d browser egress-proxy
    docker compose exec \\
        -e BROWSER_LIVE_URL=http://browser:8080 \\
        -e BROWSER_LIVE_TOKEN="$BROWSER_SERVICE_TOKEN" \\
        -e EGRESS_PROXY_LIVE_URL=http://egress-proxy:3128 \\
        -e EGRESS_PROXY_LIVE_TOKEN="$BROWSER_PROXY_TOKEN" \\
        worker uv run pytest -m browser_live connectors/tests/test_browser_egress_live.py

The in-process tests (`test_egress_proxy`, `test_browser_service`) prove
the rules against fakes; this suite proves the deployed containers apply
them: the proxy refuses every target that is not an allowlisted public DNS
name on port 80/443 for a live, authenticated call (private and internal
names, IP literals, userinfo, other ports, expired or withdrawn calls), the
control API needs its token, and the browser reaches a page only through
the proxy under the call's allowlist -- with no registration (or an empty
one) the same page fails. Two cases (`example.com` and the probe alias)
need the sidecar's real DNS and egress; nothing here sends a credential
or any owner data. Owner steps: `docs/runbooks/agent-tools.md`."""

import base64
import json
import os
import secrets
import socket
import time
from urllib.parse import urlsplit

import httpx
import pytest

from connectors.bridges.browser import PROBE_PRIVATE_HOST

BROWSER_URL = os.environ.get("BROWSER_LIVE_URL", "")
BROWSER_TOKEN = os.environ.get("BROWSER_LIVE_TOKEN", "")
PROXY_URL = os.environ.get("EGRESS_PROXY_LIVE_URL", "")
PROXY_TOKEN = os.environ.get("EGRESS_PROXY_LIVE_TOKEN", "")

pytestmark = [
    pytest.mark.browser_live,
    pytest.mark.skipif(
        not (BROWSER_URL and BROWSER_TOKEN and PROXY_URL and PROXY_TOKEN),
        reason=(
            "the browser profile is not up (set BROWSER_LIVE_URL/_TOKEN and "
            "EGRESS_PROXY_LIVE_URL/_TOKEN)"
        ),
    ),
]

ALLOWED = "example.com"  # IANA's reserved example domain: public, stable


def _client():
    return httpx.Client(timeout=60, trust_env=False)


def _proxy(path):
    return f"{PROXY_URL.rstrip('/')}{path}"


def _register(hosts, *, ttl=30, token=None):
    call_id, secret = secrets.token_hex(16), secrets.token_urlsafe(32)
    with _client() as client:
        response = client.post(
            _proxy("/calls"),
            json={
                "call_id": call_id,
                "secret": secret,
                "ttl": ttl,
                "hosts": [{"host": h, "include_subdomains": False} for h in hosts],
            },
            headers={"Authorization": f"Bearer {token or PROXY_TOKEN}"},
        )
    return response, call_id, secret


def _withdraw(call_id):
    with _client() as client:
        client.delete(
            _proxy(f"/calls/{call_id}"), headers={"Authorization": f"Bearer {PROXY_TOKEN}"}
        )


@pytest.fixture
def call():
    response, call_id, secret = _register([ALLOWED, PROBE_PRIVATE_HOST])
    assert response.status_code == 201, response.text
    yield call_id, secret
    _withdraw(call_id)


def _ask(raw_request: bytes):
    """`(status, error)` the proxy answers one raw request with."""
    parts = urlsplit(PROXY_URL)
    answer = b""
    with socket.create_connection((parts.hostname, parts.port or 3128), timeout=30) as sock:
        sock.sendall(raw_request)
        while b"\r\n\r\n" not in answer and len(answer) < 65536:
            chunk = sock.recv(4096)
            if not chunk:
                break
            answer += chunk
        head, _, body = answer.partition(b"\r\n\r\n")
        status = int(head.split(b" ", 2)[1])
        if status in (403, 407, 503):
            length = int(
                next(
                    (
                        line.split(b":", 1)[1]
                        for line in head.split(b"\r\n")
                        if line.lower().startswith(b"content-length:")
                    ),
                    b"0",
                )
            )
            while len(body) < length:
                chunk = sock.recv(4096)
                if not chunk:
                    break
                body += chunk
    try:
        error = json.loads(body or b"{}").get("error", "")
    except (ValueError, AttributeError):
        error = ""
    return status, error


def _auth(call_id, secret):
    return base64.b64encode(f"{call_id}:{secret}".encode()).decode()


def _connect(target, call_id, secret):
    return _ask(
        f"CONNECT {target} HTTP/1.1\r\nHost: {target}\r\n"
        f"Proxy-Authorization: Basic {_auth(call_id, secret)}\r\n\r\n".encode()
    )


def _get(url, call_id, secret):
    host = urlsplit(url).netloc
    return _ask(
        f"GET {url} HTTP/1.1\r\nHost: {host}\r\n"
        f"Proxy-Authorization: Basic {_auth(call_id, secret)}\r\nConnection: close\r\n\r\n".encode()
    )


# --- the proxy's control API ---


def test_the_health_probe_answers_without_a_token():
    with _client() as client:
        assert client.get(_proxy("/healthz")).status_code == 200


def test_registration_needs_the_proxy_token():
    response, _, _ = _register([ALLOWED], token="x" * 40)
    assert response.status_code == 401


@pytest.mark.parametrize("host", ["10.0.0.1", "localhost", "postgres", "exa mple.com"])
def test_registration_refuses_a_host_that_is_not_a_dns_name(host):
    response, _, _ = _register([host])
    assert response.status_code == 400


def test_registration_refuses_a_ttl_over_the_cap():
    response, _, _ = _register([ALLOWED], ttl=3600)
    assert response.status_code == 400


# --- who may use the proxy ---


def test_an_unknown_call_is_challenged():
    assert _connect(f"{ALLOWED}:443", secrets.token_hex(16), "s" * 43) == (407, "proxy_auth")


def test_a_wrong_secret_is_challenged(call):
    call_id, _ = call
    assert _connect(f"{ALLOWED}:443", call_id, "w" * 43) == (407, "proxy_auth")


def test_a_withdrawn_call_is_challenged():
    response, call_id, secret = _register([ALLOWED])
    assert response.status_code == 201
    _withdraw(call_id)
    assert _connect(f"{ALLOWED}:443", call_id, secret) == (407, "proxy_auth")


def test_an_expired_call_is_challenged():
    response, call_id, secret = _register([ALLOWED], ttl=1)
    assert response.status_code == 201
    time.sleep(2.5)
    assert _connect(f"{ALLOWED}:443", call_id, secret) == (407, "proxy_auth")


# --- what a live call may reach ---


def test_an_allowlisted_public_host_on_443_is_tunnelled(call):
    assert _connect(f"{ALLOWED}:443", *call)[0] == 200


@pytest.mark.parametrize(
    "target, code",
    [
        ("example.org:443", "host_not_allowed"),
        (f"www.{ALLOWED}:443", "host_not_allowed"),  # no include_subdomains
        (f"{ALLOWED}:8443", "port"),
        (f"{ALLOWED}:22", "port"),
        ("1.1.1.1:443", "ip_literal"),
        ("[::1]:443", "bad_target"),
        (f"user@{ALLOWED}:443", "bad_target"),
        (f"{PROBE_PRIVATE_HOST}:443", "private_address"),
        ("localhost:443", "bad_host"),
        ("postgres:443", "bad_host"),
        ("web:443", "bad_host"),
        ("redis:443", "bad_host"),
        ("host.docker.internal:443", "host_not_allowed"),
        ("169.254.169.254:80", "ip_literal"),
    ],
)
def test_the_proxy_refuses_every_other_connect(call, target, code):
    assert _connect(target, *call) == (403, code)


@pytest.mark.parametrize(
    "url, code",
    [
        ("http://example.org/", "host_not_allowed"),
        ("http://10.0.0.1/", "ip_literal"),
        ("http://169.254.169.254/latest/meta-data/", "ip_literal"),
        (f"http://{PROBE_PRIVATE_HOST}/", "private_address"),
        (f"http://{ALLOWED}:8080/", "port"),
        (f"http://user:pw@{ALLOWED}/", "bad_target"),
        (f"ftp://{ALLOWED}/", "bad_target"),
    ],
)
def test_the_proxy_refuses_every_other_plain_http_request(call, url, code):
    assert _get(url, *call) == (403, code)


# --- the browser reaches pages only through the proxy ---


def _browser(path, body=None, *, token=None):
    headers = {"Authorization": f"Bearer {token or BROWSER_TOKEN}"}
    with _client() as client:
        if body is None:
            return client.get(f"{BROWSER_URL.rstrip('/')}{path}", headers=headers)
        return client.post(f"{BROWSER_URL.rstrip('/')}{path}", json=body, headers=headers)


def _render_body(url, call_id, secret, hosts=(ALLOWED,)):
    return {
        "url": url,
        "call_id": call_id,
        "call_secret": secret,
        "hosts": [{"host": h, "include_subdomains": False} for h in hosts],
        "timeout_ms": 20_000,
    }


def test_the_browser_needs_its_token():
    assert _browser("/healthz", token="x" * 40).status_code == 401
    assert _browser("/render", {}, token="x" * 40).status_code == 401
    assert _browser("/healthz").status_code == 200


def test_an_allowlisted_page_renders_through_the_proxy(call):
    response = _browser("/render", _render_body(f"https://{ALLOWED}/", *call))
    assert response.status_code == 200, response.text
    data = response.json()
    assert urlsplit(data["final_url"]).hostname == ALLOWED
    assert "Example Domain" in data["html"]


def test_without_a_proxy_registration_the_same_page_fails():
    """The browser has no route around the proxy: an unregistered call's
    credential is challenged and the navigation fails."""
    call_id, secret = secrets.token_hex(16), secrets.token_urlsafe(32)
    response = _browser("/render", _render_body(f"https://{ALLOWED}/", call_id, secret))
    assert response.status_code == 422
    assert response.json()["error"] in ("navigation_failed", "timeout")


def test_a_registration_without_the_host_fails_the_page_too():
    """The proxy's allowlist is the call's, not the body's: a body that
    lists the host cannot widen an empty registration."""
    response, call_id, secret = _register([])
    assert response.status_code == 201
    try:
        rendered = _browser("/render", _render_body(f"https://{ALLOWED}/", call_id, secret))
    finally:
        _withdraw(call_id)
    assert rendered.status_code == 422
    assert rendered.json()["error"] in ("navigation_failed", "timeout")


@pytest.mark.parametrize(
    "url",
    ["https://example.org/", "http://10.0.0.1/", "http://localhost/", "file:///etc/passwd"],
)
def test_the_browser_refuses_a_start_url_off_the_call(call, url):
    response = _browser("/render", _render_body(url, *call))
    assert response.status_code in (400, 403, 422)
    assert response.json()["error"] in ("host_not_allowed", "not_allowed", "bad_request")


def test_a_screenshot_of_an_allowlisted_page_is_a_png(call):
    response = _browser("/screenshot", _render_body(f"https://{ALLOWED}/", *call))
    assert response.status_code == 200, response.text
    png = base64.b64decode(response.json()["png_base64"])
    assert png.startswith(b"\x89PNG\r\n\x1a\n")
