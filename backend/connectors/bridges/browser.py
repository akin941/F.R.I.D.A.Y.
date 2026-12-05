"""Friday's browser -- the `browser` connector's bridge (Phase 17 D4,
ADR-021 decision 6).

Two async reads, run once in the worker (`connectors.async_reads`):

- `render` (`browser_read`): the `browser` sidecar opens the page in a
  fresh headless Chromium and returns its rendered HTML; the worker
  extracts it with the same extractor as `web_fetch` (title, plain text
  with headings, a capped list of public links), sized to
  `CONNECTOR_RESULT_MAX_CHARS`. Fenced by the follow-up as
  `<connector_result source="browser" …>`: untrusted data.
- `screenshot` (`browser_screenshot`): the sidecar returns one PNG (at most
  `MAX_PNG_BYTES`), stored as a `BrowserCapture` for the owner to see in
  the chat. The model gets only `CAPTURED_TEXT` -- never the image, its
  size or its id (no vision path in v1); the capture id travels as a
  Friday-authored attachment beside the follow-up.

Each call, before anything leaves the worker:

1. the declared shape's pin; a workspace; the URL's static rules
   (`web_fetch.split_fetch_url`: http(s), the scheme's own port, no
   userinfo, a DNS name);
2. the host on the workspace's **owner allowlist**
   (`connectors.browser_hosts`), and every resolved address public
   (`http_guard.resolve_public`; the proxy re-checks with a pinned dial);
3. a per-workspace hourly budget (`BROWSER_PER_HOUR`, fails closed);
4. a fresh call id and a random per-call secret are registered with the
   `egress-proxy` sidecar together with the current allowlist (TTL at most
   `CALL_TTL_SECONDS`) -- authenticated with `BROWSER_PROXY_TOKEN`, which
   only the worker and the proxy hold; Chromium authenticates to the proxy
   as `call_id:secret` and can reach nothing else;
5. the sidecar is asked over the internal `browser` network with
   `BROWSER_SERVICE_TOKEN`; the call's registration is withdrawn
   afterwards, whatever happened.

The page's final URL must still be on the allowlist. No upstream text
ever leaves this module: closed codes only (an unknown sidecar code reads
`protocol_error`). `BROWSER_URL` and
`BROWSER_PROXY_URL` are refused unless they are `http://` on loopback or
their own compose service (`browser`, `egress-proxy`).
"""

import base64
import binascii
import hashlib
import json
import re
import secrets
import socket
import time
from dataclasses import dataclass
from urllib.parse import urlsplit

import httpx
from django.conf import settings
from django.core.cache import cache

from connectors import browser_hosts, http_guard
from connectors.bridges import http as http_bridge
from connectors.bridges import web_fetch
from connectors.docker import browser_service as act_rules
from connectors.mcp_client import CallResult, ConnectorError
from connectors.models import BrowserCapture
from core.sidecar_url import SidecarUrlRefused, sidecar_base_url

RENDER = "render"
SCREENSHOT = "screenshot"
SERVER_TOOLS = (RENDER, SCREENSHOT)
DEADLINE_SECONDS = 30
# The worker waits this much longer than the call's deadline for the
# sidecar's answer; the sidecar's own hard cap
# (`browser_service.HARD_CAP_GRACE_MS`) is shorter, so it has stopped first.
SIDECAR_HTTP_MARGIN_SECONDS = 5
CALL_TTL_SECONDS = 60
MAX_HTML_BYTES = 2_097_152
MAX_PNG_BYTES = 2_097_152
VIEWPORT = {"width": 1280, "height": 800}
# What the model is told about a screenshot -- the whole of it.
CAPTURED_TEXT = "ekran görüntüsü alındı"
PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
TOKEN_MIN_CHARS = 32
SERVICE_NAME = "browser"
PROXY_NAME = "egress-proxy"
SERVICE_PORT = 8080
PROXY_PORT = 3128
# The sidecar's closed error vocabulary; anything else reads `protocol_error`.
SIDECAR_CODES = frozenset(
    {"timeout", "host_not_allowed", "navigation_failed", "too_large", "busy", "not_allowed"}
)

_RULES = [
    "owner_allowlist",
    "every_address_public",
    "proxy_only_egress",
    "per_call_proxy_credential",
    "fresh_context",
    "no_downloads",
    "no_permissions",
    "service_workers_blocked",
    "webrtc_off",
]

# The declared shapes; their sha256 are the manifest pins (a test keeps
# them equal). Widening one -- another scheme, a bigger cap, a longer
# deadline, a rule dropped -- is a reviewed change of the pin and the
# manifest version.
SHAPES = {
    RENDER: {
        "server_tool": RENDER,
        "url_rules": list(web_fetch.SHAPE["url_rules"][:7]),
        "rules": _RULES,
        "deadline_seconds": DEADLINE_SECONDS,
        "max_html_bytes": MAX_HTML_BYTES,
        "extract": web_fetch.SHAPE["extract"],
        "fields": web_fetch.SHAPE["fields"],
    },
    SCREENSHOT: {
        "server_tool": SCREENSHOT,
        "url_rules": list(web_fetch.SHAPE["url_rules"][:7]),
        "rules": _RULES,
        "deadline_seconds": DEADLINE_SECONDS,
        "max_png_bytes": MAX_PNG_BYTES,
        "viewport": VIEWPORT,
        "model_text": CAPTURED_TEXT,
    },
}


def shape_pin(server_tool) -> str:
    material = json.dumps(SHAPES[server_tool], sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(material.encode()).hexdigest()


# Test seams: an `httpx` transport for both sidecars, and the socket the
# preflight egress probe opens to the proxy.
_transport = None
_open_connection = socket.create_connection


# --- configuration ---


def service_endpoint() -> str:
    try:
        return sidecar_base_url(
            settings.BROWSER_URL, service=SERVICE_NAME, default_port=SERVICE_PORT
        )
    except SidecarUrlRefused:
        raise ConnectorError("not_configured") from None


def proxy_endpoint() -> str:
    try:
        return sidecar_base_url(
            settings.BROWSER_PROXY_URL, service=PROXY_NAME, default_port=PROXY_PORT
        )
    except SidecarUrlRefused:
        raise ConnectorError("not_configured") from None


def _token(name) -> str:
    value = str(getattr(settings, name, "") or "")
    if len(value) < TOKEN_MIN_CHARS:
        raise ConnectorError("not_configured")
    return value


def _client(timeout) -> httpx.Client:
    return httpx.Client(
        transport=_transport, timeout=timeout, follow_redirects=False, trust_env=False
    )


def _take_rate_slot(workspace) -> None:
    """Per workspace, per clock hour; a cache outage fails closed."""
    window = int(time.time() // 3600)
    key = f"connectors:browser:rate:{getattr(workspace, 'pk', 'none')}:{window}"
    limit = int(getattr(settings, "BROWSER_PER_HOUR", 30))
    try:
        cache.add(key, 0, 3700)
        used = cache.incr(key)
    except Exception:  # noqa: BLE001 -- a cache outage fails closed
        raise ConnectorError("rate_limited") from None
    if used > limit:
        raise ConnectorError("rate_limited")


def _hosts_payload(entries) -> list:
    return [{"host": host, "include_subdomains": bool(sub)} for host, sub in entries]


# --- the proxy's per-call registration ---


def register_call(call_id, secret, entries, *, ttl, timeout=5.0) -> None:
    body = {
        "call_id": call_id,
        "secret": secret,
        "hosts": _hosts_payload(entries),
        "ttl": int(min(max(ttl, 1), CALL_TTL_SECONDS)),
    }
    try:
        with _client(timeout) as client:
            response = client.post(
                f"{proxy_endpoint()}/calls",
                json=body,
                headers={"Authorization": f"Bearer {_token('BROWSER_PROXY_TOKEN')}"},
            )
    except httpx.HTTPError:
        raise ConnectorError("proxy_unavailable") from None
    if response.status_code != 201:
        raise ConnectorError("proxy_unavailable")


def withdraw_call(call_id, *, timeout=5.0) -> None:
    """Best effort: the registration expires by itself within its TTL."""
    try:
        with _client(timeout) as client:
            client.delete(
                f"{proxy_endpoint()}/calls/{call_id}",
                headers={"Authorization": f"Bearer {_token('BROWSER_PROXY_TOKEN')}"},
            )
    except (httpx.HTTPError, ConnectorError):
        pass


# --- the sidecar call ---


def _sidecar(path, body, *, timeout) -> dict:
    try:
        with _client(timeout + SIDECAR_HTTP_MARGIN_SECONDS) as client:
            response = client.post(
                f"{service_endpoint()}{path}",
                json=body,
                headers={"Authorization": f"Bearer {_token('BROWSER_SERVICE_TOKEN')}"},
            )
            raw = response.content
    except httpx.TimeoutException:
        raise ConnectorError("timeout") from None
    except httpx.HTTPError:
        raise ConnectorError("transport_error") from None
    # A PNG in base64 is 4/3 of its size; anything larger is not ours.
    if len(raw) > MAX_PNG_BYTES * 2:
        raise ConnectorError("too_large")
    try:
        data = json.loads(raw)
    except ValueError:
        raise ConnectorError("protocol_error") from None
    if not isinstance(data, dict):
        raise ConnectorError("protocol_error")
    if response.status_code != 200:
        code = data.get("error")
        raise ConnectorError(code if code in SIDECAR_CODES else "protocol_error")
    return data


def _final_url(data, entries) -> str:
    """The page's final URL: still a fetchable URL on the allowlist."""
    value = data.get("final_url")
    try:
        _, host, _, _ = web_fetch.split_fetch_url(value)
    except ConnectorError:
        raise ConnectorError("host_not_allowed") from None
    if not browser_hosts.host_covered(host, entries):
        raise ConnectorError("host_not_allowed")
    return value.strip()


def _check_target(url, workspace):
    """Steps 1-2 of the module docstring. Returns `(host, entries)`."""
    _, host, _, _ = web_fetch.split_fetch_url(url)
    entries = browser_hosts.live_entries(workspace)
    if not browser_hosts.host_covered(host, entries):
        raise ConnectorError("host_not_allowed")
    resolver = http_bridge._resolver
    try:
        http_guard.resolve_public(host, **({"resolver": resolver} if resolver else {}))
    except http_guard.GuardRefused:
        raise ConnectorError("not_allowed") from None
    return host, entries


def _run(server_tool, url, entries, *, timeout) -> dict:
    deadline = int(max(1, min(float(timeout or DEADLINE_SECONDS), DEADLINE_SECONDS)))
    call_id = secrets.token_hex(16)
    secret = secrets.token_urlsafe(32)
    register_call(call_id, secret, entries, ttl=deadline + 10)
    try:
        return _sidecar(
            f"/{server_tool}",
            {
                "url": url,
                "call_id": call_id,
                "call_secret": secret,
                "hosts": _hosts_payload(entries),
                "timeout_ms": deadline * 1000,
            },
            timeout=deadline,
        )
    finally:
        withdraw_call(call_id)


def render(url, entries, *, timeout=DEADLINE_SECONDS) -> dict:
    data = _run(RENDER, url, entries, timeout=timeout)
    final_url = _final_url(data, entries)
    html = data.get("html")
    if not isinstance(html, str):
        raise ConnectorError("protocol_error")
    body = html.encode("utf-8", "replace")
    if len(body) > MAX_HTML_BYTES:
        raise ConnectorError("too_large")
    title, text, links = web_fetch.extract(
        body, content_type="text/html", charset="utf-8", base_url=final_url
    )
    return web_fetch._fit(
        {"url": final_url, "title": title, "text": text, "links": links, "truncated": False}
    )


@dataclass(frozen=True)
class ActResult:
    """What a `/act` run came back with: a closed outcome
    (`browser_service.ACT_OUTCOMES`), how many steps ran, and the stored
    screenshot of the final page (or None). Never page text."""

    outcome: str
    steps_done: int
    capture: BrowserCapture | None = None


# `/act` refusals the sidecar answers before any step could run: its own
# validation of the call (400), one call at a time (503) and `start_failed`
# (the browser or the start page did not open). Every other error -- a
# `navigation_failed` from an unexpected exception, a `timeout`, a crash --
# may come after a step ran: `sent`, so the run ends `unknown_outcome`.
_ACT_NOTHING_DONE = frozenset(
    {"bad_request", "busy", "host_not_allowed", "not_allowed", "start_failed"}
    | {"credential_field", "file_input"}
)


def _store_capture(data, entries, workspace):
    """The final page's PNG as a `BrowserCapture`, or None when there is
    none, it is malformed or the page is off the allowlist."""
    encoded = data.get("png_base64")
    if not isinstance(encoded, str):
        return None
    try:
        final_url = _final_url(data, entries)
        png = base64.b64decode(encoded, validate=True)
    except (ConnectorError, binascii.Error, ValueError):
        return None
    if len(png) > MAX_PNG_BYTES or not png.startswith(PNG_SIGNATURE):
        return None
    return BrowserCapture.objects.create(
        workspace=workspace,
        host=urlsplit(final_url).hostname or "",
        image=png,
        size=len(png),
        sha256=hashlib.sha256(png).hexdigest(),
    )


def act(start_url, steps, entries, *, workspace, timeout=DEADLINE_SECONDS) -> ActResult:
    """One gated `browser_act` run (Phase 17 D5; called only by
    `connectors.browser_act.run` after an approval on the web). The same
    checks as the reads before anything leaves the worker -- the start URL's
    static rules, every host (start and `goto`) on the workspace's
    allowlist with every resolved address public, the sidecar configuration,
    the hourly budget -- then one call registered with the proxy and run by
    the sidecar's `/act`. A `ConnectorError` carries `sent=True` once the
    sidecar may have started on the steps (the run then ends
    `unknown_outcome`, never retried)."""
    if workspace is None:
        raise ConnectorError("not_allowed")
    # Every host must still be on the live allowlist; the sidecar and the
    # proxy then get only the hosts the card names (`entries`, exact hosts),
    # never the whole allowlist.
    _check_target(start_url, workspace)
    for step in steps:
        if step.get("action") == "goto":
            _check_target(step.get("url", ""), workspace)
    if not entries or not all(
        browser_hosts.host_covered(host, entries)
        for host in [web_fetch.split_fetch_url(start_url)[1]]
        + [web_fetch.split_fetch_url(s["url"])[1] for s in steps if s.get("action") == "goto"]
    ):
        raise ConnectorError("host_not_allowed")
    service_endpoint()
    proxy_endpoint()
    service_token = _token("BROWSER_SERVICE_TOKEN")
    _token("BROWSER_PROXY_TOKEN")
    _take_rate_slot(workspace)
    deadline = int(max(1, min(float(timeout or DEADLINE_SECONDS), DEADLINE_SECONDS)))
    call_id = secrets.token_hex(16)
    secret = secrets.token_urlsafe(32)
    register_call(call_id, secret, entries, ttl=deadline + 10)
    body = {
        "url": start_url.strip(),
        "call_id": call_id,
        "call_secret": secret,
        "hosts": _hosts_payload(entries),
        "timeout_ms": deadline * 1000,
        "steps": [dict(step) for step in steps],
    }
    try:
        try:
            with _client(deadline + SIDECAR_HTTP_MARGIN_SECONDS) as client:
                response = client.post(
                    f"{service_endpoint()}/act",
                    json=body,
                    headers={"Authorization": f"Bearer {service_token}"},
                )
                raw = response.content
        except httpx.TimeoutException:
            raise _sent("timeout") from None
        except httpx.HTTPError:
            raise _sent("transport_error") from None
    finally:
        withdraw_call(call_id)
    if len(raw) > MAX_PNG_BYTES * 2:
        raise _sent("too_large")
    try:
        data = json.loads(raw)
    except ValueError:
        raise _sent("protocol_error") from None
    if not isinstance(data, dict):
        raise _sent("protocol_error")
    if response.status_code != 200:
        code = data.get("error")
        if code in _ACT_NOTHING_DONE:
            if code in ("credential_field", "file_input"):
                # The sidecar's own static check refused what Friday's let
                # through: nothing ran; reported as the run's outcome.
                return ActResult(outcome=code, steps_done=0)
            if code == "start_failed":
                raise ConnectorError("start_failed")
            raise ConnectorError(code if code in SIDECAR_CODES else "protocol_error")
        raise _sent(
            code if code in ("timeout", "too_large", "navigation_failed") else "protocol_error"
        )
    outcome, done = data.get("outcome"), data.get("steps_done")
    if (
        outcome not in act_rules.ACT_OUTCOMES
        or not isinstance(done, int)
        or isinstance(done, bool)
        or not 0 <= done <= len(steps)
        or (outcome == "done" and done != len(steps))
    ):
        raise _sent("protocol_error")
    return ActResult(
        outcome=outcome, steps_done=done, capture=_store_capture(data, entries, workspace)
    )


def _sent(code) -> ConnectorError:
    exc = ConnectorError(code)
    exc.sent = True
    return exc


def screenshot(url, entries, *, workspace, timeout=DEADLINE_SECONDS) -> BrowserCapture:
    data = _run(SCREENSHOT, url, entries, timeout=timeout)
    final_url = _final_url(data, entries)
    encoded = data.get("png_base64")
    if not isinstance(encoded, str):
        raise ConnectorError("protocol_error")
    try:
        png = base64.b64decode(encoded, validate=True)
    except (binascii.Error, ValueError):
        raise ConnectorError("protocol_error") from None
    if len(png) > MAX_PNG_BYTES:
        raise ConnectorError("too_large")
    if not png.startswith(PNG_SIGNATURE):
        raise ConnectorError("protocol_error")
    return BrowserCapture.objects.create(
        workspace=workspace,
        host=urlsplit(final_url).hostname or "",
        image=png,
        size=len(png),
        sha256=hashlib.sha256(png).hexdigest(),
    )


def call(*, server_tool, arguments, schema_sha256, timeout, workspace):
    """One operation of the `browser` bridge (see module docstring)."""
    if server_tool not in SHAPES:
        raise ConnectorError("tool_missing")
    if schema_sha256 != shape_pin(server_tool):
        raise ConnectorError("pin_mismatch")
    if workspace is None:
        raise ConnectorError("not_allowed")
    url = arguments.get("url", "")
    _, entries = _check_target(url, workspace)
    # Configuration before the budget: a missing sidecar URL or token
    # never spends a slot.
    service_endpoint()
    proxy_endpoint()
    _token("BROWSER_SERVICE_TOKEN")
    _token("BROWSER_PROXY_TOKEN")
    _take_rate_slot(workspace)
    if server_tool == RENDER:
        result = render(url.strip(), entries, timeout=timeout)
        return CallResult(
            texts=(), structured=result, is_error=False, dropped_blocks=0, listing=None
        )
    capture = screenshot(url.strip(), entries, workspace=workspace, timeout=timeout)
    return CallResult(
        texts=(CAPTURED_TEXT,),
        structured=None,
        is_error=False,
        dropped_blocks=0,
        listing=None,
        attachments=({"kind": "browser_capture", "id": str(capture.pk)},),
    )


# --- preflight (run in the worker: only it shares the `browser` network) ---


def _health(timeout) -> str:
    try:
        with _client(timeout) as client:
            response = client.get(
                f"{service_endpoint()}/healthz",
                headers={"Authorization": f"Bearer {_token('BROWSER_SERVICE_TOKEN')}"},
            )
    except ConnectorError as exc:
        return exc.code
    except httpx.HTTPError:
        return "unreachable"
    if response.status_code == 401:
        return "unauthorized"
    if response.status_code != 200:
        return "unhealthy"
    return "ok"


_REASON_RE = re.compile(r"\A[a-z][a-z0-9_]{0,39}\Z")
_PROBE_ANSWER_MAX = 4096


def _connect_answer(target, call_id, secret, timeout) -> tuple:
    """`(status, reason)` the proxy answers a `CONNECT target` with; the
    reason is the proxy's closed refusal code from its JSON body (empty
    when absent or not a closed code)."""
    parts = urlsplit(proxy_endpoint())
    credential = base64.b64encode(f"{call_id}:{secret}".encode()).decode()
    request = (
        f"CONNECT {target} HTTP/1.1\r\nHost: {target}\r\n"
        f"Proxy-Authorization: Basic {credential}\r\n\r\n"
    ).encode()
    answer = b""
    with _open_connection((parts.hostname, parts.port), timeout=timeout) as sock:
        sock.sendall(request)
        while len(answer) < _PROBE_ANSWER_MAX:
            chunk = sock.recv(1024)
            if not chunk:
                break
            answer += chunk
            head, sep, body = answer.partition(b"\r\n\r\n")
            if not sep:
                continue
            if not head.split(b" ", 2)[1:2] or head.split(b" ", 2)[1] != b"403":
                break  # anything but a refusal: the status is the finding
            length = re.search(rb"(?im)^content-length:\s*(\d{1,5})\s*$", head)
            if length is None or len(body) >= int(length.group(1)):
                break
    head, _, body = answer.partition(b"\r\n\r\n")
    try:
        status = int(head.split(b" ", 2)[1])
    except (IndexError, ValueError):
        return 0, ""
    try:
        reason = json.loads(body or b"null").get("error", "")
    except (ValueError, AttributeError):
        reason = ""
    return status, reason if isinstance(reason, str) and _REASON_RE.match(reason) else ""


# The probe's own allowlist holds exactly one name: `PROBE_PRIVATE_HOST`, a
# network alias of the `egress-proxy` service on the internal `browser`
# network (`deploy/docker/compose.yml`), i.e. a DNS name on the call's
# allowlist that resolves to a **private** address. So the `private` probe
# passes every rule but the resolved-address filter and must be refused
# for exactly that reason (`private_address`); the `not_allowlisted` probe
# names a public host off the allowlist and must be refused as
# `host_not_allowed` (before any DNS). A refusal for any other reason (a
# `dns_failed`, a wrong rule firing) is not a PASS.
PROBE_PRIVATE_HOST = "egress-probe.friday.internal"
PROBE_HOST = PROBE_PRIVATE_HOST
PROBE_TARGETS = (
    ("private", f"{PROBE_PRIVATE_HOST}:443", "private_address"),
    ("not_allowlisted", "example.com:443", "host_not_allowed"),
)


def _egress(timeout) -> dict:
    call_id = secrets.token_hex(16)
    secret = secrets.token_urlsafe(32)
    try:
        register_call(call_id, secret, [(PROBE_PRIVATE_HOST, False)], ttl=CALL_TTL_SECONDS)
    except ConnectorError as exc:
        return {name: exc.code for name, _, _ in PROBE_TARGETS}
    report = {}
    try:
        for name, target, expected in PROBE_TARGETS:
            try:
                status, reason = _connect_answer(target, call_id, secret, timeout)
            except OSError:
                report[name] = "unreachable"
                continue
            if status != 403:
                report[name] = f"status_{status}"
            elif reason == expected:
                report[name] = "refused"
            else:
                report[name] = f"refused_{reason or 'unknown'}"
    finally:
        withdraw_call(call_id)
    return report


def preflight_report(*, timeout) -> dict:
    """Closed codes only: `{"health": "ok"|code, "egress": {"private":
    "refused"|code, "not_allowlisted": "refused"|code}}`."""
    return {"health": _health(timeout), "egress": _egress(timeout)}
